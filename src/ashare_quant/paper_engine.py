"""Incremental paper fills use the same Qlib position, opening exchange and orders as a backtest."""

import math
from collections import defaultdict
from datetime import date
from types import SimpleNamespace

import pandas as pd
import qlib
from qlib.backtest.position import Position
from qlib.constant import REG_CN
from qlib.data.data import LocalCalendarProvider

from .backtest import prepare_period, simulate
from .exchange import OpenExchange
from .monitoring import fills
from .portfolio import PortfolioStrategy
from .quality import quotes
from .risk import AccountRiskTracker
from .rules import whole_shares


def benchmark_prices(data, code, first, last, size):
    values = quotes(data, code, "close", first, last + 1, size)
    if not all(math.isfinite(v) and v > 0 for v in values):
        raise ValueError(f"{code} 缺少有效基准收盘价，无法推进")
    return values


class SessionStrategy(PortfolioStrategy):
    """Bind an existing account without constructing a new Qlib calendar or resetting its balance."""

    def __init__(self, plan, previous, exchange, *, plan_dates=None, account_risk=None, last_close_date=None):
        super().__init__(
            plan,
            plan_dates=plan_dates,
            account_risk=account_risk,
            initial_cash=previous["equity"],
            risk_state=previous.get("risk_state"),
            last_close_date=last_close_date,
        )
        lots = previous["positions"]
        self.position = Position(cash=previous["cash"], position_dict={
            code: dict(amount=p["shares"], price=p["price"]) for code, p in lots.items()})
        self.anchors = {code: p["anchor"] for code, p in lots.items()}
        self.exchange = exchange

    @property
    def trade_position(self):
        return self.position

    @property
    def trade_exchange(self):
        return self.exchange


def _clean(record):
    result = {}
    for key, value in record.items():
        if isinstance(value, pd.Timestamp):
            value = value.date().isoformat()
        elif hasattr(value, "item"):
            value = value.item()
        if isinstance(value, float) and not math.isfinite(value):
            value = None
        result[key] = value
    return result


def _rebase(data, days, previous, pending):
    """A new snapshot can renormalize the entire adjusted series, including old dates.

    Keep the archived signal price in yuan and the holding's share basis. Compare
    factors within one snapshot so a scale change cannot create a fictitious bonus.
    """
    def factor(code, day):
        if day not in days:
            raise ValueError(f"{code} 缺少复权基准日 {day}")
        index = days.index(day)
        value = float(quotes(data, code, "factor", index, index + 1, len(days))[0])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{code} 在 {day} 缺少有效复权因子，请核对新快照")
        return value

    for code, lot in previous["positions"].items():
        lot["anchor"] = factor(code, lot["anchor_day"])
    if pending:
        for pick in pending["targets"]:
            updated = factor(pick["instrument"], pending["signal_date"])
            if updated != pick["ref_factor"]:
                pick["ref_close"] *= updated / pick["ref_factor"]
                pick["ref_factor"] = updated


