"""Causal market regime identification and regime-conditioned factor/strategy analysis."""

import math
from bisect import bisect_left, bisect_right
from pathlib import Path

import numpy as np

from ..config import ANNUAL_DAYS, BENCHMARKS, DEFAULT_BENCHMARK, UNIVERSES, benchmark_code
from ..quality import calendar, quotes
from .factor import (
    DEFAULT_GROUPS,
    MAX_GROUPS,
    MIN_GROUPS,
    _Horizon,
    _blocks,
    _evaluate_horizon,
    _parse_iso_date,
    _resolve_score_specs,
    _safe_float,
    _score_matrices,
    _window,
)
from .labels import forward_returns, parse_horizons
from ..strategies._expressions import validate_expressions

REGIME_ORDER = ("bull", "bear", "sideways", "panic")
REGIME_LABELS = {
    "bull": "上涨",
    "bear": "下跌",
    "sideways": "震荡",
    "panic": "恐慌",
}
DEFAULT_MIN_SAMPLES = 20
MAX_REGIME_FACTORS = 5

DEFAULT_RULE_CONFIG = {
    "ma_window": 60,
    "vol_window": 20,
    "drawdown_window": 60,
    "bull_trend": 0.02,
    "bear_trend": 0.02,
    "panic_drawdown": 0.15,
    "panic_volatility": 0.30,
    "min_samples": DEFAULT_MIN_SAMPLES,
}

_INT_BOUNDS = {
    "ma_window": (5, 250, "趋势均线窗口"),
    "vol_window": (5, 120, "波动率窗口"),
    "drawdown_window": (5, 250, "回撤窗口"),
    "min_samples": (1, 250, "最小样本日数"),
}
_FLOAT_BOUNDS = {
    "bull_trend": (0.0, 0.5, "上涨趋势阈值"),
    "bear_trend": (0.0, 0.5, "下跌趋势阈值"),
    "panic_drawdown": (0.0, 0.8, "恐慌回撤阈值"),
    "panic_volatility": (0.0, 2.0, "恐慌年化波动阈值"),
}


def validate_rule_config(raw=None):
    """Validate and normalize market regime classification parameters."""
    if raw is None:
        return dict(DEFAULT_RULE_CONFIG)
    if not isinstance(raw, dict):
        raise ValueError("市场状态规则参数必须为对象")
    unknown = set(raw) - set(DEFAULT_RULE_CONFIG)
    if unknown:
        raise ValueError(f"市场状态规则包含不支持的参数：{', '.join(sorted(unknown))}")
    merged = DEFAULT_RULE_CONFIG | raw
    clean = {}
    for key, (lo, hi, label) in _INT_BOUNDS.items():
        val = merged[key]
        if type(val) is not int or not lo <= val <= hi:
            raise ValueError(f"{label}必须为 {lo} 至 {hi} 的整数")
        clean[key] = val
    for key, (lo, hi, label) in _FLOAT_BOUNDS.items():
        val = merged[key]
        if type(val) not in (int, float) or not math.isfinite(val):
            raise ValueError(f"{label}必须大于 {lo} 且不超过 {hi}")
        rounded = round(float(val), 6)
        if not lo < rounded <= hi:
            raise ValueError(f"{label}必须大于 {lo} 且不超过 {hi}")
        clean[key] = rounded
    return clean


def rule_warmup(config):
    """Minimum prior trading days required before signal day t to compute all indicators."""
    cfg = validate_rule_config(config)
    return max(cfg["ma_window"] - 1, cfg["vol_window"], cfg["drawdown_window"] - 1)


def _sample_note(count, min_samples):
    if count >= min_samples:
        return None
    if count == 0:
        return "无样本"
    return f"样本不足（{count} < {min_samples} 日）"


def _at_least(value, threshold):
    # Allow only floating-point noise at inclusive cutoffs, well below the
    # precision of rule parameters. Display rounding must not change a state.
    return value >= threshold or math.isclose(value, threshold, rel_tol=0.0, abs_tol=1e-14)


