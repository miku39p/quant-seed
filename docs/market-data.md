# 行情来源与本地快照

v0.6.1 将本地数据、行情来源和检查结果集中到「数据管理」。v0.6.2 接入 GitHub 全量日线包。现在可以手动检查和更新，也可以在网页打开每日自动更新。后文的增量 API、盘中行情和历史版本恢复属于后续设计。

## 数据流

```mermaid
flowchart TD
  G[GitHub 全量包] --> P[解压到临时目录]
  A[后续接入的日线 API] -.-> N[增量抓取、统一字段和复权口径]
  N -.-> B[构建候选 Qlib 快照]
  P --> V[校验日历、股票池、基准和行情文件]
  B -.-> V
  V -->|通过| S[按日期保存快照]
  V -->|失败| F[记录原因，保留原快照]
  S --> C[原子切换 current.json]
  C --> D[清理旧行情，保留历史回测]
  D --> Q[新任务固定快照路径]
  Q --> R[Qlib 回测与结果归档]
  R --> H[查看历史结果，核对需原行情]
```

策略只读本地 Qlib 数据，回测过程中不发网络请求。更新进程与回测共用运行锁，仅保留最新一份受管行情。单机采用文件和进程锁，无需新增数据库或消息队列。

## 当前接口与文件

| 位置 | 职责 |
| --- | --- |
| [providers/base.py](../src/ashare_quant/data/providers/base.py) | 定义来源标识、显示名称、更新方式、版本描述及进度回调 |
| [providers/github.py](../src/ashare_quant/data/providers/github.py) | 读取发布信息和清单，流式下载、校验摘要和受限解压 |
| [manager.py](../src/ashare_quant/data/manager.py) | 接收单个手动请求，协调锁、进度、切换及中断恢复，并在同一循环中执行定时更新 |
| [schedule.py](../src/ashare_quant/data/schedule.py) | 校验定时配置，为网页和更新进程计算下一次执行时间 |
| [snapshot.py](../src/ashare_quant/data/snapshot.py) | 解析默认和历史版本，统计占用，校验候选目录 |
| [market.js](../src/ashare_quant/web/static/market.js) | 展示版本、剩余磁盘、预计更新空间、上次检查、当前阶段、失败原因和自动更新开关 |
| `state/market/` | 当前请求、最近一次任务状态、自动更新开关与计划记录 `schedule.json`、文件锁，不保存令牌 |
| `data/qlib/<日期>/` | 每份快照包含 `calendars/`、`instruments/`、`features/`。程序下载的版本另有 `source.json` |
| `data/qlib/current.json` | 当前版本、来源、压缩包字节数与 SHA-256、安装时间和交易日数。初始无此文件时兼容 `2026-12-14` |

`GET /api/market` 只读本机状态。向同一路径提交 `{"action":"check"}` 、`{"action":"update"}` 或 `{"action":"cleanup"}`（仅重试清理），服务接受后返回 202。页面磁盘数字与页脚共用 `GET /api/jobs` 返回的 `disk_bytes`；有回测或行情任务时每 2 秒刷新，其余时候每 60 秒刷新。提交 `{"action":"schedule","enabled":true}` 或 `false` 开关每日自动更新，保存后返回 200 和最新状态；用 `--data` 固定目录时返回 400。只接受已注册的服务端来源，不接收下载 URL、目录、命令或凭证。任务完成前重复提交会返回 409。工作台要求同源请求和专用请求头，远程访问仍需 [Cloudflare Access](web.md)。

## 检查与更新

