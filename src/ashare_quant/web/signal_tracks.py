"""Backward-compatible alias for ashare_quant.signal_tracks."""

import sys

from .. import signal_tracks as _signal_tracks

sys.modules[__name__] = _signal_tracks