def settle(data, days, i, account, spec, previous, pending, *, snapshot_changed=False, account_risk=None):
    """Only yesterday's frozen selections may generate orders. Mark to market after all fills."""
    before, close = benchmark_prices(data, account["benchmark"], i - 1, i, len(days))
    benchmark_nav = previous["benchmark_nav"] * close / before
    day = pd.Timestamp(days[i])
    prev_day = pd.Timestamp(days[i - 1])
    end = day + pd.Timedelta(days=1) - pd.Timedelta(seconds=1)
    if snapshot_changed:
        _rebase(data, days, previous, pending)
    codes = set(previous["positions"])
    plan = {}
    plan_dates = {}
    if pending is not None:
        if pending["signal_date"] != days[i - 1]:
            raise ValueError("待执行信号与上一交易日不一致")
        plan[day] = [dict(row, signal_date=days[i - 1]) for row in pending["targets"]]
        plan_dates[day] = prev_day
        codes.update(row["instrument"] for row in plan[day])
    if not codes:
        risk_state = previous.get("risk_state")
        risk_events = []
        if account_risk:
            tracker = AccountRiskTracker(account_risk, previous["equity"], risk_state)
            tracker.consume_open_actions(is_rebalance=pending is not None)
            risk_events = tracker.on_close(days[i], previous["cash"], {})
            risk_state = tracker.to_state()
        return dict(previous, benchmark_nav=benchmark_nav, orders=[], actions=[],
                    risk_events=risk_events, risk_state=risk_state, fee=0, turnover=0)

    qlib.init(provider_uri=str(data.resolve()), region=REG_CN, kernels=1, logging_level=40)
    exchange = OpenExchange(start_time=day, end_time=day, codes=sorted(codes), **spec["trading"])
    strategy = SessionStrategy(
        plan, previous, exchange,
        plan_dates=plan_dates, account_risk=account_risk, last_close_date=prev_day,
    )
    position = strategy.position
    orders = strategy.orders_at_open(day, end)
    fills = [(order, *exchange.deal_order(order, position=position)) for order in orders]
    strategy.post_exe_step(fills)
    changed = {a["instrument"] for a in strategy.actions}
    positions = {}
    for code in sorted(position.get_stock_list()):
        mark = exchange.get_close(code, day, end)
        stale = mark is None or not math.isfinite(mark) or mark <= 0
        if not stale:
            position.update_stock_price(code, float(mark))
        shares = whole_shares(position.get_stock_amount(code))
        price = position.get_stock_price(code)
        prior = previous["positions"].get(code)
        anchor_day = prior["anchor_day"] if prior and code not in changed else days[i]
        positions[code] = dict(shares=shares, price=price, anchor_day=anchor_day, value=round(shares * price, 2),
                               stale=bool(stale), anchor=strategy.anchors[code])

    cash = round(position.get_cash(), 2)
    movement = math.fsum((r["value"] if r["side"] == "SELL" else -r["value"]) - r["cost"]
                         for r in strategy.orders)
    expected = previous["cash"] + movement + math.fsum(a["cash"] for a in strategy.actions)
    if cash < 0 or abs(expected - cash) > 0.005:
        raise ValueError("模拟账户现金与成交、费用、分红流水不一致")
    equity = round(cash + math.fsum(p["value"] for p in positions.values()), 2)
    if equity <= 0:
        raise ValueError("模拟账户总资产异常")
    return dict(cash=cash, equity=equity, benchmark_nav=benchmark_nav,
                positions=positions, orders=[_clean(r) for r in strategy.orders],
                actions=[_clean(a) for a in strategy.actions],
                risk_events=list(strategy.risk.events),
                risk_state=strategy.risk.to_state() if strategy.risk.active else None,
                turnover=math.fsum(r["value"] for r in strategy.orders) / previous["equity"],
                fee=round(math.fsum(r["cost"] for r in strategy.orders), 2))


class ReplayCalendarProvider(LocalCalendarProvider):
    """Qlib needs an exclusive right boundary even on the final available close."""

    def load_calendar(self, freq, future):
        days = super().load_calendar(freq, future)
        if future and freq == "day" and days == super().load_calendar(freq, False):
            # Local snapshots may lack day_future.txt. This sentinel is only for
            # get_step_time, never an observed day, a signal or an execution date.
            return [*days, days[-1] + pd.Timedelta(days=1)]
        return days


def prepare_replay_period(args):
    """Allow a replay through the snapshot's last session without a future calendar."""
    return prepare_period(args, calendar_provider={"module_path": __name__, "class": "ReplayCalendarProvider"})


def replay(data, account, case, costs, curve, orders):
    """Recalculate selections and fills independently with today's snapshot, aligned by trade date."""
    args = SimpleNamespace(data=data, start=date.fromisoformat(curve[1]["day"]),
                           end=date.fromisoformat(curve[-1]["day"]), cash=account["initial"],
                           benchmark=account["benchmark"], **costs)
    period = prepare_replay_period(args)
    if period.previous.date().isoformat() != account["start"] or list(period.days.strftime("%Y-%m-%d")) != [
            row["day"] for row in curve[1:]]:
        raise ValueError("当前行情交易日与账户记录不一致，无法逐日对照")
    _, daily, _, strategy, _, _ = simulate(args, case, period)
    by_day = defaultdict(list)
    for order in strategy.orders:
        by_day[order["trade_date"].date().isoformat()].append(order)
    points = []
    for row, value in zip(curve[1:], daily.account, strict=True):
        nav = value / account["initial"]
        expected = by_day[row["day"]]
        actual_values, expected_values = fills(orders[row["day"]]), fills(expected)
        difference = math.fsum(abs(actual_values[k] - expected_values[k])
                               for k in actual_values.keys() | expected_values.keys())
        fee_gap = row["fee"] - math.fsum(order["cost"] for order in expected)
        points.append(dict(day=row["day"], nav=nav, gap=row["nav"] - nav, amount=round(row["equity"] - value, 2),
                           execution_gap=round(difference, 2), fee_gap=round(fee_gap, 2)))
    worst = max(points, key=lambda p: abs(p["gap"]))
    return dict(snapshot=data.resolve().name, start=curve[1]["day"], end=curve[-1]["day"],
                points=points, net_return=points[-1]["nav"] - 1, gap=points[-1]["gap"],
                worst=worst, first_difference=next((p["day"] for p in points if p["amount"]), None),
                fee_gap=round(math.fsum(r["fee"] for r in curve) - math.fsum(r["cost"] for r in strategy.orders), 2))
