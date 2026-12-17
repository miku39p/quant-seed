"""Run one strategy configuration over an explicit date range."""

import argparse
import json
import math
import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, timezone
from importlib.metadata import version
from pathlib import Path

from .cleanup import auto_clean, clean_runs, load_retention
from .config import parse_config, trading_options
from .provenance import project_info, snapshot_info

DEFAULT_DATA = Path("data/qlib/2026-12-14")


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
    serve.add_argument("--data", type=Path, default=DEFAULT_DATA)
    serve.add_argument("--public-host", help="Cloudflare Access 保护的 HTTPS 域名，不含协议和路径")
    serve.add_argument("--min-free-mb", type=int, help="启动回测所需的最低可用内存（MiB）")
    clean = commands.add_parser("clean", help="清理过期的历史回测", allow_abbrev=False)
    clean.add_argument("--dry-run", action="store_true", help="仅预览待删除目录和预计释放空间")
    clean.add_argument("--days", type=int, help="覆盖本次清理的保留天数，至少 1 天")
    run = commands.add_parser("backtest", help="按策略 JSON 运行历史回测", allow_abbrev=False)
    run.add_argument("--config", type=Path, required=True, help="策略配置文件")
    run.add_argument("--start", type=iso_date, required=True, help="开始日期 YYYY-MM-DD")
    run.add_argument("--end", type=iso_date, required=True, help="结束日期 YYYY-MM-DD")
    run.add_argument("--data", type=Path, default=DEFAULT_DATA, help="Qlib 数据快照目录")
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
    args = parser.parse_args(argv)
    if args.command == "serve":
        if not 1 <= args.port <= 65535 or (args.min_free_mb is not None and args.min_free_mb < 0):
            serve.error("端口或内存下限无效")
        return args
    if args.command == "clean":
        if args.days is not None and args.days < 1:
            clean.error("--days 必须为正整数")
        return args
    try:
        vars(args).update(trading_options(vars(args)))
    except (ValueError, OSError) as exc:
        run.error(str(exc))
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


def run_experiment(args, *, progress=None, raw=None, run_id=None, name=None):
    if raw is None:
        raw = args.config.read_bytes()
    doc, cases = parse_config(raw)
    from .backtest import BENCHMARK, prepare_period, simulate
    from .exchange import RULESET, TICK_CNY
    from .metrics import ANNUAL_DAYS, RISK_FREE_RATE
    from .report import save_comparison, save_report

    period = prepare_period(args)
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
    if name:
        write_json(root / "notes.json", {"name": name, "note": ""})
    (root / "input.json").write_bytes(raw)
    config = dict(
        **doc, **vars(args), ruleset=RULESET, tick_cny=TICK_CNY,
        run_id=run_id, snapshot=args.data.resolve().name,
        data_path=args.data.resolve(), actual_start=period.days[0].date(),
        actual_end=period.days[-1].date(), benchmark=BENCHMARK, deal_price="open",
        **provenance, pyqlib=version("pyqlib"), pandas=version("pandas"), **qlib_revision(),
        input_hash_format="pandas-u64-sha256-v1", annualization_days=ANNUAL_DAYS,
        risk_free_rate=RISK_FREE_RATE,
    )
    write_json(root / "config.json", config)
    manifest = {"status": "running", "cases": {key: {"status": "pending"} for key in cases}}
    status_file = root / "manifest.json"
    write_json(status_file, manifest)
    results = {}
    for index, (key, case) in enumerate(cases.items()):
        out = root / "cases" / key
        out.mkdir(parents=True)
        print(f"运行 {key} · {case.universe}", flush=True)
        try:
            def step(day, total):
                stage = f"模拟第 {day}/{total} 日" if day else "准备行情"
                progress(run_id, f"{key} · {stage}", int(99 * (index + day / total) / len(cases)))

            if progress:
                step(0, len(period.days))
            inputs_hash, *result = simulate(args, case, period, step if progress else None)
            if progress:
                progress(run_id, f"{key} · 生成报告", int(99 * (index + 1) / len(cases)))
            results[key] = save_report(out, key, case, args.cash, config, *result)
            manifest["cases"][key] = {"status": "success", "inputs_sha256": inputs_hash}
            print(f"结果已保存到 {out.resolve()}")
        except Exception as exc:
            # 一个方案失败时继续其他独立账户，禁止对未完成的实验出汇总报告。
            manifest["cases"][key] = {"status": "failed", "error": str(exc)}
            print(f"方案 {key} 失败，{exc}", file=sys.stderr)
        write_json(status_file, manifest)

    if len(results) < len(cases):
        manifest["status"] = "incomplete"
        write_json(status_file, manifest)
        raise ValueError(f"实验未完成，详见 {status_file.resolve()}")
    if len(results) > 1:
        try:
            save_comparison(root, args.config.stem, cases, results, args.export_html)
        except Exception as exc:
            manifest.update(status="incomplete", error=str(exc))
            write_json(status_file, manifest)
            raise
        print(f"对比结果已保存到 {root.resolve()}")
    manifest["status"] = "success"
    write_json(status_file, manifest)
    return root


def main():
    args = parse_args()
    try:
        if args.command == "serve":
            from .web.app import serve
            serve(args)
        elif args.command == "clean":
            policy = load_retention()
            if args.days is not None:
                policy = replace(policy, days=args.days)
            clean_runs(policy, dry_run=args.dry_run)
        else:
            from .web.jobs import engine_lock
            with engine_lock():
                run_experiment(args)
    except (ValueError, OSError) as exc:
        action = {"clean": "清理", "serve": "启动服务", "backtest": "回测"}[args.command]
        raise SystemExit(f"{action}失败，{exc}") from exc
