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
            Path(tmp, "my_signal.py").write_text('class Strategy: title = "测试"\n')
            self.assertEqual(strategies.available(), ["my_signal"])
            self.assertEqual(strategies.load("my_signal").title, "测试")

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
