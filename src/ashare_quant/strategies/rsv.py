"""Rank by the close position inside the recent high-low range."""

from ._base import EqualWeightStrategy, rowwise


class Strategy(EqualWeightStrategy):
    parameters = {"lookback": {"type": "integer", "minimum": 2, "maximum": 250}}

    @staticmethod
    def history(args):
        return args.lookback - 1

    @staticmethod
    def fields(args):
        n = args.lookback
        return {
            "low_min": f"Min($low, {n})",
            "high_max": f"Max($high, {n})",
            "observations": f"Count($low, {n})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        span = sample.high_max - sample.low_min
        valid = ((sample.observations == args.lookback) & (sample.low_min > 0)
                 & np.isfinite(sample.low_min) & np.isfinite(sample.high_max) & (span > 0))
        return ((sample.close - sample.low_min) / span.where(valid)).where(valid)

    @staticmethod
    def description(args):
        return f"按收盘价在过去 {args.lookback} 日高低区间中的位置从高到低"
