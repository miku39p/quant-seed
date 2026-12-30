"""Manage validated local runs and serve only allowlisted artifacts."""

import csv
import json
import re
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path

from ..attribution import attribute
from ..config import DEFAULT_BENCHMARK, TRADING_DEFAULTS, benchmark_code
from ..cleanup import archive_lock, finished_run_start
from ..cli import write_json
from ..periods import period_rows, save_period_summary
from ..report_view import execution_label, render_case, render_comparison, render_periods
from ..stock_pnl import analyze
from .. import robustness, trials
from .jobs import Busy, database

RUNS = Path("runs")
RUN_ID = re.compile(r"backtest-[0-9]{8}T[0-9]{12}Z")
CASE = re.compile(r"[a-z][a-z0-9_]{0,63}")
OPTIONS = ("start", "end", "cash", "snapshot", "benchmark", "quant_seed", "ruleset",
           "actual_start", "actual_end", *TRADING_DEFAULTS)


def child(root, name):
    path = root / name
    if path.is_symlink() or not path.exists():
        raise FileNotFoundError
    return path


def read(root, name):
    return json.loads(child(root, name).read_bytes())


def load(run_id):
    if RUNS.is_symlink() or not RUN_ID.fullmatch(run_id):
        raise FileNotFoundError
    root = child(RUNS, run_id)
    config = read(root, "config.json")
    manifest = read(root, "manifest.json")
    if (config["run_id"] != run_id or config["cases"].keys() != manifest["cases"].keys()
            or not all(CASE.fullmatch(k) for k in config["cases"])):
        raise FileNotFoundError
    if "batch" in config:
        if (not manifest.get("batch") or "periods" not in config or
                len(config["batch"]["base"]) != 1 or not CASE.fullmatch(next(iter(config["batch"]["base"])))):
            raise ValueError("批量测试记录不完整")
    if "periods" in config:
        periods = config["periods"]
        if not isinstance(periods, list) or len(periods) < (1 if "batch" in config else 2) or any(
                len(c["periods"]) != len(periods) for c in manifest["cases"].values()):
            raise ValueError("多区间回测记录不完整")
    return root, config, manifest


def folder(root, key):
    if not CASE.fullmatch(key):
        raise FileNotFoundError
    return child(child(root, "cases"), key)


def account(root, manifest, token):
    if manifest.get("batch"):
        raise FileNotFoundError
    # The separator cannot occur in user-supplied case names.
    key, _, suffix = token.partition("~")
    state = manifest["cases"].get(key, {})
    if "periods" in state:
        if not re.fullmatch(r"[1-9][0-9]{0,8}", suffix) or int(suffix) > len(state["periods"]):
            raise FileNotFoundError
        state = state["periods"][int(suffix) - 1]
    elif token != key:
        raise FileNotFoundError
    if state.get("status") != "success":
        raise FileNotFoundError
    out = folder(root, key)
    return key, child(out, f"p{suffix}") if suffix else out


_index_lock = threading.Lock()
_last_sync = None


def batch_details(run_id, *, hide_validation=False):
    """Web rankings must exclude holdout returns, including for legacy reports."""
    _, config, manifest = load(run_id)
    if "batch" not in config:
        raise FileNotFoundError
    groups = []
    for k, state in manifest["cases"].items():
        parts = state["periods"]
        if hide_validation and config["batch"]["holdout"]:
            parts = [*parts[:-1], {"status": parts[-1]["status"], "reserved": True}]
        groups.append(dict(key=k, config=config["cases"][k], parts=parts))
    return groups


