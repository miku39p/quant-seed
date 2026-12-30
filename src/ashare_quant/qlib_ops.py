"""Index-based Qlib operators shared by research, simulation and daily signals."""

import qlib
from qlib.constant import REG_CN
from qlib.data import ops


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


def initialize(**kwargs):
    qlib.init(region=REG_CN, kernels=1, logging_level=40, custom_ops=[Delta, EMA], **kwargs)
