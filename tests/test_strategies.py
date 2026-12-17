"""Run with python -m unittest discover -s tests. No market data required."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from ashare_quant import strategies


class StrategyTests(unittest.TestCase):
    def test_discover_new_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(strategies, "__path__", [tmp]):
            Path(tmp, "_helper.py").touch()
            Path(tmp, "my_signal.py").write_text('class Strategy: parameters = {}\n')
            self.assertEqual(strategies.available(), ["my_signal"])
            self.assertEqual(strategies.load("my_signal").parameters, {})

    def test_report_and_form_share_display_title(self):
        from ashare_quant.report import signal_summary
        from ashare_quant.web.models import catalog

        self.assertEqual(catalog()["models"]["momentum"]["title"], "动量")
        with tempfile.TemporaryDirectory() as tmp, patch.object(strategies, "__path__", [tmp]):
            Path(tmp, "custom.py").write_text(
                'class Strategy:\n    parameters = {}\n    description = staticmethod(lambda args: "测试")\n')
            model = strategies.load("custom")
            signal = SimpleNamespace(name="custom", model=model, weight=1, args=SimpleNamespace(count=5))
            case = SimpleNamespace(signals=[signal])
            path = Path(tmp, "custom.json")
            for title in ("短期动量", "动量选股", None):
                if title is None:
                    path.unlink()
                else:
                    path.write_text('{"title":"' + title + '"}')
                expected = title or "custom"
                self.assertEqual(catalog()["models"]["custom"]["title"], expected)
                self.assertTrue(signal_summary(case).startswith(expected + " 100.00%"))

    def test_momentum_and_reversal(self):
        sample = pd.DataFrame({"close": [12, 8, 12, 0, 15, 9],
                               "previous": [10, 10, 10, 9, 0, float("inf")]},
                              index=list("cbadef"))
        args = SimpleNamespace(count=2)
        for name, expected in (("momentum", ["a", "c"]), ("reversal", ["b", "a"])):
            cls = strategies.load(name)
            self.assertEqual(cls.rank_targets(sample, args).index.tolist(), expected)
            with self.assertRaises(ValueError):
                cls.rank_targets(sample, SimpleNamespace(count=4))

    def test_double_ma_requires_full_window(self):
        sample = pd.DataFrame({"close": [20, 20, 20], "fast": [12, 40, 10],
                               "slow": [10, 10, 10], "observations": [20, 19, 20]})
        picks = strategies.load("double_ma").rank_targets(sample, SimpleNamespace(slow=20, count=2))
        self.assertEqual(picks.index.tolist(), [0, 2])
        self.assertAlmostEqual(picks.score.iloc[0], 0.2)
