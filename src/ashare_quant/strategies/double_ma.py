"""按短期均线相对长期均线的强度排名。"""

from ._base import EqualWeightStrategy, rowwise


class Strategy(EqualWeightStrategy):
    parameters = {
        "fast": {"type": "integer", "minimum": 1},
        "slow": {"type": "integer", "minimum": 2},
    }

    @staticmethod
    def history(args):
        if not 1 <= args.fast < args.slow:
            raise ValueError("fast 必须小于 slow")
        return args.slow - 1  # 信号日也在窗口内

    @staticmethod
    def fields(args):
        return {
            "fast": f"Mean($close, {args.fast})",
            "slow": f"Mean($close, {args.slow})",
            "observations": f"Count($close, {args.slow})",
        }

    @staticmethod
    @rowwise
    def score(sample, args):
        # Qlib Mean 允许不完整窗口，只使用长窗口内收盘价齐全的证券。
        valid = (sample.observations == args.slow) & (sample.fast > 0) & (sample.slow > 0)
        return (sample.fast / sample.slow.where(valid)) - 1

    @staticmethod
    def description(args):
        return f"按 {args.fast} 日均线与 {args.slow} 日均线之比从高到低"
