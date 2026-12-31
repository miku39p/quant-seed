"""Offline, responsive views shared by case reports and comparisons."""

from collections import defaultdict, deque
import json
from html import escape
from pathlib import Path

from .config import ANNUAL_DAYS, BENCHMARKS, DEFAULT_BENCHMARK, RISK_FREE_RATE, UNIVERSES, benchmark_code
from .risk import summarize_risk
from .stock_pnl import analyze, rows


REASONS = {
    "capacity": "超过成交额上限", "invalid_amount": "前日成交额缺失或无效",
    "filled": "全部成交", "lot": "申报数量取整", "cash": "可用资金不足",
    "limit_up": "开盘触及上限", "limit_down": "开盘触及下限",
    "invalid_open": "开盘价缺失或无效", "invalid_previous": "前收缺失或无效",
    "invalid_factor": "复权因子缺失或无效", "missing_quote": "无当日行情",
}


def execution_label(order):
    status = order.get("status")
    if status == "filled":
        return REASONS["filled"]
    result = {"unfilled": "未成交", "reduced": "部分成交"}.get(status, "—")
    reason = REASONS.get(order.get("reason"))
    return f"{result} · {reason}" if reason else result


def detail_number(row, field, digits=2):
    value = row.get(field)
    if not value:
        return "—"
    if field in ("requested_shares", "filled_shares", "shares"):
        return f"{float(value):,.2f}".rstrip("0").rstrip(".")
    return f"{float(value):,.{digits}f}"


def page(title, label, body, code, view):
    source = f" · 基准行情 {escape(view['snapshot'])}" if view else ""
    css = Path(__file__).with_name("report.css").read_text(encoding="utf-8")
    js = Path(__file__).with_name("report.js").read_text(encoding="utf-8")
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} · Quant Seed</title><style>{css}</style></head><body><main>
<header><div class="brand"><svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
<rect width="26" height="26" rx="8" fill="#00685e"/><path d="M6 19V12H9V19ZM12 19V8H15V19ZM18 19V5H21V19Z" fill="#c4efda"/></svg>
QUANT SEED</div><span>{label}</span></header>
{body}
<details><summary>指标怎么算</summary>
<p>从期初净值 1 开始计算。净收益已包含费用和滑点，超额收益为策略与{BENCHMARKS[code]} 的区间收益差，单位为百分点。</p>
<p>每年按 {ANNUAL_DAYS} 个交易日复合年化。日净收益率的样本标准差乘以 √{ANNUAL_DAYS} 得到年化波动率。
夏普比率按日均净收益率与日波动率计算，无风险利率假设为 {RISK_FREE_RATE:.0%}。卡玛比率为年化收益除以最大回撤的绝对值。</p>
<p>最大回撤从此前高点计算，恢复用时从谷底算到首次收复该高点，均按交易日计。
月度胜率为正收益月份占比，首尾月只计区间内交易。日均双边换手率取每天买卖成交额之和除以前一日总资产后求平均，包含未交易日。未定义的指标显示为 —。</p>
</details>
<footer>QUANT SEED · 历史模拟<span>基准为{BENCHMARKS[code]} · {code}{source}</span></footer>
</main><script>{js}</script></body></html>"""


def number(value, spec=".2f"):
    return "—" if value is None else format(value, spec)


def stat(label, value):
    return f"<div><span>{label}</span><b>{value}</b></div>"


def signed(value, pp=False):
    color = "pos" if value > 0 else "neg" if value < 0 else ""
    text = f"{value * 100:+.2f}" if pp else f"{value:+.2%}"
    return f'<span class="{color}">{text}</span>'


def recovery(m):
    if m["recovery_status"] == "no_drawdown":
        return "无回撤"
    if m["recovery_status"] == "unrecovered":
        return "尚未恢复"
    return f'{m["recovery_days"]} 个交易日'


def episode(m):
    if m["recovery_status"] == "no_drawdown":
        return "<p>本区间内未发生回撤。</p>"
    peak = m["drawdown_peak"] or "期初"
    end = m["recovery_date"] or "期末"
    return (f'<p>最大回撤始于 {peak}，{m["drawdown_trough"]} 触底。'
            f'从高点到{end}共 {m["drawdown_duration"]} 个交易日，'
            f'{"期末尚未恢复" if not m["recovery_date"] else "谷底至恢复用时 " + recovery(m)}。</p>')


def short_sample(m):
    if m["trading_days"] < ANNUAL_DAYS:
        return '<p class="warning">样本不足一个交易年，年化指标可能大幅放大短期变化。</p>'
    return ""


def relative_metrics(metrics, view):
    if not view:
        return metrics
    value = view["nav"][-1] - 1
    return dict(metrics, benchmark_return=value, excess_return=metrics["net_return"] - value)


def calendar_returns(folder, unit, view):
    records = list(rows(folder, unit + "ly"))
    if view:
        size = 7 if unit == "month" else 4
        endings = {day[:size]: value for day, value in zip(view["dates"], view["nav"], strict=True)}
        if list(endings) != [row[unit] for row in records]:
            raise ValueError("归档与基准的统计区间不一致")
        previous = 1.0
        for row in records:
            end = endings[row[unit]]
            value = end / previous - 1
            row.update(benchmark_return=value, excess_return=float(row["net_return"]) - value)
            previous = end
    return records


def curves_view(curves, code, view):
    dates, benchmark, lines = [], [], []
    for name, folder in curves.items():
        values, dd, nav, calendar = [], [], [], []
        for row in rows(folder, "equity"):
            calendar.append(row["datetime"])
            values.append(round(float(row["nav"]), 8))
            dd.append(round(float(row["drawdown"]), 8))
            if view is None:
                nav.append(float(row["benchmark_nav"]))
        if view:
            if calendar != view["dates"]:
                raise ValueError("归档交易日与基准日期不一致")
            nav = view["nav"]
        if lines and (dates != calendar or benchmark != nav):
            raise ValueError("方案之间的交易日或基准净值不一致")
        dates, benchmark = calendar, nav
        lines.append(dict(name=name, nav=values, dd=dd))
    high, dd = 1, []
    for value in benchmark:
        high = max(high, value)
        dd.append(round(value / high - 1, 8))
    lines.append(dict(name=BENCHMARKS[code], benchmark=True, nav=[round(v, 8) for v in benchmark], dd=dd))
    series = json.dumps(dict(dates=dates, lines=lines), ensure_ascii=False, allow_nan=False,
                        separators=(",", ":")).replace("<", r"\u003c")
    return f"""<section><div class="chart-title"><h2>收益走势</h2>
