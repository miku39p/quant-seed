"""按区间涨幅与放量程度的组合打分选股。"""

from ._base import EqualWeightStrategy, rowwise


class Strategy(EqualWeightStrategy):
    parameters = {
        "lookback": {"type": "integer", "minimum": 1},
        "short_window": {"type": "integer", "minimum": 1},
    }

    @staticmethod
    def history(args):
        if args.short_window > args.lookback:
            raise ValueError("short_window 不能大于 lookback")
        return args.lookback

    @staticmethod
    def fields(args):
        return {
            "previous": f"Ref($close, {args.lookback})",
            "short_volume": f"Mean($volume, {args.short_window})",
            "long_volume": f"Mean($volume, {args.lookback})",
            "observations": f"Count($volume, {args.lookback})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        import numpy as np

        valid = ((sample.observations == args.lookback) & np.isfinite(sample.previous) & (sample.previous > 0)
                 & np.isfinite(sample.short_volume) & np.isfinite(sample.long_volume) & (sample.long_volume > 0))
        momentum = sample.close / sample.previous.where(valid) - 1
        volume_ratio = sample.short_volume / sample.long_volume.where(valid)
        # 上涨且放量得高分；缩量上涨按缩量比例折减，缩量下跌不会因此变得更差。
        return momentum * np.where(momentum > 0, volume_ratio, 1)

    @staticmethod
    def description(args):
        return (f"按过去 {args.lookback} 个交易日涨幅结合近 {args.short_window} 日"
                f"相对 {args.lookback} 日的量比从高到低")
