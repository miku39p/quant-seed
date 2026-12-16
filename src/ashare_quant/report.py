"""Export Qlib account snapshots and a self-contained HTML report."""

import base64
import json
from html import escape
from io import BytesIO

import numpy as np
import pandas as pd
from matplotlib.figure import Figure
from matplotlib.ticker import PercentFormatter

from .config import UNIVERSES
from .exchange import REASONS


def account_history(daily, orders, initial):
    daily = daily.copy()
    flow = orders.value.where(orders.side == "SELL", -orders.value) - orders.cost
    after = initial + flow.cumsum()
    if not (np.allclose(orders.cash_before, after.shift(fill_value=initial), rtol=0, atol=0.01)
            and np.allclose(orders.cash_after, after, rtol=0, atol=0.01)):
        raise ValueError("逐笔可用余额与成交流水不符")
    cash = flow.groupby(orders.trade_date).sum().reindex(daily.index, fill_value=0).cumsum() + initial
    if not np.allclose(cash, daily.cash, atol=0.01, rtol=0) or daily.cash.min() < -0.01:
        raise ValueError("账户余额为负或与成交流水不符")
    if not np.allclose(daily.cash + daily.value, daily.account, atol=0.01, rtol=0):
        raise ValueError("持仓市值与现金之和不等于账户总值")
    daily["nav"] = daily.account / initial
    daily["benchmark_nav"] = (1 + daily.bench).cumprod()
    daily["drawdown"] = daily.nav / daily.nav.cummax().clip(lower=1) - 1
    return daily


