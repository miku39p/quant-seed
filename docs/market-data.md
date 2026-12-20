# 行情来源与本地快照

v0.6.1 将本地数据、行情来源和检查结果集中到「数据管理」。v0.6.2 接入 GitHub 全量日线包。现在可以手动检查和更新，也可以在网页打开每日自动更新。v0.9.2 增加 Tushare Pro 增量日线来源和 GitHub + Tushare 双来源校验，默认仍使用 GitHub 全量来源。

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
| [providers/github.py](../src/ashare_quant/data/providers/github.py) | 读取发布信息，流式下载、校验摘要和受限解压 |
| [providers/tushare.py](../src/ashare_quant/data/providers/tushare.py) | 通过 Tushare Pro `daily`、`adj_factor`、`index_daily` 和 `trade_cal` 追加交易日 |
| [providers/composite.py](../src/ashare_quant/data/providers/composite.py) | 用全量来源核对增量候选的重叠交易日，差异时阻断发布 |
| [manager.py](../src/ashare_quant/data/manager.py) | 接收单个手动请求，协调锁、进度、切换及中断恢复，并在同一循环中执行定时更新 |
| [schedule.py](../src/ashare_quant/data/schedule.py) | 校验定时配置，为网页和更新进程计算下一次执行时间 |
| [snapshot.py](../src/ashare_quant/data/snapshot.py) | 解析默认和历史版本，统计占用，校验候选目录 |
| [market.js](../src/ashare_quant/web/static/market.js) | 展示版本、剩余磁盘、预计更新空间、上次检查、当前阶段、失败原因和自动更新开关 |
| `state/market/` | 当前请求、最近一次任务状态、自动更新开关与计划记录 `schedule.json`、文件锁，不保存令牌 |
| `data/qlib/<日期>/` | 每份快照包含 `calendars/`、`instruments/`、`features/`。程序下载的版本另有 `source.json` |
| `data/qlib/current.json` | 当前版本、来源、压缩包字节数与 SHA-256、安装时间和交易日数。初始无此文件时兼容 `2026-12-14` |

`GET /api/market` 只读本机状态。向同一路径提交 `{"action":"check"}` 、`{"action":"update"}` 或 `{"action":"cleanup"}`（仅重试清理），服务接受后返回 202，页面在任务期间轮询。提交 `{"action":"schedule","enabled":true}` 或 `false` 开关每日自动更新，保存后返回 200 和最新状态；用 `--data` 固定目录时返回 400。只接受已注册的服务端来源，不接收下载 URL、目录、命令或凭证。任务完成前重复提交会返回 409。工作台要求同源请求和专用请求头，远程访问仍需 [Cloudflare Access](web.md)。

## 检查与更新

