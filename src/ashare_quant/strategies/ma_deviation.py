"""Rank by the closing price relative to its moving average."""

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
            "average": f"Mean($close, {n})",
            "observations": f"Count($close, {n})",
            "minimum_close": f"Min($close, {n})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        valid = ((sample.observations == args.lookback) & (sample.minimum_close > 0)
                 & np.isfinite(sample.average) & (sample.average > 0))
        return sample.close / sample.average.where(valid) - 1

    @staticmethod
    def description(args):
        return f"按收盘价相对 {args.lookback} 日均线的偏离从高到低"
