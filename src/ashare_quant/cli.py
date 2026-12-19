"""Run one strategy configuration over one or more independent date ranges."""

import argparse
import json
import math
import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, timezone
from importlib.metadata import version
from pathlib import Path

from .batch import METRICS, expand_grid
from .cleanup import auto_clean, clean_runs, load_retention
from .config import BENCHMARKS, DEFAULT_BENCHMARK, UNIVERSES, parse_config, trading_options
from .data import snapshot
from .periods import case_status, resolve_periods, save_period_summary
from .provenance import project_info, snapshot_info



def iso_date(value):
    day = date.fromisoformat(value)
    if value != day.isoformat():
        raise argparse.ArgumentTypeError("日期应为 YYYY-MM-DD")
    return day


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Quant Seed 策略实验", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="本机单用户回测工作台", allow_abbrev=False)
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--data", type=Path)
    serve.add_argument("--public-host", help="Cloudflare Access 保护的 HTTPS 域名，不含协议和路径")
    serve.add_argument("--min-free-mb", type=int, help="启动回测所需的最低可用内存（MiB）")
    clean = commands.add_parser("clean", help="清理过期的历史回测", allow_abbrev=False)
    clean.add_argument("--dry-run", action="store_true", help="仅预览待删除目录和预计释放空间")
    clean.add_argument("--days", type=int, help="覆盖本次清理的保留天数，至少 1 天")
    sig = commands.add_parser("signals", help="按最新或指定交易日生成每日选股与调仓信号", allow_abbrev=False)
    sig.add_argument("--strategy", action="append", help="策略名（可重复传入，支持 name:weight 如 momentum:0.6）")
    sig.add_argument("--config", type=Path, help="复用已有策略配置 JSON（与 --strategy 互斥）")
    sig.add_argument("--case", help="使用 --config 时指定方案键名（默认取第一个方案）")
    sig.add_argument("--universe", help="股票池（默认 csi300）")
    sig.add_argument("--date", dest="signal_date", help="信号日期 YYYY-MM-DD（默认快照最新交易日）")
    sig.add_argument("--topk", type=int, help="每个策略选股数量（默认 10）")
    sig.add_argument("--cash", type=float, default=100_000.0, help="可用资金（元，默认 100000）")
    sig.add_argument("--exposure", type=float, help="目标仓位比例（默认 1.0）")
    sig.add_argument("--param", dest="params", action="append", default=[], metavar="KEY=VALUE",
                     help="策略参数覆盖，可重复传入（如 --param lookback=20）")
    sig.add_argument("--positions", help="当前持仓（JSON 文件路径，或内联如 SH600519:100,SZ000001:500）")
    sig.add_argument("--save-as", help="保存命名策略并归档本次信号")
    sig.add_argument("--interval", type=int, help="每隔多少个交易日调仓，默认沿用方案或 1")
    sig.add_argument("--data", type=Path, help="Qlib 数据快照目录")
    sig.add_argument("--json", dest="json_out", help="输出完整 JSON（文件路径，或 - 打印到标准输出）")
    sig.add_argument("--export-csv", type=Path, help="导出目标仓位或调仓单到 CSV 文件")
    paper = commands.add_parser("paper", help="查看策略、信号档案与模拟账户", allow_abbrev=False)
    paper.add_argument("--data", type=Path, help="Qlib 数据快照目录")
    commands_paper = paper.add_subparsers(dest="operation", required=True)
    commands_paper.add_parser("list", help="查看策略和账户")
    opening = commands_paper.add_parser("open", help="创建空仓模拟账户")
    opening.add_argument("--name", required=True)
    opening.add_argument("--plan", type=int, required=True)
    opening.add_argument("--start", help="首个信号日，默认最新交易日")
    opening.add_argument("--cash", type=float, default=100_000)
    opening.add_argument("--benchmark", choices=BENCHMARKS, default=DEFAULT_BENCHMARK)
    for operation in ("sync", "history", "session", "compare", "signal"):
        sub = commands_paper.add_parser(operation)
        sub.add_argument("id", type=int, help="模拟账户编号，signal 命令使用信号编号")
        if operation == "sync":
            sub.add_argument("--until", help="同步至指定交易日，默认最新交易日")
        if operation == "session":
            sub.add_argument("--day", help="查询指定交易日的持仓和委托")
    run = commands.add_parser("backtest", help="按策略 JSON 运行历史回测", allow_abbrev=False)
    run.add_argument("--config", type=Path, required=True, help="策略配置文件")
    run.add_argument("--start", type=iso_date, help="开始日期 YYYY-MM-DD")
    run.add_argument("--end", type=iso_date, help="结束日期 YYYY-MM-DD")
    run.add_argument("--period", dest="periods", nargs=2, action="append", type=iso_date,
                     metavar=("START", "END"), help="独立区间，重复传入多次。与 --start / --end 互斥")
    run.add_argument("--data", type=Path, help="Qlib 数据快照目录")
    run.add_argument("--benchmark", choices=BENCHMARKS, default=DEFAULT_BENCHMARK,
                     help="所有方案和区间共用的业绩基准（默认沪深 300）")
    run.add_argument("--cash", type=float, default=1_000_000, help="每个方案的初始资金（默认 100 万元）")
    run.add_argument("--export-html", action="store_true", help="同时保存离线 HTML 报告")
    run.add_argument("--hash-snapshot", action="store_true", help="额外计算整份 Qlib 快照的 SHA-256")
    costs = run.add_argument_group("交易参数（覆盖 configs/runtime.json 的 trading 设置）")
    costs.add_argument("--open-cost", type=float, help="买入综合费率")
    costs.add_argument("--close-cost", type=float, help="卖出综合费率")
    costs.add_argument("--min-cost", type=float, help="每笔最低费用（元）")
    costs.add_argument("--slippage-bps", type=float, help="单边滑点（基点）")
    costs.add_argument("--min-slippage-ticks", type=int, help="启用滑点时的最低档数")
    costs.add_argument("--max-participation", type=float, help="前一交易日成交额占比上限，默认 0（关闭）")
    factor = commands.add_parser("factor", help="单因子截面检验与持有期衰减分析", allow_abbrev=False)
    modes = factor.add_mutually_exclusive_group(required=True)
    modes.add_argument("--list", action="store_true", help="列出可用的内置因子与策略信号")
    modes.add_argument("--corr", metavar="ITEMS",
                        help="多因子相关性：逗号分隔的内置因子或 strategy:策略名，例如 momentum,low_volatility,strategy:double_ma")
    factor.add_argument("--threshold", type=float, default=0.7, help="高相关提醒阈值，默认 0.7")
    modes.add_argument("--factor", dest="factor_key", help="内置因子名称（与 --strategy 二选一）")
    modes.add_argument("--strategy", dest="strategy_key", help="已有策略名称（与 --factor 二选一）")
    factor.add_argument("--universe", choices=UNIVERSES, default="csi300", help="股票池（默认 csi300）")
    factor.add_argument("--start", type=iso_date, help="开始日期 YYYY-MM-DD")
    factor.add_argument("--end", type=iso_date, help="结束日期 YYYY-MM-DD")
    factor.add_argument("--horizons", default="1,5,10,20", help="持有期交易日数，逗号分隔（默认 1,5,10,20）")
    factor.add_argument("--groups", type=int, default=5, help="分组数量，3 到 10（默认 5）")
    factor.add_argument("--lookback", type=int, help="快捷覆盖 lookback 参数")
    factor.add_argument("--param", dest="params", action="append", metavar="KEY=VALUE",
                        help="覆盖因子或策略参数，可重复传入，例如 --param fast=5 --param slow=20")
    factor.add_argument("--data", type=Path, help="Qlib 数据快照目录")
    factor.add_argument("--json", dest="json_out", nargs="?", const="-", metavar="PATH",
                        help="输出 JSON 结果（不填路径则打印到标准输出）")
    args = parser.parse_args(argv)
    if args.command == "serve":
        if not 1 <= args.port <= 65535 or (args.min_free_mb is not None and args.min_free_mb < 0):
            serve.error("端口或内存下限无效")
        return args
    if args.command == "paper":
        return args
    if args.command == "signals":
        if args.config and (args.strategy or args.params):
            sig.error("--config 不能与 --strategy 或 --param 同时使用")
        if args.case and not args.config:
            sig.error("--case 需要同时指定 --config")
        return args
    if args.command == "clean":
        if args.days is not None and args.days < 1:
            clean.error("--days 必须为正整数")
        return args
    if args.command == "factor":
        if args.list:
            return args
        if args.corr is not None and (args.lookback is not None or args.params):
            factor.error("--corr 使用默认参数，不能与 --lookback 或 --param 同时使用")
        if not args.start or not args.end:
            factor.error("请填写 --start 和 --end")
        if args.start > args.end:
            factor.error("开始日期不能晚于结束日期")
        try:
            if args.data is None:
                args.data = snapshot.current()
        except (ValueError, OSError) as exc:
            factor.error(str(exc))
        return args
    try:
        if args.data is None:
            args.data = snapshot.current()
        vars(args).update(trading_options(vars(args)))
    except (ValueError, OSError) as exc:
        run.error(str(exc))
    if args.periods:
        if args.start or args.end:
            run.error("--period 与 --start / --end 不能混用")
        if any(a > b for a, b in args.periods):
            run.error("区间开始日期不能晚于结束日期")
        args.start = min(a for a, b in args.periods)
        args.end = max(b for a, b in args.periods)
        args.periods = ([dict(start=str(a), end=str(b)) for a, b in args.periods]
                        if len(args.periods) > 1 else None)
    if not args.start or not args.end:
        run.error("请填写 --start 和 --end，或使用 --period")
    if args.start > args.end:
        run.error("开始日期不能晚于结束日期")
    if not math.isfinite(args.cash) or args.cash <= 0:
        run.error("初始资金必须为有限正数")
    return args


