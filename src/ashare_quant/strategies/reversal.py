"""按回看期内涨幅从低到高选股。"""

from .momentum import Strategy as Momentum


class Strategy(Momentum):
    title = "反转"

    @staticmethod
    def score(sample, args):
        return -Momentum.score(sample, args)

    @staticmethod
    def description(args):
        return f"按过去 {args.lookback} 个交易日涨幅从低到高"
