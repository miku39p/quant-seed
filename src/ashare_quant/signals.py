"""Daily stock selection, target portfolio sizing, and rebalance order generation."""

from __future__ import annotations

import csv
import json
import math
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import qlib
from jsonschema import Draft202012Validator
from qlib.constant import REG_CN
from qlib.data import D
from qlib.data.data import ExpressionD

from . import strategies
from .config import Case, Signal, UNIVERSES, parse_config, trading_options
from .rules import price_bounds, round_fee, rule_for

INSTRUMENT_RE = re.compile(r"^(?:SH|SZ|BJ)\d{6}$")
MAX_SIGNAL_STRATEGIES = 8


def _read_calendar(path: Path) -> list[date]:
    if not path.is_file():
        return []
    days = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        text = raw.strip()
        if not text:
            continue
        days.append(date.fromisoformat(text))
    if any(b <= a for a, b in zip(days, days[1:])):
        raise ValueError(f"{path} 交易日历必须严格递增且无重复")
    return days


def resolve_dates(data: Path, requested: str | date | None = None) -> dict:
    """Resolve signal_date (snapping non-trading days to prior trading day) and next execution_date."""
    cal_path = data / "calendars/day.txt"
    days = _read_calendar(cal_path)
    if not days:
        raise ValueError(f"{data} 缺少有效交易日历 calendars/day.txt")

    if requested is None or requested == "":
        req_day = days[-1]
    elif isinstance(requested, date):
        req_day = requested
    elif isinstance(requested, str):
        try:
            req_day = date.fromisoformat(requested.strip())
            if requested.strip() != req_day.isoformat():
                raise ValueError
        except ValueError as exc:
            raise ValueError("信号日期格式应为 YYYY-MM-DD") from exc
    else:
        raise ValueError("信号日期格式应为 YYYY-MM-DD")

    if req_day < days[0]:
        raise ValueError(f"信号日期 {req_day.isoformat()} 早于本地行情起始日 {days[0].isoformat()}")

    # Snap to latest trading day <= req_day
    idx = 0
    for i, d in enumerate(days):
        if d <= req_day:
            idx = i
        else:
            break
    signal_day = days[idx]
    snapped = signal_day != req_day

    # Determine next execution_date
    exec_day = None
    exec_estimated = False
    if idx + 1 < len(days):
        exec_day = days[idx + 1]
    else:
        future_days = _read_calendar(data / "calendars/day_future.txt")
        for d in future_days:
            if d > signal_day:
                exec_day = d
                break
    if exec_day is None:
        # Fallback to next weekday if beyond both calendars
        candidate = signal_day + timedelta(days=1)
        while candidate.weekday() >= 5:
            candidate += timedelta(days=1)
        exec_day = candidate
        exec_estimated = True

    return {
        "calendar_first": days[0].isoformat(),
        "calendar_last": days[-1].isoformat(),
        "requested_date": req_day.isoformat(),
        "signal_date": signal_day.isoformat(),
        "signal_index": idx,
        "date_snapped": snapped,
        "execution_date": exec_day.isoformat(),
        "execution_date_estimated": exec_estimated,
    }


def validate_expressions(fields: list[str]) -> None:
    """Reject any Qlib expression that requires future data."""
    for field in fields:
        _, future = ExpressionD.get_expression_instance(field).get_extended_window_size()
        if future != 0:
            raise ValueError(f"信号表达式引用未来数据，禁止生成信号，{field}")


