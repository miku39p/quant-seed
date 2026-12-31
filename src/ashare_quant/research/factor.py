"""Factor catalog, cross-sectional evaluation and pairwise correlations."""

from bisect import bisect_left, bisect_right
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
from ..config import UNIVERSES
from ..quality import calendar, membership
from ..strategy_display import strategy_catalog
from ..strategies._expressions import validate_expressions
from .lab import display_signal, known_signal, load_signal
from .labels import DEFAULT_HORIZONS, MAX_HORIZON, ENTRY_RULE, forward_returns, parse_horizons
from .params import resolve_parameters

MIN_GROUPS = 3
MAX_GROUPS = 10
DEFAULT_GROUPS = 5
MIN_CROSS_SECTION = 3


# Bound the dense price, score and forward-return arrays on long, broad universes.
BLOCK_CELLS = 500_000


def factor_catalog():
    """Every strategy score is available for factor research."""
    models = strategy_catalog()
    return {
        "signals": models["models"],
        "universes": UNIVERSES,
        "default_universe": "csi300",
        "default_horizons": list(DEFAULT_HORIZONS),
        "default_groups": DEFAULT_GROUPS,
        "min_groups": MIN_GROUPS,
        "max_groups": MAX_GROUPS,
        "max_horizon": MAX_HORIZON,
        "entry_rule": ENTRY_RULE,
        "warnings": models["warnings"],
    }


def _validate_params(schema_params, raw_params):
    return resolve_parameters(schema_params, raw_params)


def _parse_iso_date(value, label):
    if type(value) is date:
        return value.isoformat()
    if not isinstance(value, str):
        raise ValueError(f"{label}格式应为 YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label}格式应为 YYYY-MM-DD") from None
    if parsed.isoformat() != value:
        raise ValueError(f"{label}格式应为 YYYY-MM-DD")
    return value


def _member_matrix(spans, codes, signal_left, signal_right):
    t_count = signal_right - signal_left
    mask = np.zeros((t_count, len(codes)), dtype=bool)
    for col, code in enumerate(codes):
        for a, b in spans[code]:
            if a < signal_right and b > signal_left:
                mask[max(a - signal_left, 0):min(b - signal_left, t_count), col] = True
    return mask


def _resolve_score_spec(days, signal_left, name, params):
    if not known_signal(name):
        raise ValueError(f"未知评分信号：{name}")
    cls = load_signal(name)
    meta_disp = display_signal(name, cls.parameters)
    resolved = _validate_params(meta_disp["parameters"], params)
    args = SimpleNamespace(count=1, **resolved)
    warmup = cls.history(args)
    if signal_left < warmup:
        raise ValueError(f"信号起始日 {days[signal_left]} 之前不足 {warmup} 个交易日预热，请延后开始日期或减小窗口参数")
    field_map = cls.fields(args)
    desc = cls.description(args) if hasattr(cls, "description") else meta_disp.get("description", "")
    meta = {
        "key": name,
        "title": meta_disp.get("title", name),
        "description": desc,
        "direction": "分数越高表示策略买入优先级越高",
        "expression": "; ".join(f"{k}={v}" for k, v in field_map.items()) if field_map else "$close",
        "params": resolved,
    }
    return {"cls": cls, "args": args, "field_map": field_map, "meta": meta}


def _resolve_score_specs(days, signal_left, items):
    specs = [_resolve_score_spec(days, signal_left, item["key"], item["params"]) for item in items]
    all_fields = list(dict.fromkeys(expr for spec in specs for expr in spec["field_map"].values()))
    return specs, all_fields


