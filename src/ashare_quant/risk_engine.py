"""Runtime signal-level risk evaluators and deterministic account-level risk state machine."""

import math
from math import fsum

import numpy as np
import pandas as pd

from .config import BENCHMARKS
from .risk_store import CAP_MODE_LABELS, normalize_account_risk


def signal_risk_history(signal_risk):
    """Extra warmup trading days required before the first signal date."""
    if not signal_risk:
        return 0
    cfg = signal_risk["config"]
    days = 0
    ma = cfg.get("benchmark_ma")
    if ma and ma.get("enabled"):
        days = max(days, ma["window"] - 1)
    liq = cfg.get("min_amount")
    if liq and liq.get("enabled"):
        days = max(days, liq["window"] - 1)
    return days


def liquidity_field(signal_risk):
    if not signal_risk:
        return None
    liq = signal_risk["config"].get("min_amount")
    if not liq or not liq.get("enabled"):
        return None
    return "$amount" if liq["window"] == 1 else f"Mean($amount, {liq['window']})"


def signal_risk_fields(signal_risk):
    field = liquidity_field(signal_risk)
    return [field] if field else []


def load_benchmark_ma(signal_risk, signal_dates):
    """Load benchmark close and MA(N) on signal_dates using only data up to each signal_date."""
    if not signal_risk:
        return {}
    ma = signal_risk["config"].get("benchmark_ma")
    if not ma or not ma.get("enabled"):
        return {}
    from qlib.data import D

    code = ma["benchmark"]
    window = ma["window"]
    ma_field = f"Mean($close, {window})"
    dates = pd.DatetimeIndex(signal_dates)
    frame = D.features([code], ["$close", ma_field], dates[0], dates[-1], freq="day")
    if frame.empty:
        raise ValueError(f"基准 {BENCHMARKS[code]} 缺少均线择时所需行情")
    series = frame.droplevel("instrument").reindex(dates)
    result = {}
    for day in dates:
        row = series.loc[day]
        close = float(row["$close"])
        ma_val = float(row[ma_field])
        if not (math.isfinite(close) and close > 0 and math.isfinite(ma_val) and ma_val > 0):
            raise ValueError(f"基准 {BENCHMARKS[code]} 在 {day.date()} 缺少有效均线（MA{window}）数据")
        triggered = close < ma_val
        scale = float(ma["below_exposure"]) if triggered else 1.0
        result[day] = dict(
            benchmark=code,
            benchmark_label=BENCHMARKS[code],
            window=window,
            close=round(close, 4),
            ma=round(ma_val, 4),
            triggered=triggered,
            exposure_scale=scale,
        )
    return result


def apply_liquidity_filter(sample, signal_risk):
    """Filter candidate stocks by N-day average turnover (in 万元) BEFORE ranking."""
    field = liquidity_field(signal_risk)
    if not field:
        return sample, None
    liq = signal_risk["config"]["min_amount"]
    # Qlib cn_data $amount is in 千元 (thousands of CNY); 1 万元 = 10 千元.
    threshold_k = liq["min_wan"] * 10.0
    if field not in sample.columns:
        raise ValueError(f"缺少流动性过滤字段 {field}")
    values = sample[field].astype(float)
    keep = np.isfinite(values) & (values >= threshold_k)
    filtered = sample.loc[keep]
    info = dict(
        window=liq["window"],
        min_wan=liq["min_wan"],
        before=int(len(sample)),
        after=int(len(filtered)),
        filtered_out=int(len(sample) - len(filtered)),
    )
    return filtered, info


