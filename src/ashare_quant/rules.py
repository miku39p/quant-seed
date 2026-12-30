"""Price, share and corporate action rules shared by simulation and archive checks."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from math import floor, isfinite

RULESET = "cn-open-v5"
TICK_CNY = 0.01
# Daily factors in the snapshot drift by up to about 0.1% without any corporate action.
# A larger move against the holding's anchor factor is treated as a corporate action.
ACTION_THRESHOLD = 0.003


@dataclass(frozen=True)
class Rule:
    limit_pct: int
    minimum: int = 100
    step: int = 100

    def capacity(self, limit, price):
        """Clip to whole shares before applying board-lot tolerances."""
        return floor((limit + 1e-8) / price)

    def round_buy(self, shares):
        """Largest valid bid quantity not above the request, in whole shares."""
        # Never round an unaffordable quantity up by a fraction of a share.
        lots = floor(shares / self.step + 1e-9) * self.step
        return lots if lots >= self.minimum else 0

    def reduce_sell(self, shares, holding):
        """Smallest valid sale meeting a risk cap, including full odd-lot exits."""
        if shares <= 1e-9:
            return 0
        lots = max(self.minimum, -floor(-shares / self.step + 1e-9) * self.step)
        if self.step > 1:
            odd = whole_shares(holding) % self.step
            lots = min(lots, odd - floor((odd - shares) / self.step + 1e-9) * self.step)
        return min(whole_shares(holding), lots)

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


def slipped_price(cents, slippage, min_ticks, buy, lo, hi, factor=1.0):
    """Apply symmetric tick rounding and clip to the execution day's bounds."""
    ticks = int((cents * slippage).to_integral_value(rounding=ROUND_HALF_UP))
    if slippage:
        ticks = max(ticks, min_ticks)
    if buy:
        return min((cents + ticks) * factor / 100, hi)
    return max((cents - ticks) * factor / 100, lo)


def trade_fee(value, rate, minimum):
    return round_fee(max(Decimal(str(value)) * Decimal(str(rate)), Decimal(str(minimum))))


def affordable_shares(rule, price, cash, rate, minimum):
    # A rounded fee can save up to half a cent. Test the actual bill at the upper bound.
    budget = min((cash + 0.005) / (1 + rate), cash - round_fee(minimum))
    cents = round(price * 100)
    shares = rule.round_buy(max(0, budget) / price)
    while shares:
        value = shares * cents / 100
        if value + trade_fee(value, rate, minimum) <= cash + 1e-9:
            break
        shares = rule.round_buy(shares - 1)
    return shares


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
        return Rule(20 if day.isoformat()[:10] >= "2020-08-24" else 10)
    if code.startswith(("SH688", "SH689")):
        return Rule(20, 200, 1)
    if code.startswith("BJ") and day.isoformat()[:10] >= "2021-11-15":
        return Rule(30, 100, 1)
    raise ValueError(f"不支持的证券或交易日期 {code} {day.isoformat()[:10]}")


def price_bounds(previous, factor, pct):
    """Estimate tick-aligned bounds in adjusted units from today's price scale."""
    cents = floor(previous / factor * 100 + 0.5)
    if cents < 1:
        raise ValueError("前收按当日复权因子换算后不足一分钱")
    upper = max(cents + 1, (cents * (100 + pct) + 50) // 100)
    lower = max(1, min(cents - 1, (cents * (100 - pct) + 50) // 100))
    return lower * factor / 100, upper * factor / 100


def opening_bounds(code, start, opening, previous, factor):
    """Prices in yuan, with the prior close restated on today's share basis."""
    for val, reason in ((opening, "invalid_open"), (previous, "invalid_previous"),
                        (factor, "invalid_factor")):
        if val is None:
            return "missing_quote", opening, None, None
        if not isfinite(val) or val <= 0:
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