def robustness_details(run_id, choice=None):
    _, config, manifest = load(run_id)
    if "batch" not in config:
        raise FileNotFoundError
    batch = config["batch"]
    response = dict(stress=[spec | result for spec, result in zip(batch.get("plan", []),
                                                                  manifest.get("stress", []), strict=True)])
    if choice is not None:
        if not isinstance(choice, dict) or set(choice) != {"key", "reason"} or not batch["holdout"]:
            raise ValueError("请选择验证组合并填写依据")
        key = choice["key"]
        if (not isinstance(key, str) or manifest["status"] == "running"
                or manifest["cases"].get(key, {}).get("status") != "success"):
            raise ValueError("请选择已完成的参数组合")
        response["selection"] = trials.validation(run_id, key, choice["reason"])
        response["validation"] = manifest["cases"][key]["periods"][-1]
    elif batch["holdout"]:
        response["selection"] = trials.validation(run_id)
        window = config["periods"][-1]
        uses = trials.other_uses(run_id, next(iter(batch["base"].values())), window)
        # A source created before the journal was introduced can still disclose the holdout.
        source, _, key = batch.get("source", "").partition("/")
        if source and source not in uses:
            try:
                _, original, state = load(source)
            except (FileNotFoundError, ValueError):
                response["unknown_source"] = True
            else:
                if state["cases"].get(key, {}).get("status") == "success" and any(
                        w["actual_start"] <= window["actual_end"] and w["actual_end"] >= window["actual_start"]
                        for w in original.get("periods") or [original]):
                    uses.add(source)
        response["prior"] = len(uses)
    return response


def _summary(run_id):
    root, config, manifest = load(run_id)
    cases = []
    batch = config.get("batch")
    if batch:
        key, template = next(iter(batch["base"].items()))
        cases.append(dict(key=key, config=template, status=manifest["status"]))
        parts = [p["status"] for state in manifest["cases"].values() for p in state["periods"]]
        stress = manifest.get("stress", [])
        batch = dict(grid=batch["grid"], labels=batch["labels"], holdout=batch["holdout"],
                     study=batch.get("study"), source=batch.get("source"), stress=batch.get("stress"),
                     baseline=batch.get("baseline"), control=batch.get("control"),
                     summary=robustness.summary(config, manifest),
                     stress_count=len(stress), stress_failed=sum(row["status"] == "failed" for row in stress),
                     groups=len(manifest["cases"]), completed=parts.count("success"), failed=parts.count("failed"))
    else:
        for key, state in manifest["cases"].items():
            metrics = {}
            if "periods" not in config and state["status"] == "success":
                metrics = read(folder(root, key), "metrics.json")
            cases.append(dict(key=key, status=state["status"], error=state.get("error"),
                              metrics=metrics, config=config["cases"][key]))
        if "periods" in config:
            by_key = {c["key"]: c for c in cases}
            for row in period_rows(root, config, manifest):
                by_key[row["case"]].setdefault("periods", []).append(row)
    notes = read(root, "notes.json") if (root / "notes.json").is_file() else {}
    marker = root / ".keep"
    return dict(id=run_id, status=manifest["status"], cases=cases, batch=batch,
                name=notes.get("name", ""), note=notes.get("note", ""),
                favorite=marker.exists() or marker.is_symlink(),
                options={k: config.get(k) for k in (*OPTIONS, "periods", "analysis")},
                comparison=(not batch and ("periods" in config or (manifest["status"] == "success" and len(cases) > 1))))


def _stamp(path):
    # Each manifest, config and notes write is an atomic rename in this directory.
    return "v1:" + ":".join(str(f.lstat().st_mtime_ns) for f in (path, path / "manifest.json", path / "config.json"))


def history(force=False):
    """The run directory is authoritative. SQLite only caches validated summaries."""
    global _last_sync
    with _index_lock, database() as db:
        if RUNS.is_symlink():
            return []
        if not RUNS.is_dir():
            db.execute("DELETE FROM runs")
            _last_sync = None
            return []
        clock = time.monotonic()
        stamp = (str(RUNS.resolve()), RUNS.stat().st_mtime_ns)
        if force or not _last_sync or _last_sync[0] != stamp or clock - _last_sync[1] >= 5:
            old = dict(db.execute("SELECT id,stamp FROM runs"))
            changes = []
            for path in RUNS.iterdir():
                if not RUN_ID.fullmatch(path.name) or path.is_symlink():
                    continue
                try:
                    version = _stamp(path)
                    if force or old.get(path.name) != version:
                        raw = json.dumps(_summary(path.name), allow_nan=False, ensure_ascii=False)
                        changes.append((path.name, version, raw))
                    old.pop(path.name, None)
                except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    continue
            if changes or old:
                db.executemany("INSERT OR REPLACE INTO runs VALUES (?,?,?)", changes)
                db.executemany("DELETE FROM runs WHERE id=?", [(key,) for key in old])
                db.commit()
            _last_sync = stamp, clock
        summaries = [json.loads(row[0]) for row in db.execute("SELECT summary FROM runs ORDER BY id DESC")]
        if any(item["status"] == "running" for item in summaries):
            _last_sync = None
        return summaries


