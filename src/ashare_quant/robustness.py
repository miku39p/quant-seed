"""Descriptive checks on independent accounts. Never pool overlapping daily samples."""

import math
from statistics import NormalDist, mean, stdev

from .config import ANNUAL_DAYS


def diagnostics(daily, holdings, fills, actions):
    # Realized plus open P&L in actual yuan, including inferred distributions.
    flows = fills.value.where(fills.side == "SELL", -fills.value) - fills.cost
    pnl = flows.groupby(fills.instrument).sum()
    if not actions.empty:
        pnl = pnl.add(actions.groupby("instrument").cash.sum(), fill_value=0)
    if not holdings.empty:
        last = holdings.loc[holdings.date == daily.index[-1]]
        pnl = pnl.add(last.groupby("instrument").value.sum(), fill_value=0)
    winners = pnl[pnl > 0.005].sort_values(ascending=False)
    returns = daily.net_return
    return dict(top_profit=winners.index[0] if len(winners) else None,
                profit_share=float(winners.iloc[0] / winners.sum()) if len(winners) else None,
                skew=float(returns.skew()) if len(returns) >= 3 and returns.std() > 1e-14 else None,
                kurtosis=float(returns.kurt()) + 3 if len(returns) >= 4 and returns.std() > 1e-14 else None)


def deflated_sharpe(metrics):
    """Bailey & López de Prado (2014), eq. 2. Use daily units for both Sharpes."""
    valid = [m for m in metrics if m.get("sharpe_ratio") is not None]
    n = len(valid)
    best = max(valid, key=lambda m: m["sharpe_ratio"], default={})
    if n < 2 or best.get("trading_days", 0) < 30 or any(best.get(k) is None for k in ("skew", "kurtosis")):
        return None
    normal = NormalDist()
    gamma = 0.5772156649
    sigma = stdev(m["sharpe_ratio"] for m in valid) / math.sqrt(ANNUAL_DAYS)
    if sigma < 1e-14:
        return None
    threshold = sigma * ((1 - gamma) * normal.inv_cdf(1 - 1 / n) + gamma * normal.inv_cdf(1 - 1 / (n * math.e)))
    sr = best["sharpe_ratio"] / math.sqrt(ANNUAL_DAYS)
    variance = 1 - best["skew"] * sr + (best["kurtosis"] - 1) * sr ** 2 / 4
    if variance <= 0:
        return None
    return dict(n=n, value=normal.cdf((sr - threshold) * math.sqrt((best["trading_days"] - 1) / variance)))


def summary(config, manifest):
    batch = config["batch"]
    periods = config["periods"]
    windows = periods[:-1] if batch["holdout"] else periods
    baseline = None
    values = []
    columns = [[] for _ in windows]
    for key, state in manifest["cases"].items():
        parts = state["periods"][:len(windows)]
        if all(p["status"] == "success" and "net_return" in p.get("metrics", {}) for p in parts):
            avg = mean(p["metrics"]["net_return"] for p in parts)
            if key == batch.get("baseline"):
                baseline = avg
            if key == batch.get("control"):
                continue
            values.append(avg)
            for col, part in zip(columns, parts):
                col.append(part["metrics"] | part.get("diagnostics", {}))
    fraction = sum(v > 0 for v in values) / len(values) if values else None
    overlap = any(a["actual_start"] <= b["actual_end"] and b["actual_start"] <= a["actual_end"]
                  for i, a in enumerate(windows) for b in windows[:i])
    return dict(count=len(values), profit=fraction, average=mean(values) if values else None,
                worst=min(values, default=None), baseline=baseline,
                overlap=overlap, dsr=[deflated_sharpe(col) for col in columns])
