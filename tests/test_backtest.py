"""End-to-end Qlib checks with a tiny local snapshot, no external data needed."""

import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path

import numpy as np
import pandas as pd

from ashare_quant.cli import parse_args, run_experiment


def snapshot(root):
    dates = pd.bdate_range("2025-01-06", periods=9).strftime("%Y-%m-%d")
    for folder in ["calendars", "instruments"]:
        (root / folder).mkdir()
    for name, values in [("day", dates[:-1]), ("day_future", dates)]:
        (root / f"calendars/{name}.txt").write_text("\n".join(values) + "\n")
    # A leaves at the first fill. Its prior-day eligibility and later liquidation both matter.
    (root / "instruments/csi300.txt").write_text(
        f"SH600001\t{dates[0]}\t{dates[2]}\nSH600002\t{dates[0]}\t{dates[-1]}\n"
    )
    (root / "instruments/csi500.txt").write_text(f"SH600002\t{dates[0]}\t{dates[-1]}\n")
    for name, prices in [
        ("sh600001", [10, 10.3, 10.6, 10.7, 10.9, 11, 11, 11]),
        ("sh600002", [10, 10, 10, 10, 10.1, 10.2, 10.3, 10.4]),
        ("sh000300", [100] * 8),
    ]:
        folder = root / "features" / name
        folder.mkdir(parents=True)
        for field, series in {"close": prices, "open": prices, "factor": [1] * 8,
                              "volume": [1e6] * 8, "change": [0] * 8}.items():
            np.array([0, *series], dtype="<f4").tofile(folder / f"{field}.day.bin")


def case(universe="csi300", interval=2, count=1, windows=(2,)):
    return dict(portfolio=dict(universe=universe, exposure=0.8, interval=interval),
                strategies=[dict(name="momentum", weight=1 / len(windows), count=count,
                                 params=dict(lookback=w)) for w in windows])


class BacktestTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(temp))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        snapshot(Path(temp))

    def execute(self, cases, end="2025-01-15"):
        config = {"version": 1, "cases": cases}
        Path("test.json").write_text(json.dumps(config))
        args = parse_args(["backtest", "--config", "test.json", "--start", "2025-01-09",
                           "--end", end, "--data", ".", "--cash", "100000"])
        root = run_experiment(args)
        self.assertEqual(json.loads((root / "input.json").read_text()), config)
        self.assertEqual(json.loads((root / "manifest.json").read_text())["status"], "success")
        return root

    def test_net_orders_and_independent_accounts(self):
        mixed = case(windows=(1, 2))
        other = case("csi500", interval=1)
        root = self.execute({"mixed": mixed, "other": other})
        self.assertTrue((root / "comparison.html").is_file())
        folder = root / "cases/mixed"
        targets = pd.read_csv(folder / "targets.csv")
        self.assertEqual(targets.instrument.tolist(), ["SH600001", "SH600002", "SH600002"])
        np.testing.assert_allclose(targets.target_weight, 0.8)
        parts = pd.read_csv(folder / "contributions.csv")
        self.assertEqual(parts.strategy_index.tolist(), [0, 1] * 3)
        np.testing.assert_allclose(parts.contribution, 0.4)
        self.assertNotEqual(parts.score.iloc[0], parts.score.iloc[1])
        orders = pd.read_csv(folder / "orders.csv")
        self.assertFalse(orders.duplicated(["trade_date", "instrument"]).any())
        self.assertEqual(orders.side.tolist()[:3], ["BUY", "SELL", "BUY"])
        other_targets = pd.read_csv(root / "cases/other/targets.csv")
        self.assertEqual(other_targets.instrument.tolist(), ["SH600002"] * 5)
        alone = self.execute({"mixed": mixed})
        self.assertFalse((alone / "comparison.html").exists())
        pd.testing.assert_frame_equal(pd.read_csv(folder / "equity.csv"),
                                      pd.read_csv(alone / "cases/mixed/equity.csv"))

    def test_failure_retains_successful_cases(self):
        with self.assertRaisesRegex(ValueError, "实验未完成"):
            self.execute({"too_many": case(count=3), "warmup": case(windows=(10,)),
                          "missing": case("csi800"), "ok": case()})
        root, = Path("runs").iterdir()
        status = json.loads((root / "manifest.json").read_text())
        self.assertEqual(status["status"], "incomplete")
        self.assertIn("预热", status["cases"]["warmup"]["error"])
        self.assertIn("csi800", status["cases"]["missing"]["error"])
        self.assertIn("有效成分", status["cases"]["too_many"]["error"])
        self.assertTrue((root / "cases/ok/report.html").is_file())
        self.assertFalse((root / "comparison.html").exists())