def _classify_slice(data, days, benchmark, left, right, config):
    """Strictly causal regime classification on days[left:right] using only closes <= day t."""
    warmup = rule_warmup(config)
    if left < warmup:
        earliest = days[warmup] if warmup < len(days) else None
        hint = f"，最早可用日期为 {earliest}" if earliest else ""
        raise ValueError(f"基准 {BENCHMARKS[benchmark]} 在 {days[left]} 之前不足 {warmup} 个交易日预热{hint}")

    base = left - warmup
    closes = quotes(data, benchmark, "close", base, right, len(days)).astype(np.float64)
    invalid = np.flatnonzero(~np.isfinite(closes) | (closes <= 0))
    if len(invalid):
        first_bad = days[base + int(invalid[0])]
        raise ValueError(f"基准 {BENCHMARKS[benchmark]} 在 {first_bad} 等 {len(invalid)} 个交易日缺少有效收盘价")

    ma_w = config["ma_window"]
    vol_w = config["vol_window"]
    dd_w = config["drawdown_window"]
    bull_t = config["bull_trend"]
    bear_t = config["bear_trend"]
    panic_dd = config["panic_drawdown"]
    panic_vol = config["panic_volatility"]
    sqrt_annual = math.sqrt(ANNUAL_DAYS)

    series = []
    for idx in range(left, right):
        pos = idx - base
        px = float(closes[pos])
        ma = float(np.mean(closes[pos - ma_w + 1 : pos + 1]))
        trend = (px - ma) / ma

        vol_slice = closes[pos - vol_w : pos + 1]
        daily_rets = vol_slice[1:] / vol_slice[:-1] - 1.0
        vol = float(np.std(daily_rets, ddof=1) * sqrt_annual)

        peak = float(np.max(closes[pos - dd_w + 1 : pos + 1]))
        drawdown = (px - peak) / peak

        if _at_least(-drawdown, panic_dd) or (_at_least(vol, panic_vol) and trend < 0.0):
            state = "panic"
        elif _at_least(trend, bull_t):
            state = "bull"
        elif _at_least(-trend, bear_t):
            state = "bear"
        else:
            state = "sideways"

        day_ret = (px / float(closes[pos - 1]) - 1.0) if pos > 0 else 0.0
        series.append({
            "date": days[idx],
            "close": _safe_float(px, 4),
            "daily_return": _safe_float(day_ret, 6),
            "state": state,
            "label": REGIME_LABELS[state],
            "trend": _safe_float(trend, 6),
            "volatility": _safe_float(vol, 6),
            "drawdown": _safe_float(drawdown, 6),
        })
    return series, warmup


def _rule_payload(benchmark, config, rule=None):
    base = {
        "id": None,
        "name": "默认四态规则",
        "description": "",
        "benchmark": benchmark,
        "benchmark_label": BENCHMARKS[benchmark],
        "effective_date": None,
        "config": dict(config),
    }
    if isinstance(rule, dict):
        for key in ("id", "name", "description", "effective_date"):
            if key in rule:
                base[key] = rule[key]
    return base


def classify_market(
    data,
    *,
    benchmark=DEFAULT_BENCHMARK,
    start,
    end,
    config=None,
    rule=None,
):
    """Classify every trading day in [start, end] strictly from signal-day known index closes."""
    data = Path(data)
    benchmark = benchmark_code(benchmark)
    cfg = validate_rule_config(config)
    start_s = _parse_iso_date(start, "开始日期")
    end_s = _parse_iso_date(end, "结束日期")
    if start_s > end_s:
        raise ValueError("开始日期不能晚于结束日期")

    days = calendar(data)
    if start_s < days[0] or end_s > days[-1]:
        raise ValueError(f"分析区间超出本地日历（{days[0]} 至 {days[-1]}）")
    left = bisect_left(days, start_s)
    right = bisect_right(days, end_s)
    if left >= right:
        raise ValueError("所选区间内无交易日")

    series, warmup = _classify_slice(data, days, benchmark, left, right, cfg)
    total = len(series)
    min_samples = cfg["min_samples"]

    segments = []
    for row in series:
        if segments and segments[-1]["state"] == row["state"]:
            seg = segments[-1]
            seg["end"] = row["date"]
            seg["days"] += 1
            seg["_nav"] *= 1.0 + (row["daily_return"] or 0.0)
        else:
            segments.append({
                "state": row["state"],
                "label": row["label"],
                "start": row["date"],
                "end": row["date"],
                "days": 1,
                "_nav": 1.0 + (row["daily_return"] or 0.0),
            })
    for seg in segments:
        seg["benchmark_return"] = _safe_float(seg.pop("_nav") - 1.0, 6)

    summary = {}
    for state in REGIME_ORDER:
        rows = [r for r in series if r["state"] == state]
        count = len(rows)
        episodes = sum(1 for seg in segments if seg["state"] == state)
        if count:
            comp_ret = float(np.prod([1.0 + (r["daily_return"] or 0.0) for r in rows]) - 1.0)
            avg_trend = float(np.mean([r["trend"] for r in rows]))
            avg_vol = float(np.mean([r["volatility"] for r in rows]))
            worst_dd = float(np.min([r["drawdown"] for r in rows]))
        else:
            comp_ret = avg_trend = avg_vol = worst_dd = None
        summary[state] = {
            "state": state,
            "label": REGIME_LABELS[state],
            "days": count,
            "ratio": _safe_float(count / total, 4),
            "episodes": episodes,
            "low_sample": count < min_samples,
            "sample_note": _sample_note(count, min_samples),
            "benchmark_return": _safe_float(comp_ret, 6),
            "avg_trend": _safe_float(avg_trend, 6),
            "avg_volatility": _safe_float(avg_vol, 6),
            "worst_drawdown": _safe_float(worst_dd, 6),
        }

    return {
        "snapshot": data.resolve().name,
        "benchmark": benchmark,
        "benchmark_label": BENCHMARKS[benchmark],
        "start": start_s,
        "end": end_s,
        "actual_start": series[0]["date"],
        "actual_end": series[-1]["date"],
        "trading_days": total,
        "warmup_days": warmup,
        "min_samples": min_samples,
        "causal_note": "每日状态仅使用截至当日收盘的指数历史行情，追加未来行情不会改变已有日期的状态。",
        "rule": _rule_payload(benchmark, cfg, rule),
        "latest": series[-1],
        "order": list(REGIME_ORDER),
        "summary": summary,
        "segments": segments,
        "series": series,
    }


