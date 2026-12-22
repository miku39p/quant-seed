"""Robustness tests run the real Qlib executor against the shared miniature snapshot."""

import asyncio
import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from ashare_quant import trials
from ashare_quant.batch import expand_grid
from ashare_quant.cli import parse_args, run_experiment
from ashare_quant.config import TRADING_DEFAULTS, parse_config
from ashare_quant.robustness import deflated_sharpe
from ashare_quant.web import jobs, results
from ashare_quant.web.app import create_app
from test_backtest import case, snapshot
from test_web import http


class RobustnessTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        snapshot(Path("."))
        jobs.initialize()
        self.raw = json.dumps({"version": 1, "cases": {"original": case()}}).encode()
        self.argv = ["backtest", "--config", "test.json", "--data", ".", "--cash", "60000"]
        self.args = parse_args(self.argv + ["--start", "2025-01-09", "--end", "2025-01-15"])
        self.two = parse_args(self.argv + ["--period", "2025-01-09", "2025-01-10",
                                           "--period", "2025-01-13", "2025-01-15"])
        self.batch = dict(grid={"interval": [1, 2]}, study="动量观察", holdout=True)
        self.app = create_app(parse_args(["serve", "--data", "."]))

    def request(self, path, body=None, expected=200):
        status, raw = asyncio.run(http(self.app, "/api/" + path, body))
        self.assertEqual(status, expected, raw[:300])
        return json.loads(raw)

    def test_grid_adds_only_one_control_for_missing_original_values(self):
        original = case(interval=20, count=5, windows=(5,))
        doc, cases = parse_config(json.dumps({"version": 1, "cases": {"original": original}}))
        grid = {"0.params.lookback": [6], "0.count": [4, 5, 6, 7], "interval": [10, 30]}
        expanded, plans, info = expand_grid(doc, cases, dict(grid=grid, source="previous/original"), [{}] * 3)
        self.assertEqual(info["grid"], grid)
        self.assertEqual((len(plans), info["baseline"], info["control"]), (9, "g9", "g9"))
        self.assertEqual(expanded["cases"]["g9"], original)
        actual = {(c["strategies"][0]["params"]["lookback"], c["strategies"][0]["count"],
                   c["portfolio"]["interval"]) for c in expanded["cases"].values()}
        self.assertEqual(actual, {(6, n, i) for n in range(4, 8) for i in (10, 30)} | {(5, 5, 20)})
        _, plans, info = expand_grid(doc, cases, dict(grid={"0.count": [4, 5, 6]}), [{}] * 3)
        self.assertEqual((len(plans), info["baseline"], info["control"]), (3, "g2", None))
        with self.assertRaisesRegex(ValueError, "512"):
            expand_grid(doc, cases, dict(grid={"interval": list(range(21, 277))}), [{}, {}])

    def test_single_candidate_control_is_separate_and_used_for_stress(self):
        batch = dict(grid={"interval": [1]}, stress={"fees": True}, holdout=True)
        root = run_experiment(self.two, raw=self.raw, batch=batch)
        report = results.history()[0]["batch"]
        self.assertEqual((report["groups"], report["baseline"], report["control"]), (2, "g2", "g2"))
        candidate, control = self.request(f"runs/{root.name}/batch")
        self.assertEqual(candidate["config"], case(interval=1))
        self.assertEqual(control["config"], case())
        self.assertEqual(report["summary"]["count"], 1)
        self.assertEqual(report["summary"]["average"], candidate["parts"][0]["metrics"]["net_return"])
        self.assertEqual(report["summary"]["baseline"], control["parts"][0]["metrics"]["net_return"])
        entries = trials.listing(run=root.name)
        self.assertEqual(entries["total"], 5)
        self.assertEqual({t["role"] for t in entries["items"]}, {"control", "ranking", "stress", "validation"})
        for t in entries["items"]:
            if t["role"] == "stress":
                self.assertEqual(t["parameters"], case())
            if t["role"] == "validation":
                self.assertIsNone(t["result"])

    def test_period_analysis_keeps_accounts_and_research_context(self):
        analysis = dict(study="分段观察", source="previous/original")
        payload = dict(config=json.loads(self.raw), cash=60000, periods=self.two.periods, trading={},
                       analysis=analysis)
        self.request("jobs", payload | dict(periods=self.two.periods[:1]), 400)
        self.request("jobs", payload | dict(batch=self.batch), 400)
        self.request("jobs", payload | dict(analysis={"holdout": True}), 400)
        key = self.request("jobs", payload, 202)["id"]
        self.assertEqual(jobs.retry_options(key)["analysis"], analysis)
        jobs.worker(key)
        report, = results.history()
        self.assertIsNone(report["batch"])
        self.assertEqual(report["options"]["analysis"], analysis)
        self.assertEqual(len(report["cases"][0]["periods"]), 2)
        for n in (1, 2):
            folder = Path("runs") / report["id"] / "cases" / "original" / f"p{n}"
            for file in ("positions.csv", "fills.csv", "equity.csv"):
                self.assertTrue((folder / file).is_file(), file)
        entries = trials.listing(study="分段观察")["items"]
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(t["role"] == "period" and t["context"]["source"] == analysis["source"]
                            for t in entries))

    def test_validation_without_parameter_search(self):
        root = run_experiment(self.two, raw=self.raw, batch=dict(grid={}, holdout=True))
        report = results.history()[0]["batch"]
        self.assertEqual((report["groups"], report["baseline"], report["stress_count"]), (1, "g1", 0))
        url = f"runs/{root.name}/"
        group, = self.request(url + "batch")
        self.assertIn("metrics", group["parts"][0])
        self.assertNotIn("metrics", group["parts"][1])
        selected = self.request(url + "validation", {"key": "g1", "reason": "原方案独立验证"})
        self.assertIn("metrics", selected["validation"])

    def test_stress_uses_baseline_and_actual_trading_days_only(self):
        stress = dict(fees=True, slippage=True, pools=["csi500"], capacity=0.01, offsets=[1])
        root = run_experiment(self.args, raw=self.raw, batch=dict(grid={}, stress=stress))
        report = results.history()[0]["batch"]
        self.assertEqual(report["groups"], 1)
        self.assertEqual(report["summary"]["baseline"], report["summary"]["average"])
        self.assertEqual(report["stress_count"], 5)
        cases = self.request(f"runs/{root.name}/robustness")["stress"]
        self.assertEqual(cases[-1]["start"], "2025-01-10")
        self.assertEqual(cases[-1]["diagnostics"]["trading_days"], 4)
        for i, extra in enumerate([["--open-cost", "0.001", "--close-cost", "0.003", "--min-cost", "10"],
                                   ["--slippage-bps", "20", "--min-slippage-ticks", "2"],
                                   ["--max-participation", "0.01"], [], []]):
            start = "2025-01-10" if i == 4 else "2025-01-09"
            raw = self.raw.replace(b"csi300", b"csi500") if cases[i].get("universe") == "csi500" else self.raw
            direct = run_experiment(parse_args(self.argv + ["--start", start, "--end", "2025-01-15"] + extra), raw=raw)
            m = results.read(direct / "cases/original", "metrics.json")
            self.assertAlmostEqual(m["net_return"], cases[i]["metrics"]["net_return"])
            self.assertAlmostEqual(m["fees"], cases[i]["metrics"]["fees"])
        self.assertEqual(trials.listing(run=root.name)["total"], 6)

    def test_validation_is_masked_locked_and_audited_after_cleanup(self):
        run_experiment(self.args, raw=self.raw)
        root = run_experiment(self.two, raw=self.raw, batch=self.batch | {"stress": {"fees": True}})
        url = f"runs/{root.name}/"
        groups = self.request(url + "batch")
        self.assertEqual(len(groups), 2)
        self.assertTrue(all("metrics" not in g["parts"][-1] for g in groups))
        report = self.request(url + "robustness")
        self.assertEqual(len(report["stress"]), 1)
        self.assertEqual(report["prior"], 1)
        self.assertIsNone(report["selection"])
        ranking = results.history()[0]["batch"]["summary"]
        self.assertAlmostEqual(ranking["average"], sum(g["parts"][0]["metrics"]["net_return"] for g in groups) / 2)
        entries = self.request("trials?q=momentum&run=" + root.name)
        self.assertEqual((entries["total"], entries["distinct"]), (5, 3))
        self.assertEqual((entries["studies"], entries["repeats"]), (1, 0))
        grouped = trials.listing(study="动量观察")
        self.assertEqual(len(grouped["groups"]), 2)
        self.assertEqual(grouped["groups"][0]["variants"], 3)
        self.assertEqual(grouped["total"], 5)
        self.assertTrue(all(not t["result"] for t in entries["items"] if t["role"] == "validation"))
        self.request(url+"validation", {"key": "g1", "reason": " "}, 400)
        choice = {"key": "g2", "reason": "原方案"}
        selected = self.request(url+"validation", choice)
        self.assertIn("net_return", selected["validation"]["metrics"])
        self.request(url+"validation", choice | {"key": "g1"}, 400)
        same = self.request(url+"validation", choice | {"reason": "篡改"})
        self.assertEqual(same["selection"]["views"], 2)
        self.assertEqual(same["selection"]["reason"], "原方案")
        results.delete_case(root.name, "original", ["original"])
        after = trials.listing(query="动量观察")
        self.assertEqual(after["total"], 5)
        self.assertEqual([t["variant"] for t in after["items"] if t["role"] == "validation" and t["result"]], ["g2"])
        self.assertTrue(all(t["context"]["formulas"]["momentum"]["formula"] for t in after["items"]))

    def test_invalid_scenarios_and_combined_limit(self):
        doc, cases = parse_config(self.raw)
        for stress in (dict(offsets=[0]), dict(offsets=[100]), dict(offsets=[-5]), dict(fees=1),
                       dict(pools=["csi300"]), dict(pools=["unknown"]), dict(capacity=-1), dict(slippage="yes")):
            with self.subTest(stress=stress), self.assertRaises(ValueError):
                run_experiment(self.args, raw=self.raw, batch=dict(grid={}, stress=stress))
        with self.assertRaisesRegex(ValueError, "512"):
            expand_grid(doc, cases, dict(grid={"interval": list(range(1, 513))}, stress=dict(fees=True)),
                        [{}], trading=TRADING_DEFAULTS)
        self.assertFalse(Path("runs").exists())

    def test_interrupt_and_repeat_survive(self):
        with patch("ashare_quant.backtest.simulate", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                run_experiment(self.args, raw=self.raw, batch=dict(grid={"interval": [1, 2]}))
        self.assertEqual(results.history()[0]["status"], "incomplete")
        self.assertEqual({t["status"] for t in trials.listing()["items"]}, {"interrupted"})
        run_experiment(self.args, raw=self.raw)
        run_experiment(self.args, raw=self.raw)
        entries = trials.listing()
        self.assertEqual((entries["distinct"], entries["total"]), (2, 4))
        self.assertEqual(entries["repeats"], 2)

    def test_preparation_failure_and_orphan_recovery(self):
        with patch("ashare_quant.backtest.prepare_period", side_effect=ValueError("基准缺失")):
            with self.assertRaisesRegex(ValueError, "基准缺失"):
                run_experiment(self.args, raw=self.raw)
        self.assertFalse(Path("runs").exists())
        self.assertEqual(trials.listing()["items"][0]["status"], "failed")
        root = run_experiment(self.args, raw=self.raw, batch=dict(grid={}, stress={"fees": True}))
        path = root / "manifest.json"
        manifest = json.loads(path.read_bytes())
        manifest.update(status="running", stress=[dict(status="pending")])
        path.write_text(json.dumps(manifest))
        trials.record(root.name, "stress-0", 1, dict(status="running"))
        with self.assertRaises(FileExistsError):
            run_experiment(self.args, raw=self.raw, run_id=root.name)
        self.assertEqual(trials.unfinished(), [root.name])
        with jobs.engine_lock():
            jobs.recover_trials()
        self.assertFalse(trials.unfinished())
        self.assertEqual(json.loads(path.read_bytes())["stress"][0]["status"], "failed")
        self.assertEqual(trials.listing(run=root.name)["items"][0]["status"], "interrupted")

    def test_source_from_before_journal_and_later_reuse(self):
        source = run_experiment(self.args, raw=self.raw)
        with trials.database() as db:
            db.execute("DELETE FROM trials")
        root = run_experiment(self.two, raw=self.raw, batch=self.batch | {"source": source.name + "/original"})
        self.assertEqual(results.robustness_details(root.name)["prior"], 1)
        run_experiment(self.args, raw=self.raw)
        self.assertEqual(results.robustness_details(root.name)["prior"], 2)

    def test_failed_account_and_overlap(self):
        args = parse_args(self.argv + ["--period", "2025-01-09", "2025-01-13",
                                       "--period", "2025-01-13", "2025-01-15"])
        with self.assertRaisesRegex(ValueError, "实验未完成"):
            run_experiment(args, raw=self.raw, batch=dict(grid={"0.count": [1, 500]}))
        summary = results.history()[0]["batch"]["summary"]
        self.assertTrue(summary["overlap"])
        self.assertEqual(summary["count"], 1)
        bad = [t for t in trials.listing()["items"] if t["status"] == "failed"]
        self.assertEqual(len(bad), 2)
        self.assertTrue(all(t["error"] for t in bad))

    def test_deflated_sharpe_requires_distinct_samples(self):
        one = dict(sharpe_ratio=1., skew=0, kurtosis=3, trading_days=252)
        two = dict(one, sharpe_ratio=0.)
        self.assertIsNone(deflated_sharpe([one, one]))
        self.assertIsNone(deflated_sharpe([one]))
        self.assertIsNone(deflated_sharpe([two, dict(one, trading_days=29)]))
        result = deflated_sharpe([one, two])
        self.assertEqual(result["n"], 2)
        self.assertTrue(.73 < result["value"] < .76)