def apply_weight_cap(totals, signal_risk):
    """Enforce single-stock weight cap, either leaving excess as cash or redistributing."""
    if not signal_risk or not totals:
        return dict(totals), None
    cap = signal_risk["config"].get("max_weight")
    if not cap or not cap.get("enabled"):
        return dict(totals), None
    limit = float(cap["limit"])
    mode = cap["mode"]
    weights = {k: float(v) for k, v in totals.items()}
    capped_codes = []

    if mode == "cash":
        for code, val in list(weights.items()):
            if val > limit + 1e-12:
                capped_codes.append(code)
                weights[code] = limit
    else:
        locked = set()
        while True:
            over = [c for c, v in weights.items() if c not in locked and v > limit + 1e-12]
            if not over:
                break
            excess = 0.0
            for c in over:
                excess += weights[c] - limit
                weights[c] = limit
                locked.add(c)
                if c not in capped_codes:
                    capped_codes.append(c)
            free = [c for c in weights if c not in locked and weights[c] < limit - 1e-12]
            free_sum = fsum(weights[c] for c in free)
            if not free or free_sum <= 0:
                break
            for c in free:
                weights[c] += excess * (weights[c] / free_sum)

    info = dict(
        limit=limit,
        mode=mode,
        mode_label=CAP_MODE_LABELS[mode],
        capped_codes=sorted(capped_codes),
        capped_count=len(capped_codes),
        weight_before=round(fsum(totals.values()), 6),
        weight_after=round(fsum(weights.values()), 6),
    )
    return weights, info


def default_account_risk_state(initial_equity):
    return dict(
        nav_peak=float(initial_equity),
        dd_remaining=0,
        entry_costs={},
        peak_closes={},
        cooldowns={},
        pending_sells=[],
        pending_portfolio_reduce=None,
    )


