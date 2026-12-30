"""Estimate a single rebalance using only information available at the signal close."""

import csv
import json
import math
import re
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from itertools import repeat
from pathlib import Path

import pandas as pd
from qlib.data import D

from .allocation import allocate
from .backtest import load_inputs
from .config import UNIVERSES, _unique, parse_config, trading_options
from .portfolio import rank_portfolio
from .qlib_ops import initialize
from .risk import load_benchmark_ma, signal_risk_history
from .quality import calendar
from .rules import affordable_shares, price_bounds, round_fee, rule_for, slipped_price, trade_fee
from .research.lab import display_signal, load_signal

INSTRUMENT_RE = re.compile(r"(?:SH|SZ|BJ)[0-9]{6}")
MAX_SIGNAL_STRATEGIES = 8
PREVIOUS = "Ref($close, 1)"


def resolve_dates(data: Path, requested: str | date | None = None) -> dict:
    days = calendar(data)
    if requested is None or requested == "":
        requested = days[-1]
    if type(requested) is date:
        requested = requested.isoformat()
    try:
        if not isinstance(requested, str) or date.fromisoformat(requested).isoformat() != requested:
            raise ValueError
    except ValueError as exc:
        raise ValueError("信号日期格式应为 YYYY-MM-DD") from exc
    idx = bisect_right(days, requested) - 1
    if idx < 0:
        raise ValueError(f"信号日期 {requested} 早于本地行情起始日 {days[0]}")

    schedule = days
    future = data / "calendars/day_future.txt"
    if idx == len(days) - 1 and future.is_file():
        schedule = future.read_text(encoding="utf-8").split()
        if (schedule[:len(days)] != days or schedule != sorted(set(schedule))
                or any(date.fromisoformat(d).isoformat() != d for d in schedule[len(days):])):
            raise ValueError("未来交易日历与本地行情不一致")
    estimated = idx + 1 >= len(schedule)
    if estimated:
        candidate = date.fromisoformat(days[idx]) + timedelta(days=1)
        while candidate.weekday() >= 5:
            candidate += timedelta(days=1)
        execution = candidate.isoformat()
    else:
        execution = schedule[idx + 1]
    if requested >= execution:
        raise ValueError(f"信号日期 {requested} 超出本地行情，最新为 {days[-1]}，请先更新行情")
    return dict(calendar_first=days[0], calendar_last=days[-1], requested_date=requested,
                signal_date=days[idx], signal_index=idx, date_snapped=days[idx] != requested,
                execution_date=execution, execution_date_estimated=estimated)


def _strategy(item, count):
    if not isinstance(item, dict) or not isinstance(item.get("name"), str):
        raise ValueError("每项策略必须指定名称")
    params = item.get("params", {})
    if not isinstance(params, dict):
        raise ValueError("策略参数 params 必须是对象")
    name = item["name"]
    display = display_signal(name, load_signal(name).parameters)
    defaults = {key: info["default"] for key, info in display["parameters"].items() if "default" in info}
    return {"count": count, "weight": 1, **item, "params": {**defaults, **params}}


def build_case(*, universe=None, topk=None, exposure=None, strategy=None, params=None,
               strategy_specs=None, config_path=None, case_key=None, signal_risk=None):
    """Build all forms of input through the backtest configuration validator."""
    if topk is not None and (type(topk) is not int or not 1 <= topk <= 500):
        raise ValueError("topk 必须为 1 到 500 之间的整数")
    if config_path is not None:
        if any(x is not None for x in (strategy, params, strategy_specs)):
            raise ValueError("使用配置文件时不能另行指定策略或参数")
        doc, cases = parse_config(Path(config_path).read_text(encoding="utf-8"))
        key = next(iter(cases)) if case_key is None else case_key
        if key not in cases:
            raise ValueError(f"配置文件中找不到方案 {key}，可选：{', '.join(cases)}")
        spec = doc["cases"][key]
        if topk is not None:
            for item in spec["strategies"]:
                item["count"] = topk
    else:
        if case_key is not None:
            raise ValueError("--case 需要同时指定 --config")
        key = "daily"
        if strategy_specs is None:
            strategy_specs = [dict(name="momentum" if strategy is None else strategy,
                                   params={} if params is None else params)]
        elif strategy is not None or params is not None:
            raise ValueError("strategies 与 strategy、params 不能同时使用")
        if not isinstance(strategy_specs, list) or not 1 <= len(strategy_specs) <= MAX_SIGNAL_STRATEGIES:
            raise ValueError(f"策略数量必须在 1 到 {MAX_SIGNAL_STRATEGIES} 之间")
        spec = dict(portfolio=dict(universe="csi300", exposure=1, interval=1),
                    strategies=[_strategy(item, topk or 10) for item in strategy_specs])

    if universe is not None:
        spec["portfolio"]["universe"] = universe
    if exposure is not None:
        spec["portfolio"]["exposure"] = exposure
    if signal_risk is not None:
        spec["signal_risk"] = signal_risk
    raw = json.dumps(dict(version=1, cases={key: spec}), allow_nan=False)
    _, cases = parse_config(raw)
    case = cases[key]
    if len(case.signals) > MAX_SIGNAL_STRATEGIES or any(s.args.count > 500 for s in case.signals):
        raise ValueError(f"最多 {MAX_SIGNAL_STRATEGIES} 个策略，每个策略最多选 500 只")
    return case, key


