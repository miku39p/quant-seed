"""Combine independently ranked signals, then trade one net order per security."""

import math
from collections import defaultdict
from math import fsum

import pandas as pd
from qlib.backtest.decision import Order, TradeDecisionWO
from qlib.strategy.base import BaseStrategy

from .strategies._base import InsufficientCandidates
from .exchange import ACTION_THRESHOLD, corporate_action, infer_action, rule_for
from .risk import AccountRiskTracker, apply_liquidity_filter, apply_weight_cap


def rank_portfolio(case, sample, signal_date, trade_date, *, scores_out=None,
                   benchmark_ma_info=None, risk_out=None):
    """Rank each signal on its own columns, applying signal-level risk rules deterministically."""
    working, liq_info = apply_liquidity_filter(sample, getattr(case, "signal_risk", None))
    exposure_scale = float(benchmark_ma_info["exposure_scale"]) if benchmark_ma_info else 1.0
    effective_base = case.exposure * exposure_scale

    weights = defaultdict(list)
    contributions = []
    for i, signal in enumerate(case.signals):
        fields = {"close": "$close", **signal.model.fields(signal.args)}
        frame = working[list(fields.values())].copy()
        frame.columns = list(fields)
        if effective_base <= 0:
            if scores_out is not None:
                try:
                    signal.model.rank_targets(frame, signal.args, scores_out=scores_out)
                except ValueError:
                    scores_out.append(pd.Series(dtype=float))
            continue
        try:
            options = {} if scores_out is None else {"scores_out": scores_out}
            picks = signal.model.rank_targets(frame, signal.args, **options)
        except ValueError as exc:
            suffix = f"（流动性过滤后剩余 {liq_info['after']} 只）" if liq_info else ""
            error = InsufficientCandidates if isinstance(exc, InsufficientCandidates) else ValueError
            raise error(f"{signal_date.date()} strategies[{i}] {signal.name}  {exc}{suffix}") from exc
        share = effective_base * signal.weight / signal.args.count
        for rank, (code, row) in enumerate(picks.iterrows(), 1):
            weights[code].append(share)
            contributions.append(dict(
                signal_date=signal_date, trade_date=trade_date, instrument=code,
                strategy_index=i, strategy=signal.name, rank=rank, score=row.score,
                contribution=share,
            ))

    totals = {code: fsum(values) for code, values in weights.items()}
    totals, cap_info = apply_weight_cap(totals, getattr(case, "signal_risk", None))
    codes = list(totals)
    if len(case.signals) > 1:
        codes.sort(key=lambda code: (-totals[code], code))
    targets = [dict(signal_date=signal_date, trade_date=trade_date, instrument=code,
                    ref_close=working.at[code, "$close"], ref_factor=working.at[code, "$factor"],
                    target_weight=totals[code])
               for code in codes]
    if risk_out is not None and getattr(case, "signal_risk", None):
        risk_out.append(dict(
            signal_date=signal_date.date().isoformat() if isinstance(signal_date, pd.Timestamp) else str(signal_date),
            trade_date=trade_date.date().isoformat() if isinstance(trade_date, pd.Timestamp) else str(trade_date),
            benchmark_ma=benchmark_ma_info,
            min_amount=liq_info,
            max_weight=cap_info,
            effective_exposure=round(fsum(t["target_weight"] for t in targets), 6),
        ))
    return targets, contributions


