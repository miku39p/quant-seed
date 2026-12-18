"""Build strategy display metadata for forms and reports from strategy schemas and optional display-only JSON."""

import json
import logging
from pathlib import Path

from jsonschema import Draft202012Validator

from . import strategies
from .config import _number, _unique


def _read_display(path, model):
    meta = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique,
                      parse_float=_number, parse_constant=_number)
    if not isinstance(meta, dict) or meta.keys() - {"title", "description", "style", "logic", "risk", "parameters"}:
        raise ValueError("展示配置仅支持 title、description、style、logic、risk 和 parameters")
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
        if any(not isinstance(item[k], str) for k in ("title", "description", "style", "logic", "risk") if k in item):
            raise ValueError("title 和 description 必须为文本")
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
