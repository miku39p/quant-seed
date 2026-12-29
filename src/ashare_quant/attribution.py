"""Allocate one archived net account to its signals without simulating extra trades."""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from itertools import groupby
from math import isclose, isfinite

from .stock_pnl import cents, quantity, rows


class Ledger:
    """Stream the sorted CSVs in lockstep, retaining at most one day's records."""

    def __init__(self, folder, name, key):
        self.groups = groupby(rows(folder, name), lambda r: r[key])
        self.advance()

    def advance(self):
        self.day, self.group = next(self.groups, (None, ()))

    def take(self, day):
        if self.day == day:
            yield from self.group
            self.advance()


def split(amount, weights):
    """Allocate integer cents by largest remainder, breaking ties by strategy index."""
    if not weights or amount < 0:
        raise ValueError("缺少持仓归属或金额异常")
    if len(weights) == 1:
        return {next(iter(weights)): amount}
    total = sum(weights.values())
    exact = {i: amount * w / total for i, w in weights.items()}
    parts = {i: int(v) for i, v in exact.items()}
    left = amount - sum(parts.values())
    for i in sorted(parts, key=lambda i: (parts[i] - exact[i], i))[:left]:
        parts[i] += 1
    return parts


@dataclass
class Stock:
    picks: int = 0
    shared_picks: int = 0
    held: int = 0
    shared_days: int = 0
    fees: int = 0
    income: int = 0
    cash: int = 0
    value: int = 0

    def summary(self, code):
        return dict(code=code, picks=self.picks, shared_picks=self.shared_picks,
                    held=self.held, shared_days=self.shared_days, fees=self.fees / 100,
                    income=self.income / 100, total=(self.cash + self.value) / 100)


class Holding:
    def __init__(self):
        self.shares = 0
        self.owners = {}  # Relative entitlements only. The real account trades whole shares.

    def resize(self, after):
        self.shares = after
        if not after:
            self.owners = {}

    def buy(self, amount, weights):
        total = sum(weights.values())
        # A buy blends the prior owners with today's buyers. Sales and splits
        # preserve the relative interests of the remaining position.
        after = self.shares + amount
        self.owners = {
            i: (self.shares * self.owners.get(i, 0) + amount * weights.get(i, 0) / total) / after
            for i in self.owners.keys() | weights.keys()
        }
        self.shares = after


def picks_for_day(entries, strategies, exposure, stocks):
    picks = defaultdict(dict)
    counts = Counter()
    for row in entries:
        i, code = int(row["strategy_index"]), row["instrument"]
        if not 0 <= i < len(strategies) or i in picks[code]:
            raise ValueError("选股记录重复或策略编号无效")
        spec = strategies[i]
        weight = Decimal(row["contribution"])
        expected = exposure * spec["weight"] / spec["count"]
        if (spec["name"] != row["strategy"] or not weight.is_finite() or weight <= 0
                or not isclose(float(weight), expected, rel_tol=1e-9)):
            raise ValueError("选股记录与策略配置不一致")
        picks[code][i] = weight
        counts[i] += 1
    if any(counts[i] != spec["count"] for i, spec in enumerate(strategies)):
        raise ValueError("调仓日选股记录不完整")
    for code, weights in picks.items():
        for i in weights:
            stocks[i][code].picks += 1
            stocks[i][code].shared_picks += len(weights) > 1
    return picks


def closing_values(positions, holdings, expected):
    """Round stale fractional-cent valuations once across the whole account."""
    exact = {}
    for row in positions:
        code = row["instrument"]
        if code in exact or code not in holdings or quantity(row["shares"]) != holdings[code].shares:
            raise ValueError("每日持仓与实际成交股数不符")
        value = Decimal(row["value"]) * 100
        if not value.is_finite() or value < 0:
            raise ValueError("持仓市值无效")
        exact[code] = value
    if exact.keys() != holdings.keys() or abs(sum(exact.values()) - expected) > Decimal("0.51"):
        raise ValueError("持仓明细与账户市值不符")
    values = {code: int(value) for code, value in exact.items()}
    left = expected - sum(values.values())
    if left:
        for code in sorted(values, key=lambda k: (values[k] - exact[k], k))[:left]:
            values[code] += 1
    return values


def _pnl_correlation(curves):
    """Pearson correlation of daily changes in attributed net profit."""
    import numpy as np

    daily = np.diff(np.rint(np.asarray(curves) * 100), prepend=0, axis=1)
    centered = daily - daily.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(centered, axis=1)
    scaled = centered / np.where(norms > 0, norms, 1)[:, None]
    values = np.clip(scaled @ scaled.T, -1, 1)
    return [[float(v) if norms[i] and norms[j] else None for j, v in enumerate(row)]
            for i, row in enumerate(values)]


def _events(folder, filename):
    path = folder / filename
    if path.is_symlink():
        raise FileNotFoundError
    return json.loads(path.read_text(encoding="utf-8"))


