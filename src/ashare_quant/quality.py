"""Read-only, bounded-memory checks against a local Qlib daily snapshot."""

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date

import numpy as np

from .config import BENCHMARKS, DEFAULT_BENCHMARK, UNIVERSES, benchmark_code
from .periods import PeriodError, resolve_periods
from .rules import ACTION_THRESHOLD

CODE = re.compile(r"[A-Z0-9]{1,20}")
FIELDS = ("open", "close", "high", "low", "volume", "amount", "factor")


def calendar(data):
    path = data / "calendars/day.txt"
    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
        raise ValueError("本地交易日历不可用")
    days = path.read_text().split()
    if (not days or days != sorted(set(days))
            or any(date.fromisoformat(d).isoformat() != d for d in days)):
        raise ValueError("交易日历必须为严格递增的日期")
    return days


def membership(data, universe, days):
    """Convert inclusive membership dates into half-open calendar slices."""
    if universe != "all" and universe not in UNIVERSES:
        raise ValueError("股票池无效")
    path = data / "instruments" / f"{universe}.txt"
    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f"缺少有效的 {universe} 证券清单")
    spans = defaultdict(list)
    with path.open() as stream:
        for n, line in enumerate(stream, 1):
            try:
                code, start, end = line.split()
                if (not CODE.fullmatch(code) or start > end or
                        any(date.fromisoformat(d).isoformat() != d for d in (start, end))):
                    raise ValueError
            except ValueError:
                raise ValueError(f"{universe} 证券清单第 {n} 行无效") from None
            spans[code].append((bisect_left(days, start), bisect_right(days, end)))
    if not spans:
        raise ValueError(f"{universe} 证券清单为空")
    return spans


def quotes(data, code, field, left, right, size):
    """Qlib's first float32 is the calendar offset, not a quote."""
    if not CODE.fullmatch(code) or field not in FIELDS:
        raise ValueError("证券代码或行情字段无效")
    path = data / "features" / code.lower() / f"{field}.day.bin"
    values = np.full(right - left, np.nan)
    if any(p.is_symlink() for p in (path.parent.parent, path.parent, path)):
        raise ValueError(f"{code} {field} 不允许使用符号链接")
    if not path.is_file():
        return values
    length = path.stat().st_size
    if length % 4 or length < 8 or length > (size + 1) * 4:
        raise ValueError(f"{code} {field} 行情文件长度异常")
    raw = np.fromfile(path, dtype="<f4")
    offset = float(raw[0])
    if not offset.is_integer() or offset < 0 or offset + len(raw) - 1 > size:
        raise ValueError(f"{code} {field} 行情与交易日历不匹配")
    first = int(offset)
    a, b = max(first, left), min(first + len(raw) - 1, right)
    if a < b:
        values[a-left:b-left] = raw[1+a-first:1+b-first]
    return values


def _coverage(spans, left, right):
    counts = np.zeros(right - left, dtype=np.int32)
    for a, b in spans:
        if a < right and b > left:
            counts[max(a-left, 0):b-left] += 1
    return counts


def _value(value):
    """Preserve the difference between absent, infinite and finite raw values in JSON."""
    if np.isnan(value):
        return None
    if np.isinf(value):
        return "∞" if value > 0 else "−∞"
    return float(value)


def benchmark_range(days, period, index):
    """Return the validated half-open trading-day slice."""
    start = bisect_left(days, str(period["actual_start"]))
    end = bisect_right(days, str(period["actual_end"]))
    if (start >= end or days[start] != str(period["actual_start"]) or days[end-1] != str(period["actual_end"])
            or period.get("trading_days", end-start) != end-start):
        raise PeriodError(index, "的交易日历与当前行情不一致")
    return start, end


def benchmark_prices(days, closes, code, start, end, index):
    """Validate only this period. Other periods may still have complete coverage."""
    if not start:
        raise PeriodError(index, "缺少前一交易日，无法计算期初收益")
    prices = closes[start-1:end]
    missing = np.flatnonzero(~np.isfinite(prices) | (prices <= 0))
    if len(missing):
        date_text = days[start-1+missing[0]]
        hint = "（期初前一交易日）" if missing[0] == 0 else ""
        raise PeriodError(index, f"的基准 {BENCHMARKS[code]} 缺少 {len(missing)} 天有效收盘价，"
                          f"首次缺失于 {date_text}{hint}。请更换基准。")
    return prices


def benchmark_windows(data, code, periods, *, curve=None, required=None):
    """Keep period positions stable, skipping windows not required by this view."""
    benchmark_code(code)
    returns = []
    result = dict(code=code, returns=returns)
    if curve is not None and not 1 <= curve <= len(periods):
        raise ValueError("回测区间不存在")
    days = calendar(data)
    closes = quotes(data, code, "close", 0, len(days), len(days))
    for index, period in enumerate(periods, 1):
        if required is not None and index not in required:
            returns.append(None)
            continue
        start, end = benchmark_range(days, period, index)
        prices = benchmark_prices(days, closes, code, start, end, index)
        returns.append(float(prices[-1] / prices[0] - 1))
        if index == curve:
            result.update(dates=days[start:end], nav=(prices[1:] / prices[0]).tolist())
    return result


