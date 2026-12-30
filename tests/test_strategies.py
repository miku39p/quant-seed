"""Run with python -m unittest discover -s tests. No market data required."""

import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from ashare_quant import strategies


class StrategyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))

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

    def test_ties_respect_code_order_at_cutoff_and_with_full_selection(self):
        codes = [f"SH{600000 + i}" for i in reversed(range(60))]
        sample = pd.DataFrame({"close": [10 + i % 3 for i in range(60)], "previous": 10}, index=codes)
        expected = sorted(codes, key=lambda code: (-sample.at[code, "close"], code))
        for count in (7, 60):
            all_scores = []
            picks = strategies.load("momentum").rank_targets(
                sample, SimpleNamespace(count=count), scores_out=all_scores)
            self.assertEqual(picks.index.tolist(), expected[:count])
            self.assertEqual(all_scores[0].index.tolist(), codes)

    def test_strategy_library_metadata_and_scores(self):
        from ashare_quant.research import validate_expressions
        from ashare_quant.web.models import catalog

        names = ["amplitude", "beta", "corr", "double_ma", "kmid", "low_volatility", "ma_deviation",
                 "momentum", "multi_factor", "rank", "reversal", "rsv", "sump", "volume_momentum",
                 "volume_ratio"]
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

    def test_qlib_factor_scores(self):
        codes = list("abcdef")
        args = SimpleNamespace(lookback=20, count=2)

        rsv = pd.DataFrame({
            "close": [11.0, 9.0, 12.0, 10.0, 10.0, 10.0],
            "low_min": [8.0, 8.0, 8.0, 8.0, 8.0, 10.0],
            "high_max": [12.0, 12.0, 12.0, 12.0, 12.0, 10.0],
            "observations": [20, 20, 20, 19, 20, 20],
        }, index=codes)
        rsv.loc["e", "low_min"] = 0.0
        picks = strategies.load("rsv").rank_targets(rsv, args)
        self.assertEqual(picks.index.tolist(), ["c", "a"])
        self.assertAlmostEqual(picks.score.iloc[0], 1.0)
        self.assertEqual(strategies.load("rsv").history(args), 19)

        ranked = pd.DataFrame({
            "close": [10.0] * 6,
            "rank": [0.9, 0.2, 0.8, np.nan, 0.5, 0.7],
            "observations": [20, 20, 20, 20, 19, 20],
        }, index=codes)
        picks = strategies.load("rank").rank_targets(ranked, args)
        self.assertEqual(picks.index.tolist(), ["a", "c"])
        self.assertAlmostEqual(picks.score.iloc[0], 0.9)

        corr = pd.DataFrame({
            "close": [10.0] * 6,
            "corr": [0.8, -0.2, 0.5, np.nan, 0.1, 0.4],
            "observations": [20, 20, 20, 20, 19, 20],
            "volume_observations": [20, 20, 20, 20, 20, 20],
        }, index=codes)
        picks = strategies.load("corr").rank_targets(corr, args)
        self.assertEqual(picks.index.tolist(), ["a", "c"])
        self.assertAlmostEqual(picks.score.iloc[1], 0.5)
        self.assertEqual(strategies.load("corr").history(SimpleNamespace(lookback=2)), 1)

        sump = pd.DataFrame({
            "close": [10.0] * 6,
            "gain": [8.0, 2.0, 5.0, 4.0, 9.0, 1.0],
            "abs_change": [10.0, 10.0, 10.0, 10.0, 0.0, 10.0],
            "observations": [20, 20, 20, 19, 20, 20],
        }, index=codes)
        picks = strategies.load("sump").rank_targets(sump, args)
        self.assertEqual(picks.index.tolist(), ["a", "c"])
        self.assertAlmostEqual(picks.score.iloc[0], 0.8)
        self.assertEqual(strategies.load("sump").history(args), 20)

        beta = pd.DataFrame({
            "close": [10.0, 10.0, 20.0, 10.0, 10.0, 0.0],
            "slope": [0.4, 0.1, 0.6, 0.3, 0.5, 0.2],
            "observations": [20, 20, 20, 19, 20, 20],
        }, index=codes)
        picks = strategies.load("beta").rank_targets(beta, args)
        self.assertEqual(picks.index.tolist(), ["e", "a"])
        self.assertAlmostEqual(picks.score.iloc[0], 0.05)
        self.assertAlmostEqual(picks.score.iloc[1], 0.04)

        kmid = pd.DataFrame({
            "close": [11.0, 9.0, 10.5, 12.0, 10.0, 10.0],
            "open": [10.0, 10.0, 10.0, 0.0, 10.0, np.nan],
        }, index=codes)
        picks = strategies.load("kmid").rank_targets(kmid, SimpleNamespace(count=2))
        self.assertEqual(picks.index.tolist(), ["a", "c"])
        self.assertAlmostEqual(picks.score.iloc[0], 0.1)
        self.assertEqual(strategies.load("kmid").history(SimpleNamespace()), 1)
        self.assertEqual(strategies.load("kmid").parameters, {})
