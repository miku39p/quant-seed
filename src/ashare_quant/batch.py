"""Expand an explicit grid over one portfolio, keeping date ranges independent."""

import json
import math
import re
from copy import deepcopy
from itertools import product

from .config import parse_config
from .periods import PeriodError

MAX_ACCOUNTS = 512
METRICS = ("net_return", "benchmark_return", "excess_return", "max_drawdown", "annualized_return",
           "sharpe_ratio", "fees", "fills", "final_account", "slippage_cost", "capacity_limited")


def study_metadata(settings):
    study, source = settings.get("study", ""), settings.get("source", "")
    if not isinstance(study, str) or len(study) > 160 or not isinstance(source, str) or len(source) > 128:
        raise ValueError("研究假设或来源格式无效")
    return dict(study=study.strip(), source=source)


def expand_grid(doc, cases, batch, periods, *, trading=None, data=None):
    if len(cases) != 1:
        raise ValueError("批量测试请保留一个方案，可以包含多个策略")
    if not isinstance(batch, dict) or batch.keys() - {"grid", "holdout", "study", "stress", "source"}:
        raise ValueError("批量测试设置无效")
    holdout = batch.get("holdout", False)
    if type(holdout) is not bool:
        raise ValueError("验证区间设置无效")
    if holdout and (len(periods) < 2 or any(
            p["actual_end"] >= periods[-1]["actual_start"] for p in periods[:-1])):
        raise PeriodError(len(periods), "作为样本外验证，须晚于所有排名区间")
    grid = batch.get("grid")
    metadata = study_metadata(batch)
    if not isinstance(grid, dict) or (not grid and not batch.get("stress") and not holdout):
        raise ValueError("请为至少一个参数输入多个候选值")
    key, case = next(iter(cases.items()))
    base = doc["cases"][key]
    # Only allow known numeric fields. Never interpret user keys as arbitrary paths.
    fields = {"interval": ("调仓间隔", None, "interval")}
    for i, signal in enumerate(case.signals):
        from .research.lab import display_signal

        display = display_signal(signal.name, signal.model.parameters)
        prefix = f"{i + 1} · {display['title']} " if len(case.signals) > 1 else ""
        fields[f"{i}.count"] = (prefix + "持股数", i, "count")
        for name, meta in display["parameters"].items():
            if meta.get("type") in ("number", "integer"):
                fields[f"{i}.params.{name}"] = (prefix + (meta.get("title") or name), i, name)
    if grid.keys() - fields.keys():
        raise ValueError("批量参数与当前策略不匹配，请重新选择")
    total = len(periods)
    for name, values in grid.items():
        if (not isinstance(values, list) or not values or
                any(type(v) not in (float, int) or not math.isfinite(v) for v in values)
                or len(set(values)) != len(values)):
            raise ValueError(f"{fields[name][0]} 请填写不重复的数字")
        total *= len(values)
        if total > MAX_ACCOUNTS:
            raise ValueError(f"单次最多 {MAX_ACCOUNTS} 个独立账户，请减少候选值或区间")
    plan = stress_plan(batch.get("stress", {}), periods[:-1] if holdout else periods, base, trading, data)
    variants = {}
    for n, values in enumerate(product(*grid.values()), 1):
        item = deepcopy(base)
        for name, value in zip(grid, values):
            _, index, field = fields[name]
            if index is None:
                target = item["portfolio"]
            else:
                target = item["strategies"][index]
                if field != "count":
                    target = target["params"]
            target[field] = value
        variants[f"g{n}"] = item
    # Keep the user's Cartesian product intact. One extra account per window
    # suffices when the original portfolio is missing from the candidates.
    baseline = next((k for k, value in variants.items() if value == base), None)
    control = None
    if baseline is None:
        control = baseline = f"g{len(variants) + 1}"
        variants[control] = deepcopy(base)
    if len(variants) * len(periods) + len(plan) > MAX_ACCOUNTS:
        raise ValueError(f"单次最多 {MAX_ACCOUNTS} 个独立账户（含原方案对照和压力测试）")
    if len(variants) == 1 and not plan and not holdout:
        raise ValueError("请填写至少一个不同于原方案的候选值")
    # Validate all combinations, including cross-field constraints such as fast < slow.
    try:
        expanded, plans = parse_config(json.dumps(dict(version=1, cases=variants), allow_nan=False))
    except ValueError as exc:
        match = re.match(r"cases\.g(\d+)\.", str(exc))
        if not match:
            raise
        number = int(match[1])
        values = next(v for i, v in enumerate(product(*grid.values()), 1) if i == number)
        params = "，".join(f"{fields[k][0]} {v}" for k, v in zip(grid, values))
        raise ValueError(f"第 {number} 组参数无效（{params}），{exc}") from exc
    info = dict(base=doc["cases"], grid=grid, labels={k: fields[k][0] for k in grid}, holdout=holdout)
    info.update(baseline=baseline, control=control, **metadata, stress=batch.get("stress", {}), plan=plan)
    return expanded, plans, info


def stress_plan(stress, periods, base, trading, data):
    """Independent changes to the original portfolio, never part of the parameter grid."""
    from .config import UNIVERSES, trading_options

    if not isinstance(stress, dict) or stress.keys() - {"fees", "slippage", "capacity", "offsets", "pools"}:
        raise ValueError("压力测试设置无效")
    changes = []
    for key, label, names in (("fees", "手续费翻倍", ("open_cost", "close_cost", "min_cost")),
                              ("slippage", "滑点翻倍", ("slippage_bps", "min_slippage_ticks"))):
        if type(stress.get(key, False)) is not bool:
            raise ValueError("费用测试设置无效")
        if stress.get(key):
            overrides = {name: trading[name] * 2 for name in names}
            trading_options(overrides)
            changes.append(dict(label=label, costs=overrides))
    if "capacity" in stress:
        cap = stress["capacity"]
        if type(cap) not in (float, int) or not 0 < cap <= 1:
            raise ValueError("成交额限制应大于 0 且不超过 1")
        changes.append(dict(label=f"成交额上限 {cap:.4g} 倍", costs={"max_participation": cap}))
    pools, offsets = stress.get("pools", []), stress.get("offsets", [])
    if (not isinstance(pools, list) or any(not isinstance(p, str) or p not in UNIVERSES for p in pools)
            or len(set(pools)) != len(pools) or base["portfolio"]["universe"] in pools):
        raise ValueError("请选择与原方案不同且不重复的股票池")
    for pool in pools:
        if not (data / "instruments" / f"{pool}.txt").is_file():
            raise ValueError(f"当前快照缺少{UNIVERSES[pool]}成分数据")
        changes.append(dict(label=UNIVERSES[pool], universe=pool))
    if (not isinstance(offsets, list) or any(type(v) is not int or not v for v in offsets)
            or len(set(offsets)) != len(offsets)):
        raise ValueError("开始日期偏移须为不重复的非零交易日整数")
    if (len(changes) + len(offsets)) * len(periods) > MAX_ACCOUNTS:
        raise ValueError(f"单次最多 {MAX_ACCOUNTS} 个独立账户")
    days = (data / "calendars/day.txt").read_text().split() if offsets else []
    plan = []
    for n, period in enumerate(periods, 1):
        plan.extend(dict(period=n, **change) for change in changes)
        for offset in offsets:
            i = days.index(period["actual_start"]) + offset
            if i < 1 or i >= len(days) or days[i] > period["actual_end"]:
                raise PeriodError(n, f"开始日偏移 {offset} 个交易日后超出可用范围")
            plan.append(dict(period=n, label=f"开始日 {offset:+d} 个交易日", start=days[i]))
    return plan
