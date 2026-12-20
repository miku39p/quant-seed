"""Compare archived decisions with local daily data without running a strategy."""

from datetime import date
from functools import lru_cache
from itertools import groupby
from math import isclose, isfinite

from ..config import DEFAULT_BENCHMARK, benchmark_code
from ..quality import calendar, membership, quotes
from ..rules import ACTION_THRESHOLD, RULESET, corporate_action, infer_action, opening_bounds
from ..stock_pnl import rows
from . import results

SAMPLE_LIMIT = 12


def _action_matches(row, factor, anchor, holding):
    ratio = float(factor) / anchor
    previous = float(holding["price_cny"])
    shares = float(holding["shares"])
    if not isfinite(ratio) or abs(ratio - 1) <= ACTION_THRESHOLD or shares <= 0:
        return False
    action = infer_action(ratio, previous)
    reference = (previous - action.dividend) / action.multiple
    after, lieu = corporate_action(shares, action.multiple, reference)
    dividend = round(action.dividend * shares + 1e-9, 2)
    expected = dict(factor_before=anchor, factor_after=factor, ratio=ratio, bonus_multiple=action.multiple,
                    shares_before=shares, previous_close_cny=previous,
                    dividend_per_share=round(action.dividend, 4), shares_after=after,
                    reference_cny=reference, dividend_cash=dividend, lieu_cash=lieu,
                    cash=round(dividend + lieu, 2))
    return row["kind"] == action.kind and all(
        isclose(float(row[key]), val, abs_tol=1e-8) for key, val in expected.items())


def _check_actions(folder, days, start, end, series, problem):
    """Rebuild anchors from consecutive end-of-day positions, even if an event is missing."""
    events = {}
    count = 0
    for row in rows(folder, "actions"):
        key = row["date"], row["instrument"]
        if key in events:
            problem("分红送转记录重复", key[1], key[0])
        events[key] = row
        count += 1
    groups = groupby(rows(folder, "positions"), key=lambda row: row["date"])
    day, holdings = next(groups, (None, ()))
    anchors = {}
    for index in range(start, end):
        if day != days[index]:
            anchors = {}
            continue
        following = days[index + 1]
        next_anchors = {}
        for holding in holdings:
            code = holding["instrument"]
            factors = series(code, "factor")
            i = index - start + 1
            anchor = anchors.get(code, float(factors[i]))
            factor = float(factors[i + 1])
            if not isfinite(anchor) or anchor <= 0:
                problem("建仓日复权因子无效", code, day)
                continue
            if isfinite(factor) and factor > 0 and abs(factor / anchor - 1) > ACTION_THRESHOLD:
                event = events.pop((following, code), None)
                if not event:
                    problem("因子变动后缺少分红送转推算记录", code, following)
                elif not _action_matches(event, factor, anchor, holding):
                    problem("复权因子或分红送转推算不符", code, following)
                anchor = factor
            next_anchors[code] = anchor
        anchors = next_anchors
        day, holdings = next(groups, (None, ()))
    for day, code in events:
        problem("分红送转记录与前日持仓或因子变动不符", code, day)
    return count


def _order_check(row, opening, previous, factor):
    if isfinite(factor) and factor > 0:
        opening, previous = opening / factor, previous / factor
    else:
        factor = float("nan")
    reason, price, low, high = opening_bounds(
        row["instrument"], date.fromisoformat(row["trade_date"]), opening, previous, factor)
    filled = float(row["filled_shares"])
    side = row["side"]
    if side not in ("BUY", "SELL"):
        raise ValueError("委托方向无效")
    blocked = reason == ("limit_up" if side == "BUY" else "limit_down")
    if low is None or blocked:
        matches = (not filled and not float(row["value"]) and row["status"] == "unfilled"
                   and row["reason"] == reason)
        return "limits" if blocked else "missing", matches
    matches = (isclose(float(row["reference_cny"] or "nan"), price) and
               row["reason"] not in {"limit_up", "limit_down", "missing_quote", "invalid_open",
                                     "invalid_previous", "invalid_factor"})
    if filled:
        matches &= filled > 0 and low <= float(row["price_cny"] or "nan") <= high and row["status"] != "unfilled"
    else:
        matches &= row["status"] == "unfilled" and not float(row["value"])
    return None, matches