1. 「检查更新」调用 [GitHub 最新正式发布接口](https://docs.github.com/en/rest/releases/releases#get-the-latest-release)，读取 [investment_data](https://github.com/chenditc/investment_data/releases) 中的日期标签、`qlib_bin.tar.gz` 信息和 `qlib_bin.manifest.json`。清单中的发布标签、大小与 SHA-256 必须匹配。目录按发布日期命名，是否更新按 `target_trade_date` 判断，交易日可早于发布日期。页面标明上次检查时间，远端版本以当时为准。
2. 「立即更新」会重新检查。只安装比当前交易日历末日更晚的版本。同日重发或历史修订暂不自动替换。更新和行情检查、回测互斥。已有任务占用运行锁时更新会提示稍后重试。有排队、运行或取消中的回测时暂缓更新。更新或清理期间暂停新回测入队。仅检查版本时仍可提交。
3. 在 `data/qlib/.incoming-*` 下准备候选快照。下载前要求可用空间至少为压缩包的 2.5 倍加上 `resources.min_free_disk_mb`，默认预留 1,024 MiB。下载和解压过程中继续检查。按 550 MiB 的包估算，开始前约需 2.34 GiB 的空闲空间。新旧版本在校验期间暂时共存，切换成功后释放旧版本和压缩包占用的空间。
4. 核对长度和 SHA-256。下载与解压数据分别限 2 GiB，仅允许预期的 Qlib 目录与文件，拒绝链接、路径越界和异常成员。检查交易日历严格递增、旧日期完整衔接、末日匹配、未来日历可用、股票池清单可读、默认基准最近两天有收盘价，以及证券清单内七个关键字段的文件长度和日历偏移。逐日缺失、成分准确性和历史修订另用「行情检查」或外部来源核对。
5. 校验通过后在同一文件系统内重命名快照目录，原子替换指针。下载失败、空间不足或校验失败时保留旧数据。服务重启时清理未发布的临时目录，标记中断。点「重试更新」从头下载。若中断发生在目录发布后、指针切换前，重试时核对来源与摘要记录并重新校验目录。同名未知目录不会被覆盖。
6. 成功切换后，等正在读取的基准、报告和快照信息读取完毕，再移走并删除更早的受管快照。清理范围限于项目下载且来源与日期匹配的版本，以及初始导入的 `2026-12-14`。跳过符号链接、未知来源目录及含额外顶层文件的目录。若清理失败，新版本仍有效，可在「数据管理」点「清理旧快照」重新校验当前版本并重试，无需重复下载。
7. 若 `current.json` 截断、无法解析或缺少版本字段，读取时按日期从新到旧检查带 GitHub 来源记录的快照并校验内容，找不到合格版本时回到初始目录。此过程不改写指针。指针中明确指定了非法日期或符号链接时会报错。
8. 网页任务在入队时固定绝对路径，归档记录快照名。若填写表单期间切换了版本，提交时提示刷新。旧回测的归档结果及报告仍可查看。核对和切换基准需要原快照，清理后需另行恢复，不能用新版替代。复用参数、重试回测属于新任务，使用当前版本。命令行 `backtest --data <目录>` 可指定版本。用 `serve --data <目录>` 固定工作台后禁用网页更新，历史核对也只使用这个目录。

## 每日自动更新与空间提示

v0.6.4 在更新进程的循环里加入定时更新，本地 `quant-seed serve` 的后台线程和独立的 `quant-seed-update.service` 都适用，不需要 cron 或 systemd timer。

- **配置**。`configs/runtime.json` 的 `market` 段给出默认值：`auto_update` 为 `false`，`update_time` 为 `"22:00"`，`timezone` 为 `"Asia/Shanghai"`，`retry_count` 为 `1`，`retry_interval_minutes` 为 `60`。网页「数据管理」里的「每日自动更新」开关写入 `state/market/schedule.json`，不改配置文件，因此只读部署也能保存。`schedule.json` 中保存过开关时以它为准，否则用配置文件的默认值。构建发布包时保留时区、时间和重试配置，自动更新默认关闭。
- **关闭与固定目录**。关闭开关不会中断已入队的更新，后续尝试暂停。工作台用 `serve --data` 固定目录期间，独立进程暂停定时更新，已开始的下载也会保留旧快照。退出固定目录模式后，原开关设置继续生效。
- **时间窗口**。每天到 `update_time` 后执行第一次更新，做法与「立即更新」相同。若结果是「新快照已启用」或「新快照已启用，旧行情清理未完成」，当天结束。若上游尚未发布（「当前行情已是最新」）、失败或因回测推迟，则按配置重试，默认在 60 分钟后重试一次，即 22:00 和 23:00。重试不早于计划的重试时刻。
- **补做与错过**。在 22:00 之后、最后一次重试时刻再加一个间隔之前（默认 24:00 之前）打开开关或重启服务，会补做尚未执行的尝试；超过这个时间或在 22:00 之前打开，等到下一天的 22:00，不会在白天立即更新。23:00 之后才补做第一次时，重试会落到窗口之外，当天只执行一次。
- **不打断回测**。有排队、运行或取消中的回测，或已有手动行情任务时不启动定时更新。回测导致的推迟算一次尝试，仍按间隔重试。定时更新写入与手动更新相同的请求文件，因此更新期间新回测同样暂缓入队。
- **避免重复**。当前快照的目标交易日为今天，或最近任务是今天启动且成功安装的手动更新时，定时更新跳过。昨晚启动的任务跨午夜安装昨日行情，仍会在今天的计划时间检查新行情。
- **空间不足**。开始前按下载所用的同一公式估算：压缩包大小的 2.5 倍加 `resources.min_free_disk_mb`。压缩包大小优先取最近一次检查得到的远端大小，其次取当前快照 `current.json` 记录的大小，都没有时按 600 MiB 估算并标注为估算。空间不足时不下载，记录「磁盘空间不足，已跳过定时更新」，当天不再重试。页面始终显示预计所需空间，不足时给出红色提示。
- **状态区分**。任务状态带 `trigger`，取值为 `auto` 或 `manual`。`GET /api/market` 另返回 `schedule`（`enabled`、`time`、`timezone`、`retry_count`、`retry_interval_minutes`、`next_run`、`last_run`）和 `disk`（`free_bytes`、`required_bytes`、`reserve_bytes`、`archive_bytes`、`estimated`、`enough`、`warning`）。`last_run` 保存最近一次自动更新的时间、结果和说明，之后的手动检查或更新不会覆盖它。

## 独立运行更新进程

本地直接运行 `quant-seed serve` 时，默认用后台线程按需更新。Linux 系统服务可将行情更新独立运行，让网页只读行情。以下示例使用无登录权限的 `quant-seed` 账户运行两个进程。Web 服务可以主动访问互联网，仍只监听 `127.0.0.1:8765`。远程访问请先按[网页配置](web.md#远程访问)设置受信任域名与 Access。

示例假设项目位于 `/root/quant`，代码和虚拟环境由管理员维护。两个服务分别在私有挂载空间内使用空的 `/root` 和只读的项目目录，宿主机的 `/root` 仍可保持 `0700`。Web 服务只需写入项目下的 `state/` 和 `runs/`。更新服务只需写入 `data/qlib/`、`state/market/` 和 `state/engine.lock`。两者共用账户，确保能读取更新后的私有文件并使用同一把锁。

下面是首次安装示例。已有部署请先确认没有排队或运行中的任务，并停止两个服务。在覆盖单元文件前保留原有的 `--public-host` 等本机参数。若安装路径不同，需同步调整工作目录、挂载路径和 Git 仓库路径。

```bash
cd /root/quant
id quant-seed >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin quant-seed
mkdir -p data/qlib runs state/market state/private
touch state/engine.lock
chmod 700 state state/market state/private
if [ ! -L state/ai.env ]; then
    if [ -f state/ai.env ]; then mv -n state/ai.env state/private/ai.env; fi
    ln -s private/ai.env state/ai.env
fi
test "$(readlink state/ai.env)" = private/ai.env || exit 1
if [ -f state/private/ai.env ]; then chmod 600 state/private/ai.env; fi
chown -Rh quant-seed:quant-seed state runs data/qlib
install -m 644 scripts/quant-seed-web.service.example /etc/systemd/system/quant-seed.service
install -m 644 scripts/quant-seed-update.service.example /etc/systemd/system/quant-seed-update.service
install -D -m 644 scripts/quant-seed-updater.conf.example /etc/systemd/system/quant-seed.service.d/market.conf
systemctl daemon-reload
systemctl enable --now quant-seed-update.service quant-seed.service
```

Web 服务通过固定链接 `state/ai.env` 访问 `state/private/ai.env`。更新服务屏蔽整个 `state/private/` 目录，网页原子替换配置文件后仍然生效。更新服务还使用独立的用户命名空间，阻止共用的系统账户通过 `/proc` 访问 Web 进程的挂载视图。如果两处已经分别存在普通文件，请先确认应保留的配置，再执行安装。

附加配置设置 `QUANT_SEED_EXTERNAL_UPDATER=1`。独立进程不监听网络端口，按需访问 GitHub。服务随机器启动，下载可手动触发，也可打开每日自动更新。页面显示离线时用 `systemctl status quant-seed-update.service` 查看状态。手动维护时请避免在运行目录中创建只有 root 可读的文件。

## 后续接入行情 API

- **来源隔离**。在 `providers/` 新增适配器，例如 Tushare、AKShare 或券商日线接口，在服务端注册。接入前确认权限、速率、单位、更新时间及历史修订规则。凭证只由更新进程从环境或受限文件读取，日志、界面、策略 JSON 和归档不含密钥。禁止在网页提交 Python 路径或任意 URL。
- **增量与修订**。扩展当前以压缩包为中心的 `Release`，使下载大小和摘要按来源可选。给 `prepare` 传入只读基线和目标交易日。按交易日历从上次成功位置增量拉取，并回查最近若干交易日。按来源、证券、交易日和修订版本去重，分批限速、重试和记录缺口。完整校验和发布后才推进进度。
- **统一口径**。标准化证券代码和交易日，保留获取时间、可用时间、原始价格、成交量（股）、成交额（元）、复权因子及其方向。停牌、缺失、未上市分开标记。证券状态、公司行动、指数行情和历史成分分别存储，避免使用未来成分。先核对与现有快照的重叠样本，再按同一约定生成 Qlib 数据，防止重复复权或单位放大。
- **发布与复现**。增量到达后，在临时目录构建新的完整逻辑快照。若采用文件共享，写入前先复制受影响文件。若支持多来源同日版本，先将快照键扩展为来源、交易日和修订号，并兼容历史日期键。不同来源间禁止无记录地混拼或自动替补。回测继续读取已发布快照。
- **盘中行情另行处理**。实时订阅写入独立缓存，记录交易所时间、接收时间和断线缺口。盘后对账、补齐和校验后再进入日线发布流程。盘中报价不能直接覆盖历史回测输入。

## 后续计划

快照差异检查、历史修订提示、指定历史版本的重新下载和增量日线 API 仍在规划中，见[开发待办](../TODO.md)。
