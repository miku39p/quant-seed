"""Retention for completed Quant Seed runs in the current working directory."""

import json
import re
import shutil
import sqlite3
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import _unique, runtime_section


@dataclass(frozen=True)
class Retention:
    auto_clean: bool = False
    days: int = 7
    keep_latest: int = 5

    def __post_init__(self):
        if type(self.auto_clean) is not bool:
            raise ValueError("cleanup.auto_clean 必须为 true 或 false")
        for field in ("days", "keep_latest"):
            value = getattr(self, field)
            if type(value) is not int or value < 1:
                raise ValueError(f"cleanup.{field} 必须为正整数")


def load_retention():
    try:
        return Retention(**runtime_section("cleanup"))
    except TypeError as exc:
        raise ValueError(f"configs/runtime.json 清理参数错误，{exc}") from exc


def finished_run_start(path):
    """Validate the run identity and terminal state before trusting its UTC timestamp."""
    if not re.fullmatch(r"backtest-[0-9]{8}T[0-9]{12}Z", path.name):
        return None
    if path.is_symlink() or not path.is_dir():
        return None
    config, manifest = path / "config.json", path / "manifest.json"
    if any(p.is_symlink() or not p.is_file() for p in (config, manifest)):
        return None
    try:
        info = json.loads(config.read_bytes(), object_pairs_hook=_unique)
        state = json.loads(manifest.read_bytes(), object_pairs_hook=_unique)
        if not isinstance(info, dict) or info.get("run_id") != path.name:
            return None
        if not isinstance(state, dict) or state.get("status") not in ("success", "incomplete"):
            return None
        cases = state.get("cases")
        if not isinstance(cases, dict) or not cases or not isinstance(info.get("cases"), dict):
            return None
        if cases.keys() != info["cases"].keys():
            return None
        allowed = ("success",) if state["status"] == "success" else ("success", "failed")
        if any(not isinstance(c, dict) or c.get("status") not in allowed for c in cases.values()):
            return None
        started = datetime.strptime(path.name, "backtest-%Y%m%dT%H%M%S%fZ")
        return started.replace(tzinfo=timezone.utc)
    except (OSError, ValueError):
        return None


@contextmanager
def archive_lock():
    """Serialize bookmark changes with the last retention check and removal."""
    import fcntl

    state = Path("state")
    state.mkdir(mode=0o700, exist_ok=True)
    with (state / "archive.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _referenced(run_id):
    from .storage import sqlite_database
    from .web.signal_tracks import DATABASE
    if not DATABASE.is_file():
        return False
    with sqlite_database(DATABASE) as db:
        columns = {r[1] for r in db.execute("PRAGMA table_info(tracks)")}
        return "run_id" in columns and bool(db.execute(
            "SELECT 1 FROM tracks WHERE run_id=? LIMIT 1", (run_id,)).fetchone())


def clean_runs(policy, *, dry_run=False, now=None, automatic=False):
    root = Path("runs")
    if root.is_symlink():
        raise ValueError("runs 是符号链接，已跳过清理")
    now = now or datetime.now(timezone.utc)
    entries = list(root.iterdir()) if root.exists() else []
    finished = sorted(
        ((stamp, p) for p in entries if (stamp := finished_run_start(p)) is not None),
        reverse=True,
    )
    count = size = 0
    for stamp, path in finished[policy.keep_latest:]:
        if (now - stamp).total_seconds() <= policy.days * 86400:
            continue
        marker = path / ".keep"
        if marker.is_symlink() or marker.exists():
            continue
        files = (p for p in path.rglob("*") if not p.is_symlink() and p.is_file())
        try:
            total = sum(p.stat().st_size for p in files)
        except FileNotFoundError:
            continue
        if _referenced(path.name):
            continue
        if not dry_run:
            # Recheck after scanning, in case another process protected the run.
            with archive_lock():
                if root.is_symlink() or finished_run_start(path) != stamp or marker.is_symlink() or marker.exists():
                    continue
                if _referenced(path.name):
                    continue
                shutil.rmtree(path)
        print(f"{'将删除' if dry_run else '已删除'} {path}  {total / 1024**2:.2f} MiB")
        size += total
        count += 1
    if not automatic or count:
        action = "预览，未删除文件，预计释放" if dry_run else "已删除，文件大小合计"
        print(f"识别到 {len(finished)} 次已结束回测，符合清理条件 {count} 次。{action} {size / 1024**2:.2f} MiB")


def auto_clean():
    try:
        policy = load_retention()
        if policy.auto_clean:
            clean_runs(policy, automatic=True)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"自动清理未完成，继续回测。{exc}", file=sys.stderr)
