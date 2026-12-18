# A 股量化研究项目

一个用于探索 A 股量化投资的个人研究项目。目前项目处于起步阶段，暂不绑定某一种策略或交易风格；先搭建清晰、可复现的研究流程，再根据数据和回测结果逐步确定方向。

## 项目目标

- 获取并整理 A 股及相关市场数据。
- 研究市场特征、构造并检验投资假设。
- 使用包含交易成本和现实约束的回测评估策略。
- 记录实验过程，避免未来数据泄漏和结果不可复现。

本项目现阶段用于研究与学习，不构成投资建议，也不默认连接实盘账户或自动下单。

## 当前状态

使用 Python 3.11 和 Qlib 对[本地日频数据](https://github.com/chenditc/investment_data/releases/tag/2026-12-14)进行单策略、组合和多方案回测。开发环境以 editable 模式加载 `refs/qlib` 子模块。发布环境安装从该子模块指定提交编译的 wheel。

## v0.5.2 网页工作台

在 Linux 上完成下方开发环境准备后，运行 `uv run --locked quant-seed serve`，打开 [本机工作台](http://127.0.0.1:8765)。手机或电脑可通过受 Cloudflare Access 保护的现有 Tunnel 访问。外部域名需要显式配置，详见[网页使用与远程部署](docs/web.md)。

直接新建回测或复用历史参数，填写回测名称或留空自动命名，编辑组合策略和成本，查看进度、取消或重试任务。历史回测支持改名、备注和收藏。勾选方案可对比指标与参数差异，点击方案名可按日查看持仓和交易记录。网页与命令行共用回测引擎，同一工作目录串行执行。关闭网页后，已提交任务继续在服务端运行。

点击「历史回测 → 方案名 → 个股盈亏」，可查看总盈亏、已实现与期末浮动盈亏、完整交易胜率、盈亏比和平均持有时间。排行按全区间的含费盈亏金额排序，可搜索证券代码，查看加仓、减仓、清仓、分红和送转明细。分析复用已有整数股归档，无需重跑或额外保存结果。详见[交易分析口径](docs/web.md#个股盈亏)。

## 快速运行

准备好下方数据后，从项目根目录运行。首次安装需要 Git、uv、网络、C++ 编译器和 Python 3.11 开发头文件。

```bash
git submodule update --init refs/qlib
uv sync --locked
uv run quant-seed backtest --config configs/strategies/momentum.json --start 2023-01-01 --end 2026-12-14
```

回测统一使用 `backtest`。必填项是配置文件、开始日期和结束日期。可选的 `--data` 默认为 `data/qlib/2026-12-14`，`--cash` 默认为每个账户 100 万元。股票池、仓位、调仓周期和信号参数写在 JSON 中。

```bash
uv run quant-seed backtest --config configs/strategies/compare.json --start 2025-01-01 --end 2025-12-31 --cash 1000000 --data data/qlib/2026-12-14
```

交易成本由工作目录下的 [configs/runtime.json](configs/runtime.json) 中的 `trading` 统一设置。每项按命令行、运行配置、程序默认值的顺序取值。运行目录的 `config.json` 会记录实际值、价格最小变动单位和规则版本。临时关闭滑点可加 `--slippage-bps 0`。

| trading 字段 | 命令行 | 项目配置 | 程序默认值 | 含义 |
| --- | --- | ---: | ---: | --- |
| `open_cost` | `--open-cost` | 0.0005 | 0.0005 | 买入综合费率 |
| `close_cost` | `--close-cost` | 0.0015 | 0.0015 | 卖出综合费率 |
| `min_cost` | `--min-cost` | 5 | 5 | 单笔成交最低费用，单位为元 |
| `slippage_bps` | `--slippage-bps` | 10 | 10 | 单边滑点，1 个基点等于 0.01% |
| `min_slippage_ticks` | `--min-slippage-ticks` | 1 | 1 | 启用滑点时的最少档数，0 表示只按比例取整 |
| `max_participation` | `--max-participation` | 0 | 0 | 前一交易日成交额的占比上限，取值 0 至 1，0 关闭 |

普通 A 股按 0.01 元一档模拟。单边滑点 10 个基点即 0.10%，开盘 10.00 元时模拟买入 10.01 元、卖出 9.99 元。每股滑点四舍五入到分，启用时默认至少一档，受涨跌停价约束。模拟成交价为原价口径，见 `fills.csv` 的 `price_cny`。每笔费用按成交额乘费率计算后四舍五入到分。

成交容量限制默认关闭。加上 `--max-participation 0.01` 可将每只证券每日的买卖成交金额限制在前一交易日成交额的 1% 以内。开启后，前日成交额缺失或非正时跳过该笔。这个比例是研究假设，未模拟开盘排队。当前数据源的 `amount` 按千元读取。换用其他数据时请先核对单位，或用 `--max-participation 0` 关闭。详见[成交假设](docs/backtest-assumptions.md)。

| [配置文件](configs/strategies/) | 回测内容 |
| --- | --- |
| `momentum.json` | 20 日动量 |
| `reversal.json` | 10 日反转 |
| `double_ma.json` | 5 日和 20 日双均线强度 |
| `combined.json` | 一个账户内合并 60% 动量和 40% 双均线强度 |
| `compare.json` | 分别回测动量、双均线强度和两者的组合 |
| `compare_universes.json` | 在沪深 300、中证 500 对比同一动量策略 |

每次运行输出到 `runs/<运行编号>/`，原始配置为 `input.json`，实际生效的参数和版本为 `config.json`，执行状态为 `manifest.json`。

## 多时间段回测

在「新建回测 → 回测区间」点「＋ 添加区间」，也可以先选一个跨年的范围，再点「按自然年拆分」。一次提交只生成一条历史记录。点「查看区间汇总」比较每段各方案的净收益、沪深 300 收益、超额收益和最大回撤。点方案名可查看该段的持仓、成交和个股盈亏。详见[多时间段回测说明](docs/web.md#多时间段回测)。

命令行可重复传入 `--period`，与 `--start`、`--end` 互斥。下面的命令依次运行 2 个区间 × 3 个方案，每个账户从 100 万元现金、零持仓开始，调仓周期重新计时。

```bash
uv run --locked quant-seed backtest --config configs/strategies/compare.json \
  --period 2024-01-01 2024-12-31 \
  --period 2025-01-01 2025-12-31 \
  --cash 1000000 --export-html
```

多区间结果汇总到运行目录下的 `periods.csv`，每行对应一个区间的一个方案。账户明细按输入顺序存入 `cases/<方案键>/p1/`、`p2/` 等子目录。加上 `--export-html` 后，从 `comparison.html` 可进入各段的账户报告。部分账户失败时仍保留成功结果和失败原因。

## 查看回测报告

默认只保存 CSV 和 JSON。在网页中点击「查看对比报告」或进入账户查看报告，可以按需打开和下载 HTML，无需重新回测。导出的页面内含图表数据，交互曲线需要浏览器启用 JavaScript。

单区间回测的报告结构如下。命令行加 `--export-html` 后会同时保存离线页面。

- 单个账户打开 `cases/<方案键>/report.html`。切换累计收益和回撤，拖动时间轴查看指定交易日，再往下查看月度热力图、个股盈亏排名、分年收益、期末持仓与最近交易记录。
- 多个方案全部成功后，打开运行目录下的 `comparison.html`。勾选曲线、查看分项指标、切换热力图的方案。点击方案名可查看独立账户，跳转时需保留 `cases/` 的相对位置。
- 各账户的指标保存在 `metrics.json`。多方案另在运行目录生成 `comparison.csv`、`equity.csv` 和 `monthly.csv`，分别记录综合指标和分年收益、各账户与基准的每日净值、按方案和月份排列的收益。

每次回测会记录主仓库提交和工作区状态、项目源码与依赖锁摘要。每个成功方案的 `manifest.json` 条目含输入数据摘要。若要额外核对完整快照，可在回测命令后加 `--hash-snapshot`，程序会读取快照下的行情、交易日历和成分文件，耗时随文件数量增加。

修改 `refs/qlib/qlib/` 下的 Python 文件后，重新运行回测即可生效。修改 Cython 扩展后需要[重新编译](docs/references/qlib.md#本地开发)。

## 清理历史回测

在项目根目录运行 `uv run quant-seed clean --dry-run`，预览待删除的目录和预计释放空间。确认后，运行 `uv run quant-seed clean` 会永久删除符合条件的整个回测目录。可在两条命令中加上 `--days 14`，只为本次操作指定保留天数。

默认规则见 [configs/runtime.json](configs/runtime.json)。

- `days: 7` 只清理启动至今超过 7 天的回测，按运行编号里的 UTC 时间计算。
- `keep_latest: 5` 始终保留最近 5 次已结束的回测。要长期保留某次结果，在网页点「收藏」，或在对应的 `runs/<运行编号>/` 下新建空文件 `.keep`。
- `auto_clean: false` 默认只手动清理。改为 `true` 后，每次回测通过配置和数据准备阶段时自动清理一次。没有回测时不会触发，也无需后台任务。

手动和自动清理都只处理能核对运行编号、方案和结束状态的目录，包括已结束但有失败的回测。运行中、缺少状态文件的旧目录和状态异常的目录会跳过。

## 新增策略

| 策略名 | 排名分数 |
| --- | --- |
| `momentum` | 回看期内的涨幅 |
| `reversal` | 回看期内涨幅的相反数 |
| `double_ma` | 短均线除以长均线再减一，要求长窗口内收盘价齐全。按强度排序，不要求发生金叉 |

新增等权选股策略时，在 [strategies](src/ashare_quant/strategies/) 下复制 `momentum.py` 并改名为 `my_signal.py`，在配置的 `strategies` 中填写 `"name": "my_signal"`。文件名采用 Python 标识符，以下划线开头的辅助模块会被忽略。

1. 保留 `class Strategy(EqualWeightStrategy)`，用 `description(args)` 描述报告中的选股逻辑。
2. 用 `fields(args)` 声明额外的 Qlib 表达式。框架提供 `close`，选股只能引用信号日及之前的数据。
3. 在 `score(sample, args)` 返回以股票代码为索引的分数序列。分数越大越优先，缺失或非有限分数会被剔除。并列时按代码排序。
4. 默认继承正整数参数 `lookback`。要换参数与预热期，参考 [double_ma.py](src/ashare_quant/strategies/double_ma.py) 的 `parameters` 和 `history`。
5. 运行时自动发现策略。用 `uv run python -m ashare_quant.config > docs/config/config.schema.json` 同步编辑器 Schema。

### 工作台自动生成参数表单

工作台按 `Strategy.parameters` 生成控件，支持整数、小数、文本、布尔值和枚举。参数名、类型和范围在 Python 里定义，`count` 已用于持股数。可在同目录添加同名的展示文件，例如 [momentum.json](src/ashare_quant/strategies/momentum.json)。

```json
{
  "title": "动量",
  "description": "优先买入回看期内涨幅最大的股票。",
  "parameters": {
    "lookback": {"title": "回看天数", "default": 20}
  }
}
```

顶层可设置 `title` 和 `description`，每个参数可设置 `title`、`description` 和 `default`。工作台和新生成的回测报告共用顶层 `title`。省略展示文件或名称留空时，显示文件名去掉扩展名后的策略标识，例如 `momentum`。已归档的报告保留回测时的名称。JSON 中的默认值须符合 Python 的参数约束，提交后按实际填写的值保存。命令行的 [回测配置](configs/strategies/) 仍要填写完整参数。

「新建回测」和修改参数页面打开时读取策略，页面可见时每 5 秒检查一次。添加或修改策略文件和展示 JSON 后无需重启网页服务。修改共用基类或导入的依赖后需重启服务。只在策略目录放置可信代码，加载列表时会导入 Python 模块。

三种策略共用调仓、成交、账户和报告流程。改变权重或下单规则时，需相应扩展 [交易逻辑](src/ashare_quant/portfolio.py)。开发环境下执行 `uv run --frozen python -m unittest discover -s tests -v` 可运行无需行情的测试。

## 构建发布包

开发环境执行 `uv run --frozen python scripts/build_release.py`。将生成的 `dist/quant-seed-版本-提交号/` 整个目录复制到兼容的目标机器。请使用该脚本构建正式版本，普通 `uv build` 不会为主程序锁定定制 Qlib。详见[发布安装与验证](docs/references/qlib.md#发布安装与验证)。

## 沪深 300 动量基线

1. 快速运行示例从 2023 年首个交易日开始，每 20 个交易日调仓一次，结束于 2026-12-14。按前一交易日的沪深 300 成分选股，首次调仓使用区间前的数据预热。
2. 用信号日的 Qlib 收盘价除以 20 个交易日前的收盘价再减一。排除两端缺价或非正的证券，取涨幅最高的 10 只，同分按代码排序。有效候选不足时中止。
3. 以账户总值的 95% 等权分配，按信号日收盘价算出目标数量，与实际持仓相减。下个交易日开盘按还原的原价和整数股模拟先卖后买，买单按排名依次执行。未成交部分到期，下一次调仓重新计算。
4. 按交易板块、日期、方向和调整因子估算普通交易日的价格限制与申报数量。开盘价、前收或因子无效时拒单。滑点计入成交价，费用单独扣除。缺少有效收盘价的持仓保留上次估值，新建仓使用成交价。
5. 以期初现金为净值基准，期末按持仓市值结算，保留未平仓头寸。基准使用数据包内 SH000300 的收盘价变化。策略与指数的分红口径可能不同。

[开盘成交与数据质量评审](docs/backtest-assumptions.md)列出了 Qlib 的职责、规则依据和核对步骤。当前快照缺少逐日证券状态，无法准确还原风险警示、新股例外和退市处置。分红和送转按复权因子推算，未核对公告，未还原历史税费。详见[样本覆盖初查](docs/data-source-evaluation.md)。

| CSV 文件 | 内容 |
| --- | --- |
| `coverage.csv` | 每个信号日的成分数、有效收盘数、缺价数和缺价证券代码 |
| `targets.csv` | 合并后的目标证券、前收参考价和目标权重 |
| `contributions.csv` | 合并前各策略的数组下标、名称、排名、分数和权重贡献 |
| `orders.csv`、`fills.csv` | 全部委托与有成交的委托。`reference_cny` 是滑点前的开盘参考价，`price_cny` 是实际模拟成交价。`requested_shares` 是按板块规则取整后的委托股数，`filled_shares` 是成交股数，均为整数股，成交金额 `value` 等于成交股数乘以 `price_cny`。`cost` 是该笔费用，已四舍五入到分，现金按它扣除。这些文件不含带 `_adj` 的列（自规则 `cn-open-v5` 起删除），`factor` 列为当日复权因子。`status` 标记足额、缩量或未成交，`reason` 说明原因。记录成交前后现金、滑点成本、前日成交额和本次限额 |
| `positions.csv` | 每日持仓股数 `shares`（整数股）、收盘估值价 `price_cny`、含买入费用的每股成本 `cost_per_share`、市值及占总资产的比例。`stale` 标记当日缺有效收盘价 |
| `actions.csv` | 根据复权因子变化推断的公司行动：送转倍数、每股税前分红、前后股数、参考价、分红现金和零碎股折现现金。未与公告核对，配股无法区分，不扣红利税 |
| `equity.csv` | 每日账户、净值、回撤和超额收益。`return` 为费用前收益率，`cost` 为当日费用率，`net_return` 与 `nav` 已扣费 |
| `monthly.csv`、`yearly.csv` | 每月、每年的策略净收益、基准收益、超额收益和实际交易日数 |

## 绩效指标口径

[指标模块](src/ashare_quant/metrics.py)从期初净值 1 开始，用含滑点和费用的每日账户总值计算收益和回撤。年化天数与无风险利率固定为 252 和 0%，记录在运行目录的 `config.json` 与各账户的 `metrics.json` 中。

| 指标 | 计算方法 |
| --- | --- |
| 年化收益 | 使用 Qlib 的 `risk_analysis` 复利模式，等于期末净值的 `252 / 交易日数` 次方减 1。样本不足 252 天时报告会提示 |
| 年化波动率、夏普比率 | 日净收益率样本标准差乘 √252。夏普比率用日均净收益率乘 252 再除以年化波动率 |
| 最大回撤、卡玛比率 | 每日净值除以截至当日的最高净值再减 1，取最小值。卡玛比率用年化收益除以最大回撤的绝对值 |
| 回撤恢复 | 取首次最深谷底之前最近的高点。`recovery_days` 从谷底算到首次收复高点，`drawdown_duration` 从高点算到恢复日，均按交易日差计算。尚未恢复时前者为空，后者算到期末 |
| 月度胜率 | 净收益严格大于零的月份数除以有交易日的月份数。月、年收益按期末净值相对于上期末计算，首尾期只计回测覆盖部分 |
| 超额收益 | 同一区间的策略净收益减沪深 300 收益。`excess_return` 用小数，`excess_pp` 用百分点 |
| 双边换手率 | Qlib 每日买卖成交金额合计除以前一日账户总值，首日用初始资金。日均值包含无成交日，累计值为各日之和 |

只有一个交易日时波动率为空。波动率为零时夏普比率为空，无回撤时卡玛比率为空。未定义的指标在 JSON 中为 `null`，在报告中显示为“—”或对应的恢复状态。

## 本地数据

- Qlib 数据根目录（`provider_uri`）为 `data/qlib/2026-12-14/`，包含 `calendars/`、`instruments/` 和 `features/`。
- [原始压缩包](https://github.com/chenditc/investment_data/releases/download/2026-12-14/qlib_bin.tar.gz)保存在 `data/raw/investment_data/2026-12-14/qlib_bin.tar.gz`。解压到上述根目录时去掉外层 `qlib_bin/`。
- SHA-256 为 `3c69aa49f12f63ec58045e073d2cf14ed6ee7eb42745e21b10cef03c2db20ac3`，与 GitHub 发布记录一致。
- 日历覆盖 2000-01-04 至 2026-12-14，共 6,530 个交易日。`all.txt` 收录 6,182 个标的代码，各标的起止日期不同。价格复权口径、历史状态与公司行动覆盖仍待评估。

`data/` 由 Git 忽略。在新环境中使用时需单独下载数据。

## 项目文档

[策略配置 v1](docs/config/README.md)说明如何用同一格式描述单策略、组合与多方案对比。

[架构设计草案](docs/architecture.md)记录原始方案及评审。当前基线复用 Qlib 的数据、交易执行、账户和持仓模块。

[文件结构设计](docs/file-structure.md)列出长期规划。当前实现主要在 [策略](src/ashare_quant/strategies/)、[回测入口](src/ashare_quant/cli.py) 和 [报告](src/ashare_quant/report.py)。

[开发 TODO](TODO.md)列出分阶段的模块、文件职责、依赖关系与验收条件，结合架构评审和复核意见安排实施顺序。

[Qlib 开发笔记](docs/references/qlib.md)记录源码版本、本地开发方式、阅读路径和待验证事项。

## 建议的研究流程

1. 明确研究问题和可检验的假设。
2. 获取数据并检查完整性、复权方式、停牌和退市股票覆盖等问题。
3. 构造信号，确保每个信号只使用当时可获得的信息。
4. 设计回测，纳入手续费、滑点、涨跌停、停牌及成交约束等因素。
5. 评估收益、回撤、换手、风险暴露和不同市场阶段的表现。
6. 做样本外验证、稳健性检查，并记录参数和数据版本。

## 可探索的方向

- 指数或行业轮动
- 多因子选股
- 趋势与动量
- 均值回归
- 事件驱动研究
- 风险控制与组合构建

这些只是候选方向，不代表项目已经选定其中任何一种。

## 项目结构（规划）

```text
.
├── configs/       # 项目配置
│   └── strategies/ # 单策略、组合与对比配置
├── docs/          # 设计文档与研究结论
├── data/          # 本地数据（通常不提交到版本库）
├── notebooks/     # 探索性分析
├── refs/qlib/     # Qlib 源码子模块
├── scripts/       # 构建发布包
├── dist/          # 本地构建产物，Git 忽略
├── src/ashare_quant/ # 可复用的研究与回测代码
├── tests/         # 数据处理和策略逻辑测试
├── runs/          # 每次实验的记录及可选离线报告
└── README.md
```

目录可以随着项目实际发展调整。原始数据、账户凭证和其他敏感信息不应提交到版本库。

## 研究记录建议

每次实验至少记录：研究假设、数据范围及来源、股票池定义、信号和调仓规则、交易成本假设、参数、样本内外划分，以及主要结果和局限。
