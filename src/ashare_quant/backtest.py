"""Daily Qlib backtest with a fresh exchange, strategy and account for each case."""

import warnings
from dataclasses import dataclass

import numpy as np
import pandas as pd
import qlib
from qlib.backtest.exchange import Exchange
from qlib.constant import REG_CN
from qlib.contrib.evaluate import backtest_daily
from qlib.data import D

from .portfolio import PortfolioStrategy, rank_portfolio

COSTS = dict(open_cost=0.0005, close_cost=0.0015, min_cost=5.0,
             limit_threshold=0.095, trade_unit=100)
BENCHMARK = "SH000300"


class OpenExchange(Exchange):
    """Avoid the default daily close-to-close limit check for open fills."""

    def _update_limit(self, limit_threshold):
        q = self.quote_df
        previous = q["Ref($close, 1)"]
        gap = q["$open"] / previous - 1
        # 缺开盘价时禁止 Qlib 自动用当日收盘价替代。缺前收的两边都跳过。
        blocked = ~(q["$open"].gt(0) & previous.gt(0) & q["$factor"].gt(0))
        q["limit_buy"] = blocked | (gap >= limit_threshold)
        q["limit_sell"] = blocked | (gap <= -limit_threshold)


@dataclass(frozen=True)
class Period:
    days: pd.DatetimeIndex
    previous: pd.Timestamp
    history: int
    benchmark: pd.Series


def prepare_period(args):
    if not (args.data / "calendars/day.txt").is_file():
        raise ValueError(f"{args.data} 缺少 calendars/day.txt")
    qlib.init(provider_uri=str(args.data.resolve()), region=REG_CN, kernels=1, logging_level=40)
    calendar = pd.DatetimeIndex(D.calendar(freq="day"))
    if calendar.empty or args.start < calendar[0].date() or args.end > calendar[-1].date():
        raise ValueError("回测区间超出本地日历")
    days = calendar[(calendar >= pd.Timestamp(args.start)) & (calendar <= pd.Timestamp(args.end))]
    if days.empty:
        raise ValueError("回测区间无交易日")
    first = calendar.get_loc(days[0])
    if first < 1:
        raise ValueError("缺少首个信号日")
    previous = calendar[first - 1]
    quotes = D.features([BENCHMARK], ["$close"], previous, days[-1], freq="day")
    prices = quotes["$close"].droplevel("instrument").reindex(days.insert(0, previous))
    if not (np.isfinite(prices) & (prices > 0)).all():
        raise ValueError("基准存在缺失或无效收盘价")
    return Period(days, previous, first - 1, prices.astype(float).pct_change().iloc[1:])


def make_plan(case, period):
    """Load signal-day samples in bounded batches, retaining historical membership."""
    trade_dates = period.days[::case.interval]
    signals = period.days.insert(0, period.previous)[:-1:case.interval]
    if max(s.history for s in case.signals) > period.history:
        raise ValueError(f"{period.previous.date()} 之前没有足够的历史交易日预热")
    fields = ["$close"]
    for signal in case.signals:
        fields.extend(signal.model.fields(signal.args).values())
    fields = list(dict.fromkeys(fields))
    members = D.list_instruments(D.instruments(case.universe), signals[0], signals[-1])
    if not members:
        raise ValueError(f"{case.universe} 在 {signals[0].date()} 起的区间内无历史成分")
    chunks = []
    codes = sorted(members)
    for offset in range(0, len(codes), 500):
        spans = {code: members[code] for code in codes[offset:offset + 500]}
        data = D.features(spans, fields, signals[0], signals[-1], freq="day")
        chunks.append(data.loc[data.index.get_level_values("datetime").isin(signals)])
    samples = pd.concat(chunks)
    samples = samples.loc[~samples.index.duplicated()].swaplevel().sort_index()
    plan, contributions = {}, []
    for signal_date, trade_date in zip(signals, trade_dates, strict=True):
        if signal_date not in samples.index:
            raise ValueError(f"{case.universe} 在 {signal_date.date()} 缺少成分行情")
        rows, parts = rank_portfolio(case, samples.loc[signal_date], signal_date, trade_date)
        plan[trade_date] = rows
        contributions.extend(parts)
    return plan, contributions


def simulate(args, case, period):
    if not (args.data / "instruments" / f"{case.universe}.txt").is_file():
        raise ValueError(f"股票池缺失，找不到 instruments/{case.universe}.txt")
    plan, contributions = make_plan(case, period)
    # 所有曾经入选的证券都保留完整成交行情，包括调出股票池后的持仓。
    codes = sorted({row["instrument"] for rows in plan.values() for row in rows})
    days = period.days
    strategy = PortfolioStrategy(plan)
    exchange = OpenExchange(
        start_time=days[0], end_time=days[-1], codes=codes, deal_price="open",
        subscribe_fields=["Ref($close, 1)"], **COSTS,
    )
    if exchange.trade_w_adj_price:
        raise ValueError("有效收盘价对应的复权因子缺失，Qlib 无法执行交易单位取整")
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Mean of empty slice", RuntimeWarning,
                                module=r"qlib\.utils\.index_data")
        daily, positions = backtest_daily(
            days[0], days[-1], strategy=strategy, account=args.cash,
            benchmark=period.benchmark.copy(), exchange_kwargs={"exchange": exchange},
        )
    if not daily.index.equals(days) or not np.isfinite(daily.to_numpy()).all():
        raise ValueError("账户报告有缺失的交易日或非有限数值")
    if not np.allclose(daily.bench, period.benchmark, rtol=0, atol=1e-12):
        raise ValueError("账户报告的基准收益与公共基准不一致")
    return daily, positions, strategy, contributions