<div class="tabs" id="tabs" hidden><button data-mode="nav" aria-pressed="true">累计收益</button>
<button data-mode="dd" aria-pressed="false">回撤</button></div></div>
<p id="fallback">请启用 JavaScript 查看交互曲线。</p>
<div id="live" hidden><div id="legend"></div>
<svg id="graph" role="img" aria-label="累计收益曲线"></svg>
<input type="range" min="-1" step="1" id="timeline" aria-label="选择期初或交易日">
<div class="row"><span id="stamp"></span><small>拖动查看 · 虚线为基准</small></div></div>
<script type="application/json" id="series">{series}</script></section>"""


def months_view(frames, code):
    options = "".join(f'<option value="{escape(key)}">{escape(key)}</option>' for key in frames)
    picker = (f'<label class="picker" hidden>方案 <select id="picker">{options}</select></label>'
              if len(frames) > 1 else "")
    blocks = []
    for key, monthly in frames.items():
        years = []
        by_year = defaultdict(dict)
        for row in monthly:
            year, month = row["month"].split("-")
            by_year[year][int(month)] = row
        for year, lookup in by_year.items():
            cells = []
            for month in range(1, 13):
                if month not in lookup:
                    cells.append(f'<div class="month empty"><span>{month}月</span><b>—</b></div>')
                    continue
                row = lookup[month]
                v = float(row["net_return"])
                rgb = "196,53,34" if v > 0 else "0,124,97"
                alpha = 0 if v == 0 else 0.06 + 0.27 * min(abs(v) / .10, 1)
                cells.append(f'<div class="month" style="background:rgba({rgb},{alpha:.3f})" '
                             f'title="{BENCHMARKS[code]} {float(row["benchmark_return"]):+.2%} · {row["trading_days"]} 个交易日">'
                             f'<span>{month}月</span><b>{v:+.2%}</b></div>')
            years.append(f'<h3>{year} 年</h3><div class="months">{"".join(cells)}</div>')
        wins = sum(float(row["net_return"]) > 0 for row in monthly)
        blocks.append(f'<div class="calendar" data-case="{escape(key)}"><p>{escape(key)} · '
                      f'{wins} / {len(monthly)} 个月盈利 · 月度胜率 {wins / len(monthly):.1%}</p>{"".join(years)}</div>')
    return f"""<section><div class="chart-title"><h2>月度净收益</h2>{picker}</div>
{"".join(blocks)}<p class="key"><span><i style="background:#f1bdb7"></i>盈利</span>
<span><i style="background:#a6d4cc"></i>亏损</span>— 区间外</p>
<p>颜色深浅表示涨跌幅度，达到 10% 后保持最深。首尾月份可能不完整。</p></section>"""


def performance_view(key, universe, m, code):
    return f"""<section class="hero"><h1>{escape(key)} · {universe}</h1>