def _validate_strategy_item(item: dict, default_count: int, path: str) -> Signal:
    if not isinstance(item, dict):
        raise ValueError(f"{path} 必须是对象")
    name = item.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError(f"{path}.name 缺少策略名称")
    try:
        cls = strategies.load(name)
    except (ValueError, ImportError, AttributeError) as exc:
        raise ValueError(f"{path}.name  {exc}") from exc

    weight = item.get("weight", 1.0)
    if type(weight) not in (int, float) or not math.isfinite(weight) or not (0 < float(weight) <= 1):
        raise ValueError(f"{path}.weight 必须在 (0, 1] 之间")

    count = item.get("count", default_count)
    if type(count) is not int or count < 1:
        raise ValueError(f"{path}.count 必须为正整数")

    params = item.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError(f"{path}.params 必须是对象")

    # Fill defaults from strategy json metadata if missing? No—require valid params or fill defaults cleanly.
    meta_path = Path(strategies.__file__).parent / f"{name}.json"
    meta_defaults = {}
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        for pkey, pinfo in meta.get("parameters", {}).items():
            if "default" in pinfo:
                meta_defaults[pkey] = pinfo["default"]
    merged_params = {**meta_defaults, **params}

    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": list(cls.parameters),
        "properties": cls.parameters,
    }
    err = next(Draft202012Validator(schema).iter_errors(merged_params), None)
    if err:
        raise ValueError(f"{path}.params{err.json_path[1:]}  {err.message}")

    args = SimpleNamespace(count=count, **merged_params)
    try:
        history = cls.history(args)
    except ValueError as exc:
        raise ValueError(f"{path}.params  {exc}") from exc
    return Signal(name, float(weight), cls, args, history)


def build_case(
    *,
    universe: str = "csi300",
    topk: int = 10,
    exposure: float = 1.0,
    strategy: str | None = None,
    params: dict | None = None,
    strategy_specs: list[dict] | None = None,
    config_path: Path | None = None,
    case_key: str | None = None,
) -> tuple[Case, list[dict]]:
    """Build a validated Case (matching config.py / portfolio.py) from CLI, API, or config JSON."""
    if config_path is not None:
        raw = Path(config_path).read_text(encoding="utf-8")
        doc, cases = parse_config(raw)
        if case_key is not None:
            if case_key not in cases:
                raise ValueError(f"配置文件中找不到方案 {case_key}，可选：{', '.join(cases)}")
            chosen_key = case_key
        else:
            chosen_key = next(iter(cases))
        case = cases[chosen_key]
        if universe and universe != case.universe:
            if universe not in UNIVERSES:
                raise ValueError(f"未知股票池 {universe}")
            case = Case(universe=universe, exposure=case.exposure, interval=case.interval, signals=case.signals)
        meta = [
            {
                "name": s.name,
                "weight": s.weight,
                "count": s.args.count,
                "params": {k: v for k, v in vars(s.args).items() if k != "count"},
            }
            for s in case.signals
        ]
        return case, meta

    if universe not in UNIVERSES:
        raise ValueError(f"未知股票池 {universe}，可选：{', '.join(UNIVERSES)}")
    if type(topk) is not int or topk < 1 or topk > 500:
        raise ValueError("选股数量 topk 必须为 1 到 500 之间的整数")
    if type(exposure) not in (int, float) or not math.isfinite(exposure) or not (0 < float(exposure) <= 1):
        raise ValueError("仓位比例 exposure 必须在 (0, 1] 之间")

    if strategy_specs:
        if not isinstance(strategy_specs, list) or not (1 <= len(strategy_specs) <= MAX_SIGNAL_STRATEGIES):
            raise ValueError(f"策略数量必须在 1 到 {MAX_SIGNAL_STRATEGIES} 之间")
        signals = tuple(
            _validate_strategy_item(item, topk, f"strategies[{i}]")
            for i, item in enumerate(strategy_specs)
        )
        weight_sum = math.fsum(s.weight for s in signals)
        if abs(weight_sum - 1.0) > 1e-6:
            raise ValueError(f"多策略权重之和必须为 1（当前为 {weight_sum:.4f}）")
    else:
        strat_name = strategy or "momentum"
        signals = (
            _validate_strategy_item(
                {"name": strat_name, "weight": 1.0, "count": topk, "params": params or {}},
                topk,
                "strategies[0]",
            ),
        )

    case = Case(universe=universe, exposure=float(exposure), interval=1, signals=signals)
    meta = [
        {
            "name": s.name,
            "weight": s.weight,
            "count": s.args.count,
            "params": {k: v for k, v in vars(s.args).items() if k != "count"},
        }
        for s in signals
    ]
    return case, meta