def plot(curves):
    fig = Figure(figsize=(7, 4.8), layout="constrained")
    nav, dd = fig.subplots(2, 1, sharex=True, height_ratios=[2.6, 1])
    colors = ["#086858", "#cd612d", "#6753ad", "#0085a8", "#ab3868", "#91802c"]
    for i, (name, daily) in enumerate(curves.items()):
        color = colors[i % len(colors)]
        style = ["-", "--", "-.", ":"][i // len(colors) % 4]
        nav.plot(daily.index, daily.nav, color=color, lw=1.6, ls=style, label=name)
        if len(curves) == 1:
            dd.fill_between(daily.index, daily.drawdown, color="#cf6855", alpha=0.8)
        else:
            dd.plot(daily.index, daily.drawdown, color=color, lw=1.1, ls=style)
    baseline = next(iter(curves.values()))
    nav.plot(baseline.index, baseline.benchmark_nav, color="#556899", lw=1.3, ls="--", label="CSI 300")
    nav.legend(frameon=False, loc="upper left", ncol=2, fontsize=8)
    nav.set_ylabel("NAV")
    dd.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    dd.set_ylabel("Drawdown")
    for ax in (nav, dd):
        ax.spines[:].set_visible(False)
        ax.grid(axis="y", alpha=0.22)
        ax.margins(x=0, y=0.12)
        ax.tick_params(length=0, pad=6, labelsize=8)
        if len(baseline) == 1:
            ax.set_xlim(baseline.index[0] - pd.Timedelta(days=1), baseline.index[0] + pd.Timedelta(days=1))
            for line in ax.lines:
                line.set_marker("o")
    buffer = BytesIO()
    fig.savefig(buffer, format="png", dpi=170)
    return buffer.getvalue()


def signal_summary(case):
    return "，".join(
        f"{s.model.title} {s.weight:.2%}（{s.model.description(s.args)}选 {s.args.count} 只）"
        for s in case.signals
    )


def save_report(out, key, case, cash, costs, daily, positions, strategy, contributions, coverage):
    orders = pd.DataFrame(strategy.orders)
    fills = orders[orders.value > 0]
    if costs["max_participation"] and (fills.capacity_cny.isna().any()
                                       or (fills.value > fills.capacity_cny + 1e-6).any()):
        raise ValueError("成交额缺少上限记录或超过容量限制")
    daily = account_history(daily, orders, cash)
    holdings = pd.DataFrame([
        dict(date=day, instrument=code, amount_adj=amount, price_adj=pos.get_stock_price(code),
             value=amount * pos.get_stock_price(code), weight=pos.get_stock_weight(code))
        for day, pos in positions.items()
        for code, amount in pos.get_stock_amount_dict().items()
    ], columns=["date", "instrument", "amount_adj", "price_adj", "value", "weight"])
    close = strategy.trade_exchange.quote_df["$close"]
    keys = pd.MultiIndex.from_frame(holdings[["instrument", "date"]])
    holdings["stale"] = close.reindex(keys).isna().to_numpy()
    stale = int(holdings.stale.sum())
    stale_end = int((holdings.stale & (holdings.date == daily.index[-1])).sum())
    market_value = holdings.groupby("date").value.sum().reindex(daily.index, fill_value=0)
    if not np.allclose(market_value.astype(float), daily.value, rtol=0, atol=0.01):
        raise ValueError("每日持仓明细与账户市值不符")
    targets = pd.DataFrame([row for rows in strategy.plan.values() for row in rows])
    pd.DataFrame(contributions).to_csv(out / "contributions.csv", index=False)
    for name, frame in dict(coverage=coverage, targets=targets, orders=orders, fills=fills,
                            positions=holdings, equity=daily.reset_index()).items():
        frame.to_csv(out / f"{name}.csv", index=False)
    metrics = dict(
        start=str(daily.index[0].date()), end=str(daily.index[-1].date()),
        trading_days=len(daily), rebalances=targets.trade_date.nunique(),
        initial_cash=cash, final_account=daily.account.iloc[-1],
        net_return=daily.nav.iloc[-1] - 1, benchmark_return=daily.benchmark_nav.iloc[-1] - 1,
        max_drawdown=daily.drawdown.min(), fees=float(fills.cost.sum()),
        slippage_cost=float(orders.slippage_cost.sum()), reduced=int((orders.status == "reduced").sum()),
        capacity_limited=int((orders.reason == "capacity").sum()),
        missing_amount=int((orders.reason == "invalid_amount").sum()),
        missing_signal_closes=int(coverage.missing_close.sum()), stale_holding_days=stale,
        stale_end_holdings=stale_end, average_holdings=len(holdings) / len(daily),
        orders=len(orders), fills=len(fills), unfilled=len(orders) - len(fills),
    )
    summary = json.dumps(metrics, indent=2, allow_nan=False)
    (out / "metrics.json").write_text(summary)
    print(summary)
    image = plot({key: daily})
    (out / "equity.png").write_bytes(image)
    chart = base64.b64encode(image).decode("ascii")
    year_end = daily.groupby(daily.index.year)[["nav", "benchmark_nav"]].last()
    yearly = year_end / year_end.shift(fill_value=1) - 1
    yearly.columns = ["net_return", "benchmark_return"]
    yearly.to_csv(out / "yearly.csv", index_label="year")
    years = "".join(f"<tr><td>{year}</td><td>{net:+.2%}</td><td>{bench:+.2%}</td></tr>"
                    for year, net, bench in yearly.itertuples())
    last = holdings[holdings.date == daily.index[-1]].sort_values("weight", ascending=False)
    rows = "".join(f"<tr><td>{r.instrument}</td><td>{r.value:,.0f}</td><td>{r.weight:.2%}</td></tr>"
                   for r in last.itertuples())
    recent = "".join(f"<tr><td>{r.trade_date:%Y-%m-%d}</td><td>{r.instrument}</td>"
                     f"<td>{'买' if r.side == 'BUY' else '卖'}</td><td>{r.value:,.0f}</td></tr>"
                     for r in fills.tail(12).iloc[::-1].itertuples())
    reasons = "".join(f"<tr><td>{REASONS[reason]}</td><td>{count}</td></tr>"
                      for reason, count in orders.reason.value_counts().items())
    capacity = (f"单只证券的成交额上限为前一交易日成交额的 {costs['max_participation']:.4%}。"
                if costs["max_participation"] else "未限制成交容量。")
    slip = (f"单边滑点 {costs['slippage_bps']:g} 个基点，按每股 {costs['tick_cny']:.2f} 元取整，"
            f"最少 {costs['min_slippage_ticks']} 档，受价格上下限约束。" if costs["slippage_bps"] else "滑点关闭。")
    quality = (f"期末仍有 {stale_end} 只持仓缺收盘价，期末资产和回撤可能失真。" if stale_end else "")
    (out / "report.html").write_text(f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Quant Seed · {key} · {UNIVERSES[case.universe]} 回测</title>
<style>
body{{font:15px/1.6 system-ui,sans-serif;color:#20343c;margin:24px auto;max-width:780px;padding:0 14px}}
h1{{font-size:24px;margin:3px 0}} h2{{font-size:18px;margin:26px 0 6px}}
header,b{{color:#086858}} p{{color:#50626a}} img,table{{width:100%}}
section{{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;background:#eef6f4;padding:16px}}
b{{display:block;font-size:21px;font-weight:600}} table{{border-collapse:collapse;font-variant-numeric:tabular-nums}}
td,th{{text-align:right;padding:6px 0;border-bottom:1px solid #dee7e6}} :is(td,th):first-child{{text-align:left}}
@media(max-width:440px){{table{{font-size:13px}}}}
</style>
<header>QUANT SEED · QLIB · 历史模拟</header>
<h1>{key} · {UNIVERSES[case.universe]} 策略</h1>
<p>{metrics['start']} 至 {metrics['end']} · {len(daily)} 个交易日 · {metrics['rebalances']} 次调仓</p>
<section>
<div>策略累计净收益<b>{metrics['net_return']:+.2%}</b></div>
<div>沪深 300 累计收益<b>{metrics['benchmark_return']:+.2%}</b></div>
<div>策略最大回撤<b>{metrics['max_drawdown']:.2%}</b></div>
<div>期末资产（元）<b>{metrics['final_account']:,.0f}</b></div>
</section>
<h2>净值与回撤</h2>
<img alt="策略和基准净值对比及策略回撤" src="data:image/png;base64,{chart}">
<p>绿色为扣费后策略净值，蓝色为包内 SH000300 指数净值，红色为策略回撤。期初资金 {cash:,.0f} 元，期末持仓按收盘估值。</p>
<h2>各年区间收益</h2>
<table><tr><th>年份</th><th>策略净收益</th><th>沪深 300</th></tr>{years}</table>
<p>只计算回测区间内的交易日，首尾年份可能不完整。</p>
<h2>期末模拟持仓</h2>
<table><tr><th>代码</th><th>市值（元）</th><th>资产占比</th></tr>{rows}
<tr><td>现金</td><td>{daily.cash.iloc[-1]:,.0f}</td><td>{daily.cash.iloc[-1]/daily.account.iloc[-1]:.2%}</td></tr></table>
<h2>数据质量</h2>
<p>信号日共检查 {coverage.members.sum():,} 条成分记录，其中 {metrics['missing_signal_closes']:,} 条缺少有效收盘价。
持仓缺收盘价共 {stale} 个证券交易日，沿用上次估值，新建仓使用成交价。{quality}</p>
<h2>委托执行</h2>
<table><tr><th>结果或主要原因</th><th>笔数</th></tr>{reasons}</table>
<p>共 {len(orders)} 笔委托，{len(fills)} 笔有成交（含缩量 {metrics['reduced']} 笔），{metrics['unfilled']} 笔未成交。
费用合计 {metrics['fees']:,.2f} 元，滑点成本 {metrics['slippage_cost']:,.2f} 元，已计入成交价。</p>
<h2>最近成交</h2>
<table><tr><th>日期</th><th>代码</th><th>方向</th><th>金额（元）</th></tr>{recent}</table>
<h2>模拟条件</h2>
<p>股票池 {case.universe} · 基准 SH000300 · 每 {case.interval} 个交易日调仓 · 目标总仓位 {case.exposure:.2%}</p>
<p>{escape(signal_summary(case))}。各策略内部等权，重合目标相加，前收定量，次日开盘先卖后买。</p>
<p>假设买入费率 {costs['open_cost']:.2%}、卖出费率 {costs['close_cost']:.2%}、每笔最低 {costs['min_cost']:g} 元。{slip}{capacity}</p>
<p>规则 {costs['ruleset']} 按普通交易日估算涨跌停价和申报数量。未逐日识别风险警示、新股、停复牌、退市和公司行动。使用数据包的调整价格，指数与策略分红口径可能不同。</p>
</html>""", encoding="utf-8")
    return metrics, daily[["nav", "benchmark_nav", "drawdown"]], yearly


def save_comparison(root, title, cases, results):
    if len(results) < 2 or results.keys() != cases.keys():
        raise ValueError("方案结果不完整")
    curves = {key: result[1] for key, result in results.items()}
    benchmark = next(iter(curves.values())).benchmark_nav
    if any(not frame.benchmark_nav.equals(benchmark) for frame in curves.values()):
        raise ValueError("方案之间的交易日或基准不一致")
    equity = pd.DataFrame({key: frame.nav for key, frame in curves.items()})
    equity["SH000300"] = benchmark
    equity.to_csv(root / "equity.csv", index_label="date")
    chart = base64.b64encode(plot(curves)).decode("ascii")
    records, rows, details = [], [], []
    for key, (m, _, yearly) in results.items():
        case = cases[key]
        desc = signal_summary(case)
        diff = 100 * (m["net_return"] - m["benchmark_return"])
        annual = {f"net_return_{year}": value for year, value in yearly.net_return.items()}
        records.append(dict(case=key, universe=case.universe, interval=case.interval,
                            exposure=case.exposure, strategies=desc, excess_pp=diff, **m, **annual))
        year_cells = "".join(f"<td>{value:+.2%}</td>" for value in yearly.net_return)
        link = f'<a href="cases/{key}/report.html">{key}</a>'
        rows.append(f"""<tr><th>{link}</th><td>{m['net_return']:+.2%}</td><td>{diff:+.2f}</td>
<td>{m['max_drawdown']:.2%}</td><td>{m['fees']:,.2f}</td><td>{m['fills']}</td>
<td>{m['average_holdings']:.1f}</td><td>{m['stale_end_holdings']}</td>{year_cells}</tr>""")
        details.append(f"""<article><b>{link}</b> · {UNIVERSES[case.universe]} · 仓位 {case.exposure:.2%}
 · 每 {case.interval} 日调仓<br>{escape(desc)}</article>""")
    pd.DataFrame(records).to_csv(root / "comparison.csv", index=False)
    first, _, annual = next(iter(results.values()))
    year_headers = "".join(f"<th>{year}</th>" for year in annual.index)
    (root / "comparison.html").write_text(f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} · 方案对比</title>
<style>
body{{font:15px/1.65 system-ui,sans-serif;color:#20343c;max-width:960px;margin:24px auto;padding:0 16px}}
header,a{{color:#086858;font-weight:600}} h1{{margin:4px 0;font-size:25px;overflow-wrap:anywhere}}
h2{{font-size:18px;margin:22px 0 8px}} p{{color:#50626a}} img{{width:100%;max-width:800px}}
div{{overflow:auto}} table{{border-collapse:collapse;width:100%;white-space:nowrap;font-variant-numeric:tabular-nums}}
th,td{{text-align:right;padding:9px;border-bottom:1px solid #dce7e4}} thead{{background:#edf5f3}}
th:first-child{{text-align:left;position:sticky;left:0;background:#edf5f3}}
article{{padding:12px;background:#f2f7f6;margin:8px 0;overflow-wrap:anywhere}}
</style>
<header>QUANT SEED · {len(cases)} 个独立账户</header>
<h1>{escape(title)} · 方案对比</h1>
<p>{first['start']} 至 {first['end']} · {len(benchmark)} 个交易日 · 每个账户初始资金 {first['initial_cash']:,.0f} 元</p>
<h2>扣费净值与回撤</h2>
<img alt="各方案净值、沪深 300 基准及各方案回撤" src="data:image/png;base64,{chart}">
<h2>回测结果</h2>
<p>共同基准为沪深 300（SH000300），区间收益 {first['benchmark_return']:+.2%}。收益差以百分点计。
分年收益仅覆盖所选区间。横向滑动查看全部指标，点击方案名查看持仓和成交。</p>
<div><table><thead><tr><th>方案</th><th>净收益</th><th>收益差</th><th>最大回撤</th><th>费用（元）</th>
<th>成交笔数</th><th>日均持股</th><th>期末缺价持仓</th>{year_headers}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>
<h2>方案参数</h2>{''.join(details)}
<p>历史模拟按前收定量、次日开盘成交。不同股票池、目标仓位和调仓周期均可能影响结果。</p>
</html>""", encoding="utf-8")
