import json
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from ashare_quant.metrics import performance
from ashare_quant.report_view import calendar_returns


def history(nav, *, benchmark=None, dates=None):
    idx = pd.bdate_range("2024-01-01", periods=len(nav)) if dates is None else pd.to_datetime(dates)
    return pd.DataFrame(dict(nav=nav, benchmark_nav=benchmark if benchmark is not None else 1.0,
                             turnover=np.where(np.arange(len(nav)) == 0, 0.6, 0)), index=idx)


class PerformanceTests(unittest.TestCase):
    def test_switched_report_uses_previous_month_and_year_end(self):
        daily = history([1.05, 1.1, 0.9, 1.2], dates=["2024-12-30", "2024-12-31", "2025-01-02", "2025-02-03"])
        _, monthly, yearly = performance(daily)
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        view = dict(dates=daily.index.strftime("%Y-%m-%d").tolist(), nav=[1, 1.1, 0.99, 1.188])
        for unit, frame, expected in [("month", monthly, [0.1, -0.1, 0.2]), ("year", yearly, [0.1, 0.08])]:
            frame.to_csv(folder / f"{unit}ly.csv", index_label=unit)
            result = calendar_returns(folder, unit, view)
            np.testing.assert_allclose([row["benchmark_return"] for row in result], expected)
            np.testing.assert_allclose([row["excess_return"] for row in result], frame.net_return - expected, atol=1e-14)

    def test_first_day_loss_and_recovery(self):
        daily = history([0.9, 0.8, 0.95, 1.0])
        m, _, _ = performance(daily)
        self.assertAlmostEqual(m["max_drawdown"], -0.2)
        self.assertIsNone(m["drawdown_peak"])
        self.assertEqual(m["drawdown_trough"], "2024-01-02")
        self.assertEqual(m["recovery_date"], "2024-01-04")
        self.assertEqual(m["recovery_days"], 2)
        self.assertEqual(m["drawdown_duration"], 4)
        self.assertAlmostEqual(daily.net_return.iloc[0], -0.1)
        self.assertAlmostEqual(m["average_daily_turnover"], 0.15)

    def test_unrecovered_latest_peak(self):
        m, _, _ = performance(history([1.1, 1.1, 0.88, 1.0]))
        self.assertEqual(m["drawdown_peak"], "2024-01-02")
        self.assertEqual(m["recovery_status"], "unrecovered")
        self.assertIsNone(m["recovery_date"])
        self.assertIsNone(m["recovery_days"])
        self.assertEqual(m["drawdown_duration"], 2)

    def test_calendar_boundary_compounding_and_benchmark(self):
        daily = history([1.1, 0.99, 1.188, 1.188], benchmark=[1.0, 1.1, 1.1, 1.1],
                        dates=["2023-12-29", "2024-01-02", "2024-01-31", "2024-02-01"])
        m, monthly, yearly = performance(daily)
        np.testing.assert_allclose(monthly.net_return, [0.1, 0.08, 0])
        np.testing.assert_allclose(monthly.benchmark_return, [0, 0.1, 0])
        np.testing.assert_allclose(yearly.net_return, [0.1, 0.08])
        np.testing.assert_allclose(yearly.trading_days, [1, 3])
        self.assertAlmostEqual(m["excess_return"], 0.088)
        self.assertAlmostEqual(m["monthly_win_rate"], 2 / 3)

    def test_ratios_and_turnover(self):
        daily = history([1.01, 0.9999] * 126)
        m, _, _ = performance(daily)
        r = np.diff(np.r_[1, daily.nav]) / np.r_[1, daily.nav[:-1]]
        self.assertAlmostEqual(m["annualized_return"], -0.0001)
        self.assertAlmostEqual(m["annualized_volatility"], np.std(r, ddof=1) * math.sqrt(252))
        self.assertAlmostEqual(m["sharpe_ratio"], np.mean(r) * math.sqrt(252) / np.std(r, ddof=1))
        self.assertAlmostEqual(m["calmar_ratio"], -0.01)
        self.assertAlmostEqual(m["total_turnover_rate"], 0.6)

    def test_no_drawdown_short_or_constant_history(self):
        for values in ([1], [1, 1], [1.01, 1.0201]):
            m, _, _ = performance(history(values))
            self.assertIsNone(m["sharpe_ratio"])
            self.assertIsNone(m["calmar_ratio"])
            self.assertEqual(m["recovery_status"], "no_drawdown")
            self.assertEqual(m["annualized_volatility"], None if len(values) == 1 else 0)
            json.dumps(m, allow_nan=False)

    def test_reject_invalid_history(self):
        for values in ([0], [np.nan], [-1], []):
            daily = history(values)
            with self.assertRaises(ValueError):
                performance(daily)