def annotate(run_id, data):
    global _last_sync
    if not isinstance(data, dict) or not data or data.keys() - {"name", "note", "favorite"}:
        raise ValueError("只能编辑名称、备注和收藏")
    for field, limit in (("name", 80), ("note", 2000)):
        if field in data and (not isinstance(data[field], str) or len(data[field]) > limit):
            raise ValueError(f"{field} 最多 {limit} 字")
    if "favorite" in data and type(data["favorite"]) is not bool:
        raise ValueError("收藏状态无效")
    with _index_lock, archive_lock():
        root, config, _ = load(run_id)
        marker = root / ".keep"
        if any(p.is_symlink() for p in (marker, root / "notes.json", root / "notes.tmp")):
            raise ValueError("无法编辑链接文件")
        _last_sync = None
        if data.keys() & {"name", "note"}:
            before = _summary(run_id)
            write_json(root / "notes.json", {k: data.get(k, before[k]).strip() for k in ("name", "note")})
            if "name" in data:
                from . import signal_tracks
                if signal_tracks.DATABASE.is_file():
                    signal_tracks.renamed(run_id, signal_tracks.source_name(root, config))
        if data.get("favorite"):
            marker.touch(exist_ok=True)
        elif data.get("favorite") is False and marker.exists():
            if not marker.is_file() or marker.stat().st_size:
                raise ValueError(".keep 含有自定义内容，请手动管理")
            marker.unlink()
        return _summary(run_id)


def delete_case(run_id, key, expected_keys):
    """Delete exactly the selected case, guarding against stale confirmation dialogs."""
    global _last_sync
    with _index_lock, archive_lock():
        root, config, manifest = load(run_id)
        batch = config.get("batch")
        keys = list(batch["base"] if batch else manifest["cases"])
        if key not in keys:
            raise FileNotFoundError
        if not finished_run_start(root):
            raise Busy("回测尚未结束，无法删除")
        if expected_keys != keys:
            raise Busy("方案列表已变化，请刷新后再试")
        marker = root / ".keep"
        if marker.exists() or marker.is_symlink():
            raise Busy("请先取消收藏再删除")
        if not batch:
            target = folder(root, key)
            if not target.is_dir():
                raise FileNotFoundError
        with database() as db:
            if db.execute("""SELECT 1 FROM jobs LEFT JOIN screens ON screens.job=jobs.id
                             WHERE (jobs.run_id=? OR screens.active_run=?)
                             AND status IN ('running','cancelling','queued')""", (run_id, run_id)).fetchone():
                raise Busy("任务尚未结束，无法删除")
        _last_sync = None
        if len(keys) == 1:
            with tempfile.TemporaryDirectory(dir=RUNS) as tmp:
                root.rename(Path(tmp) / "removed")
            return
        del config["cases"][key], manifest["cases"][key]
        if all(c["status"] == "success" for c in manifest["cases"].values()):
            manifest["status"] = "success"
        with tempfile.TemporaryDirectory(dir=RUNS) as tmp:
            stage = Path(tmp)
            write_json(stage / "config.json", config)
            write_json(stage / "manifest.json", manifest)
            if (root / "input.json").exists():
                original = read(root, "input.json")
                original["cases"].pop(key)
                write_json(stage / "input.json", original)
            files = ["config.json", "manifest.json", "input.json", "comparison.csv",
                     "equity.csv", "monthly.csv", "comparison.html", "periods.csv"]
            for name in files:
                path = root / name
                if path.is_symlink() or (path.exists() and not path.is_file()):
                    raise ValueError("归档文件路径无效")
            if "periods" in config:
                save_period_summary(root, stage, config, manifest, root.name)
            elif len(config["cases"]) > 1 and manifest["status"] == "success":
                _filter_comparison(root, stage, key, config)
            # Stage all writes first. Keep the originals until the replacement
            # metadata and remaining summary have both been validated.
            backups = stage / "backups"
            backups.mkdir()
            moved = []
            try:
                for path in [target, *(root / name for name in files)]:
                    if path.exists():
                        backup = backups / ("case" if path == target else path.name)
                        path.rename(backup)
                        moved.append((path, backup))
                for name in files:
                    if (stage / name).exists():
                        (stage / name).rename(root / name)
                _summary(run_id)
            except Exception:
                for path, backup in reversed(moved):
                    backup.replace(path)
                raise