def qlib_revision():
    """Record the release wheel's commit or inspect the editable checkout."""
    import qlib

    _, marker, commit = version("pyqlib").partition("+quantseed.g")
    if marker:
        return {"qlib_commit": commit, "qlib_install": "wheel"}
    root = Path(qlib.__file__).resolve().parents[1]
    if not (root / ".git").exists():
        return {}
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True)
        changes = subprocess.check_output(["git", "status", "--porcelain"], cwd=root, text=True)
    except (OSError, subprocess.CalledProcessError):
        return {}
    return {"qlib_commit": commit.strip(), "qlib_dirty": bool(changes), "qlib_install": "editable"}


def write_json(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(obj, default=str, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                    encoding="utf-8")
    temp.replace(path)


def run_experiment(args, *, progress=None, raw=None, run_id=None, name=None, batch=None):
    if raw is None:
        raw = args.config.read_bytes()
    doc, cases = parse_config(raw)
    from .backtest import prepare_period, simulate
    from .exchange import RULESET, TICK_CNY
    from .metrics import ANNUAL_DAYS, RISK_FREE_RATE
    from .report import save_comparison, save_report

    multi = bool(args.periods) or batch is not None
    ranges = args.periods or [dict(start=str(args.start), end=str(args.end))]
    periods = resolve_periods(args.data, ranges) if multi else [None]
    if batch is not None:
        doc, cases, batch = expand_grid(doc, cases, batch, periods)
    period = None if multi else prepare_period(args)
    provenance = project_info()
    provenance.setdefault("quant_seed", version("quant-seed"))
    if args.hash_snapshot:
        provenance.update(snapshot_info(args.data))
    auto_clean()
    run_id = run_id or datetime.now(timezone.utc).strftime("backtest-%Y%m%dT%H%M%S%fZ")
    if progress:
        progress(run_id, "准备账户", 0)
    root = Path("runs") / run_id
    root.mkdir(parents=True)
    if multi and not batch:
        for key in cases:
            (root / "cases" / key).mkdir(parents=True)
    if name:
        write_json(root / "notes.json", {"name": name, "note": ""})
    (root / "input.json").write_bytes(raw)
    config = dict(
        **doc, **vars(args), ruleset=RULESET, tick_cny=TICK_CNY,
        run_id=run_id, snapshot=args.data.resolve().name,
        data_path=args.data.resolve(), deal_price="open",
        **provenance, pyqlib=version("pyqlib"), pandas=version("pandas"), **qlib_revision(),
        input_hash_format="pandas-u64-sha256-v1", annualization_days=ANNUAL_DAYS,
        risk_free_rate=RISK_FREE_RATE,
    )
    if multi:
        config.update(periods=periods, actual_start=min(p["actual_start"] for p in periods),
                      actual_end=max(p["actual_end"] for p in periods))
    else:
        config.pop("periods")
        config.update(actual_start=period.days[0].date(), actual_end=period.days[-1].date())
    if batch:
        config["batch"] = batch
    write_json(root / "config.json", config)
    states = {key: {"status": "pending"} for key in cases}
    if multi:
        for state in states.values():
            state["periods"] = [{"status": "pending"} for _ in periods]
    manifest = {"status": "running", "cases": states}
    if batch:
        manifest["batch"] = True
    status_file = root / "manifest.json"
    write_json(status_file, manifest)
    results = {}
    total_accounts = len(periods) * len(cases)
    for n, window in enumerate(periods, 1):
        label = f"第 {n}/{len(periods)} 段 · " if multi else ""
        current = args
        if multi:
            current = argparse.Namespace(**vars(args))
            current.start, current.end = date.fromisoformat(window["start"]), date.fromisoformat(window["end"])
            if progress:
                progress(run_id, label + "读取行情", int(99 * (n - 1) / len(periods)))
            try:
                period = prepare_period(current)
            except Exception as exc:
                for state in states.values():
                    state["periods"][n - 1].update(status="failed", error=str(exc))
                    state["status"] = case_status(state["periods"])
                write_json(status_file, manifest)
                print(f"{label}准备行情失败，{exc}", file=sys.stderr)
                continue
        for index, (key, case) in enumerate(cases.items()):
            out = root / "cases" / key
            state = states[key]
            part = state
            if multi:
                out = out / f"p{n}"
                part = state["periods"][n - 1]
            if not batch:
                out.mkdir(parents=True)
            account = (n - 1) * len(cases) + index
            display = f"{label}第 {index + 1}/{len(cases)} 组" if batch else label + key
            print(f"{display} · {case.universe}", flush=True)
            try:
                def step(day, total):
                    stage = f"模拟第 {day}/{total} 日" if day else "准备行情"
                    progress(run_id, f"{display} · {stage}", int(99 * (account + day / total) / total_accounts))

                if progress:
                    step(0, len(period.days))
                inputs_hash, *result = simulate(current, case, period, step if progress else None)
                if progress:
                    progress(run_id, f"{display} · 生成报告", int(99 * (account + 1) / total_accounts))
                report = save_report(None if batch else out, key, case, args.cash, config, *result)
                if batch:
                    part["metrics"] = {k: report[k] for k in METRICS}
                elif not multi:
                    results[key] = report
                part.update(status="success", inputs_sha256=inputs_hash)
                if not batch:
                    print(f"结果已保存到 {out.resolve()}")
            except Exception as exc:
                part.update(status="failed", error=str(exc))
                print(f"{label}方案 {key} 失败，{exc}", file=sys.stderr)
            finally:
                # Release daily snapshots and quotes before starting another account.
                result = report = None
            if multi:
                state["status"] = case_status(state["periods"])
            write_json(status_file, manifest)

    complete = all(state["status"] == "success" for state in states.values())
    try:
        if multi and not batch:
            save_period_summary(root, root, config, manifest, name or args.config.stem)
        elif complete and len(results) > 1:
            save_comparison(root, args.config.stem, cases, results, args.export_html, args.benchmark)
    except Exception as exc:
        manifest.update(status="incomplete", error=str(exc))
        write_json(status_file, manifest)
        raise
    manifest["status"] = "success" if complete else "incomplete"
    write_json(status_file, manifest)
    if not complete:
        raise ValueError(f"实验未完成，详见 {status_file.resolve()}")
    return root


def _parse_cli_params(args):
    params = {}
    if getattr(args, "lookback", None) is not None:
        params["lookback"] = args.lookback
    for item in args.params or ():
        if "=" not in item:
            raise ValueError(f"参数格式应为 KEY=VALUE，收到 {item!r}")
        key, raw = item.split("=", 1)
        key = key.strip()
        raw = raw.strip()
        if not key:
            raise ValueError(f"参数名不能为空：{item!r}")
        if key in params:
            raise ValueError(f"重复的因子参数 {key}")
        try:
            val = json.loads(raw)
        except ValueError:
            val = raw
        params[key] = val
    return params


def _fmt_pct(val, signed=True):
    if val is None:
        return "—"
    return f"{val * 100:+.2f}%" if signed else f"{val * 100:.2f}%"


def _fmt_num(val, digits=4, signed=False):
    if val is None:
        return "—"
    return f"{val:+.{digits}f}" if signed else f"{val:.{digits}f}"


def print_factor_catalog(cat):
    print("内置因子 (--factor):")
    for key, item in cat["builtin"].items():
        defaults = ", ".join(f"{k}={v.get('default')}" for k, v in item["parameters"].items())
        print(f"  {key:<16} {item['title']}（{defaults}）— {item['description']}")
    print("\n已有策略信号 (--strategy):")
    for key, item in cat["strategies"].items():
        defaults = ", ".join(f"{k}={v.get('default', '?')}" for k, v in item["parameters"].items())
        print(f"  {key:<16} {item['title']}（{defaults}）— {item.get('description') or '策略打分'}")


def run_corr_cli(args):
    from .research.factor import evaluate_correlation

    items = [part for part in args.corr.split(",") if part.strip()]
    result = evaluate_correlation(args.data, items=items, universe=args.universe, start=args.start,
                                  end=args.end, threshold=args.threshold)
    if args.json_out == "-":
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return result
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(out_path, result)
    labels = [item["label"] for item in result["items"]]
    width = max(12, *(len(x) + 2 for x in labels))
    print(f"多因子相关性 · {result['universe_title']} ({result['universe']}) | "
          f"区间: {result['actual_start']} 至 {result['actual_end']} | 快照: {result['snapshot']}")
    for n, item in enumerate(result["items"], 1):
        params_text = ", ".join(f"{k}={v}" for k, v in item["params"].items()) or "无"
        kind = "内置因子" if item["source"] == "builtin" else "策略信号"
        print(f"  {n}. {item['label']}（{kind}: {item['key']}，参数: {params_text}，有效率 {item['valid_ratio'] * 100:.2f}%）")
    for title, key in (("Rank 相关（Spearman，逐日截面平均）", "rank_corr"), ("Pearson 相关（逐日截面平均）", "pearson_corr")):
        print(f"\n{title}:")
        print(" " * width + "".join(f"{n:>8d}" for n in range(1, len(labels) + 1)))
        for n, row in enumerate(result[key], 1):
            cells = "".join(f"{'—':>8}" if v is None else f"{v:>8.2f}" for v in row)
            print(f"{str(n) + '. ' + labels[n - 1]:<{width}}{cells}")
    print(f"\n高相关提醒（|Rank 相关| >= {result['threshold']:.2f}）:")
    if result["high_correlation"]:
        for item in result["high_correlation"]:
            print(f"  - {item['message']}")
    else:
        print("  可计算的组合中未发现高相关。")
    if any(not pair["overlap_days"] for pair in result["pairs"]):
        print("  部分组合没有可计算相关性的交易日，矩阵以 — 标记。")
    if args.json_out:
        print(f"\nJSON 结果已写入 {Path(args.json_out).resolve()}")
    return result


def run_factor_cli(args):
    from .research import evaluate_factor

    if args.list:
        from .research import factor_catalog
        cat = factor_catalog()
        if args.json_out == "-":
            print(json.dumps(cat, ensure_ascii=False, indent=2, allow_nan=False))
        elif args.json_out:
            path = Path(args.json_out)
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, cat)
        else:
            print_factor_catalog(cat)
        return cat
    if args.corr is not None:
        return run_corr_cli(args)
    source = "builtin" if args.factor_key else "strategy"
    key = args.factor_key or args.strategy_key
    result = evaluate_factor(
        args.data,
        source=source,
        key=key,
        universe=args.universe,
        start=args.start,
        end=args.end,
        horizons=args.horizons,
        groups=args.groups,
        params=_parse_cli_params(args),
    )
    if args.json_out == "-":
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return result
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(out_path, result)

    f = result["factor"]
    cov = result["coverage"]
    src_label = "内置因子" if f["source"] == "builtin" else "策略信号"
    params_text = ", ".join(f"{k}={v}" for k, v in f["params"].items()) or "无"
    print(f"单因子检验 · {f['title']}（{src_label}: {f['key']}，参数: {params_text}）")
    print(f"股票池: {result['universe_title']} ({result['universe']}) | 区间: {result['actual_start']} 至 {result['actual_end']} | 快照: {result['snapshot']}")
    print(f"口径: {result['entry_rule']}")
    print(f"样本覆盖: {cov['trading_days']} 个交易日，日均成分 {cov['avg_constituents']} 只，"
          f"因子有效率 {cov['factor_valid_ratio'] * 100:.2f}%（缺失 {cov['factor_missing_days']} 股日）")
    print("\n持有期衰减对比:")
    print(f"{'持有期':<6} {'有效日':>6} {'均股数':>7} {'IC均值':>9} {'Rank IC':>9} {'Rank ICIR':>10} {'Rank IC胜率':>8} {'多空收益':>10} {'单调性':>8}")
    for h in result["horizons"]:
        hr = result["results"][str(h)]
        mono = _fmt_num(hr["monotonicity"], 2, signed=True)
        if hr["is_monotonic"]:
            mono += "*"
        print(f"{str(h) + '日':<6} {hr['evaluated_days']:>6d} {_fmt_num(hr['avg_n_stocks'], 1):>7} "
              f"{_fmt_num(hr['ic_mean'], 4, True):>9} {_fmt_num(hr['rank_ic_mean'], 4, True):>9} "
              f"{_fmt_num(hr['rank_icir'], 2, True):>10} {_fmt_pct(hr['rank_ic_positive_ratio'], False):>8} "
              f"{_fmt_pct(hr['long_short']['mean_return']):>10} {mono:>8}")

    primary = next((h for h in (5, *result["horizons"]) if str(h) in result["results"] and result["results"][str(h)]["evaluated_days"] > 0), result["horizons"][0])
    ph = result["results"][str(primary)]
    print(f"\n分组收益明细（持有 {primary} 日，{ph['quantile_days']} 个有效分组日，共 {result['groups']} 组，G1 最低 → G{result['groups']} 最高）:")
    print(f"{'分组':<6} {'平均收益':>10} {'胜率':>8} {'估算累计':>10} {'平均股数':>8}")
    for q in ph["quantiles"]:
        print(f"{q['label']:<6} {_fmt_pct(q['mean_return']):>10} {_fmt_pct(q['win_rate'], False):>8} "
              f"{_fmt_pct(q['cum_return']):>10} {_fmt_num(q['avg_count'], 1):>8}")
    ls = ph["long_short"]
    print(f"{'多空':<6} {_fmt_pct(ls['mean_return']):>10} {_fmt_pct(ls['win_rate'], False):>8} {_fmt_pct(ls['cum_return']):>10}")
    if args.json_out:
        print(f"\nJSON 结果已写入 {Path(args.json_out).resolve()}")
    return result