def _parse_factor_item(item):
    if isinstance(item, str):
        key = item.strip()
        if not key:
            raise ValueError("请选择有效的因子或策略")
        return {"key": key, "params": None}
    if isinstance(item, dict):
        unknown = set(item) - {"key", "params"}
        if unknown:
            raise ValueError(f"因子项目包含不支持的字段：{', '.join(sorted(unknown))}")
        key = item.get("key")
        if not isinstance(key, str) or not key.strip():
            raise ValueError("请选择有效的因子或策略")
        return {"key": key.strip(), "params": item.get("params")}
    raise ValueError("因子项目格式无效")


def _compact_horizon(res, regime_days, factor_valid_days, total_constituent_days, min_samples):
    evaluated = res["evaluated_days"]
    quantiles = res["quantiles"]
    bottom = quantiles[0]["mean_return"] if quantiles else None
    top = quantiles[-1]["mean_return"] if quantiles else None
    return {
        "regime_days": regime_days,
        "evaluated_days": evaluated,
        "low_sample": evaluated < min_samples,
        "sample_note": _sample_note(evaluated, min_samples),
        "avg_n_stocks": res["avg_n_stocks"],
        "factor_valid_ratio": _safe_float(
            factor_valid_days / total_constituent_days if total_constituent_days else None, 4
        ),
        "coverage_ratio": res["paired_valid_ratio"] if total_constituent_days else None,
        "ic_mean": res["ic_mean"],
        "icir": res["icir"],
        "rank_ic_mean": res["rank_ic_mean"],
        "rank_ic_std": res["rank_ic_std"],
        "rank_icir": res["rank_icir"],
        "rank_ic_positive_ratio": res["rank_ic_positive_ratio"],
        "top_group_return": top,
        "bottom_group_return": bottom,
        "long_short_mean": res["long_short"]["mean_return"],
        "monotonicity": res["monotonicity"],
    }