def _score_matrices(data, days, codes, spans, signal_left, signal_right, specs, *, validated=False):
    if not specs:
        return []
    from ..qlib_ops import initialize
    from qlib.data import D

    initialize(provider_uri=str(Path(data).resolve()))
    qlib_fields = list(dict.fromkeys(["$close", *(expr for spec in specs for expr in spec["field_map"].values())]))
    if not validated:
        validate_expressions(qlib_fields[1:])

    signal_dates = pd.DatetimeIndex(days[signal_left:signal_right])
    # Reuse the validated membership intervals for coverage and scoring. Pass
    # explicit spans so Qlib does not parse the stock list a second time.
    members = {}
    for code in codes:
        window = [(signal_dates[max(start, signal_left) - signal_left],
                   signal_dates[min(end, signal_right) - signal_left - 1])
                  for start, end in spans[code] if max(start, signal_left) < min(end, signal_right)]
        if window:
            members[code] = window

    chunks = []
    member_codes = sorted(members)
    for offset in range(0, len(member_codes), 500):
        batch = {c: members[c] for c in member_codes[offset:offset + 500]}
        df = D.features(batch, qlib_fields, signal_dates[0], signal_dates[-1], freq="day")
        if not df.empty:
            chunks.append(df.loc[df.index.get_level_values("datetime").isin(signal_dates)])

    t_count = signal_right - signal_left
    matrices = [np.full((t_count, len(codes)), np.nan, dtype=np.float64) for _ in specs]
    if chunks:
        samples = pd.concat(chunks)
        samples = samples.loc[~samples.index.duplicated()].swaplevel().sort_index()
        code_to_col = {code: idx for idx, code in enumerate(codes)}
        by_day = {ts: group.droplevel(0) for ts, group in samples.groupby(level=0, sort=False)}
        for row_idx, ts in enumerate(signal_dates):
            day_raw = by_day.get(ts)
            if day_raw is None:
                continue
            close_vals = day_raw["$close"].to_numpy(dtype=np.float64, copy=False)
            valid_mask = np.isfinite(close_vals) & (close_vals > 0)
            if not valid_mask.any():
                continue
            valid_raw = day_raw.loc[valid_mask]
            valid_cols = np.fromiter(
                (code_to_col.get(inst, -1) for inst in valid_raw.index),
                dtype=np.intp,
                count=len(valid_raw.index),
            )
            in_universe = valid_cols >= 0
            close_series = valid_raw["$close"]
            for spec, scores in zip(specs, matrices):
                data_cols = {"close": close_series}
                for col_name, expr in spec["field_map"].items():
                    data_cols[col_name] = valid_raw[expr]
                day_df = pd.DataFrame(data_cols, index=valid_raw.index)
                day_scores = spec["cls"].score(day_df, spec["args"]).reindex(valid_raw.index)
                vals = day_scores.to_numpy(dtype=np.float64, copy=False)
                keep = in_universe & np.isfinite(vals)
                if keep.any():
                    scores[row_idx, valid_cols[keep]] = vals[keep]

    return [(mat, spec["meta"]) for mat, spec in zip(matrices, specs)]


def _score_matrix(data, days, codes, spans, signal_left, signal_right, name, params):
    spec = _resolve_score_spec(days, signal_left, name, params)
    return _score_matrices(data, days, codes, spans, signal_left, signal_right, [spec])[0]


def _rank_average(values):
    """Compute average ranks (1..N) for a 1D finite float array without SciPy."""
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    return (np.cumsum(counts) - (counts - 1) / 2)[inverse]


def _pearson(x, y):
    if len(x) < MIN_CROSS_SECTION or np.ptp(x) == 0 or np.ptp(y) == 0:
        return None
    dx = x - np.mean(x)
    dy = y - np.mean(y)
    denom = float(np.sqrt(np.dot(dx, dx) * np.dot(dy, dy)))
    if not np.isfinite(denom) or denom <= 0:
        return None
    corr = float(np.dot(dx, dy) / denom)
    if not np.isfinite(corr):
        return None
    return max(-1.0, min(1.0, corr))


def _spearman(x, y):
    if len(x) < MIN_CROSS_SECTION:
        return None
    return _pearson(_rank_average(x), _rank_average(y))


def _safe_float(val, digits=6):
    if val is None or not np.isfinite(val):
        return None
    return round(float(val), digits)


