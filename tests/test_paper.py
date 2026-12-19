"""Persisted paper sessions, first-day timing and parity against independent Qlib runs."""

import asyncio
import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np

from ashare_quant import paper
from ashare_quant.cli import parse_args, run_paper, run_signals
from ashare_quant.signals import generate_signals
from ashare_quant.web import jobs
from ashare_quant.web import paper as desk
from ashare_quant.web.app import create_app
from ashare_quant.web.resources import Resources
from tests.test_backtest import snapshot
from tests.test_web import http

FIRST = "2025-01-08"
NEXT = "2025-01-09"


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        snapshot(self.root)

    def signal(self, **extra):
        return generate_signals(self.root, requested_date=FIRST, topk=1,
                                exposure=.8, params={"lookback": 2}, interval=2, **extra)

    def create(self, auto=False, **extra):
        saved = paper.save_plan("动量", self.signal(**extra))
        return paper.open_account(self.root, name="账户", plan_id=saved["plan_id"], start=FIRST,
                                  cash=100000, benchmark="SH000905", auto=auto)["id"]

    @staticmethod
    def quote(field, offset, value, code="sh600001"):
        file = Path(f"features/{code}/{field}.day.bin")
        arr = np.fromfile(file, dtype="<f4")
        arr[offset + 1] = value
        arr.tofile(file)

    def test_archive_plan_replay_and_fixed_costs(self):
        result = self.signal(trading_overrides={"min_cost": 87})
        saved = paper.save_plan("动量", result)
        self.assertEqual(result, paper.archived_signal(saved["signal_id"])["result"])
        with self.assertRaisesRegex(ValueError, "同名"):
            paper.save_plan("动量", self.signal())
        with self.assertRaises(ValueError):
            paper.save_plan(" ", result)
        rerun = paper.run_plan(self.root, saved["plan_id"], day=FIRST, cash=25000)
        self.assertEqual(rerun["trading"]["min_cost"], 87)
        self.assertEqual(paper.archives()["total"], 2)
        self.assertEqual(paper.archives(page=2)["items"], [])
        self.assertEqual(paper.archived_signal(saved["signal_id"])["result"]["summary"]["input_cash"], 100000)
        with patch.object(paper, "_fingerprint", return_value="changed"):
            with self.assertRaisesRegex(ValueError, "代码"):
                paper.run_plan(self.root, 1)

    def test_frozen_signal_next_open_calendar_restart_and_comparison(self):
        key = self.create()
        a, = paper.overview(self.root)["accounts"]
        self.assertEqual((a["pending"], a["next_signal"], a["next_execution"]),
                         (NEXT, "2025-01-10", "2025-01-13"))
        self.assertFalse(paper.session(key)["book"]["positions"])
        with self.assertRaisesRegex(ValueError, "至少"):
            paper.compare(self.root, key)
        paper.advance(self.root, key, until=NEXT)
        day = paper.session(key)
        self.assertEqual(day["book"]["positions"]["SH600001"]["shares"], 7500)
        self.assertEqual(day["book"]["orders"][0]["signal_date"], FIRST)
        self.assertAlmostEqual(day["benchmark_nav"], 1.1)
        self.assertEqual(day["fee"], 40.16)
        self.assertEqual(paper.advance(self.root, key, until=NEXT)["advanced"], 0)
        self.assertEqual(paper.session(key), day)
        a, = paper.overview(self.root)["accounts"]
        self.assertIsNone(a["pending"])
        self.assertEqual(a["until_signal"], 1)
        paper.advance(self.root, key)
        self.assertEqual(paper.advance(self.root, key)["advanced"], 0)
        self.assertEqual(paper.archives(account_id=key)["total"], 3)
        self.assertEqual(paper.session(key, NEXT), day)
        self.assertEqual([o["side"] for o in paper.session(key, "2025-01-13")["book"]["orders"]],
                         ["SELL", "BUY"])
        result = paper.compare(self.root, key)
        self.assertIsNone(result["first_difference"])
        self.assertAlmostEqual(result["gap"], 0)
        self.assertAlmostEqual(result["fee_gap"], 0)
        history = paper.history(key)
        self.assertEqual(len(history["curve"]), 6)
        self.assertAlmostEqual(history["stats"]["benchmark_return"], .5)
        self.assertAlmostEqual(history["stats"]["max_drawdown"], -.0011516)
        self.assertAlmostEqual(history["stats"]["pnl"], 3415.36)
        with self.assertRaisesRegex(ValueError, "倒退"):
            paper.advance(self.root, key, until=NEXT)

    def test_revised_snapshot_does_not_rewrite_the_frozen_signal_or_ledger(self):
        key = self.create()
        self.quote("close", 0, 20)
        paper.advance(self.root, key, until=NEXT)
        frozen = paper.session(key)
        self.assertIn("SH600001", frozen["book"]["positions"])
        comparison = paper.compare(self.root, key)
        self.assertEqual(comparison["first_difference"], NEXT)
        self.assertNotEqual(comparison["gap"], 0)
        self.assertEqual(paper.session(key), frozen)

    def test_updated_snapshot_can_rescale_prices_and_factors_without_creating_bonus(self):
        key = self.create()
        data = self.root / "version2"
        data.mkdir()
        snapshot(data)
        for version in (2, 3):
            if version == 3:
                data = self.root / "version3"
                data.mkdir()
                snapshot(data)
            for field in ("factor", "open", "close"):
                file = data / f"features/sh600001/{field}.day.bin"
                arr = np.fromfile(file, dtype="<f4")
                arr[1:] *= version
                arr.tofile(file)
            paper.advance(data, key, limit=1)
            book = paper.session(key)["book"]
            self.assertEqual(book["positions"]["SH600001"]["shares"], 7500)
            self.assertFalse(book["actions"])
        self.assertEqual(paper.archived_signal(2)["result"]["targets"][0]["ref_factor"], 1)

    def test_limited_open_not_filled_or_reissued(self):
        self.quote("open", 3, 11.66)
        key = self.create()
        paper.advance(self.root, key, until="2025-01-10")
        book = paper.session(key, NEXT)["book"]
        self.assertEqual(book["orders"][0]["reason"], "limit_up")
        self.assertEqual(book["cash"], 100000)
        self.assertFalse(book["positions"])
        self.assertFalse(paper.session(key)["book"]["orders"])

    def test_frozen_capacity_and_stale_close(self):
        self.quote("close", 3, np.nan)
        key = self.create(trading_overrides={"max_participation": .0001})
        paper.advance(self.root, key, until=NEXT)
        book = paper.session(key)["book"]
        order, = book["orders"]
        self.assertEqual((order["reason"], order["filled_shares"]), ("capacity", 900))
        self.assertTrue(book["positions"]["SH600001"]["stale"])
        self.assertEqual(book["positions"]["SH600001"]["price"], 10.71)

    def test_corporate_action_on_non_rebalance_day_once(self):
        for i in range(4, 8):
            self.quote("factor", i, 2.04)
        key = self.create()
        paper.advance(self.root, key, until=NEXT)
        paper.advance(self.root, key, until="2025-01-10")
        book = paper.session(key)["book"]
        event, = book["actions"]
        self.assertEqual((event["shares_before"], event["shares_after"]), (7500, 15000))
        self.assertGreater(event["dividend_cash"], 0)
        self.assertAlmostEqual(book["cash"], paper.session(key, NEXT)["cash"] + event["cash"])
        self.assertFalse(book["orders"])
        paper.advance(self.root, key)
        self.assertFalse(paper.session(key, "2025-01-13")["book"]["actions"])
        self.assertIsNone(paper.compare(self.root, key)["first_difference"])

    def test_transaction_retry_and_missing_benchmark(self):
        key = self.create()
        with patch.object(paper, "_signal", side_effect=ValueError("收盘信号失败")):
            with self.assertRaisesRegex(ValueError, "收盘信号"):
                paper.advance(self.root, key)
        self.assertEqual(paper.session(key)["day"], NEXT)
        self.assertEqual(paper.archives(account_id=key)["total"], 1)
        self.quote("close", 4, np.nan, "sh000905")
        with self.assertRaisesRegex(ValueError, "基准"):
            paper.advance(self.root, key)
        self.assertEqual(paper.session(key)["day"], NEXT)
        self.quote("close", 4, 120, "sh000905")
        paper.advance(self.root, key)
        self.assertEqual(paper.archives(account_id=key)["total"], 3)

    def test_incremental_snapshot_auto_worker_and_persisted_switch(self):
        jobs.initialize()
        policy = Resources(min_free_disk_mb=0, min_available_memory_mb=0, memory_reserve_mb=0)
        path = self.root / "calendars/day.txt"
        full = path.read_text()
        path.write_text("\n".join(full.split()[:3]) + "\n")
        files = {f: f.read_bytes() for f in Path("features").glob("*/*.bin")}
        for f, values in files.items():
            f.write_bytes(values[:16])  # offset plus three sessions
        key = self.create(auto=True)
        self.assertEqual(paper.advance(self.root, key)["advanced"], 0)
        for f, values in files.items():
            f.write_bytes(values)
        path.write_text(full)
        with jobs.engine_lock(), self.assertRaises(jobs.Busy):
            desk.tick(lambda: self.root, policy)
        self.assertEqual(paper.session(key)["day"], FIRST)
        desk.tick(lambda: self.root, policy)
        self.assertEqual(paper.session(key)["day"], NEXT)
        self.assertFalse(paper.history(key)["curve"][-1]["replay"])
        paper.toggle(key, False)
        desk.tick(lambda: self.root, policy)
        self.assertEqual(paper.session(key)["day"], NEXT)
        paper.toggle(key, True)
        with patch.object(paper, "advance", side_effect=ValueError("模拟异常")), self.assertLogs(level="ERROR"):
            desk.tick(lambda: self.root, policy)
        self.assertEqual(paper.due_accounts("2025-01-15"), [])
        self.assertEqual(paper.overview(self.root)["accounts"][0]["error"], "模拟异常")
        paper.advance(self.root, key, limit=1)
        self.assertEqual(paper.due_accounts("2025-01-15"), [key])

    def test_cli(self):
        with redirect_stdout(io.StringIO()):
            args = parse_args(["signals", "--data", ".", "--save-as", "策略A", "--interval", "2",
                               "--param", "lookback=2", "--date", FIRST, "--topk", "1"])
            self.assertEqual(run_signals(args)["archive"]["plan_id"], 1)
            def run(*cmd):
                return run_paper(parse_args(["paper", "--data", ".", *cmd]))
            self.assertEqual(run("list")["plans"][0]["spec"]["interval"], 2)
            self.assertEqual(run("open", "--name", "账户A", "--plan", "1", "--start", FIRST)["id"], 1)
            self.assertEqual(run("sync", "1", "--until", NEXT)["day"], NEXT)
            self.assertEqual(run("session", "1")["day"], NEXT)
            self.assertEqual(len(run("history", "1")["curve"]), 2)
            self.assertEqual(run("signal", "1")["day"], FIRST)
            self.assertIsNone(run("compare", "1")["first_difference"])

    def test_web_flow_and_guards(self):
        jobs.initialize()
        app = create_app(parse_args(["serve", "--data", "."]))

        def request(path="/api/paper", body=None, expected=200, **options):
            status, data = asyncio.run(http(app, path, body, **options))
            self.assertEqual(status, expected, data[:250])
            return json.loads(data) if status == 200 and path.startswith("/api") else data

        def post(action, expected=200, **values):
            return request(body=dict(action=action, **values), expected=expected)

        self.assertIn(b"paperPage", request("/static/paper.js"))
        self.assertFalse(request()["plans"])
        request(body=dict(action="open"), expected=403, origin="http://other.example")
        post("advance", 400, key=True)
        post("advance", 400, key=1, automatic=True)
        post("open", 400, snapshot="stale", name="a", cash=10000, plan_id=1)
        for bad in (0, False, 1.2):
            request("/api/signals/generate", dict(interval=bad, save_as="a"), 400)
        result = request("/api/signals/generate", dict(save_as="例子", interval=2, topk=1, signal_date=FIRST,
                                                       params=dict(lookback=2)))
        self.assertEqual(result["archive"]["plan_id"], 1)
        self.assertEqual(post("run", plan_id=1, day=FIRST)["archive"]["signal_id"], 2)
        post("open", 400, plan_id=1, cash=1, name="a", start="2025-01-11")
        post("open", 400, plan_id=1, cash=-1, name="a")
        self.assertEqual(post("open", plan_id=1, name="a", cash=100000, start=FIRST)["id"], 1)
        post("open", 400, plan_id=1, name="a", cash=100000)
        self.assertEqual(request("/api/paper/signals/3")["account_id"], 1)
        labels = request("/api/paper/signals/3/returns")["periods"]
        self.assertAlmostEqual(labels[0]["mean"], 10.9 / 10.7 - 1, places=6)
        self.assertIsNone(labels[1]["mean"])
        self.assertNotIn("periods", request("/api/paper/signals/3")["result"])
        post("auto", 400, key=1, enabled=1)
        self.assertTrue(post("auto", key=1, enabled=True)["auto"])
        with jobs.engine_lock():
            post("advance", 409, key=1)
        self.assertEqual(post("advance", key=1, until=NEXT)["day"], NEXT)
        self.assertEqual(request("/api/paper/accounts/1/session?day="+FIRST)["cash"], 100000)
        self.assertEqual(len(request("/api/paper/accounts/1/history")["curve"]), 2)
        self.assertEqual(request("/api/paper/archives?account_id=1")["total"], 1)
        self.assertIsNone(post("compare", key=1)["first_difference"])
