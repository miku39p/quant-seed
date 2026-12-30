"""按回看期内日收益率波动率从低到高选股。"""

from ._base import EqualWeightStrategy, rowwise


class Strategy(EqualWeightStrategy):
    parameters = {"lookback": {"type": "integer", "minimum": 2}}

    @staticmethod
    def fields(args):
        return {
            "volatility": f"Std($close / Ref($close, 1) - 1, {args.lookback})",
            "observations": f"Count($close / Ref($close, 1) - 1, {args.lookback})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        # 只使用回看窗口内日收益齐全的证券，停牌或缺行情的证券不参与排名。
        valid = (sample.observations == args.lookback) & np.isfinite(sample.volatility)
        return -sample.volatility.where(valid)

    @staticmethod
    def description(args):
        return f"按过去 {args.lookback} 个交易日日收益率波动率从低到高"
