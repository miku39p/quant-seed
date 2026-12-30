"""Compose, validate and store custom daily factors without handwritten formulas."""

from __future__ import annotations

import numpy as np

from .lab_catalog import (
    ALLOWED_SPEC,
    DIRECTIONS,
    EXCLUDED_OPERATORS,
    FIELDS,
    FORM,
    MAX_DEPTH,
    MAX_FACTORS,
    MAX_NODES,
    MAX_PARAMS,
    NODE_KINDS,
    OPERATORS,
    PARAM_FIELDS,
    PARAM_NAME,
    catalog_payload,
)
from .lab_compiler import (
    _clean_spec,
    _warmup,
    compile_factor,
    preview_factor,
)
from .lab_store import (
    DATABASE,
    SCHEMA,
    SCHEMA_VERSION,
    create_factor,
    database,
    delete_factor,
    find_factor,
    get_factor,
    list_factors,
    pinned_factors,
    set_favorite,
    submission_guard,
    update_factor,
)


def lab_catalog():
    """Fields, operators and form labels, each with a Chinese explanation."""
    return catalog_payload(list_factors())


def signal_display(record):
    formula = record.get("formula")
    if not formula:
        compiled = compile_factor({
            "title": record["title"],
            "description": record["description"],
            "direction": record["direction"],
            "tree": record["tree"],
            "parameters": record["parameters"],
        })
        formula = compiled["formula"]
    direction = DIRECTIONS[record["direction"]]
    return {
        "title": record["title"],
        "description": record["description"] or formula,
        "style": "自定义因子",
        "logic": f"{direction['title']}。{direction['description']}",
        "formula": formula,
        "risk": "自定义因子只使用本地日线字段和所选运算。窗口越大，需要的预热交易日越多。",
        "parameters": record["parameters"],
        "custom": True,
        "id": record["id"],
    }


class CustomFactor:
    """Score a saved composition using the generated Qlib expression."""

    def __init__(self, record):
        self.record = record
        self.parameters = record["parameters"]
        self._compiled_cache = {}

    def _compiled(self, args):
        key = tuple(getattr(args, name) for name in self.parameters)
        if key not in self._compiled_cache:
            params = dict(zip(self.parameters, key, strict=True))
            self._compiled_cache[key] = compile_factor({
                "title": self.record["title"],
                "description": self.record["description"],
                "direction": self.record["direction"],
                "tree": self.record["tree"],
                "parameters": self.record["parameters"],
            }, params=params)
        return self._compiled_cache[key]

    def history(self, args):
        return self._compiled(args)["warmup"]

    def fields(self, args):
        return {"score": self._compiled(args)["expression"]}

    def score(self, sample, args):
        return sample.score

    def rank_targets(self, sample, args, *, scores_out=None):
        valid = sample.loc[np.isfinite(sample.close) & (sample.close > 0)]
        scores = self.score(valid, args).reindex(valid.index)
        ranked = valid.assign(score=scores).loc[np.isfinite(scores)]
        if len(ranked) < args.count:
            from ..strategies._base import InsufficientCandidates
            raise InsufficientCandidates(f"有效成分仅 {len(ranked)} 只，不足以选出 {args.count} 只")
        if scores_out is not None:
            scores_out.append(ranked["score"].astype(float))
        return ranked.sort_index().nlargest(args.count, "score")

    def description(self, args):
        compiled = self._compiled(args)
        return f"{self.record['title']}：{compiled['expression']}"


def load_signal(name):
    from .. import strategies

    if isinstance(name, str) and name in strategies.available():
        return strategies.load(name)
    record = find_factor(name)
    if record is None:
        raise ValueError(f"未知评分信号：{name}")
    return CustomFactor(record)


def display_signal(name, parameters):
    from ..strategy_display import strategy_display

    record = find_factor(name)
    if record is not None:
        return signal_display(record)
    return strategy_display(name, parameters)


def known_signal(name):
    from .. import strategies

    return isinstance(name, str) and (name in strategies.available() or find_factor(name) is not None)


__all__ = [
    "ALLOWED_SPEC",
    "CustomFactor",
    "DATABASE",
    "DIRECTIONS",
    "EXCLUDED_OPERATORS",
    "FIELDS",
    "FORM",
    "MAX_DEPTH",
    "MAX_FACTORS",
    "MAX_NODES",
    "MAX_PARAMS",
    "NODE_KINDS",
    "OPERATORS",
    "PARAM_FIELDS",
    "PARAM_NAME",
    "SCHEMA",
    "SCHEMA_VERSION",
    "_clean_spec",
    "_warmup",
    "compile_factor",
    "create_factor",
    "database",
    "delete_factor",
    "display_signal",
    "find_factor",
    "get_factor",
    "known_signal",
    "lab_catalog",
    "list_factors",
    "load_signal",
    "pinned_factors",
    "preview_factor",
    "set_favorite",
    "signal_display",
    "submission_guard",
    "update_factor",
]
