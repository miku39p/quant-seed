# Qlib 开发笔记

[本地开发](../../README.md#快速开始)直接使用 `refs/qlib` 中的 Qlib 源码，发布时从同一个子模块构建 wheel。初始基线取自上游 `main` 的 [8a1650373148](https://github.com/microsoft/qlib/tree/8a165037314818e6d6b93dc165841e5582063a74)，本地开发版本为 `0.9.9.dev1`。

## 1. 在本项目中的用途

[Microsoft Qlib](https://github.com/microsoft/qlib) 提供数据接口、历史股票池、交易日历、策略基类、模拟执行与账户管理。本项目用 `BaseStrategy` 生成按前收定量的订单，继承 `Exchange` 适配开盘跳空限制，用 `backtest_daily` 运行回测。实验记录先写入本地目录。

### 研究和交易的计算边界

- [qlib_ops.py](../../src/ashare_quant/qlib_ops.py) 在初始化时注册项目的 `Delta` 和 `EMA`。前者取 N 日差值需额外读取前 N 个交易日，后者从当前快照日历起点递推后截取请求区间。相同快照上的单日选股和分段研究应使用一致的历史起点。
- [因子实验](../../src/ashare_quant/research/lab.py) 计算 `Corr` 和 `Cov` 的预热期时，取两个输入所需历史的最大值，再加窗口长度减一。使用过上述算子的旧归档保留原值，比较新旧策略前建议按相同快照重跑。
- [开盘成交适配](../../src/ashare_quant/exchange.py) 与[组合下单](../../src/ashare_quant/portfolio.py) 在回测中对接 Qlib。模拟盘另由 [paper_engine.py](../../src/ashare_quant/paper_engine.py) 按日推进，可通过 `paper compare` 核对符合条件的账户。

### 本地阅读源码

项目通过 Git 子模块记录 Qlib 的具体提交。上游 `main` 有更新时，已有实验环境不会自动跟进。

| 想了解的内容 | 相对 `refs/qlib/` 的路径 |
| --- | --- |
| 一次实验如何配置 | `examples/benchmarks/LightGBM/workflow_config_lightgbm_Alpha158.yaml` |
| 数据读取和历史时点 | `qlib/data/data.py`、`qlib/data/pit.py` |
| 策略与交易决策 | `qlib/strategy/`、`qlib/backtest/decision.py` |
| 执行、交易约束与账户 | `qlib/backtest/executor.py`、`exchange.py`、`account.py`（同目录） |
| 实验记录 | `qlib/workflow/recorder.py` |

### 本地开发

新环境中从项目根目录初始化子模块。uv 读取 `pyproject.toml` 中的本地路径并以 editable 模式安装 Qlib。首次编译需要 C++ 编译器和与所选 Python 3.11 或 3.12 匹配的开发头文件。

```bash
git submodule update --init refs/qlib
uv sync --locked
uv run --frozen python -c "import qlib; print(qlib.__file__)"
```

修改 `refs/qlib/qlib/` 下的 Python 源码后，重启 Python 进程即可。修改 `.pyx` 后需要重新编译扩展。

```bash
uv sync --locked --reinstall-package pyqlib
```

如果使用系统 Python 且开发头文件只放在虚拟环境内，编译前可在项目根目录执行 `export CPATH="$PWD/.venv/include/python3.11:$PWD/.venv/include${CPATH:+:$CPATH}"`。

回测的 `config.json` 记录安装版本 `pyqlib`。能读取子模块的 Git 信息时，还会记录 `qlib_commit` 和 `qlib_dirty`。后者为 `true` 表示有本地改动，仅靠提交号无法复现这些改动。

子模块有独立的 Git 历史。新克隆通常停在项目指定的提交上，开发前可从该提交创建本地分支。若要共享自定义改动，先将 Qlib 提交推到可访问的 fork，再更新主项目的子模块地址和提交指针。

### 发布安装与验证

1. 将要发布的 Qlib 源码提交到子模块，在主项目核对后用 `git add refs/qlib` 记录新指针。若改动了依赖，更新 `uv.lock`。正式发行前还要提交主项目改动并更新项目版本号。
2. 在已完成开发安装的根目录执行 `uv run --frozen python scripts/build_release.py`。脚本要求主仓库与 Qlib 子模块工作区均干净，包括未跟踪且未被忽略的文件。Qlib 提交必须与主仓库索引一致，锁文件也需通过校验。主程序从当前 `src/` 构建，Qlib 从提交归档重新编译。已有同名产物时请先归档。
3. 构建输出在 `dist/quant-seed-版本-提交号/`。主程序 wheel 精确依赖 `pyqlib==上游版本+quantseed.g完整提交号`。主程序包含构建时的 Git 和源码记录。发布目录的 `configs/runtime.json` 保留构建时的交易参数，自动清理和行情自动更新默认关闭。另有七份示例配置、配置 Schema、Qlib wheel、许可证和带 SHA-256 的 `requirements.txt`。在开发机可用 `RELEASE_DIR=实际发布目录 uv run --locked python -m unittest tests.test_release -v` 验证产物。
4. 将整个输出目录复制到目标机。Qlib 包含原生扩展，构建机和目标机需使用兼容的操作系统、CPU 架构和 Python 小版本。当前验证平台为 Linux x86-64。其他第三方依赖仍需从包索引下载，行情数据单独准备。

在目标机进入复制好的目录，使用独立虚拟环境安装。下面的示例将行情快照放在 `/data/qlib/2026-12-14`。

```bash
uv venv --python 3.11 .venv
uv pip install --require-hashes -r requirements.txt --strict
.venv/bin/quant-seed backtest --config configs/strategies/momentum.json --data /data/qlib/2026-12-14 --start 2023-01-01 --end 2026-12-14
```

目标机无需检出 Git 仓库。直接执行虚拟环境中的入口，避免在源码目录运行 `uv sync` 把环境切回 editable。发布回测的 `config.json` 应包含 `qlib_install` 为 `wheel` 和对应的 `qlib_commit`。若要回滚，在新虚拟环境中安装旧版完整目录即可。

## 2. 值得对照的设计

| 本项目模块 | Qlib 参考入口 | 对照内容 |
| --- | --- | --- |
| `data/`、`features/` | [Data Layer](https://qlib.readthedocs.io/en/latest/component/data.html) | 读取、处理器、数据集和缓存如何分工，特征处理与模型输入如何衔接 |
| `experiments/`、`configs/` | [Workflow](https://qlib.readthedocs.io/en/latest/component/workflow.html) | 以配置定义数据、训练和评估流程，跟踪运行信息和产物 |
| `strategies/`、`portfolio/` | [Portfolio Strategy](https://qlib.readthedocs.io/en/latest/component/strategy.html) | 从预测信号或目标权重生成交易决策和订单 |
| 简单研究示例与后续模型实验 | [LightGBM 与 Alpha158 示例](https://github.com/microsoft/qlib/blob/main/examples/benchmarks/LightGBM/workflow_config_lightgbm_Alpha158.yaml) | 观察完整实验配置、训练验证测试区间和评估组织方式，参数按本项目场景重新确定 |

## 3. 接入后需要核对的差异

### 数据格式与价格口径

当前基线读取 Qlib 的 `.bin` 数据，按调整后的价格和数量模拟交易。架构草案还规划了 Parquet 与 DuckDB，以及按原始交易价格记账的方案。后续需核对数据转换、复权因子、数量单位和资产估值口径。详见[数据格式说明](https://qlib.readthedocs.io/en/latest/component/data.html)。

### 空结果的语义

Qlib 策略文档中的空交易决策可用于非调仓日，含义是没有新交易。本项目定义空目标组合为主动清仓，另外表达无需调仓。目标组合和交易决策处于不同层次，适配器需要显式转换，避免把“没有订单”误解为“所有目标仓位归零”。详见[策略接口说明](https://qlib.readthedocs.io/en/latest/component/strategy.html)。

### 回测和数据质量假设

[开盘成交与数据质量评审](../backtest-assumptions.md)按源码列出委托、成交、取整、费用和账户的分工，以及普通交易日规则的适用范围。

Qlib 的工作流示例展示了成交价格、费用和价格限制等配置。复用时需逐项对照本项目的次日开盘近似、历史规则、可卖数量、余额更新、公司行动和历史股票池，不能仅凭示例跑通就判定全部满足。参考[工作流示例](https://qlib.readthedocs.io/en/latest/component/workflow.html)。

查阅时仓库 README 提示官方数据集暂时不可用，并给出社区数据入口。因此框架选择与数据来源应分别评估，示例数据能否满足历史覆盖和质量要求仍需检查。该状态可能变化，以实际获取时的[仓库说明](https://github.com/microsoft/qlib#data-preparation)为准。

## 4. 对应 TODO

- [x] 使用默认参数对比 [v0.9.7](https://github.com/microsoft/qlib/tree/v0.9.7) 和上述 `main` 提交。956 个交易日的选股结果一致，898 笔委托、888 笔成交、持仓与净值明细在浮点误差范围内一致。
- [x] 记录 Qlib 数据、回测与项目自有策略、实验记录、模拟盘之间的职责边界。
- [ ] 在实现评估阶段，用小型可手工核对的数据验证决策时点、价格口径、卖出失败后的余额和公司行动。
- [ ] 比较运行产物，确认目标仓位、订单、成交、账本和净值能够追溯。
- [x] 采用 Qlib 作为首版研究框架，记录基线的职责划分。

Qlib 管理回测中的现金和持仓。本项目负责生成策略订单、适配开盘交易约束、导出明细和报告。
