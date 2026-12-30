"""Candidate promotion and paper monitoring against a deterministic local Qlib snapshot."""

import asyncio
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
from ashare_quant.web import candidates, jobs, signal_tracks
from ashare_quant.web.app import create_app
from test_candidates import MEAN_IDEA, MEAN_SPEC
from test_factor_lab import call
from test_screening import fixture


class TrackingCase(unittest.TestCase):
    template = {}

    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        jobs.initialize()
        self.days, source = fixture(**self.template)
        self.app = create_app(parse_args(["serve", "--data", "snapshot"]))
        cand = candidates.create(dict(spec=MEAN_SPEC, idea=MEAN_IDEA))
        self.url = f"factor/candidates/{cand['id']}/track"
        screen = dict(name="模拟跟踪", source=source, items=[dict(key=cand["key"])],
                      periods=[dict(start=self.days[8], end=self.days[24])], rules=dict(horizon=2))
        job = self.request("factor/screens", screen, 202)["id"]
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job,))
        jobs.worker(job)
        jobs.finish(job, "退出")
        self.body = dict(name="测试账户", confirm=True, factor_key="custom_1", screen_job=job, auto=False,
                         start=self.days[24], snapshot="snapshot",
                         rules=dict(window=2, excess=.01, drawdown=.01, execution=1, fees=.01))
        self.request(self.url, self.body, 400)
        self.admitted = candidates.admit(cand["id"], {"screen_job": job})
        self.body["factor_key"] = self.admitted["factor_key"]

    def request(self, path, body=None, expected=200):
        status, data = asyncio.run(call(self.app, "POST" if body is not None else "GET", "/api/" + path, body))
        self.assertEqual(status, expected, data)
        return data


