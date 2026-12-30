"""AST validation, Qlib expression compilation, and warmup calculation for custom factors."""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from jsonschema import Draft202012Validator

from ..storage import clean_text
from ..strategies._expressions import validate_expressions
from .lab_catalog import (
    ALLOWED_SPEC,
    DIRECTIONS,
    EXCLUDED_OPERATORS,
    FIELDS,
    MAX_DEPTH,
    MAX_NODES,
    MAX_PARAMS,
    OPERATORS,
    PARAM_FIELDS,
    PARAM_NAME,
    _EXPR,
    _LAG,
    _QUANTILE,
    _WINDOW,
)
from .params import coerce_number, resolve_parameters


def _text(value, label, lo, hi):
    if not isinstance(value, str) or not lo <= len(value.strip()) <= hi or any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError(f"{label}应为 {lo} 至 {hi} 个字符")
    if any(ord(c) < 32 and c not in "\n" for c in value.strip()):
        raise ValueError(f"{label}不能包含控制字符")
    return value.strip()


def _clean_parameters(raw):
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("可调参数必须是对象")
    if len(raw) > MAX_PARAMS:
        raise ValueError(f"最多设置 {MAX_PARAMS} 个可调参数")
    cleaned = {}
    for name, field in raw.items():
        if not isinstance(name, str) or not PARAM_NAME.fullmatch(name):
            raise ValueError("参数名须以小写字母开头，只能包含小写字母、数字和下划线")
        if not isinstance(field, dict):
            raise ValueError(f"参数 {name} 的定义无效")
        unknown = set(field) - {"title", "description", "type", "minimum", "maximum", "default"}
        if unknown:
            raise ValueError(f"参数 {name} 包含不支持的字段：{', '.join(sorted(unknown))}")
        kind = field.get("type", "integer")
        if kind not in ("integer", "number"):
            raise ValueError(f"参数 {name} 只支持整数或小数")
        title = _text(field.get("title") or name, f"参数 {name} 的显示名称", 1, 32)
        description = field.get("description", "")
        if description is None:
            description = ""
        description = clean_text(description, f"参数 {name} 的说明", 0, 200, multiline=True)
        item = {"title": title, "description": description, "type": kind}
        for bound in ("minimum", "maximum"):
            if bound in field and field[bound] is not None:
                item[bound] = _as_number(field[bound], f"参数 {name} 的{PARAM_FIELDS[bound]['title']}", kind)
        if "minimum" in item and "maximum" in item and item["minimum"] > item["maximum"]:
            raise ValueError(f"参数 {name} 的最小值不能大于最大值")
        if "default" not in field:
            raise ValueError(f"参数 {name} 缺少默认值")
        item["default"] = _as_number(field["default"], f"参数 {name} 的默认值", kind)
        if not Draft202012Validator(item).is_valid(item["default"]):
            raise ValueError(f"参数 {name} 的默认值超出允许范围")
        cleaned[name] = item
    return cleaned


def _as_number(value, label, kind):
    return coerce_number(value, label, kind)


def _resolve_params(schema, raw):
    return resolve_parameters(schema, raw)


def _fmt_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("常数必须为有限数值")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, int):
        return str(value)
    text = format(float(value), ".12g")
    if text in {"nan", "inf", "-inf"}:
        raise ValueError("常数必须为有限数值")
    return text