class _Horizon:
    """Keep only daily statistics when the input spans multiple data blocks."""

    def __init__(self, groups):
        self.label_count = self.paired_count = 0
        self.ic = []
        self.group_returns = [[] for _ in range(groups)]
        self.group_counts = [[] for _ in range(groups)]
        self.spreads = []

    def add(self, dates, members, scores, returns):
        groups = len(self.group_returns)
        valid = members & np.isfinite(scores)
        labels = members & np.isfinite(returns)
        paired = valid & labels
        self.label_count += int(labels.sum())
        self.paired_count += int(paired.sum())
        for row, day in enumerate(dates):
            idx = np.flatnonzero(paired[row])
            if len(idx) < MIN_CROSS_SECTION:
                continue
            x, y = scores[row, idx], returns[row, idx]
            ic, rank_ic = _pearson(x, y), _spearman(x, y)
            if ic is not None or rank_ic is not None:
                self.ic.append((day, ic, rank_ic, len(idx)))

            # Freeze buckets at signal time. Missing future opens must never promote another stock.
            eligible = np.flatnonzero(valid[row])
            if len(eligible) < groups or np.ptp(scores[row, eligible]) == 0:
                continue
            order = eligible[np.argsort(scores[row, eligible], kind="stable")]
            buckets = [bucket[labels[row, bucket]] for bucket in np.array_split(order, groups)]
            if any(not len(bucket) for bucket in buckets):
                continue
            means = [float(returns[row, bucket].mean()) for bucket in buckets]
            for g, bucket in enumerate(buckets):
                self.group_returns[g].append(means[g])
                self.group_counts[g].append(len(bucket))
            self.spreads.append(means[-1] - means[0])


def _evaluate_horizon(horizon, sample, total_constituent_days):
    label_valid_days, paired_valid_days = sample.label_count, sample.paired_count
    group_daily, group_counts, ls_daily = sample.group_returns, sample.group_counts, sample.spreads
    groups = len(group_daily)
    ic_vals, rank_ic_vals, ic_series, evaluated_n_stocks = [], [], [], []
    cum_ic = cum_rank_ic = 0.0
    for day, ic, ric, n in sample.ic:
        evaluated_n_stocks.append(n)
        if ic is not None:
            ic_vals.append(ic)
            cum_ic += ic
        if ric is not None:
            rank_ic_vals.append(ric)
            cum_rank_ic += ric
        ic_series.append(dict(date=day, ic=_safe_float(ic), rank_ic=_safe_float(ric),
                              cum_ic=_safe_float(cum_ic), cum_rank_ic=_safe_float(cum_rank_ic), n_stocks=n))

    def _stats(vals):
        if not vals:
            return None, None, None, None
        arr = np.asarray(vals, dtype=np.float64)
        mean = float(np.mean(arr))
        std = float(np.std(arr, ddof=1)) if len(arr) >= 2 else None
        ir = (mean / std) if (std is not None and std > 0) else None
        pos = float(np.mean(arr > 0))
        return _safe_float(mean, 6), _safe_float(std, 6), _safe_float(ir, 4), _safe_float(pos, 4)

    ic_mean, ic_std, icir, ic_pos = _stats(ic_vals)
    ric_mean, ric_std, ricir, ric_pos = _stats(rank_ic_vals)

    quantiles = []
    group_means = []
    for g in range(groups):
        vals = group_daily[g]
        if vals:
            arr = np.asarray(vals, dtype=np.float64)
            mean_r = float(np.mean(arr))
            win_r = float(np.mean(arr > 0))
            # Daily-rebalanced overlapping-tranche cumulative return approximation.
            step = np.clip(1.0 + arr / horizon, 1e-6, None)
            cum_r = float(np.prod(step) - 1.0)
            avg_cnt = float(np.mean(group_counts[g]))
            group_means.append(mean_r)
        else:
            mean_r = win_r = cum_r = avg_cnt = None
        quantiles.append({
            "group": g + 1,
            "label": f"G{g + 1}",
            "mean_return": _safe_float(mean_r, 6),
            "win_rate": _safe_float(win_r, 4),
            "cum_return": _safe_float(cum_r, 6),
            "avg_count": _safe_float(avg_cnt, 1),
        })

    if ls_daily:
        ls_arr = np.asarray(ls_daily, dtype=np.float64)
        ls_mean = float(np.mean(ls_arr))
        ls_win = float(np.mean(ls_arr > 0))
        ls_step = np.clip(1.0 + ls_arr / horizon, 1e-6, None)
        ls_cum = float(np.prod(ls_step) - 1.0)
        long_short = {
            "mean_return": _safe_float(ls_mean, 6),
            "win_rate": _safe_float(ls_win, 4),
            "cum_return": _safe_float(ls_cum, 6),
        }
    else:
        long_short = {"mean_return": None, "win_rate": None, "cum_return": None}

    if len(group_means) == groups:
        mono = _spearman(np.arange(1, groups + 1, dtype=np.float64), np.asarray(group_means, dtype=np.float64))
        inc = all(group_means[i] < group_means[i + 1] for i in range(groups - 1))
        dec = all(group_means[i] > group_means[i + 1] for i in range(groups - 1))
        is_mono = inc or dec
        direction = "ascending" if inc else ("descending" if dec else "mixed")
    else:
        mono = None
        is_mono = False
        direction = "none"

    return {
        "horizon": horizon,
        "evaluated_days": len(ic_series),
        "quantile_days": len(ls_daily),
        "avg_n_stocks": _safe_float(float(np.mean(evaluated_n_stocks)) if evaluated_n_stocks else None, 1),
        "label_valid_ratio": _safe_float(label_valid_days / total_constituent_days if total_constituent_days else 0.0, 4),
        "paired_valid_ratio": _safe_float(paired_valid_days / total_constituent_days if total_constituent_days else 0.0, 4),
        "missing_count": int(total_constituent_days - paired_valid_days),
        "ic_mean": ic_mean,
        "ic_std": ic_std,
        "icir": icir,
        "ic_positive_ratio": ic_pos,
        "rank_ic_mean": ric_mean,
        "rank_ic_std": ric_std,
        "rank_icir": ricir,
        "rank_ic_positive_ratio": ric_pos,
        "quantiles": quantiles,
        "long_short": long_short,
        "monotonicity": _safe_float(mono, 4),
        "is_monotonic": is_mono,
        "monotonic_direction": direction,
        "ic_series": ic_series,
    }


