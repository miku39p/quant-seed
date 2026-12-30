"""Factor research, historical membership, correlation and CLI tests."""

import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np

from ashare_quant.cli import parse_args, run_factor_cli
from ashare_quant.research import factor
from ashare_quant.research import (
    evaluate_correlation,
    evaluate_factor,
    factor_catalog,
    forward_returns,
    parse_horizons,
    validate_expressions,
)


class FactorResearchTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.data))
        (self.data / "calendars").mkdir(parents=True)
        (self.data / "instruments").mkdir(parents=True)
        # 40 trading days in 2025 (valid monotonically increasing ISO dates)
        from datetime import date, timedelta
        d = date(2025, 1, 2)
        days = []
        while len(days) < 40:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        self.days = days
        (self.data / "calendars/day.txt").write_text("\n".join(self.days))

        self.codes = [f"SH{600000 + i}" for i in range(1, 11)]  # 10 stocks
        lines = [f"{code}\t{self.days[0]}\t{self.days[-1]}" for code in self.codes]
        (self.data / "instruments/csi300.txt").write_text("\n".join(lines) + "\n")
        (self.data / "instruments/all.txt").write_text("\n".join(lines) + "\n")

        # Create strictly monotonic trending prices: higher stock index -> stronger daily growth.
        # Stock k (k=1..10) grows at daily rate r_k = 0.002 * k, so momentum at T
        # perfectly predicts forward T+1..T+1+N open-to-open return!
        for k, code in enumerate(self.codes, 1):
            folder = self.data / "features" / code.lower()
            folder.mkdir(parents=True)
            rate = 0.002 * k
            t = np.arange(len(self.days), dtype=np.float64)
            close = 10.0 * ((1.0 + rate) ** t)
            open_px = close * 0.998
            high = close * (1.0 + 0.005 * k)
            low = close * (1.0 - 0.005 * k)
            volume = np.full(len(self.days), 1000.0 * k) * (1.0 + 0.01 * t)
            amount = volume * close
            factor = np.ones(len(self.days))
            for name, arr in (
                ("open", open_px),
                ("close", close),
                ("high", high),
                ("low", low),
                ("volume", volume),
                ("amount", amount),
                ("factor", factor),
            ):
                np.asarray([0.0, *arr], dtype="<f4").tofile(folder / f"{name}.day.bin")

    def _write_field(self, code, field, values, offset=0):
        np.asarray([float(offset), *values], dtype="<f4").tofile(
            self.data / "features" / code.lower() / f"{field}.day.bin"
        )

    def test_forward_return_label_alignment(self):
        # Verify exact T -> T+1 open -> T+1+N open alignment
        opens = [10.0, 12.0, 15.0, 18.0, 24.0] + [24.0] * (len(self.days) - 5)
        self._write_field("SH600001", "open", opens)
        # Signal date index 0 -> entry at index 1 (12.0), exit for N=1 at index 2 (15.0), N=3 at index 4 (24.0)
        labels = forward_returns(self.data, self.days, ["SH600001"], 0, 2, horizons=(1, 3))
        self.assertAlmostEqual(labels.returns[1][0, 0], 15.0 / 12.0 - 1.0, places=5)
        self.assertAlmostEqual(labels.returns[3][0, 0], 24.0 / 12.0 - 1.0, places=5)
        # Signal date index 1 -> entry at index 2 (15.0), exit for N=1 at index 3 (18.0)
        self.assertAlmostEqual(labels.returns[1][1, 0], 18.0 / 15.0 - 1.0, places=5)

        # Invalid/zero/NaN opens must yield NaN, and end-of-calendar yields NaN
        opens_bad = list(opens)
        opens_bad[1] = 0.0
        opens_bad[2] = np.nan
        self._write_field("SH600001", "open", opens_bad)
        labels_bad = forward_returns(self.data, self.days, ["SH600001"], 0, len(self.days), horizons=(1, 5))
        self.assertTrue(np.isnan(labels_bad.returns[1][0, 0]))
        self.assertTrue(np.isnan(labels_bad.returns[1][1, 0]))
        self.assertTrue(np.isnan(labels_bad.returns[1][-1, 0]))
        self.assertTrue(np.isnan(labels_bad.returns[1][-2, 0]))
        self.assertTrue(np.isnan(labels_bad.returns[5][-6, 0]))

    def test_no_lookahead_guard(self):
        validate_expressions(["Ref($close, 5)", "Mean($close, 20)", "Delta($close, 1)"])
        for field in ("Delta($close, -1)", "Mean(Delta($close, -2), 3) / $close"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "未来数据"):
                validate_expressions([field])
        with self.assertRaisesRegex(ValueError, "未来数据"):
            validate_expressions(["Ref($close, -1)"])
        with self.assertRaisesRegex(ValueError, "未来数据"):
            validate_expressions(["Ref($open, -5) / Ref($open, -1) - 1"])

    def test_exact_ic_rank_ic_quantiles_and_monotonicity(self):
        # Evaluate momentum (lookback=5) on signal dates [10..29] with horizons [1, 5] and 5 groups
        res = evaluate_factor(
            self.data,
            key="momentum",
            universe="csi300",
            start=self.days[10],
            end=self.days[29],
            horizons=(1, 5),
            groups=5,
            params={"lookback": 5},
        )
        self.assertEqual(res["coverage"]["trading_days"], 20)
        self.assertEqual(res["coverage"]["factor_valid_ratio"], 1.0)
        h1 = res["results"]["1"]
        self.assertEqual(h1["evaluated_days"], 20)
        self.assertAlmostEqual(h1["rank_ic_mean"], 1.0, places=5)
        self.assertEqual(h1["rank_ic_positive_ratio"], 1.0)
        self.assertAlmostEqual(h1["monotonicity"], 1.0, places=5)
        self.assertTrue(h1["is_monotonic"])
        self.assertEqual(h1["monotonic_direction"], "ascending")
        # G5 (stocks 9,10: rates 1.8%, 2.0%) - G1 (stocks 1,2: rates 0.2%, 0.4%) = +1.6% per day
        self.assertAlmostEqual(h1["long_short"]["mean_return"], 0.016, places=4)
        self.assertEqual(len(h1["ic_series"]), 20)
        self.assertAlmostEqual(h1["ic_series"][-1]["cum_rank_ic"], 20.0, places=4)

        # Reversal must have exact -1.0 Rank IC and descending monotonicity
        rev = evaluate_factor(
            self.data,
            key="reversal",
            universe="csi300",
            start=self.days[10],
            end=self.days[29],
            horizons=(1,),
            groups=5,
            params={"lookback": 5},
        )
        rh1 = rev["results"]["1"]
        self.assertAlmostEqual(rh1["rank_ic_mean"], -1.0, places=5)
        self.assertEqual(rh1["rank_ic_positive_ratio"], 0.0)
        self.assertAlmostEqual(rh1["monotonicity"], -1.0, places=5)
        self.assertTrue(rh1["is_monotonic"])
        self.assertEqual(rh1["monotonic_direction"], "descending")
        self.assertAlmostEqual(rh1["long_short"]["mean_return"], -0.016, places=4)

    def test_missing_data_coverage_and_historical_membership(self):
        # Make SH600001 suspended (NaN open & close) on days 15..19
        close = np.fromfile(self.data / "features/sh600001/close.day.bin", dtype="<f4")[1:].astype(float)
        open_px = np.fromfile(self.data / "features/sh600001/open.day.bin", dtype="<f4")[1:].astype(float)
        close[15:20] = np.nan
        open_px[15:20] = np.nan
        self._write_field("SH600001", "close", close)
        self._write_field("SH600001", "open", open_px)

        # Restrict SH600010 membership to only days 0..14 (no survivorship bias after day 14)
        lines = [f"{c}\t{self.days[0]}\t{self.days[-1]}" for c in self.codes[:-1]]
        lines.append(f"SH600010\t{self.days[0]}\t{self.days[14]}")
        (self.data / "instruments/csi300.txt").write_text("\n".join(lines) + "\n")

        res = evaluate_factor(
            self.data,
            key="momentum",
            universe="csi300",
            start=self.days[10],
            end=self.days[24],
            horizons=(1,),
            groups=5,
            params={"lookback": 3},
        )
        # Days 10..14 have 10 members (5*10=50); days 15..24 have 9 members (10*9=90) -> 140 constituent-days
        self.assertEqual(res["coverage"]["total_constituent_days"], 140)
        self.assertGreater(res["coverage"]["factor_missing_days"], 0)
        self.assertLess(res["coverage"]["factor_valid_ratio"], 1.0)
        h1 = res["results"]["1"]
        self.assertGreater(h1["missing_count"], 0)
        self.assertLess(h1["paired_valid_ratio"], 1.0)

    def test_every_signal_uses_the_shared_catalog_and_evaluator(self):
        # Add stock-specific oscillation and volume acceleration so window factors vary cross-sectionally
        t = np.arange(len(self.days), dtype=np.float64)
        for k, code in enumerate(self.codes, 1):
            rate = 0.002 * k
            osc = 1.0 + 0.03 * np.sin(t * 1.3 + 0.4 * k)
            close = 10.0 * ((1.0 + rate) ** t) * osc
            pos = 0.25 + 0.05 * k
            span = close * 0.02
            low = close - pos * span
            high = low + span
            self._write_field(code, "close", close)
            self._write_field(code, "open", close / (1.0 + 0.001 * k))
            self._write_field(code, "high", high)
            self._write_field(code, "low", low)
            self._write_field(code, "volume", 1000.0 * ((1.0 + 0.01 * k) ** t))
        from ashare_quant.web.models import catalog

        signals = factor_catalog()["signals"]
        self.assertEqual(signals, catalog()["models"])
        self.assertTrue({"momentum", "reversal", "low_volatility", "volume_ratio", "ma_deviation",
                         "amplitude", "double_ma", "volume_momentum", "multi_factor",
                         "rsv", "rank", "corr", "sump", "beta", "kmid"} <= signals.keys())
        for key, model in signals.items():
            params = {}
            if "lookback" in model["parameters"]:
                params["lookback"] = 8
            if "short_window" in model["parameters"]:
                params["short_window"] = 3
            if key == "double_ma":
                params = {"fast": 3, "slow": 6}
            with self.subTest(key=key):
                result = evaluate_factor(self.data, key=key, start=self.days[10], end=self.days[25],
                                         horizons=(1, 5), groups=5, params=params)
                self.assertEqual(result["factor"]["key"], key)
                self.assertEqual(result["results"]["1"]["evaluated_days"], 16)
                score = factor.load_signal(key).score
                if getattr(score, "rowwise", False):
                    with patch.object(score, "rowwise", False):
                        daily = evaluate_factor(self.data, key=key, start=self.days[10], end=self.days[25],
                                                horizons=(1, 5), groups=5, params=params)
                    self.assertEqual(result, daily)

    def test_shared_fields_match_separate_reads_with_missing_data_and_membership_changes(self):
        self._write_field(self.codes[0], "close", [10.0] * 21 + [np.nan, 0, np.inf] + [11.0] * 16)
        listing = self.data / "instruments/csi300.txt"
        listing.write_text(listing.read_text().replace(self.codes[-1] + "\t" + self.days[0],
                                                        self.codes[-1] + "\t" + self.days[23]))
        items = [dict(key=name, params={"lookback": 5}) for name in ("momentum", "reversal")]
        items.extend(["double_ma", "multi_factor"])
        options = dict(items=items, start=self.days[20], end=self.days[33])
        with patch.object(factor, "BATCH_FIELDS", 1):
            separate = evaluate_correlation(self.data, **options)
        with patch.object(factor, "_load_samples", wraps=factor._load_samples) as load:
            shared = evaluate_correlation(self.data, **options)
        self.assertEqual(shared, separate)
        self.assertEqual(load.call_count, 2)
        self.assertEqual(load.call_args_list[0].args[2].count("Ref($close, 5)"), 1)

    def test_overridden_score_defaults_to_independent_daily_cross_sections(self):
        from ashare_quant.quality import membership
        from ashare_quant.strategies.momentum import Strategy

        seen = []

        class CrossSection(Strategy):
            @staticmethod
            def score(sample, args):
                seen.append(sample.index.tolist())
                return sample.close.rank(pct=True)

        self._write_field(self.codes[0], "close", [10.0] * 12 + [np.nan] + [10.0] * 27)
        spans = membership(self.data, "csi300", self.days)
        with patch.object(factor, "load_signal", return_value=CrossSection):
            scores, _ = factor._score_matrix(self.data, self.days, self.codes, spans,
                                             11, 14, "momentum", {"lookback": 5})
        self.assertEqual(seen, [self.codes, self.codes[1:], self.codes])
        np.testing.assert_array_equal(scores[:, 0], [0.1, np.nan, 0.1])

    def test_research_and_backtest_use_the_same_scores(self):
        import pandas as pd

        from ashare_quant.backtest import Period, make_plan
        from ashare_quant.config import parse_config
        from ashare_quant.quality import membership

        index = 12
        spans = membership(self.data, "csi300", self.days)
        for name in ("momentum", "volume_ratio", "multi_factor"):
            with self.subTest(name=name):
                params = {"lookback": 8}
                scores, _ = factor._score_matrix(self.data, self.days, self.codes, spans,
                                                 index, index + 1, name, params)
                _, cases = parse_config(json.dumps({"version": 1, "cases": {
                    "comparison": {"portfolio": {"universe": "csi300", "exposure": 1, "interval": 1},
                                   "strategies": [{"name": name, "weight": 1, "count": len(self.codes),
                                                   "params": params}]},
                }}))
                period = Period(pd.DatetimeIndex([self.days[index + 1]]), pd.Timestamp(self.days[index]),
                                index, pd.Series(dtype=float))
                _, contributions, *_ = make_plan(cases["comparison"], period)
                ranked = {row["instrument"]: row["score"] for row in contributions}
                np.testing.assert_array_equal(scores[0], [ranked[code] for code in self.codes])

    def test_cli_factor_command(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            run_factor_cli(parse_args(["factor", "--list"]))
        self.assertIn("momentum", buf.getvalue())
        self.assertIn("double_ma", buf.getvalue())

        buf = io.StringIO()
        with redirect_stdout(buf):
            run_factor_cli(parse_args([
                "factor", "--signal", "momentum", "--universe", "csi300",
                "--start", self.days[10], "--end", self.days[25],
                "--horizons", "1,5", "--groups", "5", "--lookback", "5",
                "--data", str(self.data), "--json",
            ]))
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["factor"]["key"], "momentum")
        self.assertAlmostEqual(parsed["results"]["1"]["rank_ic_mean"], 1.0, places=5)

        out_file = self.data / "out.json"
        buf = io.StringIO()
        with redirect_stdout(buf):
            run_factor_cli(parse_args([
                "factor", "--signal", "double_ma", "--universe", "csi300",
                "--start", self.days[12], "--end", self.days[25],
                "--horizons", "1", "--param", "fast=3", "--param", "slow=6",
                "--data", str(self.data), "--json", str(out_file),
            ]))
        self.assertTrue(out_file.is_file())
        self.assertIn("单因子检验", buf.getvalue())

    def test_correlation_matrix_and_high_correlation_pairs(self):
        common = dict(universe="csi300", start=self.days[10], end=self.days[25])
        items = [dict(key=key, params={"lookback": n})
                 for key, n in (("momentum", 5), ("reversal", 5), ("momentum", 8))]
        res = evaluate_correlation(self.data, items=items, **common)
        self.assertEqual([item["key"] for item in res["items"]], ["momentum", "reversal", "momentum"])
        rank = res["rank_corr"]
        for i in range(3):
            self.assertAlmostEqual(rank[i][i], 1.0, places=6)
            self.assertEqual(rank[i], [rank[j][i] for j in range(3)])
        # Reversal negates momentum at the same lookback.
        self.assertAlmostEqual(rank[0][1], -1.0, places=6)
        self.assertAlmostEqual(rank[0][2], 1.0, places=6)
        self.assertAlmostEqual(res["pearson_corr"][0][1], -1.0, places=6)
        pairs = {(p["i"], p["j"]): p for p in res["pairs"]}
        self.assertEqual(set(pairs), {(0, 1), (0, 2), (1, 2)})
        self.assertEqual(pairs[(0, 1)]["overlap_days"], 16)
        self.assertAlmostEqual(pairs[(0, 1)]["avg_overlap_stocks"], 10.0, places=3)
        high = {(h["i"], h["j"]) for h in res["high_correlation"]}
        self.assertEqual(high, {(0, 1), (0, 2), (1, 2)})
        self.assertIn("相互抵消", next(h["message"] for h in res["high_correlation"] if (h["i"], h["j"]) == (0, 1)))
        self.assertIn("同质因子", next(h["message"] for h in res["high_correlation"] if (h["i"], h["j"]) == (0, 2)))
        strict = evaluate_correlation(self.data, items=[{"key": "low_volatility", "params": {"lookback": 5}}, {"key": "volume_ratio", "params": {"lookback": 6}}], threshold=0.99, **common)
        self.assertEqual(strict["threshold"], 0.99)
        json.dumps(res, allow_nan=False)

        for bad in (["momentum"], ["momentum"] * 11, ["unknown", "momentum"], ["strategy:none", "momentum"],
                    [{"key": "momentum", "extra": 1}, "reversal"], [1, 2]):
            with self.assertRaises(ValueError):
                evaluate_correlation(self.data, items=bad, **common)
        with self.assertRaises(ValueError):
            evaluate_correlation(self.data, items=["momentum", "reversal"], threshold=0, **common)

    def test_correlation_orthogonal_factors(self):
        # Stock-specific oscillation independent of the growth ranking gives weak correlation.
        t = np.arange(len(self.days), dtype=np.float64)
        for k, code in enumerate(self.codes, 1):
            phase = (k * 7) % 10
            close = 10.0 * ((1.0 + 0.002 * k) ** t) * (1.0 + 0.01 * np.sin(t * 0.9 + phase))
            self._write_field(code, "close", close)
        res = evaluate_correlation(self.data, items=[{"key": "momentum", "params": {"lookback": 5}}, {"key": "low_volatility", "params": {"lookback": 5}}], universe="csi300",
                                   start=self.days[10], end=self.days[25])
        self.assertLess(abs(res["rank_corr"][0][1]), 0.7)
        self.assertEqual(res["high_correlation"], [])

    def test_cli_correlation(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            run_factor_cli(parse_args([
                "factor", "--corr", "momentum,reversal", "--universe", "csi300",
                "--start", self.days[22], "--end", self.days[25], "--data", str(self.data),
            ]))
        text = buf.getvalue()
        self.assertIn("多因子相关性", text)
        self.assertIn("Rank 相关", text)
        self.assertIn("高相关提醒", text)
        buf = io.StringIO()
        with redirect_stdout(buf):
            run_factor_cli(parse_args([
                "factor", "--corr", "momentum,reversal", "--universe", "csi300",
                "--start", self.days[22], "--end", self.days[25], "--data", str(self.data), "--json",
            ]))
        parsed = json.loads(buf.getvalue())
        self.assertAlmostEqual(parsed["rank_corr"][0][1], -1.0, places=6)
        with self.assertRaises(SystemExit):
            parse_args(["factor", "--corr", "momentum,reversal", "--signal", "momentum",
                        "--start", self.days[22], "--end", self.days[25]])

    def test_parse_horizons_validation(self):
        self.assertEqual(parse_horizons("20, 1, 5, 5"), (1, 5, 20))
        for bad in ("", "0", "61", "abc", [0], [1, 2, 3, 4, 5, 6, 7, 8, 9]):
            with self.assertRaises(ValueError):
                parse_horizons(bad)

    def test_missing_future_price_does_not_change_signal_day_buckets(self):
        # A future gap on the lowest-ranked stock must not move stock 3 into G1.
        opens = np.ones(40)
        opens[12] = np.nan
        self._write_field(self.codes[0], "open", opens)
        result = evaluate_factor(self.data, key="momentum", start=self.days[10], end=self.days[10],
                                 params={"lookback": 5}, horizons=[1])
        first = result["results"]["1"]["quantiles"][0]
        self.assertEqual(first["avg_count"], 1)
        self.assertAlmostEqual(first["mean_return"], 0.004, places=5)
        self.assertEqual(result["results"]["1"]["missing_count"], 1)

    def test_constant_and_missing_factors_have_no_correlation(self):
        for code in self.codes:
            self._write_field(code, "volume", np.ones(40))
            self._write_field(code, "high", np.full(40, np.nan))
        result = evaluate_correlation(self.data, items=["momentum", "volume_ratio", "amplitude"],
                                      start=self.days[21], end=self.days[26])
        self.assertEqual(result["rank_corr"], [[1.0, None, None], [None] * 3, [None] * 3])
        self.assertEqual(result["rank_corr"], result["pearson_corr"])
        self.assertTrue(all(pair["overlap_days"] == 0 for pair in result["pairs"]))
        self.assertFalse(result["high_correlation"])

    def test_threshold_before_rounding(self):
        for k, code in enumerate(self.codes):
            close = np.ones(40)
            close[9] = 1 / (k + 1)
            close[8] = 1 / ((1 - k if k < 2 else k) + 1)
            self._write_field(code, "close", close)
        items = [dict(key="momentum", params=dict(lookback=n)) for n in (1, 2)]
        result = evaluate_correlation(self.data, items=items, start=self.days[10], end=self.days[10],
                                      threshold=0.9879)
        # Spearman is 1 - 12/990, just below its rounded display value.
        self.assertEqual(result["rank_corr"][0][1], 0.9879)
        self.assertFalse(result["high_correlation"])

    def test_chunked_evaluation_preserves_warmup_membership_and_future_labels(self):
        for k, code in enumerate(self.codes, 1):
            t = np.arange(40)
            self._write_field(code, "close", 10 + k * np.sin(0.3 * t) / 3 + t * 0.2)
        listing = self.data / "instruments/csi300.txt"
        listing.write_text(listing.read_text().replace(self.codes[0] + "\t" + self.days[0],
                                                        self.codes[0] + "\t" + self.days[23]))
        options = dict(start=self.days[20], end=self.days[38])
        items = ["momentum", "low_volatility", "multi_factor"]
        expected = evaluate_correlation(self.data, items=items, **options)
        single = evaluate_factor(self.data, key="low_volatility", **options)
        with patch.object(factor, "BLOCK_CELLS", 50):
            self.assertEqual(evaluate_correlation(self.data, items=items, **options), expected)
            self.assertEqual(evaluate_factor(self.data, key="low_volatility", **options), single)

    def test_volatility_requires_two_returns(self):
        for key in ("low_volatility", "multi_factor"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "lookback"):
                evaluate_factor(self.data, key=key, start=self.days[5],
                                end=self.days[20], params={"lookback": 1})

    def test_catalog_json_and_exclusive_modes(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            run_factor_cli(parse_args(["factor", "--list", "--json"]))
        self.assertIn("multi_factor", json.loads(buf.getvalue())["signals"])
        with self.assertRaises(SystemExit):
            parse_args(["factor", "--list", "--corr", "momentum,reversal"])