def scan(data, request):
    required = {"universe", "start", "end"}
    if (not isinstance(request, dict) or set(request) - {"benchmark"} not in (required, required | {"issue", "code"})
            or not isinstance(request["universe"], str) or request["universe"] not in UNIVERSES):
        raise ValueError("请选择有效的股票池和日期")
    universe = request["universe"]
    benchmark = benchmark_code(request.get("benchmark", DEFAULT_BENCHMARK))
    days = calendar(data)
    period, = resolve_periods(data, [dict(start=request["start"], end=request["end"])])
    left = days.index(period["actual_start"])
    right = left + period["trading_days"]
    members = membership(data, universe, days)
    detail = "issue" in request
    issue_name, selected = request.get("issue"), request.get("code")
    if detail:
        # Only read a requested constituent. Index-wide checks still need every span.
        if issue_name in ("size", "empty"):
            if selected != universe:
                raise ValueError("股票池不匹配")
        elif issue_name == "benchmark" and selected == benchmark:
            members = {}
        elif (issue_name in (*FIELDS, "range", "duplicate", "outside", "inside_close",
                            "outside_close", "jump", "fall")
              and isinstance(selected, str) and selected in members):
            members = {selected: members[selected]}
        else:
            raise ValueError("检查项目或证券代码无效")
    listed = membership(data, "all", days)
    counts = np.zeros(right - left, dtype=np.int32)
    issues = {}

    affected = {}
    records = []
    pool_only = detail and issue_name in ("size", "empty")

    def record(name, code, mask, base=left, values=None):
        if detail and (name != issue_name or code != selected):
            return
        indices = np.flatnonzero(mask)
        if not len(indices):
            return
        if detail:
            for i in indices:
                item = dict(date=days[base+i])
                if pool_only:
                    item["members"] = int(counts[i])
                elif name == "benchmark":
                    item["close"] = _value(bench[i])
                else:
                    item.update(outside=bool(outside[i]), fields={k: _value(v[i]) for k, v in q.items()})
                    if name in ("jump", "fall"):
                        item["previous_factor"] = float(prior_factor[i])
                records.append(item)
            return
        issue = issues.setdefault(name, dict(count=0, samples=[]))
        issue["count"] += len(indices)
        if name not in affected:
            affected[name] = np.zeros(len(mask), dtype=bool)
        affected[name] |= mask
        sample = dict(code=code, count=len(indices), first=days[base+indices[0]], last=days[base+indices[-1]])
        if values is not None:
            sample["missing"] = int(np.isnan(values[indices]).sum())
            issue["missing"] = issue.get("missing", 0) + sample["missing"]
        issue["samples"].append(sample)

    previous = max(0, left - 1)
    if not detail or issue_name == "benchmark":
        bench = quotes(data, benchmark, "close", previous, right, len(days))
        record("benchmark", benchmark, ~np.isfinite(bench) | (bench <= 0), previous, bench)
    stocks = 0
    for code, spans in sorted(members.items()):
        weight = _coverage(spans, left, right)
        active = weight > 0
        if not active.any():
            continue
        stocks += 1
        counts += active
        if pool_only:
            continue
        outside = _coverage(listed.get(code, ()), left, right) == 0
        q, valid = {}, {}
        prior_factor = np.full(len(active), np.nan)
        for field in FIELDS:
            series = quotes(data, code, field, previous, right, len(days))
            if field == "factor":
                prior_factor[0 if left else 1:] = series[:-1]
            q[field] = series[-len(active):]
            valid[field] = np.isfinite(q[field]) & (q[field] > 0)
        record("duplicate", code, weight > 1)
        record("outside", code, active & outside)
        for field in FIELDS:
            record(field, code, active & ~valid[field], values=q[field])
        missing = active & ~valid["close"]
        record("inside_close", code, missing & ~outside, values=q["close"])
        record("outside_close", code, missing & outside, values=q["close"])
        complete = active & valid["open"] & valid["close"] & valid["high"] & valid["low"]
        record("range", code, complete & ((q["high"] < np.maximum(q["open"], q["close"])) |
                                         (q["low"] > np.minimum(q["open"], q["close"]))))
        # Compare only adjacent valid observations, including the day before the window.
        comparable = active & valid["factor"] & np.isfinite(prior_factor) & (prior_factor > 0)
        changes = np.divide(q["factor"], prior_factor, out=np.ones(len(active)), where=comparable) - 1
        record("jump", code, changes > ACTION_THRESHOLD)
        record("fall", code, changes < -ACTION_THRESHOLD)

    record("empty", universe, counts == 0)
    if universe != "csiall":
        record("size", universe, (counts > 0) & (counts != int(universe[3:])))
    if detail:
        return dict(code=selected, issue=issue_name, records=records)
    for name, issue in issues.items():
        issue["days"] = int(affected[name].sum())
    expected = int(counts.sum())
    return dict(**period, benchmark=benchmark, universe=universe, stocks=stocks, minimum=int(counts.min()),
                maximum=int(counts.max()), latest=int(counts[-1]), expected=expected,
                valid_close=expected - issues.get("close", {}).get("count", 0),
                has_previous=bool(left), issues=issues)