1. 「检查更新」调用 [GitHub 最新正式发布接口](https://docs.github.com/en/rest/releases/releases#get-the-latest-release)，读取 [investment_data](https://github.com/chenditc/investment_data/releases) 中的日期标签和 `qlib_bin.tar.gz` 信息。页面标明上次检查时间，远端版本以当时为准。
2. 「立即更新」会重新检查。只安装比当前交易日历末日更晚的版本。同日重发或历史修订暂不自动替换。更新和行情检查、回测互斥。已有任务占用运行锁时更新会提示稍后重试。有排队、运行或取消中的回测时暂缓更新。更新或清理期间暂停新回测入队。仅检查版本时仍可提交。
3. 在 `data/qlib/.incoming-*` 下准备候选快照。下载前要求可用空间至少为压缩包的 2.5 倍加上 `resources.min_free_disk_mb`，默认预留 1,024 MiB。下载和解压过程中继续检查。按 550 MiB 的包估算，开始前约需 2.34 GiB 的空闲空间。新旧版本在校验期间暂时共存，切换成功后释放旧版本和压缩包占用的空间。
4. 核对长度和 SHA-256。下载与解压数据分别限 2 GiB，仅允许预期的 Qlib 目录与文件，拒绝链接、路径越界和异常成员。检查交易日历严格递增、旧日期完整衔接、末日匹配、未来日历可用、股票池清单可读、默认基准最近两天有收盘价，以及证券清单内七个关键字段的文件长度和日历偏移。逐日缺失、成分准确性和历史修订另用「行情检查」或外部来源核对。
5. 校验通过后在同一文件系统内重命名快照目录，原子替换指针。下载失败、空间不足或校验失败时保留旧数据。服务重启时清理未发布的临时目录，标记中断。点「重试更新」从头下载。若中断发生在目录发布后、指针切换前，重试时核对来源与摘要记录并重新校验目录。同名未知目录不会被覆盖。
6. 成功切换后，等正在读取的基准、报告和快照信息读取完毕，再移走并删除更早的受管快照。清理范围限于项目下载且来源与日期匹配的版本，以及初始导入的 `2026-12-14`。跳过符号链接、未知来源目录及含额外顶层文件的目录。若清理失败，新版本仍有效，可在「数据管理」点「清理旧快照」重新校验当前版本并重试，无需重复下载。
7. 网页任务在入队时固定绝对路径，归档记录快照名。若填写表单期间切换了版本，提交时提示刷新。旧回测的归档结果及报告仍可查看。核对和切换基准需要原快照，清理后需另行恢复，不能用新版替代。复用参数、重试回测属于新任务，使用当前版本。命令行 `backtest --data <目录>` 可指定版本。用 `serve --data <目录>` 固定工作台后禁用网页更新，历史核对也只使用这个目录。

## 每日自动更新与空间提示

v0.6.4 在更新进程的循环里加入定时更新，本地 `quant-seed serve` 的后台线程和独立的 `quant-seed-update.service` 都适用，不需要 cron 或 systemd timer。

- **配置**。`configs/runtime.json` 的 `market.providers` 是有序来源列表，默认值为 `["github"]`。网页可勾选一个或多个已注册来源。单个来源直接更新，多个来源时第一个作为主来源，后续全量来源用于校验。当前 `["tushare", "github"]` 会使用 Tushare 增量和 GitHub 全量校验，任一证券字段不一致就不发布。其余默认值为 `auto_update` 为 `false`，`update_time` 为 `"22:00"`，`timezone` 为 `"Asia/Shanghai"`，`retry_count` 为 `1`，`retry_interval_minutes` 为 `60`。网页「数据管理」里的来源选择写入 `state/market/providers.json`，自动更新开关写入 `state/market/schedule.json`，不改配置文件，因此只读部署也能保存。构建发布包时保留时区、时间和重试配置，自动更新默认关闭。
- **关闭与固定目录**。关闭开关不会中断已入队的更新，后续尝试暂停。工作台用 `serve --data` 固定目录期间，独立进程暂停定时更新，已开始的下载也会保留旧快照。退出固定目录模式后，原开关设置继续生效。
- **时间窗口**。每天到 `update_time` 后执行第一次更新，做法与「立即更新」相同。若结果是「新快照已启用」或「新快照已启用，旧行情清理未完成」，当天结束。若上游尚未发布（「当前行情已是最新」）、失败或因回测推迟，则按配置重试，默认在 60 分钟后重试一次，即 22:00 和 23:00。重试不早于计划的重试时刻。
- **补做与错过**。在 22:00 之后、最后一次重试时刻再加一个间隔之前（默认 24:00 之前）打开开关或重启服务，会补做尚未执行的尝试；超过这个时间或在 22:00 之前打开，等到下一天的 22:00，不会在白天立即更新。23:00 之后才补做第一次时，重试会落到窗口之外，当天只执行一次。
- **不打断回测**。有排队、运行或取消中的回测，或已有手动行情任务时不启动定时更新。回测导致的推迟算一次尝试，仍按间隔重试。定时更新写入与手动更新相同的请求文件，因此更新期间新回测同样暂缓入队。
- **避免重复**。当天已经安装过新快照（包括白天手动更新）时，定时更新跳过并记录「今天已更新过行情，跳过定时更新」。
- **空间不足**。开始前按下载所用的同一公式估算：压缩包大小的 2.5 倍加 `resources.min_free_disk_mb`。压缩包大小优先取最近一次检查得到的远端大小，其次取当前快照 `current.json` 记录的大小，都没有时按 600 MiB 估算并标注为估算。空间不足时不下载，记录「磁盘空间不足，已跳过定时更新」，当天不再重试。页面始终显示预计所需空间，不足时给出红色提示。
- **状态区分**。任务状态带 `trigger`，取值为 `auto` 或 `manual`。`GET /api/market` 另返回 `schedule`（`enabled`、`time`、`timezone`、`retry_count`、`retry_interval_minutes`、`next_run`、`last_run`）和 `disk`（`free_bytes`、`required_bytes`、`reserve_bytes`、`archive_bytes`、`estimated`、`enough`、`warning`）。`last_run` 保存最近一次自动更新的时间、结果和说明，之后的手动检查或更新不会覆盖它。

## 独立运行更新进程

本地直接运行 `quant-seed serve` 时，默认用后台线程按需更新。若网页进程限制为只访问本机且只读行情，保持其网络和文件权限，在独立的 systemd 服务中执行更新。下面示例针对已配置好 `quant-seed.service` 的 Linux 系统服务，目录为 `/root/quant`。其他目录或非 root 环境应先改工作目录、绑定路径和运行用户，确保两个进程共用状态目录及运行锁。

```bash
cd /root/quant
mkdir -p data/qlib state/market
touch state/engine.lock
install -m 644 scripts/quant-seed-update.service.example /etc/systemd/system/quant-seed-update.service
install -D -m 644 scripts/quant-seed-updater.conf.example /etc/systemd/system/quant-seed.service.d/market.conf
systemctl daemon-reload
systemctl enable --now quant-seed-update.service
systemctl restart quant-seed.service
```

请在没有运行中任务时重启。附加配置设置 `QUANT_SEED_EXTERNAL_UPDATER=1`。独立进程不监听网络端口，按需访问已配置的 GitHub 或 Tushare 来源，仅可写入项目内的行情目录、更新状态目录和运行锁。服务随机器启动，下载可手动触发，也可打开每日自动更新。页面显示离线时用 `systemctl status quant-seed-update.service` 查看状态。

## Tushare Pro 增量来源

将 token 放在更新进程的环境变量中，不能写入 `configs/runtime.json`、网页请求或 `state/market`。例如独立 updater 的 systemd drop-in 可以设置 `Environment=TUSHARE_TOKEN=...`。项目不强制安装 `tushare` Python 包，适配器直接调用 Pro JSON API。

把 `configs/runtime.json` 的 `market.providers` 改为 `["tushare", "github"]` 后，手动检查和每日自动更新都会走双来源流程。网页的来源复选框会保存同样的选择。两种模式都需要当前已发布 Qlib 快照作为基线。没有 token、权限不足、网络失败或双来源差异时任务会失败并保留当前行情。

每次增量更新先读取 `trade_cal`（按上海时区一次拉取过去 90 天至未来 60 天并在进程内缓存超过一小时，避免触发 Tushare 低频限制），以 SSE 最近已发布盘后数据的开市日为目标，按回查日与新增交易日调用全市场 `daily` 与 `adj_factor`（自动分页，避免超出单次返回上限），并按日期区间调用 `index_daily` 获取指数基准。写入前以本地基线快照重叠交易日的 `$factor` 锚定 Tushare `adj_factor` 比例，将价格换算为 `raw_price × $factor`、成交量换算为 `vol（手）÷ $factor`、`amount` 保持千元，与 `investment_data` 的 Qlib 口径保持一致。临时目录从当前快照复制而来，行情文件按目标交易日索引对齐写入并跳过已退市证券，`instruments/*.txt` 保持制表符（`\t`）分隔。校验交易日历、股票池和行情文件通过后，才按现有的原子指针切换流程发布。

Tushare 的盘后数据可能修订，因此每次有新交易日时还会回查最近 3 个已发布交易日，再写入新增日期。回查只替换 API 返回的有限值，停牌缺失会保留基线值。其他历史日期不会被静默覆盖。需要更长窗口的回查或全量修订时，应先生成新的完整基线来源，再切换 `market.providers`，避免不同来源在同一日期无记录地混拼。更新期间仍复用回测锁、请求文件、失败恢复和旧快照清理逻辑。

自动更新仍由现有 worker 或独立 `quant-seed-update.service` 执行。开启 `market.auto_update` 或网页开关后，每天在 `update_time` 运行一次，失败、上游未发布或回测占用时按 `retry_count` 和 `retry_interval_minutes` 重试。网络凭证只在 worker 进程内读取，日志和 `last_auto` 只保存结果，不保存 token。

## 其他行情 API 的后续设计

- **来源隔离**。每个任务选择一个来源，`dual` 由 GitHub 全量包校验 Tushare 增量候选。接入其他来源前确认权限、速率、单位、更新时间及历史修订规则。凭证只由更新进程从环境或受限文件读取，日志、界面、策略 JSON 和归档不含密钥。禁止在网页提交 Python 路径或任意 URL。
- **增量与修订**。增量候选从只读基线复制，按交易日追加并回查最近交易日。双来源校验按来源、证券、交易日和字段比较，差异记录到任务状态并阻断发布。完整校验和原子切换完成后才推进当前指针。
- **统一口径**。标准化证券代码和交易日，保留获取时间、可用时间、原始价格、成交量（股）、成交额（元）、复权因子及其方向。停牌、缺失、未上市分开标记。证券状态、公司行动、指数行情和历史成分分别存储，避免使用未来成分。先核对与现有快照的重叠样本，再按同一约定生成 Qlib 数据，防止重复复权或单位放大。
- **发布与复现**。增量到达后，在临时目录构建新的完整逻辑快照。若采用文件共享，写入前先复制受影响文件。若支持多来源同日版本，先将快照键扩展为来源、交易日和修订号，并兼容历史日期键。不同来源间禁止无记录地混拼或自动替补。回测继续读取已发布快照。
- **盘中行情另行处理**。实时订阅写入独立缓存，记录交易所时间、接收时间和断线缺口。盘后对账、补齐和校验后再进入日线发布流程。盘中报价不能直接覆盖历史回测输入。

## 版本计划

v0.6.3 增加快照差异检查、历史修订提示与指定历史版本的重新下载与恢复。v0.6.4 已加入可在网页开关的每日自动更新（默认 22:00，间隔 1 小时重试 1 次）和空间估算与告警。v0.6.5 接入首个增量日线 API，先验证和全量数据的对齐情况。
