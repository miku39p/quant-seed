"""Daily Qlib backtest with a fresh exchange, strategy and account for each case."""

import warnings
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd
from qlib.contrib.evaluate import backtest_daily
from qlib.config import C
from qlib.data import D

from .allocation import allocate, allocation_history
from .config import BENCHMARKS, benchmark_code
from .exchange import OpenExchange, QuoteCache
from .portfolio import OrderedPosition, PortfolioStrategy, rank_portfolio
from .provenance import case_digest
from .qlib_ops import initialize
from .risk import load_benchmark_ma, signal_risk_fields, signal_risk_history
from .strategies._expressions import validate_expressions


class SignalCache:
    """Reuse complete panels only within one immutable period and rebalance grid."""

    def __init__(self, max_bytes=32 * 2**20):
        self.max_bytes = max_bytes
        self.grid = None
        self.panels = {}
        self.size = 0

    def lookup(self, grid, fields):
        if grid != self.grid:
            self.grid = grid
            self.panels.clear()
            self.size = 0
        exact = self.panels.get(frozenset(fields))
        if exact is not None:
            return exact[fields].copy()
        # Combine prior strategies only if their entire field sets were requested.
        # An extra expression can extend Qlib's index on sparse histories.
        columns = {}
        index = None
        for names, panel in self.panels.items():
            if not names.issubset(fields):
                continue
            if index is not None and not index.equals(panel.index):
                continue
            index = panel.index
            columns.update(panel.items())
            if len(columns) == len(fields):
                return pd.DataFrame({name: columns[name] for name in fields}, index=index)
        return None

    def store(self, samples):
        size = int(samples.memory_usage(deep=True).sum())
        if size > self.max_bytes:
            return
        if self.size + size > self.max_bytes:
            self.panels.clear()
            self.size = 0
        self.panels[frozenset(samples.columns)] = samples.copy()
        self.size += size


@dataclass(frozen=True)
class Period:
    days: pd.DatetimeIndex
    previous: pd.Timestamp
    history: int
    benchmark: pd.Series
    signals: SignalCache | None = field(default=None, compare=False, repr=False)
    quotes: QuoteCache | None = field(default=None, compare=False, repr=False)

    def with_cache(self):
        """Opt in for a sequence of accounts on this snapshot and window only."""
        return replace(self, signals=SignalCache(), quotes=QuoteCache())


def prepare_period(args, *, calendar_provider="LocalCalendarProvider"):
    if not (args.data / "calendars/day.txt").is_file():
        raise ValueError(f"{args.data} 缺少 calendars/day.txt")
    initialize(provider_uri=str(args.data.resolve()),
              calendar_provider=calendar_provider)
    calendar = pd.DatetimeIndex(D.calendar(freq="day"))
    if not calendar.is_monotonic_increasing or calendar.has_duplicates or calendar.hasnans:
        raise ValueError("交易日历必须严格递增且无缺失")
    if calendar.empty or args.start < calendar[0].date() or args.end > calendar[-1].date():
        raise ValueError("回测区间超出本地日历")
    days = calendar[(calendar >= pd.Timestamp(args.start)) & (calendar <= pd.Timestamp(args.end))]
    if days.empty:
        raise ValueError("回测区间无交易日")
    first = calendar.get_loc(days[0])
    if first < 1:
        raise ValueError("缺少首个信号日")
    previous = calendar[first - 1]
    code = benchmark_code(args.benchmark)
    quotes = D.features([code], ["$close"], previous, days[-1], freq="day")
    if quotes.empty:
        raise ValueError(f"基准 {BENCHMARKS[code]} 在所选区间没有行情")
    prices = quotes["$close"].droplevel("instrument").reindex(days.insert(0, previous))
    missing = prices.index[~np.isfinite(prices) | (prices <= 0)]
    if len(missing):
        raise ValueError(f"基准 {BENCHMARKS[code]} 在 {missing[0].date()} 等 {len(missing)} 个交易日缺少有效收盘价")
    return Period(days, previous, first - 1, prices.astype(float).pct_change().iloc[1:])


def load_signal_samples(case, signals, extra_fields=(), *, cache=None):
    """Load only the historical constituents and signal days requested."""
    # The factor converts the adjusted signal close into a share count.
    fields = ["$close", "$factor", *signal_risk_fields(getattr(case, "signal_risk", None)), *extra_fields]
    for signal in case.signals:
        fields.extend(signal.model.fields(signal.args).values())
    fields = list(dict.fromkeys(fields))
    validate_expressions(fields)
    members = D.list_instruments(D.instruments(case.universe), signals[0], signals[-1])
    if not members:
        raise ValueError(f"{case.universe} 在 {signals[0].date()} 起的区间内无历史成分")
    if cache is not None:
        cached = cache.lookup((str(C.dpm.provider_uri), case.universe, tuple(signals)), fields)
        if cached is not None:
            return members, cached
    chunks = []
    codes = sorted(members)
    for offset in range(0, len(codes), 500):
        spans = {code: members[code] for code in codes[offset:offset + 500]}
        data = D.features(spans, fields, signals[0], signals[-1], freq="day")
        chunks.append(data.loc[data.index.get_level_values("datetime").isin(signals)])
    samples = pd.concat(chunks)
    samples = samples.loc[~samples.index.duplicated()].swaplevel().sort_index()
    if cache is not None:
        cache.store(samples)
    return members, samples


