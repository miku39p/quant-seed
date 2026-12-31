# A 股量化研究项目

个人 A 股量化研究项目：基于 Qlib 和本地日频数据做单策略、组合与多方案回测，并提供网页工作台，覆盖因子管理、每日选股和模拟盘。

- 整理 A 股数据，检验市场假设，用包含交易成本和现实约束的回测评估策略。
- 记录实验过程，避免未来数据泄漏，保证结果可复现。

本项目用于研究与学习，不构成投资建议，也不连接实盘账户或自动下单。

## 当前状态

v2.0.2。使用 Python 3.11 或 3.12，Qlib 以 `refs/qlib` 子模块的固定提交接入（开发环境 editable 安装，发布环境安装编译好的 wheel）。

## 快速开始

需要 Git、uv、C++ 编译器和对应 Python 版本的开发头文件。在项目根目录执行：

```bash
git submodule update --init refs/qlib
uv sync --locked
uv run quant-seed backtest --config configs/strategies/momentum.json --start 2023-01-01 --end 2026-12-14
```

回测默认跟随 `data/qlib/current.json`，没有指针时使用 `data/qlib/2026-12-14`。`--data` 可指定固定目录，`--cash` 默认 100 万元。股票池、仓位、调仓周期和信号参数写在 JSON 配置中。首次运行前需要准备行情数据，见[本地数据](#本地数据)。

启动网页工作台：

```bash
uv run --locked quant-seed serve
```

然后打开 [本机工作台](http://127.0.0.1:8765)。远程访问和部署见 [网页使用说明](docs/web.md)。

## 网页工作台

网页与命令行共用回测引擎，同一工作目录串行执行。关闭网页后，已提交的任务继续在服务端运行。主要功能如下，细节见 [网页使用说明](docs/web.md)。

- **[研究总览](docs/web.md#研究总览)** 集中查看待复核日报、模拟预警、候选策略、组合验证和模拟跟踪。从列表直达对应记录，可按状态筛选和搜索。
- **回测管理** 分为普通回测和稳健性分析。新建普通回测只选一个区间，每次最多 6 个方案，每个最多 8 个策略。历史记录可改名、备注和收藏。
- **[稳健性分析](docs/web.md#稳健性分析)** 从已完成方案的「•••」菜单发起。可单独比较多个时间区间，也可组合参数敏感性与压力测试，查看收益分布、个股盈利集中度和调整后夏普比率，锁定选参依据后查看样本外表现。实验记录独立于回测明细保存。
- **因子管理**：单因子检验、多因子相关性、因子实验、[AI 选因子](docs/web.md#ai-选因子)、[候选管理](docs/web.md#候选管理)、[自动筛选](docs/web.md#自动筛选)、[每日研究](docs/web.md#每日研究)、[市场状态](docs/web.md#市场状态与分阶段分析)和策略库说明；在「AI 选因子」中可配置接口和密钥、获取模型列表或手填模型名。AI 生成的新公式先进入候选管理，经自动筛选追溯和人工确认后才入库用于回测、每日选股和模拟盘，并可按上涨/下跌/震荡/恐慌等市场状态分阶段对比因子与回测表现。可在网页上拼接自定义因子，检验完成后自动归档，可筛选、收藏、复用参数并跨区间对比。自定义因子也可以收藏。
- **风控管理**：保存账户风控和信号风控预设，供回测和模拟盘选用。
- **[策略组合](docs/web.md#策略组合)** 从已入库且通过筛选的策略中自动生成组合，按日收益相关性过滤，在样本内排名。仅验证第一名，样本外通过后可手动启动模拟跟踪。
- **[组合资金分配](docs/web.md#组合资金分配)** 在一个方案内添加多个策略后可选固定权重、波动率倒数或最小方差。在「策略贡献」按调仓日查看权重、样本与相关性，或生成三种方式的对比回测。每日选股和模拟盘沿用分配设置。
- **分析**：个股盈亏、组合策略贡献。
- **每日选股**：基于已完成的回测生成信号记录，可手动或按间隔自动生成。
- **模拟盘**：绑定信号记录的独立空仓账户，逐日推进，对照基准，并可按同区间重跑回测。
- **[候选策略跟踪](docs/web.md#候选策略跟踪与预警)** 在候选管理中确认通过筛选的入库方案，创建每日选股和模拟账户。按滚动窗口跟踪超额收益、回撤、成交和费用偏差，逐条复核预警。
- **数据管理**：检查行情覆盖，一键更新或定时更新（默认北京时间 22:00）。行情来源和更新机制见 [行情来源与本地快照](docs/market-data.md)。

## 回测

回测统一使用 `backtest`，指定配置文件和回测区间（起止日期或重复的 `--period`）。输出到 `runs/<运行编号>/`，包括原始配置 `input.json`、生效参数 `config.json` 和执行状态 `manifest.json`。

```bash
uv run --locked quant-seed backtest --config configs/strategies/compare.json --start 2025-01-01 --end 2025-12-31 --cash 1000000 --benchmark SH000905 --data data/qlib/2026-12-14
```

- **基准**：`--benchmark` 指定归档基准，默认沪深 300（`SH000300`），另支持中证 500（`SH000905`）、中证 800（`SH000906`）、中证 1000（`SH000852`）和中证全指（`SH000985`）。可用的指数净值曲线随回测归档。网页「收益走势」中可直接切换基准。历史回测可用[补录命令](docs/market-data.md#补录回测基准)添加缺少的曲线。选择前请留意[基准行情覆盖](docs/web.md#回测基准)。
- **多时间段**：重复传入 `--period 开始 结束`（与 `--start`、`--end` 互斥），每段账户从初始资金和零持仓开始，结果汇总到 `periods.csv`。

  ```bash
  uv run --locked quant-seed backtest --config configs/strategies/compare.json \
    --period 2024-01-01 2024-12-31 --period 2025-01-01 2025-12-31 \
    --cash 1000000 --export-html
  ```

- **报告**：默认只保存 CSV 和 JSON。加 `--export-html` 生成单账户的 `cases/<方案键>/report.html` 和多方案的 `comparison.html`，网页中也可按需导出。
- **输出与指标口径**：各文件含义、绩效指标的计算方法和 `--hash-snapshot` 见 [回测输出与绩效口径](docs/backtest-assumptions.md#回测输出与绩效口径)。

### 清理历史回测

`uv run quant-seed clean --dry-run` 预览，`uv run quant-seed clean` 执行删除。规则见 [configs/runtime.json](configs/runtime.json)：保留最近 5 次已结束的回测，7 天内的回测不删。收藏或在运行目录下新建空文件 `.keep` 可长期保留；`auto_clean` 默认关闭。运行中、缺少状态文件的目录会跳过。

## 交易成本

成本由 [configs/runtime.json](configs/runtime.json) 的 `trading` 统一设置，每项按命令行、项目配置、程序默认值的顺序取值。运行目录的 `config.json` 记录实际值。临时关闭滑点可加 `--slippage-bps 0`。

| trading 字段 | 命令行 | 项目配置 | 程序默认值 | 含义 |
| --- | --- | ---: | ---: | --- |
| `open_cost` | `--open-cost` | 0.0005 | 0.0005 | 买入综合费率 |
| `close_cost` | `--close-cost` | 0.0015 | 0.0015 | 卖出综合费率 |
| `min_cost` | `--min-cost` | 5 | 5 | 单笔成交最低费用，单位为元 |
| `slippage_bps` | `--slippage-bps` | 10 | 10 | 单边滑点，1 个基点等于 0.01% |
| `min_slippage_ticks` | `--min-slippage-ticks` | 1 | 1 | 启用滑点时的最少档数，0 表示只按比例取整 |
| `max_participation` | `--max-participation` | 0 | 0 | 前一交易日成交额的占比上限，取值 0 至 1，0 关闭 |

普通 A 股按 0.01 元一档模拟，单边滑点 10 个基点即 0.10%。成交额容量限制默认关闭，`--max-participation 0.01` 可开启。当前数据源的 `amount` 按千元读取，换用其他数据时请先核对单位。详见[成交假设](docs/backtest-assumptions.md)。

## 策略

| 配置文件 | 回测内容 |
| --- | --- |
| [momentum.json](configs/strategies/momentum.json) | 20 日动量 |
| [reversal.json](configs/strategies/reversal.json) | 10 日反转 |
| [double_ma.json](configs/strategies/double_ma.json) | 5 日和 20 日双均线强度 |
| [combined.json](configs/strategies/combined.json) | 一个账户内合并 60% 动量和 40% 双均线强度 |
| [allocation.json](configs/strategies/allocation.json) | 同一组动量和双均线策略，对比固定 60/40、波动率倒数和最小方差 |
| [compare.json](configs/strategies/compare.json) | 分别回测动量、双均线强度和两者的组合 |
| [compare_universes.json](configs/strategies/compare_universes.json) | 在沪深 300、中证 500 对比同一动量策略 |

| 策略名 | 排名分数 |
| --- | --- |
| `momentum` | 回看期内的涨幅 |
| `reversal` | 回看期内涨幅的相反数 |
| `double_ma` | 短均线除以长均线再减一，要求长窗口内收盘价齐全。按强度排序，不要求发生金叉 |
| `low_volatility` | 日收益率样本标准差的相反数 |
| `volume_momentum` | 上涨时将涨幅乘以短期均量与回看期均量之比，下跌时沿用原收益率 |
| `volume_ratio` | 近 5 日均量除以长期均量 |
| `ma_deviation` | 收盘价除以长期均线再减一 |
| `amplitude` | 回看期内日振幅均值的相反数 |
| `multi_factor` | 对动量、低波动和均线偏离的当日截面排名百分位取等权平均 |
| `rsv` | 收盘价在回看期高低区间中的位置 |
| `rank` | 收盘价在回看期自身收盘价中的分位 |
| `corr` | 回看期内收盘价与成交量对数的相关系数 |
| `sump` | 回看期内上涨幅度占绝对涨跌幅的比例 |
| `beta` | 回看期收盘价线性斜率除以当日收盘价 |
| `kmid` | 当日收盘价相对开盘价的涨跌幅 |

### 新增策略

1. 在 [strategies](src/ashare_quant/strategies/) 下复制 `momentum.py` 为 `my_signal.py`，保留 `class Strategy(EqualWeightStrategy)`。以下划线开头的辅助模块会被忽略。
2. 实现 `description(args)` 描述选股逻辑；用 `fields(args)` 声明额外的 Qlib 表达式，只能引用信号日及之前的数据；用 `score(sample, args)` 返回以股票代码为索引的分数，分数越大越优先，缺失或非有限分数会被剔除，并列时按代码排序。
3. 在配置的 `strategies` 中填写 `"name": "my_signal"`。策略会被自动发现，可在「因子管理」或用 `quant-seed factor --signal my_signal` 检验。
4. 同名的展示 JSON（如 [momentum.json](src/ashare_quant/strategies/momentum.json)）控制网页参数表单和说明，计算仍由 Python 的 `score()` 完成。新增或修改策略文件无需重启服务，修改共用基类后需要重启。只在策略目录放置可信代码，加载时会导入 Python 模块。
5. 修改 Schema 后运行 `uv run python -m ashare_quant.config > docs/config/config.schema.json` 同步编辑器配置。

因子研究默认逐日调用 `score()`。只有当每行分数仅依赖该行字段和策略参数时，才可在 `@staticmethod` 下方加 `@rowwise`，允许研究引擎一次传入多个交易日。复制 `momentum.py` 编写截面排名、标准化或依赖股票代码的策略时，请移除该标记，参见 `multi_factor.py`。

所有策略共用调仓、成交、账户和报告流程。改变权重或下单规则时，需相应扩展[交易逻辑](src/ashare_quant/portfolio.py)。

## 开发与发布

在初始化子模块的工作目录执行以下检查。测试使用本地合成行情，无需下载行情或配置外部服务。前端测试在本地手动运行，需要 Node.js。

```bash
uv sync --locked
uv run --locked ruff check
uv run --locked python -m unittest discover -s tests -t . -v
node --test tests/*.mjs
```

[持续集成](.github/workflows/ci.yml)在推送分支和提交拉取请求时，仅使用 Python 3.12 运行 Ruff 和 Python 单元测试。Ruff 检查导入、语法、未定义名称、未使用变量和部分常见逻辑错误，跳过 Qlib 子模块及运行目录。单独验证一个模块可运行 `uv run --locked python -m unittest tests.test_market -v`。

浏览器性能复测见[前端交付和切页复测](docs/frontend-delivery.md)及[前期实验和指标口径](docs/frontend-performance.md)。可用 Playwright 和无头 Chromium 对比多个本地 Git 提交的页面耗时、请求取消、大列表渲染和轮询内存。测试使用合成响应，无需切换分支或连接业务数据库。

复测后端性能时，用同一份行情快照和依赖环境运行[基准脚本](scripts/benchmark.py)。脚本在临时目录中测量沪深 300 单因子检验、三因子相关性、每日调仓的动量回测和 5 万条合成任务的队列查询。输出为耗时中位数和结果摘要，计时不含生成测试任务和计算摘要的时间。

```bash
uv run --locked python scripts/benchmark.py --config configs/strategies/compare.json --data data/qlib/2026-12-14 --start 2025-01-01 --end 2025-12-31
```

可选的 `--config` 会对比同一区间内各方案独立加载和复用行情的耗时，结果摘要不一致时会报错。信号样本和成交行情仅在同一快照和区间内复用，按数据表估算各缓存最多 32 MiB，交易账户和费用计算保持独立。回测和模拟盘均按证券代码顺序估值，跨进程复测无需再固定 `PYTHONHASHSEED`。与旧版本相比，浮点数末位可能变化。

发布前先提交主仓库和子模块的改动，确保两个工作区干净，再执行 `uv run --locked python scripts/build_release.py`。发布包的构建和验证可在本地手动执行。普通 `uv build` 不会锁定定制的 Qlib。构建产物为 `dist/quant-seed-版本-提交号/`，详见[发布安装与验证](docs/references/qlib.md#发布安装与验证)。

依赖锁文件 `uv.lock` 由 uv 自动生成，改依赖后用 `uv lock` 更新，不要手动编辑。

## 本地数据

- 初始导入目录 `data/qlib/2026-12-14/`，包含 `calendars/`、`instruments/` 和 `features/`。之后通过网页或更新进程下载的版本保存在 `data/qlib/<发布日期>/`，当前启用版本见 `data/qlib/current.json`。
- 原始压缩包来自 [chenditc/investment_data 2026-12-14 发布](https://github.com/chenditc/investment_data/releases/download/2026-12-14/qlib_bin.tar.gz)，不随项目保存。SHA-256 为 `3c69aa49f12f63ec58045e073d2cf14ed6ee7eb42745e21b10cef03c2db20ac3`。手动解压时去掉外层 `qlib_bin/`。
- 初始包日历覆盖 2000-01-04 至 2026-12-14，共 6,530 个交易日。后续快照以包内 `calendars/day.txt` 为准。价格复权口径、历史状态与公司行动覆盖仍待评估。
- `data/` 和 `state/` 由 Git 忽略。当前启用的快照见网页「数据管理」。

## 项目文档

- [网页使用说明](docs/web.md)：本机使用、回测管理、因子管理、风控、数据管理、每日选股、模拟盘。
- [行情来源与本地快照](docs/market-data.md)：数据流、更新与空间管理。
- [回测假设与口径](docs/backtest-assumptions.md)：开盘成交近似、动量基线规则、输出文件与绩效指标。
- [策略配置 v1](docs/config/README.md)：单策略、组合与多方案对比的配置格式。
- [Qlib 开发笔记](docs/references/qlib.md)：源码版本、本地开发和发布方式。
- [开发 TODO](TODO.md)、[系统架构](docs/architecture.md)、[文件结构](docs/file-structure.md)。

## 研究记录

每次实验至少记录研究假设、数据范围与来源、股票池、信号和调仓规则、交易成本、参数、样本内外划分，以及结果和局限。
