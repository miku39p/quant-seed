"""Market regime identification, causal invariance, rule persistence, and regime-conditioned analysis tests."""

import asyncio
import csv
import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from ashare_quant.cli import parse_args
from ashare_quant.research import (
    REGIME_ORDER,
    classify_market,
    validate_rule_config,
)
from ashare_quant.web import jobs
from ashare_quant.web.app import create_app
from test_factor_lab import call


def _make_calendar(n_days, start=date(2025, 1, 2)):
    days = []
    d = start
    while len(days) < n_days:
        if d.weekday() < 5:
            days.append(d.isoformat())
        d += timedelta(days=1)
    return days


def _write_bin(path, values, offset=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    np.asarray([float(offset), *values], dtype="<f4").tofile(path)


def _write_snapshot(root, days, bench_close, stock_closes):
    """Write a complete synthetic Qlib daily snapshot with benchmark and CSI300 stocks."""
    (root / "calendars").mkdir(parents=True, exist_ok=True)
    (root / "instruments").mkdir(parents=True, exist_ok=True)
    (root / "calendars/day.txt").write_text("\n".join(days) + "\n", encoding="utf-8")

    lines = [f"{code}\t{days[0]}\t{days[-1]}" for code in sorted(stock_closes)]
    (root / "instruments/csi300.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    all_lines = [f"SH000300\t{days[0]}\t{days[-1]}", *lines]
    (root / "instruments/all.txt").write_text("\n".join(all_lines) + "\n", encoding="utf-8")

    # Benchmark series
    bench_arr = np.asarray(bench_close, dtype=np.float64)
    bench_chg = np.r_[0.0, bench_arr[1:] / bench_arr[:-1] - 1.0]
    for field, arr in (
        ("open", bench_arr),
        ("close", bench_arr),
        ("high", bench_arr * 1.005),
        ("low", bench_arr * 0.995),
        ("change", bench_chg),
        ("volume", np.full(len(days), 1e8)),
        ("amount", bench_arr * 1e8),
        ("factor", np.ones(len(days))),
    ):
        _write_bin(root / "features/sh000300" / f"{field}.day.bin", arr)

    for idx, (code, close_arr) in enumerate(sorted(stock_closes.items()), 1):
        c = np.asarray(close_arr, dtype=np.float64)
        o = np.r_[c[0], c[:-1] * 1.0005]
        h = np.maximum(c, o) * 1.01
        lo = np.minimum(c, o) * 0.99
        chg = np.r_[0.0, c[1:] / c[:-1] - 1.0]
        vol = np.full(len(days), 500_000.0 + idx * 10_000.0)
        amt = vol * c
        fac = np.ones(len(days))
        for field, arr in (
            ("open", o),
            ("close", c),
            ("high", h),
            ("low", lo),
            ("change", chg),
            ("volume", vol),
            ("amount", amt),
            ("factor", fac),
        ):
            _write_bin(root / "features" / code.lower() / f"{field}.day.bin", arr)


def _four_regime_benchmark():
    """85-day synthetic SH000300 curve covering sideways -> bull -> bear -> panic."""
    prices = [100.0]
    # Days 0..24 (25 days): flat sideways around 100
    for i in range(1, 25):
        prices.append(100.0 + (0.25 if i % 2 else -0.25))
    # Days 25..44 (20 days): steady bull rally (+0.9%/day)
    for _ in range(20):
        prices.append(prices[-1] * 1.009)
    # Days 45..64 (20 days): gradual bear decline (-0.5%/day, stays above -15% drawdown, low vol)
    for _ in range(20):
        prices.append(prices[-1] * 0.995)
    # Days 65..84 (20 days): sharp panic crash (-2.5%/day -> drawdown well beyond -15%)
    for _ in range(20):
        prices.append(prices[-1] * 0.975)
    return np.asarray(prices, dtype=np.float64)


def _regime_aware_stocks(n_days):
    """10 stocks: low-index stocks have low vol and win in bear/panic; high-index have high vol and win in bull."""
    stocks = {}
    for k in range(1, 11):
        code = f"SH{600000 + k}"
        px = [10.0]
        # Alternating sign noise scaled by k gives stock k higher volatility as k increases.
        amp = 0.0015 * k
        for t in range(1, n_days):
            osc = amp if (t % 2 == 0) else -amp
            if t < 25:
                drift = 0.0005 * (k - 5.5)
            elif t < 45:
                # Bull: high-k momentum/high-vol stocks strongly outperform
                drift = 0.0020 * k
            elif t < 65:
                # Bear: low-vol (low-k) stocks outperform high-vol stocks
                drift = -0.0018 * k
            else:
                # Panic: low-vol (low-k) stocks sharply outperform high-vol stocks
                drift = -0.0030 * k
            px.append(max(1.0, px[-1] * (1.0 + drift + osc)))
        stocks[code] = np.asarray(px, dtype=np.float64)
    return stocks


TEST_RULE = {
    "ma_window": 10,
    "vol_window": 5,
    "drawdown_window": 10,
    "bull_trend": 0.02,
    "bear_trend": 0.02,
    "panic_drawdown": 0.10,
    "panic_volatility": 0.35,
    "min_samples": 12,
}


class RegimeCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.days = _make_calendar(85)
        self.bench = _four_regime_benchmark()
        self.stocks = _regime_aware_stocks(85)
        _write_snapshot(self.tmp, self.days, self.bench, self.stocks)

    def test_causal_invariance_appending_future_data_never_changes_past_states(self):
        before = classify_market(
            self.tmp,
            benchmark="SH000300",
            start=self.days[10],
            end=self.days[-1],
            config=TEST_RULE,
        )

        # Append 40 extreme future days (violent rally + crash) to the same snapshot.
        ext_days = _make_calendar(125)
        ext_bench = list(self.bench)
        for i in range(40):
            ext_bench.append(ext_bench[-1] * (1.06 if i < 20 else 0.92))
        ext_stocks = {
            code: np.concatenate([arr, np.full(40, float(arr[-1]))])
            for code, arr in self.stocks.items()
        }
        _write_snapshot(self.tmp, ext_days, ext_bench, ext_stocks)

        after_same_window = classify_market(
            self.tmp,
            benchmark="SH000300",
            start=self.days[10],
            end=self.days[-1],
            config=TEST_RULE,
        )
        after_extended = classify_market(
            self.tmp,
            benchmark="SH000300",
            start=self.days[10],
            end=ext_days[-1],
            config=TEST_RULE,
        )

        self.assertEqual(before["series"], after_same_window["series"])
        self.assertEqual(before["series"], after_extended["series"][: len(before["series"])])
        self.assertEqual(before["summary"], after_same_window["summary"])

    def test_inclusive_thresholds_use_unrounded_indicators(self):
        # Each exact trend example has a 5-day mean of 100. The near misses
        # round to the same displayed values but must not meet the threshold.
        for prices, expected in [
            ([100, 98, 97, 96, 95, 94, 93, 92, 91, 90], "panic"),
            ([100, 98, 97, 96, 95, 94, 93, 92, 91, 90.00001], "bear"),
            ([100] * 5 + [99, 100, 100, 100, 101], "bull"),
            ([100] * 5 + [99, 100, 100, 100, 100.99999], "sideways"),
            ([100] * 5 + [101, 100, 100, 100, 99], "bear"),
            ([100] * 5 + [101, 100, 100, 100, 99.00001], "sideways"),
        ]:
            with self.subTest(prices=prices):
                _write_bin(self.tmp / "features/sh000300/close.day.bin", prices)
                cfg = dict(TEST_RULE, ma_window=5, bull_trend=0.01, bear_trend=0.01)
                res = classify_market(self.tmp, start=self.days[9], end=self.days[9], config=cfg)
                self.assertEqual(res["latest"]["state"], expected)

    def test_four_regimes_priority_low_sample_and_validation_errors(self):
        res = classify_market(
            self.tmp,
            benchmark="SH000300",
            start=self.days[10],
            end=self.days[-1],
            config=TEST_RULE,
        )
        self.assertEqual(res["order"], list(REGIME_ORDER))
        self.assertEqual(res["trading_days"], 75)
        for state in REGIME_ORDER:
            self.assertGreater(res["summary"][state]["days"], 0, f"missing {state}: {res['summary']}")

        # Verify low_sample flag toggles accurately with min_samples threshold.
        tight = classify_market(
            self.tmp,
            benchmark="SH000300",
            start=self.days[10],
            end=self.days[-1],
            config=dict(TEST_RULE, min_samples=30),
        )
        for state in REGIME_ORDER:
            s = tight["summary"][state]
            self.assertEqual(s["low_sample"], s["days"] < 30)
            if s["low_sample"]:
                self.assertIn("样本不足", s["sample_note"])
            else:
                self.assertIsNone(s["sample_note"])

        # High volatility with POSITIVE trend must NOT trigger panic (remains bull),
        # whereas high volatility with NEGATIVE trend triggers panic even if drawdown < panic_drawdown.
        vol_days = _make_calendar(30)
        # First 15 flat, then sharp zig-zag UP (+5%, -1%, +5%, -1% -> high vol, trend > 0 -> bull)
        # followed by zig-zag DOWN (-4%, +1%, -4%, +1% -> high vol, trend < 0 -> panic)
        v_bench = [100.0] * 15
        for step in (1.05, 0.99, 1.05, 0.99, 1.05, 0.99, 1.05):
            v_bench.append(v_bench[-1] * step)
        for step in (0.96, 1.01, 0.96, 1.01, 0.96, 1.01, 0.96, 1.01):
            v_bench.append(v_bench[-1] * step)
        v_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        _write_snapshot(v_root, vol_days, v_bench, {"SH600001": np.full(30, 10.0)})
        vol_rule = dict(TEST_RULE, ma_window=5, vol_window=5, drawdown_window=5,
                        panic_drawdown=0.50, panic_volatility=0.25)
        vol_res = classify_market(v_root, benchmark="SH000300", start=vol_days[10], end=vol_days[-1], config=vol_rule)
        by_day = {r["date"]: r for r in vol_res["series"]}
        self.assertEqual(by_day[vol_days[21]]["state"], "bull")
        self.assertGreaterEqual(by_day[vol_days[21]]["volatility"], 0.25)
        self.assertEqual(by_day[vol_days[28]]["state"], "panic")
        self.assertLess(by_day[vol_days[28]]["trend"], 0)
        self.assertGreater(by_day[vol_days[28]]["drawdown"], -0.50)

        # Exact warmup boundary: vol_window dominates ma_window/drawdown_window (warmup == 12).
        vol_dom = dict(TEST_RULE, ma_window=5, vol_window=12, drawdown_window=5)
        with self.assertRaisesRegex(ValueError, "预热"):
            classify_market(self.tmp, benchmark="SH000300", start=self.days[11], end=self.days[20], config=vol_dom)
        ok_bound = classify_market(self.tmp, benchmark="SH000300", start=self.days[12], end=self.days[20], config=vol_dom)
        self.assertEqual(ok_bound["warmup_days"], 12)
        # On a flat window, absent regimes (e.g. panic) must report 0 days, low_sample=True, sample_note='无样本'.
        self.assertEqual(ok_bound["summary"]["panic"]["days"], 0)
        self.assertTrue(ok_bound["summary"]["panic"]["low_sample"])
        self.assertEqual(ok_bound["summary"]["panic"]["sample_note"], "无样本")

        # Missing/NaN benchmark close raises ValueError.
        bad_bench = self.bench.copy()
        bad_bench[30] = np.nan
        _write_bin(self.tmp / "features/sh000300/close.day.bin", bad_bench)
        with self.assertRaisesRegex(ValueError, "缺少有效收盘价"):
            classify_market(self.tmp, benchmark="SH000300", start=self.days[10], end=self.days[50], config=TEST_RULE)

        # Parameter validation rejects booleans, out-of-range values, and sub-1e-6 values that round to 0.0.
        with self.assertRaises(ValueError):
            validate_rule_config({"ma_window": True})
        with self.assertRaises(ValueError):
            validate_rule_config({"panic_drawdown": 0})
        with self.assertRaises(ValueError):
            validate_rule_config({"bull_trend": 1e-7})
        with self.assertRaises(ValueError):
            validate_rule_config({"unknown_key": 1})


class RegimeWebIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.work))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        jobs.initialize()
        self.data = self.work / "snapshot"
        self.days = _make_calendar(85)
        self.bench = _four_regime_benchmark()
        self.stocks = _regime_aware_stocks(85)
        _write_snapshot(self.data, self.days, self.bench, self.stocks)
        self.app = create_app(parse_args(["serve", "--data", str(self.data)]))

    def req(self, method, path, body=None, expected=200):
        status, data = asyncio.run(call(self.app, method, "/api/" + path, body))
        self.assertEqual(status, expected, data)
        return data

    def run_job(self, job_id):
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
        jobs.worker(job_id)
        jobs.finish(job_id, "退出")
        return job_id

    def test_rule_crud_effective_date_and_conflict_guards(self):
        opts = self.req("GET", "options")
        self.assertTrue(opts["regimes"])
        listing = self.req("GET", "regimes/rules")
        self.assertEqual(listing["rules"], [])

        created = self.req("POST", "regimes/rules", {
            "name": "沪深300测试四态",
            "benchmark": "SH000300",
            "effective_date": self.days[10],
            "description": "用于检验低波动与动量在不同阶段的表现",
            "config": TEST_RULE,
        }, 201)
        rid = created["id"]
        self.assertEqual(created["effective_date"], self.days[10])
        self.assertEqual(created["config"]["ma_window"], 10)

        # Duplicate name, bad effective_date, control chars, invalid rule_id=0 rejected.
        self.req("POST", "regimes/rules", {
            "name": "沪深300测试四态",
            "effective_date": self.days[10],
            "config": TEST_RULE,
        }, 400)
        self.req("POST", "regimes/rules", {
            "name": "坏日期",
            "effective_date": "2025-02-30",
        }, 400)
        self.req("POST", "regimes/rules", {
            "name": "换行\n名",
            "effective_date": self.days[10],
        }, 400)
        self.req("GET", "regimes/rules/0", expected=400)
        self.req("GET", "regimes/rules/999", expected=404)

        # Update rule & effective_date.
        updated = self.req("PUT", f"regimes/rules/{rid}", {
            "effective_date": self.days[12],
            "config": dict(TEST_RULE, min_samples=15),
        }, 200)
        self.assertEqual(updated["effective_date"], self.days[12])
        self.assertEqual(updated["config"]["min_samples"], 15)

        # Classify using saved rule returns rule metadata including effective_date.
        classified = self.req("POST", "regimes/classify", {
            "rule_id": rid,
            "start": self.days[10],
            "end": self.days[-1],
        }, 200)
        self.assertEqual(classified["rule"]["id"], rid)
        self.assertEqual(classified["rule"]["effective_date"], self.days[12])

        # Mixing rule_id with custom config or benchmark must be rejected.
        self.req("POST", "regimes/classify", {
            "rule_id": rid,
            "config": TEST_RULE,
            "start": self.days[10],
            "end": self.days[-1],
        }, 400)
        self.req("POST", "regimes/classify", {
            "rule_id": rid,
            "benchmark": "SH000905",
            "start": self.days[10],
            "end": self.days[-1],
        }, 400)

        # Delete rule.
        self.req("DELETE", f"regimes/rules/{rid}", expected=200)
        self.req("GET", f"regimes/rules/{rid}", expected=404)

    def test_factor_regime_comparison_low_volatility_vs_momentum(self):
        rule = self.req("POST", "regimes/rules", {
            "name": "因子分阶段规则",
            "benchmark": "SH000300",
            "effective_date": self.days[10],
            "config": TEST_RULE,
        }, 201)

        res = self.req("POST", "regimes/factors", {
            "rule_id": rule["id"],
            "items": [
                {"key": "low_volatility", "params": {"lookback": 5}},
                {"key": "reversal", "params": {"lookback": 5}},
                {"key": "momentum", "params": {"lookback": 5}},
            ],
            "universe": "csi300",
            "start": self.days[10],
            "end": self.days[-1],
            "horizon": 2,
            "groups": 3,
        }, 200)
        self.assertEqual(len(res["factors"]), 3)
        by_key = {f["factor"]["key"]: f for f in res["factors"]}

        low_vol = by_key["low_volatility"]
        rev = by_key["reversal"]
        mom = by_key["momentum"]
        # In bull phase, momentum picks high-k winners (+Rank IC) while low_volatility prefers low-k (-Rank IC).
        self.assertGreater(mom["regimes"]["bull"]["rank_ic_mean"], 0.5)
        self.assertLess(low_vol["regimes"]["bull"]["rank_ic_mean"], -0.5)
        # In bear and panic phases, low_volatility flips strongly positive (+Rank IC), while reversal lags (-Rank IC).
        self.assertGreater(low_vol["regimes"]["bear"]["rank_ic_mean"], 0.5)
        self.assertGreater(low_vol["regimes"]["panic"]["rank_ic_mean"], 0.5)
        self.assertLess(rev["regimes"]["panic"]["rank_ic_mean"], -0.5)
        # Coverage and sample counts are reported for every state.
        for state in REGIME_ORDER:
            cell = low_vol["regimes"][state]
            self.assertGreater(cell["regime_days"], 0)
            self.assertGreater(cell["coverage_ratio"], 0.5)
            self.assertEqual(cell["low_sample"], cell["evaluated_days"] < TEST_RULE["min_samples"])

        # Exceeding max factor count or unknown factor key is rejected.
        self.req("POST", "regimes/factors", {
            "rule_id": rule["id"],
            "items": ["momentum"] * 6,
            "universe": "csi300",
            "start": self.days[10],
            "end": self.days[-1],
        }, 400)
        self.req("POST", "regimes/factors", {
            "rule_id": rule["id"],
            "items": ["nonexistent_signal"],
            "universe": "csi300",
            "start": self.days[10],
            "end": self.days[-1],
        }, 400)

    def test_independent_periods_and_incomplete_cases(self):
        run_id = "backtest-20250101T000000000000Z"
        root = self.work / "runs" / run_id
        request = {"items": [{"run_id": run_id, "case_key": "lv"}], "config": TEST_RULE}
        case = {"portfolio": {"universe": "csi300"}, "strategies": [{"name": "low_volatility"}]}
        state = {"status": "success", "periods": [{"status": "success"}, {"status": "success"}]}
        manifest = {"status": "success", "cases": {"lv": state}}
        root.mkdir(parents=True)
        manifest_path = root / "manifest.json"
        manifest_path.write_text(json.dumps(manifest))

        # Adjacent and overlapping accounts each lose 10%, both entirely sideways.
        for start in (17, 16):
            periods = []
            for idx, day in enumerate((15, start), 1):
                out = root / f"cases/lv/p{idx}"
                out.mkdir(parents=True, exist_ok=True)
                a, b = self.days[day:day + 2]
                periods.append(dict(actual_start=a, actual_end=b, trading_days=2))
                (out / "equity.csv").write_text(f"datetime,nav,benchmark_nav\n{a},1,1\n{b},0.9,1\n")
            config = dict(run_id=run_id, cases={"lv": case}, periods=periods)
            (root / "config.json").write_text(json.dumps(config))
            rows = self.req("POST", "regimes/backtests", request)["cases"]
            self.assertEqual([row["period"] for row in rows], [1, 2])
            for row in rows:
                for cell in (row["overall"], row["regimes"]["sideways"]):
                    self.assertEqual(cell["net_return"], -0.1)
                    self.assertEqual(cell["max_drawdown"], -0.1)
                    self.assertEqual(cell["sample_days"], 2)

        for status in ("failed", "pending", "running"):
            state["periods"][1]["status"] = status
            state["status"] = status
            manifest_path.write_text(json.dumps(manifest))
            error = self.req("POST", "regimes/backtests", request, 400)
            self.assertIn("第 2 段", error["error"])
        state["periods"][1]["status"] = "success"
        manifest_path.write_text(json.dumps(manifest))
        self.req("POST", "regimes/backtests", request, 400)

    def test_backtest_regime_breakdown_causal_t_minus_1_and_multi_period(self):
        rule = self.req("POST", "regimes/rules", {
            "name": "策略分阶段规则",
            "benchmark": "SH000300",
            "effective_date": self.days[15],
            "config": TEST_RULE,
        }, 201)
        opts = self.req("GET", "options")

        # 1. Single-period backtest comparing low_volatility and reversal cases.
        single_job = self.req("POST", "jobs", {
            "name": "单段对比",
            "cash": 100000,
            "start": self.days[15],
            "end": self.days[-2],
            "trading": opts["trading"],
            "config": {
                "version": 1,
                "cases": {
                    "lv": {
                        "portfolio": {"universe": "csi300", "exposure": 0.9, "interval": 5},
                        "strategies": [{"name": "low_volatility", "count": 3, "weight": 1, "params": {"lookback": 5}}],
                    },
                    "rev": {
                        "portfolio": {"universe": "csi300", "exposure": 0.9, "interval": 5},
                        "strategies": [{"name": "reversal", "count": 3, "weight": 1, "params": {"lookback": 5}}],
                    },
                },
            },
        }, 202)["id"]
        self.run_job(single_job)
        runs = self.req("GET", "runs")
        single_run = runs[0]["id"]

        bt = self.req("POST", "regimes/backtests", {
            "rule_id": rule["id"],
            "items": [
                {"run_id": single_run, "case_key": "lv"},
                {"run_id": single_run, "case_key": "rev"},
            ],
        }, 200)
        self.assertEqual(bt["alignment"], "signal_day_t_minus_1")
        self.assertEqual(len(bt["cases"]), 2)
        lv_case, rev_case = bt["cases"]
        self.assertEqual(lv_case["case_key"], "lv")
        self.assertEqual(
            sum(lv_case["regimes"][s]["sample_days"] for s in REGIME_ORDER),
            lv_case["overall"]["sample_days"],
        )
        # Verify exact causal t-1 alignment directly against equity.csv and classify_market.
        classified = classify_market(
            self.data, benchmark="SH000300", start=self.days[14], end=self.days[-3], config=TEST_RULE
        )
        state_by_day = {r["date"]: r["state"] for r in classified["series"]}
        idx_map = {d: i for i, d in enumerate(self.days)}
        expected_counts = {s: 0 for s in REGIME_ORDER}
        expected_bull_rets = []
        eq_path = self.work / "runs" / single_run / "cases/lv/equity.csv"
        prev_nav = 1.0
        with eq_path.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                d = row["datetime"][:10]
                nav = float(row["nav"])
                sig_day = self.days[idx_map[d] - 1]
                st = state_by_day[sig_day]
                expected_counts[st] += 1
                if st == "bull":
                    expected_bull_rets.append(nav / prev_nav - 1.0)
                prev_nav = nav
        for s in REGIME_ORDER:
            self.assertEqual(lv_case["regimes"][s]["sample_days"], expected_counts[s])
            self.assertEqual(lv_case["regimes"][s]["low_sample"], expected_counts[s] < TEST_RULE["min_samples"])
        expected_bull_net = float(np.prod([1.0 + r for r in expected_bull_rets]) - 1.0)
        self.assertAlmostEqual(lv_case["regimes"]["bull"]["net_return"], expected_bull_net, places=5)
        self.assertLessEqual(lv_case["regimes"]["panic"]["max_drawdown"], 0.0)
        # Low-volatility beats reversal in panic return.
        self.assertGreater(
            lv_case["regimes"]["panic"]["net_return"],
            rev_case["regimes"]["panic"]["net_return"],
        )

        # 2. Each period must match its own account, including the benchmark.
        multi_job = self.req("POST", "jobs", {
            "name": "多段验证",
            "cash": 100000,
            "periods": [
                {"start": self.days[15], "end": self.days[44]},
                {"start": self.days[50], "end": self.days[-2]},
            ],
            "trading": opts["trading"],
            "config": {
                "version": 1,
                "cases": {
                    "lv": {
                        "portfolio": {"universe": "csi300", "exposure": 0.9, "interval": 5},
                        "strategies": [{"name": "low_volatility", "count": 3, "weight": 1, "params": {"lookback": 5}}],
                    },
                },
            },
        }, 202)["id"]
        self.run_job(multi_job)
        multi_run = [r["id"] for r in self.req("GET", "runs") if r["id"] != single_run][0]
        multi_bt = self.req("POST", "regimes/backtests", {
            "rule_id": rule["id"],
            "items": [{"run_id": multi_run, "case_key": "lv"}],
        }, 200)
        self.assertEqual(len(multi_bt["cases"]), 2)
        for idx, (row, count) in enumerate(zip(multi_bt["cases"], (30, 34), strict=True), 1):
            self.assertEqual(row["period"], idx)
            self.assertEqual(row["trading_days"], count)
            self.assertEqual(sum(row["regimes"][s]["sample_days"] for s in REGIME_ORDER), count)
            self.assertEqual(row["overall"]["episodes"], 1)
            path = self.work / "runs" / multi_run / f"cases/lv/p{idx}/equity.csv"
            with path.open(encoding="utf-8") as stream:
                last = list(csv.DictReader(stream))[-1]
            self.assertAlmostEqual(row["overall"]["net_return"], float(last["nav"]) - 1, places=5)
            self.assertAlmostEqual(row["overall"]["benchmark_return"], float(last["benchmark_nav"]) - 1, places=5)

        # A stray row outside the archived period is still invalid.
        p1_path = self.work / "runs" / multi_run / "cases/lv/p1/equity.csv"
        p2_path = self.work / "runs" / multi_run / "cases/lv/p2/equity.csv"
        orig_p2 = p2_path.read_text(encoding="utf-8")
        try:
            p1_last_line = p1_path.read_text(encoding="utf-8").strip().splitlines()[-1]
            p2_lines = orig_p2.strip().splitlines()
            p2_path.write_text("\n".join([p2_lines[0], p1_last_line, *p2_lines[1:]]) + "\n", encoding="utf-8")
            self.req("POST", "regimes/backtests", {
                "rule_id": rule["id"],
                "items": [{"run_id": multi_run, "case_key": "lv"}],
            }, 400)
        finally:
            p2_path.write_text(orig_p2, encoding="utf-8")

        # 3. Duplicate selection, unhashable/non-string items, and nonexistent runs rejected.
        self.req("POST", "regimes/backtests", {
            "rule_id": rule["id"],
            "items": [
                {"run_id": single_run, "case_key": "lv"},
                {"run_id": single_run, "case_key": "lv"},
            ],
        }, 400)
        self.req("POST", "regimes/backtests", {
            "rule_id": rule["id"],
            "items": [{"run_id": ["bad"], "case_key": "lv"}],
        }, 400)
        self.req("POST", "regimes/backtests", {
            "rule_id": rule["id"],
            "items": [{"run_id": "backtest-20250101T000000000000Z", "case_key": "lv"}],
        }, 404)
