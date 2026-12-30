"""Resolve named snapshots. Only a fully validated directory can become active."""

import json
import logging
import os
import struct
from datetime import date
from functools import lru_cache
from pathlib import Path

ROOT = Path("data/qlib")
INITIAL = "2026-12-14"


def dated(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def current():
    pointer = ROOT / "current.json"
    if not pointer.exists():
        return ROOT / INITIAL
    try:
        tag = json.loads(pointer.read_bytes())["version"]
    except (KeyError, TypeError, ValueError, RecursionError):
        logging.exception("行情版本指针损坏，尝试从已安装快照恢复")
        for directory in sorted(ROOT.iterdir(), reverse=True):
            if not dated(directory.name) or directory.is_symlink():
                continue
            marker = directory / "source.json"
            if not marker.is_file() or marker.is_symlink():
                continue
            try:
                info = json.loads(marker.read_bytes())
                if info["version"] == directory.name and info["source"] == "github":
                    validate(directory, None, info["target"])
                    return directory
            except (KeyError, ValueError, TypeError, OSError, RecursionError):
                continue
        return ROOT / INITIAL
    if not dated(tag) or (ROOT / tag).is_symlink():
        raise ValueError("行情版本指针无效")
    return ROOT / tag


def for_run(pinned, config):
    """Resolve only a dated child of our own root, never an archived arbitrary path."""
    if pinned is not None:
        return pinned
    tag = config.get("snapshot")
    if dated(tag) and not (ROOT / tag).is_symlink():
        return ROOT / tag
    return current()


@lru_cache(maxsize=8)
def disk_bytes(path, stamp):
    total = 0
    for base in ("features", "calendars", "instruments"):
        folder = path / base
        if folder.is_symlink():
            continue
        for directory, _, files in os.walk(folder):
            total += Path(directory).stat().st_blocks * 512
            for name in files:
                total += (Path(directory) / name).lstat().st_blocks * 512
    return total


def describe(path):
    path = path.resolve()
    file = path / "calendars/day.txt"
    days = file.read_text().split() if file.is_file() else []
    return dict(version=path.name if days else None, first=days[0] if days else None,
                last=days[-1] if days else None, days=len(days),
                size=disk_bytes(path, file.stat().st_mtime_ns) if days else 0)


def expected_end(path):
    """Last trading day a snapshot must end on. Snapshots from before manifests use their directory name."""
    file = path / "source.json"
    if file.is_file():
        end = json.loads(file.read_text()).get("target")
        if dated(end):
            return end
    return path.name


def validate(root, previous, end):
    from ..config import DEFAULT_BENCHMARK, UNIVERSES
    from ..quality import FIELDS, benchmark_windows, calendar, membership

    days = calendar(root)
    if days[-1] != end:
        raise ValueError("交易日历末日与发布的交易日不符")
    if previous is not None and (previous / "calendars/day.txt").exists():
        old = calendar(previous)
        if len(old) >= len(days) or days[:len(old)] != old:
            raise ValueError("新交易日历没有延续当前快照，请核对历史日期")
    future_file = root / "calendars/day_future.txt"
    if not future_file.is_file():
        raise ValueError("缺少未来交易日历")
    future = future_file.read_text().split()
    if future[:len(days)] != days or len(future) <= len(days) or future != sorted(set(future)) or not all(map(dated, future)):
        raise ValueError("未来交易日历无效")
    instruments = membership(root, "all", days)
    for universe in UNIVERSES:
        membership(root, universe, days)
    if len(days) < 2:
        raise ValueError("交易日历过短")
    benchmark_windows(root, DEFAULT_BENCHMARK, [dict(actual_start=days[-1], actual_end=days[-1])])
    for code in instruments:
        directory = root / "features" / code.lower()
        for field in FIELDS:
            file = directory / f"{field}.day.bin"
            size = file.stat().st_size if file.is_file() else 0
            if size < 8 or size % 4:
                raise ValueError(f"{code} 的 {field} 文件不完整")
            with file.open("rb") as stream:
                offset, = struct.unpack("<f", stream.read(4))
            if not offset.is_integer() or offset < 0 or offset + size // 4 - 1 > len(days):
                raise ValueError(f"{code} 的 {field} 文件与日历不匹配")
    return len(days)
