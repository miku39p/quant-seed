"""Independent factor research modules (strictly isolated from backtest execution)."""

from ..strategies._expressions import validate_expressions
from .factor import evaluate_correlation, evaluate_factor, factor_catalog
from .labels import DEFAULT_HORIZONS, MAX_HORIZON, ForwardLabels, forward_returns, parse_horizons
from .regime import (
    DEFAULT_RULE_CONFIG,
    REGIME_LABELS,
    REGIME_ORDER,
    classify_market,
    evaluate_factor_regimes,
    evaluate_return_regimes,
    validate_rule_config,
)

__all__ = [
    "DEFAULT_HORIZONS",
    "DEFAULT_RULE_CONFIG",
    "MAX_HORIZON",
    "REGIME_LABELS",
    "REGIME_ORDER",
    "ForwardLabels",
    "classify_market",
    "evaluate_correlation",
    "evaluate_factor",
    "evaluate_factor_regimes",
    "evaluate_return_regimes",
    "factor_catalog",
    "forward_returns",
    "parse_horizons",
    "validate_expressions",
    "validate_rule_config",
]