def attribute(folder, case, metrics):
    """Reconstruct daily cumulative P&L, fees and dividend cash per strategy."""
    if "corporate_actions" not in metrics:
        raise ValueError("此归档缺少整数股与分红送转明细")
    strategies, portfolio = case["strategies"], case["portfolio"]
    allocations = _events(folder, "allocations.json") if portfolio.get("allocation") else []
    if portfolio.get("allocation") and len(allocations) != metrics["rebalances"]:
        raise ValueError("动态权重记录不完整")
    scales = {}
    if case.get("signal_risk"):
        events = _events(folder, "risk_events.json")["signal_risk_events"]
        scales = {e["trade_date"]: (e["benchmark_ma"] or {}).get("exposure_scale", 1) for e in events}
    stocks = [defaultdict(Stock) for _ in strategies]
    curves = [[] for _ in strategies]
    cash = [0] * len(strategies)
    holdings = {}
    dates = []
    initial = metrics["initial_cash"]
    trades = actions = rebalances = held_days = shared_days = selections = shared_picks = 0
    ledgers = [Ledger(folder, name, key) for name, key in (
        ("contributions", "trade_date"), ("actions", "date"), ("fills", "trade_date"), ("positions", "date"))]
    for day_index, day_row in enumerate(rows(folder, "equity")):
        day = day_row["datetime"]
        if dates and day <= dates[-1]:
            raise ValueError("账户交易日顺序异常")
        dates.append(day)
        entries, events, fills, positions = (ledger.take(day) for ledger in ledgers)
        picks = {}
        if day_index % portfolio["interval"] == 0:
            specs = strategies
            exposure = portfolio["exposure"] * scales.get(day, 1)
            if allocations:
                event = allocations[rebalances]
                weights = event["weights"]
                if (event["trade_date"] != day or len(weights) != len(strategies)
                        or not isclose(sum(weights), 1) or any(not 0 < w <= 1 for w in weights)
                        or not isclose(event["exposure"], exposure)):
                    raise ValueError("动态权重与调仓记录不一致")
                specs = [dict(s, weight=w) for s, w in zip(strategies, weights)]
            if exposure:
                picks = picks_for_day(entries, specs, exposure, stocks)
            elif next(entries, None) is not None:
                raise ValueError("空仓日出现选股记录")
            selections += len(picks)
            shared_picks += sum(len(w) > 1 for w in picks.values())
            rebalances += 1
        elif next(entries, None) is not None:
            raise ValueError("非调仓日出现选股记录")

        for event in events:
            actions += 1
            code = event["instrument"]
            h = holdings.get(code)
            if not h or h.shares != quantity(event["shares_before"]):
                raise ValueError("分红送转前股数与持仓不符")
            income = cents(event["cash"])
            if income != cents(event["dividend_cash"]) + cents(event["lieu_cash"]):
                raise ValueError("分红送转现金不符")
            for i, amount in split(income, h.owners).items():
                stocks[i][code].income += amount
                stocks[i][code].cash += amount
                cash[i] += amount
            h.resize(quantity(event["shares_after"]))

        for fill in fills:
            trades += 1
            code = fill["instrument"]
            h = holdings.setdefault(code, Holding())
            qty, value = quantity(fill["filled_shares"]), cents(fill["value"])
            price = float(fill["price_cny"])
            if not qty or not isfinite(price) or value <= 0 or abs(price * qty - value / 100) > .001:
                raise ValueError("成交金额与股数不符")
            if fill["side"] == "BUY" and code in picks:
                weights, sign = picks[code], -1
                h.buy(qty, weights)
            elif fill["side"] == "SELL" and qty <= h.shares:
                weights, sign = h.owners, 1
                h.resize(h.shares - qty)
            else:
                raise ValueError("成交缺少对应选股记录或持仓")
            fees = split(cents(fill["cost"]), weights)
            for i, amount in split(value, weights).items():
                change = sign * amount - fees[i]
                stocks[i][code].fees += fees[i]
                stocks[i][code].cash += change
                cash[i] += change

        for code in list(holdings):
            if not holdings[code].shares:
                for ledger in stocks:
                    if code in ledger:
                        ledger[code].value = 0
                del holdings[code]
        daily = cash.copy()
        values = closing_values(positions, holdings, cents(day_row["value"]))
        for code, value in values.items():
            owners = holdings[code].owners
            held_days += 1
            shared_days += len(owners) > 1
            for i, amount in split(value, owners).items():
                stock = stocks[i][code]
                stock.held += 1
                stock.shared_days += len(owners) > 1
                stock.value = amount
                daily[i] += amount
        if abs(sum(daily) - cents(float(day_row["account"]) - initial)) > 1:
            raise ValueError(f"{day} 策略贡献与账户盈亏不符")
        for curve, amount in zip(curves, daily):
            curve.append(amount / 100)

    if (any(ledger.day is not None for ledger in ledgers) or not dates or dates[-1] != metrics["end"]
            or len(dates) != metrics["trading_days"] or rebalances != metrics["rebalances"]
            or actions != metrics["corporate_actions"] or trades != metrics["fills"]):
        raise ValueError("归档日期、调仓或成交记录数不符")
    result = []
    total = fees = income = 0
    for i, book in enumerate(stocks):
        profit = sum(s.cash + s.value for s in book.values())
        if profit / 100 != curves[i][-1]:
            raise ValueError("个股贡献与策略盈亏不符")
        fee = sum(s.fees for s in book.values())
        dividends = sum(s.income for s in book.values())
        items = [s.summary(code) for code, s in book.items()]
        items.sort(key=lambda s: (-s["total"], s["code"]))
        result.append(dict(index=i, total=profit / 100, contribution=profit / 100 / initial,
                           fees=fee / 100, income=dividends / 100, curve=curves[i], stocks=items))
        total += profit
        fees += fee
        income += dividends
    if (abs(total - cents(metrics["final_account"] - initial)) > 1
            or fees != cents(metrics["fees"]) or income != cents(metrics["corporate_action_cash"])):
        raise ValueError("策略盈亏、费用或分红与账户汇总不符")
    return dict(total=total / 100, dates=dates, strategies=result, held_days=held_days,
                allocations=allocations, pnl_correlation=_pnl_correlation(curves),
                shared_days=shared_days, selections=selections, shared_picks=shared_picks)
