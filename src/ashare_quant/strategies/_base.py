"""共用的等权选股规则，输入为单个信号日的候选证券。"""


class InsufficientCandidates(ValueError):
    """Not enough eligible instruments to form this selection."""


class EqualWeightStrategy:
    """子类提供行情字段和逐股分数。分数越高，买入优先级越高。"""

    parameters = {"lookback": {"type": "integer", "minimum": 1}}

    @staticmethod
    def history(args):
        return args.lookback

    @staticmethod
    def fields(args):
        return {}

    @classmethod
    def rank_targets(cls, sample, args, *, scores_out=None):
        import numpy as np

        valid = sample.loc[np.isfinite(sample.close) & (sample.close > 0)]
        scores = cls.score(valid, args).reindex(valid.index)
        ranked = valid.assign(score=scores).loc[np.isfinite(scores)]
        if len(ranked) < args.count:
            raise InsufficientCandidates(f"有效成分仅 {len(ranked)} 只，不足以选出 {args.count} 只")
        if scores_out is not None:
            scores_out.append(ranked["score"].astype(float))
        # 先按代码排序，让并列的排序结果可复现。
        return ranked.sort_index().nlargest(args.count, "score")
