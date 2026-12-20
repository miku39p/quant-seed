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
           "sharpe_ratio", "fees", "fills", "final_account")


def expand_grid(doc, cases, batch, periods):
    if len(cases) != 1:
        raise ValueError("批量测试请保留一个方案，可以包含多个策略")
    if not isinstance(batch, dict) or batch.keys() - {"grid", "holdout"}:
        raise ValueError("批量测试设置无效")
    holdout = batch.get("holdout", False)
    if type(holdout) is not bool:
        raise ValueError("验证区间设置无效")
    if holdout and (len(periods) < 2 or any(
            p["actual_end"] >= periods[-1]["actual_start"] for p in periods[:-1])):
        raise PeriodError(len(periods), "作为样本外验证，须晚于所有排名区间")
    grid = batch.get("grid")
    if not isinstance(grid, dict) or not grid:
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
    if total == len(periods):
        raise ValueError("请为至少一个参数输入多个候选值")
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
    return expanded, plans, info
