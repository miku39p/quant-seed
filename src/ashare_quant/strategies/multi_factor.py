"""对动量、低波动和均线偏离做截面排名标准化后等权合成。"""

from ._base import EqualWeightStrategy


class Strategy(EqualWeightStrategy):
    parameters = {"lookback": {"type": "integer", "minimum": 2}}

    @staticmethod
    def fields(args):
        n = args.lookback
        return {
            "previous": f"Ref($close, {n})",
            "volatility": f"Std($close / Ref($close, 1) - 1, {n})",
            "return_count": f"Count($close / Ref($close, 1) - 1, {n})",
            "average": f"Mean($close, {n})",
            "observations": f"Count($close, {n})",
        }

    @staticmethod
    def score(sample, args):
        import numpy as np

        n = args.lookback
        valid = ((sample.observations == n) & (sample.return_count == n)
                 & np.isfinite(sample.previous) & (sample.previous > 0)
                 & np.isfinite(sample.volatility) & np.isfinite(sample.average) & (sample.average > 0))
        parts = {
            "momentum": sample.close / sample.previous.where(valid) - 1,
            "low_volatility": -sample.volatility.where(valid),
            "ma_deviation": sample.close / sample.average.where(valid) - 1,
        }
        # 三个信号都有效的证券才参与，排名百分位落在 (0, 1]，并列取平均排名。
        common = valid.copy()
        for values in parts.values():
            common &= np.isfinite(values)
        if common.sum() < 2:
            return sample.close * np.nan
        ranked = [parts[k][common].rank(method="average", pct=True) for k in parts]
        return sum(ranked) / len(ranked)

    @staticmethod
    def description(args):
        return f"按 {args.lookback} 日动量、低波动与均线偏离的截面排名百分位等权合成从高到低"