class PortfolioStrategy(BaseStrategy):
    def __init__(self, plan, progress=None, *, plan_dates=None, account_risk=None,
                 initial_cash=0.0, risk_state=None, last_close_date=None):
        super().__init__()
        self.plan = plan
        self.plan_dates = dict(plan_dates or {})
        self.orders = []
        self.actions = []
        # Adjustment factor at which each holding's share count was last valid.
        self.anchors = {}
        self.progress = progress
        self.risk = AccountRiskTracker(account_risk, initial_cash, risk_state)
        self.signal_risk_events = []
        self._current_step = None
        self._last_close_date = last_close_date

    def apply_corporate_actions(self, start, end):
        """Apply bonus issues and cash dividends inferred from the factor at the open."""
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
            self.risk.on_corporate_action(code, action.multiple, action.dividend, after)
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
        self._current_step = (start, end)
        self.apply_corporate_actions(start, end)
        holdings = self.trade_position.get_stock_amount_dict()

        if start not in self.plan:
            if not self.risk.active:
                return []
            act = self.risk.consume_open_actions(is_rebalance=False)
            force_sells = set(act["force_sells"])
            reduce_to = act["portfolio_reduce"]
            if not force_sells and reduce_to is None:
                return []
            self.signal_date = self._last_close_date or start
            value = self.trade_position.calculate_value()
            sells = []
            invested_remaining = 0.0
            remaining_codes = []
            for code in sorted(holdings):
                held = holdings[code]
                if code in force_sells or reduce_to == 0.0:
                    shares = rule_for(code, start).round_sell(held, held)
                    if shares:
                        sells.append(Order(code, float(shares), Order.SELL, start, end))
                else:
                    remaining_codes.append(code)
                    invested_remaining += held * self.trade_position.get_stock_price(code)
            if reduce_to is not None and reduce_to > 0.0 and value > 0 and remaining_codes:
                current_ratio = invested_remaining / value
                if current_ratio > reduce_to + 1e-6:
                    scale = reduce_to / current_ratio
                    for code in remaining_codes:
                        held = holdings[code]
                        delta = held * (1.0 - scale)
                        shares = rule_for(code, start).round_sell(delta, held)
                        if shares:
                            sells.append(Order(code, float(shares), Order.SELL, start, end))
            return sells

        rows = self.plan[start]
        self.signal_date = self.plan_dates.get(start) or (rows[0]["signal_date"] if rows else (self._last_close_date or start))
        blocked = set()
        exposure_cap = None
        if self.risk.active:
            act = self.risk.consume_open_actions(is_rebalance=True)
            blocked = act["blocked"]
            exposure_cap = act["exposure_cap"]

        eligible = [row for row in rows if row["instrument"] not in blocked and row["target_weight"] > 0]
        total_weight = fsum(row["target_weight"] for row in eligible)
        scale = 1.0
        if exposure_cap is not None:
            if exposure_cap <= 0:
                scale = 0.0
            elif total_weight > exposure_cap + 1e-12:
                scale = exposure_cap / total_weight

        value = self.trade_position.calculate_value()
        targets = {}
        for row in eligible:
            code = row["instrument"]
            weight = row["target_weight"] * scale
            if weight <= 0:
                continue
            # Signal prices are adjusted. Today's factor restates them as an ex-date
            # reference price in yuan. Without it, use the signal day's own factor.
            # A missing factor today also blocks the fill at the open.
            factor = self.trade_exchange.adj_factor(code, start, end) or float(row.get("ref_factor", "nan"))
            if not factor > 0:
                targets[code] = holdings.get(code, 0)  # Shares unknown. Leave the holding as it is.
                continue
            targets[code] = value * weight * factor / float(row["ref_close"])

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

        if self.risk.active and self._current_step is not None:
            start, end = self._current_step
            holdings_after = self.trade_position.get_stock_amount_dict()
            self.risk.on_fills(execute_result, holdings_after)
            holdings_close = {}
            market_value = 0.0
            for code, shares in holdings_after.items():
                mark = self.trade_exchange.get_close(code, start, end)
                if mark is None or not math.isfinite(mark) or mark <= 0:
                    mark = self.trade_position.get_stock_price(code)
                close = float(mark)
                holdings_close[code] = close
                market_value += float(shares) * close
            equity = float(self.trade_position.get_cash()) + market_value
            day_str = start.date().isoformat() if isinstance(start, pd.Timestamp) else str(start)
            self.risk.on_close(day_str, equity, holdings_close)
            self._last_close_date = start
