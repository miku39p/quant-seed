"""List strategies supported by the backtest form."""

import json
import logging

from .. import strategies
from ..strategy_display import strategy_display


def catalog():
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
    return dict(models=models, warnings=warnings)
