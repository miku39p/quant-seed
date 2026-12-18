"""Forward return label generation, strictly isolated from factor and strategy inputs."""

from dataclasses import dataclass

import numpy as np

from ..quality import quotes

DEFAULT_HORIZONS = (1, 5, 10, 20)
MAX_HORIZON = 60
MAX_HORIZON_COUNT = 8
ENTRY_RULE = "T 日收盘出因子，T+1 开盘买入，持有 N 个交易日于 T+1+N 开盘卖出（复权开盘价）"


@dataclass(frozen=True)
class ForwardLabels:
    horizons: tuple[int, ...]
    signal_dates: tuple[str, ...]
    returns: dict[int, np.ndarray]
    entry_rule: str = ENTRY_RULE


def parse_horizons(value=None):
    """Parse and validate holding horizons (trading days)."""
    if value is None:
        return DEFAULT_HORIZONS
    if isinstance(value, str):
        parts = [item.strip() for item in value.split(",") if item.strip()]
        if not parts:
            raise ValueError("持有期不能为空")
        raw = []
        for item in parts:
            if not item.isdigit():
                raise ValueError(f"持有期必须为 1 到 {MAX_HORIZON} 的整数，收到 {item!r}")
            raw.append(int(item))
    elif isinstance(value, (list, tuple)):
        if not value:
            raise ValueError("持有期不能为空")
        raw = []
        for item in value:
            if type(item) is not int:
                raise ValueError(f"持有期必须为 1 到 {MAX_HORIZON} 的整数")
            raw.append(item)
    else:
        raise ValueError("持有期格式无效")
    horizons = tuple(sorted(set(raw)))
    if len(horizons) > MAX_HORIZON_COUNT:
        raise ValueError(f"单次最多同时检验 {MAX_HORIZON_COUNT} 个持有期")
    if any(h < 1 or h > MAX_HORIZON for h in horizons):
        raise ValueError(f"持有期必须在 1 到 {MAX_HORIZON} 个交易日之间")
    return horizons


def forward_returns(data, days, codes, signal_left, signal_right, horizons=DEFAULT_HORIZONS):
    """Compute open-to-open forward returns aligned with Quant Seed's T+1 open execution.

    For signal date at calendar index t in [signal_left, signal_right):
      entry = $open[t + 1]
      exit  = $open[t + 1 + N]
      ret   = exit / entry - 1

    Qlib stores adjusted prices in $open, so exit / entry - 1 reflects total return
    across splits and dividends. Invalid, zero, negative, or missing opens yield NaN.
    """
    horizons = parse_horizons(horizons)
    if signal_left < 0 or signal_right <= signal_left or signal_right > len(days):
        raise ValueError("信号区间超出本地交易日历")
    t_count = signal_right - signal_left
    s_count = len(codes)
    max_h = max(horizons)
    entry_left = signal_left + 1
    exit_right = min(len(days), signal_right + max_h + 1)

    if entry_left >= exit_right or s_count == 0:
        empty = {h: np.full((t_count, s_count), np.nan, dtype=np.float64) for h in horizons}
        return ForwardLabels(horizons=horizons, signal_dates=tuple(days[signal_left:signal_right]), returns=empty)

    open_len = exit_right - entry_left
    opens = np.full((open_len, s_count), np.nan, dtype=np.float64)
    for col, code in enumerate(codes):
        opens[:, col] = quotes(data, code, "open", entry_left, exit_right, len(days))

    valid_open = np.isfinite(opens) & (opens > 0)
    clean_opens = np.where(valid_open, opens, np.nan)

    returns = {}
    for h in horizons:
        mat = np.full((t_count, s_count), np.nan, dtype=np.float64)
        usable = min(t_count, max(0, open_len - h))
        if usable > 0:
            entry = clean_opens[:usable, :]
            exit_px = clean_opens[h:h + usable, :]
            both = np.isfinite(entry) & np.isfinite(exit_px)
            with np.errstate(divide="ignore", invalid="ignore"):
                ratio = np.where(both, exit_px / entry - 1.0, np.nan)
            mat[:usable, :] = np.where(np.isfinite(ratio), ratio, np.nan)
        returns[h] = mat

    return ForwardLabels(
        horizons=horizons,
        signal_dates=tuple(days[signal_left:signal_right]),
        returns=returns,
    )