class TrackingTests(TrackingCase):
    def test_overview_leaves_replay_after_new_data(self):
        root = Path("snapshot")
        calendar = root / "calendars/day.txt"
        features = {p: p.read_bytes() for p in root.glob("features/*/*.bin")}
        calendar.write_text("\n".join(self.days[:27]))
        for p, raw in features.items():
            p.write_bytes(raw[:28*4])  # Offset and 27 daily values.
        key = self.request(self.url, self.body, 201)["id"]
        paper.advance(root, key, until=self.days[26])
        self.assertEqual(self.request("research/overview")["accounts"][0]["replay"], 1)
        calendar.write_text("\n".join(self.days))
        for p, raw in features.items():
            p.write_bytes(raw)
        paper.advance(root, key, until=self.days[27])
        tracked, = self.request("research/overview")["accounts"]
        self.assertEqual((tracked["day"], tracked["replay"]), (self.days[27], 0))
        self.assertEqual([r["replay"] for r in paper.history(key)["curve"]], [True, True, True, False])

    def test_confirmation_atomicity_and_frozen_account(self):
        for invalid in [dict(confirm=1), dict(screen_job="unknown"), dict(start=self.days[23]),
                        dict(rules=dict(self.body["rules"], window=True)), dict(account_risk=None),
                        dict(factor_key="other"), dict(snapshot="yesterday")]:
            self.request(self.url, dict(self.body, **invalid), 400)
        # A table on the main connection must not shadow the attached signal store.
        with paper.database() as db:
            db.execute("CREATE TABLE events (unrelated TEXT)")
        result = self.request(self.url, self.body, 201)
        key, track = result["id"], result["track_id"]
        self.assertEqual(signal_tracks.stored_signal(track, self.days[24])["signal_date"], self.days[24])
        self.request(self.url, self.body, 409)
        self.request(self.url, dict(self.body, start=self.days[25]), 400)  # name collision after INSERT
        self.assertEqual(len(self.request("signals/records")["records"]), 1)
        self.request("signals/records", dict(action="delete", key=track), 400)
        self.request("paper", dict(action="bind", key=key, track_id=track), 400)
        self.request("paper", dict(action="risk", key=key, account_risk=None), 400)
        lab.delete_factor(self.admitted["factor_id"])
        candidates.delete(self.admitted["id"])
        choice, = self.request("paper")["tracks"]
        self.assertEqual(choice["definitions"][self.body["factor_key"]]["title"], self.admitted["title"])
        self.request("paper", dict(action="advance", key=key, until=self.days[27]))
        detail = self.request(f"paper/accounts/{key}")
        self.assertEqual(detail["bindings"][0]["spec"]["definitions"][self.body["factor_key"]]["expression"],
                         self.admitted["expression"])
        self.assertEqual(paper.session(key, self.days[26])["signal"]["signal_date"], self.days[26])
        monitor = detail["monitor"]
        self.assertIsNone(monitor["error"])
        self.assertEqual(monitor["pending"], 0)
        self.assertEqual([r["days"] for r in monitor["observations"]], [2, 2, 1])
        self.assertEqual(monitor["observations"][0]["start"], self.days[25])
        self.assertEqual(monitor["observations"][0]["execution"], 0)
        self.assertEqual(monitor["observations"][0]["fees"], 0)
        self.assertGreater(monitor["observations"][0]["excess"], 0)
        # Automatic catch-up reaches the last quote without a day_future.txt file.
        paper.toggle(key, True)
        paper.advance(Path("snapshot"), key, automatic=True, limit=100)
        latest = paper.detail(key)["monitor"]
        self.assertIsNone(latest["error"])
        self.assertEqual(latest["observations"][0]["day"], self.days[-1])
        self.assertEqual(latest["observations"][0]["execution"], 0)
        self.request("paper", dict(action="delete", key=key))
        signal_tracks.delete(track)

    def test_alert_evidence_replay_retry_and_manual_review(self):
        key = self.request(self.url, self.body, 201)["id"]
        path = f"paper/accounts/{key}"
        # A benchmark rally and a holding drawdown breach both thresholds.
        def revise(code, day, value):
            file = Path("snapshot/features") / code / "close.day.bin"
            prices = np.fromfile(file, dtype="<f4")
            prices[day + 1] = value
            prices.tofile(file)
        revise("sh000300", 26, 13)
        revise("sh600006", 26, 8)
        self.request("paper", dict(action="advance", key=key, until=self.days[25]))
        self.assertEqual(self.request(path)["monitor"]["alerts"], [])
        with patch("ashare_quant.paper_engine.replay", side_effect=ValueError("无法核对")):
            paper.advance(Path("snapshot"), key, until=self.days[26])
        monitor = self.request(path)["monitor"]
        self.assertEqual(monitor["error"], "无法核对")
        paper.toggle(key, True)
        paper.record_error(key, "无法推进")
        tracked, = self.request("research/overview")["accounts"]
        self.assertEqual((tracked["error"], tracked["comparison_error"]), ("无法推进", "无法核对"))
        self.assertEqual(tracked["candidate_id"], self.admitted["id"])
        paper.toggle(key, False)
        self.assertEqual({a["metric"] for a in monitor["alerts"]}, {"drawdown", "excess"})
        self.assertIsNone(monitor["observations"][0]["fees"])
        # Historical revision changes the independent replay, never the frozen ledger.
        before = paper.session(key)
        revise("sh600006", 24, 1)
        for _ in range(2):
            self.request("paper", dict(action="compare", key=key))
        self.assertEqual(paper.session(key), before)
        monitor = self.request(path)["monitor"]
        self.assertIsNone(monitor["error"])
        self.assertEqual(monitor["pending"], 4)
        dashboard = self.request("research/overview")
        self.assertEqual(dashboard["accounts"][0]["pending"], 4)
        self.assertIsNone(dashboard["accounts"][0]["comparison_error"])
        self.assertEqual({a["id"] for a in dashboard["reviews"]}, {a["id"] for a in monitor["alerts"]})
        self.assertTrue(all(a["replay"] for a in dashboard["reviews"]))
        self.assertEqual({a["category"] for a in monitor["alerts"]}, {"performance", "execution"})
        for alert in monitor["alerts"]:
            self.assertEqual((alert["start"], alert["day"]), (self.days[24], self.days[26]))
            self.assertGreaterEqual(abs(alert["value"]), abs(alert["threshold"]))
        alert = monitor["alerts"][0]
        review = dict(action="review", key=key, alert=alert["id"], conclusion="行情修订，继续观察")
        for invalid in (True, 0, -1, 2**63):
            error = self.request("paper", dict(review, key=invalid), 400)
            self.assertIn("请指定模拟账户", error["error"])
        self.request("paper", dict(review, key=key+1), 400)
        self.request("paper", dict(review, conclusion=" "), 400)
        self.request("paper", review)
        self.request("paper", review, 400)
        self.request("paper", dict(action="compare", key=key))
        monitor = self.request(path)["monitor"]
        self.assertEqual(monitor["pending"], 3)
        dashboard = self.request("research/overview")
        self.assertEqual(dashboard["accounts"][0]["pending"], 3)
        self.assertNotIn(alert["id"], [a["id"] for a in dashboard["reviews"]])
        self.assertEqual(monitor["alerts"][-1]["conclusion"], review["conclusion"])
        self.assertFalse(self.request("paper")["accounts"][0]["auto"])


