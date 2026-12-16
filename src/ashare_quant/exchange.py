"""Daily opening auction approximation for the pinned Qlib Exchange."""

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from math import floor, isclose

import numpy as np
import pandas as pd
from qlib.backtest.decision import Order
from qlib.backtest.exchange import Exchange

RULESET = "cn-open-v3"
TICK_CNY = 0.01
PREVIOUS_AMOUNT = "Ref($amount, 1)"
PREVIOUS = "Ref($close, 1)"
REASONS = {
    "capacity": "超过成交额上限", "invalid_amount": "前日成交额缺失或无效",
    "filled": "全部成交", "lot": "申报数量取整", "cash": "可用资金不足",
    "limit_up": "开盘触及上限", "limit_down": "开盘触及下限",
    "invalid_open": "开盘价缺失或无效", "invalid_previous": "前收缺失或无效",
    "invalid_factor": "复权因子缺失或无效", "missing_quote": "无当日行情",
}


@dataclass(frozen=True)
class Rule:
    limit_pct: int
    minimum: int = 100
    step: int = 100

    def round_amount(self, amount, factor):
        # Never round an unaffordable quantity up by a fraction of a share.
        shares = floor(amount * factor / self.step + 1e-10) * self.step
        return shares / factor if shares >= self.minimum else 0.0


def rule_for(code, day):
    if code.startswith(("SH60", "SZ00")):
        return Rule(10)
    if code.startswith("SZ30"):
        return Rule(20 if day >= pd.Timestamp("2020-08-24") else 10)
    if code.startswith(("SH688", "SH689")):
        return Rule(20, 200, 1)
    if code.startswith("BJ") and day >= pd.Timestamp("2021-11-15"):
        return Rule(30, 100, 1)
    raise ValueError(f"不支持的证券或交易日期 {code} {day.date()}")


def price_bounds(previous, factor, pct):
    """Estimate tick-aligned bounds in adjusted units from today's price scale."""
    cents = floor(previous / factor * 100 + 0.5)
    if cents < 1:
        raise ValueError("前收按当日复权因子换算后不足一分钱")
    upper = max(cents + 1, (cents * (100 + pct) + 50) // 100)
    lower = max(1, min(cents - 1, (cents * (100 - pct) + 50) // 100))
    return lower * factor / 100, upper * factor / 100


class OpenExchange(Exchange):
    """Use only opening information for orders. Closing quotes are for valuation."""

    def __init__(self, *, slippage_bps, min_slippage_ticks=1, max_participation=0.0, **kwargs):
        self.min_slippage_ticks = min_slippage_ticks
        self.max_participation = max_participation
        self.slippage = Decimal(str(slippage_bps)) / 10000
        self.audit = {}
        fields = [PREVIOUS, PREVIOUS_AMOUNT] if max_participation else [PREVIOUS]
        super().__init__(deal_price="open", subscribe_fields=fields, **kwargs)

    def _update_limit(self, limit_threshold):
        # Qlib calls this hook before constructing NumpyQuote. Check limits on
        # demand below, without using $change or the availability of today's close.
        q = self.quote_df
        if q.index.has_duplicates:
            raise ValueError("成交行情存在重复的证券和交易日")
        q.loc[~np.isfinite(q["$close"]) | (q["$close"] <= 0), "$close"] = np.nan
        # Base Exchange disables rounding globally for a single missing factor.
        # Our per-order check rejects the affected rows before rounding.
        self.trade_w_adj_price = False

    def opening(self, code, start, end):
        opening, previous, factor = (
            self.get_quote_info(code, start, end, field) for field in ("$open", PREVIOUS, "$factor")
        )
        for val, reason in ((opening, "invalid_open"), (previous, "invalid_previous"),
                            (factor, "invalid_factor")):
            if val is None:
                return "missing_quote", opening, None, None
            if not np.isfinite(val) or val <= 0:
                return reason, opening, None, None
        lo, hi = price_bounds(float(previous), float(factor), rule_for(code, start).limit_pct)
        # Recover the original tick before applying slippage to float32 adjusted quotes.
        cents = floor(float(opening) / float(factor) * 100 + 0.5)
        if cents < 1:
            return "invalid_open", opening, None, None
        opening = cents * float(factor) / 100
        if opening >= hi:
            return "limit_up", opening, lo, hi
        if opening <= lo:
            return "limit_down", opening, lo, hi
        return None, opening, lo, hi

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
        # Round the magnitude symmetrically. A half-tick costs one tick on either side.
        ticks = int((cents * self.slippage).to_integral_value(rounding=ROUND_HALF_UP))
        if self.slippage:
            ticks = max(ticks, self.min_slippage_ticks)
        if direction == Order.BUY:
            return min((cents + ticks) * factor / 100, hi)
        return max((cents - ticks) * factor / 100, lo)

    def round_amount_by_trade_unit(self, deal_amount, factor=None, stock_id=None,
                                   start_time=None, end_time=None):
        # Qlib's sequential executor passes only amount and factor from inside deal_order.
        rule = rule_for(stock_id, start_time) if stock_id else self._active_rule
        return rule.round_amount(deal_amount, factor)

    def _get_buy_amount_by_cash_limit(self, trade_price, cash, cost_ratio):
        # Both the proportional fee and the minimum fee must fit the balance.
        budget = min(cash / (1 + cost_ratio), cash - self.min_cost)
        return max(0, budget) / trade_price

    def _calc_trade_info_by_order(self, order, position, dealt_order_amount):
        """Clip before Qlib tests the fee on the entire request. Preserve the original order."""
        code, day, end = order.stock_id, order.start_time, order.end_time
        audit = self.audit[day, code]
        price = self.get_deal_price(code, day, end, order.direction)
        factor = float(self.get_factor(code, day, end))
        holding = position.get_stock_amount(code) if position.check_stock(code) else 0
        sell = order.direction == Order.SELL

        def rounded(amount):
            if sell and amount >= holding:
                return holding
            return self._active_rule.round_amount(amount, factor)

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
            if rounded(limit / price) < rounded(amount):
                reason = "capacity"
            amount = min(amount, limit / price)
        if not sell:
            affordable = self._get_buy_amount_by_cash_limit(price, position.get_cash(), self.open_cost)
            if rounded(affordable) < rounded(amount):
                reason = "cash"
            amount = min(amount, affordable)

        executable = replace(order, amount=rounded(amount))
        result = super()._calc_trade_info_by_order(executable, position, dealt_order_amount)
        order.deal_amount, order.factor = executable.deal_amount, executable.factor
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
        audit = self.audit[day, code] = dict(
            reason=reason, open_adj=opening, lower_adj=lo, upper_adj=hi,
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
        audit.update(
            price_cny=f"{price / float(order.factor):.2f}" if value else None,
            cash_after=pos.get_cash(),
            slippage_cost=(price - opening) * order.deal_amount_delta if value else 0.0,
        )
        return value, cost, price
