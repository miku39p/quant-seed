# 文件结构与维护入口

首次安装见 [README](../README.md#快速开始)，流程与进程边界见[架构说明](architecture.md)，后续工作见 [TODO](../TODO.md)。

## 从问题找到代码

下表以 [src/ashare_quant/](../src/ashare_quant/) 为根目录。

| 要核对的问题 | 主要文件 |
| --- | --- |
| 命令参数、实验编排、配置校验 | `cli.py`、`config.py`、`periods.py` |
| 当前快照、下载校验与自动更新 | `data/snapshot.py`、`data/providers/github.py`、`data/manager.py`、`data/schedule.py` |
| 策略评分、参数表单、因子窗口 | `strategies/` 中同名的 Python 和 JSON 文件、`strategy_display.py`、`qlib_ops.py` |
| 回测执行、目标合并、资金分配 | `backtest.py`、`portfolio.py`、`allocation.py` |
| 成交约束、交易规则与风控 | `exchange.py`、`rules.py`、`risk.py`、`risk_store.py`、`risk_engine.py` |
| 绩效、策略归因、个股盈亏与数据检查 | `metrics.py`、`attribution.py`、`stock_pnl.py`、`quality.py` |
| 批量测试、稳健性与实验记录 | `batch.py`、`robustness.py`、`trials.py` |
| 自定义因子、标签、分组检验与市场状态 | `research/lab.py`、`research/lab_catalog.py`、`research/lab_compiler.py`、`research/lab_store.py`、`research/labels.py`、`research/factor.py`、`research/regime.py` |
| 候选、筛选、组合、日报与总览 | `web/candidates.py`、`web/candidates_lifecycle.py`、`web/screening.py`、`web/screening_plan.py`、`web/combinations.py`、`web/daily.py`、`web/research_overview.py` |
| AI 接口、生成与研究记忆 | `web/ai_config.py`、`web/factor_ai.py`、`web/research_memory.py` |
| 每日选股与跟踪开户 | `signals.py`、`signal_tracks.py`、`web/tracking.py` |
| 模拟盘账本、每日推进、监控与后台调度 | `paper.py`、`paper_store.py`、`paper_schedule.py`、`paper_engine.py`、`monitoring.py`、`web/paper.py` |
| HTTP 路由、访问校验、任务调度、运行锁与资源上限 | `web/app.py`、`web/routes/`、`web/access.py`、`web/jobs.py`、`runtime.py`、`resources.py` |
| 网页入口、导航、请求与轮询 | `web/static/index.html`、`web/static/app.js`、`web/static/http.js`、`web/static/management.js` |
| 回测管理、表单、对比图与账户明细 | `web/static/backtest-views.js`、`web/static/backtest-form.js`、`web/static/comparison.js`、`web/static/account-view.js` |
| 因子管理、实验、检验与图表 | `web/static/factor.js`、`web/static/factor-lab.js`、`web/static/factor-create.js`、`web/static/factor-charts.js` |
| 历史结果、归档核对、离线报告与图表 | `run_store.py`、`web/results.py`、`report.py`、`report_view.py`、`report.js`、`report.css` |
| 版本记录、状态写入与历史清理 | `provenance.py`、`storage.py`、`cleanup.py` |

## 仓库中的配置与工具

- [configs/strategies/](../configs/strategies/) 存放实验输入示例。[配置说明](config/README.md)列出字段约束和编辑器 Schema 的用法。
- [configs/runtime.json](../configs/runtime.json) 控制交易成本、资源限制、清理和行情更新。网页保存的定时开关另存于运行目录。
- [refs/qlib/](../refs/qlib/) 是固定提交的子模块。[pyproject.toml](../pyproject.toml) 声明运行和开发依赖，`uv.lock` 固定解析结果。
- [scripts/](../scripts/) 包含发布脚本和 systemd 部署示例。[tests/](../tests/) 中的 Python 和 Node.js 测试可使用本地合成数据运行。

## 运行目录和备份

所有路径相对于运行时工作目录。行情、回测结果、运行状态和发布包分别放在 `data/qlib/`、`runs/`、`state/` 和 `dist/`，均由 Git 忽略。

| 位置 | 内容与恢复用途 |
| --- | --- |
| `data/qlib/current.json`、`data/qlib/<发布日期>/` | 启用指针和本地快照。历史核对依赖原快照，更新时会清理旧受管版本，见[行情说明](market-data.md) |
| `runs/<运行编号>/` | 普通回测的输入、实际配置、状态和各方案明细，见[运行产物](config/README.md#运行产物) |
| `state/jobs.db` | 任务队列、提交记录、组合研究与日报等 |
| `state/trials.db` | 独立于回测明细的实验记录 |
| `state/custom-factors.db`、`state/factor-research.db` | 自定义因子和检验归档 |
| `state/factor-candidates.db`、`state/market-regimes.db` | 候选记录和市场状态研究 |
| `state/risk.db` | 风控方案 |
| `state/signal-tracks.db`、`state/paper.db` | 信号及历史记录、模拟账户与监控。恢复时应保持同一备份时点 |
| `state/market/` | 更新请求、执行状态、计划与锁文件 |

需要一致备份时，先停止写入这些目录的进程，再复制整个运行状态和所需的快照、回测目录。运行中直接复制单个 `.db` 可能遗漏 WAL 中的提交。AI 配置可能包含密钥，备份应限制访问，勿提交到仓库。
