"""Discover trusted strategy files and refresh their definitions in the Web process."""

from hashlib import sha256
from importlib import import_module, invalidate_caches
from importlib.util import module_from_spec, spec_from_file_location
import sys
from pathlib import Path
from threading import RLock

_lock = RLock()
_versions = {}


def available():
    return sorted(p.stem for p in Path(__path__[0]).glob("*.py")
                  if p.stem.isidentifier() and not p.stem.startswith("_") and p.is_file())


def load(name):
    with _lock:
        if name not in available():
            raise ValueError(f"未知策略 {name}")
        source = Path(__path__[0], name + ".py")
        try:
            code = source.read_bytes()
            stamp = (source, sha256(code).digest())
            if name not in _versions:
                invalidate_caches()
            module = import_module(f".{name}", __name__)
            if name in _versions and _versions[name] != stamp:
                # Reload trusted source without writing bytecode in the read-only service.
                spec = spec_from_file_location(module.__name__, source)
                updated = module_from_spec(spec)
                sys.modules[module.__name__] = updated
                try:
                    exec(compile(code, str(source), "exec", dont_inherit=True), vars(updated))
                    if not hasattr(updated, "Strategy"):
                        raise AttributeError("缺少 Strategy")
                except BaseException:
                    sys.modules[module.__name__] = module
                    raise
                globals()[name] = module = updated
            _versions[name] = stamp
            return module.Strategy
        except (OSError, ImportError, AttributeError, SyntaxError) as exc:
            raise ValueError(f"无法加载策略 {name}") from exc