def parse_positions(raw) -> list[dict]:
    """Parse current holdings from a list of dicts, JSON string, or plain text lines."""
    if raw is None:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith(("[", "{")):
            return parse_positions(json.loads(text, object_pairs_hook=_unique))
        raw = []
        for line in re.split(r"[\r\n;]+", text):
            entries = line.split(",") if ":" in line else [line]
            for entry in entries:
                if not entry.strip():
                    continue
                parts = re.split(r"[\s,:=]+", entry.strip())
                if len(parts) != 2 or not parts[1].isdecimal():
                    raise ValueError(f"持仓格式无效：{entry!r}（示例：SH600519 100）")
                raw.append(dict(instrument=parts[0], shares=int(parts[1])))
    if isinstance(raw, dict):
        raw = [dict(instrument=k, shares=v) for k, v in raw.items()]
    if not isinstance(raw, list):
        raise ValueError("持仓参数格式无效")
    merged = defaultdict(int)
    for idx, item in enumerate(raw, 1):
        if not isinstance(item, dict) or item.keys() != {"instrument", "shares"}:
            raise ValueError(f"持仓第 {idx} 项必须包含且仅包含 instrument 与 shares")
        code = str(item["instrument"]).strip().upper()
        if not INSTRUMENT_RE.fullmatch(code):
            raise ValueError(f"持仓第 {idx} 项证券代码无效：{code}")
        qty = item["shares"]
        if type(qty) is not int or qty < 0 or merged[code] + qty > 2**53 - 1:
            raise ValueError(f"持仓第 {idx} 项股数必须为可精确表示的非负整数")
        merged[code] += qty
    return [dict(instrument=c, shares=n) for c, n in sorted(merged.items()) if n]


def _limit_status(code: str, signal_day: date, raw_close: float, prev_adj: float, factor: float) -> str:
    if not (math.isfinite(prev_adj) and prev_adj > 0 and math.isfinite(factor) and factor > 0):
        return "缺失"
    try:
        rule = rule_for(code, signal_day)
        lo_adj, hi_adj = price_bounds(prev_adj, factor, rule.limit_pct)
    except ValueError:
        return "缺失"
    lo_raw = round(lo_adj / factor, 2)
    hi_raw = round(hi_adj / factor, 2)
    if raw_close >= hi_raw - 1e-6:
        return "涨停"
    if raw_close <= lo_raw + 1e-6:
        return "跌停"
    return "正常"


def _quotes(sample, day):
    quotes = {}
    amounts = sample.get("$amount", repeat(0.0, len(sample)))
    rows = zip(sample.index, sample["$close"], sample["$factor"], sample[PREVIOUS], amounts, strict=True)
    for code, close, factor, prev, amount in rows:
        close, factor, prev = float(close), float(factor), float(prev)
        if not all(math.isfinite(x) and x > 0 for x in (close, factor)):
            continue
        cents = math.floor(close / factor * 100 + 0.5)
        if cents < 1:
            continue
        change = round(close / prev - 1, 6) if math.isfinite(prev) and prev > 0 else None
        quotes[code] = dict(cents=cents, amount=float(amount), daily_change=change,
                            status=_limit_status(code, day, cents / 100, prev, factor))
    return quotes