def parse_positions(raw) -> list[dict]:
    """Parse current holdings from a list of dicts, JSON string, or plain text lines."""
    if raw is None or raw == "" or raw == []:
        return []
    merged: dict[str, int] = defaultdict(int)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith("[") or text.startswith("{"):
            parsed = json.loads(text)
            return parse_positions(parsed)
        tokens = [line.strip() for line in re.split(r"[\r\n;]+", text) if line.strip()]
        # Also support single-line comma-separated SH600519:100,SZ000001:500
        expanded = []
        for tok in tokens:
            if ":" in tok and "," in tok:
                expanded.extend(part.strip() for part in tok.split(",") if part.strip())
            else:
                expanded.append(tok)
        for idx, line in enumerate(expanded, 1):
            parts = [p for p in re.split(r"[\s,:=]+", line) if p]
            if len(parts) != 2:
                raise ValueError(f"第 {idx} 行持仓格式无效：{line!r}（示例：SH600519 100）")
            code, qty_str = parts[0].upper(), parts[1]
            if not INSTRUMENT_RE.match(code):
                raise ValueError(f"第 {idx} 行证券代码无效：{code}（示例：SH600519、SZ000001）")
            try:
                qty = int(qty_str)
            except ValueError as exc:
                raise ValueError(f"第 {idx} 行股数必须为整数：{qty_str}") from exc
            if qty < 0:
                raise ValueError(f"第 {idx} 行股数不能为负数：{qty}")
            if qty > 0:
                merged[code] += qty
    elif isinstance(raw, list):
        for idx, item in enumerate(raw, 1):
            if not isinstance(item, dict):
                raise ValueError(f"持仓第 {idx} 项必须是对象")
            code = str(item.get("instrument", "")).strip().upper()
            if not INSTRUMENT_RE.match(code):
                raise ValueError(f"持仓第 {idx} 项证券代码无效：{code}")
            qty = item.get("shares")
            if type(qty) is not int or qty < 0:
                raise ValueError(f"持仓第 {idx} 项股数必须为非负整数")
            if qty > 0:
                merged[code] += qty
    elif isinstance(raw, dict):
        for code, qty in raw.items():
            code_u = str(code).strip().upper()
            if not INSTRUMENT_RE.match(code_u):
                raise ValueError(f"证券代码无效：{code_u}")
            if type(qty) is not int or qty < 0:
                raise ValueError(f"{code_u} 的股数必须为非负整数")
            if qty > 0:
                merged[code_u] += qty
    else:
        raise ValueError("持仓参数格式无效")

    return [{"instrument": code, "shares": merged[code]} for code in sorted(merged)]


def _slippage_price(raw_close: float, slippage_bps: float, min_ticks: int, *, side: str) -> float:
    cents = round(raw_close * 100)
    slip = Decimal(str(slippage_bps)) / 10000
    ticks = int((cents * slip).to_integral_value(rounding=ROUND_HALF_UP))
    if slippage_bps > 0:
        ticks = max(ticks, min_ticks)
    if side == "buy":
        return (cents + ticks) / 100.0
    return max(1, cents - ticks) / 100.0


def _estimate_fee(amount_cny: float, rate: float, min_cost: float) -> float:
    if amount_cny <= 0:
        return 0.0
    return round_fee(max(amount_cny * rate, min_cost))


def _fit_buy_shares(
    rule,
    desired_shares: float,
    est_buy_price: float,
    budget_cap: float,
    open_cost: float,
    min_cost: float,
) -> tuple[int, float]:
    """Round buy quantity to valid board lot so estimated spend + fee never exceeds budget_cap."""
    if budget_cap <= 0 or est_buy_price <= 0:
        return 0, 0.0
    max_by_cash = budget_cap / est_buy_price
    shares = rule.round_buy(min(desired_shares, max_by_cash))
    while shares > 0:
        cost_val = round(shares * est_buy_price, 2)
        fee = _estimate_fee(cost_val, open_cost, min_cost)
        if cost_val + fee <= budget_cap + 1e-9:
            return shares, fee
        next_shares = shares - rule.step
        shares = next_shares if next_shares >= rule.minimum else 0
    return 0, 0.0


