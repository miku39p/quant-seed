"""Export Qlib account snapshots and a self-contained HTML report."""

import json
import numpy as np
import pandas as pd

from .metrics import performance
from .report_view import REASONS, render_case, render_comparison
from .risk import summarize_risk


ORDER_COLUMNS = [
    "signal_date", "trade_date", "instrument", "side", "status", "requested_shares",
    "filled_shares", "value", "cost", "reason", "factor", "reference_cny", "limit_pct",
    "minimum", "step", "cash_before", "previous_amount_cny", "capacity_cny", "price_cny",
    "cash_after", "slippage_cost",
]


def account_history(daily, orders, initial, actions=None):
    daily = daily.copy()
    flow = orders.value.where(orders.side == "SELL", -orders.value) - orders.cost
    # Inferred dividends and cash in lieu arrive at the open, before that day's orders.
    ledger = pd.DataFrame(dict(date=orders.trade_date, kind=1, flow=flow, row=range(len(orders))))
    if actions is not None and len(actions):
        ledger = pd.concat([pd.DataFrame(dict(date=actions.date, kind=0, flow=actions.cash, row=-1)),
                            ledger], ignore_index=True)
    ledger = ledger.sort_values(["date", "kind", "row"], kind="stable", ignore_index=True)
    ledger["after"] = initial + ledger.flow.cumsum()
    ledger["before"] = ledger.after.shift(fill_value=initial)
    trades = ledger[ledger.kind == 1].sort_values("row")
    if not (np.allclose(orders.cash_before, trades.before.to_numpy(), rtol=0, atol=0.01)
            and np.allclose(orders.cash_after, trades.after.to_numpy(), rtol=0, atol=0.01)):
        raise ValueError("逐笔可用余额与成交流水不符")
    cash = ledger.groupby("date").flow.sum().reindex(daily.index, fill_value=0).cumsum() + initial
    if not np.allclose(cash, daily.cash, atol=0.01, rtol=0) or daily.cash.min() < -0.01:
        raise ValueError("账户余额为负或与成交流水不符")
    if not np.allclose(daily.cash + daily.value, daily.account, atol=0.01, rtol=0):
        raise ValueError("持仓市值与现金之和不等于账户总值")
    daily["nav"] = daily.account / initial
    daily["benchmark_nav"] = (1 + daily.bench).cumprod()
    return daily


def signal_summary(case):
    parts = []
    for s in case.signals:
        from .research.lab import display_signal

        title = display_signal(s.name, s.model.parameters)["title"]
        parts.append(f"{title} {s.weight:.2%}（{s.model.description(s.args)}选 {s.args.count} 只）")
    if getattr(case, "allocation", None):
        a = case.allocation
        method = "波动率倒数" if a["method"] == "inverse_volatility" else "最小方差"
        return f"{method}（{a['window']} 日，动态占比 {a['strength']}%），基础权重 " + "，".join(parts)
    return "，".join(parts)


def share_factors(quotes, frame, date_column):
    keys = pd.MultiIndex.from_frame(frame[["instrument", date_column]])
    factors = quotes["$factor"].reindex(keys).to_numpy(dtype=float)
    return np.where(np.isfinite(factors) & (factors > 0), factors, np.nan)


def trade_details(orders, quotes):
    # Rejected orders may have no order.factor even when a quote is available.
    factors = share_factors(quotes, orders, "trade_date")
    opening = orders.reference_cny.astype(float)
    orders["reference_cny"] = (opening.where(opening > 0) / factors).round(2)
    # The engine trades whole shares, so Qlib amounts are share counts.
    filled = orders.value > 0
    shares = orders.filled_shares.to_numpy(dtype=float)
    if (np.abs(orders.requested_shares - orders.requested_shares.round()) > 1e-9).any() or \
            (np.abs(shares - shares.round()) > 1e-9).any():
        raise ValueError("委托或成交股数不是整数")
    cents = pd.to_numeric(orders.price_cny, errors="coerce")
    if not np.allclose(orders.value[filled], shares[filled] * cents[filled], rtol=0, atol=1e-6):
        raise ValueError("成交金额与成交股数、成交价不一致")
    if not np.allclose(orders.cost * 100, (orders.cost * 100).round(), rtol=0, atol=1e-6):
        raise ValueError("手续费不是整分")