def _window(data, universe, start, end):
    start_s = _parse_iso_date(start, "开始日期")
    end_s = _parse_iso_date(end, "结束日期")
    if start_s > end_s:
        raise ValueError("开始日期不能晚于结束日期")

    days = calendar(data)
    if start_s < days[0] or end_s > days[-1]:
        raise ValueError(f"检验区间超出本地日历（{days[0]} 至 {days[-1]}）")
    signal_left = bisect_left(days, start_s)
    signal_right = bisect_right(days, end_s)
    if signal_left >= signal_right:
        raise ValueError("所选区间内无交易日")

    spans = membership(data, universe, days)
    codes = sorted(code for code, intervals in spans.items()
                   if any(max(a, signal_left) < min(b, signal_right) for a, b in intervals))
    if not codes:
        raise ValueError(f"{UNIVERSES[universe]} 在所选区间内无历史成分股")

    return days, spans, codes, signal_left, signal_right


def _blocks(spans, codes, left, right):
    size = max(1, BLOCK_CELLS // len(codes))
    for a in range(left, right, size):
        b = min(a + size, right)
        yield a, b, _member_matrix(spans, codes, a, b)


def evaluate_factor(
    data,
    *,
    key,
    universe="csi300",
    start,
    end,
    horizons=DEFAULT_HORIZONS,
    groups=DEFAULT_GROUPS,
    params=None,
):
    """Run single-factor cross-sectional evaluation on a local Qlib snapshot."""
    data = Path(data)
    if not isinstance(universe, str) or universe not in UNIVERSES:
        raise ValueError(f"不支持的股票池：{universe}")
    if type(groups) is not int or not (MIN_GROUPS <= groups <= MAX_GROUPS):
        raise ValueError(f"分组数量必须为 {MIN_GROUPS} 到 {MAX_GROUPS} 之间的整数")

    horizons = parse_horizons(horizons)
    days, spans, codes, left, right = _window(data, universe, start, end)
    signal_dates = days[left:right]
    t_count = len(signal_dates)
    total_constituent_days = factor_valid_days = 0
    samples = {h: _Horizon(groups) for h in horizons}
    from .. import qlib_ops

    specs, all_fields = _resolve_score_specs(days, left, [dict(key=key, params=params)])
    meta = specs[0]["meta"]
    with qlib_ops.session(provider_uri=str(data.resolve())):
        validate_expressions(all_fields)
        for a, b, members in _blocks(spans, codes, left, right):
            factor_mat, _ = _score_matrices(data, days, codes, spans, a, b, specs, validated=True)[0]
            labels = forward_returns(data, days, codes, a, b, horizons)
            total_constituent_days += int(members.sum())
            factor_valid_days += int((members & np.isfinite(factor_mat)).sum())
            for h in horizons:
                samples[h].add(labels.signal_dates, members, factor_mat, labels.returns[h])
    horizon_results = {str(h): _evaluate_horizon(h, samples[h], total_constituent_days) for h in horizons}

    if all(item["evaluated_days"] == 0 for item in horizon_results.values()):
        raise ValueError("所选区间内缺少足够的有效样本或未来开盘价，无法完成单因子检验")

    return {
        "snapshot": data.resolve().name,
        "factor": meta,
        "universe": universe,
        "universe_title": UNIVERSES[universe],
        "start": str(start),
        "end": str(end),
        "actual_start": signal_dates[0],
        "actual_end": signal_dates[-1],
        "horizons": list(horizons),
        "groups": groups,
        "entry_rule": labels.entry_rule,
        "coverage": {
            "trading_days": t_count,
            "unique_stocks": len(codes),
            "total_constituent_days": total_constituent_days,
            "avg_constituents": _safe_float(total_constituent_days / t_count, 1),
            "factor_valid_days": factor_valid_days,
            "factor_valid_ratio": _safe_float(factor_valid_days / total_constituent_days, 4),
            "factor_missing_days": int(total_constituent_days - factor_valid_days),
        },
        "results": horizon_results,
    }


MIN_CORR_ITEMS = 2
MAX_CORR_ITEMS = 10
DEFAULT_CORR_THRESHOLD = 0.7


def _parse_corr_item(item):
    if isinstance(item, str):
        return {"key": item.strip(), "params": None}
    if isinstance(item, dict):
        unknown = set(item) - {"key", "params"}
        if unknown:
            raise ValueError(f"相关性项目包含不支持的字段：{', '.join(sorted(unknown))}")
        return {"key": item.get("key"), "params": item.get("params")}
    raise ValueError("相关性项目格式无效")


def _item_scores(data, days, codes, spans, left, right, item):
    key = item["key"]
    if not known_signal(key):
        raise ValueError(f"未知评分信号：{key}")
    return _score_matrix(data, days, codes, spans, left, right, key, item["params"])


def evaluate_correlation(data, *, items, universe="csi300", start, end, threshold=DEFAULT_CORR_THRESHOLD):
    """Average daily cross-sectional correlations between several factor or strategy scores."""
    data = Path(data)
    if not isinstance(items, (list, tuple)):
        raise ValueError("请提供因子或策略列表")
    parsed = [_parse_corr_item(item) for item in items]
    if len(parsed) < MIN_CORR_ITEMS:
        raise ValueError(f"相关性分析至少需要 {MIN_CORR_ITEMS} 个因子或策略")
    if len(parsed) > MAX_CORR_ITEMS:
        raise ValueError(f"相关性分析一次最多 {MAX_CORR_ITEMS} 个因子或策略")
    if not isinstance(universe, str) or universe not in UNIVERSES:
        raise ValueError(f"不支持的股票池：{universe}")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold <= 1:
        raise ValueError("高相关阈值必须大于 0 且不超过 1")
    threshold = float(threshold)

    from .. import qlib_ops

    days, spans, codes, left, right = _window(data, universe, start, end)
    n = len(parsed)
    valid_counts = np.zeros(n, dtype=int)
    total = 0
    rank_sum = np.zeros((n, n))
    pear_sum = np.zeros((n, n))
    rank_days = np.zeros((n, n), dtype=int)
    pear_days = np.zeros((n, n), dtype=int)
    overlap_sum = np.zeros((n, n), dtype=int)
    specs, all_fields = _resolve_score_specs(days, left, parsed)
    metas = []
    for i, spec in enumerate(specs):
        meta = spec["meta"]
        label = meta["title"]
        if any(m["label"] == label for m in metas):
            label += f"（{i + 1}）"
        metas.append(dict(key=meta["key"], label=label, title=meta["title"], params=meta["params"]))

    with qlib_ops.session(provider_uri=str(data.resolve())):
        validate_expressions(all_fields)
        for a, b, members in _blocks(spans, codes, left, right):
            total += int(members.sum())
            matrices = []
            scored = _score_matrices(data, days, codes, spans, a, b, specs, validated=True)
            for i, (scores, _meta) in enumerate(scored):
                scores[~members] = np.nan
                matrices.append(scores)
                valid_counts[i] += np.isfinite(scores).sum()

            for i in range(n):
                for j in range(i, n):
                    both = np.isfinite(matrices[i]) & np.isfinite(matrices[j])
                    for row in range(b - a):
                        idx = np.flatnonzero(both[row])
                        if len(idx) < MIN_CROSS_SECTION:
                            continue
                        x, y = matrices[i][row, idx], matrices[j][row, idx]
                        p = _pearson(x, y)
                        s = _spearman(x, y) if i != j else p
                        if p is None and s is None:
                            continue
                        overlap_sum[i, j] += len(idx)
                        if p is not None:
                            pear_sum[i, j] += p
                            pear_days[i, j] += 1
                        if s is not None:
                            rank_sum[i, j] += s
                            rank_days[i, j] += 1

    for arr in (rank_sum, pear_sum, rank_days, pear_days):
        arr += np.triu(arr, 1).T

    def matrix(sums, counts):
        out = []
        for i in range(n):
            out.append([_safe_float(sums[i, j] / counts[i, j], 4) if counts[i, j] else None
                        for j in range(n)])
        return out

    rank_matrix = matrix(rank_sum, rank_days)
    pear_matrix = matrix(pear_sum, pear_days)
    high = []
    for i in range(n):
        for j in range(i + 1, n):
            if rank_days[i, j] and abs(rank_sum[i, j] / rank_days[i, j]) >= threshold:
                r = rank_matrix[i][j]
                relation = "同向高度相关" if r > 0 else "反向高度相关"
                high.append({
                    "i": i, "j": j, "left": metas[i]["label"], "right": metas[j]["label"],
                    "rank_corr_mean": r, "pearson_corr_mean": pear_matrix[i][j],
                    "message": f"{metas[i]['label']} 与 {metas[j]['label']} {relation}（Rank 相关 {r:+.2f}），"
                               + ("叠加使用可能重复暴露同一类信号，请留意同质因子叠加风险。" if r > 0
                                  else "两者排序接近相反，同时使用可能相互抵消。"),
                })

    return {
        "snapshot": data.resolve().name,
        "universe": universe,
        "universe_title": UNIVERSES[universe],
        "start": str(start),
        "end": str(end),
        "actual_start": days[left],
        "actual_end": days[right - 1],
        "trading_days": right - left,
        "threshold": threshold,
        "items": [{**metas[k], "valid_ratio": _safe_float(int(valid_counts[k]) / total, 4)}
                  for k in range(n)],
        "rank_corr": rank_matrix,
        "pearson_corr": pear_matrix,
        "pairs": [{
            "i": i, "j": j,
            "rank_corr_mean": rank_matrix[i][j],
            "pearson_corr_mean": pear_matrix[i][j],
            "overlap_days": int(rank_days[i, j]),
            "avg_overlap_stocks": _safe_float(overlap_sum[i, j] / rank_days[i, j], 1) if rank_days[i, j] else None,
        } for i in range(n) for j in range(i + 1, n)],
        "high_correlation": high,
    }
