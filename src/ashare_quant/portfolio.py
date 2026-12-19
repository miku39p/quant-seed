"""Combine independently ranked signals, then trade one net order per security."""

from collections import defaultdict
from math import fsum

from qlib.backtest.decision import Order, TradeDecisionWO
from qlib.strategy.base import BaseStrategy

from .exchange import ACTION_THRESHOLD, corporate_action, infer_action, rule_for


def rank_portfolio(case, sample, signal_date, trade_date, *, scores_out=None):
    """Rank each signal on its own columns, retaining the source of every weight."""
    weights = defaultdict(list)
    contributions = []
    for i, signal in enumerate(case.signals):
        fields = {"close": "$close", **signal.model.fields(signal.args)}
        frame = sample[list(fields.values())].copy()
        frame.columns = list(fields)
        try:
            options = {} if scores_out is None else {"scores_out": scores_out}
            picks = signal.model.rank_targets(frame, signal.args, **options)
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
                    ref_close=sample.at[code, "$close"], ref_factor=sample.at[code, "$factor"],
                    target_weight=totals[code])
               for code in codes]
    return targets, contributions


class PortfolioStrategy(BaseStrategy):
    def __init__(self, plan, progress=None):
        super().__init__()
        self.plan = plan
        self.orders = []
        self.actions = []
        # Adjustment factor at which each holding's share count was last valid.
        self.anchors = {}
        self.progress = progress

    def apply_corporate_actions(self, start, end):
        """Apply bonus issues and cash dividends inferred from the factor at the open.

        The account holds whole shares. A move beyond ACTION_THRESHOLD against the
        anchor is split by infer_action into a bonus multiple and a pre-tax dividend
        per share. Bonus shares are rounded down and the fraction is paid in cash at
        the ex-date reference price. The dividend times the shares held before the
        ex-date is credited in cash. No dividend tax is withheld.
        """
        position, exchange = self.trade_position, self.trade_exchange
        for code in sorted(position.get_stock_list()):
            anchor, factor = self.anchors.get(code), exchange.adj_factor(code, start, end)
            if anchor is None or factor is None:
                continue
            ratio = factor / anchor
            if abs(ratio - 1) <= ACTION_THRESHOLD:
                continue
            shares = position.get_stock_amount(code)
            previous = position.get_stock_price(code)  # last valuation close, in yuan
            action = infer_action(ratio, previous)
            # Ex-date reference price on the new share basis.
            reference = (previous - action.dividend) / action.multiple
            after, lieu = corporate_action(shares, action.multiple, reference)
            dividend_cash = round(action.dividend * shares + 1e-9, 2)
            cash = round(dividend_cash + lieu, 2)
            if after:
                position.position[code]["amount"] = float(after)
                position.update_stock_price(code, reference)
                self.anchors[code] = factor
            else:
                position._del_stock(code)
                del self.anchors[code]
            position.position["cash"] += cash
            self.actions.append(dict(
                date=start, instrument=code, factor_before=anchor, factor_after=factor, ratio=ratio,
                previous_close_cny=previous, kind=action.kind, bonus_multiple=action.multiple,
                bonus_per_10=round((action.multiple - 1) * 10, 6) if action.kind != "proportional" else None,
                dividend_per_share=round(action.dividend, 4),
                shares_before=shares, shares_after=after, reference_cny=reference,
                dividend_cash=dividend_cash, lieu_cash=lieu, cash=cash,
            ))

    def generate_trade_decision(self, execute_result=None):
        start, end = self.trade_calendar.get_step_time()
        return TradeDecisionWO(self.orders_at_open(start, end), self)

    def orders_at_open(self, start, end):
        """Apply opening events and form orders for a backtest or a persisted session."""
        self.apply_corporate_actions(start, end)
        if start not in self.plan:
            return []
        rows = self.plan[start]
        self.signal_date = rows[0]["signal_date"]
        value = self.trade_position.calculate_value()
        holdings = self.trade_position.get_stock_amount_dict()
        targets = {}
        for row in rows:
            code = row["instrument"]
            # Signal prices are adjusted. Today's factor restates them as an ex-date
            # reference price in yuan. Without it, use the signal day's own factor.
            # A missing factor today also blocks the fill at the open.
            factor = self.trade_exchange.adj_factor(code, start, end) or float(row.get("ref_factor", "nan"))
            if not factor > 0:
                targets[code] = holdings.get(code, 0)  # Shares unknown. Leave the holding as it is.
                continue
            targets[code] = value * row["target_weight"] * factor / float(row["ref_close"])

        # 卖出优先，买单沿用目标列表的顺序。委托股数先按板块规则取整，资金和容量检查交给 Qlib。
        sells, buys = [], []
        for code in [*targets, *sorted(holdings.keys() - targets.keys())]:
            held = holdings.get(code, 0)
            delta = targets.get(code, 0) - held
            rule = rule_for(code, start)
            if delta > 0:
                shares = rule.round_buy(delta)
            else:
                shares = rule.round_sell(-delta, held) if held else 0
            if not shares:
                continue
            side = Order.BUY if delta > 0 else Order.SELL
            order = Order(code, float(shares), side, start, end)
            (buys if delta > 0 else sells).append(order)
        return sells + buys

    def post_exe_step(self, execute_result):
        if self.progress:
            self.progress(self.trade_calendar.get_trade_step(), self.trade_calendar.get_trade_len())
        for order, value, cost, price in execute_result:
            audit = self.trade_exchange.audit.pop((order.start_time, order.stock_id))
            status = "unfilled" if not value else ("filled" if audit["reason"] == "filled" else "reduced")
            self.orders.append(dict(
                signal_date=self.signal_date, trade_date=order.start_time,
                instrument=order.stock_id, side=order.direction.name, status=status,
                requested_shares=order.amount, filled_shares=order.deal_amount if value else 0.0,
                value=value, cost=cost, **audit,
            ))
            if value and order.direction == Order.BUY and order.stock_id not in self.anchors:
                self.anchors[order.stock_id] = audit["factor"]
            elif not self.trade_position.check_stock(order.stock_id):
                self.anchors.pop(order.stock_id, None)
