"""Attribute one archived account to stocks, without loading Qlib or rewriting the run."""

import csv
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from heapq import merge
from math import isfinite


def rows(folder, name):
    path = folder / f"{name}.csv"
    if path.is_symlink():
        raise FileNotFoundError
    with path.open(encoding="utf-8") as stream:
        yield from csv.DictReader(stream)


def cents(value):
    return int((Decimal(str(value)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def quantity(value):
    number = Decimal(value)
    if number < 0 or number != int(number):
        raise ValueError("个股分析需要整数股数记录")
    return int(number)


@dataclass
class Position:
    shares: int = 0
    basis: Decimal = Decimal(0)  # Remaining buy cost in cents, unrounded on partial sales.
    bought: int = 0
    sold: int = 0
    fees: int = 0
    income: int = 0
    fills: int = 0
    closed: int = 0
    start: int = 0
    previous_net: int = 0

    @property
    def net(self):
        return self.sold - self.bought - self.fees + self.income

    @property
    def realized(self):
        return self.net + int(self.basis.to_integral_value(rounding=ROUND_HALF_UP))

    def trade(self, row):
        qty, value, fee = quantity(row["filled_shares"]), cents(row["value"]), cents(row["cost"])
        price = float(row["price_cny"])
        if not qty or value <= 0 or fee < 0 or not isfinite(price) or abs(price * qty - value / 100) > .001:
            raise ValueError("成交金额、价格或股数异常")
        self.fees += fee
        self.fills += 1
        if row["side"] == "BUY":
            self.bought += value
            self.basis += value + fee
            self.shares += qty
        elif row["side"] == "SELL" and qty <= self.shares:
            self.sold += value
            self.basis = self.basis * (self.shares - qty) / self.shares
            self.shares -= qty
        else:
            raise ValueError("卖出股数与已有持仓不符")

    def action(self, row):
        if not self.shares or self.shares != quantity(row["shares_before"]):
            raise ValueError("分红送转前股数与持仓不符")
        self.shares = quantity(row["shares_after"])
        cash = cents(row["cash"])
        if cash != cents(row["dividend_cash"]) + cents(row["lieu_cash"]):
            raise ValueError("分红与零碎股折现合计异常")
        self.income += cash
        if not self.shares:
            self.basis = Decimal(0)


def analyze(folder, metrics, instrument=None, *, last=None):
    """Use actual fills. Count a round trip only when the position returns to zero."""
    if "corporate_actions" not in metrics:
        raise ValueError("此归档缺少整数股及分红送转记录，无法进行个股分析")
    days = {r["datetime"]: i for i, r in enumerate(rows(folder, "equity"))}
    if len(days) != metrics["trading_days"] or days.get(metrics["end"]) != len(days) - 1:
        raise ValueError("交易日记录与回测摘要不符")
    positions, events = {}, []
    wins = losses = gain = loss = duration = count_actions = 0
    # Both ledgers are in date order. Corporate actions settle before the opening trades.
    actions = ((r["date"], True, r) for r in rows(folder, "actions"))
    fills = ((r["trade_date"], False, r) for r in rows(folder, "fills"))
    previous = -1
    for date, action, row in merge(actions, fills, key=lambda item: item[0]):
        i = days.get(date, -1)
        if i < 0 or i < previous:
            raise ValueError("成交或分红送转日期与交易日历不符")
        previous = i
        code = row["instrument"]
        if code not in positions:
            positions[code] = Position()
        pos = positions[code]
        before, realized = pos.shares, pos.realized
        if action:
            count_actions += 1
            pos.action(row)
        else:
            if not before:
                pos.start = i
            pos.trade(row)
        profit = None
        if not pos.shares:
            profit = pos.net - pos.previous_net
            pos.previous_net = pos.net
            pos.closed += 1
            duration += i - pos.start
            if profit > 0:
                wins += 1
                gain += profit
            elif profit < 0:
                losses += 1
                loss -= profit
        if code == instrument:
            event = dict(date=date, remaining=pos.shares, realized=(pos.realized - realized) / 100)
            if action:
                event.update(side="ACTION", before=before, dividend=float(row["dividend_cash"]),
                             lieu=float(row["lieu_cash"]), value=float(row["cash"]))
            else:
                event.update(side=row["side"], shares=quantity(row["filled_shares"]),
                             price=float(row["price_cny"]), value=float(row["value"]), fee=float(row["cost"]))
            if profit is not None:
                event.update(profit=profit / 100, days=i - pos.start)
            events.append(event)

    if last is None:
        last = (r for r in rows(folder, "positions") if r["date"] == metrics["end"])
    holdings = {}
    for row in last:
        if row["instrument"] in holdings:
            raise ValueError("期末持仓记录重复")
        holdings[row["instrument"]] = row
    if holdings.keys() != {code for code, p in positions.items() if p.shares}:
        raise ValueError("期末持仓与成交流水不符")
    stocks = []
    for code, p in positions.items():
        end = holdings.get(code, {})
        if p.shares != quantity(end.get("shares", "0")):
            raise ValueError("期末股数与成交流水不符")
        if instrument is not None and code != instrument:
            continue
        value = cents(end.get("value", 0))
        total = p.net + value
        stock = dict(instrument=code, shares=p.shares, total=total / 100, realized=p.realized / 100,
                     unrealized=(total - p.realized) / 100, fills=p.fills, closed=p.closed,
                     stale=end.get("stale") == "True")
        if code == instrument:
            stock.update(bought=p.bought / 100, sold=p.sold / 100, fees=p.fees / 100, income=p.income / 100,
                         value=value / 100, events=events)
        stocks.append(stock)

    if (count_actions != metrics["corporate_actions"] or sum(p.fills for p in positions.values()) != metrics["fills"]
            or sum(p.fees for p in positions.values()) != cents(metrics["fees"])
            or sum(p.income for p in positions.values()) != cents(metrics["corporate_action_cash"])):
        raise ValueError("成交、费用或分红送转记录与回测摘要不符")
    net = sum(p.net for p in positions.values())
    # Stale closing prices after a split can contain fractions of a cent.
    total = net + cents(sum(Decimal(r["value"]) for r in holdings.values()))
    if abs(total - cents(metrics["final_account"] - metrics["initial_cash"])) > 1:
        raise ValueError("个股盈亏合计与账户盈亏不符")
    if instrument is not None:
        if not stocks:
            raise FileNotFoundError
        return stocks[0]
    closed = sum(p.closed for p in positions.values())
    realized = sum(p.realized for p in positions.values())
    stocks.sort(key=lambda s: (-s["total"], s["instrument"]))
    return dict(total=total / 100, realized=realized / 100, unrealized=(total - realized) / 100,
                fills=metrics["fills"], closed=closed, wins=wins, losses=losses, flat=closed - wins - losses,
                win_rate=wins / closed if closed else None, average_days=duration / closed if closed else None,
                payoff=(gain / wins) / (loss / losses) if wins and losses else None, stocks=stocks)


def analyze_records(days, fills, actions, holdings, instrument=None):
    """Analyze the same stock ledger shape from an in-memory account.

    Paper accounts keep their fills and corporate actions inside each daily book
    instead of writing the backtest CSV artifacts. Reusing the Position ledger
    here keeps the per-stock numbers and event details identical to backtests.
    """
    day_index = {day: i for i, day in enumerate(days)}
    positions, events = {}, {}
    wins = losses = gain = loss = duration = count_actions = 0
    records = [(row["date"], 0, True, row) for row in actions]
    records.extend((row["trade_date"], 1, False, row) for row in fills)
    previous = -1
    for day, _, action, row in sorted(records, key=lambda item: (item[0], item[1])):
        i = day_index.get(day, -1)
        if i < 0 or i < previous:
            raise ValueError("成交或分红送转日期与模拟账户交易日历不符")
        previous = i
        code = row["instrument"]
        pos = positions.setdefault(code, Position())
        before, realized = pos.shares, pos.realized
        if action:
            count_actions += 1
            pos.action(row)
        else:
            if not before:
                pos.start = i
            pos.trade(row)
        profit = None
        if not pos.shares:
            profit = pos.net - pos.previous_net
            pos.previous_net = pos.net
            pos.closed += 1
            duration += i - pos.start
            if profit > 0:
                wins += 1
                gain += profit
            elif profit < 0:
                losses += 1
                loss -= profit
        if code == instrument:
            item = dict(date=day, remaining=pos.shares,
                        realized=(pos.realized - realized) / 100)
            if action:
                item.update(side="ACTION", before=before, dividend=float(row["dividend_cash"]),
                            lieu=float(row["lieu_cash"]), value=float(row["cash"]))
            else:
                item.update(side=row["side"], shares=quantity(row["filled_shares"]),
                            price=float(row["price_cny"]), value=float(row["value"]),
                            fee=float(row["cost"]))
            if profit is not None:
                item.update(profit=profit / 100, days=i - pos.start)
            events.setdefault(code, []).append(item)

    stocks = []
    for code, pos in positions.items():
        end = holdings.get(code, {})
        if pos.shares != quantity(end.get("shares", "0")):
            raise ValueError("期末股数与模拟账户持仓不符")
        if instrument is not None and code != instrument:
            continue
        value = cents(end.get("value", 0))
        total = pos.net + value
        stock = dict(instrument=code, shares=pos.shares, total=total / 100,
                     realized=pos.realized / 100, unrealized=(total - pos.realized) / 100,
                     fills=pos.fills, closed=pos.closed,
                     stale=end.get("stale") in (True, "True", 1, "1"))
        if code == instrument:
            stock.update(bought=pos.bought / 100, sold=pos.sold / 100, fees=pos.fees / 100,
                         income=pos.income / 100, value=value / 100, events=events.get(code, []))
        stocks.append(stock)

    net = sum(pos.net for pos in positions.values())
    total = net + sum(cents(row.get("value", 0)) for row in holdings.values())
    if instrument is not None:
        if not stocks:
            raise FileNotFoundError
        return stocks[0]
    closed = sum(pos.closed for pos in positions.values())
    realized = sum(pos.realized for pos in positions.values())
    stocks.sort(key=lambda item: (-item["total"], item["instrument"]))
    return dict(total=total / 100, realized=realized / 100,
                unrealized=(total - realized) / 100, fills=sum(pos.fills for pos in positions.values()),
                closed=closed, wins=wins, losses=losses, flat=closed - wins - losses,
                win_rate=wins / closed if closed else None,
                average_days=duration / closed if closed else None,
                payoff=(gain / wins) / (loss / losses) if wins and losses else None,
                corporate_actions=count_actions, stocks=stocks)
