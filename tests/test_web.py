"""Single-user HTTP, queue and historical artifact boundaries without external services."""

import json
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from pathlib import Path
from unittest.mock import Mock, patch

from starlette.testclient import TestClient

from ashare_quant.cli import parse_args, write_json
from ashare_quant.storage import sqlite_database
from ashare_quant.web import candidates, jobs, results
from ashare_quant.web.app import create_app, validate
from ashare_quant.web.resources import Resources, load_resources
from tests.web_client import BASE_URL, RUN, http

ROOT = Path(__file__).resolve().parents[1]


class WebTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        Path("calendars").mkdir()
        self.calendar("2024-12-31\n2025-01-02\n2025-01-03\n")
        self.payload = dict(config=json.loads((ROOT / "configs/strategies/combined.json").read_text()),
                            start="2025-01-02", end="2025-01-03", trading={}, cash=1000000)
        jobs.initialize()
        with patch.dict("os.environ", CF_ACCESS_TEAM="unit-test", CF_ACCESS_AUD="unit-app"):
            self.app = create_app(parse_args(["serve", "--data", ".", "--public-host", "quant.example.com"]))

    def calendar(self, days):
        Path("calendars/day.txt").write_text(days)
        self.closes("sh000300", [100] * len(days.split()))

    def closes(self, code, values):
        path = Path("features") / code / "close.day.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(struct.pack(f"<{len(values)+1}f", 0, *values))

    def test_lifespan_starts_and_stops_local_workers(self):
        # A full startup must create the database before accepting a request.
        with chdir(self.enterContext(tempfile.TemporaryDirectory())), patch.dict(
                "os.environ", QUANT_SEED_EXTERNAL_UPDATER="0"):
            app = create_app(parse_args(["serve"]))
            names = {"backtest-queue", "market-update", "paper-accounts"}
            before = set(threading.enumerate())
            with TestClient(app, base_url=BASE_URL) as client:
                self.assertTrue(Path("state/jobs.db").is_file())
                self.assertEqual(client.get("/api/jobs").status_code, 200)
                workers = [t for t in threading.enumerate() if t not in before and t.name in names]
                self.assertCountEqual([t.name for t in workers], names)
            self.assertFalse(any(t.is_alive() for t in workers))
            with jobs.engine_lock("server"):
                pass

    def test_research_overview_without_accounts_or_candidates(self):
        self.assertEqual(self.request("/static/overview.js")[0], 200)
        status, body = self.request("/api/research/overview")
        self.assertEqual(status, 200)
        result = json.loads(body)
        for field in ("reviews", "accounts", "candidates", "combinations"):
            self.assertEqual(result[field], [])
        self.assertFalse(Path("state/paper.db").exists())
        self.assertFalse(Path("state/factor-candidates.db").exists())

    def test_legacy_overview_skips_missing_stores_without_migrating(self):
        with sqlite_database(Path("state/paper.db")) as db:
            db.execute("CREATE TABLE accounts (id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO accounts VALUES (42)")
        with candidates.database():
            pass
        with jobs.database() as db:
            db.execute("DROP VIEW daily_history")
            jobs.enqueue(db, dict(name="保留组合", combination=dict(snapshot="a", members=[])), 10)
        status, body = self.request("/api/research/overview")
        self.assertEqual(status, 200)
        overview = json.loads(body)
        self.assertEqual(overview["accounts"], [])
        self.assertEqual(overview["reviews"], [])
        self.assertEqual(overview["combinations"][0]["title"], "保留组合")
        with sqlite_database(Path("state/paper.db")) as db:
            self.assertEqual(db.execute("SELECT id FROM accounts").fetchone()[0], 42)
            self.assertNotIn("monitors", jobs.schema_names(db))
        with jobs.database() as db:
            self.assertNotIn("daily_history", jobs.schema_names(db))
            db.execute("DROP TABLE combinations")
        self.assertEqual(json.loads(self.request("/api/research/overview")[1])["combinations"], [])

    def test_legacy_overview_keeps_reports_without_combinations(self):
        with jobs.database() as db:
            db.execute("DROP TABLE combinations")
            key = jobs.enqueue(db, dict(name="待复核", daily=dict(prompt="保留日报")), 10)
            db.execute("INSERT INTO daily_runs(job,fingerprint,snapshot,attempt) VALUES(?, 'f', 'a', 1)", (key,))
            db.execute("UPDATE jobs SET status='success' WHERE id=?", (key,))
        status, body = self.request("/api/research/overview")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["reviews"][0]["title"], "保留日报")

    def test_benchmark_options_validation_and_retry(self):
        self.closes("sh000905", [100, 101, 102])
        options = json.loads(self.request("/api/options")[1])
        self.assertEqual(options["default_benchmark"], "SH000300")
        self.assertEqual(options["benchmarks"]["SH000905"], "中证 500")
        self.assertEqual(self.request("/static/benchmark.js")[0], 200)
        self.assertEqual(validate(self.payload, Path("."))["benchmark"], "SH000300")
        for code in ("../all", "SH600001", "sh000905", None, [], "SH000985"):
            self.assertEqual(self.request("/api/jobs", dict(self.payload, benchmark=code))[0], 400)
        self.assertFalse(jobs.recent())
        status, body = self.request("/api/jobs", dict(self.payload, benchmark="SH000905"))
        self.assertEqual(status, 202)
        key = json.loads(body)["id"]
        self.assertEqual(jobs.retry_options(key)["benchmark"], "SH000905")
        with patch.object(jobs, "run_experiment") as run:
            jobs.worker(key)
        self.assertEqual(run.call_args.args[0].benchmark, "SH000905")

    def test_switch_benchmark_reads_only_selected_index_and_keeps_archive(self):
        root = Path("runs") / RUN
        root.mkdir(parents=True)
        config = dict(self.payload["config"], run_id=RUN, snapshot=Path.cwd().name,
                      benchmark="SH000300", actual_start="2025-01-02", actual_end="2025-01-03")
        write_json(root / "config.json", config)
        write_json(root / "manifest.json", dict(status="success", cases={"mix60_40": {"status": "success"}}))
        self.closes("sh000905", [100, 101, 102])
        url = f"/api/runs/{RUN}/benchmark"
        for query in ("", "?code=SH600001", "?code=../all", "?code=SH000905&period=0",
                      "?code=SH000905&period=2", "?code=SH000905&period=bogus"):
            self.assertEqual(self.request(url + query)[0], 400)
        status, body = self.request(url + "?code=SH000905&period=1")
        self.assertEqual(status, 200)
        view = json.loads(body)
        self.assertEqual(view["nav"], [1.01, 1.02])
        self.assertEqual(view["dates"], ["2025-01-02", "2025-01-03"])
        self.assertAlmostEqual(view["returns"][0], 0.02)
        self.assertNotIn("nav", json.loads(self.request(url + "?code=SH000905")[1]))
        self.assertEqual(results.read(root, "config.json"), config)
        self.assertFalse(jobs.recent())
        write_json(root / "config.json", dict(config, snapshot="other"))
        self.assertEqual(self.request(url + "?code=SH000905")[0], 200)
        self.closes("sh000300", [100, 110, 130])
        self.assertEqual(json.loads(self.request(url + "?code=SH000300&period=1")[1])["nav"], [1.1, 1.3])

    def test_research_prices_do_not_revise_decisions_or_use_archived_returns(self):
        from ashare_quant.web.relative import screen_prices

        plan = dict(benchmark="SH000300", windows=[
            dict(actual_start=d, actual_end=d) for d in ("2025-01-02", "2025-01-03")])
        item = dict(returns=[dict(net_return=.05, benchmark_return=0)], wins=1,
                    validation=dict(net_return=0, benchmark_return=0), status="passed")
        self.closes("sh000300", [100, 110, 99])
        screen_prices(Path("."), plan, [item])
        self.assertEqual(item["wins"], 0)
        self.assertAlmostEqual(item["returns"][0]["benchmark_return"], .1)
        self.assertAlmostEqual(item["validation"]["excess_return"], .1)
        self.assertEqual(item["status"], "passed")
        self.closes("sh000300", [100, 110, 0])
        screen_prices(Path("."), plan, [item])
        self.assertIsNone(item["validation"]["benchmark_return"])
        self.assertIn("2025-01-03", item["benchmark_error"])

    def test_benchmark_gap_in_second_period_or_previous_close(self):
        self.calendar("2024-12-31\n2025-01-02\n2025-01-03\n2025-01-06\n2025-01-07\n")
        payload = {k: v for k, v in self.payload.items() if k not in ("start", "end")}
        payload.update(benchmark="SH000905", periods=[dict(start="2025-01-02", end="2025-01-02"),
                                                    dict(start="2025-01-06", end="2025-01-07")])
        for prices, day in [([100, 100, 0, 102, 103], "2025-01-03"),
                            ([100, 100, 101, float("nan"), 103], "2025-01-06")]:
            self.closes("sh000905", prices)
            status, body = self.request("/api/jobs", payload)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(body)["period"], 2)
            self.assertIn(day, json.loads(body)["error"])
        self.assertFalse(jobs.recent())

    def request(self, *args, **kwargs):
        return http(self.app, *args, **kwargs)

    def test_invalid_numbers_oversized_ids_and_missing_paper_fields(self):
        for number in (float("nan"), float("-inf"), float("inf")):
            self.assertEqual(self.request("/api/jobs", dict(self.payload, cash=number))[0], 400)
        for key in ("9223372036854775808", "9" * 120):
            self.assertEqual(self.request("/api/paper/accounts/" + key)[0], 400)
        status, body = self.request("/api/paper", dict(action="open"))
        self.assertEqual(status, 400)
        self.assertIn("开户", json.loads(body)["error"])

    def test_cancel_during_final_reconciliation_wins(self):
        with jobs.database() as db:
            key = jobs.enqueue(db, dict(name="收尾"), 10)
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))

        def reconcile(*args):
            jobs.cancel(key)
            return True, None

        with patch.object(jobs, "reconcile", reconcile):
            jobs.finish(key, "已退出")
        self.assertEqual(jobs.recent()[0]["status"], "cancelled")

    def test_access_verifies_application_and_expiration(self):
        from cryptography.hazmat.primitives.asymmetric import rsa
        import jwt
        from ashare_quant.web.access import Access

        with patch.dict("os.environ", CF_ACCESS_TEAM="example", CF_ACCESS_AUD="app"):
            access = Access()
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        key = Mock(key_id="current", key_type="RSA", key=private.public_key())
        claims = dict(aud=["app"], iss=access.issuer, exp=int(time.time()) + 600)
        with patch.object(access.client, "get_signing_keys", return_value=[key]) as keys:
            for change in ({}, {"aud": "other"}, {"iss": "wrong"}, {"exp": 1}):
                token = jwt.encode(claims | change, private, algorithm="RS256", headers={"kid": "current"})
                self.assertEqual(access.valid(token), not change)
            keys.assert_called_once()
            self.assertFalse(access.valid("proxy"))

    def test_host_origin_and_trusted_proxy_boundary(self):
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(self.request("/api/jobs", host="bad.example.com")[0], 403)
        self.assertEqual(self.request("/api/jobs", host="quant.example.com")[0], 403)
        self.assertEqual(self.request("/api/jobs", self.payload, origin="https://other.test")[0], 403)
        self.assertEqual(self.request("/api/jobs", self.payload, extra={"x-quant-seed": ""})[0], 403)
        self.assertFalse(jobs.recent())
        remote = dict(host="quant.example.com", origin="https://quant.example.com",
                      extra={"cf-access-jwt-assertion": "proxy"})
        self.assertEqual(self.request("/api/jobs", self.payload, **remote)[0], 403)
        with patch("ashare_quant.web.access.Access.valid", return_value=True):
            status, body = self.request("/api/jobs", self.payload, **remote)
        self.assertEqual(status, 202)
        key = json.loads(body)["id"]
        self.assertEqual(self.request(f"/api/jobs/{key}/cancel", {})[0], 200)
        self.assertEqual(self.request(f"/api/jobs/{key}/cancel", {})[0], 409)
        self.assertEqual(jobs.recent()[0]["status"], "cancelled")

    def test_six_cases_with_eight_strategies_each(self):
        options = json.loads(self.request("/api/options")[1])
        self.assertEqual((options["max_cases"], options["max_strategies"]), (6, 8))
        run = self.payload["config"]["cases"]["mix60_40"]
        signal = run["strategies"][0]
        run["strategies"] = [dict(signal, weight=1/8, params={"lookback": 10+i}) for i in range(8)]
        cases = {f"item{i}": run for i in range(6)}
        body = self.payload | {"config": {"version": 1, "cases": cases}}
        self.assertEqual(self.request("/api/jobs", body)[0], 202)
        cases["extra"] = run
        status, error = self.request("/api/jobs", body)
        self.assertEqual(status, 400)
        self.assertIn("6 个方案", json.loads(error)["error"])
        del cases["extra"]
        cases["item5"] = dict(run, strategies=[dict(signal, weight=1/9)] * 9)
        status, error = self.request("/api/jobs", body)
        self.assertEqual(status, 400)
        self.assertIn("8 个策略", json.loads(error)["error"])
        self.assertEqual(len(jobs.recent()), 1)

    def test_attribution_routes(self):
        self.assertEqual(self.request("/static/attribution.js")[0], 200)
        self.assertEqual(self.request("/api/runs/bad/combined/attribution")[0], 404)

    def test_market_controls_and_snapshot_change(self):
        from ashare_quant.data import manager, snapshot

        self.assertEqual(self.request("/static/market.js")[0], 200)
        self.assertTrue(json.loads(self.request("/api/market")[1])["pinned"])
        check = {"action": "check"}
        self.assertEqual(self.request("/api/market", check)[0], 400)
        self.app = create_app(parse_args(["serve"]))
        self.assertEqual(self.request("/api/market", check, origin="https://other.test")[0], 403)
        self.assertEqual(self.request("/api/market", check | {"url": "https://other.test"})[0], 400)
        self.assertEqual(self.request("/api/market", check)[0], 409)
        with manager.lock("ready.lock"):
            self.assertEqual(self.request("/api/market", check)[0], 202)
            self.assertEqual(self.request("/api/market", check)[0], 409)
        original = snapshot.current()
        original.mkdir(parents=True)
        Path("calendars").rename(original / "calendars")
        Path("features").rename(original / "features")
        body = dict(self.payload, snapshot=original.name)
        status, data = self.request("/api/jobs", body)
        self.assertEqual(status, 202)
        write_json(snapshot.ROOT / "current.json", dict(version="2026-12-17"))
        self.assertEqual(self.request("/api/jobs", body)[0], 400)
        self.assertEqual(self.request("/api/quality", body)[0], 400)
        with patch.object(jobs, "run_experiment") as run:
            jobs.worker(json.loads(data)["id"])
        self.assertEqual(run.call_args.args[0].data, original.resolve())
        root = Path("runs") / RUN
        root.mkdir(parents=True)
        config = dict(self.payload["config"], run_id=RUN, snapshot=original.name,
                      actual_start="2025-01-02", actual_end="2025-01-03")
        write_json(root / "config.json", config)
        write_json(root / "manifest.json", dict(status="success", cases={"mix60_40": {"status": "success"}}))
        url = f"/api/runs/{RUN}/benchmark?code=SH000300"
        self.assertEqual(self.request(url)[0], 400)
        original.rename(snapshot.current())
        status, body = self.request(url)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["snapshot"], "2026-12-17")
        status, body = self.request(f"/api/runs/{RUN}/mix60_40/audit")
        self.assertEqual(status, 400)
        self.assertIn("原行情快照", json.loads(body)["error"])

    def test_market_update_and_backtests_exclude_each_other(self):
        from ashare_quant.data import manager, snapshot

        self.app = create_app(parse_args(["serve"]))
        original = snapshot.current()
        original.mkdir(parents=True)
        Path("calendars").rename(original / "calendars")
        Path("features").rename(original / "features")
        with manager.lock("ready.lock"):
            for action in ("update", "cleanup"):
                status, data = self.request("/api/jobs", self.payload)
                self.assertEqual(status, 202)
                self.assertEqual(self.request("/api/market", dict(action=action))[0], 409)
                self.assertFalse(manager.REQUEST.exists())
                jobs.cancel(json.loads(data)["id"])
                self.assertEqual(self.request("/api/market", dict(action=action))[0], 202)
                self.assertEqual(self.request("/api/jobs", self.payload)[0], 409)
                manager.REQUEST.unlink()

    def test_quality_checks_are_read_only_and_serialized(self):
        query = dict(universe="csi300", start="2025-01-02", end="2025-01-03")
        self.assertEqual(self.request("/api/quality", query, origin="https://other.test")[0], 403)
        for change in ({"universe": "../all"}, {"data": "/tmp"}, {"start": "2025-01-04"}):
            self.assertEqual(self.request("/api/quality", query | change)[0], 400)
        Path("instruments").mkdir()
        for name in ("csi300", "all"):
            Path(f"instruments/{name}.txt").write_text("SH600001 2025-01-02 2025-01-03")
        with jobs.engine_lock():
            self.assertEqual(self.request("/api/quality", query)[0], 409)
        status, body = self.request("/api/quality", query)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["issues"]["close"]["count"], 2)
        self.assertEqual(self.request("/api/runs/bad/key/audit")[0], 404)
        self.assertEqual(self.request("/static/quality.js")[0], 200)
        self.assertEqual(jobs.recent(), [])

    def test_factor_research_api_validation_and_execution(self):
        status, body = self.request("/api/factor/catalog")
        self.assertEqual(status, 200)
        cat = json.loads(body)
        self.assertIn("momentum", cat["signals"])
        self.assertIn("double_ma", cat["signals"])
        for script in ("http.js", "backtest-views.js", "comparison.js", "backtest-form.js", "account-view.js",
                       "factor-lab.js", "factor-charts.js", "factor-create.js", "factor.js"):
            self.assertEqual(self.request("/static/" + script)[0], 200, script)

        # Create 15 trading days and 5 synthetic stocks in the test snapshot
        from datetime import date, timedelta
        import numpy as np
        d = date(2025, 1, 2)
        days = []
        while len(days) < 15:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        Path("calendars/day.txt").write_text("\n".join(days))
        Path("instruments").mkdir(exist_ok=True)
        codes = [f"SH60000{i}" for i in range(1, 6)]
        Path("instruments/csi300.txt").write_text("\n".join(f"{c} {days[0]} {days[-1]}" for c in codes) + "\n")
        for k, code in enumerate(codes, 1):
            folder = Path("features") / code.lower()
            folder.mkdir(parents=True, exist_ok=True)
            t = np.arange(len(days), dtype=np.float64)
            close = 10.0 * ((1.0 + 0.005 * k) ** t)
            for field, arr in (("open", close * 0.999), ("close", close)):
                np.asarray([0.0, *arr], dtype="<f4").tofile(folder / f"{field}.day.bin")

        query = dict(key="momentum", universe="csi300",
                     start=days[4], end=days[10], horizons="1,2", groups=5, params={"lookback": 2})
        self.assertEqual(self.request("/api/factor/run", query, origin="https://other.test")[0], 403)
        for bad in ({"key": "unknown"}, {"universe": "bad"}, {"groups": 2}, {"horizons": "99"}, {"extra": 1}):
            self.assertEqual(self.request("/api/factor/run", query | bad)[0], 400)
        self.assertEqual(self.request("/api/factor/run", query | {"snapshot": "stale"})[0], 400)
        with jobs.engine_lock():
            self.assertEqual(self.request("/api/factor/run", query)[0], 409)
        status, body = self.request("/api/factor/run", query)
        self.assertEqual(status, 200, body)
        res = json.loads(body)
        self.assertEqual(res["factor"]["key"], "momentum")
        self.assertAlmostEqual(res["results"]["1"]["rank_ic_mean"], 1.0, places=5)
        self.assertEqual(jobs.recent(), [])

    def test_factor_correlation_api_and_strategy_library(self):
        status, body = self.request("/api/factor/catalog")
        cat = json.loads(body)
        for name in ("low_volatility", "volume_momentum", "multi_factor", "volume_ratio", "ma_deviation", "amplitude",
                     "rsv", "rank", "corr", "sump", "beta", "kmid"):
            self.assertTrue(cat["signals"][name]["formula"])
        status, body = self.request("/api/models")
        models = json.loads(body)["models"]
        for name in ("double_ma", "momentum", "reversal", "low_volatility", "volume_momentum", "multi_factor"):
            model = models[name]
            for field in ("style", "logic", "risk"):
                self.assertTrue(model[field])

        from datetime import date, timedelta
        import numpy as np
        d = date(2025, 1, 2)
        days = []
        while len(days) < 15:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        Path("calendars/day.txt").write_text("\n".join(days))
        Path("instruments").mkdir(exist_ok=True)
        codes = [f"SH60000{i}" for i in range(1, 6)]
        Path("instruments/csi300.txt").write_text("\n".join(f"{c}\t{days[0]}\t{days[-1]}" for c in codes) + "\n")
        for k, code in enumerate(codes, 1):
            folder = Path("features") / code.lower()
            folder.mkdir(parents=True, exist_ok=True)
            t = np.arange(len(days), dtype=np.float64)
            close = 10.0 * ((1.0 + 0.005 * k) ** t)
            for field, arr in (("open", close * 0.999), ("close", close)):
                np.asarray([0.0, *arr], dtype="<f4").tofile(folder / f"{field}.day.bin")

        query = dict(items=[{"key": "momentum", "params": {"lookback": 2}}, {"key": "reversal", "params": {"lookback": 2}},
                            {"key": "momentum", "params": {"lookback": 3}}],
                     universe="csi300", start=days[4], end=days[10])
        self.assertEqual(self.request("/api/factor/corr", query, origin="https://other.test")[0], 403)
        for bad in ({"items": ["momentum"]}, {"items": ["unknown", "momentum"]}, {"items": "momentum"},
                    {"extra": 1}, {"threshold": 0}, {"universe": "../all"}):
            self.assertEqual(self.request("/api/factor/corr", query | bad)[0], 400, bad)
        with jobs.engine_lock():
            self.assertEqual(self.request("/api/factor/corr", query)[0], 409)
        status, body = self.request("/api/factor/corr", query)
        self.assertEqual(status, 200)
        res = json.loads(body)
        self.assertAlmostEqual(res["rank_corr"][0][1], -1.0, places=5)
        self.assertAlmostEqual(res["rank_corr"][0][2], 1.0, places=5)
        self.assertEqual(len(res["high_correlation"]), 3)
        self.assertEqual(jobs.recent(), [])

    def test_recent_queue_keeps_seven_and_all_unfinished_tasks(self):
        keys = [jobs.submit(dict(self.payload, name=str(i))) for i in range(9)]
        self.assertEqual([j["id"] for j in jobs.recent()], keys)
        for key in keys:
            jobs.cancel(key)
        self.assertEqual([j["id"] for j in jobs.recent()], keys[::-1][:7])
        self.assertEqual(jobs.retry_options(keys[0])["name"], "0")

    def test_recent_queue_includes_old_active_jobs_without_duplicates(self):
        with jobs.database() as db:
            statuses = ["queued", "running", "cancelling", *["success"] * 10, "queued", "failed"]
            db.executemany("INSERT INTO jobs(id,status) VALUES(?,?)",
                           [(str(i), status) for i, status in enumerate(statuses)])
            db.execute("INSERT INTO screens(job) VALUES('1')")
        rows = jobs.recent()
        self.assertEqual([row["id"] for row in rows], ["2", "1", "0", "13", "14", "12", "11"])
        self.assertEqual([row["id"] for row in rows if row["screening"]], ["1"])

    def test_strategy_metadata_refresh_and_fallback(self):
        from ashare_quant import strategies

        self.enterContext(patch.object(strategies, "__path__", [str(Path.cwd())]))
        source = Path("sample_signal.py")
        sidecar = source.with_suffix(".json")
        source.write_text('class Strategy:\n'
                          '    parameters={"window":{"type":"integer","minimum":2}}\n')

        def catalog():
            status, body = self.request("/api/models")
            self.assertEqual(status, 200)
            return json.loads(body)

        self.assertEqual(catalog()["models"]["sample_signal"]["title"], "sample_signal")
        sidecar.write_text('{"title":"  "}')
        self.assertEqual(catalog()["models"]["sample_signal"]["title"], "sample_signal")
        sidecar.write_text('{"title":"演示","parameters":{"window":{"title":"窗口","default":5}}}')
        model = catalog()["models"]["sample_signal"]
        self.assertEqual(model["title"], "演示")
        self.assertEqual(model["parameters"]["window"],
                         dict(type="integer", minimum=2, title="窗口", default=5))
        self.assertNotIn("default", strategies.load("sample_signal").parameters["window"])
        source.write_text(source.read_text().replace(":2", ":6"))
        with patch.object(Path, "unlink", side_effect=OSError("read-only source tree")):
            data = catalog()
        self.assertTrue(data["warnings"])
        self.assertEqual(data["models"]["sample_signal"]["parameters"]["window"]["minimum"], 6)
        for invalid in ('{', '{"parameters":{"bad":{}}}', '{"parameters":{"window":{"minimum":0}}}'):
            sidecar.write_text(invalid)
            data = catalog()
            self.assertTrue(data["warnings"])
            self.assertEqual(data["models"]["sample_signal"]["title"], "sample_signal")
        sidecar.unlink()
        Path("new_signal.py").write_text(source.read_text())
        source.write_text("class Strategy(")
        with self.assertLogs(level="ERROR"):
            data = catalog()
        self.assertEqual(list(data["models"]), ["new_signal"])
        source.write_text(Path("new_signal.py").read_text())
        self.assertEqual(catalog()["warnings"], [])

    def test_batch_grid_validation_and_queue(self):
        from ashare_quant.batch import expand_grid
        from ashare_quant.config import parse_config
        cfg = self.payload["config"]
        doc, cases = parse_config(json.dumps(cfg))
        grid = {"0.params.lookback": [10, 20, 30, 60], "1.count": [5, 10, 20], "interval": [5, 10, 20]}
        expanded, plans, info = expand_grid(doc, cases, {"grid": grid}, [{}, {}, {}])
        self.assertEqual(len(plans), 36)
        self.assertEqual(expanded["cases"]["g36"]["strategies"][1]["count"], 20)
        self.assertEqual(expanded["cases"]["g36"]["strategies"][0]["params"]["lookback"], 60)
        self.assertEqual(info["base"], cfg["cases"])
        for bad in (None, {}, {"grid": {}}, {"grid": {"interval": [20]}},
                    {"grid": {"interval": [1, 1]}}, {"grid": {"0.count": [1, False]}},
                    {"grid": {"1.params.fast": [3, 50]}}, {"grid": {"0.count": [3, 0]}},
                    {"grid": {"interval": list(range(1, 514))}}, {"grid": {"0.weight": [.1, .5]}},
                    {"grid": grid, "holdout": True}):
            with self.subTest(bad=bad):
                self.assertEqual(self.request("/api/jobs", self.payload | {"batch": bad})[0], 400)
        payload = {k: v for k, v in self.payload.items() if k not in ("start", "end")}
        dates = [dict(start=d, end=d) for d in ("2025-01-02", "2025-01-03")]
        payload["batch"] = {"grid": grid, "holdout": True}
        status, body = self.request("/api/jobs", payload | {"periods": dates[::-1]})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["period"], 2)
        self.assertFalse(jobs.recent())
        status, body = self.request("/api/jobs", payload | {"periods": dates})
        self.assertEqual(status, 202)
        key = json.loads(body)["id"]
        self.assertEqual(jobs.retry_options(key)["batch"], payload["batch"])
        with patch.object(jobs, "run_experiment") as run:
            jobs.worker(key)
        self.assertEqual(run.call_args.kwargs["batch"], payload["batch"])
        self.assertEqual(run.call_args.args[0].periods, dates)
        self.assertEqual(self.request("/static/batch.js")[0], 200)

    def test_period_validation_queue_and_retry(self):
        self.calendar("2024-12-31\n2025-01-02\n2025-01-03\n2025-01-06\n2025-01-07\n")
        first = dict(start="2025-01-02", end="2025-01-03")
        second = dict(start="2025-01-04", end="2025-01-07")
        args = {k: v for k, v in self.payload.items() if k not in ("start", "end")}
        for invalid in ([], None, "a", [None], [{}], [dict(start=12, end="2025-01-07")],
                        [first, first | {"end": "2025-01-05"}], [first | {"x": 1}],
                        [first, dict(start="2025-01-04", end="2025-01-05")],
                        [first | {"start": "20250102"}], [first | {"end": "2024-01-01"}],
                        [first | {"end": "2025-02-01"}]):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.request("/api/jobs", args | {"periods": invalid})[0], 400)
        self.assertEqual(self.request("/api/jobs", self.payload | {"periods": [first]})[0], 400)
        self.assertFalse(jobs.recent())
        payload = args | {"periods": [second, first]}
        status, body = self.request("/api/jobs", payload)
        self.assertEqual(status, 202)
        key = json.loads(body)["id"]
        self.assertEqual(json.loads(self.request("/api/jobs", payload)[1])["id"], key)
        self.assertEqual(len(jobs.recent()), 1)
        self.assertEqual(jobs.retry_options(key)["periods"], [second, first])
        with patch.object(jobs, "run_experiment") as run:
            jobs.worker(key)
        self.assertEqual(run.call_args.args[0].periods, [second, first])
        self.assertEqual(json.loads(run.call_args.kwargs["raw"]), self.payload["config"])

    def test_period_errors_identify_row_and_correction(self):
        self.calendar("2024-06-13\n2024-06-14\n2025-11-03\n2026-08-18\n2026-12-14\n")
        first = dict(start="2024-06-14", end="2025-11-01")
        second = dict(start="2026-08-18", end="2026-12-14")
        args = {k: v for k, v in self.payload.items() if k not in ("start", "end")}
        for item, reason in [
            (dict(start="2025-11-01", end="2024-06-14"), "开始日期不能晚于结束日期"),
            (second | {"end": "2026-12-18"}, "2026-12-14"),
            (dict(start="2025-11-01", end="2025-11-02"), "没有交易日"),
            (first, "与第 1 段"),
        ]:
            with self.subTest(item=item):
                status, body = self.request("/api/jobs", args | {"periods": [first, item]})
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(body)["period"], 2)
                self.assertIn(reason, json.loads(body)["error"])
        self.assertFalse(jobs.recent())
        self.assertEqual(self.request("/api/jobs", args | {"periods": [first, second]})[0], 202)

    def test_period_cancel_keeps_finished_accounts(self):
        root = Path("runs") / RUN
        root.mkdir(parents=True)
        parts = [{"status": "success"}, {"status": "pending"}]
        write_json(root / "manifest.json", dict(status="running", cases={"a": dict(status="pending", periods=parts)}))
        success, error = jobs.reconcile(RUN, "已取消")
        self.assertFalse(success)
        self.assertIn("第 2 段", error)
        state = results.read(root, "manifest.json")["cases"]["a"]
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["periods"], [{"status": "success"}, {"status": "failed", "error": "已取消"}])

    def test_reject_invalid_input(self):
        for change in (dict(data="/tmp"), dict(trading={"cmd": "no"}), dict(start="2024-01-01"),
                       dict(cash=False), dict(cash=0), dict(config={}), dict(trading={"max_participation": 2})):
            self.assertEqual(self.request("/api/jobs", self.payload | change)[0], 400, change)
        self.payload["config"]["cases"]["mix60_40"]["strategies"][0]["weight"] = 0.8
        self.assertEqual(self.request("/api/jobs", self.payload)[0], 400)
        self.assertEqual(self.request("/api/jobs", "x" * 65536)[0], 413)
        self.assertFalse(jobs.recent())

    def test_run_name_is_separate_from_strategy_and_survives_retry(self):
        options = json.loads(self.request("/api/options")[1])
        self.assertNotIn("templates", options)
        self.assertIn("momentum", options["models"])
        for name in (None, 9, "名" * 81, "两\n行"):
            self.assertEqual(self.request("/api/jobs", self.payload | {"name": name})[0], 400)
        status, data = self.request("/api/jobs", self.payload | {"name": "  测试组合  "})
        self.assertEqual(status, 202)
        key = json.loads(data)["id"]
        self.assertEqual(jobs.recent()[0]["label"], "测试组合")
        retry = jobs.retry_options(key)
        self.assertEqual(retry["name"], "测试组合")
        self.assertEqual(retry["config"], self.payload["config"])
        with patch.object(jobs, "run_experiment") as run:
            jobs.worker(key)
        self.assertEqual(run.call_args.kwargs["name"], "测试组合")
        self.assertEqual(json.loads(run.call_args.kwargs["raw"]), self.payload["config"])

    def test_queued_snapshot_memory_and_lock(self):
        params = validate(self.payload, Path("."))
        self.assertEqual(params["trading"]["max_participation"], 0)
        jobs.submit(params)
        jobs.initialize()
        with jobs.engine_lock() as lock, patch.object(jobs, "available_mb", return_value=30):
            with self.assertRaises(jobs.Busy), jobs.engine_lock():
                pass
            jobs.Scheduler(Resources()).dispatch(lock)
        self.assertIn("512", jobs.recent()[0]["stage"])
        self.assertEqual(jobs.recent()[0]["status"], "queued")

    def test_interrupted_job_recovery(self):
        key = jobs.submit(self.payload)
        root = Path("runs") / RUN
        root.mkdir(parents=True)
        write_json(root / "manifest.json", dict(status="running", cases={"a": {"status": "pending"}}))
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running',run_id=? WHERE id=?", (RUN, key))
        jobs.cancel(key)
        with jobs.engine_lock() as lock:
            jobs.Scheduler(Resources()).dispatch(lock)
        self.assertEqual(jobs.recent()[0]["status"], "cancelled")
        self.assertEqual(results.read(root, "manifest.json")["status"], "incomplete")

    def test_submit_replay_duplicate_and_retry(self):
        token = {"idempotency-key": "request_1234"}
        status, body = self.request("/api/jobs", self.payload, extra=token)
        self.assertEqual(status, 202)
        key = json.loads(body)["id"]
        other = self.payload | {"cash": 500}
        self.assertEqual(self.request("/api/jobs", other, extra=token)[0], 409)
        params = validate(self.payload, Path("."))
        self.assertEqual(jobs.submit(params, limit=1), key)
        with self.assertRaises(jobs.Busy):
            jobs.submit(other, limit=1)
        self.assertNotIn("data", json.loads(self.request(f"/api/jobs/{key}/options")[1]))
        jobs.cancel(key)
        self.assertEqual(json.loads(self.request("/api/jobs", self.payload, extra=token)[1])["id"], key)
        with ThreadPoolExecutor(max_workers=4) as pool:
            retries = set(pool.map(jobs.submit, [params] * 4))
        self.assertEqual(len(retries), 1)
        self.assertNotIn(key, retries)
        self.assertEqual(len(jobs.recent()), 2)

    def test_locked_database_does_not_cancel_worker(self):
        proc = Mock(pid=12345, returncode=0)
        proc.poll.side_effect = [None, 0]
        scheduler = jobs.Scheduler(Resources())
        with (patch.object(jobs, "database", side_effect=sqlite3.OperationalError("database is locked")),
              patch.object(jobs, "available_mb", return_value=1024),
              patch.object(jobs, "free_disk_mb", return_value=2048),
              patch.object(jobs, "worker_memory", return_value=(200, 230)),
              patch.object(jobs, "terminate") as terminate, patch.object(jobs, "finish") as finish,
              patch.object(scheduler.stop, "wait")):
            scheduler.monitor("key", proc)
        terminate.assert_not_called()
        self.assertEqual(finish.call_args.args[2], 230)

    def test_corrupt_run_does_not_block_queue(self):
        key = jobs.submit(self.payload)
        root = Path("runs") / RUN
        root.mkdir(parents=True)
        (root / "manifest.json").write_text("{")
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running',run_id=? WHERE id=?", (RUN, key))
        new = jobs.submit(self.payload | {"cash": 123})
        with (jobs.engine_lock() as lock, patch.object(jobs, "available_mb", return_value=1024),
              patch.object(jobs, "free_disk_mb", return_value=2048),
              patch.object(jobs.subprocess, "Popen", side_effect=OSError("启动异常")) as launch):
            jobs.Scheduler(Resources()).dispatch(lock)
        launch.assert_called_once()
        errors = {j["id"]: j["error"] for j in jobs.recent() if j["status"] == "failed"}
        self.assertIn("损坏", errors[key])
        self.assertIn("启动异常", errors[new])

    def test_resource_config_and_disk_wait(self):
        for values in (dict(max_concurrent_jobs=2), dict(job_timeout_minutes=0),
                       dict(max_queued_jobs=True), dict(memory_reserve_mb=-1)):
            with self.assertRaises(ValueError):
                Resources(**values)
        Path("configs").mkdir()
        write_json(Path("configs/runtime.json"), {"resources": {"min_free_disk_mb": 400}})
        policy = load_resources(600)
        self.assertEqual(policy.min_available_memory_mb, 600)
        jobs.submit(self.payload)
        with (jobs.engine_lock() as lock, patch.object(jobs, "available_mb", return_value=700),
              patch.object(jobs, "free_disk_mb", return_value=399)):
            jobs.Scheduler(policy).dispatch(lock)
        self.assertIn("400", jobs.recent()[0]["stage"])
        self.assertEqual(jobs.recent()[0]["status"], "queued")

    def test_running_limits(self):
        scheduler = jobs.Scheduler(Resources(job_timeout_minutes=1))
        for elapsed, rss, free, disk, reason in [
            (61, 200, 500, 2000, "时限"), (3, 1025, 500, 2000, "回测内存"),
            (3, 400, 127, 2000, "系统可用内存"), (3, 300, 500, 1023, "磁盘"),
        ]:
            key = jobs.submit(self.payload)
            with jobs.database() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
            proc = Mock(pid=12345)
            proc.poll.side_effect = [None, 0]
            with (patch.object(jobs, "worker_memory", return_value=(rss, rss+5)),
                  patch.object(jobs, "available_mb", return_value=free),
                  patch.object(jobs, "free_disk_mb", return_value=disk),
                  patch.object(jobs, "time", Mock(monotonic=Mock(side_effect=[0, elapsed, elapsed+1]))),
                  patch.object(jobs, "terminate") as terminate):
                scheduler.monitor(key, proc)
            terminate.assert_called_once_with(proc)
            job = jobs.recent()[0]
            self.assertIn(reason, job["error"])
            self.assertEqual((job["peak_mb"], job["seconds"]), (rss+5, elapsed+1))

    def archive(self):
        root = Path("runs") / RUN
        folder = root / "cases/mix60_40"
        folder.mkdir(parents=True)
        write_json(root / "config.json", dict(self.payload["config"], run_id=RUN))
        write_json(root / "manifest.json", dict(status="success", cases={"mix60_40": {"status": "success"}}))
        write_json(folder / "metrics.json", {"net_return": 0.1})
        return root, folder

    def test_index_refresh_and_favorites(self):
        root, folder = self.archive()
        write_json(root / "manifest.json", dict(status="running", cases={"mix60_40": {"status": "pending"}}))
        self.assertEqual(results.history()[0]["status"], "running")
        write_json(root / "manifest.json", dict(status="success", cases={"mix60_40": {"status": "success"}}))
        self.assertEqual(results.history()[0]["status"], "success")
        url = f"/api/runs/{RUN}/notes"
        self.assertEqual(self.request(url, {"name": "实验", "note": "备注", "favorite": True})[0], 200)
        self.assertTrue((root / ".keep").exists())
        self.assertTrue(results.history()[0]["favorite"])
        with jobs.database() as db:
            db.execute("DELETE FROM runs")
        item = json.loads(self.request("/api/runs/reindex", {})[1])[0]
        self.assertEqual((item["name"], item["note"]), ("实验", "备注"))
        self.assertEqual(self.request(url, {"favorite": False})[0], 200)
        self.assertFalse((root / ".keep").exists())
        self.assertEqual(self.request(url, {"note": "a"*2001})[0], 400)
        (root / ".keep").symlink_to(folder / "metrics.json")
        self.assertEqual(self.request(url, {"favorite": False})[0], 400)
        (root / "manifest.json").unlink()
        self.assertEqual(results.history(force=True), [])

    def test_stock_analysis_routes(self):
        root, folder = self.archive()
        write_json(folder / "metrics.json", dict(fills=1, fees=5, initial_cash=2000, final_account=2095,
                   trading_days=1, end="2025-01-02", corporate_actions=0, corporate_action_cash=0))
        (folder / "equity.csv").write_text("datetime\n2025-01-02\n")
        (folder / "fills.csv").write_text("trade_date,instrument,side,filled_shares,price_cny,value,cost\n"
                                          "2025-01-02,SH600001,BUY,100,10,1000,5\n")
        (folder / "positions.csv").write_text("date,instrument,shares,value\n2025-01-02,SH600001,100,1100\n")
        (folder / "actions.csv").write_text("date,instrument,cash\n")
        url = f"/api/runs/{RUN}/mix60_40/stocks"
        self.assertEqual(json.loads(self.request(url)[1])["unrealized"], 95)
        self.assertEqual(json.loads(self.request(url + "/SH600001")[1])["events"][0]["fee"], 5)
        self.assertEqual(self.request(url + "/invalid")[0], 404)
        self.assertEqual(self.request(url.replace("mix60_40", "missing"))[0], 404)
        write_json(root / "manifest.json", dict(status="running", cases={"mix60_40": {"status": "running"}}))
        self.assertEqual(self.request(url)[0], 404)

    def test_order_pages_use_trade_date(self):
        _, folder = self.archive()
        (folder / "orders.csv").write_text("signal_date,trade_date,instrument\n"
            + "2025-01-01,2025-01-02,A\n" * 31 + "2025-01-02,2025-01-03,B\n")
        rows = results.records(RUN, "mix60_40", "orders", "2025-01-02", 2)
        self.assertEqual(rows["total"], 31)
        self.assertEqual([r["instrument"] for r in rows["rows"]], ["A"])
        self.assertEqual(results.records(RUN, "mix60_40", "orders", "2025-01-03", 1)["total"], 1)

    def test_only_completed_allowlisted_results(self):
        root, folder = self.archive()
        (folder / "positions.csv").write_text("date,instrument\n" + "2025-01-02,A\n" * 31)
        (folder / "orders.csv").symlink_to(root.resolve() / "config.json")
        self.assertEqual(self.request(f"/api/runs/{RUN}/mix60_40/orders")[0], 404)
        self.assertEqual(len(results.history()), 1)
        self.assertEqual(results.records(RUN, "mix60_40", "positions", "2025-01-03", 1)["total"], 0)
        self.assertEqual(len(results.records(RUN, "mix60_40", "positions", None, 2)["rows"]), 1)
        self.assertEqual(self.request(f"/reports/{RUN}/cases/mix60_40/report.html")[0], 404)
        # HTTP clients normalize literal dot segments before the ASGI app sees them.
        for path in ("/static/%2e%2e", "/static/secret", "/api/runs/%2e%2e/a/orders",
                     f"/api/runs/{RUN}/mix60_40/config"):
            self.assertEqual(self.request(path)[0], 404)

    def test_running_screen_protects_finished_case(self):
        root, _ = self.archive()
        with jobs.database() as db:
            key = jobs.enqueue(db, dict(name="筛选"), 10)
            db.execute("INSERT INTO screens(job,active_run) VALUES(?,?)", (key, RUN))
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
        status, _ = self.request(f"/api/runs/{RUN}/mix60_40/delete", dict(cases=["mix60_40"]))
        self.assertEqual(status, 409)
        self.assertTrue(root.exists())

    def test_bad_combination_does_not_hide_other_errors(self):
        with jobs.database() as db:
            for name in ("损坏", "失败"):
                key = jobs.enqueue(db, dict(name=name, combination=dict(snapshot="s", members=[])), 10)
                db.execute("UPDATE jobs SET status='failed',error='样本不足' WHERE id=?", (key,))
                if name == "损坏":
                    db.execute("UPDATE combinations SET result='{' WHERE job=?", (key,))
        status, body = self.request("/api/research/overview")
        self.assertEqual(status, 200)
        item, = json.loads(body)["combinations"]
        self.assertEqual((item["title"], item["error"]), ("失败", "样本不足"))

    def test_delete_requires_current_unprotected_finished_case(self):
        root, folder = self.archive()
        url = f"/api/runs/{RUN}/mix60_40/delete"
        body = {"cases": ["mix60_40"]}
        self.assertEqual(len(results.history()), 1)
        self.assertNotEqual(self.request(url)[0], 200)
        self.assertEqual(self.request(url, body, origin="https://other.test")[0], 403)
        self.assertEqual(self.request(url, {})[0], 400)
        self.assertEqual(self.request(url, {"cases": ["a", "mix60_40"]})[0], 409)
        self.assertEqual(self.request(url.replace("mix60_40", "missing"), body)[0], 404)
        results.annotate(RUN, {"favorite": True})
        self.assertEqual(self.request(url, body)[0], 409)
        results.annotate(RUN, {"favorite": False})
        write_json(root / "manifest.json", dict(status="running", cases={"mix60_40": {"status": "pending"}}))
        self.assertEqual(self.request(url, body)[0], 409)
        write_json(root / "manifest.json", dict(status="success", cases={"mix60_40": {"status": "success"}}))
        self.assertTrue(folder.exists())
        folder.rename(root / "original")
        folder.symlink_to((root / "original").resolve())
        self.assertEqual(self.request(url, body)[0], 404)
        folder.unlink()
        (root / "original").rename(folder)
        self.assertEqual(self.request(url, body)[0], 200)
        self.assertFalse(root.exists())
        self.assertEqual(results.history(), [])
        self.assertEqual(self.request(url, body)[0], 404)

    def test_failed_edit_restores_sibling_and_removed_case(self):
        root, folder = self.archive()
        cfg = results.read(root, "config.json")
        cfg["cases"]["other"] = cfg["cases"]["mix60_40"]
        write_json(root / "config.json", cfg)
        write_json(root / "manifest.json", dict(status="success",
                   cases={key: {"status": "success"} for key in cfg["cases"]}))
        # Missing sibling metrics must abort the edit without losing either case.
        (folder.parent / "other").mkdir()
        self.assertEqual(self.request(f"/api/runs/{RUN}/mix60_40/delete", {"cases": list(cfg["cases"])})[0], 404)
        self.assertEqual(results.load(RUN)[1], cfg)
        self.assertTrue((folder / "metrics.json").exists())

    def test_market_schedule_toggle(self):
        from ashare_quant.data import manager

        toggle = dict(action="schedule", enabled=True)
        self.assertEqual(self.request("/api/market", toggle)[0], 400)
        self.assertFalse(manager.SCHEDULE.exists())
        self.app = create_app(parse_args(["serve"]))
        self.assertEqual(self.request("/api/market", toggle, origin="https://other.test")[0], 403)
        for bad in (dict(action="schedule"), dict(action="schedule", enabled="yes"), toggle | {"time": "21:00"}):
            self.assertEqual(self.request("/api/market", bad)[0], 400)
        # The switch works even while the updater is offline and never queues a task.
        status, body = self.request("/api/market", toggle)
        self.assertEqual(status, 200)
        info = json.loads(body)
        self.assertTrue(info["schedule"]["enabled"])
        self.assertIsNotNone(info["schedule"]["next_run"])
        self.assertIn("required_bytes", info["disk"])
        self.assertIs(manager.read(manager.SCHEDULE)["auto_update"], True)
        self.assertFalse(manager.REQUEST.exists())
        status, body = self.request("/api/market", dict(action="schedule", enabled=False))
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["schedule"]["enabled"])
        self.assertIs(manager.read(manager.SCHEDULE)["auto_update"], False)
        self.assertIs(json.loads(self.request("/api/market")[1])["schedule"]["enabled"], False)

    def test_static_bundle_compression_and_cache_policy(self):
        import re

        with TestClient(self.app, base_url=BASE_URL) as client:
            index = client.get("/")
            self.assertEqual(index.status_code, 200)
            self.assertEqual(index.headers.get("cache-control"), "private, no-cache")
            self.assertTrue(index.headers.get("etag", "").startswith('W/"'))
            self.assertIn("accept-encoding", index.headers.get("vary", "").lower())
            index_304 = client.get("/", headers={"If-None-Match": index.headers["etag"]})
            self.assertEqual(index_304.status_code, 304)
            self.assertIn("accept-encoding", index_304.headers.get("vary", "").lower())
            self.assertEqual(client.head("/").status_code, 200)

            m_js = re.search(r'src="(/static/workbench\.js\?v=[0-9a-f]+)"', index.text)
            m_css = re.search(r'href="(/static/style\.css\?v=[0-9a-f]+)"', index.text)
            self.assertIsNotNone(m_js)
            self.assertIsNotNone(m_css)
            bundle_url, css_url = m_js.group(1), m_css.group(1)

            gz = client.get(bundle_url, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(gz.status_code, 200)
            self.assertEqual(gz.headers.get("content-encoding"), "gzip")
            self.assertEqual(gz.headers.get("cache-control"), "private, max-age=31536000, immutable")
            self.assertTrue(gz.headers.get("etag", "").startswith('W/"'))
            self.assertTrue(gz.text.startswith("'use strict';\n"))
            self.assertIn("function navigate()", gz.text)
            gz_304 = client.get(bundle_url, headers={"If-None-Match": gz.headers["etag"]})
            self.assertEqual(gz_304.status_code, 304)
            self.assertIn("accept-encoding", gz_304.headers.get("vary", "").lower())
            self.assertEqual(client.head(bundle_url).status_code, 200)

            css_gz = client.get(css_url, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(css_gz.status_code, 200)
            self.assertEqual(css_gz.headers.get("content-encoding"), "gzip")
            self.assertEqual(css_gz.headers.get("cache-control"), "private, max-age=31536000, immutable")

            raw = client.get(bundle_url, headers={"Accept-Encoding": "identity"})
            self.assertEqual(raw.status_code, 200)
            self.assertIsNone(raw.headers.get("content-encoding"))
            self.assertEqual(raw.text, gz.text)

            rejected_gz = client.get(bundle_url, headers={"Accept-Encoding": "gzip;q=0"})
            self.assertEqual(rejected_gz.status_code, 200)
            self.assertEqual(rejected_gz.text, gz.text)
            self.assertNotIn("content-encoding", rejected_gz.headers)
            for path in ("/", css_url, "/api/options", "/static/candidates.js"):
                with self.subTest(path=path):
                    response = client.get(path, headers={"Accept-Encoding": "gzip;q=0, *;q=1"})
                    self.assertEqual(response.status_code, 200)
                    self.assertNotIn("content-encoding", response.headers)

            unversioned = client.get("/static/workbench.js")
            self.assertEqual(unversioned.status_code, 200)
            self.assertEqual(unversioned.headers.get("cache-control"), "private, no-cache")

            api_resp = client.get("/api/options", headers={"Accept-Encoding": "gzip"})
            self.assertEqual(api_resp.status_code, 200)
            self.assertEqual(api_resp.headers.get("cache-control"), "private, no-store")
            self.assertEqual(api_resp.headers.get("content-encoding"), "gzip")

            report_resp = client.get("/reports/missing/cases/a/report.html")
            self.assertEqual(report_resp.headers.get("cache-control"), "private, no-store")