<p>{m['start']} 至 {m['end']} · {m['trading_days']} 个交易日 · {m['rebalances']} 次调仓</p>
<p class="sublabel">累计净收益</p><div class="big">{m['net_return']:+.2%}</div>
<div class="bench"><p>{BENCHMARKS[code]}　{m['benchmark_return']:+.2%}</p>
<p>超额收益　{100*m['excess_return']:+.2f} 个百分点</p></div>
<div class="stats">{stat("年化收益", number(m['annualized_return'], "+.2%"))}
{stat("最大回撤", number(m['max_drawdown'], ".2%"))}
{stat("夏普比率", number(m['sharpe_ratio']))}{stat("卡玛比率", number(m['calmar_ratio']))}</div></section>
{short_sample(m)}
<section><div class="summary">{stat("年化波动率", number(m['annualized_volatility'], ".2%"))}
{stat("日均双边换手率", number(m['average_daily_turnover'], ".2%"))}
{stat("月度胜率", number(m['monthly_win_rate'], ".1%"))}{stat("谷底至恢复", recovery(m))}</div>
{episode(m)}</section>"""

def stock_view(out, metrics, last, table):
    if "corporate_actions" not in metrics:
        return ""
    try:
        data = analyze(out, metrics, last=last)
    except (ValueError, KeyError, ArithmeticError, TypeError, FileNotFoundError):
        return '<section><h2>个股盈亏</h2><p>无法核对成交、分红送转或持仓记录，已暂停展示个股盈亏。</p></section>'
    stocks = data["stocks"]
    if not stocks:
        return '<section><h2>个股盈亏</h2><p>本次回测没有成交。</p></section>'
    records = table(["代码", "期末股数", "已实现（元）", "浮动（元）", "总盈亏（元）"],
                    ((escape(r["instrument"]) + (" · 缺价" if r["stale"] else ""), f'{r["shares"]:,}',
                      f'{r["realized"]:+,.2f}', f'{r["unrealized"]:+,.2f}', f'{r["total"]:+,.2f}')
                     for r in stocks))
    return f"""<section><h2>个股盈亏 · {len(stocks)} 只</h2>
