# 文件结构设计

v0.6 的[行情模块](market-data.md)位于 `src/ashare_quant/data/`。来源适配器在 `providers/`，更新调度在 `manager.py`，快照解析和校验在 `snapshot.py`。本地行情放在 `data/qlib/`，任务状态放在 `state/market/`。

v0.4.2 的 [网页工作台](web.md) 位于 `src/ashare_quant/web/`。`app.py` 提供 API 和页面，`static/` 负责浏览器交互，`jobs.py` 调度单个子进程，`resources.py` 检查资源限制，`results.py` 维护历史索引、备注和收藏，按需读取 `runs/` 生成报告。任务 SQLite 和文件锁保存在 Git 忽略的 `state/`。

本文为长期规划。当前版本由 `cli.py` 编排实验，`config.py` 校验输入，`backtest.py` 读取行情并运行 Qlib，`portfolio.py` 合并目标并记录订单，`metrics.py` 计算绩效和分期收益，`report.py` 核对账户并输出明细和报告。`report_view.py` 将共用的 `report.css`、`report.js` 和图表数据嵌入离线页面。策略目录下已有动量、反转、双均线强度、低波动、量价动量和多因子均衡六个示例。`research/` 负责生成未来收益标签、单因子检验和多因子相关性分析。Qlib 提供交易执行与账户管理，`scripts/build_release.py` 构建主程序和 Qlib 安装包。实际运行方法和产物见 [README](../README.md#快速开始)。

## 1. 顶层目录

```text
quant/
├── README.md                 # 项目说明与文档入口
├── pyproject.toml            # Python 项目、依赖与工具配置
├── .gitignore                # 本地数据、运行结果与凭证的忽略规则
├── .env.example              # 环境变量名称示例，不包含真实凭证
├── configs/                  # 可提交、可复用的实验配置
├── docs/                     # 架构、约定和人工撰写的研究结论
├── src/ashare_quant/         # 可复用的业务代码
├── notebooks/                # 临时探索与分析过程
├── tests/                    # 按业务模块验证关键行为
├── data/                     # 本地数据与快照
└── runs/                     # 按实验运行归档的结果
```

先采用一个 Python 包，各模块随功能实现展开，不提前创建空文件。示意树省略包初始化文件。依赖工具确定后，将相应的锁文件提交到根目录。

具体实施阶段、待办项及后续研究扩展文件见[开发 TODO](../TODO.md)。它沿用本文件的模块边界，将历史股票池安排在首次正式回测前，并在首个完整实验中交付基本报告。

## 2. 配置与文档

[策略配置 v1](config/README.md)统一使用 JSON 描述一个或多个独立方案。数据路径、起止日期和资金由回测命令传入。下方数据、股票池和规则目录保留为长期规划。

```text
configs/
├── runtime.json              # 交易成本、网页队列资源限制和清理规则
├── data/
│   └── daily.yaml            # 数据源、数据集、抓取范围
├── universes/
│   └── baseline.yaml         # 市场范围与股票池筛选条件
├── strategies/
│   ├── momentum.json          # 动量策略
│   ├── reversal.json          # 反转策略
│   ├── double_ma.json         # 双均线强度策略
│   ├── combined.json          # 组合策略
│   ├── compare.json           # 多方案对比
│   └── compare_universes.json # 跨股票池对比
└── rules/
    └── <ruleset_id>.yaml     # 交易规则数值、生效区间与官方依据

docs/
├── architecture.md           # 模块关系与执行流程
├── file-structure.md         # 本文：文件放哪里、由谁负责
├── data-contracts.md         # 字段、单位、时点与缺失值约定
├── backtest-assumptions.md   # 成交、估值、费用等模拟假设
└── research/                 # 人工整理的研究笔记与结论
```

运行命令中的相对路径从工作目录解析。加载时校验字段和未知参数，归档原始输入和实际生效配置。

交易规则的数据放在 `configs/rules/`；选择和执行规则的逻辑放在 `src/ashare_quant/rules/`。规则必须有生效区间，不能用一个当前规则文件覆盖全部历史。

## 3. 业务代码

```text
src/ashare_quant/
├── models.py                 # 跨模块交换的目标组合、订单、成交、账户快照
├── cli.py                    # 命令行参数与入口
├── exchange.py               # 开盘价格与数量、容量及资金约束
├── provenance.py             # 代码版本、输入数据和快照校验
├── cleanup.py                # 识别已结束的回测，预览或清理过期结果
├── data/
│   ├── providers/            # 每个供应商一个适配文件，选定后创建
│   ├── ingest.py             # 下载编排、增量获取、失败恢复
│   ├── normalize.py          # 数据源字段映射、单位和类型转换
│   ├── quality.py            # 主键、缺失、重复和异常检查
│   ├── storage.py            # Parquet 写入与 DuckDB 查询
│   ├── snapshots.py          # 不可变数据版本与文件清单
│   └── view.py               # 按决策时点提供受控数据视图
├── universe/
│   └── selection.py          # 按历史时点筛选证券
├── features/
│   ├── pipeline.py           # 特征计算编排与缓存键
│   └── price.py              # 价格与成交量类特征
├── strategies/
│   ├── base.py               # 策略输入、输出约定
│   └── baseline.py           # 首个简单基线策略
├── portfolio/
│   ├── constraints.py        # 权重、集中度与现金预留
│   └── orders.py             # 根据目标与实际账户生成差额订单
├── rules/
│   ├── registry.py           # 按证券属性与日期选择规则
│   ├── trading.py            # 可卖数量、数量单位与价格限制
│   └── fees.py               # 费用计算和舍入
├── backtest/
│   ├── engine.py             # 按交易日与事件顺序推进回测
│   └── execution.py          # 成交模型、部分成交与拒绝原因
├── accounting/
│   ├── ledger.py             # 现金、持仓与可卖数量的唯一更新入口
│   ├── corporate_actions.py  # 分红、送转等公司行动
│   └── valuation.py          # 持仓估值与账户净值
├── analytics/
│   ├── metrics.py            # 收益、回撤、换手和基准比较
│   └── report.py             # 图表与 HTML 报告
└── experiments/
    ├── config.py             # 配置加载、解析与校验
    ├── runner.py             # 连接数据、策略与回测，管理运行状态
    └── artifacts.py          # 运行清单、版本和结果归档
```

`models.py` 只放跨模块传递的结构与基本约束，模块内部类型就近定义。`data-contracts.md` 说明市场数据表结构，数据模块按约定转换并校验；不要把所有数据表都塞进 `models.py`。

`cli.py` 只处理操作入口，业务逻辑位于对应模块。`experiments/runner.py` 管一次实验，`backtest/engine.py` 管一次回测内部的时间推进。Notebook 调用这些模块，可复用逻辑整理进 `src/`。

依赖方向为：实验编排调用业务模块；策略依赖数据视图和公共模型；订单生成读取账户快照与规则；撮合返回成交和订单状态；记账更新账户；分析读取结果。策略不直接抓取数据或修改账户。

## 4. 数据与运行产物

```text
data/
├── raw/<provider>/<batch_id>/      # 原始响应、请求参数与抓取记录
├── curated/<dataset>/<version>/   # 标准化后的不可变 Parquet 文件
├── snapshots/<snapshot_id>/
│   ├── manifest.json             # 文件引用、校验和、口径与覆盖范围
│   └── quality.json              # 数据质量检查结果
├── cache/                        # 可重建的特征等计算缓存
└── catalog.duckdb                # 本地索引与元数据

runs/<run_id>/
├── manifest.json                 # 运行状态、版本、快照 ID、时间与异常
├── input.json                    # 配置模式下的原始策略输入
├── config.json                   # 实际生效的完整配置
├── targets.parquet               # 策略目标仓位
├── orders.parquet                # 委托及最终状态
├── fills.parquet                 # 实际模拟成交与费用
├── ledger.parquet                # 现金、持仓及公司行动流水
├── positions.parquet             # 每日实际持仓
├── equity.parquet                # 每日现金、市值与净值
├── metrics.json                  # 绩效指标
├── report.html                   # 可查看的实验报告
└── run.log                       # 运行日志
```

`snapshot_id` 固定一次研究读到哪些市场数据；`run_id` 标识使用这些数据做的某一次实验。多个实验可以共享快照，每次实验单独留档。

`data/cache/` 的缓存键包含数据快照、特征参数与实现版本，缓存不能成为唯一的数据来源。原始数据和被快照引用的文件需要保留，删除缓存后仍应能重跑。

`orders.parquet` 保存订单最终状态，状态转换和成交事件记录在日志及成交表；后续如需完整的结构化订单事件追踪，再增加事件表。运行失败时允许只产生部分结果，但 `manifest.json` 必须明确失败状态，不能把未完成的运行当作有效报告。

## 5. 研究与验证文件

```text
notebooks/
└── 001-data-overview.ipynb    # 编号加主题，方便阅读顺序

tests/
├── fixtures/                 # 小型合成数据，无需在线下载
├── data/                     # 字段、质量、快照和可用时间
├── strategies/               # 信号输入、目标权重与空组合行为
├── portfolio/                # 差额订单与组合约束
├── rules/                    # 生效日期、板块差异与费用
├── backtest/                 # 事件顺序与成交边界
├── accounting/               # 账本、公司行动与净值关系
└── integration/              # 完整实验的可重复运行
```

运行生成的图表和报告统一放在 `runs/`；人工撰写、值得长期保留的研究结论放在 `docs/research/`，并引用对应的运行 ID。这样不另设职责重复的顶层 `reports/`。

## 6. 命名和版本管理

- Python 模块使用 `snake_case`，按业务职责命名；暂不设通用的 `utils/`、`common/` 或 `services/` 目录。
- 配置文件按用途命名，新增具体策略时再添加相应配置和实现。
- `run_id` 可使用 UTC 时间戳加随机短 ID，避免重复；目录中不编码全部策略参数，参数保存在清单里。
- 代码、文档、配置、依赖锁文件和小型合成样本进入版本库。
- 本地 `data/`、`runs/`、真实 `.env`、Notebook 检查点和临时文件由未来的 `.gitignore` 忽略。
- 真实数据路径、缓存和运行产物由程序创建；设计阶段只维护本文与架构文档。
