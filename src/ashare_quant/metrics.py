"""Performance computed from after-cost account NAV, including the first session."""

import math

import numpy as np
import pandas as pd
from qlib.contrib.evaluate import risk_analysis

from .config import ANNUAL_DAYS, RISK_FREE_RATE


def period_returns(daily, freq):
    """Use previous period-end NAV, or initial capital for the first period."""
    groups = daily.groupby(daily.index.to_period(freq))
    end = groups[["nav", "benchmark_nav"]].last()
    returns = end / end.shift(fill_value=1.0) - 1
    returns.columns = ["net_return", "benchmark_return"]
    returns["excess_return"] = returns.net_return - returns.benchmark_return
    returns["trading_days"] = groups.size()
    return returns


def drawdown_episode(nav, drawdown):
    """Last peak before the first deepest trough, then first recovery to that peak."""
    trough = int(drawdown.argmin())
    depth = float(drawdown.iloc[trough])
    result = dict(max_drawdown=depth, drawdown_peak=None, drawdown_trough=None,
                  recovery_date=None, recovery_days=None, drawdown_duration=None,
                  recovery_status="no_drawdown")
    if depth == 0:
        return result
    values = np.r_[1.0, nav.to_numpy()]
    high = values[:trough + 1].max()
    peak = int(np.flatnonzero(values[:trough + 1] == high)[-1]) - 1
    hits = np.flatnonzero(nav.to_numpy()[trough + 1:] >= high)
    end = trough + 1 + int(hits[0]) if len(hits) else len(nav) - 1
    result.update(drawdown_peak=str(nav.index[peak].date()) if peak >= 0 else None,
                  drawdown_trough=str(nav.index[trough].date()),
                  drawdown_duration=end - peak, recovery_status="unrecovered")
    if len(hits):
        result.update(recovery_date=str(nav.index[end].date()), recovery_days=end - trough,
                      recovery_status="recovered")
    return result


def performance(daily):
    """Return scalar metrics, calendar months and years. Missing ratios serialize as null."""
    nav = daily.nav
    if (daily.empty or not daily.index.is_monotonic_increasing or daily.index.has_duplicates
            or not np.isfinite(daily[["nav", "benchmark_nav", "turnover"]]).all().all()
            or (daily[["nav", "benchmark_nav"]] <= 0).any().any()):
        raise ValueError("绩效计算需要按日递增的正净值和有效换手率")
    returns = nav / nav.shift(fill_value=1.0) - 1
    drawdown = nav / nav.cummax().clip(lower=1.0) - 1
    daily["net_return"] = returns
    daily["drawdown"] = drawdown
    daily["excess_return"] = returns - (daily.benchmark_nav / daily.benchmark_nav.shift(fill_value=1.0) - 1)
    monthly, yearly = period_returns(daily, "M"), period_returns(daily, "Y")
    episode = drawdown_episode(nav, drawdown)
    # Qlib product mode uses log volatility. Only consume its geometric annual return.
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        risk = risk_analysis(returns, N=ANNUAL_DAYS, freq=None, mode="product")
    annual = float(risk.at["annualized_return", "risk"])
    if not math.isfinite(annual):
        annual = None
    volatility = sharpe = calmar = None
    if len(returns) >= 2:
        std = float(returns.std(ddof=1))
        volatility = std * math.sqrt(ANNUAL_DAYS) if std > 1e-14 else 0.0
        if volatility:
            sharpe = float(returns.mean()) * ANNUAL_DAYS / volatility
    if episode["max_drawdown"] < 0 and annual is not None:
        calmar = annual / abs(episode["max_drawdown"])
    wins = int((monthly.net_return > 0).sum())
    stats = dict(
        net_return=float(nav.iloc[-1] - 1),
        benchmark_return=float(daily.benchmark_nav.iloc[-1] - 1),
        excess_return=float(nav.iloc[-1] - daily.benchmark_nav.iloc[-1]),
        annualized_return=annual, annualized_volatility=volatility,
        sharpe_ratio=sharpe, calmar_ratio=calmar, **episode,
        monthly_win_rate=wins / len(monthly), winning_months=wins, months=len(monthly),
        average_daily_turnover=float(daily.turnover.mean()), total_turnover_rate=float(daily.turnover.sum()),
        annualization_days=ANNUAL_DAYS, risk_free_rate=RISK_FREE_RATE,
    )
    return stats, monthly, yearly
