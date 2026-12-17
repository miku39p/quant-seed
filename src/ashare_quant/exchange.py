"""Daily opening auction approximation for the pinned Qlib Exchange."""

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from math import floor, isclose

import numpy as np
import pandas as pd
from qlib.backtest.decision import Order
from qlib.backtest.exchange import Exchange

RULESET = "cn-open-v5"
TICK_CNY = 0.01
PREVIOUS_AMOUNT = "Ref($amount, 1)"
PREVIOUS = "Ref($close, 1)"
# Qlib trades in whole shares at unadjusted prices. The adjustment factor is kept here.
ADJ_FACTOR = "$adj_factor"
# Daily factors in the snapshot drift by up to about 0.1% without any corporate action.
# A larger move against the holding's anchor factor is treated as a corporate action.
ACTION_THRESHOLD = 0.003


@dataclass(frozen=True)
class Rule:
    limit_pct: int
    minimum: int = 100
    step: int = 100

    def round_buy(self, shares):
        """Largest valid bid quantity not above the request, in whole shares."""
        # Never round an unaffordable quantity up by a fraction of a share.
        lots = floor(shares / self.step + 1e-9) * self.step
        return lots if lots >= self.minimum else 0

    def round_sell(self, shares, holding):
        """Largest valid ask quantity not above the request.

        Selling the whole holding is always allowed. A balance below one board lot
        (100 shares, or 200 on STAR) may only leave in a single order.
        """
        holding = whole_shares(holding)
        if shares >= holding - 1e-9:
            return holding
        if self.step == 1:
            # STAR and BJ: at least the minimum, then any whole share.
            lots = floor(shares + 1e-9)
            return lots if lots >= self.minimum else 0
        lots = floor(shares / self.step + 1e-9) * self.step
        odd = holding % self.step
        if odd and shares + 1e-9 >= odd:
            # A main-board odd remainder can be added to round lots in one order.
            lots = max(lots, floor((shares - odd) / self.step + 1e-9) * self.step + odd)
        return lots


def whole_shares(amount):
    shares = round(amount)
    if abs(amount - shares) > 1e-6:
        raise ValueError(f"股数必须为整数，实际为 {amount}")
    return int(shares)


def round_fee(fee):
    """Round once, at the billing precision."""
    return float(Decimal(str(fee)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def corporate_action(shares, ratio, reference):
    """Convert a holding at a share-count change into whole shares plus cash in lieu.

    Shares are scaled by the ratio and rounded down. The fractional share is paid at
    the ex-date reference price, rounded to the cent.
    """
    exact = whole_shares(shares) * ratio
    after = floor(exact + 1e-9)
    cash = floor((exact - after) * reference * 100 + 0.5) / 100
    return after, max(cash, 0.0)


# Bonus and transfer issues are announced per 10 shares, so n new shares per 10 held
# multiply the holding by 1 + n/10.
BONUS_STEP = 0.1


@dataclass(frozen=True)
class InferredAction:
    kind: str  # cash_dividend, bonus, bonus_and_dividend, proportional or none
    multiple: float  # shares after / shares before, before rounding
    dividend: float  # pre-tax cash per share held before the ex-date, in yuan


def infer_action(ratio, previous_close):
    """Split an adjustment factor ratio into a bonus multiple and a cash dividend.

    Adjusted prices are raw prices times the factor, so across an ex-date the ratio is
    the previous raw close P over the ex-date reference price (P - D) / s, where s is
    the bonus multiple and D the pre-tax dividend per old share:

        ratio = P * s / (P - D),  D = P * (1 - s / ratio)

    The snapshot has no dividend records. s is taken as the largest 1 + n/10 not above
    the ratio and the rest is read as cash. A ratio just below the next multiple, within
    ACTION_THRESHOLD, is a bonus issue with no dividend. A falling factor (reverse split
    or data revision) cannot hold a dividend and is applied proportionally.
    """
    if not (previous_close > 0 and ratio > 0):
        raise ValueError(f"无法推断公司行动：比值 {ratio}，前收 {previous_close}")
    if ratio < 1:
        return InferredAction("proportional", ratio, 0.0)
    steps = floor((ratio - 1) / BONUS_STEP + 1e-9)
    if ratio >= (1 + (steps + 1) * BONUS_STEP) * (1 - ACTION_THRESHOLD):
        steps += 1
    multiple = round(1 + steps * BONUS_STEP, 10)
    dividend = max(previous_close * (1 - multiple / ratio), 0.0)
    if dividend < 0.0005:  # Below 0.1 fen per share, treat as factor noise.
        dividend = 0.0
    if steps and dividend:
        kind = "bonus_and_dividend"
    elif steps:
        kind = "bonus"
    elif dividend:
        kind = "cash_dividend"
    else:
        kind = "none"
    return InferredAction(kind, multiple, dividend)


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
        for val, reason in ((opening, "invalid_open"), (previous, "invalid_previous"),
                            (factor, "invalid_factor")):
            if val is None:
                return "missing_quote", opening, None, None
            if not np.isfinite(val) or val <= 0:
                return reason, opening, None, None
        # Quotes are already unadjusted. See _update_limit.
        lo, hi = price_bounds(float(previous), 1.0, rule_for(code, start).limit_pct)
        # Recover the original tick before applying slippage to float32 adjusted quotes.
        cents = floor(float(opening) * 100 + 0.5)
        if cents < 1:
            return "invalid_open", opening, None, None
        opening = cents / 100
        if opening >= hi:
            return "limit_up", opening, lo, hi
        if opening <= lo:
            return "limit_down", opening, lo, hi
        return None, opening, lo, hi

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
        # Amounts are whole shares because Qlib's factor is 1. Sells keep valid odd lots.
        if stock_id:
            return rule_for(stock_id, start_time).round_buy(deal_amount)
        if self._active_holding is None:
            return self._active_rule.round_buy(deal_amount)
        return self._active_rule.round_sell(deal_amount, self._active_holding)

    def _fee(self, value, rate):
        proportional = Decimal(str(value)) * Decimal(str(rate))
        return round_fee(max(proportional, Decimal(str(self.min_cost))))

    def _get_buy_amount_by_cash_limit(self, trade_price, cash, cost_ratio):
        # Rounding can reduce the fee by up to half a cent. Start at the upper
        # bound, then test the actual bill, including the minimum commission.
        budget = min((cash + 0.005) / (1 + cost_ratio), cash - round_fee(self.min_cost))
        rule = self._active_rule
        cents = round(trade_price * 100)
        shares = rule.round_buy(max(0, budget) / trade_price)
        while shares:
            value = shares * cents / 100
            if value + self._fee(value, cost_ratio) <= cash + 1e-9:
                break
            shares = rule.round_buy(shares - 1)
        return float(shares)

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
            if rounded(limit / price) < rounded(amount):
                reason = "capacity"
            amount = min(amount, limit / price)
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