def holding_details(holdings, fills, actions=None):
    """Carry total buy costs per position until it is closed.

    A corporate action changes the share count but not the total cost. Cash in lieu
    and dividends are not deducted from the cost.
    """
    purchases = {(row.trade_date, row.instrument): (row.filled_shares, row.value + row.cost)
                 for row in fills.itertuples() if row.side == "BUY"}
    events = {} if actions is None else {
        (row.date, row.instrument): (row.shares_before, row.shares_after) for row in actions.itertuples()
    }
    previous = {}
    averages = []
    for day, group in holdings.groupby("date", sort=False):
        current = {}
        for row in group.itertuples():
            code = row.instrument
            bought, paid = purchases.get((day, code), (0, 0))
            carried = row.shares - bought
            if code not in previous and not np.isclose(carried, 0):
                raise ValueError(f"{day} {code} 缺少持仓成本记录")
            average = previous.get(code, 0)
            if (day, code) in events:
                before, after = events[day, code]
                average = average * before / after if after else 0.0
            average = (average * carried + paid) / row.shares
            current[code] = average
            averages.append(average)
        previous = current
    shares = holdings.shares.to_numpy(dtype=float)
    if (np.abs(shares - shares.round()) > 1e-9).any():
        raise ValueError("持仓股数不是整数")
    holdings["cost_per_share"] = averages