def _parse_cli_strategies(items, params, topk):
    if not items:
        return None, None
    if len(items) == 1 and ":" not in items[0]:
        return items[0], None
    specs = []
    explicit_weights = []
    for item in items:
        if ":" in item:
            name, w_str = item.split(":", 1)
            try:
                w = float(w_str)
            except ValueError as exc:
                raise ValueError(f"策略权重无效：{item}") from exc
            specs.append({"name": name.strip(), "weight": w, "count": topk, "params": dict(params)})
            explicit_weights.append(w)
        else:
            specs.append({"name": item.strip(), "weight": None, "count": topk, "params": dict(params)})
    missing = [s for s in specs if s["weight"] is None]
    if missing:
        rem = 1.0 - sum(explicit_weights)
        if rem <= 0:
            raise ValueError("已指定策略权重之和已超过或等于 1")
        each = rem / len(missing)
        for s in missing:
            s["weight"] = each
    return None, specs


def format_signals_text(res):
    lines = []
    snap_note = f"（由 {res['requested_date']} 对齐至最近交易日）" if res["date_snapped"] else ""
    exec_note = "（顺延估算）" if res["execution_date_estimated"] else ""
    strat_desc = " + ".join(
        f"{s['name']}({int(round(s['weight'] * 100))}%)" if res["multi_strategy"] else s["name"]
        for s in res["strategies"]
    )
    lines.append(f"=== Quant Seed 每日选股信号 ({res['snapshot']}) ===")
    lines.append(f"策略：{strat_desc}  |  股票池：{res['universe_label']} ({res['universe']})")
    lines.append(f"信号日期：{res['signal_date']}{snap_note}  |  计划执行日：{res['execution_date']}{exec_note}")
    lines.append(f"方案 {res['case_key']} · 仓位 {res['exposure']:.2%} · 间隔 {res['interval']} 个交易日，本次仅试算一次调仓")
    lines.append("以信号日收盘价估算。次日开盘价、停牌、涨跌停和除权可能影响成交，买单依赖卖单成交。")
    if res["unpriced_positions"]:
        lines.append("警告：缺价持仓保持不变，未计入预算，请人工核对。")
    cov = res["coverage"]
    lines.append(
        f"样本覆盖：成分 {cov['universe_count']} 只，有效价 {cov['valid_price_count']} 只，"
        f"有效打分 {cov['valid_score_count']} 只，缺价/停牌 {cov['missing_price_count']} 只"
    )
    sm = res["summary"]
    lines.append(
        f"资金概览：总预算 ¥{sm['total_budget']:,.2f}  |  预计市值 ¥{sm['estimated_invested']:,.2f}  |  "
        f"滑点 ¥{sm['estimated_slippage']:,.2f}  |  预估费用 ¥{sm['estimated_fees']:,.2f}  |  预计剩余 ¥{sm['estimated_cash_left']:,.2f}  "
        f"（预计持有入选股 {sm['tradable_count']}/{sm['selected_count']} 只）"
    )
    lines.append("")
    lines.append("【目标仓位清单】")
    lines.append(f"{'排名':>4}  {'代码':<10} {'参考价':>8} {'日涨跌':>8} {'目标权重':>8} {'预计股数':>8} {'收盘市值':>11}  说明")
    for row in res["targets"]:
        chg = f"{row['daily_change'] * 100:+.2f}%" if row["daily_change"] is not None else "—"
        lines.append(
            f"{row['rank']:>4}  {row['instrument']:<10} {row['reference_price']:>8.2f} {chg:>8} "
            f"{row['target_weight'] * 100:>7.2f}% {row['target_shares']:>8d} {row['estimated_value']:>11,.2f}  {row['note']}"
        )
    if res["rebalance_orders"]:
        lines.append("")
        lines.append("【调仓试算（先卖后买）】")
        lines.append(f"{'方向':<4}  {'代码':<10} {'现有':>8} {'目标':>8} {'变动':>8} {'估算成交价':>8} {'交易额':>11}  说明")
        for o in res["rebalance_orders"]:
            px = f"{o['estimated_price']:.2f}" if o["estimated_price"] is not None else "—"
            lines.append(
                f"{o['action']:<4}  {o['instrument']:<10} {o['current_shares']:>8d} {o['target_shares']:>8d} "
                f"{o['delta_shares']:>+8d} {px:>8} {o['estimated_value']:>11,.2f}  {o['note']}"
            )
    runners_up = [c for c in res["candidates"] if not c["selected"]][:5]
    if runners_up:
        lines.append("")
        lines.append("【候补前 5 名，多策略分数仅供展示】")
        for c in runners_up:
            chg = f"{c['daily_change'] * 100:+.2f}%" if c["daily_change"] is not None else "—"
            lines.append(
                f"  #{c['rank']:<3} {c['instrument']:<10} 分数 {c['score']:+.4f}  参考价 {c['reference_price']:.2f}  日涨跌 {chg}  {c['status']}"
            )
    return "\n".join(lines)