class FrozenRiskTests(TrackingCase):
    template = dict(
        signal_risk=dict(kind="signal", name="持仓上限", config={
            "max_weight": {"enabled": True, "limit": .25, "mode": "cash"}}),
        account_risk=dict(kind="account", name="止损", config={
            "stop_loss": {"enabled": True, "threshold": .1}, "cooldown_days": 3}),
    )

    def test_changed_live_formula_and_both_risk_snapshots(self):
        key = self.request(self.url, self.body, 201)["id"]
        original = paper.detail(key)["bindings"][0]["spec"]
        self.assertEqual(original["signal_risk"]["config"]["max_weight"]["limit"], .25)
        self.assertEqual(original["account_risk"]["config"]["stop_loss"]["threshold"], .1)
        self.assertEqual(self.request("paper")["accounts"][0]["account_risk"], original["account_risk"])
        self.request("paper", dict(action="risk", key=key, account_risk=None), 400)
        # The new live factor ranks the cheapest stocks first, unlike the frozen mean.
        updated = lab.update_factor(self.admitted["factor_id"], dict(
            MEAN_SPEC, title="低价优先", direction="low", tree=dict(kind="field", name="$close")))
        self.assertNotEqual(updated["expression"], self.admitted["expression"])
        choice, = self.request("paper")["tracks"]
        self.assertEqual(choice["definitions"], original["definitions"])
        data = Path("snapshot")
        paper.advance(data, key, until=self.days[27])
        targets = paper.session(key, self.days[26])["signal"]["targets"]
        self.assertEqual({t["instrument"] for t in targets}, {"SH600005", "SH600006"})
        self.assertEqual([t["target_weight"] for t in targets], [.25, .25])
        # Trigger a real stop loss and verify that replay applies the same rule.
        file = data / "features/sh600006/close.day.bin"
        prices = np.fromfile(file, dtype="<f4")
        prices[28 + 1] = 8
        prices.tofile(file)
        paper.advance(data, key, until=self.days[29])
        events = paper.session(key, self.days[28])["book"]["risk_events"]
        self.assertTrue(any(ev["rule"] == "stop_loss" for ev in events))
        self.assertEqual(paper.detail(key)["bindings"][0]["spec"], original)
        result = paper.compare(data, key)
        self.assertIsNone(result["first_difference"])
        self.assertTrue(all(p["execution_gap"] == p["fee_gap"] == 0 for p in result["points"]))


class WindowTests(unittest.TestCase):
    def test_exact_thresholds_expire_from_the_window_but_alerts_remain(self):
        from ashare_quant import monitoring

        rules = dict(window=2, excess=.1, drawdown=.1, execution=200, fees=2)
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        with paper.database() as db:
            db.execute("""INSERT INTO accounts(id,name,initial,benchmark,start,opened_on,created,auto)
                          VALUES (1,'test',100,'SH000300','01','01','01',0)""")
            db.execute("""INSERT INTO bindings(id,account_id,track_id,track_name,track_start,case_key,spec,day,created)
                          VALUES (1,1,1,'track','01','candidate','{}','01','01')""")
            db.execute("""INSERT INTO monitors(account_id,track_id,candidate_id,job,start,rules)
                          VALUES (1,1,1,'screen','01',?)""", (paper._json(rules),))
            for i, equity in enumerate([100, 90, 90, 90]):
                db.execute("""INSERT INTO sessions(account_id,day,seq,snapshot,created,binding_id,equity,cash,
                              benchmark_nav,turnover,fee,book) VALUES (1,?,?,'s','',1,?,0,1,0,0,'{}')""",
                           (str(i+1), i, equity))
                if i:
                    monitoring.observe(db, 1, rules)
            # Both execution thresholds are met on day one, before the window is full.
            points = [dict(day=str(i+2), gap=0, execution_gap=amount, fee_gap=fee)
                      for i, (amount, fee) in enumerate([(200, 2), (0, 0), (100, -1)])]
            monitoring.reconcile(db, 1, dict(snapshot="s", points=points))
            report = monitoring.report(db, 1, full=True)
            self.assertEqual(report["pending"], 4)
            self.assertEqual({r["day"] for r in report["alerts"]}, {"3"})
            # Opposite-signed daily fee differences must not cancel in a window.
            for point, fee in zip(points, [1, -1, 0], strict=True):
                point["fee_gap"] = fee
            monitoring.reconcile(db, 1, dict(snapshot="revised", points=points))
            report = monitoring.report(db, 1, full=True)
            self.assertEqual(report["observations"][1]["fees"], 2)
            last = report["observations"][0]
            self.assertEqual((last["excess"], last["drawdown"], last["execution"], last["fees"]), (0, 0, 100, 1))