def save_report(out, key, case, cash, costs, daily, positions, strategy, contributions, coverage):
    # All target quantities can round down to zero. Keep the CSV headers and
    # numeric dtypes so the same reconciliation runs on a cash-only account.
    orders = pd.DataFrame(strategy.orders, columns=ORDER_COLUMNS)
    if orders.empty:
        orders = orders.astype({key: float for key in (
            "value", "cost", "requested_shares", "filled_shares", "cash_before", "cash_after",
            "slippage_cost", "capacity_cny",
        )})
    actions = pd.DataFrame(strategy.actions, columns=[
        "date", "instrument", "factor_before", "factor_after", "ratio", "previous_close_cny",
        "kind", "bonus_multiple", "bonus_per_10", "dividend_per_share", "shares_before",
        "shares_after", "reference_cny", "dividend_cash", "lieu_cash", "cash"])
    quotes = strategy.trade_exchange.quote_df
    trade_details(orders, quotes)
    fills = orders[orders.value > 0]
    if costs["max_participation"] and (fills.capacity_cny.isna().any()
                                       or (fills.value > fills.capacity_cny + 1e-6).any()):
        raise ValueError("成交额缺少上限记录或超过容量限制")
    daily = account_history(daily, orders, cash, actions)
    stats, monthly, yearly = performance(daily)
    holdings = pd.DataFrame([
        dict(date=day, instrument=code, shares=amount, price_cny=pos.get_stock_price(code),
             value=amount * pos.get_stock_price(code), weight=pos.get_stock_weight(code))
        for day, pos in positions.items()
        for code, amount in pos.get_stock_amount_dict().items()
    ], columns=["date", "instrument", "shares", "price_cny", "value", "weight"])
    holdings.sort_values(["date", "value", "instrument"], ascending=[True, False, True], inplace=True)
    holding_details(holdings, fills, actions)
    close = quotes["$close"]
    keys = pd.MultiIndex.from_frame(holdings[["instrument", "date"]])
    holdings["stale"] = close.reindex(keys).isna().to_numpy()
    stale = int(holdings.stale.sum())
    stale_end = int((holdings.stale & (holdings.date == daily.index[-1])).sum())
    market_value = holdings.groupby("date").value.sum().reindex(daily.index, fill_value=0)
    if not np.allclose(market_value.astype(float), daily.value, rtol=0, atol=0.01):
        raise ValueError("每日持仓明细与账户市值不符")
    targets = pd.DataFrame(
        [row for rows in strategy.plan.values() for row in rows],
        columns=["signal_date", "trade_date", "instrument", "ref_close", "ref_factor", "target_weight"],
    )
    risk_events = list(getattr(getattr(strategy, "risk", None), "events", ()))
    signal_risk_events = list(getattr(strategy, "signal_risk_events", ()))
    metrics = dict(
        final_cash=float(daily.cash.iloc[-1]), members_checked=int(coverage.members.sum()),
        description=signal_summary(case),
        signal_risk_summary=summarize_risk(getattr(case, "signal_risk", None)),
        account_risk_summary=summarize_risk(getattr(case, "account_risk", None)),
        risk_events_count=len(risk_events),
        execution_reasons={REASONS[k]: int(n) for k, n in orders.reason.value_counts().items()},
        start=str(daily.index[0].date()), end=str(daily.index[-1].date()),
        trading_days=len(daily), rebalances=len(strategy.plan),
        initial_cash=cash, final_account=daily.account.iloc[-1],
        **stats, fees=float(fills.cost.sum()),
        slippage_cost=float(orders.slippage_cost.sum()), reduced=int((orders.status == "reduced").sum()),
        capacity_limited=int((orders.reason == "capacity").sum()),
        missing_amount=int((orders.reason == "invalid_amount").sum()),
        missing_signal_closes=int(coverage.missing_close.sum()), stale_holding_days=stale,
        stale_end_holdings=stale_end, average_holdings=len(holdings) / len(daily),
        orders=len(orders), fills=len(fills), unfilled=len(orders) - len(fills),
        corporate_actions=len(actions), corporate_action_cash=float(actions.cash.sum()),
    )
    if out is None:
        from .robustness import diagnostics
        metrics["diagnostics"] = diagnostics(daily, holdings, fills, actions)
        return metrics
    summary = json.dumps(metrics, indent=2, allow_nan=False)
    monthly.to_csv(out / "monthly.csv", index_label="month")
    yearly.to_csv(out / "yearly.csv", index_label="year")
    if getattr(case, "allocation", None):
        (out / "allocations.json").write_text(
            json.dumps(strategy.allocations, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    pd.DataFrame(contributions, columns=["signal_date", "trade_date", "instrument", "strategy_index",
                                         "strategy", "rank", "score", "contribution"]).to_csv(
        out / "contributions.csv", index=False)
    for name, frame in dict(coverage=coverage, targets=targets, orders=orders, fills=fills,
                            positions=holdings, actions=actions, equity=daily.reset_index()).items():
        frame.to_csv(out / f"{name}.csv", index=False)
    (out / "risk_events.json").write_text(json.dumps(dict(
        signal_risk=getattr(case, "signal_risk", None),
        account_risk=getattr(case, "account_risk", None),
        signal_risk_events=signal_risk_events,
        account_risk_events=risk_events,
    ), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    (out / "metrics.json").write_text(summary)
    print(summary)
    if costs["export_html"]:
        (out / "report.html").write_text(render_case(out, key, costs, metrics), encoding="utf-8")
    return metrics, daily[["nav", "benchmark_nav", "drawdown"]], yearly, monthly


def save_comparison(root, title, cases, results, export_html, benchmark_code):
    if len(results) < 2 or results.keys() != cases.keys():
        raise ValueError("方案结果不完整")
    curves = {key: result[1] for key, result in results.items()}
    benchmark = next(iter(curves.values())).benchmark_nav
    if any(not frame.benchmark_nav.equals(benchmark) for frame in curves.values()):
        raise ValueError("方案之间的交易日或基准不一致")
    equity = pd.DataFrame({key: frame.nav for key, frame in curves.items()})
    equity[benchmark_code] = benchmark
    equity.to_csv(root / "equity.csv", index_label="date")
    records, periods = [], []
    for key, (m, _, yearly, monthly) in results.items():
        case = cases[key]
        stats = {k: v for k, v in m.items() if k not in ("description", "execution_reasons")}
        annual = {f"net_return_{year}": value for year, value in yearly.net_return.items()}
        records.append(dict(case=key, benchmark=benchmark_code, universe=case.universe, interval=case.interval,
                            exposure=case.exposure, strategies=m["description"],
                            excess_pp=100 * m["excess_return"], **stats, **annual))
        periods.append(monthly.rename_axis("month").reset_index().assign(case=key))
    pd.DataFrame(records).to_csv(root / "comparison.csv", index=False)
    pd.concat(periods).to_csv(root / "monthly.csv", index=False)
    if export_html:
        items = {key: (root / "cases" / key, vars(cases[key]), result[0]) for key, result in results.items()}
        (root / "comparison.html").write_text(render_comparison(title, items, benchmark_code), encoding="utf-8")