class _Walk:
    def __init__(self, parameters, values, keep_names):
        self.parameters = parameters
        self.values = values
        self.keep_names = keep_names
        self.nodes = 0
        self.used = set()

    def node(self, raw, depth, expect):
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise ValueError(f"公式节点不能超过 {MAX_NODES} 个")
        if depth > MAX_DEPTH:
            raise ValueError(f"公式嵌套不能超过 {MAX_DEPTH} 层")
        if not isinstance(raw, dict) or "kind" not in raw:
            raise ValueError("请用拼接方式组成公式，每个节点都要选择类型")
        kind = raw["kind"]
        if kind == "field":
            self._keys(raw, {"kind", "name"})
            name = raw.get("name")
            if name not in FIELDS:
                raise ValueError(f"未知行情字段：{name}")
            if expect != _EXPR:
                raise ValueError("窗口、回看天数和分位点不能直接使用行情字段")
            return name
        if kind == "number":
            self._keys(raw, {"kind", "value"})
            return self._number(raw.get("value"), expect)
        if kind == "param":
            self._keys(raw, {"kind", "name"})
            name = raw.get("name")
            if name not in self.parameters:
                raise ValueError(f"公式引用了未定义的参数 {name}")
            self.used.add(name)
            if self.keep_names:
                if expect == _WINDOW and self.parameters[name]["type"] != "integer":
                    raise ValueError(f"窗口参数 {name} 必须是整数")
                if expect == _LAG and self.parameters[name]["type"] != "integer":
                    raise ValueError(f"回看参数 {name} 必须是整数")
                return name
            return self._number(self.values[name], expect)
        if kind == "call":
            self._keys(raw, {"kind", "op", "args"})
            if expect != _EXPR:
                raise ValueError("窗口、回看天数和分位点只能使用常数或可调参数")
            op = raw.get("op")
            if op in EXCLUDED_OPERATORS or op not in OPERATORS:
                raise ValueError(f"不支持的运算：{op}")
            args = raw.get("args")
            spec = OPERATORS[op]
            if not isinstance(args, list) or len(args) != spec["arity"]:
                raise ValueError(f"{op} 需要 {spec['arity']} 个输入")
            rendered = [self.node(child, depth + 1, arg["kind"]) for child, arg in zip(args, spec["args"])]
            if not self.keep_names:
                # A rolling input must be a time series. A binary operator may also take a scalar.
                required = 2 if op in ("Corr", "Cov") else 1
                if op in ("Ref", "Not", "If") or len(args) == 1 or any(
                        a["kind"] in (_LAG, _WINDOW) for a in spec["args"]):
                    if any("$" not in arg for arg in rendered[:required]):
                        raise ValueError(f"{op} 需要行情序列，不能使用纯常数")
                elif not any("$" in arg for arg in rendered):
                    raise ValueError(f"{op} 需要至少一个行情序列")
            return f"{op}({', '.join(rendered)})"
        raise ValueError("请用拼接方式组成公式，节点类型只能是行情字段、常数、可调参数或运算")

    def _number(self, value, expect):
        if expect == _WINDOW:
            number = _as_number(value, "窗口", "integer")
            if number < 1:
                raise ValueError("窗口必须为正整数")
            return str(number)
        if expect == _LAG:
            number = _as_number(value, "回看天数", "integer")
            if number < 1:
                raise ValueError("回看天数必须为正整数，不能引用未来数据")
            return str(number)
        if expect == _QUANTILE:
            number = _as_number(value, "分位点", "number")
            if not 0 <= number <= 1:
                raise ValueError("分位点必须在 0 到 1 之间")
            return _fmt_number(number)
        return _fmt_number(value)

    @staticmethod
    def _keys(raw, allowed):
        extra = set(raw) - allowed
        if extra:
            raise ValueError(f"节点包含不支持的字段：{', '.join(sorted(extra))}")


@lru_cache(maxsize=256)
def _warmup(expression):
    """Validate an expression and cache its required historical window."""
    from qlib.data.data import ExpressionD

    validate_expressions([expression])
    size, _ = ExpressionD.get_expression_instance(expression).get_extended_window_size()
    if not np.isfinite(size):
        raise ValueError("公式需要无限历史窗口，请改用固定回看天数")
    return int(size)


def _clean_spec(body, *, require_text):
    if not isinstance(body, dict):
        raise ValueError("请提交因子配置")
    if "formula" in body or "expression" in body:
        raise ValueError("请用拼接方式组成公式，不能手写表达式")
    unknown = set(body) - ALLOWED_SPEC
    if unknown:
        raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
    tree = body.get("tree")
    parameters = _clean_parameters(body.get("parameters"))
    direction = body.get("direction", "high")
    if direction not in DIRECTIONS:
        raise ValueError("分数方向只能是越高越好或越低越好")
    spec = {"direction": direction, "tree": tree, "parameters": parameters}
    if require_text:
        spec["title"] = _text(body.get("title"), "因子名称", 1, 64)
        description = body.get("description", "")
        if description is None:
            description = ""
        spec["description"] = clean_text(description, "因子说明", 0, 300, multiline=True)
    else:
        spec["title"] = (body.get("title") or "").strip() if isinstance(body.get("title"), str) else ""
        spec["description"] = (body.get("description") or "").strip() if isinstance(body.get("description"), str) else ""
    return spec


def compile_factor(body, params=None, *, keep_names=False, calculate_warmup=True):
    spec = _clean_spec(body, require_text=False)
    resolved = _resolve_params(spec["parameters"], params)
    walk = _Walk(spec["parameters"], resolved, keep_names)
    expression = walk.node(spec["tree"], 1, _EXPR)
    unused = set(spec["parameters"]) - walk.used
    if unused:
        raise ValueError(f"存在未使用的参数：{', '.join(sorted(unused))}")
    valued = expression if not keep_names else _Walk(spec["parameters"], resolved, False).node(spec["tree"], 1, _EXPR)
    if "$" not in valued:
        raise ValueError("因子必须引用行情序列")
    formula = expression if keep_names else _Walk(spec["parameters"], resolved, True).node(spec["tree"], 1, _EXPR)
    warmup = _warmup(valued) if calculate_warmup else None
    if spec["direction"] == "low":
        scored = f"Mul({valued}, -1)"
        scored_formula = f"Mul({formula}, -1)"
    else:
        scored = valued
        scored_formula = formula
    return {
        "title": spec["title"],
        "description": spec["description"],
        "direction": spec["direction"],
        "tree": spec["tree"],
        "parameters": spec["parameters"],
        "params": resolved,
        "expression": scored,
        "formula": scored_formula,
        "warmup": warmup,
    }


def preview_factor(body, params=None):
    # Formula previews only need structural validation and generated text. The
    # historical warmup calculation is deferred to save and execution paths.
    compiled = compile_factor(body, params=params, calculate_warmup=False)
    return {
        "expression": compiled["expression"],
        "formula": compiled["formula"],
        "params": compiled["params"],
        "warmup": compiled["warmup"],
        "direction": compiled["direction"],
    }
