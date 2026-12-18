"""Independent factor research modules (strictly isolated from backtest execution)."""

from ..strategies._expressions import validate_expressions
from .factor import evaluate_correlation, evaluate_factor, factor_catalog
from .labels import DEFAULT_HORIZONS, MAX_HORIZON, ForwardLabels, forward_returns, parse_horizons

__all__ = [
    "DEFAULT_HORIZONS",
    "MAX_HORIZON",
    "ForwardLabels",
    "evaluate_correlation",
    "evaluate_factor",
    "factor_catalog",
    "forward_returns",
    "parse_horizons",
    "validate_expressions",
]
