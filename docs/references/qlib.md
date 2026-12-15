# Qlib 参考笔记

查阅日期为 2026-12-15。本笔记基于公开仓库与官方文档的初步阅读，尚未安装、运行或完成源码级验证。查阅的 GitHub `main` 分支和 `latest` 文档会变化，实际试用时应固定版本，并记录对应文档。

## 1. 在本项目中的用途

[Microsoft Qlib](https://github.com/microsoft/qlib) 是面向 AI 量化研究的平台，其介绍覆盖数据处理、模型、策略、回测和分析。现阶段将它列为架构参考和组件复用候选，具体接入范围待评估。

本项目以单机、日频、只做多的简单基线起步。是否采用模型训练、自动化研究等功能，由实际研究问题决定。

### 本地阅读源码

从项目根目录进入 `refs/qlib/` 即可阅读源码。该目录是独立的浅克隆，首次检出的是 `main` 分支的 [8a1650373148](https://github.com/microsoft/qlib/tree/8a165037314818e6d6b93dc165841e5582063a74)。项目根目录的 `.gitignore` 已列入该路径。Qlib 暂未作为运行依赖。

| 想了解的内容 | 相对 `refs/qlib/` 的路径 |
| --- | --- |
| 一次实验如何配置 | `examples/benchmarks/LightGBM/workflow_config_lightgbm_Alpha158.yaml` |
| 数据读取和历史时点 | `qlib/data/data.py`、`qlib/data/pit.py` |
| 策略与交易决策 | `qlib/strategy/`、`qlib/backtest/decision.py` |
| 执行、交易约束与账户 | `qlib/backtest/executor.py`、`exchange.py`、`account.py`（同目录） |
| 实验记录 | `qlib/workflow/recorder.py` |

在新环境中若缺少本地副本，可在项目根目录执行以下命令获取当时最新的默认分支源码。

```bash
git clone --depth 1 https://github.com/microsoft/qlib.git refs/qlib
```

使用 `git -C refs/qlib rev-parse HEAD` 查看当前提交。若需复现首次查阅的版本，在克隆后执行以下命令。

```bash
git -C refs/qlib fetch --depth 1 origin 8a165037314818e6d6b93dc165841e5582063a74
git -C refs/qlib switch --detach 8a165037314818e6d6b93dc165841e5582063a74
```

## 2. 值得对照的设计

| 本项目模块 | Qlib 参考入口 | 对照内容 |
| --- | --- | --- |
| `data/`、`features/` | [Data Layer](https://qlib.readthedocs.io/en/latest/component/data.html) | 读取、处理器、数据集和缓存如何分工，特征处理与模型输入如何衔接 |
| `experiments/`、`configs/` | [Workflow](https://qlib.readthedocs.io/en/latest/component/workflow.html) | 以配置定义数据、训练和评估流程，跟踪运行信息和产物 |
| `strategies/`、`portfolio/` | [Portfolio Strategy](https://qlib.readthedocs.io/en/latest/component/strategy.html) | 从预测信号或目标权重生成交易决策和订单 |
| 简单研究示例与后续模型实验 | [LightGBM 与 Alpha158 示例](https://github.com/microsoft/qlib/blob/main/examples/benchmarks/LightGBM/workflow_config_lightgbm_Alpha158.yaml) | 观察完整实验配置、训练验证测试区间和评估组织方式，参数按本项目场景重新确定 |

## 3. 接入前需要核对的差异

### 数据格式与价格口径

Qlib 数据层文档描述了专用的 `.bin` 数据格式，以及经调整、归一化的价量数据。当前方案使用 Parquet 与 DuckDB，并要求用原始交易价格进行账户记账。若采用 Qlib 组件，需要明确数据转换、复权因子、数量单位和资产估值口径。详见[数据格式说明](https://qlib.readthedocs.io/en/latest/component/data.html)。

### 空结果的语义

Qlib 策略文档中的空交易决策可用于非调仓日，含义是没有新交易。本项目定义空目标组合为主动清仓，另外表达无需调仓。目标组合和交易决策处于不同层次，适配器需要显式转换，避免把“没有订单”误解为“所有目标仓位归零”。详见[策略接口说明](https://qlib.readthedocs.io/en/latest/component/strategy.html)。

### 回测和数据质量假设

Qlib 的工作流示例展示了成交价格、费用和价格限制等配置。复用时需逐项对照本项目的次日开盘近似、历史规则、可卖数量、余额更新、公司行动和历史股票池，不能仅凭示例跑通就判定全部满足。参考[工作流示例](https://qlib.readthedocs.io/en/latest/component/workflow.html)。

查阅时仓库 README 提示官方数据集暂时不可用，并给出社区数据入口。因此框架选择与数据来源应分别评估，示例数据能否满足历史覆盖和质量要求仍需检查。该状态可能变化，以实际获取时的[仓库说明](https://github.com/microsoft/qlib#data-preparation)为准。

## 4. 对应 TODO

- [ ] 固定候选版本和对应文档，确认依赖与本地环境兼容。
- [ ] 对照数据层、策略和实验记录接口，标明可直接复用、需要适配及需自行实现的范围。
- [ ] 在实现评估阶段，用小型可手工核对的数据验证决策时点、价格口径、卖出失败后的余额和公司行动。
- [ ] 比较运行产物，确认目标仓位、订单、成交、账本和净值能够追溯。
- [ ] 根据验证结果决定仅参考设计、复用部分组件，或采用 Qlib 作为主要研究框架，并回写架构与开发清单。

如果采用 Qlib 的回测与账户实现，应将它们纳入同一套对外契约，明确本项目和 Qlib 各自负责的状态，避免同时维护两套彼此独立的账户结果。
