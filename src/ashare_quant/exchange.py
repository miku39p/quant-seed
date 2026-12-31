"""Daily opening auction approximation for the pinned Qlib Exchange."""

from dataclasses import replace
from decimal import Decimal
from math import isclose

import numpy as np
import pandas as pd
from qlib.backtest.decision import Order
from qlib.backtest.exchange import Exchange
from qlib.backtest.high_performance_ds import NumpyQuote
from qlib.config import C

from .rules import (ACTION_THRESHOLD, RULESET, TICK_CNY, corporate_action, infer_action,
                    affordable_shares, opening_bounds, price_bounds, round_fee, rule_for, slipped_price,
                    trade_fee, whole_shares)

# Keep the trading-rule imports used by existing callers of this module.
__all__ = [
    "ACTION_THRESHOLD", "RULESET", "TICK_CNY", "OpenExchange", "corporate_action", "infer_action",
    "price_bounds", "round_fee", "rule_for", "trade_fee", "affordable_shares", "opening_bounds",
    "slipped_price", "whole_shares", "PREVIOUS_AMOUNT", "PREVIOUS", "ADJ_FACTOR",
]

PREVIOUS_AMOUNT = "Ref($amount, 1)"
PREVIOUS = "Ref($close, 1)"
# Qlib trades in whole shares at unadjusted prices. The adjustment factor is kept here.
ADJ_FACTOR = "$adj_factor"


class QuoteCache:
    """Converted daily prices scoped to one period. No account or execution state."""

    def __init__(self, max_bytes=32 * 2**20):
        self.max_bytes = max_bytes
        self.key = self.frame = self.quote = None

    def store(self, key, frame):
        self.key = self.frame = self.quote = None
        if int(frame.memory_usage(deep=True).sum()) <= self.max_bytes:
            self.key, self.frame = key, frame.copy()

    def build(self, frame, freq):
        # Qlib invokes this factory after get_quote_from_qlib().
        if self.frame is None or not frame.index.equals(self.frame.index):
            return NumpyQuote(frame, freq)
        if self.quote is None:
            self.quote = NumpyQuote(frame, freq)
        return self.quote


