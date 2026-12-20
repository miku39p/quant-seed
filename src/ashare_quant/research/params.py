"""Shared validation for numeric strategy and factor parameters."""

import math

from jsonschema import Draft202012Validator


def coerce_number(value, label, kind):
    """Coerce a JSON number to the declared parameter type with strict checks."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}必须为有限数值")
    if not math.isfinite(value):
        raise ValueError(f"{label}必须为有限数值")
    if kind == "integer":
        if isinstance(value, float) and not value.is_integer():
            raise ValueError(f"{label}必须为整数")
        return int(value)
    if kind == "number":
        return float(value)
    raise ValueError(f"{label}只支持整数或小数")


def resolve_parameters(schema_params, raw_params):
    """Resolve defaults and validate an integer/number parameter mapping."""
    if raw_params is None:
        raw_params = {}
    if not isinstance(raw_params, dict):
        raise ValueError("因子参数必须是对象")
    unknown = set(raw_params) - set(schema_params)
    if unknown:
        raise ValueError(f"未知参数：{', '.join(sorted(unknown))}")
    resolved = {}
    for key, field in schema_params.items():
        if key in raw_params:
            value = raw_params[key]
        elif "default" in field:
            value = field["default"]
        else:
            raise ValueError(f"缺少必填参数 {key}")
        if field.get("type") in ("integer", "number"):
            value = coerce_number(value, f"参数 {key}", field["type"])
        if not Draft202012Validator(field).is_valid(value):
            bounds = []
            if "minimum" in field:
                bounds.append(f">= {field['minimum']}")
            if "maximum" in field:
                bounds.append(f"<= {field['maximum']}")
            hint = f"（要求 {' 且 '.join(bounds)}）" if bounds else ""
            raise ValueError(f"参数 {key} 超出允许范围{hint}")
        resolved[key] = value
    return resolved
