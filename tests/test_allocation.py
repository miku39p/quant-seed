import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path

import numpy as np
import pandas as pd

from ashare_quant import paper
from ashare_quant.web import signal_tracks
from ashare_quant.allocation import allocate
from ashare_quant.attribution import attribute
from ashare_quant.cli import parse_args, run_experiment
from ashare_quant.config import parse_config
from ashare_quant.signals import generate_signals


def document(method="inverse_volatility", interval=3):
    portfolio = dict(universe="csi300", interval=interval, exposure=0.9,
                     allocation=dict(method=method, window=10, strength=80))
    strategies = [dict(name=name, weight=0.5, count=1, params={"lookback": 2})
                  for name in ("momentum", "reversal")]
    return dict(version=1, cases=dict(mix=dict(portfolio=portfolio, strategies=strategies)))


class AllocationTests(unittest.TestCase):
    def test_validation(self):
        for key, value in [("window", 9), ("window", 253), ("strength", 100),
                           ("strength", False), ("method", "unknown")]:
            doc = document()
            doc["cases"]["mix"]["portfolio"]["allocation"][key] = value
            with self.assertRaises(ValueError):
                parse_config(json.dumps(doc))
        doc = document()
        only = doc["cases"]["mix"]["strategies"].pop()
        only["weight"] = 1
        doc["cases"]["mix"]["strategies"] = [only]
        with self.assertRaisesRegex(ValueError, "动态分配"):
            parse_config(json.dumps(doc))

    def test_weights_and_fallbacks(self):
        returns = pd.DataFrame([[.01, .02], [-.01, -.02]] * 5, index=pd.bdate_range("2025-01-01", periods=10))
        for method, expected in [("inverse_volatility", .1 + .8 * 2 / 3), ("minimum_variance", .9)]:
            case = parse_config(json.dumps(document(method)))[1]["mix"]
            result, event = allocate(case, returns)
            self.assertAlmostEqual(result.signals[0].weight, expected)
            self.assertAlmostEqual(sum(event["weights"]), 1)
            self.assertAlmostEqual(event["correlation"][0][1], 1)
            self.assertEqual(case.signals[0].weight, .5)
            for frame in [returns * 0, returns.iloc[:7], returns.mask(returns > 0)]:
                unchanged, event = allocate(case, frame)
                self.assertIs(unchanged, case)
                self.assertTrue(event["fallback"])
                json.dumps(event, allow_nan=False)

    def test_nonfinite_returns_exclude_the_entire_day(self):
        frame = pd.DataFrame([[.01, .02], [-.01, -.02]] * 5, index=pd.bdate_range("2025-01-01", periods=10))
        frame.iloc[0, 0] = np.inf
        frame.iloc[-1, 1] = -np.inf
        sparse = frame.copy()
        sparse.iloc[1, 0] = np.nan
        for method in ("inverse_volatility", "minimum_variance"):
            case = parse_config(json.dumps(document(method)))[1]["mix"]
            _, event = allocate(case, frame)
            self.assertEqual(event["observations"], 8)
            self.assertIsNone(event["fallback"])
            self.assertEqual(event["weights"], allocate(case, frame.iloc[1:-1])[1]["weights"])
            json.dumps(event, allow_nan=False)
            unchanged, event = allocate(case, sparse)
            self.assertIs(unchanged, case)
            self.assertEqual(event["observations"], 7)

    def test_minimum_variance_uses_off_diagonal_covariance(self):
        doc = document("minimum_variance")
        strategies = doc["cases"]["mix"]["strategies"]
        strategies.append(dict(strategies[0]))
        for item in strategies:
            item["weight"] = 1 / 3
        case = parse_config(json.dumps(doc))[1]["mix"]
        x = np.array([-1, 1] * 5)
        frame = pd.DataFrame({"a": x, "b": x, "c": -x}, index=pd.bdate_range("2025-01-01", periods=10))
        _, event = allocate(case, frame)
        a, b, c = event["weights"]
        self.assertAlmostEqual(a, b)
        self.assertGreater(c, a)
        self.assertAlmostEqual(event["correlation"][1][2], -1)

    def test_backtest_signal_parity_and_no_future_leakage(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        days = pd.bdate_range("2025-01-06", periods=32).strftime("%Y-%m-%d")
        Path("calendars").mkdir()
        Path("instruments").mkdir()
        for name in ["day", "day_future"]:
            Path(f"calendars/{name}.txt").write_text("\n".join(days) + "\n")
        Path("instruments/csi300.txt").write_text("".join(
            f"{code}\t{days[0]}\t{days[-1]}\n" for code in ["SH600001", "SH600002"]))
        x = np.arange(len(days))
        for code, prices in [("sh600001", 10 + .04*x + .01*np.sin(x)),
                             ("sh600002", 20 - .13*x + .10*np.sin(2*x)), ("sh000300", 100 + x)]:
            folder = Path("features") / code
            folder.mkdir(parents=True)
            for field, values in dict(open=prices, close=prices, volume=x*0+1e6,
                                      factor=x*0+1, amount=x*0+100000, change=x*0).items():
                np.array([0, *values], dtype="<f4").tofile(folder / f"{field}.day.bin")
        path = Path("mix.json")
        doc = document("minimum_variance")
        path.write_text(json.dumps(doc))
        early = generate_signals(Path("."), requested_date=days[2], config_path=path, pure=True)
        self.assertEqual(early["allocation_detail"]["observations"], 0)
        self.assertIn("不足", early["allocation_detail"]["fallback"])
        args = parse_args(["backtest", "--config", str(path), "--data", ".", "--start", days[16],
                           "--end", days[-2], "--export-html"])
        out = run_experiment(args) / "cases/mix"
        metrics = json.loads((out / "metrics.json").read_text())
        analysis = attribute(out, doc["cases"]["mix"], metrics)
        events = analysis["allocations"]
        self.assertEqual(len(events), metrics["rebalances"])
        self.assertEqual(len(analysis["pnl_correlation"]), 2)
        self.assertGreater(events[0]["weights"][0], .5)
        targets = pd.read_csv(out / "targets.csv")
        for event in events:
            day = event["signal_date"]
            self.assertEqual(event["end"], day)
            self.assertEqual(event["observations"], 10)
            result = generate_signals(Path("."), requested_date=day, config_path=path, pure=True)
            self.assertEqual(result["allocation_detail"]["weights"], event["weights"])
            self.assertEqual(result["allocation_detail"]["sample_sha256"], event["sample_sha256"])
            rows = targets[targets.signal_date == day]
            np.testing.assert_allclose(rows.target_weight, [r["target_weight"] for r in result["targets"]])
        self.assertIn("策略资金分配", (out / "report.html").read_text())
        track = signal_tracks.create(Path.cwd(), run_id=out.parents[1].name, case_key="mix", start=days[15])
        account = paper.open_account(Path.cwd(), name="动态组合", track_id=track["id"], start=days[15],
                                     cash=1000000, benchmark="SH000300", auto=False)["id"]
        paper.advance(Path.cwd(), account, until=days[22], limit=10)
        self.assertIsNone(paper.compare(Path.cwd(), account)["first_difference"])
        signal = paper.history(account, Path.cwd())["curve"][0]["signal"]
        self.assertEqual(signal["allocation_detail"]["weights"], events[0]["weights"])
        for field in ("open", "close"):
            quote = Path(f"features/sh600001/{field}.day.bin")
            arr = np.fromfile(quote, dtype="<f4")
            arr[17:] = 10000
            arr.tofile(quote)
        first = generate_signals(Path("."), requested_date=days[15], config_path=path, pure=True)
        self.assertEqual(first["allocation_detail"]["sample_sha256"], events[0]["sample_sha256"])
        events[0]["weights"] = [.1, .9]
        (out / "allocations.json").write_text(json.dumps(events))
        with self.assertRaisesRegex(ValueError, "选股记录与策略配置不一致"):
            attribute(out, doc["cases"]["mix"], metrics)
