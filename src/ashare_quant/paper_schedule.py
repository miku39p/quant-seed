"""Trading calendar scheduling, signal-day projection, and benchmark curve helpers for paper trading."""

import json
import math
import re
from bisect import bisect_left
from datetime import date, timedelta

from . import signal_tracks
from .config import benchmark_code
from .paper_store import _binding
from .quality import calendar, quotes


def _index_of(sorted_days, target):
    """O(log N) lookup on a sorted ISO trading-day list, returning -1 when absent."""
    if not isinstance(target, str):
        return -1
    idx = bisect_left(sorted_days, target)
    return idx if idx < len(sorted_days) and sorted_days[idx] == target else -1


def _calendar(data):
    days = calendar(data)
    path = data / "calendars/day_future.txt"
    future = path.read_text().split() if path.is_file() else []
    schedule = future if future[:len(days)] == days and future == sorted(set(future)) else days
    return days, schedule


def _is_signal_day(schedule, track_start, interval, day):
    """Signal days start on track_start and repeat every interval sessions going forward."""
    base = _index_of(schedule, track_start)
    index = _index_of(schedule, day)
    if base < 0 or index < 0:
        return False
    offset = index - base
    return offset >= 0 and offset % interval == 0


def _project_day(schedule, idx):
    """Return (YYYY-MM-DD, estimated) for index idx in schedule, projecting weekdays past schedule end."""
    if idx < len(schedule):
        return schedule[idx], False
    candidate = date.fromisoformat(schedule[-1])
    steps = idx - (len(schedule) - 1)
    while steps > 0:
        candidate += timedelta(days=1)
        if candidate.weekday() < 5:
            steps -= 1
    return candidate.isoformat(), True


def _next_signal_index(base, after_idx, interval):
    """First schedule index >= max(after_idx + 1, base) congruent to base (mod interval)."""
    start = max(after_idx + 1, base)
    rem = (start - base) % interval
    return start if rem == 0 else start + (interval - rem)


def preview_open(data, track_id, start):
    """Project the first signal day and first execution day for opening an account on start."""
    if not isinstance(start, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start):
        raise ValueError("开始日期格式应为 YYYY-MM-DD")
    track = signal_tracks.bound_track(track_id)
    days, schedule = _calendar(data)
    if not days:
        raise ValueError("暂无本地行情")
    latest = days[-1]
    interval = track["spec"]["portfolio"]["interval"]
    track_start = track["start"]
    base_result = dict(track_id=track["id"], start=start, track_start=track_start, interval=interval,
                       latest=latest, is_trading_day=False, warning=None,
                       first_signal=None, signal_estimated=False,
                       first_execution=None, execution_estimated=False,
                       wait_days=None, beyond_latest=False, before_track_start=False)
    if start < days[0] or start > latest:
        return base_result | dict(warning=f"开始日期需在本地行情区间 {days[0]} 至 {latest} 内")
    if _index_of(days, start) < 0:
        return base_result | dict(warning=f"{start} 不是交易日，开户需选择交易日")
    base = _index_of(schedule, track_start)
    if base < 0:
        return base_result | dict(is_trading_day=True, warning="信号记录开始日期不在当前交易日历中")
    here = _index_of(schedule, start)
    if here <= base:
        signal_idx = base
    else:
        rem = (here - base) % interval
        signal_idx = here if rem == 0 else here + (interval - rem)
    first_signal, signal_estimated = _project_day(schedule, signal_idx)
    first_execution, execution_estimated = _project_day(schedule, signal_idx + 1)
    return base_result | dict(
        is_trading_day=True,
        first_signal=first_signal, signal_estimated=signal_estimated,
        first_execution=first_execution, execution_estimated=execution_estimated,
        wait_days=signal_idx - here,
        beyond_latest=first_signal > latest,
        before_track_start=here < base,
    )


def _rebalance_end(db, key, days, schedule, i, last):
    """Index in days of the next rebalance execution day, capped at the latest local market day."""
    if last["signal"] and not last["cancelled"]:
        return min(i + 1, len(days) - 1)
    binding = _binding(db, key)
    interval = json.loads(binding["spec"])["portfolio"]["interval"]
    base = _index_of(schedule, binding["track_start"])
    cur = _index_of(schedule, last["day"])
    if base < 0 or cur < 0:
        return len(days) - 1
    nxt = _next_signal_index(base, cur, interval)
    if nxt + 1 >= len(schedule):
        return len(days) - 1
    execution_idx = _index_of(days, schedule[nxt + 1])
    return execution_idx if execution_idx >= 0 else len(days) - 1


def _schedule(schedule, days, account_start, binding, interval, last, pending):
    """Next dates of the currently bound track. A cancelled or absent signal waits for the next signal day."""
    offset = bisect_left(days, account_start)
    seq = last["seq"]
    here = offset + seq

    def at(i):
        return schedule[i] if 0 <= i < len(schedule) else None

    upcoming = []
    base = _index_of(schedule, binding["track_start"])
    k = _index_of(schedule, last["day"])
    first_next = None
    if base >= 0 and k >= 0:
        step = _next_signal_index(base, k, interval)
        if step < len(schedule):
            first_next = step
        while len(upcoming) < 6 and step < len(schedule):
            upcoming.append(dict(signal=at(step), execution=at(step + 1)))
            step += interval
    next_signal = upcoming[0]["signal"] if upcoming else None
    return dict(tomorrow=at(here + 1), remaining=len(days) - here - 1,
                next_signal=next_signal,
                next_execution=upcoming[0]["execution"] if upcoming else None,
                upcoming=upcoming,
                pending=at(here + 1) if pending else None,
                until_signal=(first_next - k) if first_next is not None else None)


def benchmark_prices(data, code, first, last, size):
    values = quotes(data, code, "close", first, last + 1, size)
    if not all(math.isfinite(v) and v > 0 for v in values):
        raise ValueError(f"{code} 缺少有效基准收盘价，无法推进")
    return values


def _benchmark_curve(data, code, wanted):
    """Benchmark NAV starting at 1 on the account start close, like the stored account benchmark."""
    days = calendar(data)
    benchmark_code(code)
    if not wanted:
        raise ValueError("当前行情交易日与账户记录不一致，无法切换基准")
    start = _index_of(days, wanted[0])
    end = start + len(wanted) - 1
    if start < 0 or end >= len(days) or days[start:end + 1] != list(wanted):
        raise ValueError("当前行情交易日与账户记录不一致，无法切换基准")
    closes = benchmark_prices(data, code, start, end, len(days))
    return [float(c) / float(closes[0]) for c in closes]


def is_replay(day, seq, opened_on):
    """Day zero at the latest close is a forward account's opening balance."""
    return day < opened_on or (day == opened_on and seq > 0)
