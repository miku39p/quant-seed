"""Read only allowlisted artifacts from a validated, local run directory."""

import csv
import json
import re
import threading
import time
from functools import lru_cache
from pathlib import Path

from ..config import TRADING_DEFAULTS
from ..cleanup import archive_lock
from ..cli import write_json
from ..report_view import execution_label, render_case, render_comparison
from .jobs import database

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
    return root, config, manifest


def folder(root, key):
    if not CASE.fullmatch(key):
        raise FileNotFoundError
    return child(child(root, "cases"), key)


_index_lock = threading.Lock()
_last_sync = None


def _summary(run_id):
    root, config, manifest = load(run_id)
    cases = []
    for key, state in manifest["cases"].items():
        metrics = {}
        if state["status"] == "success":
            metrics = read(folder(root, key), "metrics.json")
        cases.append(dict(key=key, status=state["status"], error=state.get("error"),
                          metrics=metrics, config=config["cases"][key]))
    notes = read(root, "notes.json") if (root / "notes.json").is_file() else {}
    marker = root / ".keep"
    return dict(id=run_id, status=manifest["status"], cases=cases,
                name=notes.get("name", ""), note=notes.get("note", ""),
                favorite=marker.exists() or marker.is_symlink(),
                options={k: config.get(k) for k in OPTIONS},
                comparison=manifest["status"] == "success" and len(cases) > 1)


def _stamp(path):
    # Each manifest, config and notes write is an atomic rename in this directory.
    return ":".join(str(f.lstat().st_mtime_ns) for f in (path, path / "manifest.json", path / "config.json"))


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
        root, _, _ = load(run_id)
        marker = root / ".keep"
        if any(p.is_symlink() for p in (marker, root / "notes.json", root / "notes.tmp")):
            raise ValueError("无法编辑链接文件")
        _last_sync = None
        if data.keys() & {"name", "note"}:
            before = _summary(run_id)
            write_json(root / "notes.json", {k: data.get(k, before[k]).strip() for k in ("name", "note")})
        if data.get("favorite"):
            marker.touch(exist_ok=True)
        elif data.get("favorite") is False and marker.exists():
            if not marker.is_file() or marker.stat().st_size:
                raise ValueError(".keep 含有自定义内容，请手动管理")
            marker.unlink()
        return _summary(run_id)


def report(run_id, key, *, link_cases=True):
    root, config, manifest = load(run_id)
    if key:
        if manifest["cases"].get(key, {}).get("status") != "success":
            raise FileNotFoundError
        out = folder(root, key)
        return render_case(out, key, config, read(out, "metrics.json"))
    if manifest["status"] != "success" or len(config["cases"]) < 2:
        raise FileNotFoundError
    items = {}
    for name, case in config["cases"].items():
        out = folder(root, name)
        items[name] = (out, case["portfolio"], read(out, "metrics.json"))
    return render_comparison(run_id, items, link_cases=link_cases)


def artifact(run_id, key, name):
    root, _, manifest = load(run_id)
    if (manifest["cases"].get(key, {}).get("status") != "success"
            or name not in ("equity.csv", "positions.csv", "fills.csv", "orders.csv")):
        raise FileNotFoundError
    return child(folder(root, key), name)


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
