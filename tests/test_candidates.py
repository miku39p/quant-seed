"""Candidate management lifecycle, screening traceability, duplicate detection and manual admission."""

import asyncio
import io
import json
import tempfile
import threading
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from unittest import mock

from ashare_quant import trials
from ashare_quant.cli import parse_args
from ashare_quant.research import lab
from ashare_quant.web import candidates, jobs, screening
from ashare_quant.web.app import create_app
from test_factor_lab import LOOKBACK, MEAN_CLOSE, call
from test_web import http
from test_screening import fixture


MEAN_SPEC = {
    "title": "三日均线候选",
    "description": "测试未入库候选直接参与筛选与入库",
    "direction": "high",
    "tree": {
        "kind": "call",
        "op": "Mean",
        "args": [
            {"kind": "field", "name": "$close"},
            {"kind": "number", "value": 3},
        ],
    },
    "parameters": {},
}

MEAN_IDEA = {
    "model": "demo-model",
    "demo": True,
    "source": "demo",
    "goal": "寻找稳定上涨趋势",
    "reason": "短期均线在上涨趋势中持续抬升",
    "failure": "震荡行情可能反复止损",
    "generated": True,
}

MOMENTUM_SPEC = {
    "title": "短期涨幅候选",
    "description": "用于测试淘汰与人工破格入库门槛",
    "direction": "low",
    "tree": {
        "kind": "call",
        "op": "Sub",
        "args": [
            {"kind": "call", "op": "Div", "args": [
                {"kind": "field", "name": "$close"},
                {"kind": "call", "op": "Ref", "args": [
                    {"kind": "field", "name": "$close"},
                    {"kind": "number", "value": 2},
                ]},
            ]},
            {"kind": "number", "value": 1},
        ],
    },
    "parameters": {},
}


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        jobs.initialize()
        self.days, self.source = fixture()
        self.app = create_app(parse_args(["serve", "--data", "snapshot"]))

    def req(self, method, path, body=None, expected=200):
        status, data = asyncio.run(call(self.app, method, "/api/" + path, body))
        self.assertEqual(status, expected, data)
        return data

    def run_job(self, job_id):
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
        jobs.worker(job_id)
        jobs.finish(job_id, "退出")
        return self.req("GET", "factor/screens/" + job_id)

    def screen_body(self, *items):
        return dict(name="复测", source=self.source, items=list(items),
                    periods=[dict(start=self.days[8], end=self.days[24])], rules=dict(horizon=2))

    def test_admit_uses_confirmed_passing_parameters(self):
        spec = dict(MEAN_CLOSE, parameters={"lookback": dict(LOOKBACK, default=60)})
        cand = candidates.create(dict(spec=spec, idea=MEAN_IDEA))
        jobs_by_window = {}
        for window in (4, 5):
            body = self.screen_body(dict(key=cand["key"], params={"lookback": window}))
            job = self.req("POST", "factor/screens", body, 202)["id"]
            self.assertEqual(self.run_job(job)["passed"], 1)
            jobs_by_window[window] = job
        path = f"factor/candidates/{cand['id']}"
        detail = self.req("GET", path)
        self.assertEqual([v["params"]["lookback"] for v in detail["passed_variants"]], [5, 4])
        self.req("POST", path + "/admit", {"screen_job": "missing"}, 400)
        self.assertEqual(lab.list_factors(), [])
        admitted = self.req("POST", path + "/admit", {"screen_job": jobs_by_window[4]})
        self.assertEqual(admitted["lifecycle"], "admitted")
        self.assertEqual(admitted["screen_count"], 2)
        self.assertEqual(admitted["expression"], "Mean($close, 4)")
        factor = lab.find_factor(admitted["factor_key"])
        self.assertEqual(factor["parameters"]["lookback"]["default"], 4)
        self.assertEqual(factor["expression"], admitted["expression"])
        self.assertEqual(factor["warmup"], admitted["warmup"])
        again = self.screen_body(dict(key=admitted["factor_key"]))
        self.assertEqual(self.req("POST", "factor/screens/check", again)["exact_count"], 1)
        aliases = self.screen_body(dict(key=admitted["factor_key"]), dict(key=cand["key"], params={"lookback": 5}))
        self.req("POST", "factor/screens/check", aliases, 400)
        lab.delete_factor(admitted["factor_id"])
        latest = self.req("POST", path + "/admit", {})
        self.assertEqual(latest["expression"], "Mean($close, 5)")

    def test_legacy_screen_preserves_peers_and_parameters(self):
        cand = candidates.create(dict(spec=MEAN_CLOSE, idea=MEAN_IDEA))
        body = self.screen_body(dict(key=cand["key"], params={"lookback": 4}), dict(key="momentum", params={"lookback": 3}))
        job = self.req("POST", "factor/screens", body, 202)["id"]
        result = self.run_job(job)
        self.assertEqual(result["items"][0]["status"], "passed")
        with jobs.database() as db:
            payload = json.loads(db.execute("SELECT payload FROM jobs WHERE id=?", (job,)).fetchone()[0])
            for item in payload["screen"]["items"]:
                item["fingerprint"] = item.pop("solo_fingerprint")
                item.pop("rank_key", None)
            db.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps(payload), job))
            # Older results may only have the scored expression and parameters in the plan.
            minimal = [dict(key=i["key"], status=i["status"]) for i in result["items"]]
            db.execute("UPDATE screens SET result=? WHERE job=?", (json.dumps(minimal), job))
        self.assertEqual(self.req("POST", "factor/screens/check", body)["exact_count"], 2)
        alone = self.screen_body(body["items"][0])
        self.assertEqual(self.req("POST", "factor/screens/check", alone)["exact_count"], 0)
        self.assertEqual(candidates.admit(cand["id"], {"screen_job": job})["expression"], "Mean($close, 4)")

    def test_candidate_window_checked_again_when_screening(self):
        spec = dict(MEAN_CLOSE, tree=dict(MEAN_CLOSE["tree"], op="Std"))
        cand = candidates.create(dict(spec=spec, idea=MEAN_IDEA))
        body = self.screen_body(dict(key=cand["key"], params={"lookback": 1}))
        self.req("POST", "factor/screens", body, 400)

    def test_correlation_rejection_is_specific_to_peer_set(self):
        a = candidates.create(dict(spec=MEAN_SPEC, idea=MEAN_IDEA))
        b = candidates.create(dict(spec=dict(MEAN_SPEC, tree=dict(kind="field", name="$close")), idea=MEAN_IDEA))
        both = self.screen_body(dict(key=a["key"]), dict(key=b["key"]))
        job = self.req("POST", "factor/screens", both, 202)["id"]
        result = self.run_job(job)
        self.assertIn("相关性", result["items"][1]["reason"])
        reversed_body = dict(both, items=both["items"][::-1])
        self.assertEqual(self.req("POST", "factor/screens/check", reversed_body)["exact_count"], 2)
        alone = self.screen_body(dict(key=b["key"]))
        check = self.req("POST", "factor/screens/check", alone)
        self.assertEqual((check["exact_count"], check["overlap_count"]), (0, 1))
        retry = self.req("POST", "factor/screens", dict(alone, skip_duplicates=True), 202)["id"]
        self.assertEqual(self.run_job(retry)["passed"], 1)
        self.assertEqual(candidates.detail(b["id"])["repeat_count"], 0)

    def test_admitted_candidate_cannot_be_deleted_during_rescreen(self):
        cand = candidates.create(dict(spec=MEAN_SPEC, idea=MEAN_IDEA))
        admitted = candidates.admit(cand["id"], {"force": True})
        body = self.screen_body(dict(key=admitted["factor_key"]))
        job = self.req("POST", "factor/screens", body, 202)["id"]
        path = f"factor/candidates/{cand['id']}"
        for status in ("queued", "running", "cancelling"):
            with jobs.database() as db:
                db.execute("UPDATE jobs SET status=? WHERE id=?", (status, job))
            self.req("DELETE", path, expected=409)
            self.assertTrue(self.req("GET", path)["active_job"])
        jobs.finish(job, "退出")
        self.req("DELETE", path)
        self.assertIsNotNone(lab.find_factor(admitted["factor_key"]))

    def test_skip_duplicates_replay_precedes_history_lookup(self):
        def submit(body, token, expected):
            status, raw = asyncio.run(http(self.app, "/api/factor/screens", body,
                                           extra={"idempotency-key": token}))
            self.assertEqual(status, expected, raw)
            return json.loads(raw).get("id")

        body = dict(self.screen_body({"key": "momentum", "params": {"lookback": 3}}), skip_duplicates=True)
        job = submit(body, "same_token", 202)
        self.assertEqual(submit(body, "same_token", 202), job)
        self.run_job(job)
        self.assertEqual(submit(body, "same_token", 202), job)
        submit(dict(body, name="不同研究"), "same_token", 409)
        submit(dict(body, skip_duplicates=False), "same_token", 409)
        submit(body, "fresh_token", 400)

    def test_legacy_request_migration_keeps_existing_tokens(self):
        with jobs.database() as db:
            db.execute("ALTER TABLE requests RENAME TO new_requests")
            db.execute("CREATE TABLE requests (token TEXT PRIMARY KEY, job TEXT NOT NULL)")
            db.execute("INSERT INTO requests VALUES('legacy_token', 'old_job')")
        jobs.initialize()
        jobs.initialize()
        with jobs.database() as db:
            self.assertEqual(tuple(db.execute("SELECT job,screen_hash FROM requests").fetchone()), ("old_job", None))

    def test_crud_dedup_isolation_and_batch_create(self):
        self.assertTrue(self.req("GET", "options")["candidates"])
        self.assertEqual(self.req("GET", "factor/candidates"), [])

        created = self.req("POST", "factor/candidates", {"spec": MEAN_SPEC, "idea": MEAN_IDEA}, 201)
        self.assertEqual(created["key"], "candidate_1")
        self.assertEqual(created["lifecycle"], "pending")
        self.assertFalse(created["duplicate"])
        self.assertEqual(created["screen_count"], 0)

        # Duplicate creation by canonical expression is idempotent.
        again = self.req("POST", "factor/candidates", {"spec": dict(MEAN_SPEC, title="别名"), "idea": MEAN_IDEA}, 201)
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["id"], created["id"])

        # Batch creation handles mixed new + existing items.
        batch = self.req("POST", "factor/candidates", {
            "items": [
                {"spec": MEAN_SPEC, "idea": MEAN_IDEA},
                {"spec": MOMENTUM_SPEC, "idea": MEAN_IDEA},
            ]
        }, 201)
        self.assertEqual(len(batch["items"]), 2)
        self.assertTrue(batch["items"][0]["duplicate"])
        self.assertFalse(batch["items"][1]["duplicate"])
        self.assertEqual(batch["items"][1]["key"], "candidate_2")

        # Un-admitted candidates stay completely isolated from public model catalog and custom-factors.db.
        self.assertEqual(lab.list_factors(), [])
        opts = self.req("GET", "options")
        self.assertNotIn("candidate_1", opts["models"])
        self.assertNotIn("candidate_1", self.req("GET", "models")["models"])
        bad_backtest = {
            "name": "未入库拦截",
            "cash": 60000,
            "start": self.days[8],
            "end": self.days[15],
            "trading": opts["trading"],
            "config": {"version": 1, "cases": {"c1": {
                "portfolio": {"universe": "csi300", "exposure": 1, "interval": 5},
                "strategies": [{"name": "candidate_1", "count": 2, "weight": 1, "params": {}}],
            }}},
        }
        self.req("POST", "jobs", bad_backtest, 400)

        # Edit title/note and filter listing.
        updated = self.req("PATCH", f"factor/candidates/{created['id']}", {"title": "均线候选新名", "note": "待验证"}, 200)
        self.assertEqual(updated["title"], "均线候选新名")
        self.assertEqual(updated["note"], "待验证")
        from urllib.parse import quote
        self.assertEqual(len(self.req("GET", f"factor/candidates?status=pending&q={quote('均线候选新名')}")), 1)
        self.assertEqual(len(self.req("GET", "factor/candidates?status=passed")), 0)

        # Cannot create candidate if identical expression is already in factor/lab.
        lab.create_factor(MEAN_SPEC)
        self.req("POST", "factor/candidates", {"spec": dict(MEAN_SPEC, tree={
            "kind": "call", "op": "Mean", "args": [{"kind": "field", "name": "$close"}, {"kind": "number", "value": 3}]
        }), "idea": MEAN_IDEA}, 201)  # existing candidate returns idempotent duplicate
        self.req("DELETE", f"factor/candidates/{created['id']}")
        self.req("POST", "factor/candidates", {"spec": MEAN_SPEC, "idea": MEAN_IDEA}, 400)

    def test_screen_trace_duplicate_recognition_and_admission_gate(self):
        c1 = self.req("POST", "factor/candidates", {"spec": MEAN_SPEC, "idea": MEAN_IDEA}, 201)
        c2 = self.req("POST", "factor/candidates", {"spec": MOMENTUM_SPEC, "idea": MEAN_IDEA}, 201)
        screen_body = {
            "name": "候选筛选1",
            "source": self.source,
            "items": [{"key": c1["key"]}, {"key": c2["key"]}],
            "periods": [{"start": self.days[8], "end": self.days[24]}, {"start": self.days[25], "end": self.days[42]}],
            "rules": {"horizon": 2, "holdout": True, "neighbors": True},
        }

        # Pre-check before any run shows no duplicates.
        preview = self.req("POST", "factor/screens/check", screen_body)
        self.assertEqual((preview["exact_count"], preview["overlap_count"]), (0, 0))

        # Submit job; delete must be blocked while queued/running.
        job1 = self.req("POST", "factor/screens", screen_body, 202)["id"]
        self.req("DELETE", f"factor/candidates/{c1['id']}", expected=409)
        self.assertEqual(self.req("GET", f"factor/candidates/{c1['id']}")["lifecycle"], "running")

        # Run screening without admitting into custom-factors.db.
        detail1 = self.run_job(job1)
        self.assertEqual(detail1["status"], "success")
        self.assertEqual(lab.list_factors(), [])

        by_key = {item["key"]: item for item in detail1["items"]}
        self.assertEqual(by_key[c1["key"]]["status"], "passed")
        self.assertEqual(by_key[c1["key"]]["candidate_state"]["lifecycle"], "passed")
        self.assertEqual(by_key[c1["key"]]["idea"]["source"], "demo")
        self.assertEqual(by_key[c2["key"]]["status"], "rejected")
        self.assertEqual(by_key[c2["key"]]["candidate_state"]["lifecycle"], "rejected")

        # Traceability returns complete step-by-step outcomes.
        trace1 = self.req("GET", f"factor/candidates/{c1['id']}")
        self.assertEqual(trace1["lifecycle"], "passed")
        self.assertEqual(trace1["screen_count"], 1)
        self.assertEqual(trace1["repeat_count"], 0)
        run1 = trace1["runs"][0]
        self.assertEqual(run1["job"], job1)
        self.assertEqual(len(run1["tests"]), 1)
        self.assertEqual(len(run1["returns"]), 1)
        self.assertIsNotNone(run1["stress_loss"])
        self.assertIsNotNone(run1["neighbors"])
        self.assertIsNotNone(run1["validation"])
        self.assertFalse(run1["removed"])
        self.assertGreater(run1["validation"]["excess_return"], 0)

        # Exact duplicate detection on same plan.
        dup_check = self.req("POST", "factor/screens/check", screen_body)
        self.assertEqual((dup_check["exact_count"], dup_check["overlap_count"]), (2, 0))
        self.assertEqual(dup_check["items"][0]["duplicate"]["job"], job1)
        self.assertGreater(dup_check["items"][0]["trial_overlaps"], 0)

        # skip_duplicates when all items are exact duplicates is rejected.
        self.req("POST", "factor/screens", dict(screen_body, skip_duplicates=True), 400)

        # Overlap detection with different end date / horizon.
        overlap_body = dict(
            screen_body,
            name="重叠复测",
            periods=[{"start": self.days[8], "end": self.days[25]}, {"start": self.days[26], "end": self.days[42]}],
        )
        overlap_check = self.req("POST", "factor/screens/check", overlap_body)
        self.assertEqual((overlap_check["exact_count"], overlap_check["overlap_count"]), (0, 2))
        self.assertEqual(overlap_check["items"][0]["duplicate"]["kind"], "overlap")

        # Admission gate: rejected candidate blocked unless force=True.
        self.req("POST", f"factor/candidates/{c2['id']}/admit", {}, 400)
        forced = self.req("POST", f"factor/candidates/{c2['id']}/admit", {"force": True, "note": "人工保留"}, 200)
        self.assertEqual(forced["lifecycle"], "admitted")
        self.assertEqual(forced["note"], "人工保留")
        self.assertTrue(forced["factor_key"].startswith("custom_"))

        # Passed candidate admits cleanly without force; double-admit returns 409.
        admitted = self.req("POST", f"factor/candidates/{c1['id']}/admit", {"title": "正式三日均线"}, 200)
        self.assertEqual(admitted["lifecycle"], "admitted")
        self.assertEqual(admitted["title"], "正式三日均线")
        self.assertIn(admitted["factor_key"], self.req("GET", "options")["models"])
        self.req("POST", f"factor/candidates/{c1['id']}/admit", {}, 409)

        # Same-batch duplicate of candidate_1 and its admitted custom_X is rejected.
        self.req("POST", "factor/screens", dict(
            screen_body,
            items=[{"key": c1["key"]}, {"key": admitted["factor_key"]}],
        ), 400)

        # Re-screening via admitted custom_X still recognizes exact duplicate from candidate_1 and traces back.
        admitted_check = self.req("POST", "factor/screens/check", dict(
            screen_body,
            items=[{"key": admitted["factor_key"]}, {"key": forced["factor_key"]}],
        ))
        self.assertEqual(admitted_check["exact_count"], 2)
        self.assertEqual(admitted_check["items"][0]["duplicate"]["job"], job1)

        # A different peer changes correlation screening, so keep both items.
        mixed = dict(
            screen_body,
            name="跳过重复",
            skip_duplicates=True,
            items=[{"key": admitted["factor_key"]}, {"key": "momentum", "params": {"lookback": 3}}],
        )
        job2 = self.req("POST", "factor/screens", mixed, 202)["id"]
        detail2 = self.run_job(job2)
        self.assertEqual([i["key"] for i in detail2["plan"]["items"]], [admitted["factor_key"], "momentum"])

        # Re-running the admitted custom factor directly with overlap links back to candidate_1.
        job3 = self.req("POST", "factor/screens", dict(
            overlap_body,
            items=[{"key": admitted["factor_key"]}],
        ), 202)["id"]
        detail3 = self.run_job(job3)
        self.assertEqual(detail3["items"][0]["candidate_id"], c1["id"])
        self.assertEqual(detail3["items"][0]["duplicate"]["kind"], "overlap")
        trace_after = self.req("GET", f"factor/candidates/{c1['id']}")
        self.assertEqual(trace_after["screen_count"], 3)
        self.assertEqual(trace_after["repeat_count"], 0)

        # Deleting the candidate record keeps the admitted formal factor intact.
        self.req("DELETE", f"factor/candidates/{c1['id']}")
        self.assertIn(admitted["factor_key"], self.req("GET", "options")["models"])

        # Delete confirmation of c2 works too, verifying list shrinks to 0.
        self.req("DELETE", f"factor/candidates/{c2['id']}")
        self.assertEqual(self.req("GET", "factor/candidates"), [])

    def test_signal_tracks_isolation_and_cancelled_and_repeat_lifecycle(self):
        c1 = self.req("POST", "factor/candidates", {"spec": MEAN_SPEC, "idea": MEAN_IDEA}, 201)
        c2 = self.req("POST", "factor/candidates", {"spec": MOMENTUM_SPEC, "idea": MEAN_IDEA}, 201)
        screen_body = {
            "name": "隔离与取消",
            "source": self.source,
            "items": [{"key": c1["key"]}, {"key": c2["key"]}],
            "periods": [{"start": self.days[8], "end": self.days[24]}, {"start": self.days[25], "end": self.days[42]}],
            "rules": {"horizon": 2, "holdout": True, "neighbors": True},
        }

        # Cancelling a queued job on a brand-new candidate keeps lifecycle=pending and repeat_count=0.
        queued_job = self.req("POST", "factor/screens", screen_body, 202)["id"]
        jobs.cancel(queued_job)
        after_cancel = self.req("GET", f"factor/candidates/{c1['id']}")
        self.assertEqual(after_cancel["lifecycle"], "pending")
        self.assertEqual(after_cancel["repeat_count"], 0)
        self.assertEqual(after_cancel["runs"][0]["status"], "interrupted")

        # Run to completion: un-admitted candidate batch runs must never leak into 每日选股.
        job1 = self.req("POST", "factor/screens", screen_body, 202)["id"]
        detail1 = self.run_job(job1)
        by_key = {i["key"]: i for i in detail1["items"]}
        self.assertEqual(by_key[c1["key"]]["status"], "passed")
        self.assertEqual(by_key[c2["key"]]["status"], "rejected")

        sources = self.req("GET", "signals/records")["sources"]
        for src in sources:
            for s in src["spec"]["strategies"]:
                self.assertFalse(s["name"].startswith("candidate_"), f"leaked {s['name']} in {sources}")
        self.req("POST", "signals/records", {
            "action": "create", "run_id": by_key[c1["key"]]["run"], "case_key": "g1", "start": self.days[25],
        }, 400)

        # A candidate rejected before backtest has no trials rows at all (holdout leak guard: see dedicated test).
        holdout_only = {
            "name": "仅验证段",
            "source": self.source,
            "items": [{"key": c2["key"]}],
            "periods": [{"start": self.days[25], "end": self.days[42]}],
            "rules": {"horizon": 2, "holdout": False, "neighbors": False},
        }
        check_holdout = self.req("POST", "factor/screens/check", holdout_only)
        self.assertEqual(check_holdout["items"][0]["trial_overlaps"], 0)

        # Cancelling a queued job on a rejected candidate keeps lifecycle=rejected (not failed).
        rej_cancel_job = self.req("POST", "factor/screens", holdout_only, 202)["id"]
        jobs.cancel(rej_cancel_job)
        c2_after = self.req("GET", f"factor/candidates/{c2['id']}")
        self.assertEqual(c2_after["lifecycle"], "rejected")
        self.assertEqual(c2_after["repeat_count"], 0)

        # Running the exact same screening plan again increments repeat_count to 1.
        job_repeat = self.req("POST", "factor/screens", screen_body, 202)["id"]
        self.run_job(job_repeat)
        c1_repeat = self.req("GET", f"factor/candidates/{c1['id']}")
        self.assertEqual(c1_repeat["screen_count"], 3)
        self.assertEqual(c1_repeat["repeat_count"], 1)

    def test_failed_item_not_duplicate_atomic_batch_and_admitted_factor_mutation(self):
        # Atomic batch creation: valid item must not commit when a later item fails validation.
        self.req("POST", "factor/candidates", {
            "items": [
                {"spec": MEAN_SPEC, "idea": MEAN_IDEA},
                {"spec": dict(MOMENTUM_SPEC, title=""), "idea": MEAN_IDEA},
            ]
        }, 400)
        self.assertEqual(self.req("GET", "factor/candidates"), [])

        # Multi-item screen where momentum(lookback=30) fails while MEAN candidate passes -> job succeeds,
        # a retry must keep the successful peer for correlation if momentum becomes usable.
        c1 = self.req("POST", "factor/candidates", {"spec": MEAN_SPEC, "idea": MEAN_IDEA}, 201)
        mixed_body = {
            "name": "部分失败",
            "source": self.source,
            "items": [{"key": c1["key"]}, {"key": "momentum", "params": {"lookback": 30}}],
            "periods": [{"start": self.days[8], "end": self.days[24]}],
            "rules": {"horizon": 2, "holdout": False, "neighbors": False},
        }
        job_mixed = self.req("POST", "factor/screens", mixed_body, 202)["id"]
        detail_mixed = self.run_job(job_mixed)
        self.assertEqual(detail_mixed["status"], "success")
        self.assertEqual(detail_mixed["failed"], 1)
        recheck = self.req("POST", "factor/screens/check", mixed_body)
        by_k = {i["key"]: i for i in recheck["items"]}
        self.assertEqual(by_k[c1["key"]]["duplicate"]["kind"], "overlap")
        self.assertIsNone(by_k["momentum"]["duplicate"])
        job_retry = self.req("POST", "factor/screens", dict(mixed_body, skip_duplicates=True), 202)["id"]
        detail_retry = self.req("GET", "factor/screens/" + job_retry)
        self.assertEqual([i["key"] for i in detail_retry["plan"]["items"]], [c1["key"], "momentum"])
        jobs.cancel(job_retry)

        # Editing an admitted custom factor's formula reverts candidate from admitted to passed
        # and isolates subsequent screens of the mutated formula.
        admitted = self.req("POST", f"factor/candidates/{c1['id']}/admit", {}, 200)
        fid = admitted["factor_id"]
        fkey = admitted["factor_key"]
        mutated_spec = dict(MEAN_SPEC, title="已修改均线", tree={
            "kind": "call", "op": "Mean", "args": [{"kind": "field", "name": "$close"}, {"kind": "number", "value": 5}]
        })
        self.req("PUT", f"factor/lab/{fid}", mutated_spec, 200)
        after_edit = self.req("GET", f"factor/candidates/{c1['id']}")
        self.assertEqual(after_edit["lifecycle"], "passed")
        self.assertFalse(after_edit["factor_exists"])
        self.assertIsNone(after_edit["factor_key"])
        job_mut = self.req("POST", "factor/screens", {
            "name": "修改后筛选",
            "source": self.source,
            "items": [{"key": fkey}],
            "periods": [{"start": self.days[8], "end": self.days[24]}],
            "rules": {"horizon": 2, "holdout": False, "neighbors": False},
        }, 202)["id"]
        detail_mut = self.run_job(job_mut)
        self.assertNotIn("candidate_id", detail_mut["items"][0])
        trace = self.req("GET", f"factor/candidates/{c1['id']}")
        self.assertEqual([r["job"] for r in trace["runs"]], [job_retry, job_mixed])

        # Reverting the custom factor back to its original expression restores admitted state
        # without attaching the mutated formula's screen run to the candidate's trace.
        self.req("PUT", f"factor/lab/{fid}", MEAN_SPEC, 200)
        reverted = self.req("GET", f"factor/candidates/{c1['id']}")
        self.assertEqual(reverted["lifecycle"], "admitted")
        self.assertTrue(reverted["factor_exists"])
        self.assertEqual(reverted["screen_count"], 2)
        self.assertNotIn(job_mut, [r["job"] for r in reverted["runs"]])
        self.req("PUT", f"factor/lab/{fid}", mutated_spec, 200)

        # Re-admit then delete from factor/lab -> candidate reverts to passed again.
        readmitted = self.req("POST", f"factor/candidates/{c1['id']}/admit", {}, 200)
        self.assertEqual(readmitted["lifecycle"], "admitted")
        self.assertNotEqual(readmitted["factor_id"], fid)
        self.req("DELETE", f"factor/lab/{readmitted['factor_id']}", expected=200)
        after_del = self.req("GET", f"factor/candidates/{c1['id']}")
        self.assertEqual(after_del["lifecycle"], "passed")
        self.assertFalse(after_del["factor_exists"])

    def test_unrevealed_holdout_validation_not_counted_as_trial_overlap(self):
        c1 = self.req("POST", "factor/candidates", {"spec": MEAN_SPEC, "idea": MEAN_IDEA}, 201)
        # drawdown=0 makes the in-sample gate fail after the backtest ran, so the holdout segment
        # is computed and stored in trials.db but never revealed.
        job = self.req("POST", "factor/screens", {
            "name": "样本内淘汰",
            "source": self.source,
            "items": [{"key": c1["key"]}],
            "periods": [{"start": self.days[8], "end": self.days[24]}, {"start": self.days[25], "end": self.days[42]}],
            "rules": {"horizon": 2, "holdout": True, "neighbors": False, "drawdown": 0},
        }, 202)["id"]
        item = self.run_job(job)["items"][0]
        self.assertEqual(item["status"], "rejected")
        self.assertEqual(item["reason"], "最大回撤超限")
        self.assertIsNone(item.get("validation"))
        run = item["run"]
        with trials.database() as db:
            hidden = db.execute(
                "SELECT variant FROM trials WHERE run=? AND role='validation' AND status='success'", (run,)
            ).fetchall()
            self.assertEqual(len(hidden), 1)
            self.assertIsNone(db.execute("SELECT 1 FROM validation WHERE run=?", (run,)).fetchone())

        holdout_only = {
            "name": "仅验证段",
            "source": self.source,
            "items": [{"key": c1["key"]}],
            "periods": [{"start": self.days[25], "end": self.days[42]}],
            "rules": {"horizon": 2, "holdout": False, "neighbors": False},
        }
        self.assertEqual(self.req("POST", "factor/screens/check", holdout_only)["items"][0]["trial_overlaps"], 0)

        # Once the holdout report is revealed, the validation segment counts as a prior trial.
        trials.validation(run, hidden[0]["variant"], "测试揭晓样本外")
        self.assertEqual(self.req("POST", "factor/screens/check", holdout_only)["items"][0]["trial_overlaps"], 1)

    def test_delete_cannot_interleave_with_screen_submission(self):
        c1 = self.req("POST", "factor/candidates", {"spec": MEAN_SPEC, "idea": MEAN_IDEA}, 201)
        body = {
            "name": "删除竞态",
            "source": self.source,
            "items": [{"key": c1["key"]}],
            "periods": [{"start": self.days[8], "end": self.days[24]}],
            "rules": {"horizon": 2, "holdout": False, "neighbors": False},
        }
        original = screening.prepare
        seen = {}

        def racing_prepare(payload, data):
            prepared = original(payload, data)

            def attempt():
                try:
                    candidates.delete(c1["id"])
                    seen["delete"] = "deleted"
                except jobs.Busy:
                    seen["delete"] = "busy"

            worker = threading.Thread(target=attempt)
            worker.start()
            worker.join(0.3)
            seen["blocked"] = worker.is_alive()
            seen["worker"] = worker
            return prepared

        with mock.patch.object(screening, "prepare", racing_prepare):
            job = self.req("POST", "factor/screens", body, 202)["id"]
        seen["worker"].join(5)
        self.assertFalse(seen["worker"].is_alive())
        self.assertTrue(seen["blocked"], "candidate delete ran between prepare() and jobs.submit()")
        self.assertEqual(seen["delete"], "busy")
        self.assertEqual(self.req("GET", f"factor/candidates/{c1['id']}")["lifecycle"], "running")
        jobs.cancel(job)