class OpenExchange(Exchange):
    """Use only opening information for orders. Closing quotes are for valuation."""

    def __init__(self, *, slippage_bps, min_slippage_ticks=1, max_participation=0.0,
                 quote_cache=None, **kwargs):
        self.min_slippage_ticks = min_slippage_ticks
        self.max_participation = max_participation
        self.slippage = Decimal(str(slippage_bps)) / 10000
        self.audit = {}
        fields = [PREVIOUS, PREVIOUS_AMOUNT] if max_participation else [PREVIOUS]
        self._quote_cache = quote_cache
        if quote_cache is not None:
            kwargs["quote_cls"] = quote_cache.build
        super().__init__(deal_price="open", subscribe_fields=fields, **kwargs)
        if quote_cache is not None:
            self._quote_cache = None
            self.quote_cls = NumpyQuote

    def get_quote_from_qlib(self):
        cache = self._quote_cache
        if cache is None:
            return super().get_quote_from_qlib()
        key = str(C.dpm.provider_uri), self.start_time, self.end_time, self.freq, tuple(self.all_fields)
        if cache.key != key:
            super().get_quote_from_qlib()
            cache.store(key, self.quote_df)
            return

        # Never convert prices twice or expose stocks belonging only to other cases.
        codes = self.codes
        known = cache.frame.index.get_level_values("instrument")
        missing = sorted(set(codes).difference(known))
        if missing:
            self.codes = missing
            try:
                super().get_quote_from_qlib()
            finally:
                self.codes = codes
            combined = pd.concat([cache.frame, self.quote_df]).sort_index()
            self.quote_df = combined.loc[combined.index.get_level_values("instrument").isin(codes)]
            cache.store(key, combined)
        else:
            self.quote_df = cache.frame.loc[known.isin(codes)].copy()
        self.trade_w_adj_price = False

    def _update_limit(self, limit_threshold):
        # Qlib calls this hook before constructing NumpyQuote. Check limits on
        # demand below, without using $change or the availability of today's close.
        q = self.quote_df
        if q.index.has_duplicates:
            raise ValueError("成交行情存在重复的证券和交易日")
        q.loc[~np.isfinite(q["$close"]) | (q["$close"] <= 0), "$close"] = np.nan
        # Account in whole shares and yuan. Qlib sees factor 1, so its amount is the
        # share count and its price the unadjusted price. Corporate actions are
        # applied to holdings by the strategy at the open, see corporate_action.
        factor = q["$factor"].astype(float)
        valid = np.isfinite(factor) & (factor > 0)
        q[ADJ_FACTOR] = factor.where(valid)
        for column in ("$open", PREVIOUS):
            # Rows without a factor are rejected in opening() before prices are used.
            q[column] = q[column].astype(float).where(~valid, q[column] / factor)
        # Closing prices are for valuation only. Without a factor the raw close is unknown.
        q["$close"] = (q["$close"].astype(float) / q[ADJ_FACTOR] * 100).round() / 100
        q["$factor"] = np.where(valid, 1.0, np.nan)
        # Base Exchange disables rounding globally for a single missing factor.
        # Our per-order check rejects the affected rows before rounding.
        self.trade_w_adj_price = False

    def opening(self, code, start, end):
        opening, previous, factor = (
            self.get_quote_info(code, start, end, field) for field in ("$open", PREVIOUS, ADJ_FACTOR)
        )
        return opening_bounds(code, start, opening, previous, factor)

    def adj_factor(self, code, start, end):
        """Today's adjustment factor, or None when it is missing or invalid."""
        factor = self.get_quote_info(code, start, end, ADJ_FACTOR)
        if factor is not None and np.isfinite(factor) and factor > 0:
            return float(factor)
        return None

    def check_stock_limit(self, stock_id, start_time, end_time, direction=None):
        reason, *_ = self.opening(stock_id, start_time, end_time)
        if reason == "limit_up":
            return direction != Order.SELL
        if reason == "limit_down":
            return direction != Order.BUY
        return reason is not None

    def is_stock_tradable(self, stock_id, start_time, end_time, direction=None):
        # check_stock_suspended uses the end-of-day close. Leave it to Account.
        return not self.check_stock_limit(stock_id, start_time, end_time, direction)

    def get_deal_price(self, stock_id, start_time, end_time, direction, method="ts_data_last"):
        if method is None:  # Qlib's reference-price indicator uses the unmodified open.
            return self.get_quote_info(stock_id, start_time, end_time, "$open", method=None)
        _, opening, lo, hi = self.opening(stock_id, start_time, end_time)
        if lo is None:
            return np.nan
        factor = float(self.get_factor(stock_id, start_time, end_time))
        cents = round(opening / factor * 100)
        return slipped_price(cents, self.slippage, self.min_slippage_ticks,
                             direction == Order.BUY, lo, hi, factor)

    def round_amount_by_trade_unit(self, deal_amount, factor=None, stock_id=None,
                                   start_time=None, end_time=None):
        # Qlib's sequential executor passes only amount and factor from inside deal_order.
        # Amounts are whole shares because Qlib's factor is 1. Sells keep valid odd lots.
        if stock_id:
            return rule_for(stock_id, start_time).round_buy(deal_amount)
        if self._active_holding is None:
            return self._active_rule.round_buy(deal_amount)
        return self._active_rule.round_sell(deal_amount, self._active_holding)

    def _fee(self, value, rate):
        return trade_fee(value, rate, self.min_cost)

    def _get_buy_amount_by_cash_limit(self, trade_price, cash, cost_ratio):
        return float(affordable_shares(self._active_rule, trade_price, cash, cost_ratio, self.min_cost))

    def _calc_trade_info_by_order(self, order, position, dealt_order_amount):
        """Clip before Qlib tests the fee on the entire request. Preserve the original order."""
        code, day, end = order.stock_id, order.start_time, order.end_time
        audit = self.audit[day, code]
        price = self.get_deal_price(code, day, end, order.direction)
        factor = float(self.get_factor(code, day, end))
        holding = position.get_stock_amount(code) if position.check_stock(code) else 0
        sell = order.direction == Order.SELL

        def rounded(amount):
            if sell:
                return self._active_rule.round_sell(amount, holding)
            return self._active_rule.round_buy(amount)

        amount = min(order.amount, holding) if sell else order.amount
        reason = "lot"
        if self.max_participation:
            # investment_data uses thousand yuan. One net order per instrument per day.
            previous = self.get_quote_info(code, day, end, PREVIOUS_AMOUNT)
            if previous is None or not np.isfinite(previous) or previous <= 0:
                audit["reason"] = "invalid_amount"
                order.factor, order.deal_amount = factor, 0.0
                return price, 0.0, 0.0
            limit = float(previous) * 1000 * self.max_participation
            audit.update(previous_amount_cny=float(previous) * 1000, capacity_cny=limit)
            cap = self._active_rule.capacity(limit, price)
            if rounded(cap) < rounded(amount):
                reason = "capacity"
            amount = min(amount, cap)
        if not sell:
            affordable = self._get_buy_amount_by_cash_limit(price, position.get_cash(), self.open_cost)
            if rounded(affordable) < rounded(amount):
                reason = "cash"
            amount = min(amount, affordable)

        executable = replace(order, amount=rounded(amount))
        self._active_holding = holding if sell else None
        try:
            price, value, _ = super()._calc_trade_info_by_order(executable, position, dealt_order_amount)
        finally:
            del self._active_holding
        order.deal_amount, order.factor = executable.deal_amount, executable.factor
        if order.deal_amount:
            # Whole shares times a whole-cent price gives the traded value exactly.
            shares = whole_shares(order.deal_amount)
            order.deal_amount = float(shares)
            value = shares * round(price * 100) / 100
        cost = self._fee(value, self.close_cost if sell else self.open_cost) if value else 0.0
        result = price, value, cost
        if isclose(order.deal_amount, order.amount, rel_tol=1e-10):
            reason = "filled"
        elif order.deal_amount < executable.amount - 1e-9:
            reason = "cash"
        audit["reason"] = reason
        return result

    def deal_order(self, order, trade_account=None, position=None, dealt_order_amount=None):
        code, day = order.stock_id, order.start_time
        rule = rule_for(code, day)
        reason, opening, lo, hi = self.opening(code, day, order.end_time)
        pos = trade_account.current_position if trade_account is not None else position
        before = whole_shares(pos.get_stock_amount(code)) if pos.check_stock(code) else 0
        # The pinned Position._sell_stock uses np.isclose to detect liquidation.
        # Keep the original lot metadata in case it deletes a nonzero remainder.
        lot = pos.position[code] if before and order.direction == Order.SELL else None
        audit = self.audit[day, code] = dict(
            reason=reason, factor=self.adj_factor(code, day, order.end_time),
            reference_cny=opening,
            limit_pct=rule.limit_pct, minimum=rule.minimum, step=rule.step,
            cash_before=pos.get_cash(), previous_amount_cny=None, capacity_cny=None,
        )
        self._active_rule = rule
        try:
            value, cost, price = super().deal_order(order, trade_account, position, dealt_order_amount)
        finally:
            del self._active_rule
        if pos.get_cash() < -0.01:
            raise ValueError(f"{day.date()} {code} 成交后余额为负")
        if value:
            # Qlib's Position derives the amount from value / price. Book exact shares.
            shares = whole_shares(order.deal_amount)
            after = before + shares if order.direction == Order.BUY else before - shares
            if lot is not None and after > 0 and not pos.check_stock(code) and np.isclose(before, shares):
                pos.position[code] = lot
                lot["amount"] = after
            held = pos.get_stock_amount(code) if pos.check_stock(code) else 0
            if after < 0 or abs(held - after) > 1e-6:
                raise ValueError(f"{day.date()} {code} 成交后持仓 {held} 与整数股 {after} 不符")
            if after:
                pos.position[code]["amount"] = after
        audit.update(
            price_cny=f"{price / float(order.factor):.2f}" if value else None,
            cash_after=pos.get_cash(),
            slippage_cost=(price - opening) * order.deal_amount_delta if value else 0.0,
        )
        return value, cost, price
