"""Build the strategy schema and validate an experiment before loading any prices."""

import json
import math
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from jsonschema import Draft202012Validator

from . import strategies

ANNUAL_DAYS = 252
RISK_FREE_RATE = 0.0

UNIVERSES = {
    "csi300": "沪深 300", "csi500": "中证 500", "csi800": "中证 800",
    "csi1000": "中证 1000", "csiall": "中证全指",
}


DEFAULT_BENCHMARK = "SH000300"
BENCHMARKS = {
    "SH000300": "沪深 300", "SH000905": "中证 500", "SH000906": "中证 800",
    "SH000852": "中证 1000", "SH000985": "中证全指",
}


def benchmark_code(value):
    if not isinstance(value, str) or value not in BENCHMARKS:
        raise ValueError("请选择有效的回测基准")
    return value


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
    portfolio["properties"]["allocation"] = _object(
        method={"enum": ["inverse_volatility", "minimum_variance"]},
        window={"type": "integer", "minimum": 10, "maximum": 252},
        strength={"type": "integer", "minimum": 1, "maximum": 95},
    )
    items = {
        "type": "array", "minItems": 1, "items": entry,
        "if": {"maxItems": 1},
        "then": {"items": {"properties": {"weight": {"const": 1}}}},
        "else": {"items": {"properties": {"weight": {"exclusiveMaximum": 1}}}},
    }
    optional_risk = {"type": ["object", "null"]}
    case_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["portfolio", "strategies"],
        "if": {"properties": {"portfolio": {"required": ["allocation"]}}},
        "then": {"properties": {"strategies": {"minItems": 2, "maxItems": 8}}},
        "properties": {
            "portfolio": portfolio,
            "strategies": items,
            "signal_risk": optional_risk,
            "account_risk": optional_risk,
        },
    }
    cases = {
        "type": "object", "minProperties": 1,
        "propertyNames": {"pattern": "^[a-z]", "maxLength": 64, "not": {"pattern": "[^a-z0-9_]"}},
        "additionalProperties": case_schema,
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


TRADING_DEFAULTS = dict(open_cost=0.0005, close_cost=0.0015, min_cost=5.0, slippage_bps=10.0,
                        min_slippage_ticks=1, max_participation=0.0)


def runtime_section(name):
    path = Path("configs/runtime.json")
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        doc = json.loads(raw, object_pairs_hook=_unique)
    except ValueError as exc:
        raise ValueError(f"{path} 解析失败，{exc}") from exc
    if not isinstance(doc, dict) or set(doc) - {"trading", "cleanup", "resources", "market"}:
        raise ValueError(f"{path} 只支持 trading、cleanup、resources 和 market 配置对象")
    section = doc.get(name, {})
    if not isinstance(section, dict):
        raise ValueError(f"{path} 的 {name} 必须是对象")
    return section


def _trading_value(name, value, source):
    if name == "min_slippage_ticks":
        if type(value) is not int or value < 0:
            raise ValueError(f"{source} 必须为非负整数")
        return value
    if name == "max_participation":
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise ValueError(f"{source} 必须在 0 到 1 之间，0 表示关闭容量限制")
        return float(value)
    cap = {"slippage_bps": 10000, "min_cost": math.inf}.get(name, 1)
    if type(value) not in (int, float) or not 0 <= value < cap:
        bound = "" if cap == math.inf else f"且小于 {cap}"
        raise ValueError(f"{source} 必须是非负有限数{bound}")
    try:
        return float(value)
    except OverflowError as exc:
        raise ValueError(f"{source} 数值过大") from exc


def trading_options(overrides):
    result = TRADING_DEFAULTS.copy()
    for name, value in runtime_section("trading").items():
        if name not in result:
            raise ValueError(f"configs/runtime.json 未知交易参数 trading.{name}")
        result[name] = _trading_value(name, value, f"trading.{name}")
    for name in result:
        if overrides.get(name) is not None:
            result[name] = _trading_value(name, overrides[name], f"--{name.replace('_', '-')}")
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
    signal_risk: dict | None = None
    account_risk: dict | None = None
    allocation: dict | None = None


def parse_config(raw):
    """Reject malformed input, loading only signal modules requested by this file."""
    from .risk import normalize_account_risk, normalize_signal_risk

    doc = json.loads(raw, object_pairs_hook=_unique, parse_float=_number, parse_constant=_number)
    validator = Draft202012Validator(schema(include_modules=False))
    error = next(validator.iter_errors(doc), None)
    if error:
        if error.validator in ("minItems", "maxItems") and "then" in error.absolute_schema_path:
            raise ValueError(f"{_path(error.absolute_path)} 动态分配需要 2 到 8 个策略")
        raise ValueError(f"{_path(error.absolute_path)}  {error.message}")
    cases = {}
    for key, case in doc["cases"].items():
        base = f"cases.{key}.strategies"
        signals = []
        for i, item in enumerate(case["strategies"]):
            path = f"{base}[{i}]"
            try:
                from .research.lab import load_signal

                cls = load_signal(item["name"])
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
        signal_risk = normalize_signal_risk(case.get("signal_risk"))
        account_risk = normalize_account_risk(case.get("account_risk"))
        if signal_risk is not None:
            case["signal_risk"] = signal_risk
        elif "signal_risk" in case:
            del case["signal_risk"]
        if account_risk is not None:
            case["account_risk"] = account_risk
        elif "account_risk" in case:
            del case["account_risk"]
        cases[key] = Case(
            **case["portfolio"],
            signals=tuple(signals),
            signal_risk=signal_risk,
            account_risk=account_risk,
        )
    return doc, cases


if __name__ == "__main__":
    print(json.dumps(schema(), ensure_ascii=False, indent=2))
