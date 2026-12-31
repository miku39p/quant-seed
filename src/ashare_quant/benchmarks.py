"""Run-level benchmark NAVs shared by all cases. Only writers access market data."""

import csv
import math
from datetime import date

from .config import BENCHMARKS, DEFAULT_BENCHMARK, benchmark_code
from .periods import PeriodError
from .run_store import RUNS, RUN_ID, child, folder, load, read
from .storage import atomic_text, dump_json

FILE = "benchmarks.json"


def _archive(root, config):
    if (root / FILE).is_symlink():
        raise ValueError("基准归档路径无效")
    try:
        doc = read(root, FILE)
    except FileNotFoundError:
        raise ValueError("这次回测尚未归档基准曲线，请先补录。") from None
    windows = config.get("periods", [config])
    if (doc["version"] != 1 or doc["run_id"] != config["run_id"] or doc["snapshot"] != config["snapshot"]
            or len(doc["periods"]) != len(windows)):
        raise ValueError("基准归档与回测不匹配")
    for i, (part, window) in enumerate(zip(doc["periods"], windows, strict=True), 1):
        dates = part["dates"]
        if (not dates or dates[0] != str(window["actual_start"]) or dates[-1] != str(window["actual_end"])
                or len(dates) != window.get("trading_days", len(dates)) or dates != sorted(set(dates))
                or any(date.fromisoformat(day).isoformat() != day for day in dates)):
            raise PeriodError(i, "的基准归档交易日与回测不匹配")
    return doc


def _values(part, code, index):
    nav = part["curves"][code]["nav"]
    if (not isinstance(nav, list) or len(nav) != len(part["dates"])
            or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in nav)):
        raise PeriodError(index, f"的{BENCHMARKS[code]}归档净值无效")
    return nav


def benchmark_view(root, config, code, curve=None):
    benchmark_code(code)
    if curve is not None and not 1 <= curve <= len(config.get("periods", [config])):
        raise ValueError("回测区间不存在")
    result = dict(code=code, returns=[])
    try:
        doc = _archive(root, config)
        for i, part in enumerate(doc["periods"], 1):
            if code not in part["curves"]:
                if curve is None or i == curve:
                    reason = part["missing"].get(code)
                    if reason:
                        raise ValueError("归档未收录该曲线。" + reason)
                    raise PeriodError(i, f"未归档{BENCHMARKS[code]}净值曲线")
                result["returns"].append(None)
                continue
            nav = _values(part, code, i)
            result["returns"].append(nav[-1] - 1)
            if i == curve:
                result.update(dates=part["dates"], nav=nav)
    except (KeyError, TypeError, IndexError, OverflowError, AttributeError) as exc:
        raise ValueError("基准归档格式异常") from exc
    return result


def _check_original(root, manifest, index, dates, reference):
    """Legacy batches retained metrics only. Other cases have a full daily record."""
    verified = None
    for key, case in manifest["cases"].items():
        state = case["periods"][index-1] if "periods" in case else case
        if state["status"] != "success":
            continue
        if manifest.get("batch"):
            verified = reference
            if not math.isclose(state["metrics"]["benchmark_return"], reference[-1]-1, abs_tol=1e-10):
                raise PeriodError(index, "的原基准收益与补录行情不符")
        else:
            out = folder(root, key)
            if "periods" in case:
                out = child(out, f"p{index}")
            saved = []
            with child(out, "equity.csv").open(encoding="utf-8", newline="") as stream:
                for day, value, row in zip(dates, reference, csv.DictReader(stream), strict=True):
                    saved.append(float(row["benchmark_nav"]))
                    if day != row["datetime"] or not math.isclose(value, saved[-1], abs_tol=1e-10):
                        raise PeriodError(index, "的原基准曲线与补录行情不符")
            verified = saved
    return verified


def archive_benchmarks(root, config, data, *, manifest=None, dry_run=False):
    """Build or extend the archive atomically. Never replace a previously saved curve."""
    from .quality import benchmark_prices, benchmark_range, calendar, quotes

    source = data.resolve().name
    if manifest is None and source != config["snapshot"]:
        raise ValueError("行情与本次回测版本不符")
    original = benchmark_code(config.get("benchmark", DEFAULT_BENCHMARK))
    windows = config.get("periods", [config])
    path = root / FILE
    if path.is_symlink():
        raise ValueError("基准归档路径无效")
    if path.exists():
        doc = _archive(root, config)
        for i, part in enumerate(doc["periods"], 1):
            for code in part["curves"].keys() & BENCHMARKS.keys():
                _values(part, code, i)
        if all(BENCHMARKS.keys() <= part["curves"].keys() for part in doc["periods"]):
            return 0, doc
    else:
        doc = dict(version=1, run_id=config["run_id"], snapshot=config["snapshot"],
                   periods=[dict(curves={}, missing={}) for _ in windows])
    days = calendar(data)
    prices = {}
    added = 0
    for i, (window, part) in enumerate(zip(windows, doc["periods"], strict=True), 1):
        curves = part["curves"]
        needed = BENCHMARKS.keys() - curves.keys()
        if not needed:
            continue
        start, end = benchmark_range(days, window, i)
        dates = days[start:end]
        if part.setdefault("dates", dates) != dates:
            raise PeriodError(i, "的交易日与原归档不一致")
        if manifest is not None and not any(
                case.get("periods", [case])[i-1]["status"] == "success" for case in manifest["cases"].values()):
            continue
        for code in (original, *sorted(needed - {original})):
            try:
                if code not in prices:
                    prices[code] = quotes(data, code, "close", 0, len(days), len(days))
                values = benchmark_prices(days, prices[code], code, start, end, i)
                nav = (values[1:] / values[0]).tolist()
            except (ValueError, OSError) as exc:
                if code == original and manifest is not None:
                    raise
                part["missing"][code] = str(exc)
                continue
            origin = source
            if code == original and manifest is not None:
                nav = _check_original(root, manifest, i, dates, nav)
                if not manifest.get("batch"):
                    origin = config["snapshot"]
            if code in needed:
                curves[code] = dict(snapshot=origin, nav=nav)
                part["missing"].pop(code, None)
                added += 1
    if not dry_run and (added or manifest is None):
        atomic_text(path, dump_json(doc) + "\n")
    return added, doc


def backfill_runs(data, dry_run):
    """Run under the snapshot and engine locks. Serialize with deletion and retention."""
    from .cleanup import archive_lock

    if RUNS.is_symlink():
        raise ValueError("归档目录无效")
    total = failures = 0
    for path in sorted(RUNS.glob("backtest-*")):
        if not RUN_ID.fullmatch(path.name):
            continue
        try:
            with archive_lock():
                root, config, manifest = load(path.name)
                if manifest["status"] not in ("success", "incomplete"):
                    continue
                added, doc = archive_benchmarks(root, config, data, manifest=manifest, dry_run=dry_run)
                total += added
                print(path.name, "待补录" if dry_run else "已补录", added)
                for part in doc["periods"]:
                    for reason in part["missing"].values():
                        print(" ", reason)
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
            failures += 1
            print(path.name, "跳过", exc)
    print(f"行情 {data.resolve().name}，{'待补录' if dry_run else '已补录'} {total} 条曲线")
    if failures:
        raise ValueError(f"{failures} 次回测未通过核对")