def load_inputs(case, signals, interval, extra_fields=(), *, cache=None):
    """Load ranking inputs once, extending the grid backwards for dynamic allocation."""
    if not getattr(case, "allocation", None):
        return *load_signal_samples(case, signals, extra_fields, cache=cache), None
    calendar = pd.DatetimeIndex(D.calendar(freq="day"))
    first = calendar.get_loc(signals[0])
    warmup = max(signal_risk_history(case.signal_risk), *(s.history for s in case.signals))
    periods = (case.allocation["window"] + interval) // interval
    prior = [i for i in range(first - periods * interval, first, interval) if i >= warmup]
    grid = calendar[prior].append(pd.DatetimeIndex(signals))
    members, samples = load_signal_samples(case, grid, extra_fields, cache=cache)
    history = allocation_history(case, calendar, grid, samples, first, interval)
    return members, samples, history


def make_plan(case, period, *, plan_dates_out=None, signal_risk_out=None, allocations_out=None):
    """Load signal-day samples in bounded batches, retaining historical membership."""
    trade_dates = period.days[::case.interval]
    signals = period.days.insert(0, period.previous)[:-1:case.interval]
    required_history = max([*(s.history for s in case.signals), signal_risk_history(getattr(case, "signal_risk", None))])
    if required_history > period.history:
        raise ValueError(f"{period.previous.date()} 之前没有足够的历史交易日预热")
    members, samples, history = load_inputs(case, signals, case.interval, cache=period.signals)
    bm_ma = load_benchmark_ma(getattr(case, "signal_risk", None), signals)
    plan, contributions, coverage = {}, [], []
    for signal_date, trade_date in zip(signals, trade_dates, strict=True):
        if signal_date not in samples.index:
            raise ValueError(f"{case.universe} 在 {signal_date.date()} 缺少成分行情")
        sample = samples.loc[signal_date]
        members_today = {code for code, spans in members.items()
                         if any(start <= signal_date <= end for start, end in spans)}
        if not members_today.issuperset(sample.index):
            raise ValueError(f"{signal_date.date()} 行情包含股票池之外的证券")
        valid_close = np.isfinite(sample["$close"]) & (sample["$close"] > 0)
        missing = sorted(members_today.difference(sample.index[valid_close]))
        coverage.append(dict(signal_date=signal_date, trade_date=trade_date, members=len(members_today),
                             valid_close=int(valid_close.sum()), missing_close=len(missing),
                             missing_codes=" ".join(missing)))
        current = case
        if history is not None:
            current, event = allocate(case, history.loc[:signal_date])
            event.update(signal_date=str(signal_date.date()), trade_date=str(trade_date.date()),
                         exposure=case.exposure * bm_ma.get(signal_date, {}).get("exposure_scale", 1.0))
            coverage[-1]["allocation_sha256"] = event["sample_sha256"]
            if allocations_out is not None:
                allocations_out.append(event)
        rows, parts = rank_portfolio(
            current, sample, signal_date, trade_date,
            benchmark_ma_info=bm_ma.get(signal_date),
            risk_out=signal_risk_out,
        )
        if not signal_date < trade_date or any(row["instrument"] not in members_today for row in rows):
            raise ValueError("信号日期或入选股票不符合历史成分约束")
        plan[trade_date] = rows
        if plan_dates_out is not None:
            plan_dates_out[trade_date] = signal_date
        contributions.extend(parts)
    return plan, contributions, pd.DataFrame(coverage), samples


def simulate(args, case, period, progress=None):
    if not (args.data / "instruments" / f"{case.universe}.txt").is_file():
        raise ValueError(f"股票池缺失，找不到 instruments/{case.universe}.txt")
    plan_dates = {}
    signal_risk_events = []
    allocations = []
    plan, contributions, coverage, samples = make_plan(
        case, period, plan_dates_out=plan_dates, signal_risk_out=signal_risk_events, allocations_out=allocations
    )
    # 所有曾经入选的证券都保留完整成交行情，包括调出股票池后的持仓。
    codes = sorted({row["instrument"] for rows in plan.values() for row in rows})
    if not codes:
        # Full-cash plan (e.g. benchmark MA timing held cash throughout): load benchmark so Exchange initializes.
        codes = [benchmark_code(args.benchmark)]
    days = period.days
    strategy = PortfolioStrategy(
        plan, progress,
        plan_dates=plan_dates,
        account_risk=getattr(case, "account_risk", None),
        initial_cash=args.cash,
        last_close_date=period.previous,
    )
    strategy.allocations = allocations
    strategy.signal_risk_events = signal_risk_events
    exchange = OpenExchange(
        start_time=days[0], end_time=days[-1], codes=codes,
        quote_cache=period.quotes,
        open_cost=args.open_cost, close_cost=args.close_cost, min_cost=args.min_cost,
        slippage_bps=args.slippage_bps, min_slippage_ticks=args.min_slippage_ticks,
        max_participation=args.max_participation,
    )
    inputs_hash = case_digest(period, samples, coverage, exchange.quote_df)
    del samples
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Mean of empty slice", RuntimeWarning,
                                module=r"qlib\.utils\.index_data")
        daily, positions = backtest_daily(
            days[0], days[-1], strategy=strategy, account=args.cash,
            pos_type=OrderedPosition,
            benchmark=period.benchmark.copy(), exchange_kwargs={"exchange": exchange},
        )
    if not daily.index.equals(days) or not np.isfinite(daily.to_numpy()).all():
        raise ValueError("账户报告有缺失的交易日或非有限数值")
    if not np.allclose(daily.bench, period.benchmark, rtol=0, atol=1e-12):
        raise ValueError("账户报告的基准收益与公共基准不一致")
    return inputs_hash, daily, positions, strategy, contributions, coverage