def audit(data, run_id, key):
    root, config, manifest = results.load(run_id)
    name, folder = results.account(root, manifest, key)
    if config.get("snapshot") != data.resolve().name or config.get("ruleset") != RULESET:
        raise ValueError("本次回测的行情快照名称或交易规则版本与当前设置不同，无法核对")
    portfolio = config["cases"][name]["portfolio"]
    metrics = results.read(folder, "metrics.json")
    days = calendar(data)
    indices = {day: i for i, day in enumerate(days)}
    start, end = indices[metrics["start"]], indices[metrics["end"]]
    if start < 1 or end < start:
        raise ValueError("缺少信号日或交易日")
    scheduled = set(range(start, end + 1, portfolio["interval"]))
    members = membership(data, portfolio["universe"], days)
    stats = dict(targets=0, orders=0, fills=0, limits=0, missing=0, actions=0, errors=0, samples=[])

    @lru_cache(maxsize=128)
    def series(code, field):
        return quotes(data, code, field, start - 1, end + 1, len(days))

    def problem(message, code="", day=""):
        stats["errors"] += 1
        if len(stats["samples"]) < SAMPLE_LIMIT:
            stats["samples"].append(dict(code=code, date=day, message=message))

    benchmark = benchmark_code(config.get("benchmark", DEFAULT_BENCHMARK))
    prices = series(benchmark, "close")
    checked = 0
    for i, row in enumerate(rows(folder, "equity"), 1):
        if i >= len(prices) or row["datetime"] != days[start+i-1]:
            raise ValueError("基准交易日期与账户不一致")
        checked += 1
        if not (isfinite(prices[i]) and prices[i] > 0 and prices[0] > 0 and isfinite(prices[0])
                and isclose(prices[i] / prices[0], float(row["benchmark_nav"]), rel_tol=1e-8)):
            problem("基准净值与本地收盘价不符", benchmark, row["datetime"])
    if checked != end - start + 1:
        problem("基准交易日记录不完整", benchmark)
    stats.update(benchmark=benchmark, benchmark_days=checked)
    has_account_risk = bool(config["cases"][name].get("account_risk"))
    seen = set()
    for kind in ("targets", "orders"):
        for row in rows(folder, kind):
            stats[kind] += 1
            code = row["instrument"]
            day = row["trade_date"]
            index = indices.get(day, -1)
            if not start <= index <= end:
                problem("日期不在账户交易区间", code, day)
                continue
            i = index - start + 1
            allow_risk_sell = kind == "orders" and has_account_risk and row.get("side") == "SELL"
            if row["signal_date"] != days[index-1] or (index not in scheduled and not allow_risk_sell):
                problem("信号日或调仓日与日历不符", code, day)
            if kind == "targets":
                seen.add(index)
                if not any(a <= index - 1 < b for a, b in members.get(code, ())):
                    problem("信号日不在历史成分中", code, day)
                for field in ("close", "factor"):
                    actual = series(code, field)[i-1]
                    if not actual > 0 or not isclose(actual, float(row["ref_" + field]), rel_tol=1e-6):
                        problem("选股参考收盘价或因子不符", code, day)
                        break
            else:
                category, matches = _order_check(row, series(code, "open")[i],
                                                  series(code, "close")[i-1], series(code, "factor")[i])
                if category:
                    stats[category] += 1
                if float(row["filled_shares"]) > 0:
                    stats["fills"] += 1
                if not matches:
                    problem("委托执行与开盘报价或限价规则不符", code, day)
    stats["actions"] = _check_actions(folder, days, start, end, series, problem)
    if seen != scheduled or len(seen) != metrics["rebalances"]:
        problem("调仓日期或选股记录不完整")
    if any(stats[k] != metrics[k] for k in ("orders", "fills")) or stats["actions"] != metrics["corporate_actions"]:
        problem("委托、成交或分红送转记录数与账户汇总不符")
    return stats