def _filter_comparison(root, stage, key, config):
    for name in ("comparison.csv", "monthly.csv", "equity.csv"):
        if not (root / name).exists():
            continue
        with (root / name).open(encoding="utf-8", newline="") as src, \
                (stage / name).open("w", encoding="utf-8", newline="") as dst:
            rows = csv.reader(src)
            header = next(rows)
            index = header.index(key if name == "equity.csv" else "case")
            writer = csv.writer(dst, lineterminator="\n")
            if name == "equity.csv":
                writer.writerow(header[:index] + header[index+1:])
                writer.writerows(row[:index] + row[index+1:] for row in rows)
            else:
                writer.writerow(header)
                writer.writerows(row for row in rows if row[index] != key)
    if (root / "comparison.html").exists():
        items = {k: (folder(root, k), v["portfolio"], read(folder(root, k), "metrics.json"))
                 for k, v in config["cases"].items()}
        html = render_comparison(root.name, items, config.get("benchmark", DEFAULT_BENCHMARK))
        (stage / "comparison.html").write_text(html, encoding="utf-8")


def benchmark_view(data, config, code, curve=None):
    from ..quality import benchmark_windows
    if data is None or config.get("snapshot") != data.resolve().name:
        raise ValueError("当前行情与回测快照不同，无法切换基准")
    if not (data / "calendars/day.txt").is_file():
        raise ValueError("原行情快照已清理或不可用，无法切换基准。仍可查看归档结果。")
    return benchmark_windows(data, code, config.get("periods", [config]), curve=curve)


def report(run_id, key, *, link_cases=True, data=None, benchmark=None):
    root, config, manifest = load(run_id)
    if "batch" in config:
        raise FileNotFoundError
    original = config.get("benchmark", DEFAULT_BENCHMARK)
    code = original if benchmark is None else benchmark_code(benchmark)
    view = None
    if key:
        name, out = account(root, manifest, key)
    if code != original:
        period = None if "periods" in config else 1
        if key and "~" in key:
            period = int(key.partition("~")[2])
        view = benchmark_view(data, config, code, period)
        config = dict(config, benchmark=code)
    if key:
        return render_case(out, name, config, read(out, "metrics.json"), view=view)
    if "periods" in config:
        records = list(period_rows(root, config, manifest))
        if view:
            for row in records:
                if row["status"] == "success":
                    value = view["returns"][row["period"] - 1]
                    row.update(benchmark_return=value, excess_return=row["net_return"] - value)
        title = read(root, "notes.json").get("name") if (root / "notes.json").exists() else ""
        return render_periods(title or run_id, config, records, link_cases=link_cases, web=True,
                              switched=view is not None)
    if manifest["status"] != "success" or len(config["cases"]) < 2:
        raise FileNotFoundError
    items = {}
    for name, case in config["cases"].items():
        out = folder(root, name)
        items[name] = (out, case["portfolio"], read(out, "metrics.json"))
    return render_comparison(run_id, items, code, link_cases=link_cases, view=view)


