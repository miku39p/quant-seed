"""Rank by the recent close slope scaled by the current close."""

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
            "slope": f"Slope($close, {n})",
            "observations": f"Count($close, {n})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        valid = ((sample.observations == args.lookback) & np.isfinite(sample.slope)
                 & np.isfinite(sample.close) & (sample.close > 0))
        return (sample.slope / sample.close.where(valid)).where(valid)

    @staticmethod
    def description(args):
        return f"按过去 {args.lookback} 日收盘价线性斜率相对当日收盘价从高到低"
