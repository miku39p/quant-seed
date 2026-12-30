"""Rank by the percentile of the current close in the recent close window."""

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
            "rank": f"Rank($close, {n})",
            "observations": f"Count($close, {n})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        valid = (sample.observations == args.lookback) & np.isfinite(sample["rank"])
        return sample["rank"].where(valid)

    @staticmethod
    def description(args):
        return f"按收盘价在过去 {args.lookback} 日中的分位从高到低"
