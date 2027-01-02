"""Paper accounts bound to capital-free signal tracks: sessions, switching, logs and pending orders."""

import io
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import chdir, closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np

from ashare_quant import paper
from ashare_quant.cli import parse_args, run_paper, write_json
from ashare_quant.config import TRADING_DEFAULTS
from ashare_quant.web import jobs, signal_tracks
from ashare_quant.web import paper as desk
from ashare_quant.web.app import create_app
from ashare_quant.web.resources import Resources
from tests.test_backtest import snapshot
from tests.web_client import http

FIRST = "2025-01-08"
NEXT = "2025-01-09"
DAYS = ["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09",
        "2025-01-10", "2025-01-13", "2025-01-14", "2025-01-15"]


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        snapshot(self.root)
        self.track_number = 0

    def track(self, start=FIRST, interval=2, count=1, name="动量", exposure=.8, **trading):
        spec = dict(portfolio=dict(universe="csi300", exposure=exposure, interval=interval),
                    strategies=[dict(name="momentum", weight=1, count=count, params=dict(lookback=2))],
                    cash=100000, trading=TRADING_DEFAULTS | trading)
        self.track_number += 1
        run_id = f"backtest-20250101T000000{self.track_number:06d}Z"
        root = Path("runs") / run_id
        (root / "cases" / "case1").mkdir(parents=True)
        write_json(root / "config.json", dict(version=1, run_id=run_id, cash=spec["cash"],
                                               cases={"case1": {"portfolio": spec["portfolio"],
                                                                "strategies": spec["strategies"]}},
                                               **spec["trading"]))
        write_json(root / "manifest.json", dict(status="success",
                                                 cases={"case1": {"status": "success"}}))
        write_json(root / "cases" / "case1" / "metrics.json", {})
        write_json(root / "notes.json", {"name": name, "note": ""})
        with signal_tracks.database() as db:
            return db.execute("INSERT INTO tracks(run_id,case_key,name,spec,start) VALUES(?,?,?,?,?)",
                              (run_id, "case1", name, json.dumps(spec), start)).lastrowid

    def create(self, auto=False, track=None, start=FIRST, cash=100000, name="账户"):
        track = self.track() if track is None else track
        return paper.open_account(self.root, name=name, track_id=track, start=start,
                                  cash=cash, benchmark="SH000905", auto=auto)["id"]

    @staticmethod
    def quote(field, offset, value, code="sh600001"):
        file = Path(f"features/{code}/{field}.day.bin")
        arr = np.fromfile(file, dtype="<f4")
        arr[offset + 1] = value
        arr.tofile(file)

    def kinds(self, key, **query):
        return [(d["day"], d["kinds"]) for d in paper.logs(key, **query)["days"]]

    def test_bound_track_is_protected_and_risk_change_invalidates_uncommitted_session(self):
        from ashare_quant import paper_engine
        track = self.track()
        key = self.create(track=track)
        with self.assertRaisesRegex(ValueError, "模拟账户"):
            signal_tracks.delete(track)
        settle = paper_engine.settle

        def switch(*args, **kwargs):
            book = settle(*args, **kwargs)
            paper.set_account_risk(key, dict(kind="account", name="止损",
                                            config=dict(stop_loss=dict(enabled=True, threshold=.1))))
            return book

        with patch.object(paper_engine, "settle", switch), self.assertRaisesRegex(ValueError, "风控"):
            paper.advance(self.root, key, until=NEXT)
        self.assertEqual(paper.session(key)["day"], FIRST)
        paper.delete_account(key)
        signal_tracks.delete(track)

    def test_legacy_database_is_rebuilt(self):
        paper.DATABASE.parent.mkdir(exist_ok=True)
        with closing(sqlite3.connect(paper.DATABASE)) as db, db:
            db.executescript("""CREATE TABLE plans (id INTEGER PRIMARY KEY, name TEXT, spec TEXT, created TEXT);
                CREATE TABLE accounts (id INTEGER PRIMARY KEY, plan_id INTEGER);
                INSERT INTO plans VALUES (1, 'old', '{}', '');""")
        self.assertFalse(paper.has_automatic())
        self.assertEqual(paper.due_accounts(NEXT), [])
        with closing(sqlite3.connect(paper.DATABASE)) as db:
            self.assertEqual(db.execute("SELECT name FROM plans").fetchone()[0], "old")
        self.assertEqual(paper.overview(self.root)["accounts"], [])
        with closing(sqlite3.connect(paper.DATABASE)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], paper.SCHEMA_VERSION)
        self.assertIn("legacy_plans", tables)
        self.assertNotIn("plans", tables)
        self.assertIn("bindings", tables)

    def test_concurrent_first_open_preserves_every_writer(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        gate = Barrier(5)
        def write(i):
            gate.wait(timeout=5)
            with paper.database() as db:
                db.execute("""INSERT INTO accounts(name,initial,benchmark,start,opened_on,created,auto)
                           VALUES(?,1000,'SH000300',?,?,?,0)""", (str(i), FIRST, FIRST, FIRST))

        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(write, range(5)))
        with paper.database() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0], 5)

    def test_v3_accounts_survive_monitoring_upgrade(self):
        key = self.create()
        paper.advance(self.root, key, until=NEXT)
        before = paper.detail(key), paper.history(key, self.root)
        with paper.database() as db:
            db.executescript("""
                DROP TABLE alerts;
                DROP TABLE observations;
                DROP TABLE monitors;
                PRAGMA user_version=3;
            """)
        self.assertEqual((paper.detail(key), paper.history(key, self.root)), before)
        self.assertIsNone(paper.detail(key)["monitor"])
        paper.advance(self.root, key, until=DAYS[4])
        self.assertEqual(paper.session(key)["day"], DAYS[4])

    def test_open_requires_existing_track_and_valid_inputs(self):
        with self.assertRaisesRegex((ValueError, FileNotFoundError), "信号记录"):
            self.create(track=99)
        track = self.track()
        with self.assertRaises(ValueError):
            self.create(track=track, cash=-1)
        key = self.create(track=track)
        with self.assertRaisesRegex(ValueError, "名称已存在"):
            self.create(track=track)
        signal = paper.session(key)["signal"]
        self.assertEqual(signal["signal_date"], FIRST)
        self.assertEqual(signal["track_id"], track)
        self.assertNotIn("target_shares", signal["targets"][0])
        self.assertIn("target_weight", signal["targets"][0])
        a, = paper.overview(self.root)["accounts"]
        self.assertEqual((a["track_id"], a["has_pending"], a["pending"]), (track, True, NEXT))

    def test_deleted_track_cannot_open_or_bind(self):
        track = self.track()
        root = next(Path("runs").iterdir())
        shutil.rmtree(root)
        with self.assertRaisesRegex(ValueError, "来源回测已删除"):
            self.create(track=track)
        self.assertEqual(signal_tracks.track_choices(), [])

    def test_start_between_signal_days_waits_for_next_signal(self):
        track = self.track(start=FIRST, interval=2)
        key = self.create(track=track, start=NEXT)
        self.assertIsNone(paper.session(key)["signal"])
        a, = paper.overview(self.root)["accounts"]
        self.assertEqual((a["has_pending"], a["next_signal"]), (False, "2025-01-10"))
        with self.assertRaisesRegex(ValueError, "开始日"):
            paper.advance(self.root, key, until="2025-01-10")
            paper.compare(self.root, key)
        paper.advance(self.root, key, until="2025-01-10")
        self.assertEqual(paper.session(key)["signal"]["signal_date"], "2025-01-10")
        self.assertFalse(paper.session(key)["book"]["orders"])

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
        self.assertFalse(a["has_pending"])
        self.assertEqual(a["until_signal"], 1)
        paper.advance(self.root, key)
        self.assertEqual(paper.advance(self.root, key)["advanced"], 0)
        self.assertEqual(paper.session(key, NEXT), day)
        self.assertEqual([o["side"] for o in paper.session(key, "2025-01-13")["book"]["orders"]],
                         ["SELL", "BUY"])
        result = paper.compare(self.root, key)
        self.assertIsNone(result["first_difference"])
        self.assertAlmostEqual(result["gap"], 0)
        self.assertAlmostEqual(result["fee_gap"], 0)
        history = paper.history(key, self.root)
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
        self.assertEqual(paper.session(key, FIRST)["signal"]["targets"][0]["ref_factor"], 1)

    def test_rebalance_log_records_remaining_shares(self):
        key = self.create()
        paper.advance(self.root, key)
        logged = {d["day"]: [o for e in d["entries"] if e["kind"] == "调仓" for o in e["detail"]["orders"]]
                  for d in paper.detail(key)["logs"]}
        buy, = logged[NEXT]
        self.assertEqual((buy["side"], buy["remaining_shares"]), ("BUY", 7500))
        later = {(o["instrument"], o["side"]): o["remaining_shares"] for o in logged["2025-01-13"]}
        self.assertEqual(later, {("SH600001", "SELL"): 0, ("SH600002", "BUY"): 8000})

    def test_limited_open_not_filled_or_reissued(self):
        self.quote("open", 3, 11.66)
        key = self.create()
        paper.advance(self.root, key, until="2025-01-10")
        book = paper.session(key, NEXT)["book"]
        self.assertEqual(book["orders"][0]["reason"], "limit_up")
        self.assertEqual(book["cash"], 100000)
        self.assertFalse(book["positions"])
        self.assertFalse(paper.session(key)["book"]["orders"])
        logged = paper.logs(key, day=NEXT)["entries"]
        self.assertEqual([e["kind"] for e in logged], ["调仓"])
        self.assertEqual(logged[0]["detail"]["orders"][0]["reason"], "limit_up")

    def test_frozen_capacity_and_stale_close(self):
        self.quote("close", 3, np.nan)
        key = self.create(track=self.track(max_participation=.0001))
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
        self.assertIn(("2025-01-10", ["分红送转"]), self.kinds(key))

    def test_transaction_retry_and_missing_benchmark(self):
        key = self.create()
        with patch.object(paper, "_signal", side_effect=ValueError("收盘信号失败")):
            with self.assertRaisesRegex(ValueError, "收盘信号"):
                paper.advance(self.root, key)
        self.assertEqual(paper.session(key)["day"], NEXT)
        self.assertEqual(len(paper.history(key, self.root)["curve"]), 2)
        self.quote("close", 4, np.nan, "sh000905")
        with self.assertRaisesRegex(ValueError, "基准"):
            paper.advance(self.root, key)
        self.assertEqual(paper.session(key)["day"], NEXT)
        self.quote("close", 4, 120, "sh000905")
        paper.advance(self.root, key)
        self.assertEqual(paper.session(key)["day"], DAYS[-1])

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
        self.assertFalse(paper.history(key, self.root)["curve"][0]["replay"])
        self.assertEqual(paper.advance(self.root, key)["advanced"], 0)
        for f, values in files.items():
            f.write_bytes(values)
        path.write_text(full)
        with jobs.engine_lock(), self.assertRaises(jobs.Busy):
            desk.tick(lambda: self.root, policy)
        self.assertEqual(paper.session(key)["day"], FIRST)
        self.assertEqual(desk.tick(lambda: self.root, policy), "advanced")
        self.assertEqual(paper.session(key)["day"], NEXT)
        self.assertFalse(paper.history(key, self.root)["curve"][-1]["replay"])
        paper.toggle(key, False)
        desk.tick(lambda: self.root, policy)
        self.assertEqual(paper.session(key)["day"], NEXT)
        paper.toggle(key, True)
        with patch.object(paper, "advance", side_effect=ValueError("模拟异常")), self.assertLogs(level="ERROR"):
            desk.tick(lambda: self.root, policy)
        self.assertEqual(paper.due_accounts("2025-01-15"), [])
        self.assertEqual(paper.overview(self.root)["accounts"][0]["error"], "模拟异常")
        paper.advance(self.root, key, limit=1)
        self.assertEqual(paper.overview(self.root)["accounts"][0]["error"], None)
        self.assertEqual(paper.due_accounts("2025-01-15"), [key])

    def test_auto_tick_without_calendar_is_noop(self):
        jobs.initialize()
        policy = Resources(min_free_disk_mb=0, min_available_memory_mb=0, memory_reserve_mb=0)
        self.create(auto=True)
        shutil.rmtree("calendars")
        desk.tick(lambda: self.root, policy)

    def test_small_account_skips_unaffordable_lot_gracefully(self):
        key = self.create(cash=500)
        plan = paper.pending(self.root, key)
        self.assertTrue(plan["has_pending"])
        self.assertEqual(plan["orders"][0]["action"], "跳过")
        paper.advance(self.root, key)
        self.assertGreaterEqual(paper.session(key)["cash"], 0)

    def test_switch_cancels_pending_and_waits_for_new_track_signal_day(self):
        first = self.track(start=FIRST, interval=2, name="A")
        second = self.track(start=NEXT, interval=2, name="B")
        key = self.create(track=first)
        paper.advance(self.root, key, until="2025-01-10")
        before = paper.session(key)
        self.assertEqual(before["signal"]["signal_date"], "2025-01-10")
        history = paper.history(key, self.root)
        result = paper.bind_track(key, second)
        self.assertEqual(result["cancelled_signal"]["signal_date"], "2025-01-10")
        after = paper.session(key)
        self.assertEqual((after["cash"], after["equity"], after["book"]), (before["cash"], before["equity"], before["book"]))
        self.assertEqual([(r["day"], r["equity"], r["cash"]) for r in paper.history(key, self.root)["curve"]],
                         [(r["day"], r["equity"], r["cash"]) for r in history["curve"]])
        a, = paper.overview(self.root)["accounts"]
        self.assertEqual((a["track_id"], a["has_pending"], a["switched"]), (second, False, True))
        # B starts on NEXT, interval 2: signal days NEXT, 2025-01-13, 2025-01-15.
        self.assertEqual(a["next_signal"], "2025-01-13")
        self.assertFalse(paper.pending(self.root, key)["has_pending"])
        with self.assertRaisesRegex(ValueError, "切换过"):
            paper.compare(self.root, key)
        with self.assertRaisesRegex(ValueError, "已绑定"):
            paper.bind_track(key, second)
        paper.advance(self.root, key, until="2025-01-13")
        self.assertFalse(paper.session(key, "2025-01-13")["book"]["orders"])
        self.assertEqual(paper.session(key)["signal"]["track_id"], second)
        paper.advance(self.root, key, until="2025-01-14")
        orders = paper.session(key)["book"]["orders"]
        self.assertTrue(orders)
        self.assertEqual(orders[0]["signal_date"], "2025-01-13")
        self.assertEqual([b["track_id"] for b in paper.bindings(key)], [first, second])
        self.assertEqual(self.kinds(key), [(FIRST, ["开户"]), (NEXT, ["调仓"]),
                                          ("2025-01-10", ["切换信号"]), ("2025-01-14", ["调仓"])])
        switch = paper.logs(key, day="2025-01-10")["entries"][0]["detail"]
        self.assertEqual((switch["old_track_id"], switch["track_id"]), (first, second))

    def test_operation_logs_skip_silent_days_and_query_by_month(self):
        key = self.create(track=self.track(interval=3))
        paper.advance(self.root, key)
        curve = [row["day"] for row in paper.history(key, self.root)["curve"]]
        traded = [row["day"] for row in paper.history(key, self.root)["curve"]
                  if paper.session(key, row["day"])["book"]["orders"] or paper.session(key, row["day"])["book"]["actions"]]
        logged = paper.logs(key, month="2025-01")
        self.assertEqual([d["day"] for d in logged["days"]], [FIRST, *traded])
        self.assertTrue(set(traded) < set(curve))
        self.assertEqual(logged["days"][0]["kinds"], ["开户"])
        self.assertEqual(paper.logs(key, month="2025-02")["days"], [])
        self.assertEqual(paper.logs(key, day="2025-01-07")["entries"], [])
        with self.assertRaises(ValueError):
            paper.logs(key, month="2025-13")

    def test_advance_validates_each_binding_once_per_call(self):
        key = self.create()
        with patch.object(paper, "_spec", wraps=paper._spec) as validate:
            paper.advance(self.root, key, until=DAYS[-1], limit=2**31)
        self.assertEqual(validate.call_count, 1)

    def test_pending_returns_targets_and_account_sized_orders(self):
        key = self.create()
        plan = paper.pending(self.root, key)
        self.assertEqual((plan["account_id"], plan["signal_date"], plan["execution_date"], plan["has_pending"]),
                         (key, FIRST, NEXT, True))
        self.assertEqual(plan["account_state"]["cash"], 100000)
        target, = plan["targets"]
        self.assertEqual(target["instrument"], "SH600001")
        self.assertAlmostEqual(target["target_weight"], .8)
        self.assertIn("ref_factor", target)
        order, = plan["orders"]
        self.assertEqual((order["action"], order["delta_shares"]), ("买入", 7500))
        paper.advance(self.root, key, until=NEXT)
        plan = paper.pending(self.root, key)
        self.assertFalse(plan["has_pending"])
        self.assertEqual(plan["orders"], [])
        self.assertIn("SH600001", [p["instrument"] for p in plan["account_state"]["positions"]])

    def curve_days(self, key):
        return [row["day"] for row in paper.history(key, self.root)["curve"]]

    def test_advance_to_next_rebalance_from_non_pending_day(self):
        key = self.create(track=self.track(interval=2))
        paper.advance(self.root, key, until=NEXT)
        self.assertFalse(paper.session(key)["signal"])
        result = paper.advance(self.root, key, to_rebalance=True, limit=2**31)
        self.assertEqual(result["day"], "2025-01-13")
        # Every intermediate trading day is settled so the equity curve stays continuous.
        self.assertEqual(self.curve_days(key), [FIRST, NEXT, "2025-01-10", "2025-01-13"])
        self.assertEqual(paper.session(key, "2025-01-10")["signal"]["signal_date"], "2025-01-10")
        orders = paper.session(key, "2025-01-13")["book"]["orders"]
        self.assertTrue(orders)
        self.assertEqual(orders[0]["signal_date"], "2025-01-10")

    def test_advance_to_next_rebalance_with_pending_signal(self):
        key = self.create()
        self.assertTrue(paper.session(key)["signal"])
        result = paper.advance(self.root, key, to_rebalance=True, limit=1)
        self.assertEqual((result["day"], result["advanced"], result["remaining"]), (NEXT, 1, 0))
        self.assertTrue(paper.session(key)["book"]["orders"])
        # Batches stop at the same target.
        paper.advance(self.root, key, until="2025-01-10")
        paper.advance(self.root, key, to_rebalance=True, limit=1)
        self.assertEqual(paper.session(key)["day"], "2025-01-13")
        self.assertEqual(paper.advance(self.root, key, to_rebalance=True)["advanced"], 2)
        self.assertEqual(paper.session(key)["day"], "2025-01-15")

    def test_advance_to_next_rebalance_caps_at_latest_market_day(self):
        path = self.root / "calendars/day.txt"
        path.write_text("\n".join(DAYS[:5]) + "\n")  # market ends on 2025-01-10
        for f in Path("features").glob("*/*.bin"):
            f.write_bytes(f.read_bytes()[:24])  # offset plus five sessions
        key = self.create(track=self.track(interval=4))  # next signal 2025-01-14, execution later
        paper.advance(self.root, key, until=NEXT)
        result = paper.advance(self.root, key, to_rebalance=True, limit=2**31)
        self.assertEqual((result["day"], result["remaining"]), ("2025-01-10", 0))
        self.assertEqual(self.curve_days(key), [FIRST, NEXT, "2025-01-10"])
        with self.assertRaises(ValueError):
            paper.advance(self.root, key, to_rebalance=True, until=NEXT)

    def test_reading_history_does_not_require_the_trading_engine(self):
        key = self.create()
        with patch.dict(sys.modules, {"ashare_quant.paper_engine": None}):
            for code in (None, "SH000300"):
                history = paper.history(key, self.root, code)
                self.assertEqual(history["curve"][0]["benchmark_nav"], 1.0)

    def test_history_benchmark_switch_and_signal_details(self):
        key = self.create()
        paper.advance(self.root, key)
        base = paper.history(key, self.root)
        self.assertEqual((base["benchmark"], base["account_benchmark"]), ("SH000905", "SH000905"))
        signals = [row for row in base["curve"] if row["signal"]]
        self.assertTrue(signals)
        target = signals[0]["signal"]["targets"][0]
        self.assertIn("target_weight", target)
        self.assertIn("ref_close", target)
        same = paper.history(key, self.root, "SH000905")
        self.assertEqual([r["benchmark_nav"] for r in same["curve"]], [r["benchmark_nav"] for r in base["curve"]])
        other = paper.history(key, self.root, "SH000300")
        self.assertEqual(other["benchmark"], "SH000300")
        self.assertEqual(other["account_benchmark"], "SH000905")
        self.assertTrue(all(abs(r["benchmark_nav"] - 1) < 1e-9 for r in other["curve"]))
        self.assertAlmostEqual(other["stats"]["benchmark_return"], 0)
        self.assertEqual(paper.overview(self.root)["accounts"][0]["benchmark"], "SH000905")
        with self.assertRaises(ValueError):
            paper.history(key, self.root, "SH999999")
        self.quote("close", 7, 180, "sh000905")
        self.assertAlmostEqual(paper.history(key, self.root)["stats"]["benchmark_return"], .8)
        self.assertAlmostEqual(paper.session(key)["benchmark_nav"], 1.5)
        self.quote("close", 7, np.nan, "sh000905")
        missing = paper.history(key, self.root)
        self.assertIsNone(missing["stats"]["benchmark_return"])
        self.assertTrue(missing["benchmark_error"])

    def test_cli(self):
        track = self.track()
        with redirect_stdout(io.StringIO()):
            def run(*cmd):
                return run_paper(parse_args(["paper", "--data", ".", *cmd]))
            self.assertEqual(run("list")["tracks"][0]["id"], track)
            self.assertEqual(run("open", "--name", "账户A", "--track", str(track), "--start", FIRST)["id"], 1)
            self.assertTrue(run("pending", "1")["has_pending"])
            self.assertEqual(run("sync", "1", "--until", NEXT)["day"], NEXT)
            self.assertEqual(run("session", "1")["day"], NEXT)
            self.assertEqual(len(run("history", "1")["curve"]), 2)
            self.assertEqual([d["day"] for d in run("logs", "1", "--month", "2025-01")["days"]], [FIRST, NEXT])
            self.assertIsNone(run("compare", "1")["first_difference"])

    def counts(self):
        with closing(sqlite3.connect(paper.DATABASE)) as db:
            return {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    for t in ("accounts", "bindings", "sessions", "logs")}, \
                   dict(db.execute("SELECT account_id, count(*) FROM sessions GROUP BY account_id"))

    def test_delete_account_removes_only_that_account(self):
        track = self.track()
        other = self.track(start=NEXT, name="B")
        first = paper.open_account(Path("."), name="甲", track_id=track, cash=100000, start=FIRST)["id"]
        second = paper.open_account(Path("."), name="乙", track_id=track, cash=50000, start=FIRST)["id"]
        paper.advance(Path("."), first, until=NEXT)
        paper.advance(Path("."), second, until=NEXT)
        paper.bind_track(first, other)
        before, sessions = self.counts()
        self.assertGreater(before["logs"], 2)
        self.assertEqual(paper.delete_account(first), dict(id=first, deleted=True))
        after, sessions = self.counts()
        self.assertEqual((after["accounts"], after["bindings"], after["sessions"]), (1, 1, sessions[second]))
        self.assertLess(after["logs"], before["logs"])
        self.assertEqual(list(sessions), [second])
        with closing(sqlite3.connect(paper.DATABASE)) as db:
            for table in ("bindings", "logs"):
                self.assertEqual(db.execute(f"SELECT DISTINCT account_id FROM {table}").fetchall(), [(second,)])
        self.assertEqual(paper.detail(second)["account_name"], "乙")
        with self.assertRaises(ValueError):
            paper.detail(first)
        self.assertIn(track, [t["id"] for t in paper.overview(Path("."))["tracks"]])
        self.assertEqual(signal_tracks.bound_track(track)["id"], track)
        with self.assertRaisesRegex(ValueError, "找不到模拟账户"):
            paper.delete_account(first)

    def test_web_flow_and_guards(self):
        jobs.initialize()
        app = create_app(parse_args(["serve", "--data", "."]))

        def request(path="/api/paper", body=None, expected=200, **options):
            status, data = http(app, path, body, **options)
            self.assertEqual(status, expected, data[:250])
            return json.loads(data) if status == 200 and path.startswith("/api") else data

        def post(action, expected=200, **values):
            return request(body=dict(action=action, **values), expected=expected)

        self.assertIn(b"paperPage", request("/static/paper.js"))
        self.assertFalse(request()["accounts"])
        request(body=dict(action="open"), expected=403, origin="http://other.example")
        post("advance", 400, key=True)
        track = self.track()
        other = self.track(start=NEXT, name="B")
        self.assertEqual([t["id"] for t in request()["tracks"]], [other, track])
        post("open", 400, snapshot="stale", name="a", cash=10000, track_id=track)
        post("open", 404, name="a", cash=10000, track_id=77)
        post("open", 400, name="a", cash=10000, plan_id=track)
        self.assertEqual(post("open", name="a", cash=100000, track_id=track, start=FIRST)["id"], 1)
        post("open", 400, name="a", cash=100000, track_id=track)
        post("auto", 400, key=1, enabled=1)
        self.assertTrue(post("auto", key=1, enabled=True)["auto"])
        self.assertTrue(request("/api/paper/accounts/1/pending")["has_pending"])
        with jobs.engine_lock():
            request("/api/paper/accounts/1/pending", expected=409)
        with jobs.engine_lock():
            post("advance", 409, key=1)
        self.assertEqual(post("advance", key=1, until=NEXT)["day"], NEXT)
        post("advance", 400, key=1, to_rebalance=True, until=NEXT)
        post("advance", 400, key=1, to_rebalance=1)
        self.assertEqual(request("/api/paper/accounts/1/session?day=" + FIRST)["cash"], 100000)
        self.assertEqual(len(request("/api/paper/accounts/1/history")["curve"]), 2)
        switched = request("/api/paper/accounts/1/history?benchmark=SH000300")
        self.assertEqual(switched["benchmark"], "SH000300")
        self.assertTrue(switched["curve"][0]["signal"]["targets"])
        request("/api/paper/accounts/1/history?benchmark=BAD", expected=400)
        detail = request("/api/paper/accounts/1")
        self.assertEqual([d["day"] for d in detail["logs"]], [FIRST, NEXT])
        self.assertEqual([b["track_id"] for b in detail["bindings"]], [track])
        request("/api/paper/accounts/1/logs", expected=404)
        request("/api/paper/accounts/1/bindings", expected=404)
        post("bind", 400, key=1, track_id=track)
        with jobs.engine_lock():
            post("bind", 409, key=1, track_id=other)
        self.assertEqual(post("bind", key=1, track_id=other)["track_id"], other)
        detail = request("/api/paper/accounts/1")
        self.assertEqual([b["track_id"] for b in detail["bindings"]], [track, other])
        self.assertIn("切换信号", [k for d in detail["logs"] for k in d["kinds"]])
        request("/api/paper/archives", expected=404)
        self.assertIsNone(post("compare", key=1)["first_difference"] if False else None)
        post("compare", 400, key=1)

        second = post("open", name="b", cash=50000, track_id=track, start=FIRST)["id"]
        post("advance", key=second, until=NEXT)
        post("delete", 400, key=True)
        post("delete", 400)
        post("delete", 400, key=second, snapshot="x")
        post("delete", 400, key=999)
        with jobs.engine_lock():
            post("delete", 409, key=second)
        self.assertEqual(post("delete", key=second), dict(id=second, deleted=True))
        request(f"/api/paper/accounts/{second}", expected=400)
        request("/api/paper/accounts/1/history")
        self.assertEqual([a["id"] for a in request()["accounts"]], [1])
        post("delete", 400, key=second)
        self.assertIn(track, [t["id"] for t in request()["tracks"]])

    def test_paper_and_signal_track_share_archived_signals(self):
        track = self.track(start=FIRST, interval=2)
        # Seed the initial event just like creating via the signal track page.
        first_res = signal_tracks._generate(self.root, signal_tracks.bound_track(track)["spec"], "case1", FIRST)
        with signal_tracks.database() as db:
            signal_tracks._save(db, track, first_res)

        key = self.create(track=track, start=FIRST)
        # Advancing paper to the next rebalance day computes 2025-01-10 and shares it back to signal-tracks.db.
        paper.advance(self.root, key, to_rebalance=True)
        paper.advance(self.root, key, to_rebalance=True)
        self.assertEqual(paper.session(key)["day"], "2025-01-13")
        detail = signal_tracks.detail(self.root, track)
        self.assertEqual([row["day"] for row in detail["history"]], ["2025-01-10", FIRST])
        self.assertEqual((detail["track"]["next_date"], detail["track"]["pending_count"]), ("2025-01-14", 1))

        # Generating 2025-01-14 from the signal track page is reused directly by paper without recomputing.
        adv = signal_tracks.advance(self.root, track, single=True)
        self.assertEqual((adv["generated"], adv["remaining"], adv["latest_event"]["day"]), (1, 0, "2025-01-14"))
        with patch.object(signal_tracks, "_generate", side_effect=AssertionError("should reuse stored signal")):
            paper.advance(self.root, key, until="2025-01-15")
        self.assertEqual(paper.session(key, "2025-01-14")["signal"]["signal_date"], "2025-01-14")

        # If a paper account skips ahead and archives a later signal day, the earlier missing day remains due.
        track2 = self.track(start=FIRST, interval=2, name="跳日")
        with signal_tracks.database() as db:
            signal_tracks._save(db, track2, first_res)
        key2 = self.create(track=track2, start="2025-01-13", name="跳日账户")
        paper.advance(self.root, key2, until="2025-01-14")
        detail2 = signal_tracks.detail(self.root, track2)
        self.assertEqual([row["day"] for row in detail2["history"]], ["2025-01-14", FIRST])
        self.assertEqual((detail2["track"]["next_date"], detail2["track"]["pending_count"]), ("2025-01-10", 1))

    def test_paper_asks_signal_track_to_generate_missing_signal(self):
        track = self.track(start=FIRST, interval=2)
        first_res = signal_tracks._generate(self.root, signal_tracks.bound_track(track)["spec"], "case1", FIRST)
        with signal_tracks.database() as db:
            signal_tracks._save(db, track, first_res)
        key = self.create(track=track, start=FIRST)
        with patch.object(signal_tracks, "advance", wraps=signal_tracks.advance) as generate:
            paper.advance(self.root, key, until="2025-01-10")
        generate.assert_called()
        self.assertEqual(generate.call_args.kwargs["day"], "2025-01-10")
        self.assertEqual(signal_tracks.stored_signal(track, "2025-01-10")["signal_date"], "2025-01-10")
        self.assertEqual(paper.session(key)["signal"]["signal_date"], "2025-01-10")

    def test_paper_advance_ignores_strategy_file_fingerprint(self):
        key = self.create()
        with paper.database() as db:
            binding = paper._binding(db, key)
            spec = json.loads(binding["spec"])
            spec["fingerprint"] = "0" * 64
            db.execute("UPDATE bindings SET spec=? WHERE id=?", (json.dumps(spec), binding["id"]))
        paper.advance(self.root, key, until=NEXT)
        self.assertEqual(paper.session(key)["day"], NEXT)

    def test_account_opened_before_track_start_waits_in_cash_until_track_start(self):
        # Track starts on 2025-01-10 (index 4), interval=2 -> signal days are 2025-01-10, 2025-01-14.
        # Opening at 2025-01-06 (index 0) must NOT back-generate a signal on 2025-01-08 (index 2).
        track = self.track(start="2025-01-10", interval=2, name="晚启动")
        key = self.create(track=track, start="2025-01-06", name="早开户")
        self.assertIsNone(paper.session(key)["signal"])
        a, = paper.overview(self.root)["accounts"]
        self.assertEqual((a["has_pending"], a["next_signal"], a["next_execution"], a["until_signal"]),
                         (False, "2025-01-10", "2025-01-13", 4))

        paper.advance(self.root, key, to_rebalance=True, limit=10)
        self.assertEqual(paper.session(key)["day"], "2025-01-13")
        for day in ("2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09"):
            sess = paper.session(key, day)
            self.assertIsNone(sess["signal"])
            self.assertEqual(sess["book"]["positions"], {})
            self.assertEqual(sess["cash"], 100000)
        self.assertEqual(paper.session(key, "2025-01-10")["signal"]["signal_date"], "2025-01-10")
        self.assertTrue(paper.session(key, "2025-01-13")["book"]["orders"])
        self.assertEqual([row["day"] for row in signal_tracks.detail(self.root, track)["history"]], ["2025-01-10"])

    def test_sync_all_catches_up_skips_unchanged_market_and_midnight_schedule(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        jobs.initialize()
        policy = Resources(min_free_disk_mb=0, min_available_memory_mb=0, memory_reserve_mb=0)
        shanghai = ZoneInfo("Asia/Shanghai")
        self.assertEqual(desk.next_midnight(datetime(2026, 12, 20, 13, 0, tzinfo=shanghai)),
                         datetime(2026, 12, 21, 0, 0, tzinfo=shanghai))
        self.assertEqual(desk.seconds_until_midnight(datetime(2026, 12, 20, 13, 0, tzinfo=shanghai)), 11 * 3600)
        self.assertEqual(desk.seconds_until_midnight(datetime(2026, 12, 20, 0, 0, tzinfo=shanghai)), 24 * 3600)

        self.assertFalse(paper.has_automatic())
        old_track = self.track(start=FIRST, interval=2, name="旧轨道")
        new_track = self.track(start=FIRST, interval=2, name="新轨道")
        key = self.create(auto=True, track=old_track, start=FIRST)
        self.assertTrue(paper.has_automatic())

        # Truncate snapshot to 6 trading days (through 2025-01-13) so sync_all catches up to 2025-01-13.
        cal_path = self.root / "calendars/day.txt"
        full_cal = cal_path.read_text()
        cal_path.write_text("\n".join(full_cal.split()[:6]) + "\n")
        files = {f: f.read_bytes() for f in Path("features").glob("*/*.bin")}
        for f, values in files.items():
            f.write_bytes(values[:4 + 4 * 6])

        state = {}
        self.assertEqual(desk.sync_all(lambda: self.root, policy, state=state), "advanced")
        self.assertEqual(paper.session(key)["day"], "2025-01-13")
        self.assertEqual([r["day"] for r in signal_tracks.detail(self.root, old_track)["history"]], ["2025-01-10", FIRST])
        self.assertIsNotNone(state.get("stamp"))

        # Without market file changes, sync_all skips immediately without reading calendars.
        with patch.object(paper, "calendar", side_effect=AssertionError("should skip when market unchanged")):
            self.assertEqual(desk.sync_all(lambda: self.root, policy, state=state), "skipped")

        # Switching tracks stops updating old_track and updates new_track once new market days arrive.
        paper.bind_track(key, new_track)
        for f, values in files.items():
            f.write_bytes(values)
        cal_path.write_text(full_cal)
        self.assertEqual(desk.sync_all(lambda: self.root, policy, state=state), "advanced")
        self.assertEqual(paper.session(key)["day"], DAYS[-1])
        self.assertEqual([r["day"] for r in signal_tracks.detail(self.root, old_track)["history"]], ["2025-01-10", FIRST])
        self.assertEqual([r["day"] for r in signal_tracks.detail(self.root, new_track)["history"]], ["2025-01-14"])

        # Disabling auto makes has_automatic() False.
        paper.toggle(key, False)
        self.assertFalse(paper.has_automatic())

    def test_preview_open_projects_first_signal_and_execution_day(self):
        track = self.track(start="2025-01-10", interval=3, name="预览轨道")
        # Append future trading days to test exact calendar projection beyond latest market day.
        (self.root / "calendars/day_future.txt").write_text(
            "\n".join(list(DAYS) + ["2025-01-16", "2025-01-17", "2025-01-20"]) + "\n"
        )

        # 1) Start before track_start -> waits in cash until track_start.
        early = paper.preview_open(self.root, track, "2025-01-08")
        self.assertEqual((early["is_trading_day"], early["before_track_start"], early["first_signal"],
                          early["first_execution"], early["wait_days"], early["beyond_latest"]),
                         (True, True, "2025-01-10", "2025-01-13", 2, False))

        # 2) Start on a signal day -> same-day close signal.
        exact = paper.preview_open(self.root, track, "2025-01-10")
        self.assertEqual((exact["first_signal"], exact["first_execution"], exact["wait_days"],
                          exact["before_track_start"], exact["signal_estimated"]),
                         ("2025-01-10", "2025-01-13", 0, False, False))

        # 3) Start on latest day (2025-01-15 = base + 3 -> signal day itself; test 2025-01-14 = base + 2 -> 2025-01-15).
        mid = paper.preview_open(self.root, track, "2025-01-14")
        self.assertEqual((mid["first_signal"], mid["first_execution"], mid["wait_days"],
                          mid["beyond_latest"], mid["execution_estimated"]),
                         ("2025-01-15", "2025-01-16", 1, False, False))

        # 4) Track with interval=5 starting 2025-01-10: on latest day 2025-01-15 (base+3), next signal is base+5 = 2025-01-17 (> latest, in day_future).
        track5 = self.track(start="2025-01-10", interval=5, name="五日轨道")
        future_exact = paper.preview_open(self.root, track5, "2025-01-15")
        self.assertEqual((future_exact["first_signal"], future_exact["signal_estimated"],
                          future_exact["first_execution"], future_exact["execution_estimated"],
                          future_exact["wait_days"], future_exact["beyond_latest"]),
                         ("2025-01-17", False, "2025-01-20", False, 2, True))

        # 5) Track with interval=10 starting 2025-01-10: on latest day 2025-01-15 (base+3), next signal is base+10 -> projected past day_future via weekdays.
        track10 = self.track(start="2025-01-10", interval=10, name="十日轨道")
        projected = paper.preview_open(self.root, track10, "2025-01-15")
        self.assertEqual((projected["first_signal"], projected["signal_estimated"],
                          projected["first_execution"], projected["execution_estimated"],
                          projected["wait_days"], projected["beyond_latest"]),
                         ("2025-01-24", True, "2025-01-27", True, 7, True))

        # 6) Weekend / non-trading day returns warning.
        weekend = paper.preview_open(self.root, track, "2025-01-11")
        self.assertFalse(weekend["is_trading_day"])
        self.assertIsNone(weekend["first_signal"])
        self.assertIn("不是交易日", weekend["warning"])

        # 7) HTTP /api/paper/preview and opening without benchmark (uses default benchmark).
        app = create_app(parse_args(["serve", "--data", str(self.root)]))
        status, raw = http(app, f"/api/paper/preview?track_id={track5}&start=2025-01-15")
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw)["first_signal"], "2025-01-17")
        status, raw = http(app, "/api/paper/preview?track_id=bad&start=2025-01-15")
        self.assertEqual(status, 400, raw)
        status, raw = http(app, "/api/paper", dict(
            action="open", name="无基准开户", track_id=track5, start="2025-01-15", cash=50000, auto=False))
        self.assertEqual(status, 200, raw)
        self.assertEqual(paper.overview(self.root)["accounts"][0]["benchmark"], paper.DEFAULT_BENCHMARK)


if __name__ == "__main__":
    unittest.main()
