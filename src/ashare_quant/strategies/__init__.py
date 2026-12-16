"""从 strategies 包中发现策略，仅导入用户选择的模块。"""

from importlib import import_module
from pkgutil import iter_modules


def available():
    return sorted(m.name for m in iter_modules(__path__)
                  if not m.ispkg and m.name.isidentifier() and not m.name.startswith("_"))


def load(name):
    if name not in available():
        raise ValueError(f"未知策略 {name}")
    return import_module(f".{name}", __name__).Strategy