def _candidates(case, scores, quotes, weights):
    """Display scores only. Selection and order are fixed by rank_portfolio."""
    multi = len(scores) > 1
    parts = defaultdict(dict)
    combined = defaultdict(float)
    for i, (signal, values) in enumerate(zip(case.signals, scores, strict=True), 1):
        std, mean = values.std(ddof=0), values.mean()
        for code, score in values.items():
            if code not in quotes:
                continue
            parts[code][f"{signal.name}#{i}"] = round(score, 6)
            z = (score - mean) / std if std > 1e-12 else 0.0
            combined[code] += signal.weight * z if multi else score

    others = sorted(combined.keys() - weights.keys(), key=lambda c: (-combined[c], c))
    candidates = []
    for rank, code in enumerate([*weights, *others[:max(10, len(weights))]], 1):
        quote = quotes[code]
        row = dict(rank=rank, instrument=code, score=round(float(combined[code]), 6),
                   selected=code in weights, reference_price=quote["cents"] / 100,
                   daily_change=quote["daily_change"], status=quote["status"])
        if multi:
            row["sub_scores"] = parts[code]
        candidates.append(row)
    return candidates, len(combined)


def _estimate_order(code, day, desired, held, quote, balance, costs):
    """Apply lot, capacity and cash constraints to the net trade, in that order."""
    rule = rule_for(code, day)
    buy = desired > held
    requested = rule.round_buy(desired - held) if buy else rule.round_sell(held - desired, held)
    cents = quote["cents"]
    lo, hi = price_bounds(cents / 100, 1, rule.limit_pct)
    slip = Decimal(str(costs["slippage_bps"])) / 10000
    price = slipped_price(cents, slip, costs["min_slippage_ticks"], buy, lo, hi)
    shares = requested
    notes = []
    if not requested and (not held or abs(desired - held) >= 1 - 1e-9):
        notes.append("不足交易单位")
    if shares and costs["max_participation"]:
        amount = quote["amount"]
        if not math.isfinite(amount) or amount <= 0:
            shares = 0
            notes.append("缺少有效成交额")
        else:
            cap = rule.capacity(amount * 1000 * costs["max_participation"], price)
            shares = min(shares, rule.round_buy(cap) if buy else rule.round_sell(cap, held))
            if shares < requested:
                notes.append("成交额限制")
    rate = costs["open_cost"] if buy else costs["close_cost"]
    if buy and shares:
        affordable = affordable_shares(rule, price, balance / 100, rate, costs["min_cost"])
        if affordable < shares:
            shares = affordable
            notes.append("现金限制")
    delta = shares if buy else -shares
    gross = round(price * 100) * shares
    fee = round(trade_fee(gross / 100, rate, costs["min_cost"]) * 100) if shares else 0
    if not buy and balance + gross < fee:
        notes.append("卖出所得与现金不足付费")
        shares = gross = fee = delta = 0
    balance += (-gross if buy else gross) - fee
    if quote["status"] != "正常":
        notes.append(quote["status"])
    order = dict(instrument=code, current_shares=held, target_shares=held + delta, delta_shares=delta,
                 action="买入" if delta > 0 else "卖出" if delta < 0 else "保持",
                 reference_price=cents / 100, estimated_price=price if shares else None,
                 estimated_value=gross / 100, estimated_fee=fee / 100, note=" · ".join(notes) or "正常")
    return order, balance, fee, abs(gross - shares * cents)


