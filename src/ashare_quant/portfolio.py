"""Combine independently ranked signals, then trade one net order per security."""

from collections import defaultdict
from math import fsum

from qlib.backtest.decision import Order, TradeDecisionWO
from qlib.strategy.base import BaseStrategy


def rank_portfolio(case, sample, signal_date, trade_date):
    """Rank each signal on its own columns, retaining the source of every weight."""
    weights = defaultdict(list)
    contributions = []
    for i, signal in enumerate(case.signals):
        fields = {"close": "$close", **signal.model.fields(signal.args)}
        frame = sample[list(fields.values())].copy()
        frame.columns = list(fields)
        try:
            picks = signal.model.rank_targets(frame, signal.args)
        except ValueError as exc:
            raise ValueError(f"{signal_date.date()} strategies[{i}] {signal.name}  {exc}") from exc
        share = case.exposure * signal.weight / signal.args.count
        for rank, (code, row) in enumerate(picks.iterrows(), 1):
            weights[code].append(share)
            contributions.append(dict(
                signal_date=signal_date, trade_date=trade_date, instrument=code,
                strategy_index=i, strategy=signal.name, rank=rank, score=row.score,
                contribution=share,
            ))

    totals = {code: fsum(values) for code, values in weights.items()}
    codes = list(totals)
    if len(case.signals) > 1:
        codes.sort(key=lambda code: (-totals[code], code))
    targets = [dict(signal_date=signal_date, trade_date=trade_date, instrument=code,
                    ref_close=sample.at[code, "$close"], target_weight=totals[code])
               for code in codes]
    return targets, contributions


class PortfolioStrategy(BaseStrategy):
    def __init__(self, plan, progress=None):
        super().__init__()
        self.plan = plan
        self.orders = []
        self.progress = progress

    def generate_trade_decision(self, execute_result=None):
        start, end = self.trade_calendar.get_step_time()
        if start not in self.plan:
            return TradeDecisionWO([], self)
        rows = self.plan[start]
        self.signal_date = rows[0]["signal_date"]
        value = self.trade_position.calculate_value()
        holdings = self.trade_position.get_stock_amount_dict()
        targets = {row["instrument"]: value * row["target_weight"] / float(row["ref_close"])
                   for row in rows}

        # 卖出优先，买单沿用目标列表的顺序。实际取整和资金检查交给 Qlib。
        sells, buys = [], []
        for code in [*targets, *sorted(holdings.keys() - targets.keys())]:
            delta = targets.get(code, 0) - holdings.get(code, 0)
            if abs(delta) < 1e-8:
                continue
            side = Order.BUY if delta > 0 else Order.SELL
            order = Order(code, abs(delta), side, start, end)
            (buys if delta > 0 else sells).append(order)
        return TradeDecisionWO(sells + buys, self)

    def post_exe_step(self, execute_result):
        if self.progress:
            self.progress(self.trade_calendar.get_trade_step(), self.trade_calendar.get_trade_len())
        for order, value, cost, price in execute_result:
            audit = self.trade_exchange.audit.pop((order.start_time, order.stock_id))
            status = "unfilled" if not value else ("filled" if audit["reason"] == "filled" else "reduced")
            self.orders.append(dict(
                signal_date=self.signal_date, trade_date=order.start_time,
                instrument=order.stock_id, side=order.direction.name, status=status,
                requested_adj=order.amount, filled_adj=order.deal_amount,
                price_adj=price, factor=order.factor, value=value, cost=cost, **audit,
            ))
