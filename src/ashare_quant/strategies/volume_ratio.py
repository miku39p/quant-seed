"""Rank by recent trading volume relative to its longer average."""

from ._base import EqualWeightStrategy, rowwise

SHORT_WINDOW = 5


class Strategy(EqualWeightStrategy):
    parameters = {"lookback": {"type": "integer", "minimum": SHORT_WINDOW + 1, "maximum": 250}}

    @staticmethod
    def history(args):
        return args.lookback - 1

    @staticmethod
    def fields(args):
        n = args.lookback
        return {
            "short_volume": f"Mean($volume, {SHORT_WINDOW})",
            "long_volume": f"Mean($volume, {n})",
            "observations": f"Count($volume, {n})",
            "minimum_volume": f"Min($volume, {n})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        valid = ((sample.observations == args.lookback) & (sample.minimum_volume > 0)
                 & np.isfinite(sample.short_volume) & np.isfinite(sample.long_volume) & (sample.long_volume > 0))
        return sample.short_volume / sample.long_volume.where(valid)

    @staticmethod
    def description(args):
        return f"按近 {SHORT_WINDOW} 日均量与 {args.lookback} 日均量之比从高到低"
