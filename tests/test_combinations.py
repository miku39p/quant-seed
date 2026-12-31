import io
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np

from ashare_quant import paper
from ashare_quant.cli import parse_args
from ashare_quant.research import lab
from ashare_quant.web import candidates, combinations as combo, jobs, screening
from ashare_quant.web.app import create_app
from tests.test_candidates import MEAN_IDEA, MEAN_SPEC, MOMENTUM_SPEC
from tests.web_client import call
from tests.test_screening import fixture


class SearchTests(unittest.TestCase):
    def test_template_groups_match_numbers_but_keep_execution_conditions_distinct(self):
        source = screening.resolve_source(screening.STANDARD_SOURCE)
        standard = dict(source["template"], case=source["spec"], count=5)
        archived = dict(standard, cash=60000.0, count=2,
                        case=dict(portfolio=dict(source["spec"]["portfolio"], exposure=1.0)))
        risk = dict(config=dict(benchmark_ma=dict(enabled=True, window=20)))
        templates = [standard, archived, dict(archived, cash=60000.01),
                     dict(archived, case=dict(archived["case"], signal_risk=risk)),
                     dict(archived, trading=dict(archived["trading"], min_cost=6))]
        pool = []
        for i, template in enumerate(templates, 1):
            run = dict(job=str(i), job_status="success", status="passed", expression=str(i),
                       windows=[dict(actual_end="2025-01-02")], template=template, holdout=False)
            pool.append(dict(id=i, title=str(i), factor_key=f"custom_{i}", expression=str(i),
                             warmup=2, runs=[run]))
        pool[0]["runs"].append(dict(pool[0]["runs"][0], job="older", template=archived,
                                        windows=[dict(actual_end="2025-02-01")]))
        with patch.object(candidates, "listing", return_value=pool):
            groups = combo.catalog()
        self.assertEqual([[m["id"] for m in g["members"]] for g in groups], [[1, 2], [3], [4], [5]])
        self.assertEqual([m["count"] for m in groups[0]["members"]], [5, 2])
        self.assertEqual(groups[2]["members"][0]["warmup"], 19)
        self.assertEqual(groups[0]["members"][0]["end"], "2025-02-01")

    def test_grid_and_dynamic_cap(self):
        rules = combo.settings(dict(size=3, cap=40, method="grid"), 5)
        weights = list(combo._weights(rules))
        self.assertEqual(len(weights), 7)
        for w in weights:
            self.assertAlmostEqual(sum(w), 1)
            self.assertLessEqual(max(w), .4)
        for size in range(2, 9):
            r = combo.settings(dict(size=size, cap=63, method="minimum_variance"), 8)
            self.assertLessEqual((1-r["strength"]/100)/size+r["strength"]/100, .6300001)
        for kwargs in (dict(size=True), dict(size=4), dict(limit=101), dict(cap=49),
                       dict(correlation=float("nan")), dict(cap=50, method="inverse_volatility")):
            with self.assertRaises(ValueError):
                combo.settings(kwargs, 3)

    def test_dedup_and_ranking(self):
        m = [dict(id=i, key=str(i), title=str(i), params={}, count=1) for i in range(1, 4)]
        plan = dict(members=m, template=dict(case=dict(portfolio={})),
                    rules=combo.settings(dict(correlation=.8), 3))
        items = dict(solo=[], excluded=[], pairs=[], ranking=[], failed=[], winner=None)
        def run(_, case):
            series = [[0,1,2,3], [0,2,4,6], [1,0,0,1]]
            values = series[int(case["strategies"][0]["name"])-1]
            metrics = dict(fills=2, net_return=.1, max_drawdown=-.2,
                           average_daily_turnover=.2, sharpe_ratio=1)
            if len(case["strategies"]) > 1 and values[1] == 2:
                metrics.update(net_return=.09, max_drawdown=-.05, average_daily_turnover=.1, sharpe_ratio=2)
            return metrics, np.array(values)
        with patch.object(combo, "_period", return_value=None), patch.object(combo, "_run", run):
            combo._search(dict(combination=plan), items, lambda *_: None)
        self.assertEqual([r["ids"] for r in items["ranking"]], [[2,3], [1,3]])
        self.assertEqual(items["ranking"][0]["score"], 75)
        self.assertTrue(items["pairs"][0]["excluded"])