<div class="summary">{stat("完整交易", data["closed"])}{stat("胜率", number(data["win_rate"], ".2%"))}
{stat("盈亏比", number(data["payoff"]))}{stat("平均持有（交易日）", number(data["average_days"], ".1f"))}</div>
<p>成交 {data["fills"]} 笔。完整交易中盈利 {data["wins"]} 次，亏损 {data["losses"]} 次，持平 {data["flat"]} 次。
每次开仓至清仓计一次，按交易日计算持有时间，含买入日、不含清仓日。胜率为盈利次数除以完整交易次数，分母包含持平次数，盈亏比为平均盈利除以平均亏损绝对值。</p>
<p>总盈亏 {data["total"]:+,.2f} 元，已实现 {data["realized"]:+,.2f} 元，期末浮动 {data["unrealized"]:+,.2f} 元。
买入费用计入持仓成本，已实现盈亏含卖出费用、推算分红和零碎股折现。未清仓部分按期末市值结算。</p>
<details class="stockRanks"><summary>查看全部 {len(stocks)} 只股票的盈亏排名</summary>
<div class="scroll">{records}</div></details></section>"""



def risk_view(out, config, key, responsive_table):
    case_cfg = config["cases"][key]
    sig_risk = case_cfg.get("signal_risk")
    acc_risk = case_cfg.get("account_risk")
    events_path = out / "risk_events.json"
    payload = json.loads(events_path.read_text(encoding="utf-8")) if events_path.is_file() else {}
    acc_events = payload.get("account_risk_events", [])
    sig_events = payload.get("signal_risk_events", [])
    if not sig_risk and not acc_risk and not acc_events:
        return ""
    parts = ['<section><h2>风控设置与触发记录</h2>']
    parts.append(f'<p><strong>信号风控：</strong>{escape(summarize_risk(sig_risk))}</p>')
    parts.append(f'<p><strong>账户风控：</strong>{escape(summarize_risk(acc_risk))}</p>')
    triggered_ma = [e for e in sig_events if (e.get("benchmark_ma") or {}).get("triggered")]
    if triggered_ma:
        parts.append(f'<p>基准均线择时在 {len(triggered_ma)}/{len(sig_events)} 个信号日触发降仓。</p>')
    if acc_events:
        table_html = responsive_table(
            ["触发日期", "规则", "标的", "动作", "说明"],
            ((escape(e.get("date", "")), escape(e.get("rule_label", e.get("rule", ""))),
              escape(e.get("instrument") or "组合"), escape(e.get("action", "")), escape(e.get("detail", "")))
             for e in acc_events[-30:]),
        )
        parts.append(f'<h3>账户风控触发记录 · 共 {len(acc_events)} 次</h3><div class="scroll">{table_html}</div>')
    elif acc_risk:
        parts.append('<p>本区间内未触发账户风控规则。</p>')
    parts.append('</section>')
    return "".join(parts)


def render_case(out, key, config, metrics, *, view=None):
    metrics = relative_metrics(metrics, view)
    code = benchmark_code(config.get("benchmark", DEFAULT_BENCHMARK))
    cash = metrics["initial_cash"]
    costs = config
    portfolio = config["cases"][key]["portfolio"]
    monthly = calendar_returns(out, "month", view)
    yearly = calendar_returns(out, "year", view)
    years = "".join(f'<tr><td>{int(r["year"])}</td><td>{signed(float(r["net_return"]))}</td>'
                    f'<td>{float(r["benchmark_return"]):+.2%}</td>'
                    f'<td>{signed(float(r["excess_return"]), pp=True)}</td></tr>' for r in yearly)
    last = sorted((r for r in rows(out, "positions") if r["date"] == metrics["end"]),
                  key=lambda r: -float(r["weight"]))
    def responsive_table(head, records):
        titles = "".join(f"<th>{name}</th>" for name in head)
        body = "".join("<tr>" + "".join(
            f'<td data-label="{name}">{value}</td>' for name, value in zip(head, record, strict=True)
        ) + "</tr>" for record in records)
        return f'<table class="records"><thead><tr>{titles}</tr></thead><tbody>{body}</tbody></table>'

    positions = [
        (escape(r["instrument"]), detail_number(r, "shares"), detail_number(r, "cost_per_share", 4),
         f'{float(r["value"]):,.2f}', f'{float(r["weight"]):.2%}') for r in last
    ]
    positions.append(("现金", "—", "—", f'{metrics["final_cash"]:,.2f}',
                      f'{metrics["final_cash"]/metrics["final_account"]:.2%}'))
    holdings = responsive_table(["代码", "股数", "成本/股（含费）", "市值（元）", "占比"], positions)
    recent = responsive_table(
        ["日期", "代码", "方向", "委托参考价/股", "委托股数", "成交价/股", "成交股数", "成交金额", "费用", "执行结果"],
        ((escape(r["trade_date"]), escape(r["instrument"]), "买" if r["side"] == "BUY" else "卖",
          detail_number(r, "reference_cny"), detail_number(r, "requested_shares"), detail_number(r, "price_cny"),
          detail_number(r, "filled_shares"), detail_number(r, "value"), detail_number(r, "cost"), execution_label(r))
         for r in reversed(deque(rows(out, "orders"), maxlen=12))))
    reasons = "".join(f"<tr><td>{escape(reason)}</td><td>{count}</td></tr>"
                      for reason, count in metrics["execution_reasons"].items())
    stale, stale_end = metrics["stale_holding_days"], metrics["stale_end_holdings"]
    capacity = (f"单只证券的成交额上限为前一交易日成交额的 {costs['max_participation']:.4%}。"
                if costs["max_participation"] else "未限制成交容量。")
    slip = (f"单边滑点 {costs['slippage_bps']:g} 个基点，按每股 {costs['tick_cny']:.2f} 元取整，"
            f"最少 {costs['min_slippage_ticks']} 档，受价格上下限约束。" if costs["slippage_bps"] else "滑点关闭。")
    quality = (f"期末仍有 {stale_end} 只持仓缺收盘价，期末资产和回撤可能失真。" if stale_end else "")
    share_note = "委托股数为按板块规则取整后的申报数量，股数均为整数。费用四舍五入到分。"
    action_note = (f"分红和送转按复权因子推算，未核对公告，可能影响收益。"
                   f"共推算 {metrics['corporate_actions']} 次，含零碎股折现的现金合计 "
                   f"{metrics['corporate_action_cash']:,.2f} 元。")
    allocation_view = ""
    if portfolio.get("allocation"):
        path = out / "allocations.json"
        if path.is_symlink():
            raise FileNotFoundError
        events = json.loads(path.read_text(encoding="utf-8"))
        records = responsive_table(
            ["调仓日", "本期权重（策略顺序）", "共同有效日", "分配依据"],
            ((escape(e["trade_date"]), " / ".join(f"{w:.2%}" for w in e["weights"]),
              int(e["observations"]), escape(e["fallback"] or "动态分配")) for e in reversed(events)),
        )
        allocation_view = (f'<section><h2>策略资金分配</h2><p>共 {len(events)} 次调仓，'
                           f'{sum(bool(e["fallback"]) for e in events)} 次沿用基础权重。'
                           f'按历史选股的复权开盘到开盘收益估算，未扣交易成本。</p>'
                           f'<div class="scroll">{records}</div></section>')
    body = f"""{performance_view(key, UNIVERSES[portfolio["universe"]], metrics, code)}
{curves_view({key: out}, code, view)}
{months_view({key: monthly}, code)}
{stock_view(out, metrics, last, responsive_table)}
{allocation_view}
{risk_view(out, config, key, responsive_table)}
<section><h2>各年区间收益</h2><div class="scroll">
<table><tr><th>年份</th><th>净收益</th><th>{BENCHMARKS[code]}</th><th>差值（百分点）</th></tr>{years}</table></div>
<p>只计算回测区间内的交易日，首尾年份可能不完整。</p></section>
<section><h2>账户与持仓</h2><div class="summary">
{stat("期初资金（元）", f"{cash:,.0f}")}{stat("期末资产（元）", f"{metrics['final_account']:,.0f}")}
{stat("日均持股", f"{metrics['average_holdings']:.1f} 只")}{stat("累计双边换手率", f"{metrics['total_turnover_rate']:.1%}")}
</div><h3>期末模拟持仓 · {len(last)} 只</h3><div class="scroll">
{holdings}</div></section>
<section><h2>数据质量</h2>
<p>信号日共检查 {metrics["members_checked"]:,} 条成分记录，其中 {metrics['missing_signal_closes']:,} 条缺少有效收盘价。
持仓缺收盘价共 {stale} 个证券交易日，沿用上次估值，新建仓使用成交价。</p>
<p>{action_note}</p>
{f'<p class="warning">{quality}</p>' if quality else ''}</section>
<section><h2>委托执行</h2>
<table><tr><th>结果或主要原因</th><th>笔数</th></tr>{reasons}</table>
<p>共 {metrics["orders"]} 笔委托，{metrics["fills"]} 笔有成交（含缩量 {metrics['reduced']} 笔），{metrics['unfilled']} 笔未成交。
费用合计 {metrics['fees']:,.2f} 元，滑点成本 {metrics['slippage_cost']:,.2f} 元，已计入成交价。</p></section>
<section><h2>最近交易记录</h2><div class="scroll">
{recent}</div>
<p>委托参考价取滑点前的开盘价。{share_note}金额单位为元。</p></section>
<details><summary>模拟条件</summary>
<p>股票池 {portfolio["universe"]} · 基准 {code} · 每 {portfolio["interval"]} 个交易日调仓 · 目标总仓位 {portfolio["exposure"]:.2%}</p>
<p>{escape(metrics["description"])}。各策略内部等权，重合目标相加，前收定量，次日开盘先卖后买。</p>
<p>假设买入费率 {costs['open_cost']:.2%}、卖出费率 {costs['close_cost']:.2%}、每笔最低 {costs['min_cost']:g} 元。{slip}{capacity}</p>
<p>规则 {costs['ruleset']} 按普通交易日估算涨跌停价和申报数量。未逐日识别风险警示、新股、停复牌和退市。指数与策略分红口径可能不同。</p>
</details>"""
    return page(key, "单账户回测", body, code, view)


def render_comparison(title, items, code, *, link_cases=True, view=None):
    code = benchmark_code(code)

    query = f"?benchmark={code}" if view else ""

    def account(key, suffix=""):
        return f'<a href="cases/{key}/report.html{query}">{key}{suffix}</a>' if link_cases else key

    records, details, curves, periods = [], [], {}, {}
    for key, (folder, case, metrics) in items.items():
        curves[key] = folder
        metrics = relative_metrics(metrics, view)
        periods[key] = calendar_returns(folder, "month", view)
        annual = {"net_return_" + str(int(r["year"])): float(r["net_return"]) for r in rows(folder, "yearly")}
        records.append(dict(case=key, excess_pp=100*metrics["excess_return"], **metrics, **annual))
        link = account(key)
        details.append(f"""<h3>{link}</h3><p>{UNIVERSES[case["universe"]]} · 仓位 {case["exposure"]:.2%}
 · 每 {case["interval"]} 日调仓<br>{escape(metrics["description"])}</p>""")
    first = records[0]
    measures = [
        ("净收益", "net_return", "+.2%"), ("超额（百分点）", "excess_pp", "+.2f"),
        ("年化收益", "annualized_return", "+.2%"), ("最大回撤", "max_drawdown", ".2%"),
        ("夏普比率", "sharpe_ratio", ".2f"), ("卡玛比率", "calmar_ratio", ".2f"),
        ("年化波动率", "annualized_volatility", ".2%"), ("月度胜率", "monthly_win_rate", ".1%"),
        ("日均双边换手", "average_daily_turnover", ".2%"), ("谷底至恢复", "recovery_days", ""),
        ("费用（元）", "fees", ",.2f"), ("滑点（元）", "slippage_cost", ",.2f"),
        ("成交笔数", "fills", "d"), ("日均持股", "average_holdings", ".1f"),
        ("期末缺价持仓", "stale_end_holdings", "d"),
    ]
    measures.extend((f"{key[-4:]} 年", key, "+.2%") for key in first if key.startswith("net_return_"))
    header = "".join(f'<th>{account(r["case"], " ↗")}</th>' for r in records)
    table_rows = []
    for label, field, spec in measures:
        values = (recovery(r) if field == "recovery_days" else number(r[field], spec) for r in records)
        cells = "".join(f'<td data-label="{row["case"]}">{v}</td>'
                        for row, v in zip(records, values, strict=True))
        table_rows.append(f"<tr><th>{label}</th>{cells}</tr>")
    body = f"""<section class="hero"><h1>{escape(title)} · 方案对比</h1>