def artifact(run_id, key, name):
    root, _, manifest = load(run_id)
    if name not in ("equity.csv", "positions.csv", "fills.csv", "orders.csv"):
        raise FileNotFoundError
    _, out = account(root, manifest, key)
    return child(out, name)


def attribution(run_id, key):
    try:
        root, config, manifest = load(run_id)
        name, out = account(root, manifest, key)
        return attribute(out, config["cases"][name], read(out, "metrics.json"))
    except (ArithmeticError, KeyError, TypeError, csv.Error) as exc:
        raise ValueError("策略贡献所需的归档记录不完整或格式异常") from exc


def risk_events(run_id, key):
    root, config, manifest = load(run_id)
    name, out = account(root, manifest, key)
    case_cfg = config["cases"][name]
    path = out / "risk_events.json"
    if path.is_file() and not path.is_symlink():
        return read(out, "risk_events.json")
    return dict(
        signal_risk=case_cfg.get("signal_risk"),
        account_risk=case_cfg.get("account_risk"),
        signal_risk_events=[],
        account_risk_events=[],
    )


def stock_pnl(run_id, key, instrument=None):
    out = artifact(run_id, key, "fills.csv").parent
    try:
        return analyze(out, read(out, "metrics.json"), instrument)
    except (ArithmeticError, KeyError, TypeError, csv.Error) as exc:
        raise ValueError("个股分析所需的归档记录不完整或格式异常") from exc


def series(run_id, key, *, daily=False):
    dates, nav, bench = [], [], []
    account = []
    with artifact(run_id, key, "equity.csv").open(encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            dates.append(row["datetime"])
            nav.append(float(row["nav"]))
            bench.append(float(row["benchmark_nav"]))
            if daily:
                account.append(dict(cash=float(row["cash"]), value=float(row["value"]),
                                    total=float(row["account"])))
    result = dict(dates=dates, nav=nav, bench=bench)
    if daily:
        for name in ("positions", "orders"):
            path = artifact(run_id, key, name + ".csv")
            _, _, _, days = record_index(path)
            for date, item in zip(dates, account):
                item[name] = days.get(date, (0, 0))[1]
        result["account"] = account
    return result


def record_index(path):
    stat = path.stat()
    return _offsets(path.resolve(), stat.st_ino, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=16)
def _offsets(path, inode, mtime, size):
    """Page and day offsets for the engine's date-ordered, single-line CSV records."""
    pages, days = [], {}
    total = 0
    with path.open("rb") as stream:
        fields = next(csv.reader([stream.readline().decode("utf-8")]))
        if not fields:
            raise ValueError("明细缺少表头")
        if fields[:2] == ["signal_date", "trade_date"]:
            start = 11
        elif fields[0] in ("date", "trade_date"):
            start = 0
        else:
            raise ValueError("明细缺少首列日期")
        offset = stream.tell()
        for line in stream:
            date = line[start:start + 10].decode("ascii")
            if total % 30 == 0:
                pages.append(offset)
            if date not in days:
                days[date] = [offset, 0]
            days[date][1] += 1
            offset += len(line)
            total += 1
    return fields, total, pages, days


def records(run_id, key, name, date, page):
    if name not in ("positions", "fills", "orders") or page < 1:
        raise FileNotFoundError
    path = artifact(run_id, key, name + ".csv")
    fields, total, pages, days = record_index(path)
    skip = (page - 1) * 30
    if date:
        offset, total = days.get(date, (0, 0))
    if skip >= total:
        return dict(total=total, rows=[])
    with path.open("rb") as stream:
        stream.seek(offset if date else pages[page - 1])
        if date:
            for _ in range(skip):
                stream.readline()
        lines = (stream.readline().decode("utf-8") for _ in range(min(30, total - skip)))
        rows = list(csv.DictReader(lines, fieldnames=fields))
    if name == "orders":
        for row in rows:
            row["execution"] = execution_label(row)
    return dict(total=total, rows=rows)
