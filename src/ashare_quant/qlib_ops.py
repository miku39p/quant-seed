"""Index-based Qlib operators shared by research, simulation and daily signals."""

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import qlib
from qlib.config import C
from qlib.constant import REG_CN
from qlib.data import ops
from qlib.data.ops import Operators


class Delta(ops.Delta):
    """shift(N) needs N previous observations, not a window including today."""

    def get_extended_window_size(self):
        left, right = self.feature.get_extended_window_size()
        return left + max(self.N, 0), right + max(-self.N, 0)


class EMA(ops.EMA):
    """Always seed the recurrence at the same calendar origin, even for a single date."""

    def _load_internal(self, instrument, start_index, end_index, *args):
        series = super()._load_internal(instrument, 0, end_index, *args)
        return series.loc[start_index:]


_ACTIVE_SESSION = ContextVar("qlib_active_session", default=None)
_INIT_LOCK = threading.Lock()
_LAST_INIT_KEY = None


def _freeze(value, *, resolve_path=False):
    if isinstance(value, Path) or (resolve_path and isinstance(value, str)):
        return str(Path(value).resolve())
    if isinstance(value, dict):
        return tuple(sorted((k, _freeze(v, resolve_path=resolve_path)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v, resolve_path=resolve_path) for v in value)
    return value


def _session_key(kwargs):
    return tuple(sorted((k, _freeze(v, resolve_path=(k == "provider_uri"))) for k, v in kwargs.items()))


def _provider_matches(kwargs):
    if "provider_uri" not in kwargs:
        return True
    uri = kwargs["provider_uri"]
    expected = str(Path(uri).resolve()) if isinstance(uri, (str, Path)) else uri
    actual = getattr(getattr(C, "dpm", None), "provider_uri", None)
    if isinstance(expected, str) and isinstance(actual, dict):
        return actual.get("__DEFAULT_FREQ") == expected
    return actual == expected


def initialize(**kwargs):
    global _LAST_INIT_KEY
    key = _session_key(kwargs)
    with _INIT_LOCK:
        if (
            _ACTIVE_SESSION.get() == key
            and _LAST_INIT_KEY == key
            and getattr(C, "registered", False)
            and getattr(Operators, "Delta", None) is Delta
            and getattr(Operators, "EMA", None) is EMA
            and _provider_matches(kwargs)
        ):
            return
        _LAST_INIT_KEY = None
        qlib.init(region=REG_CN, kernels=1, logging_level=40, custom_ops=[Delta, EMA], **kwargs)
        _LAST_INIT_KEY = key


@contextmanager
def session(**kwargs):
    """Reuse one Qlib initialization across chunked reads on an immutable snapshot."""
    key = _session_key(kwargs)
    initialize(**kwargs)
    token = _ACTIVE_SESSION.set(key)
    try:
        yield
    finally:
        _ACTIVE_SESSION.reset(token)
