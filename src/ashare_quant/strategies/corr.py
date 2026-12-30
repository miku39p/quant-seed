"""Rank by the rolling correlation between close and log volume."""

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
            "corr": f"Corr($close, Log($volume+1), {n})",
            "observations": f"Count($close, {n})",
            "volume_observations": f"Count($volume, {n})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        valid = ((sample.observations == args.lookback) & (sample.volume_observations == args.lookback)
                 & np.isfinite(sample["corr"]))
        return sample["corr"].where(valid)

    @staticmethod
    def description(args):
        return f"按过去 {args.lookback} 日收盘价与成交量对数的相关系数从高到低"