class CombinationFlow(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        jobs.initialize()
        self.days, source = fixture()
        d = self.days
        self.app = create_app(parse_args(["serve", "--data", "snapshot"]))
        self.factors = []
        for spec in [MEAN_SPEC, dict(MOMENTUM_SPEC, direction="high")]:
            cand = candidates.create(dict(spec=spec, idea=MEAN_IDEA))
            body = dict(name="已验证", source=source, items=[dict(key=cand["key"])],
                        periods=[dict(start=d[8], end=d[24])], rules=dict(horizon=2))
            key = self.req("factor/screens", body, 202)["id"]
            self.run_job(key)
            self.factors.append(candidates.admit(cand["id"], dict(screen_job=key)))
        catalog = self.req("combinations")
        self.assertEqual(catalog["days"], self.days)
        group, = catalog["groups"]
        self.assertTrue(all(m["warmup"] > 0 for m in group["members"]))
        self.body = dict(name="自动组合", members=[m["ref"] for m in group["members"]], snapshot="snapshot",
                         periods=[dict(start=d[8], end=d[24]), dict(start=d[25], end=d[37])],
                         rules=dict(correlation=1, limit=3, method="grid", cap=60))
        self.track = dict(name="测试组合", confirm=True, auto=False, start=d[38], snapshot="snapshot",
                          rules=dict(window=2, excess=.05, drawdown=.1, execution=1000, fees=100))

    def req(self, path, body=None, expected=200):
        status, data = call(self.app, "POST" if body else "GET", "/api/"+path, body)
        self.assertEqual(status, expected, data)
        return data

    def run_job(self, key):
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
        jobs.worker(key)
        jobs.finish(key, "退出")

    def test_prepare_checks_warmup_and_validation_benchmark(self):
        early = [dict(self.body["periods"][0], start=self.days[1]), self.body["periods"][1]]
        self.req("combinations", dict(self.body, periods=early), 400)
        code = combo.catalog()[0]["template"]["benchmark"].lower()
        path = Path("snapshot/features") / code / "close.day.bin"
        quotes = np.fromfile(path, dtype="<f4")
        quotes[33] = np.nan
        quotes.tofile(path)
        self.req("combinations", self.body, 400)

    def test_locked_winner_and_paper_replay(self):
        key = self.req("combinations", self.body, 202)["id"]
        url = "combinations/" + key
        self.req(url + "/track", self.track, 400)
        self.assertEqual(self.req("combinations", self.body, 202)["id"], key)
        overview = self.req("research/overview")
        self.assertEqual(overview["combinations"][0]["status"], "queued")
        self.assertEqual([c["lifecycle"] for c in overview["candidates"]], ["admitted"] * 2)
        lab.delete_factor(self.factors[0]["factor_id"])
        periods = []
        original = combo._period
        def load(payload, index):
            if index:
                self.assertTrue(combo.records(key)["result"]["winner"])
                self.assertIsNone(combo.records(key)["result"]["validation"])
            periods.append(index)
            return original(payload, index)
        with patch.object(combo, "_period", load):
            self.run_job(key)
        self.assertEqual(periods, [0,1])
        result = self.req(url)["result"]
        self.assertEqual(len(result["ranking"]), 3)
        self.assertTrue(result["validation"]["passed"])
        v = result["validation"]
        self.assertEqual(v["dates"], self.days[25:38])
        self.assertAlmostEqual(v["nav"][-1] - 1, v["metrics"]["net_return"])
        self.assertAlmostEqual(v["benchmark_nav"][-1] - 1, v["metrics"]["benchmark_return"])
        self.assertNotIn("benchmark_nav", combo.records(key)["result"]["validation"])
        self.req(url+"/track", dict(self.track, confirm=False), 400)
        self.req(url+"/track", dict(self.track, start=self.days[36]), 400)
        account = self.req(url+"/track", self.track, 201)["id"]
        self.req(url+"/track", self.track, 409)
        self.assertEqual(self.req("research/overview")["accounts"][0]["replay"], 1)
        self.assertTrue(paper.history(account, Path("snapshot"))["curve"][0]["replay"])
        paper.advance(Path("snapshot"), account, until=self.days[41])
        self.assertIsNone(paper.compare(Path("snapshot"), account)["first_difference"])
        info = paper.detail(account)
        self.assertEqual(info["monitor"]["job"], key)
        self.assertEqual(len(info["bindings"][0]["spec"]["definitions"]), 2)
        overview = self.req("research/overview")
        study, = overview["combinations"]
        self.assertEqual(study["status"], "passed")
        self.assertEqual(len(study["winners"]), 2)
        self.assertEqual(study["net_return"], v["metrics"]["net_return"])
        self.assertNotIn("members", study)
        tracked, = overview["accounts"]
        self.assertEqual((tracked["id"], tracked["job"], tracked["candidate_id"]), (account, key, 0))
        self.assertEqual(tracked["day"], self.days[41])
        self.assertEqual(tracked["replay"], 1)
        self.assertNotIn("spec", tracked)
        paper.advance(Path("snapshot"), account, until=self.days[-1])
        latest = self.req(url+"/track", dict(self.track, start=self.days[-1], name="最新日开户"), 201)["id"]
        by_id = {a["id"]: a for a in self.req("research/overview")["accounts"]}
        self.assertEqual(by_id[account]["day"], self.days[-1])
        self.assertEqual(by_id[account]["replay"], 1)
        self.assertTrue(paper.history(account, Path("snapshot"))["curve"][-1]["replay"])
        self.assertEqual(by_id[latest]["replay"], 0)
        self.assertFalse(paper.history(latest, Path("snapshot"))["curve"][0]["replay"])

    def test_validation_through_last_close_without_future_calendar(self):
        self.assertFalse(Path("snapshot/calendars/day_future.txt").exists())
        self.body["periods"][1]["end"] = self.days[-1]
        key = self.req("combinations", self.body, 202)["id"]
        self.run_job(key)
        validation = self.req("combinations/"+key)["result"]["validation"]
        self.assertEqual(validation["dates"], self.days[25:])
        self.assertEqual(len(validation["nav"]), len(self.days[25:]))

    def test_holdout_failure_never_reselects(self):
        d = self.days
        self.req("combinations", dict(self.body, periods=[
            dict(start=d[8], end=d[20]), dict(start=d[21], end=d[40])]), 400)
        self.req("combinations", dict(self.body, members=self.body["members"]*2), 400)
        self.body["rules"]["min_return"] = 5
        key = self.req("combinations", self.body, 202)["id"]
        with patch.object(combo, "_run", wraps=combo._run) as run:
            self.run_job(key)
        result = self.req("combinations/"+key)["result"]
        self.assertFalse(result["validation"]["passed"])
        self.assertEqual(run.call_count, 2+3+1)
        self.req("combinations/"+key+"/track", self.track, 400)
        self.body["rules"]["correlation"] = .1
        key = self.req("combinations", self.body, 202)["id"]
        self.run_job(key)
        self.assertIsNone(combo.records(key)["result"]["validation"])
        self.assertEqual(combo.records(key)["result"]["available"], 0)
        self.assertEqual([c["status"] for c in self.req("research/overview")["combinations"]],
                         ["empty", "rejected"])