class AccountRiskTracker:
    """Deterministic close-evaluated, next-open-executed account risk state machine."""

    def __init__(self, account_risk, initial_equity, state=None):
        self.account_risk = normalize_account_risk(account_risk)
        self.cfg = self.account_risk["config"] if self.account_risk else {}
        base = default_account_risk_state(initial_equity)
        if state:
            base.update(
                nav_peak=float(state.get("nav_peak", initial_equity)),
                dd_remaining=int(state.get("dd_remaining", 0)),
                entry_costs={k: float(v) for k, v in state.get("entry_costs", {}).items()},
                peak_closes={k: float(v) for k, v in state.get("peak_closes", {}).items()},
                cooldowns={k: int(v) for k, v in state.get("cooldowns", {}).items()},
                pending_sells=list(state.get("pending_sells", [])),
                pending_portfolio_reduce=state.get("pending_portfolio_reduce"),
            )
        self.nav_peak = base["nav_peak"]
        self.dd_remaining = base["dd_remaining"]
        self.entry_costs = base["entry_costs"]
        self.peak_closes = base["peak_closes"]
        self.cooldowns = base["cooldowns"]
        self.pending_sells = base["pending_sells"]
        self.pending_portfolio_reduce = base["pending_portfolio_reduce"]
        self.events = []

    @property
    def active(self):
        return bool(self.cfg)

    def to_state(self):
        return dict(
            nav_peak=round(self.nav_peak, 6),
            dd_remaining=int(self.dd_remaining),
            entry_costs={k: round(v, 6) for k, v in sorted(self.entry_costs.items())},
            peak_closes={k: round(v, 6) for k, v in sorted(self.peak_closes.items())},
            cooldowns={k: int(v) for k, v in sorted(self.cooldowns.items()) if v > 0},
            pending_sells=sorted(set(self.pending_sells)),
            pending_portfolio_reduce=self.pending_portfolio_reduce,
        )

    def on_corporate_action(self, code, multiple, dividend, shares_after):
        """Adjust cost basis and peak close on ex-date so splits/dividends never trigger false stops."""
        if not shares_after:
            self.entry_costs.pop(code, None)
            self.peak_closes.pop(code, None)
            return
        if code in self.entry_costs and multiple > 0:
            adjusted_cost = (self.entry_costs[code] - dividend) / multiple
            self.entry_costs[code] = max(adjusted_cost, 1e-6)
        if code in self.peak_closes and multiple > 0:
            adjusted = (self.peak_closes[code] - dividend) / multiple
            if adjusted > 0:
                self.peak_closes[code] = adjusted

    def blocked_codes(self):
        return set(self.cooldowns) | set(self.pending_sells)

    def portfolio_exposure_cap(self):
        if self.dd_remaining > 0 and "portfolio_drawdown" in self.cfg:
            return float(self.cfg["portfolio_drawdown"]["reduced_exposure"])
        return None

    def consume_open_actions(self, *, is_rebalance):
        """Return pending open actions queued at previous close.

        Pending sells/reductions stay queued until on_fills/on_close confirms liquidation
        so limit-down or suspended stocks are retried on the next session without duplicate events.
        """
        sells = sorted(set(self.pending_sells))
        reduce_to = self.pending_portfolio_reduce
        if is_rebalance:
            return dict(blocked=set(self.cooldowns) | set(sells), exposure_cap=self.portfolio_exposure_cap())
        return dict(force_sells=sells, portfolio_reduce=reduce_to)

    def eligible_targets(self, rows):
        """Apply the same close-time restrictions to execution and order previews."""
        blocked = self.blocked_codes()
        eligible = [r for r in rows if r["instrument"] not in blocked and r["target_weight"] > 0]
        total = fsum(r["target_weight"] for r in eligible)
        cap = self.portfolio_exposure_cap()
        if cap is None or total <= cap:
            return eligible
        return [dict(r, target_weight=r["target_weight"] * cap / total) for r in eligible] if cap else []

    def exit_targets(self, holdings, prices, equity):
        """Off-cycle desired shares. Recompute from outstanding positions, never compound a cut."""
        active = holdings.keys() - set(self.pending_sells)
        invested = fsum(holdings[c] * prices[c] for c in active)
        cap = self.pending_portfolio_reduce
        scale = min(1., cap * equity / invested) if cap is not None and invested > 0 else 1.
        return {c: holdings[c] * scale if c in active else 0 for c in sorted(holdings)}

    def cap_targets(self, targets, holdings, prices, equity, day):
        """Round extra sales only if ordinary lot rounding would breach the overall cap."""
        from .rules import rule_for

        cap = self.portfolio_exposure_cap()
        if cap is None:
            return
        excess = -cap * equity
        options = []
        for code in sorted(holdings.keys() | targets.keys()):
            held, price = holdings.get(code, 0), prices.get(code)
            if not price:
                continue
            delta = targets.get(code, 0) - held
            rule = rule_for(code, day)
            if delta < 0:
                sold = rule.round_sell(-delta, held)
                extra = rule.reduce_sell(-delta, held) - sold
                if extra:
                    options.append((extra * price, code, held - sold - extra))
                excess += (held - sold) * price
            else:
                excess += (held + rule.round_buy(delta)) * price
        for value, code, target in sorted(options):
            if excess <= 1e-6:
                break
            targets[code] = target
            excess -= value

    def on_fills(self, fills, holdings_after):
        """Update weighted average entry cost per share and clear completed risk actions after fills."""
        for order, value, cost, price in fills:
            code = order.stock_id
            if not value:
                continue
            if order.direction.name == "BUY":
                after_shares = holdings_after.get(code, 0.0)
                filled = float(order.deal_amount)
                carried = max(after_shares - filled, 0.0)
                prev_cost = self.entry_costs.get(code, 0.0)
                if after_shares > 0:
                    self.entry_costs[code] = (prev_cost * carried + float(value) + float(cost)) / after_shares
                if code not in self.peak_closes and price and price > 0:
                    self.peak_closes[code] = float(price)
        for code in list(self.entry_costs):
            if holdings_after.get(code, 0.0) <= 0:
                self.entry_costs.pop(code, None)
                self.peak_closes.pop(code, None)
        self.pending_sells = [c for c in self.pending_sells if holdings_after.get(c, 0.0) > 0]
        if self.pending_portfolio_reduce is not None:
            has_holdings = any(v > 0 for v in holdings_after.values())
            if self.pending_portfolio_reduce == 0.0:
                if not has_holdings:
                    self.pending_portfolio_reduce = None
            else:
                had_incomplete_sell = any(
                    order.direction.name == "SELL" and order.stock_id not in self.pending_sells
                    and (not value or float(order.deal_amount) < float(order.amount) - 1e-6)
                    for order, value, _, _ in fills
                )
                if not has_holdings or not had_incomplete_sell:
                    self.pending_portfolio_reduce = None

    def on_close(self, day_str, equity, holdings_close):
        """Evaluate end-of-day closes to queue risk actions for the NEXT trading day's open."""
        if not self.active:
            return []
        today_events = []

        # Drop any pending sell/reduce items for positions that are no longer held.
        self.pending_sells = [c for c in self.pending_sells if c in holdings_close]
        if not holdings_close:
            self.pending_portfolio_reduce = None
        existing_pending = set(self.pending_sells)

        # 1. Tick down active per-stock cooldowns by 1 trading day.
        for code in list(self.cooldowns):
            self.cooldowns[code] -= 1
            if self.cooldowns[code] <= 0:
                del self.cooldowns[code]

        # 2. Update peak closes and evaluate per-stock stop-loss / trailing stop-profit.
        sl = self.cfg.get("stop_loss")
        ts = self.cfg.get("trailing_stop")
        cooldown = int(self.cfg.get("cooldown_days", 0))
        pending_sells = []

        for code in sorted(holdings_close):
            close = holdings_close[code]
            if not (math.isfinite(close) and close > 0):
                continue
            prev_peak = self.peak_closes.get(code)
            peak = max(prev_peak, close) if prev_peak is not None else close
            self.peak_closes[code] = peak
            if code in existing_pending:
                # Already queued for liquidation (e.g. unfilled due to limit-down); retry without duplicate event.
                continue
            cost = self.entry_costs.get(code)
            if not (cost and math.isfinite(cost) and cost > 0):
                continue

            triggered = False
            if sl and sl.get("enabled"):
                ret = close / cost - 1.0
                if ret <= -sl["threshold"] + 1e-12:
                    triggered = True
                    pending_sells.append(code)
                    if cooldown > 0:
                        self.cooldowns[code] = cooldown
                    today_events.append(dict(
                        date=day_str, rule="stop_loss", rule_label="个股止损",
                        instrument=code, trigger_value=round(ret, 6), threshold=-sl["threshold"],
                        action="次日开盘清仓",
                        detail=f"收盘价 {close:.2f} 较成本 {cost:.2f} 下跌 {-ret * 100:.2f}%（阈值 -{sl['threshold'] * 100:.0f}%）",
                    ))

            if not triggered and ts and ts.get("enabled"):
                peak_gain = peak / cost - 1.0
                dd = close / peak - 1.0
                if peak_gain >= ts.get("activation", 0.0) - 1e-12 and dd <= -ts["drawdown"] + 1e-12:
                    pending_sells.append(code)
                    if cooldown > 0:
                        self.cooldowns[code] = cooldown
                    today_events.append(dict(
                        date=day_str, rule="trailing_stop", rule_label="移动止盈",
                        instrument=code, trigger_value=round(dd, 6), threshold=-ts["drawdown"],
                        action="次日开盘清仓",
                        detail=f"收盘价 {close:.2f} 较持仓高点 {peak:.2f} 回撤 {-dd * 100:.2f}%（阈值 -{ts['drawdown'] * 100:.0f}%）",
                    ))

        if pending_sells:
            self.pending_sells = sorted(set(self.pending_sells) | set(pending_sells))

        # 3. Evaluate portfolio max-drawdown protection.
        pdd = self.cfg.get("portfolio_drawdown")
        if pdd and pdd.get("enabled") and math.isfinite(equity) and equity > 0:
            if self.dd_remaining > 0:
                self.dd_remaining -= 1
                if self.dd_remaining == 0:
                    self.pending_portfolio_reduce = None
                    self.nav_peak = float(equity)
                    today_events.append(dict(
                        date=day_str, rule="portfolio_recovery", rule_label="回撤恢复",
                        instrument="", trigger_value=0.0, threshold=0.0,
                        action="恢复正常仓位",
                        detail=f"恢复期结束，重置净值高点为 {equity:,.2f}",
                    ))
            else:
                if equity > self.nav_peak:
                    self.nav_peak = float(equity)
                dd = equity / self.nav_peak - 1.0 if self.nav_peak > 0 else 0.0
                if dd <= -pdd["max_drawdown"] + 1e-12:
                    self.dd_remaining = int(pdd["recovery_days"])
                    reduced = float(pdd["reduced_exposure"])
                    self.pending_portfolio_reduce = reduced
                    action = "次日开盘清仓" if reduced == 0 else f"次日开盘降仓至 {reduced:.0%}"
                    today_events.append(dict(
                        date=day_str, rule="portfolio_drawdown", rule_label="组合回撤风控",
                        instrument="", trigger_value=round(dd, 6), threshold=-pdd["max_drawdown"],
                        action=action,
                        detail=f"总资产 {equity:,.2f} 较峰值 {self.nav_peak:,.2f} 回撤 {-dd * 100:.2f}%（阈值 -{pdd['max_drawdown'] * 100:.0f}%）",
                    ))

        self.events.extend(today_events)
        return today_events
