"""Rank by the share of absolute close changes that were gains."""

from ._base import EqualWeightStrategy, rowwise


class Strategy(EqualWeightStrategy):
    parameters = {"lookback": {"type": "integer", "minimum": 2, "maximum": 250}}

    @staticmethod
    def fields(args):
        n = args.lookback
        change = "($close-Ref($close, 1))"
        return {
            "gain": f"Sum(Greater({change}, 0), {n})",
            "abs_change": f"Sum(Abs({change}), {n})",
            "observations": f"Count({change}, {n})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        valid = ((sample.observations == args.lookback) & (sample.abs_change > 0)
                 & np.isfinite(sample.gain) & np.isfinite(sample.abs_change))
        return (sample.gain / sample.abs_change.where(valid)).where(valid)

    @staticmethod
    def description(args):
        return f"按过去 {args.lookback} 日上涨幅度占绝对涨跌幅的比例从高到低"
