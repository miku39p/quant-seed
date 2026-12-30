"""Rank by the same-day candle body relative to the open."""

from ._base import EqualWeightStrategy, rowwise


class Strategy(EqualWeightStrategy):
    parameters = {}

    @staticmethod
    def history(args):
        return 1

    @staticmethod
    def fields(args):
        return {"open": "$open"}

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        valid = np.isfinite(sample.open) & (sample.open > 0) & np.isfinite(sample.close)
        return ((sample.close - sample.open) / sample.open.where(valid)).where(valid)

    @staticmethod
    def description(args):
        return "按当日收盘价相对开盘价的涨跌幅从高到低"