def evaluate_factor_regimes(
    data,
    *,
    items,
    universe="csi300",
    benchmark=DEFAULT_BENCHMARK,
    start,
    end,
    horizon=5,
    groups=DEFAULT_GROUPS,
    config=None,
    rule=None,
):
    """Compare one or more factors' Rank IC, coverage and spread across market regimes."""
    data = Path(data)
    if not isinstance(items, (list, tuple)) or not items:
        raise ValueError("请至少选择一个因子或策略")
    if len(items) > MAX_REGIME_FACTORS:
        raise ValueError(f"一次最多对比 {MAX_REGIME_FACTORS} 个因子或策略")
    parsed = [_parse_factor_item(item) for item in items]
    if not isinstance(universe, str) or universe not in UNIVERSES:
        raise ValueError(f"不支持的股票池：{universe}")
    if type(groups) is not int or not (MIN_GROUPS <= groups <= MAX_GROUPS):
        raise ValueError(f"分组数量必须为 {MIN_GROUPS} 到 {MAX_GROUPS} 之间的整数")
    horizon_val, = parse_horizons([horizon])

    market = classify_market(data, benchmark=benchmark, start=start, end=end, config=config, rule=rule)
    min_samples = market["min_samples"]
    day_state = {row["date"]: row["state"] for row in market["series"]}

    days, spans, codes, left, right = _window(data, universe, start, end)
    n = len(parsed)
    overall_samples = [_Horizon(groups) for _ in range(n)]
    state_samples = [{s: _Horizon(groups) for s in REGIME_ORDER} for _ in range(n)]
    total_const_overall = 0
    total_const_state = {s: 0 for s in REGIME_ORDER}
    valid_overall = [0] * n
    valid_state = [{s: 0 for s in REGIME_ORDER} for _ in range(n)]
    specs, all_fields = _resolve_score_specs(days, left, parsed)
    metas = []
    for k, spec in enumerate(specs):
        meta = spec["meta"]
        label = meta["title"]
        if any(m["label"] == label for m in metas):
            label += f"（{k + 1}）"
        metas.append(dict(meta, label=label))
    entry_rule = None

    from .. import qlib_ops

    with qlib_ops.session(provider_uri=str(data.resolve())):
        validate_expressions(all_fields)
        for a, b, members in _blocks(spans, codes, left, right):
            labels = forward_returns(data, days, codes, a, b, (horizon_val,))
            entry_rule = labels.entry_rule
            block_dates = labels.signal_dates
            block_ret = labels.returns[horizon_val]
            total_const_overall += int(members.sum())
            state_rows = {s: [r for r, d in enumerate(block_dates) if day_state.get(d) == s] for s in REGIME_ORDER}
            for s, r_idx in state_rows.items():
                if r_idx:
                    total_const_state[s] += int(members[r_idx].sum())

            scored = _score_matrices(data, days, codes, spans, a, b, specs, validated=True)
            for k, (scores, _meta) in enumerate(scored):
                valid_overall[k] += int((members & np.isfinite(scores)).sum())
                overall_samples[k].add(block_dates, members, scores, block_ret)
                for s, r_idx in state_rows.items():
                    if not r_idx:
                        continue
                    sub_m = members[r_idx]
                    sub_s = scores[r_idx]
                    sub_r = block_ret[r_idx]
                    sub_d = [block_dates[r] for r in r_idx]
                    valid_state[k][s] += int((sub_m & np.isfinite(sub_s)).sum())
                    state_samples[k][s].add(sub_d, sub_m, sub_s, sub_r)

    factors_out = []
    for k in range(n):
        ov_raw = _evaluate_horizon(horizon_val, overall_samples[k], total_const_overall)
        overall = _compact_horizon(ov_raw, market["trading_days"], valid_overall[k], total_const_overall, min_samples)
        regimes_out = {}
        for s in REGIME_ORDER:
            s_raw = _evaluate_horizon(horizon_val, state_samples[k][s], total_const_state[s])
            s_days = market["summary"][s]["days"]
            regimes_out[s] = dict(
                state=s,
                label=REGIME_LABELS[s],
                **_compact_horizon(s_raw, s_days, valid_state[k][s], total_const_state[s], min_samples),
            )
        factors_out.append({
            "factor": metas[k],
            "overall": overall,
            "regimes": regimes_out,
        })

    if all(item["overall"]["evaluated_days"] == 0 for item in factors_out):
        raise ValueError("所选区间内缺少足够的有效样本或未来开盘价，无法完成分阶段因子分析")

    return {
        "snapshot": market["snapshot"],
        "universe": universe,
        "universe_title": UNIVERSES[universe],
        "benchmark": market["benchmark"],
        "benchmark_label": market["benchmark_label"],
        "start": market["start"],
        "end": market["end"],
        "actual_start": market["actual_start"],
        "actual_end": market["actual_end"],
        "horizon": horizon_val,
        "groups": groups,
        "entry_rule": entry_rule,
        "min_samples": min_samples,
        "warmup_days": market["warmup_days"],
        "causal_note": market["causal_note"],
        "rule": market["rule"],
        "order": list(REGIME_ORDER),
        "market_summary": market["summary"],
        "factors": factors_out,
    }


