"""Long-only allocation using trailing open-to-open returns of historical selections."""

import hashlib
from dataclasses import replace

import numpy as np
import pandas as pd

from .config import ANNUAL_DAYS


def _minimum_variance(cov):
    """Projected gradient on the simplex with a ridge of 10% of mean variance."""
    n = len(cov)
    matrix = cov / (np.trace(cov) / n) + 0.1 * np.eye(n)
    step = 1 / np.linalg.eigvalsh(matrix)[-1]
    weights = np.full(n, 1 / n)
    ranks = np.arange(1, n + 1)
    for _ in range(2500):
        trial = weights - step * (matrix @ weights)
        shift = np.max((np.cumsum(np.sort(trial)[::-1]) - 1) / ranks)
        updated = np.maximum(trial - shift, 0)
        if np.max(np.abs(updated - weights)) < 1e-10:
            return updated / updated.sum()
        weights = updated
    return None


def allocate(case, history):
    """Use complete observations across all strategies, with an explicit fallback."""
    settings = case.allocation
    window = settings["window"]
    sample = history.tail(window)
    valid = sample.replace([np.inf, -np.inf], np.nan).dropna()
    base = np.array([s.weight for s in case.signals], dtype=float)
    event = dict(weights=base.tolist(), observations=len(valid),
                 start=str(valid.index[0].date()) if len(valid) else None,
                 end=str(valid.index[-1].date()) if len(valid) else None,
                 volatility=None, correlation=None, fallback=None,
                 sample_sha256=hashlib.sha256(pd.util.hash_pandas_object(sample, index=True)
                                              .to_numpy(dtype="<u8").tobytes()).hexdigest())
    if len(valid) * 5 < window * 4:
        event["fallback"] = "共同有效收益不足窗口的 80%"
        return case, event
    cov = np.cov(valid.to_numpy(), rowvar=False)
    vol = np.sqrt(np.diag(cov))
    event["volatility"] = (vol * np.sqrt(ANNUAL_DAYS)).tolist()
    if (vol < 1e-10).any():
        event["fallback"] = "策略波动率接近零"
        return case, event
    event["correlation"] = np.clip(cov / np.outer(vol, vol), -1, 1).tolist()
    if settings["method"] == "inverse_volatility":
        target = 1 / vol
        target /= target.sum()
    else:
        target = _minimum_variance(cov)
        if target is None:
            event["fallback"] = "最小方差求解未收敛"
            return case, event
    strength = settings["strength"] / 100
    weights = (1 - strength) * base + strength * target
    event["weights"] = (weights / weights.sum()).tolist()
    signals = tuple(replace(s, weight=w) for s, w in zip(case.signals, event["weights"], strict=True))
    return replace(case, signals=signals), event


def _basket_returns(picks, calendar, start, end, count):
    """At signal t the first observable daily return runs from open t+1 to open t+2."""
    from qlib.data import D

    returns = pd.DataFrame(index=calendar[start:end + 1], columns=range(count), dtype=float)
    # Bound the price panel even for long daily rebalancing experiments.
    for left in range(start, end + 1, 252):
        right = min(end, left + 251)
        active = [(max(left, a), min(right, b), groups) for a, b, groups in picks
                  if a <= right and b >= left]
        codes = sorted({code for _, _, groups in active for group in groups for code in group})
        if not codes:
            continue
        days = calendar[left - 1:right + 1]
        quotes = D.features(codes, ["$open"], days[0], days[-1], freq="day")
        if quotes.empty:
            continue
        prices = quotes["$open"].unstack("instrument").reindex(index=days, columns=codes).astype(float)
        changes = prices.where(np.isfinite(prices) & (prices > 0)).pct_change(fill_method=None)
        for a, b, groups in active:
            span = slice(calendar[a], calendar[b])
            for i, group in enumerate(groups):
                returns.loc[span, i] = changes.loc[span, group].mean(axis=1, skipna=False)
    return returns


def allocation_history(case, calendar, signals, samples, first, interval):
    """Reconstruct prior rankings on the same rebalance grid, including before a run."""
    from .portfolio import rank_portfolio
    from .strategies._base import InsufficientCandidates

    last = calendar.get_loc(signals[-1])
    start = max(1, first - case.allocation["window"] + 1)
    picks = []
    for day in signals:
        i = calendar.get_loc(day)
        # The preceding basket earns the overnight return up to the next execution open.
        if i + 2 > last or i + interval + 1 < start or day not in samples.index:
            continue
        try:
            _, parts = rank_portfolio(case, samples.loc[day], day, calendar[i + 1])
        except InsufficientCandidates:
            continue
        groups = [[] for _ in case.signals]
        for row in parts:
            groups[row["strategy_index"]].append(row["instrument"])
        picks.append((i + 2, i + interval + 1, groups))
    return _basket_returns(picks, calendar, start, last, len(case.signals))
