"""Independent factor research modules (strictly isolated from backtest execution)."""

from .factor import evaluate_factor, factor_catalog, validate_expressions
from .labels import DEFAULT_HORIZONS, MAX_HORIZON, ForwardLabels, forward_returns, parse_horizons

__all__ = [
    "DEFAULT_HORIZONS",
    "MAX_HORIZON",
    "ForwardLabels",
    "evaluate_factor",
    "factor_catalog",
    "forward_returns",
    "parse_horizons",
    "validate_expressions",
]
