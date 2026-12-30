"""Backward-compatible alias for ashare_quant.resources."""

import sys

from .. import resources as _resources

sys.modules[__name__] = _resources
