# Qlib 开发笔记

[本地开发](../../README.md#快速开始)直接使用 `refs/qlib` 中的 Qlib 源码，发布时从同一个子模块构建 wheel。子模块固定在上游提交 [8a1650373148](https://github.com/microsoft/qlib/tree/8a165037314818e6d6b93dc165841e5582063a74)，本地开发版本为 `0.9.9.dev1`。

## 在本项目中的用途

[Microsoft Qlib](https://github.com/microsoft/qlib) 提供数据接口、历史股票池、交易日历、策略基类、模拟执行与账户管理。本项目用 `BaseStrategy` 生成按前收定量的订单，继承 `Exchange` 适配开盘跳空限制，用 `backtest_daily` 运行回测。回测结果写入本地 `runs/`，独立实验记录保存在 `state/trials.db`。

### 研究和交易的计算边界

- [qlib_ops.py](../../src/ashare_quant/qlib_ops.py) 在初始化时注册项目的 `Delta` 和 `EMA`。前者取 N 日差值需额外读取前 N 个交易日，后者从当前快照日历起点递推后截取请求区间。相同快照上的单日选股和分段研究应使用一致的历史起点。
- [因子实验](../../src/ashare_quant/research/lab.py) 计算 `Corr` 和 `Cov` 的预热期时，取两个输入所需历史的最大值，再加窗口长度减一。使用过上述算子的旧归档保留原值，比较新旧策略前建议按相同快照重跑。
- [开盘成交适配](../../src/ashare_quant/exchange.py) 与[组合下单](../../src/ashare_quant/portfolio.py) 在回测中对接 Qlib。模拟盘另由 [paper_engine.py](../../src/ashare_quant/paper_engine.py) 按日推进，可通过 `paper compare` 核对符合条件的账户。

### 价格、股数与调仓

信号计算使用快照中的复权行情。成交和估值使用复权因子还原的价格，账户按元和整数股记账。Qlib 交易侧的 `$factor` 设为 1，原复权因子另存为 `$adj_factor`。转换和缺价处理见[回测假设与口径](../backtest-assumptions.md)。

非调仓日没有待执行的风控指令时，策略不发单。调仓日若择时将目标仓位降至零，策略会按实际持仓生成卖单。需要选股但有效候选不足时，该方案报错，避免将计算失败当作清仓信号。

### 本地阅读源码

项目通过 Git 子模块记录 Qlib 的具体提交。上游 `main` 有更新时，已有实验环境不会自动跟进。

| 想了解的内容 | 相对 `refs/qlib/` 的路径 |
| --- | --- |
| 数据读取和历史时点 | `qlib/data/data.py`、`qlib/data/pit.py` |
| 策略与交易决策 | `qlib/strategy/`、`qlib/backtest/decision.py` |
| 执行、交易约束与账户 | `qlib/backtest/executor.py`、`exchange.py`、`account.py`（同目录） |

## 本地开发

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

## 发布安装与验证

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
