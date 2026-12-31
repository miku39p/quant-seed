"""Tests for shared storage/validation helpers, layer boundaries, split facades, and Item 3 optimizations."""

import ast
import json
import tempfile
import unittest
from contextlib import chdir
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import qlib

from ashare_quant import (
    paper,
    paper_schedule,
    paper_store,
    qlib_ops,
    resources,
    risk,
    risk_engine,
    risk_store,
    run_store,
    runtime,
    signal_tracks,
    storage,
)
from ashare_quant.research import factor as factor_mod, lab, lab_catalog, lab_compiler, lab_store
from ashare_quant.web import candidates, factor_archive, jobs, regimes, research_overview
from ashare_quant.web import resources as web_resources, signal_tracks as web_signal_tracks
from tests.test_signals import make_snapshot


class SharedHelpersAndBoundariesTests(unittest.TestCase):
    def test_storage_json_utc_and_validators(self):
        encoded = storage.dump_json({"b": 1, "a": "中文"})
        self.assertEqual(encoded, '{"a":"中文","b":1}')
        with self.assertRaises(ValueError):
            storage.dump_json({"x": float("nan")})
        with self.assertRaises(ValueError):
            storage.dump_json({"x": float("inf")})

        stamp = storage.utc_now()
        self.assertTrue(stamp.endswith("+00:00"))
        parsed = datetime.fromisoformat(stamp)
        self.assertEqual(parsed.utcoffset(), timedelta(0))

        self.assertEqual(storage.clean_text("  测试  ", "名称", 1, 10), "测试")
        with self.assertRaises(ValueError):
            storage.clean_text("a\nb", "名称", 1, 10)
        self.assertEqual(storage.clean_text("a\r\nb\tc", "说明", 1, 20, multiline=True, normalize=True), "a\nb c")
        with self.assertRaises(ValueError):
            storage.clean_text("bad\x00text", "说明", 1, 20, multiline=True)

        self.assertEqual(storage.bounded_int(5, "周期", 1, 10), 5)
        for bad in (True, 0, 11, "5"):
            with self.assertRaises(ValueError):
                storage.bounded_int(bad, "周期", 1, 10)
        self.assertEqual(storage.sqlite_id(1), 1)
        for bad in (True, 0, -1, 2**63):
            with self.assertRaises(ValueError):
                storage.sqlite_id(bad)

    def test_explicit_utc_timestamps_across_stores(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            rule = regimes.create_rule({"name": "默认测试规则", "effective_date": "2025-01-02"})
            for field in ("created", "updated"):
                self.assertTrue(rule[field].endswith("+00:00"), rule[field])
                self.assertEqual(datetime.fromisoformat(rule[field]).utcoffset(), timedelta(0))

            archive_id = factor_archive.save_single({
                "snapshot": "2025-01-10",
                "universe": "csi300",
                "universe_title": "沪深 300",
                "start": "2025-01-02",
                "end": "2025-01-10",
                "actual_start": "2025-01-02",
                "actual_end": "2025-01-10",
                "horizons": [5],
                "groups": 5,
                "factor": {"key": "momentum", "title": "动量", "params": {"lookback": 5}},
                "coverage": {"factor_valid_ratio": 0.9},
                "results": {"5": {"evaluated_days": 5, "ic_mean": 0.05, "rank_ic_mean": 0.06, "icir": 1.1, "rank_icir": 1.2,
                                  "rank_ic_positive_ratio": 0.6, "long_short": {"mean_return": 0.01},
                                  "monotonicity": 0.8, "paired_valid_ratio": 0.9}},
            })
            saved = factor_archive.detail(archive_id)
            for field in ("created", "updated"):
                self.assertTrue(saved[field].endswith("+00:00"), saved[field])
                self.assertEqual(datetime.fromisoformat(saved[field]).utcoffset(), timedelta(0))

    def test_web_shims_and_facade_identity(self):
        self.assertIs(web_resources, resources)
        self.assertIs(web_signal_tracks, signal_tracks)
        self.assertIs(jobs.Busy, runtime.Busy)
        self.assertIs(jobs.engine_lock, runtime.engine_lock)
        self.assertIs(jobs.has_pending, runtime.has_pending_jobs)
        self.assertIs(jobs.reconcile, run_store.reconcile)
        self.assertIs(jobs.recover_trials, run_store.recover_trials)
        self.assertIs(risk.AccountRiskTracker, risk_engine.AccountRiskTracker)
        self.assertIs(risk.create_preset, risk_store.create_preset)
        self.assertIs(lab.compile_factor, lab_compiler.compile_factor)
        self.assertIs(lab.OPERATORS, lab_catalog.OPERATORS)
        self.assertIs(lab.create_factor, lab_store.create_factor)
        self.assertIs(paper.database, paper_store.database)
        self.assertIs(paper.preview_open, paper_schedule.preview_open)

    def test_core_modules_do_not_import_web_layer(self):
        root = Path(__file__).resolve().parents[1] / "src/ashare_quant"
        offenders = []
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            if rel.startswith("web/"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "ashare_quant.web" or alias.name.startswith("ashare_quant.web."):
                            offenders.append((rel, node.lineno, alias.name))
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    names = {a.name for a in node.names}
                    is_web = (
                        mod == "web"
                        or mod.startswith("web.")
                        or mod == "ashare_quant.web"
                        or mod.startswith("ashare_quant.web.")
                        or (node.level > 0 and mod == "" and "web" in names)
                    )
                    if is_web and not (rel == "cli.py" and mod == "web.app" and names == {"serve"}):
                        offenders.append((rel, node.lineno, f"{'.' * node.level}{mod}:{sorted(names)}"))
        self.assertEqual(offenders, [], f"Core modules should not import web layer: {offenders}")


class OptimizationTests(unittest.TestCase):
    def test_qlib_session_reuses_init_within_chunked_correlation_and_resets_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "snap"
            days = list(make_snapshot(root))
            items = [
                {"key": "momentum", "params": {"lookback": 3}},
                {"key": "reversal", "params": {"lookback": 2}},
            ]
            orig = qlib.init
            calls = []

            def spy(*args, **kwargs):
                calls.append(kwargs.get("provider_uri"))
                return orig(*args, **kwargs)

            with patch.object(qlib, "init", spy), patch.object(factor_mod, "BLOCK_CELLS", 12):
                factor_mod.evaluate_correlation(root, items=items, universe="csi300", start=days[4], end=days[-2])
                self.assertEqual(len(calls), 1)
                # Outside session(), initialize() runs fresh again (no stale cache across top-level calls).
                qlib_ops.initialize(provider_uri=str(root.resolve()))
                self.assertEqual(len(calls), 2)

            other = Path(tmp) / "snap_other"
            make_snapshot(other)
            calls.clear()
            with patch.object(qlib, "init", spy):
                with qlib_ops.session(provider_uri=str(root.resolve())):
                    self.assertEqual(len(calls), 1)
                    qlib_ops.initialize(provider_uri=str(root.resolve()))
                    self.assertEqual(len(calls), 1)
                    # Nested session for a different snapshot must force re-init on return to outer snapshot.
                    with qlib_ops.session(provider_uri=str(other.resolve())):
                        self.assertEqual(len(calls), 2)
                    qlib_ops.initialize(provider_uri=str(root.resolve()))
                    self.assertEqual(len(calls), 3)
                    # Direct initialize() with another provider inside an active session also invalidates reuse.
                    qlib_ops.initialize(provider_uri=str(other.resolve()))
                    self.assertEqual(len(calls), 4)
                    qlib_ops.initialize(provider_uri=str(root.resolve()))
                    self.assertEqual(len(calls), 5)

    def test_binary_search_calendar_helpers_match_edge_cases(self):
        days = [f"2025-01-{d:02d}" for d in range(1, 21)]
        schedule = days + [f"2025-01-{d:02d}" for d in range(21, 31)]
        self.assertEqual(paper_schedule._index_of(days, 123), -1)
        self.assertEqual(paper_schedule._index_of(days, None), -1)
        self.assertEqual(paper_schedule._index_of([], "2025-01-01"), -1)
        binding = {"track_start": days[4]}
        last = {"seq": 3, "day": days[7]}
        sched = paper_schedule._schedule(schedule, days, days[4], binding, 5, last, None)
        self.assertEqual(sched["next_signal"], days[9])
        self.assertEqual(sched["next_execution"], days[10])
        self.assertEqual(sched["until_signal"], 2)
        self.assertEqual(len(sched["upcoming"]), 5)
        self.assertEqual(sched["upcoming"][1]["signal"], days[14])

        # Benchmark curve rejects empty, non-contiguous, or missing dates.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "calendars").mkdir()
            (root / "calendars/day.txt").write_text("\n".join(days) + "\n", encoding="utf-8")
            fdir = root / "features/sh000300"
            fdir.mkdir(parents=True)
            np.r_[np.float32(0), np.linspace(100.0, 120.0, len(days), dtype="<f4")].tofile(fdir / "close.day.bin")
            nav = paper_schedule._benchmark_curve(root, "SH000300", days[5:10])
            self.assertEqual(len(nav), 5)
            self.assertAlmostEqual(nav[0], 1.0)
            with self.assertRaises(ValueError):
                paper_schedule._benchmark_curve(root, "SH000300", [])
            with self.assertRaises(ValueError):
                paper_schedule._benchmark_curve(root, "SH000300", [days[5], days[7]])
            with self.assertRaises(ValueError):
                paper_schedule._benchmark_curve(root, "SH000300", ["2024-12-31"])

    def test_overview_listing_matches_full_candidates_listing_across_lifecycles(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            jobs.initialize()
            idea = {"source": "rule", "model": "", "goal": "测试方向", "reason": "动量效应", "failure": "震荡市失效"}

            def make_spec(title, window):
                return {
                    "title": title,
                    "description": "",
                    "direction": "high",
                    "tree": {
                        "kind": "call",
                        "op": "Mean",
                        "args": [{"kind": "field", "name": "$close"}, {"kind": "number", "value": window}],
                    },
                    "parameters": {},
                }

            c_admitted = candidates.create({"spec": make_spec("已入库候选", 5), "idea": idea})
            c_running = candidates.create({"spec": make_spec("筛选中候选", 6), "idea": idea})
            c_passed = candidates.create({"spec": make_spec("通过候选", 7), "idea": idea})
            c_rejected = candidates.create({"spec": make_spec("拒绝候选", 8), "idea": idea})
            c_failed = candidates.create({"spec": make_spec("失败候选", 9), "idea": idea})
            candidates.create({"spec": make_spec("待筛候选", 10), "idea": idea})
            c_archived = candidates.create({"spec": make_spec("归档候选", 11), "idea": idea})

            live = lab.create_factor(make_spec("已入库候选", 5))
            with candidates.database() as db:
                db.execute("UPDATE candidates SET factor_id=?, factor_key=?, admitted_at=? WHERE id=?",
                           (live["id"], live["key"], storage.utc_now(), c_admitted["id"]))

            with jobs.database() as db:
                def add_screen(job_id, job_status, cand, item_status, *, archived=False):
                    plan = {
                        "snapshot": "2026-01-01",
                        "windows": [{"actual_start": "2025-01-02", "actual_end": "2025-06-30"}],
                        "rules": {"holdout": False},
                        "case": {"portfolio": {"universe": "csi300"}},
                        "items": [{"key": cand["key"], "candidate_id": cand["id"], "expression": cand["expression"], "params": {}}],
                    }
                    res = [] if job_status == "running" else [{
                        "key": cand["key"], "candidate_id": cand["id"],
                        "expression": cand["expression"], "status": item_status, "params": {},
                    }]
                    db.execute("INSERT INTO jobs(id,created,payload,label,status,stage,progress) VALUES(?,?,?,?,?,?,?)",
                               (job_id, 1700000000, json.dumps({"screen": plan}), job_id, job_status, "完成", 100))
                    db.execute("INSERT INTO screens(job,result,done) VALUES(?,?,?)",
                               (job_id, json.dumps(res), 0 if job_status == "running" else 1))
                    if archived:
                        db.execute("INSERT INTO daily_runs(job,fingerprint,snapshot,attempt,reviewed,archived) VALUES(?,?,?,?,?,?)",
                                   (job_id, f"fp_{job_id}", "2026-01-01", 1, 1700000100, 1))

                add_screen("job_run", "running", c_running, "running")
                add_screen("job_pass", "success", c_passed, "passed")
                add_screen("job_rej", "success", c_rejected, "rejected")
                add_screen("job_fail", "success", c_failed, "failed")
                add_screen("job_arch", "success", c_archived, "rejected", archived=True)

            expected = [
                {
                    "id": c["id"], "title": c["title"], "source": c["source"],
                    "created": c["created"], "lifecycle": c["lifecycle"],
                    "screen_count": c["screen_count"],
                    "job": c["latest_screen"]["job"] if c["latest_screen"] else None,
                }
                for c in candidates.listing()
            ]
            actual = research_overview.overview()["candidates"]
            self.assertEqual(actual, expected)
            by_title = {row["title"]: row["lifecycle"] for row in actual}
            self.assertEqual(by_title, {
                "已入库候选": "admitted",
                "筛选中候选": "running",
                "通过候选": "passed",
                "拒绝候选": "rejected",
                "失败候选": "failed",
                "待筛候选": "pending",
            })
            self.assertNotIn("归档候选", by_title)

    def test_batched_score_matrices_matches_single_and_reduces_feature_loads(self):
        import numpy as np
        from qlib.data import D

        from ashare_quant.quality import calendar, membership
        from ashare_quant.research import factor as factor_mod

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "snap"
            make_snapshot(root)
            days = calendar(root)
            spans = membership(root, "csi300", days)
            codes = sorted(spans)
            items = [
                {"key": "momentum", "params": {"lookback": 2}},
                {"key": "reversal", "params": {"lookback": 2}},
                {"key": "ma_deviation", "params": {"lookback": 3}},
            ]
            # Compare the shared panel with independent per-factor reads.
            with qlib_ops.session(provider_uri=str(root.resolve())):
                scorers = [factor_mod._prepare_scorer(days, 4, item) for item in items]
                batched = list(factor_mod._block_scores(days, codes, spans, 4, len(days), scorers))
            for item, (b_mat, b_meta) in zip(items, batched, strict=True):
                s_mat, s_meta = factor_mod._score_matrix(
                    root, days, codes, spans, 4, len(days), item["key"], item["params"]
                )
                np.testing.assert_array_equal(b_mat, s_mat)
                self.assertEqual(b_meta, s_meta)

            # evaluate_correlation batches D.features once per chunk instead of N times per chunk.
            feature_calls = 0
            orig_features = D.features

            def counting_features(*args, **kwargs):
                nonlocal feature_calls
                feature_calls += 1
                return orig_features(*args, **kwargs)

            block_size = max(1, len(codes) * 2)  # 2 days per chunk across days[4..end]
            with patch.object(factor_mod, "BLOCK_CELLS", block_size):
                expected_chunks = len(list(factor_mod._blocks(spans, codes, 4, len(days))))
            with patch.object(D, "features", counting_features), patch.object(factor_mod, "BLOCK_CELLS", block_size):
                result = factor_mod.evaluate_correlation(
                    root, items=items, universe="csi300", start=days[4], end=days[-1]
                )
            self.assertGreaterEqual(expected_chunks, 2)
            self.assertEqual(len(result["items"]), 3)
            self.assertEqual(feature_calls, expected_chunks)

    def test_candidates_and_screening_split_reexports(self):
        from ashare_quant.web import candidates_lifecycle, screening, screening_plan

        self.assertIs(candidates._hydrate, candidates_lifecycle._hydrate)
        self.assertIs(candidates._index_screens, candidates_lifecycle._index_screens)
        self.assertIs(screening.prepare, screening_plan.prepare)
        self.assertIs(screening.check, screening_plan.check)
        self.assertIs(screening._rules, screening_plan._rules)
        self.assertEqual(screening.STANDARD_SOURCE, screening_plan.STANDARD_SOURCE)

    def test_index_html_static_assets_are_all_served(self):
        import re
        from starlette.testclient import TestClient

        from ashare_quant.cli import parse_args
        from ashare_quant.web import app as web_app
        from ashare_quant.web.routes.system import STATIC_ASSETS

        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            root = Path(tmp) / "snap"
            make_snapshot(root)
            client = TestClient(
                web_app.create_app(parse_args(["serve", "--data", str(root)])),
                base_url="http://127.0.0.1:8765",
            )
            index = client.get("/")
            self.assertEqual(index.status_code, 200)
            self.assertEqual(index.headers.get("cache-control"), "private, no-cache")
            self.assertTrue(index.headers.get("etag"))
            self.assertEqual(client.get("/", headers={"If-None-Match": index.headers["etag"]}).status_code, 304)
            refs = re.findall(r'(?:src|href)="(/static/[^"]+)"', index.text)
            self.assertEqual(len(refs), 2)
            self.assertTrue(any(r.startswith("/static/style.css?v=") for r in refs))
            self.assertTrue(any(r.startswith("/static/workbench.js?v=") for r in refs))
            for ref in refs:
                with self.subTest(asset=ref):
                    resp = client.get(ref)
                    self.assertEqual(resp.status_code, 200, f"{ref} returned {resp.status_code}")
                    self.assertTrue(resp.text.strip(), f"{ref} body is empty")
                    self.assertEqual(resp.headers.get("cache-control"), "private, max-age=31536000, immutable")
                    self.assertTrue(resp.headers.get("etag"))
                    self.assertEqual(client.get(ref, headers={"If-None-Match": resp.headers["etag"]}).status_code, 304)
            for name in sorted(STATIC_ASSETS | {"report.js"}):
                with self.subTest(source=name):
                    resp = client.get(f"/static/{name}")
                    self.assertEqual(resp.status_code, 200, f"{name} returned {resp.status_code}")
                    self.assertTrue(resp.text.strip(), f"{name} body is empty")

