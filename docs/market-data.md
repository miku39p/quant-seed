# 行情来源与本地快照

v0.6.1 将本地数据、行情来源和检查结果集中到「数据管理」。v0.6.2 接入 GitHub 全量日线包。现在可以手动检查和更新，后文的增量 API、盘中行情、自动清理和回滚属于后续设计。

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
  C --> Q[新任务固定快照路径]
  Q --> R[Qlib 回测与结果归档]
  R --> H[按归档版本核对历史结果]
  S --> H
```

策略只读本地 Qlib 数据，回测过程中不发网络请求。更新进程与回测共用运行锁，旧版本独立保留。单机采用文件和进程锁，无需新增数据库或消息队列。

## 当前接口与文件

| 位置 | 职责 |
| --- | --- |
| [providers/base.py](../src/ashare_quant/data/providers/base.py) | 定义来源标识、显示名称、更新方式、版本描述及进度回调 |
| [providers/github.py](../src/ashare_quant/data/providers/github.py) | 读取发布信息，流式下载、校验摘要和受限解压 |
| [manager.py](../src/ashare_quant/data/manager.py) | 接收单个手动请求，协调锁、进度、切换及中断恢复 |
| [snapshot.py](../src/ashare_quant/data/snapshot.py) | 解析默认和历史版本，统计占用，校验候选目录 |
| [market.js](../src/ashare_quant/web/static/market.js) | 展示版本、剩余磁盘、上次检查、当前阶段和失败原因 |
| `state/market/` | 当前请求、最近一次任务状态、文件锁，不保存令牌 |
| `data/qlib/<日期>/` | 每份快照包含 `calendars/`、`instruments/`、`features/`。程序下载的版本另有 `source.json` |
| `data/qlib/current.json` | 当前版本、来源、压缩包字节数与 SHA-256、安装时间和交易日数。初始无此文件时兼容 `2026-12-14` |

`GET /api/market` 只读本机状态。向同一路径提交 `{"action":"check"}` 或 `{"action":"update"}`，服务接受后返回 202，页面在任务期间轮询。只接受已注册的服务端来源，不接收下载 URL、目录、命令或凭证。任务完成前重复提交会返回 409。工作台要求同源请求和专用请求头，远程访问仍需 [Cloudflare Access](web.md)。

## 检查与更新

1. 「检查更新」调用 [GitHub 最新正式发布接口](https://docs.github.com/en/rest/releases/releases#get-the-latest-release)，读取 [investment_data](https://github.com/chenditc/investment_data/releases) 中的日期标签和 `qlib_bin.tar.gz` 信息。页面标明上次检查时间，远端版本以当时为准。
2. 「立即更新」会重新检查。只安装比当前交易日历末日更晚的版本。同日重发或历史修订暂不自动替换。更新和行情检查、回测互斥。已有任务占用运行锁时更新会提示稍后重试。更新期间新提交的回测进入队列。
3. 在 `data/qlib/.incoming-*` 下准备候选快照。下载前要求可用空间至少为压缩包的 2.5 倍加上 `resources.min_free_disk_mb`，默认预留 1,024 MiB。下载和解压过程中继续检查。按 550 MiB 的包估算，开始前约需 2.34 GiB 的空闲空间。成功后仅保留解压数据和元信息，每次全量更新都会增加磁盘占用。
4. 核对长度和 SHA-256。下载与解压数据分别限 2 GiB，仅允许预期的 Qlib 目录与文件，拒绝链接、路径越界和异常成员。检查交易日历严格递增、旧日期完整衔接、末日匹配、未来日历可用、股票池清单可读、默认基准最近两天有收盘价，以及证券清单内七个关键字段的文件长度和日历偏移。逐日缺失、成分准确性和历史修订另用「行情检查」或外部来源核对。
5. 校验通过后在同一文件系统内重命名快照目录，原子替换指针。下载失败、空间不足或校验失败时保留旧数据。服务重启时清理未发布的临时目录，标记中断。点「重试更新」从头下载。若中断发生在目录发布后、指针切换前，重试时核对来源与摘要记录并重新校验目录。同名未知目录不会被覆盖。
6. 网页任务在入队时固定绝对路径，归档记录快照名。若填写表单期间切换了版本，提交时提示刷新。旧回测核对和切换基准使用归档日期的快照。复用参数、重试回测属于新任务，使用当前版本。命令行 `backtest --data <目录>` 可指定版本。用 `serve --data <目录>` 固定工作台后禁用网页更新，历史核对也只使用这个目录。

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

请在没有运行中任务时重启。附加配置设置 `QUANT_SEED_EXTERNAL_UPDATER=1`。独立进程不监听网络端口，按需访问 GitHub，仅可写入项目内的行情目录、更新状态目录和运行锁。服务随机器启动，下载仍需手动触发。页面显示离线时用 `systemctl status quant-seed-update.service` 查看状态。

## 后续接入行情 API

- **来源隔离**。在 `providers/` 新增适配器，例如 Tushare、AKShare 或券商日线接口，在服务端注册。接入前确认权限、速率、单位、更新时间及历史修订规则。凭证只由更新进程从环境或受限文件读取，日志、界面、策略 JSON 和归档不含密钥。禁止在网页提交 Python 路径或任意 URL。
- **增量与修订**。扩展当前以压缩包为中心的 `Release`，使下载大小和摘要按来源可选。给 `prepare` 传入只读基线和目标交易日。按交易日历从上次成功位置增量拉取，并回查最近若干交易日。按来源、证券、交易日和修订版本去重，分批限速、重试和记录缺口。完整校验和发布后才推进进度。
- **统一口径**。标准化证券代码和交易日，保留获取时间、可用时间、原始价格、成交量（股）、成交额（元）、复权因子及其方向。停牌、缺失、未上市分开标记。证券状态、公司行动、指数行情和历史成分分别存储，避免使用未来成分。先核对与现有快照的重叠样本，再按同一约定生成 Qlib 数据，防止重复复权或单位放大。
- **发布与复现**。增量到达后，在临时目录构建新的完整逻辑快照。若采用文件共享，写入前先复制受影响文件。若支持多来源同日版本，先将快照键扩展为来源、交易日和修订号，并兼容历史日期键。不同来源间禁止无记录地混拼或自动替补。回测继续读取已发布快照。
- **盘中行情另行处理**。实时订阅写入独立缓存，记录交易所时间、接收时间和断线缺口。盘后对账、补齐和校验后再进入日线发布流程。盘中报价不能直接覆盖历史回测输入。

## 版本计划

v0.6.3 增加快照差异检查、历史修订提示与手动回滚。v0.6.4 加入可关闭的定时更新和清理预览，保护当前、排队任务及历史归档引用的版本。v0.6.5 接入首个增量日线 API，先验证和全量数据的对齐情况。
