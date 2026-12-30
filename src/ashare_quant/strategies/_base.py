"""共用的等权选股规则，输入为单个信号日的候选证券。"""


class InsufficientCandidates(ValueError):
    """Not enough eligible instruments to form this selection."""


def rowwise(score):
    """Opt in only when each output depends exclusively on the same input row."""
    score.rowwise = True
    return score


def rank_scores(sample, args, score, *, scores_out=None):
    """Rank a single signal day, keeping all valid scores in input order for display."""
    import numpy as np

    close = sample.close.to_numpy()
    valid = sample.loc[np.isfinite(close) & (close > 0)]
    scores = score(valid, args)
    if not scores.index.equals(valid.index):
        scores = scores.reindex(valid.index)
    finite = np.isfinite(scores.to_numpy())
    if not finite.all():
        scores = scores.loc[finite]
    if len(scores) < args.count:
        raise InsufficientCandidates(f"有效成分仅 {len(scores)} 只，不足以选出 {args.count} 只")
    if scores_out is not None:
        scores_out.append(scores.rename("score").astype(float))
    # Keep code order for ties, including when every eligible stock is selected.
    if not scores.index.is_monotonic_increasing:
        scores = scores.sort_index()
    picks = scores.sort_values(ascending=False, kind="stable").head(args.count)
    return valid.loc[picks.index].assign(score=picks)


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
        return rank_scores(sample, args, cls.score, scores_out=scores_out)
