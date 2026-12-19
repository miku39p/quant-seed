"""Run with python -m unittest discover -s tests. No market data required."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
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

    def test_strategy_library_metadata_and_scores(self):
        from ashare_quant.research import validate_expressions
        from ashare_quant.web.models import catalog

        names = ["amplitude", "double_ma", "low_volatility", "ma_deviation", "momentum", "multi_factor",
                 "reversal", "volume_momentum", "volume_ratio"]
        self.assertTrue(set(names).issubset(strategies.available()))
        models = catalog()["models"]
        self.assertEqual(catalog()["warnings"], [])
        for name in names:
            for field in ("title", "description", "style", "logic", "formula", "risk"):
                self.assertIsInstance(models[name].get(field), str, f"{name}.{field}")
                self.assertTrue(models[name][field].strip(), f"{name}.{field}")
            for parameter in models[name]["parameters"].values():
                self.assertTrue(parameter["description"].strip(), name)
            cls = strategies.load(name)
            args = SimpleNamespace(count=2, **{k: v["default"] for k, v in models[name]["parameters"].items()})
            self.assertGreaterEqual(cls.history(args), 1)
            validate_expressions(cls.fields(args).values())

    def test_new_strategy_scores(self):
        codes = list("abcdef")
        low = pd.DataFrame({"close": [10.0] * 6, "volatility": [0.03, 0.01, 0.02, np.nan, 0.05, 0.04],
                            "observations": [20, 20, 20, 20, 19, 20]}, index=codes)
        picks = strategies.load("low_volatility").rank_targets(low, SimpleNamespace(lookback=20, count=2))
        self.assertEqual(picks.index.tolist(), ["b", "c"])

        vm = pd.DataFrame({"close": [12.0, 12.0, 9.0, 11.0, 12.0, 10.0],
                           "previous": [10.0] * 6,
                           "short_volume": [200.0, 50.0, 50.0, 100.0, 100.0, 100.0],
                           "long_volume": [100.0, 100.0, 100.0, 100.0, 0.0, 100.0],
                           "observations": [20, 20, 20, 20, 20, 19]}, index=codes)
        args = SimpleNamespace(lookback=20, short_window=5, count=3)
        picks = strategies.load("volume_momentum").rank_targets(vm, args)
        self.assertEqual(picks.index.tolist(), ["a", "d", "b"])
        self.assertAlmostEqual(picks.score.iloc[2], 0.1)  # 缩量上涨按量比 0.5 折减
        with self.assertRaises(ValueError):
            strategies.load("volume_momentum").history(SimpleNamespace(lookback=5, short_window=10))

        mf = pd.DataFrame({"close": [12.0, 9.0, 11.0, 10.5, 8.0, 13.0],
                           "previous": [10.0] * 6,
                           "volatility": [0.03, 0.01, 0.02, 0.025, 0.015, 0.04],
                           "return_count": [20] * 6,
                           "average": [11.0, 9.5, 10.5, 10.2, 9.0, 11.5],
                           "observations": [20, 20, 20, 19, 20, 20]}, index=codes)
        scores = strategies.load("multi_factor").score(mf, SimpleNamespace(lookback=20))
        self.assertNotIn("d", scores.dropna().index)
        valid = scores.dropna()
        self.assertEqual(len(valid), 5)
        self.assertTrue(((valid > 0) & (valid <= 1)).all())
        keep = list("abcef")
        parts = [pd.Series([0.2, -0.1, 0.1, -0.2, 0.3], index=keep),
                 -mf.loc[keep, "volatility"], mf.loc[keep, "close"] / mf.loc[keep, "average"] - 1]
        expected = sum(p.rank(pct=True) for p in parts) / 3
        for code in valid.index:
            self.assertAlmostEqual(valid[code], expected[code])
