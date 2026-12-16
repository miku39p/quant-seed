"""按回看期内涨幅从高到低选股。"""

import numpy as np

from ._base import EqualWeightStrategy


class Strategy(EqualWeightStrategy):
    title = "动量"

    @staticmethod
    def fields(args):
        return {"previous": f"Ref($close, {args.lookback})"}

    @staticmethod
    def score(sample, args):
        valid = np.isfinite(sample.previous) & (sample.previous > 0)
        return sample.close / sample.previous.where(valid) - 1

    @staticmethod
    def description(args):
        return f"按过去 {args.lookback} 个交易日涨幅从高到低"