def evaluate_return_regimes(
    data,
    *,
    daily_returns,
    benchmark=DEFAULT_BENCHMARK,
    config=None,
    rule=None,
):
    """Attribute daily strategy returns (net, bench) to the pre-open known market regime (t-1)."""
    data = Path(data)
    benchmark = benchmark_code(benchmark)
    cfg = validate_rule_config(config)
    if not daily_returns:
        raise ValueError("回测缺少日度净值记录")

    days = calendar(data)
    day_to_idx = {d: i for i, d in enumerate(days)}
    signal_indices = []
    for row in daily_returns:
        d = row["date"]
        idx = day_to_idx.get(d)
        if idx is None:
            raise ValueError(f"交易日 {d} 不在本地行情日历中，无法匹配市场状态")
        if idx < 1:
            raise ValueError(f"交易日 {d} 缺少前一信号日，无法匹配市场状态")
        signal_indices.append(idx - 1)

    sig_left = min(signal_indices)
    sig_right = max(signal_indices) + 1
    series, warmup = _classify_slice(data, days, benchmark, sig_left, sig_right, cfg)
    state_by_day = {row["date"]: row["state"] for row in series}
    min_samples = cfg["min_samples"]

    tagged = []
    for row, sig_idx in zip(daily_returns, signal_indices, strict=True):
        r_net = row.get("net_return")
        r_bench = row.get("benchmark_return")
        if (type(r_net) not in (int, float) or type(r_bench) not in (int, float)
                or not (math.isfinite(r_net) and math.isfinite(r_bench))
                or r_net <= -1.0 or r_bench <= -1.0):
            raise ValueError("日度收益率无效")
        sig_day = days[sig_idx]
        tagged.append((row, state_by_day[sig_day], sig_idx))

    def _aggregate(subset, episodes):
        count = len(subset)
        if not count:
            return {
                "sample_days": 0,
                "episodes": 0,
                "low_sample": True,
                "sample_note": _sample_note(0, min_samples),
                "net_return": None,
                "benchmark_return": None,
                "excess_return": None,
                "max_drawdown": None,
                "daily_win_rate": None,
                "daily_beat_rate": None,
            }
        r_arr = np.asarray([x["net_return"] for x in subset], dtype=np.float64)
        b_arr = np.asarray([x["benchmark_return"] for x in subset], dtype=np.float64)
        sub_nav = np.cumprod(1.0 + r_arr)
        sub_bench = np.cumprod(1.0 + b_arr)
        net_ret = float(sub_nav[-1] - 1.0)
        bench_ret = float(sub_bench[-1] - 1.0)
        peaks = np.maximum(1.0, np.maximum.accumulate(sub_nav))
        max_dd = float(np.min(sub_nav / peaks - 1.0))
        return {
            "sample_days": count,
            "episodes": episodes,
            "low_sample": count < min_samples,
            "sample_note": _sample_note(count, min_samples),
            "net_return": _safe_float(net_ret, 6),
            "benchmark_return": _safe_float(bench_ret, 6),
            "excess_return": _safe_float(net_ret - bench_ret, 6),
            "max_drawdown": _safe_float(max_dd, 6),
            "daily_win_rate": _safe_float(float(np.mean(r_arr > 0.0)), 4),
            "daily_beat_rate": _safe_float(float(np.mean(r_arr > b_arr)), 4),
        }

    regimes = {}
    for s in REGIME_ORDER:
        sub = []
        episodes = 0
        prev_sig = None
        for row, st, sig_idx in tagged:
            if st == s:
                sub.append(row)
                if prev_sig is None or sig_idx != prev_sig + 1:
                    episodes += 1
                prev_sig = sig_idx
            else:
                prev_sig = None
        regimes[s] = dict(state=s, label=REGIME_LABELS[s], **_aggregate(sub, episodes))

    overall_episodes = 0
    prev_overall = None
    for _, _, sig_idx in tagged:
        if prev_overall is None or sig_idx != prev_overall + 1:
            overall_episodes += 1
        prev_overall = sig_idx
    overall = _aggregate([row for row, _, _ in tagged], overall_episodes)
    return {
        "snapshot": data.resolve().name,
        "benchmark": benchmark,
        "benchmark_label": BENCHMARKS[benchmark],
        "warmup_days": warmup,
        "min_samples": min_samples,
        "alignment": "signal_day_t_minus_1",
        "alignment_note": "回测每日收益按前一交易日收盘已知市场状态归类，避免未来信息；各状态净收益与最大回撤基于该状态子净值序列计算。",
        "rule": _rule_payload(benchmark, cfg, rule),
        "order": list(REGIME_ORDER),
        "overall": overall,
        "regimes": regimes,
    }