def _rebalance(rows, quotes, holdings, cash, day, costs, *, desired=None, risk=None):
    """Keep one ledger in cents for both empty and existing portfolios."""
    balance = round(cash * 100)
    market = sum(qty * quotes[c]["cents"] for c, qty in holdings.items() if c in quotes)
    equity = market + balance
    if equity > 2**53 - 1:
        raise ValueError("总资产超出可精确到分的范围")
    if equity <= 0:
        raise ValueError("可用现金与已估值持仓市值之和必须大于 0")
    if desired is None:
        desired = {r["instrument"]: equity / 100 * r["target_weight"] * float(r["ref_factor"]) / float(r["ref_close"])
                   for r in rows}
    if risk is not None:
        risk.cap_targets(desired, holdings, {c: q["cents"] / 100 for c, q in quotes.items()}, equity / 100, day)
    for code in sorted(holdings.keys() - desired.keys()):
        desired[code] = 0
    # Stable sort preserves the backtest's priority within each side.
    codes = sorted(desired, key=lambda c: desired[c] > holdings.get(c, 0))
    orders = {}
    unpriced = []
    invested = fees = slippage = 0
    for code in codes:
        held = holdings.get(code, 0)
        if code not in quotes:
            warning = "缺少有效价格，保留原持仓，未计入预算，请人工核对"
            unpriced.append(dict(instrument=code, shares=held, warning=warning))
            orders[code] = dict(action="警告", instrument=code, current_shares=held, target_shares=held,
                                delta_shares=0, reference_price=None, estimated_price=None,
                                estimated_value=0, estimated_fee=0, note=warning)
            continue
        order, balance, fee, slip = _estimate_order(code, day, desired[code], held, quotes[code], balance, costs)
        orders[code] = order
        fees += fee
        slippage += slip
        invested += order["target_shares"] * quotes[code]["cents"]

    summary = dict(input_cash=cash, positions_market_value=market / 100, total_budget=equity / 100,
                   estimated_invested=invested / 100, estimated_fees=fees / 100,
                   estimated_slippage=slippage / 100, estimated_cash_left=balance / 100,
                   selected_count=len(rows), has_positions=bool(holdings),
                   tradable_count=sum(orders[r["instrument"]]["target_shares"] > 0 for r in rows))
    return orders, unpriced, summary


