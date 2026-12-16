"""Build the strategy schema and validate an experiment before loading any prices."""

import json
import math
from dataclasses import dataclass
from types import SimpleNamespace

from jsonschema import Draft202012Validator

from . import strategies

UNIVERSES = {
    "csi300": "沪深 300", "csi500": "中证 500", "csi800": "中证 800",
    "csi1000": "中证 1000", "csiall": "中证全指",
}


def _object(**fields):
    return {"type": "object", "additionalProperties": False,
            "required": list(fields), "properties": fields}


def schema(*, include_modules=True):
    """Use the same declarations for runtime validation and the editor schema."""
    variants = []
    for name in strategies.available() if include_modules else ():
        cls = strategies.load(name)
        variants.append({"properties": {"name": {"const": name}, "params": _object(**cls.parameters)}})
    fraction = {"type": "number", "exclusiveMinimum": 0, "maximum": 1}
    positive = {"type": "integer", "minimum": 1}
    entry = _object(name={"type": "string"}, weight=fraction, count=positive, params={"type": "object"})
    if variants:
        entry["oneOf"] = variants
    portfolio = _object(universe={"enum": list(UNIVERSES)}, exposure=fraction, interval=positive)
    items = {
        "type": "array", "minItems": 1, "items": entry,
        "if": {"maxItems": 1},
        "then": {"items": {"properties": {"weight": {"const": 1}}}},
        "else": {"items": {"properties": {"weight": {"exclusiveMaximum": 1}}}},
    }
    cases = {
        "type": "object", "minProperties": 1,
        "propertyNames": {"pattern": "^[a-z]", "maxLength": 64, "not": {"pattern": "[^a-z0-9_]"}},
        "additionalProperties": _object(portfolio=portfolio, strategies=items),
    }
    return {"$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "Quant Seed 策略配置 v1", **_object(version={"const": 1}, cases=cases)}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"重复的 JSON 键 {key!r}")
        result[key] = value
    return result


def _number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"不允许非有限数值 {value}")
    # JSON Schema accepts e.g. 20.0 for an integer field. Qlib expects a real int.
    return int(number) if number.is_integer() else number


def _path(parts):
    return "".join(f"[{x}]" if isinstance(x, int) else f".{x}" for x in parts).lstrip(".") or "$"


@dataclass(frozen=True)
class Signal:
    name: str
    weight: float
    model: type
    args: SimpleNamespace
    history: int


@dataclass(frozen=True)
class Case:
    universe: str
    exposure: float
    interval: int
    signals: tuple[Signal, ...]


def parse_config(raw):
    """Reject malformed input, loading only signal modules requested by this file."""
    doc = json.loads(raw, object_pairs_hook=_unique, parse_float=_number, parse_constant=_number)
    validator = Draft202012Validator(schema(include_modules=False))
    error = next(validator.iter_errors(doc), None)
    if error:
        raise ValueError(f"{_path(error.absolute_path)}  {error.message}")
    cases = {}
    for key, case in doc["cases"].items():
        base = f"cases.{key}.strategies"
        signals = []
        for i, item in enumerate(case["strategies"]):
            path = f"{base}[{i}]"
            try:
                cls = strategies.load(item["name"])
                parameters = _object(**cls.parameters)
            except (ValueError, ImportError, AttributeError) as exc:
                raise ValueError(f"{path}.name  {exc}") from exc
            params = item["params"]
            error = next(Draft202012Validator(parameters).iter_errors(params), None)
            if error:
                raise ValueError(f"{path}.params{error.json_path[1:]}  {error.message}")
            args = SimpleNamespace(count=item["count"], **params)
            try:
                history = cls.history(args)
            except ValueError as exc:
                raise ValueError(f"{path}.params  {exc}") from exc
            signals.append(Signal(item["name"], item["weight"], cls, args, history))
        if abs(math.fsum(s.weight for s in signals) - 1) > 1e-9:
            raise ValueError(f"{base} 的 weight 合计必须为 1")
        cases[key] = Case(**case["portfolio"], signals=tuple(signals))
    return doc, cases


if __name__ == "__main__":
    print(json.dumps(schema(), ensure_ascii=False, indent=2))