def _limit_status(code: str, signal_day: date, raw_close: float, prev_adj: float, factor: float) -> str:
    if not (math.isfinite(prev_adj) and prev_adj > 0 and math.isfinite(factor) and factor > 0):
        return "正常"
    try:
        rule = rule_for(code, signal_day)
        lo_adj, hi_adj = price_bounds(prev_adj, factor, rule.limit_pct)
    except ValueError:
        return "正常"
    lo_raw = round(lo_adj / factor, 2)
    hi_raw = round(hi_adj / factor, 2)
    if raw_close >= hi_raw - 1e-6:
        return "当日涨停提示"
    if raw_close <= lo_raw + 1e-6:
        return "当日跌停提示"
    return "正常"


def generate_signals(
    data: Path,
    *,
    universe: str = "csi300",
    requested_date: str | date | None = None,
    topk: int = 10,
    cash: float = 100_000.0,
    exposure: float = 1.0,
    strategy: str | None = None,
    params: dict | None = None,
    strategy_specs: list[dict] | None = None,
    config_path: Path | None = None,
    case_key: str | None = None,
    positions=None,
    trading_overrides: dict | None = None,
) -> dict:
    """Compute daily stock candidates, target portfolio, and optional rebalance orders."""
    data = Path(data)
    if type(cash) not in (int, float) or not math.isfinite(cash) or cash < 0:
        raise ValueError("可用资金必须为非负有限数")
    parsed_positions = parse_positions(positions)
    if cash == 0 and not parsed_positions:
        raise ValueError("未提供持仓时，资金必须大于 0")

    dates = resolve_dates(data, requested_date)
    signal_day = date.fromisoformat(dates["signal_date"])
    exec_day = date.fromisoformat(dates["execution_date"])
    signal_ts = pd.Timestamp(signal_day)

    case, strat_meta = build_case(
        universe=universe,
        topk=topk,
        exposure=exposure,
        strategy=strategy,
        params=params,
        strategy_specs=strategy_specs,
        config_path=config_path,
        case_key=case_key,
    )
    if not (data / "instruments" / f"{case.universe}.txt").is_file():
        raise ValueError(f"股票池缺失，找不到 instruments/{case.universe}.txt")

    needed_history = max(s.history for s in case.signals)
    if needed_history > dates["signal_index"]:
        raise ValueError(
            f"{dates['signal_date']} 之前仅有 {dates['signal_index']} 个历史交易日，不足以预热策略（需要 {needed_history} 天）"
        )

    costs = trading_options(trading_overrides or {})

    # Collect & validate expressions against lookahead
    fields = ["$close", "$factor", "Ref($close, 1)"]
    for sig in case.signals:
        fields.extend(sig.model.fields(sig.args).values())
    fields = list(dict.fromkeys(fields))

    qlib.init(provider_uri=str(data.resolve()), region=REG_CN, kernels=1, logging_level=40)
    validate_expressions(fields)

    # Load historical constituents as of signal_date
    members = D.list_instruments(D.instruments(case.universe), signal_ts, signal_ts)
    if not members:
        raise ValueError(f"{case.universe} 在 {dates['signal_date']} 无历史成分")
    members_today = {
        code for code, spans in members.items()
        if any(start <= signal_ts <= end for start, end in spans)
    }
    if not members_today:
        raise ValueError(f"{case.universe} 在 {dates['signal_date']} 无有效成分")

    chunks = []
    codes = sorted(members_today)
    for offset in range(0, len(codes), 500):
        spans = {code: members[code] for code in codes[offset:offset + 500]}
        df = D.features(spans, fields, signal_ts, signal_ts, freq="day")
        if not df.empty:
            chunks.append(df.loc[df.index.get_level_values("datetime") == signal_ts])

    if not chunks:
        raise ValueError(f"{case.universe} 在 {dates['signal_date']} 缺少成分行情")
    samples = pd.concat(chunks)
    samples = samples.loc[~samples.index.duplicated()].swaplevel().sort_index()
    if signal_ts not in samples.index:
        raise ValueError(f"{case.universe} 在 {dates['signal_date']} 缺少成分行情")
    sample = samples.loc[signal_ts]

    # Quote quality & real unadjusted close prices
    adj_close = sample["$close"].astype(float)
    factor = sample["$factor"].astype(float)
    prev_close = sample["Ref($close, 1)"].astype(float)
    valid_price_mask = (
        np.isfinite(adj_close) & (adj_close > 0)
        & np.isfinite(factor) & (factor > 0)
    )
    valid_codes = sorted(sample.index[valid_price_mask])
    missing_price_codes = sorted(members_today.difference(valid_codes))

    raw_prices: dict[str, float] = {}
    daily_changes: dict[str, float | None] = {}
    limit_flags: dict[str, str] = {}
    for code in valid_codes:
        c = float(adj_close.at[code])
        f = float(factor.at[code])
        p = float(prev_close.at[code])
        raw = round(c / f, 2)
        raw_prices[code] = raw
        daily_changes[code] = float(c / p - 1.0) if (math.isfinite(p) and p > 0) else None
        limit_flags[code] = _limit_status(code, signal_day, raw, p, f)

    valid_sample = sample.loc[valid_codes]

    # Evaluate each sub-strategy on valid_sample (exact parity with portfolio.rank_portfolio)
    sub_scores_by_code: dict[str, dict[str, float]] = defaultdict(dict)
    sub_zscores_by_code: dict[str, list[tuple[float, float]]] = defaultdict(list)
    weights_by_code: dict[str, list[float]] = defaultdict(list)
    scored_union: set[str] = set()

    for i, sig in enumerate(case.signals):
        sig_fields = {"close": "$close", **sig.model.fields(sig.args)}
        frame = valid_sample[list(sig_fields.values())].copy()
        frame.columns = list(sig_fields)
        scores_series = sig.model.score(frame, sig.args).reindex(frame.index)
        finite_mask = np.isfinite(scores_series)
        ranked = frame.assign(score=scores_series).loc[finite_mask]
        if len(ranked) < sig.args.count:
            raise ValueError(
                f"{dates['signal_date']} 策略 {sig.name} 有效打分仅 {len(ranked)} 只，不足以选出 {sig.args.count} 只"
            )
        scored_union.update(ranked.index)

        label = sig.name if sum(1 for s in case.signals if s.name == sig.name) == 1 else f"{sig.name}#{i + 1}"
        vals = ranked["score"].astype(float)
        std = float(vals.std(ddof=0))
        mean = float(vals.mean())
        for code, sc in vals.items():
            sub_scores_by_code[code][label] = float(sc)
            z = (float(sc) - mean) / std if std > 1e-12 else 0.0
            sub_zscores_by_code[code].append((sig.weight, z))

        picks = ranked.sort_index().nlargest(sig.args.count, "score")
        share = case.exposure * sig.weight / sig.args.count
        for code in picks.index:
            weights_by_code[code].append(share)

    valid_score_count = len(scored_union)
    missing_score_count = len(valid_codes) - valid_score_count

    multi_strategy = len(case.signals) > 1

    def _display_score(code: str) -> float:
        if not multi_strategy:
            return next(iter(sub_scores_by_code[code].values()))
        parts = sub_zscores_by_code.get(code, [])
        if not parts:
            return float("-inf")
        return math.fsum(w * z for w, z in parts)

    target_weights = {code: math.fsum(vals) for code, vals in weights_by_code.items()}
    if multi_strategy:
        target_codes = sorted(target_weights, key=lambda c: (-target_weights[c], -_display_score(c), c))
    else:
        target_codes = sorted(target_weights, key=lambda c: (-_display_score(c), c))

    # Load prices for any held positions outside valid_codes
    held_map = {item["instrument"]: item["shares"] for item in parsed_positions}
    extra_held = sorted(set(held_map).difference(raw_prices))
    unpriced_positions: list[dict] = []
    if extra_held:
        extra_df = D.features(extra_held, ["$close", "$factor", "Ref($close, 1)"], signal_ts, signal_ts, freq="day")
        if not extra_df.empty:
            extra_df = extra_df.loc[extra_df.index.get_level_values("datetime") == signal_ts]
            if not extra_df.empty:
                extra_slice = extra_df.swaplevel().loc[signal_ts]
                for code in extra_held:
                    if code in extra_slice.index:
                        c = float(extra_slice.at[code, "$close"])
                        f = float(extra_slice.at[code, "$factor"])
                        p = float(extra_slice.at[code, "Ref($close, 1)"])
                        if math.isfinite(c) and c > 0 and math.isfinite(f) and f > 0:
                            raw_prices[code] = round(c / f, 2)
                            daily_changes[code] = float(c / p - 1.0) if (math.isfinite(p) and p > 0) else None
                            limit_flags[code] = _limit_status(code, signal_day, raw_prices[code], p, f)
    for code, shares in sorted(held_map.items()):
        if code not in raw_prices:
            unpriced_positions.append({
                "instrument": code,
                "shares": shares,
                "warning": "缺少信号日有效价格，无法估值与可靠定价",
            })

    positions_market_value = round(
        math.fsum(shares * raw_prices[code] for code, shares in held_map.items() if code in raw_prices),
        2,
    )
    total_equity = round(float(cash) + positions_market_value, 2)
    if total_equity <= 0:
        raise ValueError("总资产（可用现金 + 已估值持仓市值）必须大于 0")

    # Size target portfolio & optional rebalance orders
    open_cost = costs["open_cost"]
    close_cost = costs["close_cost"]
    min_cost = costs["min_cost"]
    slip_bps = costs["slippage_bps"]
    min_ticks = costs["min_slippage_ticks"]

    rebalance_orders: list[dict] = []
    targets_output: list[dict] = []

    if parsed_positions:
        # Rebalance mode: sell first, then buy
        # 1. Compute ideal target shares for each target stock
        ideal_shares: dict[str, int] = {}
        for code in target_codes:
            rule = rule_for(code, exec_day)
            est_buy_px = _slippage_price(raw_prices[code], slip_bps, min_ticks, side="buy")
            budget = total_equity * target_weights[code]
            sh, _ = _fit_buy_shares(rule, budget / est_buy_px, est_buy_px, budget, open_cost, min_cost)
            ideal_shares[code] = sh

        available_cash = float(cash)
        total_sell_fees = 0.0
        total_buy_fees = 0.0
        final_shares: dict[str, int] = {}

        # 2. Process sells first (full exits for non-targets + trims for overweight targets)
        sell_candidates = sorted(set(held_map) - set(target_codes)) + [
            code for code in target_codes if code in held_map and held_map[code] > ideal_shares[code]
        ]
        for code in sell_candidates:
            held = held_map[code]
            if code not in raw_prices:
                rebalance_orders.append({
                    "action": "警告",
                    "instrument": code,
                    "current_shares": held,
                    "target_shares": 0 if code not in target_weights else held,
                    "delta_shares": 0,
                    "reference_price": None,
                    "estimated_value": 0.0,
                    "estimated_fee": 0.0,
                    "note": "缺少信号日有效价格，需人工核对",
                })
                continue
            rule = rule_for(code, exec_day)
            desired_target = ideal_shares.get(code, 0)
            desired_sell = held - desired_target
            sell_qty = rule.round_sell(desired_sell, held)
            if sell_qty <= 0:
                final_shares[code] = held
                continue
            raw_px = raw_prices[code]
            est_sell_px = _slippage_price(raw_px, slip_bps, min_ticks, side="sell")
            est_val = round(sell_qty * raw_px, 2)
            est_sell_gross = round(sell_qty * est_sell_px, 2)
            fee = _estimate_fee(est_sell_gross, close_cost, min_cost)
            proceeds = max(est_sell_gross - fee, 0.0)
            available_cash = round(available_cash + proceeds, 2)
            total_sell_fees = round(total_sell_fees + fee, 2)
            after_qty = held - sell_qty
            final_shares[code] = after_qty
            note = "清仓" if after_qty == 0 else "减仓"
            if limit_flags.get(code) == "当日跌停提示":
                note = f"{note} · 当日跌停提示"
            rebalance_orders.append({
                "action": "卖出",
                "instrument": code,
                "current_shares": held,
                "target_shares": after_qty,
                "delta_shares": -sell_qty,
                "reference_price": raw_px,
                "estimated_value": est_val,
                "estimated_fee": fee,
                "note": note,
            })

        # 3. Process buys in target rank order
        for rank, code in enumerate(target_codes, 1):
            held = held_map.get(code, 0)
            raw_px = raw_prices[code]
            est_buy_px = _slippage_price(raw_px, slip_bps, min_ticks, side="buy")
            rule = rule_for(code, exec_day)
            if code in final_shares:
                # Already trimmed or kept from sell step
                if final_shares[code] == held:
                    rebalance_orders.append({
                        "action": "保持",
                        "instrument": code,
                        "current_shares": held,
                        "target_shares": held,
                        "delta_shares": 0,
                        "reference_price": raw_px,
                        "estimated_value": round(held * raw_px, 2),
                        "estimated_fee": 0.0,
                        "note": "变动不足一手，保持原仓",
                    })
                continue

            desired_add = ideal_shares[code] - held
            if desired_add <= 0:
                final_shares[code] = held
                if held > 0:
                    rebalance_orders.append({
                        "action": "保持",
                        "instrument": code,
                        "current_shares": held,
                        "target_shares": held,
                        "delta_shares": 0,
                        "reference_price": raw_px,
                        "estimated_value": round(held * raw_px, 2),
                        "estimated_fee": 0.0,
                        "note": "保持原仓",
                    })
                continue

            buy_qty, fee = _fit_buy_shares(rule, desired_add, est_buy_px, available_cash, open_cost, min_cost)
            if buy_qty > 0:
                est_spend = round(buy_qty * est_buy_px, 2)
                available_cash = round(available_cash - est_spend - fee, 2)
                total_buy_fees = round(total_buy_fees + fee, 2)
                after_qty = held + buy_qty
                final_shares[code] = after_qty
                note = "新建仓" if held == 0 else "加仓"
                if limit_flags.get(code) == "当日涨停提示":
                    note = f"{note} · 当日涨停提示"
                rebalance_orders.append({
                    "action": "买入",
                    "instrument": code,
                    "current_shares": held,
                    "target_shares": after_qty,
                    "delta_shares": buy_qty,
                    "reference_price": raw_px,
                    "estimated_value": round(buy_qty * raw_px, 2),
                    "estimated_fee": fee,
                    "note": note,
                })
            else:
                final_shares[code] = held
                if held > 0:
                    rebalance_orders.append({
                        "action": "保持",
                        "instrument": code,
                        "current_shares": held,
                        "target_shares": held,
                        "delta_shares": 0,
                        "reference_price": raw_px,
                        "estimated_value": round(held * raw_px, 2),
                        "estimated_fee": 0.0,
                        "note": "资金不足加仓最小手数",
                    })

        # Sort rebalance orders: 卖出 -> 买入 -> 保持 -> 警告
        order_priority = {"卖出": 0, "买入": 1, "保持": 2, "警告": 3}
        rank_map = {code: idx for idx, code in enumerate(target_codes, 1)}
        rebalance_orders.sort(
            key=lambda o: (
                order_priority[o["action"]],
                -o["estimated_value"] if o["action"] == "卖出" else rank_map.get(o["instrument"], 999999),
                o["instrument"],
            )
        )

        # Build target portfolio rows
        total_invested = 0.0
        tradable_count = 0
        for rank, code in enumerate(target_codes, 1):
            sh = final_shares.get(code, 0)
            raw_px = raw_prices[code]
            est_val = round(sh * raw_px, 2)
            total_invested = round(total_invested + est_val, 2)
            if sh > 0:
                tradable_count += 1
            note = limit_flags[code] if sh > 0 else "资金不足最小买入手数"
            row = {
                "rank": rank,
                "instrument": code,
                "score": round(_display_score(code), 6),
                "target_weight": round(target_weights[code], 6),
                "actual_weight": round(est_val / total_equity, 6) if total_equity > 0 else 0.0,
                "reference_price": raw_px,
                "daily_change": round(daily_changes[code], 6) if daily_changes[code] is not None else None,
                "target_shares": sh,
                "estimated_value": est_val,
                "estimated_fee": 0.0,
                "note": note,
            }
            if multi_strategy:
                row["sub_scores"] = {k: round(v, 6) for k, v in sub_scores_by_code[code].items()}
            targets_output.append(row)

        estimated_fees = round(total_sell_fees + total_buy_fees, 2)
        estimated_cash_left = max(round(available_cash, 2), 0.0)
    else:
        # Fresh cash mode
        remaining_cash = float(cash)
        total_invested = 0.0
        estimated_fees = 0.0
        tradable_count = 0

        for rank, code in enumerate(target_codes, 1):
            raw_px = raw_prices[code]
            est_buy_px = _slippage_price(raw_px, slip_bps, min_ticks, side="buy")
            rule = rule_for(code, exec_day)
            budget = min(total_equity * target_weights[code], remaining_cash)
            shares, fee = _fit_buy_shares(rule, budget / est_buy_px, est_buy_px, budget, open_cost, min_cost)
            est_val = round(shares * raw_px, 2)
            if shares > 0:
                est_spend = round(shares * est_buy_px, 2)
                remaining_cash = round(remaining_cash - est_spend - fee, 2)
                total_invested = round(total_invested + est_val, 2)
                estimated_fees = round(estimated_fees + fee, 2)
                tradable_count += 1
                note = limit_flags[code]
            else:
                note = "资金不足最小买入手数"

            row = {
                "rank": rank,
                "instrument": code,
                "score": round(_display_score(code), 6),
                "target_weight": round(target_weights[code], 6),
                "actual_weight": round(est_val / total_equity, 6) if total_equity > 0 else 0.0,
                "reference_price": raw_px,
                "daily_change": round(daily_changes[code], 6) if daily_changes[code] is not None else None,
                "target_shares": shares,
                "estimated_value": est_val,
                "estimated_fee": fee,
                "note": note,
            }
            if multi_strategy:
                row["sub_scores"] = {k: round(v, 6) for k, v in sub_scores_by_code[code].items()}
            targets_output.append(row)

        estimated_cash_left = max(round(float(cash) - total_invested - estimated_fees, 2), 0.0)

    # Candidate list: top max(topk * 2, 20)
    target_set = set(target_codes)
    candidate_limit = max(len(target_codes) + 10, topk * 2, 20)
    non_selected = sorted(
        scored_union - target_set,
        key=lambda c: (-_display_score(c), c),
    )
    candidate_codes = (target_codes + non_selected)[:candidate_limit]
    candidates_output = []
    for rank, code in enumerate(candidate_codes, 1):
        cand = {
            "rank": rank,
            "instrument": code,
            "score": round(_display_score(code), 6),
            "selected": code in target_set,
            "reference_price": raw_prices[code],
            "daily_change": round(daily_changes[code], 6) if daily_changes[code] is not None else None,
            "status": limit_flags[code],
        }
        if multi_strategy:
            cand["sub_scores"] = {k: round(v, 6) for k, v in sub_scores_by_code[code].items()}
        candidates_output.append(cand)

    return {
        "snapshot": data.resolve().name,
        "universe": case.universe,
        "universe_label": UNIVERSES[case.universe],
        "exposure": case.exposure,
        "topk": topk,
        "multi_strategy": multi_strategy,
        "strategies": strat_meta,
        "trading": costs,
        **dates,
        "coverage": {
            "universe_count": len(members_today),
            "valid_price_count": len(valid_codes),
            "missing_price_count": len(missing_price_codes),
            "valid_score_count": valid_score_count,
            "missing_score_count": missing_score_count,
            "missing_price_codes": missing_price_codes[:30],
        },
        "summary": {
            "input_cash": round(float(cash), 2),
            "positions_market_value": positions_market_value,
            "total_budget": total_equity,
            "estimated_invested": total_invested,
            "estimated_fees": estimated_fees,
            "estimated_cash_left": estimated_cash_left,
            "selected_count": len(targets_output),
            "tradable_count": tradable_count,
            "has_positions": bool(parsed_positions),
        },
        "targets": targets_output,
        "rebalance_orders": rebalance_orders,
        "unpriced_positions": unpriced_positions,
        "candidates": candidates_output,
    }


def export_signals_csv(result: dict, path: Path) -> Path:
    """Export target portfolio (or rebalance orders if present) to UTF-8 CSV."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if result["rebalance_orders"]:
        fieldnames = [
            "action", "instrument", "current_shares", "target_shares",
            "delta_shares", "reference_price", "estimated_value", "estimated_fee", "note",
        ]
        rows = result["rebalance_orders"]
    else:
        fieldnames = [
            "rank", "instrument", "score", "target_weight", "actual_weight",
            "reference_price", "daily_change", "target_shares", "estimated_value",
            "estimated_fee", "note",
        ]
        rows = result["targets"]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path
