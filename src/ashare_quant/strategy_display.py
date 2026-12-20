"""Build strategy display metadata for forms and reports from strategy schemas and optional display-only JSON."""

import json
import logging
from pathlib import Path

from jsonschema import Draft202012Validator

from . import strategies
from .config import _number, _unique


DISPLAY_TEXT_FIELDS = ("title", "description", "style", "logic", "formula", "risk")


def _read_display(path, model):
    meta = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique,
                      parse_float=_number, parse_constant=_number)
    if not isinstance(meta, dict) or meta.keys() - {*DISPLAY_TEXT_FIELDS, "parameters"}:
        raise ValueError("展示配置仅支持 title、description、style、logic、formula、risk 和 parameters")
    params = model["parameters"].copy()
    overrides = meta.get("parameters", {})
    if not isinstance(overrides, dict) or overrides.keys() - params.keys():
        raise ValueError("parameters 必须使用 Python 中定义的参数名")
    for key, values in overrides.items():
        if not isinstance(values, dict) or values.keys() - {"title", "description", "default"}:
            raise ValueError(f"{key} 仅支持 title、description 和 default")
        if "default" in values and not Draft202012Validator(params[key]).is_valid(values["default"]):
            raise ValueError(f"{key} 默认值超出 Python 参数约束")
        params[key] = {**params[key], **values}
    for item in (meta, *overrides.values()):
        if any(not isinstance(item[k], str) for k in DISPLAY_TEXT_FIELDS if k in item):
            raise ValueError("名称、简介、风格、逻辑、公式和风险提示必须为文本")
    if "title" in meta:
        meta["title"] = meta["title"].strip() or model["title"]
    return {**model, **meta, "parameters": params}


def strategy_display(name, parameters, warnings=None):
    """Use the module name when the optional display file is missing or invalid."""
    model = dict(title=name, parameters=parameters)
    path = Path(strategies.__path__[0], name + ".json")
    if path.is_file():
        try:
            return _read_display(path, model)
        except (ValueError, OSError, RecursionError) as exc:
            message = f"{path.name} 未生效，使用文件名和默认参数定义。{exc}"
            if warnings is None:
                logging.warning("%s", message)
            else:
                warnings.append(message)
    return model


def strategy_catalog():
    """List supported scoring models and their display metadata."""
    from .research.lab import list_factors, signal_display

    models, warnings = {}, []
    for name in strategies.available():
        try:
            cls = strategies.load(name)
            for key, field in cls.parameters.items():
                if key == "count" or field.get("type") not in ("integer", "number", "string", "boolean"):
                    raise ValueError(f"不支持的参数 {key}")
            json.dumps(cls.parameters, allow_nan=False)
        except Exception:
            logging.exception("无法读取策略 %s", name)
            warnings.append(f"{name}.py 无法加载，请检查策略定义。")
            continue
        models[name] = strategy_display(name, cls.parameters, warnings)
    for item in list_factors():
        try:
            models[item["key"]] = signal_display(item)
        except (ValueError, OSError, RecursionError) as exc:
            warnings.append(f"{item['title']} 无法加载：{exc}")
    return dict(models=models, warnings=warnings)