def generate_signals(data: Path, *, universe=None, requested_date=None, topk=None, cash=100_000.0,
                     exposure=None, strategy=None, params=None, strategy_specs=None, config_path=None,
                     case_key=None, positions=None, trading_overrides=None, interval=None,
                     backtest_case=None, signal_risk=None, pure=False) -> dict:
    """pure=True returns a capital-free signal: targets carry weights and reference prices only."""
    data = Path(data)
    if pure and (positions or cash != 100_000.0):
        raise ValueError("纯信号模式不接受资金或持仓")
    if type(cash) not in (int, float) or not 0 <= cash <= (2**53 - 1) / 100:
        raise ValueError("可用资金必须是能精确到分的非负有限数")
    cash = round_fee(cash)
    holdings = {p["instrument"]: p["shares"] for p in parse_positions(positions)}
    dates = resolve_dates(data, requested_date)
    signal = pd.Timestamp(dates["signal_date"])
    execution = pd.Timestamp(dates["execution_date"])
    if backtest_case is None:
        case, key = build_case(universe=universe, topk=topk, exposure=exposure, strategy=strategy,
                               params=params, strategy_specs=strategy_specs, config_path=config_path,
                               case_key=case_key, signal_risk=signal_risk)
    else:
        case, key = backtest_case
    if interval is None:
        interval = case.interval
    if type(interval) is not int or not 1 <= interval <= 2**31 - 1:
        raise ValueError("调仓间隔必须为正整数")
    if not (data / "instruments" / f"{case.universe}.txt").is_file():
        raise ValueError(f"股票池缺失，找不到 instruments/{case.universe}.txt")
    if max([*(s.history for s in case.signals), signal_risk_history(getattr(case, "signal_risk", None))]) > dates["signal_index"]:
        raise ValueError(f"{signal.date()} 之前没有足够的历史交易日预热")
    costs = trading_options(trading_overrides or {})
    fields = [PREVIOUS]
    if costs["max_participation"]:
        fields.append("$amount")
    initialize(provider_uri=str(data.resolve()))
    members, samples, history = load_inputs(case, [signal], interval, fields)
    if signal not in samples.index:
        raise ValueError(f"{case.universe} 在 {signal.date()} 缺少成分行情")
    sample = samples.loc[signal]
    members = {code for code, spans in members.items() if any(start <= signal <= end for start, end in spans)}
    if not members.issuperset(sample.index):
        raise ValueError("行情包含股票池之外的证券")
    allocation_info = {}
    if history is not None:
        case, event = allocate(case, history)
        allocation_info = dict(allocation=case.allocation, allocation_detail=event)
    scores = []
    risk_log = []
    bm_ma = load_benchmark_ma(getattr(case, "signal_risk", None), [signal])
    rows, _ = rank_portfolio(
        case, sample, signal, execution, scores_out=scores,
        benchmark_ma_info=bm_ma.get(signal), risk_out=risk_log,
    )
    weights = {r["instrument"]: r["target_weight"] for r in rows}
    quotes = _quotes(sample, signal.date())
    missing = sorted(members - quotes.keys())
    invalid = sorted(weights.keys() - quotes.keys())
    if invalid:
        raise ValueError(f"入选证券缺少有效价格或复权因子，无法估值：{', '.join(invalid)}")
    candidates, scored = _candidates(case, scores, quotes, weights)
    coverage = dict(universe_count=len(members), valid_price_count=len(quotes),
                    missing_price_count=len(missing), missing_price_codes=missing[:30],
                    valid_score_count=scored, missing_score_count=len(quotes) - scored)
    if pure:
        targets = []
        for row, pick in zip(candidates, rows):
            code = row["instrument"]
            targets.append(dict(row, ref_close=float(pick["ref_close"]), ref_factor=float(pick["ref_factor"]),
                                target_weight=weights[code], note=row["status"]))
        meta = [dict(name=s.name, weight=s.weight, count=s.args.count,
                     params={k: v for k, v in vars(s.args).items() if k != "count"}) for s in case.signals]
        return dict(snapshot=data.resolve().name, pure=True, universe=case.universe,
                    universe_label=UNIVERSES[case.universe], case_key=key, interval=interval,
                    exposure=case.exposure, topk=max(s.args.count for s in case.signals),
                    multi_strategy=len(meta) > 1, strategies=meta, trading=costs, **dates, coverage=coverage, **allocation_info,
                    signal_risk=getattr(case, "signal_risk", None),
                    signal_risk_detail=risk_log[0] if risk_log else None,
                    summary=dict(selected_count=len(rows)), targets=targets, candidates=candidates)

    extra = sorted(holdings.keys() - members)
    if extra:
        frame = D.features(extra, ["$close", "$factor", *fields], signal, signal, freq="day")
        if not frame.empty:
            quotes.update(_quotes(frame.droplevel("datetime"), signal.date()))

    orders, unpriced, summary = _rebalance(rows, quotes, holdings, cash, execution.date(), costs)
    targets = []
    for row, pick in zip(candidates, rows):
        code = row["instrument"]
        order = orders[code]
        value = order["target_shares"] * quotes[code]["cents"] / 100
        targets.append(dict(row, ref_close=float(pick["ref_close"]), ref_factor=float(pick["ref_factor"]),
                            target_weight=weights[code], actual_weight=value / summary["total_budget"],
                            target_shares=order["target_shares"], estimated_value=value,
                            estimated_price=order["estimated_price"], estimated_fee=order["estimated_fee"],
                            note=order["note"]))
    priority = {"卖出": 0, "买入": 1, "保持": 2, "警告": 3}
    rebalance = sorted(orders.values(), key=lambda o: priority[o["action"]]) if holdings else []
    meta = [dict(name=s.name, weight=s.weight, count=s.args.count,
                 params={k: v for k, v in vars(s.args).items() if k != "count"}) for s in case.signals]
    return dict(snapshot=data.resolve().name, universe=case.universe, universe_label=UNIVERSES[case.universe],
                case_key=key, interval=interval, exposure=case.exposure, topk=max(s.args.count for s in case.signals),
                multi_strategy=len(meta) > 1, strategies=meta, trading=costs, **dates, coverage=coverage, **allocation_info,
                signal_risk=getattr(case, "signal_risk", None),
                signal_risk_detail=risk_log[0] if risk_log else None,
                summary=summary, targets=targets, rebalance_orders=rebalance, unpriced_positions=unpriced,
                candidates=candidates)


def export_signals_csv(result: dict, path: Path) -> Path:
    """Export target portfolio (or rebalance orders if present) to UTF-8 CSV."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if result.get("rebalance_orders"):
        fieldnames = [
            "action", "instrument", "current_shares", "target_shares",
            "delta_shares", "reference_price", "estimated_price", "estimated_value", "estimated_fee", "note",
        ]
        rows = result["rebalance_orders"]
    else:
        fieldnames = [
            "rank", "instrument", "score", "target_weight", "actual_weight",
            "reference_price", "estimated_price", "daily_change", "target_shares", "estimated_value",
            "estimated_fee", "note",
        ]
        rows = result["targets"]
    context = {k: result[k] for k in ("snapshot", "signal_date", "execution_date", "execution_date_estimated")}
    context["unpriced_holdings"] = bool(result.get("unpriced_positions"))
    fieldnames = [*context, *fieldnames]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({**context, **row} for row in rows)
    return path