<p>{first['start']} 至 {first['end']} · {first["trading_days"]} 个交易日</p>
<div class="bench"><p>各账户初始资金 {first['initial_cash']:,.0f} 元</p>
<p>{BENCHMARKS[code]} 区间收益 {first['benchmark_return']:+.2%}</p></div></section>
{short_sample(first)}
{curves_view(curves, code, view)}
<section><h2>绩效对比</h2>
<div class="scroll"><table class="compare"><thead><tr><th>指标</th>{header}</tr></thead>
<tbody>{"".join(table_rows)}</tbody></table></div>
<p>{"点方案名查看账户详情。" if link_cases else ""}分年收益只覆盖所选区间。</p></section>
{months_view(periods, code)}
<section><h2>方案参数</h2>{"".join(details)}
<p>历史模拟按前收定量、次日开盘成交。不同股票池、目标仓位和调仓周期均可能影响结果。</p></section>"""
    return page(title, f"{len(items)} 个独立账户", body, code, view)


def render_periods(title, config, records, *, link_cases=True, view=None):
    """Independent accounts have no shared NAV or compound return across windows."""
    code = benchmark_code(config.get("benchmark", DEFAULT_BENCHMARK))
    sections = []
    by_period = [[] for _ in config["periods"]]
    for row in records:
        by_period[row["period"] - 1].append(row)
    for index, period in enumerate(config["periods"], 1):
        body, links = [], []
        for row in by_period[index - 1]:
            key = row["case"]
            label = escape(key)
            if row["status"] != "success":
                reason = escape(row["error"] or "尚未完成")
                body.append(f'<tr><td>{label}</td><td colspan="5">{reason}</td></tr>')
                continue
            if view:
                value = view["returns"][index - 1]
                row = dict(row, benchmark_return=value, excess_return=row["net_return"] - value)
            if link_cases:
                path = f"cases/{key}~{index}" if view else f"cases/{key}/p{index}"
                query = f"?benchmark={code}" if view else ""
                links.append(f"{path}/report.html{query}")
                label = f'<a href="{links[-1]}">{label} ↗</a>'
            cells = [("方案", label), ("净收益", signed(row["net_return"])),
                     (BENCHMARKS[code], signed(row["benchmark_return"])), ("超额（百分点）", signed(row["excess_return"], True)),
                     ("最大回撤", number(row["max_drawdown"], ".2%")), ("夏普", number(row["sharpe_ratio"]))]
            body.append("<tr>" + "".join(f'<td data-label="{k}">{v}</td>' for k, v in cells) + "</tr>")
        heading = (f"<h2>第 {index} 段 · {escape(period['start'])} 至 {escape(period['end'])}</h2>"
                   f"<p>实际交易日 {escape(period['actual_start'])} 至 {escape(period['actual_end'])} · {period['trading_days']} 天</p>")
        if len(links) == 1:
            heading = f'<a class="periodLink" href="{links[0]}">{heading}</a>'
        elif view and links:
            heading = f'<a class="periodLink" href="/#periods/{escape(config["run_id"])}/{index}">{heading}</a>'
        sections.append(f"""<section>{heading}
<div class="scroll"><table class="records"><thead><tr><th>方案</th><th>净收益</th><th>{BENCHMARKS[code]}</th>
<th>超额（百分点）</th><th>最大回撤</th><th>夏普</th></tr></thead><tbody>{''.join(body)}</tbody></table></div></section>""")
    body = f"""<section class="hero"><h1>{escape(title)} · 多区间回测</h1>
<p>{len(config["periods"])} 个区间 · {len(config["cases"])} 个方案 · 每户初始资金 {config['cash']:,.2f} 元</p>
<p>每段独立空仓开始，调仓周期从该段首个交易日起算。各段收益不拼接，跨年连续持仓的分年收益可能不同。</p></section>"""
    return page(title, "多区间回测", body + "".join(sections), code, view)
