"""Backtest-bound signal records and their automated lifecycle."""

import asyncio
import json
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

from ashare_quant.cli import parse_args, write_json
from ashare_quant.config import TRADING_DEFAULTS
from ashare_quant.web import jobs, results, signal_tracks
from ashare_quant.web.app import create_app
from ashare_quant.web.resources import Resources
from tests.test_signals import make_snapshot
from tests.test_web import RUN, http


class SignalTrackTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        self.days = list(make_snapshot(self.root))
        self.case = dict(portfolio=dict(universe="csi300", exposure=0.8, interval=2),
                         strategies=[dict(name="momentum", weight=0.75, count=2, params={"lookback": 3}),
                                     dict(name="reversal", weight=0.25, count=1, params={"lookback": 2})])
        self.costs = TRADING_DEFAULTS | dict(open_cost=0.002, close_cost=0.003,
                                             min_cost=7.1, slippage_bps=12, max_participation=0.05)
        self.archive = results.RUNS / RUN
        self.config = dict(run_id=RUN, cash=43210, cases={"case1": self.case}, **self.costs)
        self.manifest = dict(status="success", cases={"case1": dict(status="success")})
        self.app = create_app(parse_args(["serve", "--data", str(self.root)]))
        self.policy = Resources(min_free_disk_mb=0, min_available_memory_mb=0, memory_reserve_mb=0)
        jobs.initialize()

    def write_archive(self):
        self.archive.mkdir(parents=True, exist_ok=True)
        write_json(self.archive / "config.json", self.config)
        write_json(self.archive / "manifest.json", self.manifest)
        if not self.manifest.get("batch"):
            out = self.archive / "cases/case1"
            out.mkdir(parents=True, exist_ok=True)
            write_json(out / "metrics.json", {"fills": 1})

    def request(self, url="", body=None, code=200, **kwargs):
        status, raw = asyncio.run(http(self.app, "/api/signals/records" + url, body, **kwargs))
        self.assertEqual(status, code, raw)
        if status != 403:
            return json.loads(raw)

    def create(self, **kwargs):
        return self.request(body=dict(action="create", run_id=RUN, case_key="case1", start=self.days[4], **kwargs))

    def test_signal_database_has_lookup_indexes(self):
        with signal_tracks.database() as db:
            indexes = {row[1] for row in db.execute("PRAGMA index_list(events)")} | {
                row[1] for row in db.execute("PRAGMA index_list(tracks)")}
        self.assertIn("events_track_id_id", indexes)
        self.assertIn("tracks_auto", indexes)

    def test_inherits_backtest_configuration_and_saves_details_once(self):
        self.assertEqual(self.request()["sources"], [])
        self.write_archive()
        source = self.request()["sources"][0]
        self.assertEqual(source["spec"]["cash"], 43210)
        self.assertEqual(source["spec"]["portfolio"], self.case["portfolio"])
        self.assertEqual(source["spec"]["trading"], self.costs)
        command = dict(action="create", run_id=RUN, case_key="case1", start=self.days[4])
        self.request(body=command | dict(cash=1), code=400)
        self.request(body=command | dict(start="2025-01-12"), code=400)
        self.request(body=command | dict(case_key="future"), code=404)
        self.request(body=command, code=403, origin="http://elsewhere.example")
        self.request(body=command | dict(positions="SZ000001 100"), code=400)
        record = self.create()
        self.assertEqual(self.create()["id"], record["id"])
        self.assertNotIn("auto", record)
        self.assertEqual(record["next_date"], self.days[6])
        self.assertEqual(self.request("?records=1"), dict(records=[record]))
        self.request(body=dict(action="auto", key=record["id"], enabled=True), code=400)
        detail = self.request(f"/{record['id']}")
        self.assertEqual(detail["next_due"], self.days[6])
        result = detail["result"]
        self.assertEqual(result["trading"], self.costs)
        self.assertEqual(result["case_key"], "case1")
        self.assertEqual(result["strategies"], self.case["strategies"])
        self.assertEqual(result["interval"], 2)
        self.assertEqual(result["exposure"], 0.8)
        self.assertTrue(result["pure"])
        self.assertNotIn("input_cash", result["summary"])
        self.assertNotIn("rebalance_orders", result)
        self.assertTrue(result["targets"])
        for target in result["targets"]:
            self.assertNotIn("target_shares", target)
            self.assertIn("target_weight", target)
            self.assertIn("ref_factor", target)
        self.assertEqual(len(detail["history"]), 1)

    def test_calendar_schedule_advance_and_delivery_cursor(self):
        self.write_archive()
        calendar_path = self.root / "calendars/day.txt"
        full = calendar_path.read_text()
        calendar_path.write_text("\n".join(self.days[:6]) + "\n")
        record = self.create()
        key = record["id"]
        self.assertEqual(self.request(f"/{key}")["next_due"], None)
        self.assertEqual(self.request(body=dict(action="advance", key=key, single=False))["generated"], 0)
        self.assertEqual(len(self.request(f"/{key}/events")["items"]), 1)
        calendar_path.write_text(full)
        self.assertEqual(self.request(f"/{key}")["next_due"], self.days[6])
        self.request(body=dict(action="advance", key=key, single=False))
        detail = self.request(f"/{key}")
        self.assertEqual([row["day"] for row in detail["history"]], self.days[4:9:2][::-1])
        self.assertTrue(detail["result"]["pure"])
        self.assertIsNone(detail["track"]["next_date"])
        self.assertIsNone(detail["next_due"])
        with patch.object(signal_tracks, "EVENT_PAGE_SIZE", 2):
            feed = self.request(f"/{key}/events")
            self.assertEqual(feed["version"], 1)
            self.assertTrue(feed["more"])
            self.assertEqual([item["day"] for item in feed["items"]], self.days[4:8:2])
            next_feed = self.request(f"/{key}/events?after={feed['after']}")
            self.assertFalse(next_feed["more"])
            self.assertEqual([item["day"] for item in next_feed["items"]], [self.days[8]])
        first = feed["items"][0]
        first_detail = self.request(f"/{key}/events/{first['id']}")
        self.assertEqual(first_detail["result"]["signal_date"], self.days[4])
        self.assertIsNone(first_detail["next_due"])

    def test_renames_immediately_and_cannot_archive_after_source_removal(self):
        self.write_archive()
        record = self.create()
        key = record["id"]
        results.annotate(RUN, {"name": "新名称"})
        self.assertEqual(self.request()["records"][0]["name"], "新名称")
        results.annotate(RUN, {"name": ""})
        self.assertEqual(self.request()["records"][0]["name"], "沪深 300 · 组合策略")
        results.annotate(RUN, {"name": "删前改名"})
        generate = signal_tracks._generate

        def remove_after_generation(*args, **kwargs):
            result = generate(*args, **kwargs)
            results.delete_case(RUN, "case1", ["case1"])
            return result

        with patch.object(signal_tracks, "_generate", side_effect=remove_after_generation):
            self.request(body=dict(action="advance", key=key, single=True), code=400)
        detail = self.request(f"/{key}")
        self.assertEqual(detail["track"]["name"], "删前改名")
        self.assertEqual(detail["track"]["status"], "deleted")
        self.assertNotIn("auto", detail["track"])
        self.assertIsNone(detail["track"]["next_date"])
        self.assertIsNone(detail["next_due"])
        self.assertEqual(len(detail["history"]), 1)
        self.assertEqual(self.request()["sources"], [])
        self.request(body=dict(action="delete", key=key))
        self.request(f"/{key}/events", code=404)
        self.request(f"/{key}", code=404)

    def test_plan_names_include_the_sub_case_only_for_multi_case_runs(self):
        self.write_archive()
        single = self.request()["sources"]
        self.assertEqual([s["name"] for s in single], ["沪深 300 · 组合策略"])
        self.assertNotIn("case1", self.create()["name"])

        run = "backtest-20261216T090000000000Z"
        archive = results.RUNS / run
        for key in ("case1", "case2"):
            (archive / "cases" / key).mkdir(parents=True)
            write_json(archive / "cases" / key / "metrics.json", {"fills": 1})
        write_json(archive / "config.json", self.config | dict(run_id=run, cases={"case1": self.case, "case2": self.case}))
        write_json(archive / "manifest.json", dict(status="success", cases={
            "case1": dict(status="success"), "case2": dict(status="success")}))
        multi = [s for s in self.request()["sources"] if s["run_id"] == run]
        self.assertEqual(sorted(s["name"] for s in multi),
                         ["沪深 300 · 方案对比 · case1", "沪深 300 · 方案对比 · case2"])
        self.assertEqual({s["kind"] for s in multi}, {"case"})
        created = self.request(body=dict(action="create", run_id=run, case_key="case2", start=self.days[4]))
        self.assertEqual(created["name"], "沪深 300 · 方案对比 · case2")
        results.annotate(run, {"name": "对比"})
        names = sorted(r["name"] for r in self.request("?records=1")["records"] if r["run_id"] == run)
        self.assertEqual(names, ["对比 · case2"])
        # Even when only one case of the comparison is usable, its name keeps the sub-case.
        (archive / "cases" / "case1" / "metrics.json").unlink()
        write_json(archive / "manifest.json", dict(status="incomplete", cases={
            "case1": dict(status="failed"), "case2": dict(status="success")}))
        self.assertEqual([s["name"] for s in self.request()["sources"] if s["run_id"] == run], ["对比 · case2"])

    def test_batch_only_offers_successful_concrete_parameter_combinations(self):
        self.config.update(cases={"g1": self.case,
                                  "g2": self.case | {"portfolio": self.case["portfolio"] | {"interval": 3}}},
                           periods=[dict(start=self.days[3], end=self.days[8])],
                           batch=dict(base={"case1": self.case}, labels={"interval": "调仓间隔"}))
        success = dict(status="success", metrics={"net_return": 0.1})
        self.manifest.update(status="incomplete", batch=True, cases={
            "g1": dict(status="failed", periods=[dict(status="failed")]),
            "g2": dict(status="success", periods=[success])})
        self.write_archive()
        sources = self.request()["sources"]
        self.assertEqual([(s["case_key"], s["name"]) for s in sources], [("g2", "沪深 300 · 组合策略 · 第 2 组")])
        record = self.request(body=dict(action="create", run_id=RUN, case_key="g2", start=self.days[4]))
        self.assertEqual(record["spec"]["portfolio"]["interval"], 3)
        self.assertEqual(record["next_date"], self.days[7])

    def test_manual_advance_single_and_catch_up(self):
        self.write_archive()
        record = self.create()
        key = record["id"]
        self.assertEqual(record["pending_count"], 2)
        detail = self.request(f"/{key}")
        self.assertEqual(detail["latest"], self.days[-2])
        self.assertEqual(detail["track"]["pending_count"], 2)
        self.assertEqual(detail["next_due"], self.days[6])

        self.request(body=dict(action="advance", key=key, single=1), code=400)
        self.request(body=dict(action="advance", key=key, single=True, day=self.days[5]), code=400)
        # Generating a specific due day (skipping an intermediate day) leaves next_due on the earlier event.
        later = self.request(body=dict(action="advance", key=key, single=True, day=self.days[8]))
        self.assertEqual((later["generated"], later["remaining"], later["latest_event"]["day"]), (1, 1, self.days[8]))
        first_id = detail["signal"]["id"]
        self.assertEqual(self.request(f"/{key}/events/{first_id}")["next_due"], self.days[6])
        self.assertIsNone(self.request(f"/{key}")["next_due"])
        # Clicking "下一个信号日" on the earlier event generates the missing next scheduled day directly.
        gap = self.request(body=dict(action="advance", key=key, single=True, day=self.days[6]))
        self.assertEqual((gap["generated"], gap["remaining"], gap["latest_event"]["day"]), (1, 0, self.days[6]))
        again = self.request(body=dict(action="advance", key=key, single=False))
        self.assertEqual((again["generated"], again["remaining"]), (0, 0))
        history = [row["day"] for row in self.request(f"/{key}")["history"]]
        self.assertEqual(history, [self.days[8], self.days[6], self.days[4]])

        results.delete_case(RUN, "case1", ["case1"])
        self.request(body=dict(action="advance", key=key, single=True), code=400)
