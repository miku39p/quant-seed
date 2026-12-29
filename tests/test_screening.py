"""Automatic screening on a deterministic local snapshot, including real Qlib reports."""

import asyncio
import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from ashare_quant import trials
from ashare_quant.cli import parse_args, run_experiment
from ashare_quant.research.lab import create_factor, delete_factor
from ashare_quant.web import jobs, results, screening
from ashare_quant.web.app import create_app
from test_backtest import case
from test_factor_lab import MEAN_CLOSE
from test_web import http


def fixture(**case_options):
    data = Path("snapshot")
    days = pd.bdate_range("2025-01-02", periods=45).strftime("%Y-%m-%d").tolist()
    for folder in ("calendars", "instruments"):
        (data / folder).mkdir(parents=True)
    (data / "calendars/day.txt").write_text("\n".join(days))
    codes = [f"sh60000{k}" for k in range(1, 7)]
    (data / "instruments/csi300.txt").write_text(
        "".join(f"{code.upper()}\t{days[0]}\t{days[-1]}\n" for code in codes))
    for k, code in enumerate(["sh000300", *codes]):
        folder = data / "features" / code
        folder.mkdir(parents=True)
        daily = np.ones(len(days))
        close = 10 * (1 + k * .003) ** np.arange(len(days))
        for field, values in dict(close=close, open=close, high=close, low=close, factor=daily,
                                  change=daily*k*.003, volume=daily*1e6, amount=close*1e6).items():
            np.asarray([0, *values], dtype="<f4").tofile(folder / f"{field}.day.bin")
    args = parse_args(["backtest", "--config", "template.json", "--data", "snapshot",
                       "--cash", "60000", "--start", days[6], "--end", days[12]])
    raw = dict(version=1, cases=dict(base=dict(case(count=2), **case_options)))
    source = run_experiment(args, raw=json.dumps(raw).encode(), name="动量模板")
    return days, source.name + "/base"


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        jobs.initialize()
        d, source = fixture()
        self.days = d
        self.body = dict(name="自动研究", source=source, items=[dict(key="momentum", params=dict(lookback=3))],
                         periods=[dict(start=d[8], end=d[24]), dict(start=d[25], end=d[42])],
                         rules=dict(horizon=2, holdout=True, neighbors=True))
        self.app = create_app(parse_args(["serve", "--data", "snapshot"]))

    def request(self, body=None, expected=200, path="factor/screens"):
        status, raw = asyncio.run(http(self.app, "/api/" + path, body))
        self.assertEqual(status, expected, raw[:300])
        return json.loads(raw)

    def run_job(self, key):
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
        jobs.worker(key)
        jobs.finish(key, "退出")
        return self.request(path="factor/screens/" + key)

    def test_suggestion_notes_survive_screening_and_never_change_strategy(self):
        item = self.body["items"][0]
        note = dict(model="demo-model", demo=True, goal="趋势", reason="延续", failure="反转", generated=False)
        item["idea"] = dict(note, params={"lookback": 99})
        self.request(self.body, 400)
        item["idea"] = note
        detail = self.run_job(self.request(self.body, 202)["id"])
        self.assertEqual(detail["status"], "success")
        self.assertEqual(detail["items"][0]["idea"], note)
        self.assertEqual(detail["items"][0]["params"]["lookback"], 3)

    def test_full_pipeline_freezes_custom_factor_and_seals_labels(self):
        custom = create_factor(MEAN_CLOSE)
        self.body["items"].extend([dict(key=custom["key"]), dict(key="reversal", params=dict(lookback=3))])
        key = self.request(self.body, 202)["id"]
        self.assertEqual(key, self.request(self.body, 202)["id"])
        self.assertTrue(jobs.recent()[0]["screening"])
        delete_factor(custom["id"])
        detail = self.run_job(key)
        self.assertEqual(detail["status"], "success", detail)
        self.assertEqual((detail["passed"], detail["rejected"], detail["failed"]), (1, 2, 0), detail)
        self.assertEqual(detail["plan"]["windows"][0]["signal_end"], self.days[21])
        self.assertNotIn("signal_end", detail["plan"]["windows"][1])
        self.assertTrue(all(len(t["tests"]) == 1 for t in detail["items"]))
        self.assertTrue(any("相关性" in t["reason"] for t in detail["items"]))
        passed, = [t for t in detail["items"] if t["status"] == "passed"]
        self.assertGreater(passed["validation"]["excess_return"], 0)
        self.assertEqual(trials.validation(passed["run"])["variant"], "g1")
        _, config, _ = results.load(passed["run"])
        self.assertEqual(config["cash"], 60000)
        self.assertEqual(config["batch"]["grid"]["0.count"], [2, 1, 3])
        self.assertEqual(len(config["batch"]["plan"]), 2)
        self.assertEqual(self.request()[0]["passed"], 1)

    def test_no_pass_is_success_and_does_not_run_backtests(self):
        self.body["items"] = [dict(key="reversal", params={"lookback": 2})]
        detail = self.run_job(self.request(self.body, 202)["id"])
        self.assertEqual((detail["status"], detail["rejected"]), ("success", 1), detail)
        self.assertEqual(len(results.history()), 1)

    def test_bad_inputs_and_cancellation(self):
        period = self.body["periods"][0]
        for change in [dict(items=[]), dict(items=self.body["items"] * 2), dict(rules={"win_rate": True}),
                       dict(rules={"holdout": True, "wins": 2}), dict(rules={"horizon": 20}),
                       dict(snapshot="stale"), dict(items=[dict(key="unknown")]),
                       dict(periods=[period, dict(start=period["end"], end=self.days[30])])]:
            self.request(self.body | change, 400)
        key = self.request(self.body, 202)["id"]
        jobs.cancel(key)
        self.assertEqual(self.request()[0]["status"], "cancelled")

    def test_partial_failure_keeps_other_results(self):
        self.body["items"].append(dict(key="reversal", params=dict(lookback=2)))
        self.body["items"][0]["params"]["lookback"] = 30
        detail = self.run_job(self.request(self.body, 202)["id"])
        self.assertEqual((detail["failed"], detail["rejected"], detail["passed"]), (1, 1, 0), detail)

    def test_negative_correlation_and_greedy_pruning(self):
        items = [dict(key=k, title=k, params={}, score=s) for k, s in zip("abc", [.1, .3, .2])]
        plan = dict(rules=dict(correlation=.7), case=case())
        matrix = [[1, -.8, .3], [-.8, 1, .9], [.3, .9, 1]]
        with patch.object(screening, "evaluate_correlation", return_value={"rank_corr": matrix}):
            kept = screening._deduplicate(Path("."), items, plan, [self.body["periods"][0] |
                                                  dict(actual_start=self.days[8], actual_end=self.days[24])])
        self.assertEqual([t["key"] for t in kept], ["b", "a"])

    def test_cancelled_screen_recovers_partial_progress(self):
        key = self.request(self.body, 202)["id"]
        partial = [dict(key="momentum", status="running", stage="单因子检验")]
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
            db.execute("UPDATE screens SET result=? WHERE job=?", (json.dumps(partial), key))
        jobs.cancel(key)
        jobs.finish(key, "服务停止")
        report = screening.records(key)
        self.assertEqual(report["status"], "cancelled")
        self.assertEqual(report["items"][0]["status"], "interrupted")
        self.assertFalse(jobs.has_pending())

    def test_holdout_is_not_revealed_when_in_sample_gate_fails(self):
        self.body["rules"]["drawdown"] = 0
        detail = self.run_job(self.request(self.body, 202)["id"])
        item, = detail["items"]
        self.assertEqual(item["status"], "rejected", item)
        self.assertIn("最大回撤", item["reason"])
        self.assertNotIn("validation", item)
        self.assertIsNone(trials.validation(item["run"]))
        self.assertFalse(any(t["result"] for t in trials.listing(run=item["run"])["items"]
                             if t["role"] == "validation"))

    def test_multi_period_screen_without_validation(self):
        self.body["rules"] = dict(horizon=3, wins=2)
        detail = self.run_job(self.request(self.body, 202)["id"])
        item, = detail["items"]
        self.assertEqual((detail["passed"], item["wins"], len(item["tests"])), (1, 2, 2))
        self.assertNotIn("validation", item)
        self.assertEqual(detail["plan"]["accounts"], 6)
        self.assertEqual(detail["plan"]["windows"][1]["signal_end"], self.days[38])
        results.delete_case(item["run"], "candidate", ["candidate"])
        saved = screening.records(detail["id"])["items"][0]
        self.assertTrue(saved["removed"])
        self.assertEqual(saved["returns"], item["returns"])

    def test_all_errors_fail_job(self):
        self.body["items"][0]["params"]["lookback"] = 50
        key = self.request(self.body, 202)["id"]
        with self.assertRaisesRegex(ValueError, "所有因子计算失败"):
            jobs.worker(key)
        jobs.finish(key, "运行失败")
        detail = screening.records(key)
        self.assertEqual((detail["status"], detail["failed"], detail["rejected"]), ("failed", 1, 0))