def run_signals(args):
    from .data import manager
    from .signals import export_signals_csv, generate_signals
    from .web.jobs import engine_lock

    params = _parse_cli_params(args)
    single_strategy, specs = _parse_cli_strategies(args.strategy, params, args.topk if args.topk is not None else 10)
    positions_input = args.positions
    if args.positions and not args.positions.lstrip().startswith(("[", "{")):
        p = Path(args.positions)
        if len(p.name.encode()) <= 255 and p.is_file():
            positions_input = p.read_text(encoding="utf-8")

    with manager.lock("snapshot.lock", shared=True, wait=True), engine_lock():
        result = generate_signals(
            args.data or snapshot.current(),
            universe=args.universe,
            requested_date=args.signal_date,
            topk=args.topk,
            cash=args.cash,
            exposure=args.exposure,
            strategy=single_strategy,
            params=params if specs is None and args.config is None else None,
            strategy_specs=specs,
            config_path=args.config,
            case_key=args.case,
            positions=positions_input,
            interval=args.interval,
        )
        if args.save_as is not None:
            from .paper import save_plan
            result["archive"] = save_plan(args.save_as, result)
            if args.json_out != "-":
                saved = result["archive"]
                print(f"已保存策略 #{saved['plan_id']} · 信号 #{saved['signal_id']}")

    if args.export_csv:
        saved = export_signals_csv(result, args.export_csv)
        if args.json_out != "-":
            print(f"CSV 已保存到 {saved.resolve()}")

    if args.json_out == "-":
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        if args.json_out:
            out_path = Path(args.json_out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            write_json(out_path, result)
            print(f"JSON 已保存到 {out_path.resolve()}")
        print(format_signals_text(result))
    return result


def run_paper(args):
    from . import paper
    from .data import manager
    from .web.jobs import engine_lock

    op = args.operation
    if op == "signal":
        result = paper.archived_signal(args.id)
    elif op == "history":
        result = paper.history(args.id)
    elif op == "session":
        result = paper.session(args.id, args.day)
    else:
        with manager.lock("snapshot.lock", shared=True, wait=True), engine_lock():
            data = args.data or snapshot.current()
            if op == "list":
                result = paper.overview(data)
            elif op == "open":
                result = paper.open_account(data, name=args.name, cash=args.cash, plan_id=args.plan,
                                            start=args.start, benchmark=args.benchmark)
            elif op == "sync":
                result = paper.advance(data, args.id, until=args.until, limit=2**31)
            elif op == "compare":
                result = paper.compare(data, args.id)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return result


def main():
    args = parse_args()
    try:
        if args.command == "serve":
            from .web.app import serve
            serve(args)
        elif args.command == "paper":
            run_paper(args)
        elif args.command == "signals":
            run_signals(args)
        elif args.command == "clean":
            policy = load_retention()
            if args.days is not None:
                policy = replace(policy, days=args.days)
            clean_runs(policy, dry_run=args.dry_run)
        elif args.command == "factor":
            if args.list:
                run_factor_cli(args)
            else:
                from .web.jobs import engine_lock
                with engine_lock():
                    run_factor_cli(args)
        else:
            from .web.jobs import engine_lock
            with engine_lock():
                run_experiment(args)
    except (ValueError, OSError) as exc:
        action = {"clean": "清理", "serve": "启动服务", "backtest": "回测", "factor": "因子检验",
                  "signals": "选股信号生成", "paper": "模拟账户操作"}[args.command]
        raise SystemExit(f"{action}失败，{exc}") from exc
