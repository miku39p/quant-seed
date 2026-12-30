"""Rank by the mean intraday range relative to the previous close."""

from ._base import EqualWeightStrategy, rowwise

DAILY_RANGE = "($high - $low) / Ref($close, 1)"


class Strategy(EqualWeightStrategy):
    parameters = {"lookback": {"type": "integer", "minimum": 1, "maximum": 250}}

    @staticmethod
    def fields(args):
        n = args.lookback
        return {
            "average": f"Mean({DAILY_RANGE}, {n})",
            "observations": f"Count({DAILY_RANGE}, {n})",
            "minimum_range": f"Min($high - $low, {n})",
            "minimum_low": f"Min($low, {n})",
            "minimum_previous": f"Min(Ref($close, 1), {n})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        valid = ((sample.observations == args.lookback) & (sample.minimum_range >= 0)
                 & (sample.minimum_low > 0) & (sample.minimum_previous > 0) & np.isfinite(sample.average))
        return -sample.average.where(valid)

    @staticmethod
    def description(args):
        return f"按过去 {args.lookback} 个交易日平均日内振幅从低到高"
