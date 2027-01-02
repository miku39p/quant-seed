"""Daily research uses a published snapshot, the real queue, and the regular Qlib screen."""

import io
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from ashare_quant.cli import parse_args
from ashare_quant.data import manager, snapshot
from ashare_quant.research import lab
from ashare_quant.web import ai_config, candidates, daily, factor_ai, jobs, research_memory, screening
from ashare_quant.web.app import create_app
from ashare_quant.web.resources import Resources
from tests.test_screening import fixture
from tests.web_client import http


class DailyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(ai_config, "settings", return_value=ai_config._DEMO))
        jobs.initialize()
        self.days, source = fixture()
        self.clock = self.enterContext(patch.object(manager, "clock"))
        self.clock.return_value = datetime.fromisoformat(self.days[-1] + "T15:30:00+00:00")
        Path("snapshot/calendars/day_future.txt").write_text("\n".join([*self.days, "2025-03-06", "2025-03-07"]))
        snapshot.ROOT.mkdir(parents=True)
        Path("snapshot").rename(snapshot.current())
        self.app = create_app(parse_args(["serve"]))
        self.plan = dict(action="save", source=source, prompt="低波动", count=2, enabled=True,
                         train_days=18, holdout_days=15, rules=dict(horizon=2, holdout=True),
                         snapshot=snapshot.current().name, provider=ai_config.status())

    def request(self, body=None, expected=200, query=""):
        status, raw = http(self.app, "/api/factor/daily" + query, body)
        self.assertEqual(status, expected, raw[:300])
        return json.loads(raw)

    def publish(self):
        info = dict(version="2026-12-15", target=self.days[-1], days=len(self.days))
        data = snapshot.ROOT / info["version"]
        snapshot.current().rename(data)
        manager.save(data / "source.json", info)
        manager.save(snapshot.ROOT / "current.json", info)

    def test_overview_reviews_and_direct_access_across_pages(self):
        def reports():
            status, raw = http(self.app, "/api/research/overview")
            self.assertEqual(status, 200)
            return json.loads(raw)["reviews"]

        self.request(self.plan)
        self.publish()
        key = daily.tick(10)["id"]
        self.assertEqual(reports(), [])
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (key,))
            for i in range(11):
                db.execute("""INSERT INTO jobs(id,created,payload,label,status,stage)
                              SELECT ?,created,payload,label,'cancelled',stage FROM jobs WHERE id=?""",
                           (str(i), key))
                db.execute("""INSERT INTO daily_runs(job,fingerprint,snapshot,attempt)
                              SELECT ?,fingerprint,snapshot,? FROM daily_runs WHERE job=?""",
                           (str(i), i+2, key))
        self.assertEqual(len(reports()), 12)
        self.assertEqual(reports()[-1]["job"], key)
        self.assertNotIn("payload", reports()[-1])
        self.assertEqual(self.request(query="?job="+key)["reports"][0]["job"], key)
        self.request(dict(action="review", job=key, reviewed=True))
        self.assertEqual(len(reports()), 11)
        self.request(dict(action="archive", job=key, archived=True))
        self.assertTrue(self.request(query="?job="+key)["reports"][0]["archived"])
        self.assertEqual(len(reports()), 11)
        self.request(dict(action="review", job=key, reviewed=False))
        self.assertEqual(len(reports()), 12)

    def test_shanghai_window_and_queued_job_crossing_midnight(self):
        self.request(self.plan)
        self.publish()
        close = self.clock.return_value
        # Before the window, Shanghai midnight, Saturday, and outside calendar coverage.
        for moment in (close - timedelta(seconds=1), close + timedelta(minutes=30),
                       close + timedelta(days=3), datetime.fromisoformat("2026-12-15T15:30:00+00:00")):
            self.clock.return_value = moment
            self.assertIsNone(daily.tick(10))
        self.assertEqual(jobs.recent(), [])
        self.clock.return_value = close
        key = daily.tick(10)["id"]
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
        self.clock.return_value = close + timedelta(minutes=30)
        with patch.object(factor_ai, "propose") as generate:
            with self.assertRaisesRegex(ValueError, "已跳过自动研究"):
                jobs.worker(key)
            generate.assert_not_called()
        jobs.finish(key, "退出")
        state = self.request()
        retry = self.request(dict(action="retry", job=key, snapshot=state["snapshot"],
                                  fingerprint=state["plan"]["fingerprint"]))["id"]
        with patch.object(screening, "execute"), patch.object(factor_ai, "propose", wraps=factor_ai.propose) as generate:
            jobs.worker(retry)
            generate.assert_called_once()

    def test_unchanged_quotes_new_study_each_session_and_no_replay(self):
        self.publish()
        config = self.plan | dict(snapshot=snapshot.current().name)
        self.request(config)
        first = daily.tick(10)["id"]
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='success' WHERE id=?", (first,))
        self.clock.return_value += timedelta(days=1)
        second = daily.tick(10)["id"]
        self.assertNotEqual(first, second)
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (second,))
        with patch.object(screening, "execute"), patch.object(factor_ai, "propose", wraps=factor_ai.propose) as generate:
            jobs.worker(second)
            generate.assert_called_once()
        report, = self.request(query="?q=2025-03-06")["reports"]
        self.assertEqual((report["research_day"], report["market_end"], report["attempt"]),
                         ("2025-03-06", "2025-03-05", 1))
        self.assertEqual(report["windows"][-1]["actual_end"], "2025-03-05")
        screen = screening.records(second)
        self.assertEqual((screen["research_day"], screen["market_end"]), ("2025-03-06", "2025-03-05"))
        self.assertEqual(len(self.request(query="?q=2025-03-05")["reports"]), 2)
        jobs.initialize()
        self.request(config | dict(prompt="换一个方向"))
        self.assertEqual(daily.tick(10), dict(id=second, reused=True))
        self.clock.return_value += timedelta(days=1)
        third = daily.tick(10)["id"]
        self.assertNotIn(third, (first, second))
        self.assertEqual(len(jobs.recent()), 3)
        jobs.cancel(third)
        state = self.request()
        self.request(dict(action="retry", job=third, snapshot=state["snapshot"],
                          fingerprint=state["plan"]["fingerprint"]))
        self.assertEqual([r["attempt"] for r in self.request()["reports"]], [2, 1, 1, 1])

    def test_simultaneous_submissions_only_create_one_study(self):
        self.request(self.plan)
        self.publish()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(daily.tick, [10] * 4))
        self.assertEqual(len({result["id"] for result in results}), 1)
        self.assertEqual(sum(not result["reused"] for result in results), 1)
        self.assertEqual(len(jobs.recent()), 1)

    def test_holiday_and_missing_calendar_never_guess_or_catch_up(self):
        self.request(self.plan)
        self.publish()
        future = snapshot.current() / "calendars/day_future.txt"
        future.write_text("\n".join([*self.days, "2025-03-07", "2025-03-10"]))
        self.clock.return_value += timedelta(days=1)
        self.assertIsNone(daily.tick(10))  # Thursday omitted by the exchange calendar.
        self.clock.return_value += timedelta(days=4)
        saved = future.read_text()
        future.unlink()
        self.assertIsNone(daily.tick(10))
        future.write_text(saved)
        self.assertIn("id", daily.tick(10))
        report, = self.request()["reports"]
        self.assertEqual(report["research_day"], "2025-03-10")
        self.assertEqual(report["market_end"], self.days[-1])

    def test_manual_run_counts_for_today_and_legacy_report_dates(self):
        self.request(self.plan)
        self.publish()
        state = self.request()
        key = self.request(dict(action="run", snapshot=state["snapshot"],
                                fingerprint=state["plan"]["fingerprint"]))["id"]
        self.assertEqual(daily.tick(10), dict(id=key, reused=True))
        with jobs.database() as db:
            db.execute("""UPDATE jobs SET created=?, payload=json_set(
                       json_remove(payload,'$.market_end','$.research_day','$.study_attempt'),
                       '$.screen.windows',json(?)) WHERE id=?""",
                       (int(self.clock.return_value.timestamp()), json.dumps([dict(actual_end=self.days[-1])]), key))
        self.assertEqual(daily.tick(10), dict(id=key, reused=True))
        with patch("ashare_quant.web.relative.screen_prices"):
            report, = self.request()["reports"]
        self.assertEqual((report["research_day"], report["market_end"]), (self.days[-1], self.days[-1]))

    def test_weekend_even_with_matching_manifest_date(self):
        self.request(self.plan)
        self.publish()
        info = manager.read(snapshot.ROOT / "current.json") | dict(target="2025-03-08")
        manager.save(snapshot.ROOT / "current.json", info)
        manager.save(snapshot.current() / "source.json", info)
        self.clock.return_value = datetime.fromisoformat("2025-03-08T15:30:00+00:00")
        self.assertIsNone(daily.tick(10))
        state = self.request()
        self.assertIn("id", self.request(dict(action="run", snapshot=state["snapshot"],
                                             fingerprint=state["plan"]["fingerprint"])))

    def test_single_trigger_full_screen_and_review(self):
        self.assertIsNone(daily.tick(10))
        self.request(self.plan)
        self.assertIsNone(daily.tick(10))
        self.publish()
        with patch.object(factor_ai, "_demo", return_value=dict(items=[
            dict(title="均价", direction="high", reason="趋势", failure="反转", formula=["Mean", "$close", 3]),
            dict(title="反向", direction="low", reason="反转", failure="趋势", formula=["Mean", "$close", 3]),
        ])) as generate:
            key = daily.tick(10)["id"]
            self.assertEqual(daily.tick(10), dict(id=key, reused=True))
            self.assertEqual(len(jobs.recent()), 1)
            self.assertTrue(jobs.recent()[0]["daily"])
            self.assertEqual(self.request()["reports"][0]["status"], "queued")
            with jobs.database() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
            jobs.worker(key)
            jobs.finish(key, "退出")
            self.assertEqual(daily.tick(10)["id"], key)
            generate.assert_called_once()
        report, = self.request()["reports"]
        self.assertEqual(report["status"], "success")
        self.assertEqual((report["passed"], report["rejected"], report["review"]), (1, 1, 1), report)
        self.assertEqual(list(report["attempts"].values()), [2, 1, 1, 1, 1])
        self.assertEqual(report["windows"][0]["actual_end"], self.days[-16])
        self.assertEqual(report["windows"][1]["actual_end"], self.days[-1])
        self.assertEqual(report["items"][0]["run"], screening.records(key)["items"][0]["run"])
        self.assertEqual(lab.list_factors(), [])
        self.request(dict(action="archive", job=key, archived=True), 409)
        self.request(dict(action="review", job=key, reviewed=True))
        self.assertEqual(self.request()["reports"][0]["review"], 0)

        with jobs.database() as db:
            db.execute("UPDATE daily_runs SET reviewed=unixepoch()-91*86400")
        self.assertEqual(self.request()["reports"], [])
        self.assertEqual(self.request(query="?view=archive&q=2026-12")["counts"]["archived"], 1)
        self.assertEqual(self.request(query="?view=archive&q=2026-12")["reports"][0]["job"], key)
        self.assertEqual(len(candidates.listing()), 1)
        self.assertEqual(len(candidates.listing(include_archived=True)), 2)
        self.request(dict(action="archive", job=key, archived=False))
        self.assertEqual(len(candidates.listing()), 2)
        self.assertEqual(self.request(query="?view=reviewed")["reports"][0]["job"], key)
        self.assertEqual(daily.tick(10)["id"], key)

    def test_auto_topic_uses_standard_template_without_personal_runs(self):
        Path("runs").rename("archived")
        config = dict(self.plan, mode="auto", memory_days=30)
        del config["source"], config["prompt"]
        self.request(config | {"memory_days": 0}, 400)
        self.request(config | {"source": "invalid"}, 400)
        with patch.object(ai_config, "settings", return_value=("https://provider.invalid", "test", "model")):
            config["provider"] = ai_config.status()
            self.request(config)
            self.publish()
            key = daily.tick(10)["id"]
            with jobs.database() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
            reply = dict(topic="流动性", rationale="探索成交量变化", items=[
                dict(title="均价", direction="high", reason="趋势", failure="反转", formula=["Mean", "$close", 3])])
            with patch.object(factor_ai, "_request", return_value=reply) as request:
                jobs.worker(key)
                request.assert_called_once()
                sent = json.loads(request.call_args.args[1][1]["content"])
            self.assertEqual(sent["market"]["date"], self.days[-16])
            self.assertEqual(sent["memory"]["total"], 0)
            jobs.finish(key, "退出")
            report, = self.request()["reports"]
            self.assertEqual(report["status"], "success", report)
            self.assertEqual(report["prompt"], reply["topic"])
            self.assertEqual(candidates.listing()[0]["goal"], reply["topic"])
            self.assertEqual(screening.records(key)["plan"]["counts"], [5])
            self.assertEqual(screening.records(key)["plan"]["case"]["portfolio"]["interval"], 20)

    def test_memory_excludes_validation_and_bounds_examples(self):
        self.request(self.plan)
        self.publish()
        key = daily.tick(10)["id"]
        plan = self.request()["plan"] | dict(memory_days=30)
        screen = dict(case=plan["base"]["spec"], windows=[dict(actual_end=self.days[-16])])
        items = [dict(expression=f"Mean($close, {n})", attempts=["样本外验证"], status="rejected",
                      reason="样本外未跑赢基准", validation=dict(secret="private")) for n in range(2, 22)]
        items.append(dict(expression="$open", status="rejected", reason="第 1 段 Rank IC 胜率为 0"))
        items.append(dict(expression="$close", status="failed", reason="private error"))
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='success',payload=json_set(payload,'$.screen',json(?)) WHERE id=?",
                       (json.dumps(screen), key))
            db.execute("INSERT INTO screens(job,result) VALUES(?,?)", (key, json.dumps(items)))
        summary, seen = research_memory.summarize(plan, self.days[-16], "2025-03-06")
        self.assertEqual(summary["outcomes"], {"样本内通过": 20, "Rank IC 胜率不足": 1, "计算异常": 1})
        self.assertEqual(len(seen), 22)
        self.assertEqual(len(summary["examples"]), research_memory.MAX_EXAMPLES)
        self.assertNotIn("private", str(summary))
        self.assertNotIn("样本外", str(summary))
        for cutoff, version in ((self.days[-17], "2025-03-06"), (self.days[-16], "2027-02-01")):
            self.assertEqual(research_memory.summarize(plan, cutoff, version)[0]["total"], 0)

    def test_interrupted_job_reuses_saved_ai_result(self):
        self.request(self.plan)
        self.publish()
        key = daily.tick(10)["id"]
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
        with patch.object(screening, "prepare", side_effect=ValueError("中断")):
            with self.assertRaisesRegex(ValueError, "中断"):
                jobs.worker(key)
        with jobs.engine_lock() as lock:
            jobs.Scheduler(Resources()).dispatch(lock)
        overview = self.request()
        self.assertEqual(overview["reports"][0]["status"], "failed")
        self.assertEqual(overview["reports"][0]["generated"], 2)
        self.assertEqual(daily.tick(10)["id"], key)
        retry = dict(action="retry", job=key, fingerprint=overview["plan"]["fingerprint"],
                     snapshot=overview["snapshot"])
        new = self.request(retry)["id"]
        self.request(retry, 409)
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (new,))
        with patch.object(factor_ai, "propose") as generate, patch.object(screening, "execute"):
            jobs.worker(new)
            generate.assert_not_called()
        self.assertEqual(len(candidates.listing()), 2)
        self.assertEqual(len(jobs.recent()), 2)

    def test_source_cleanup_and_changed_model(self):
        self.request(self.plan)
        self.publish()
        key = daily.tick(10)["id"]
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (key,))
        with patch.object(ai_config, "settings", return_value=("https://provider.invalid", "test", "new")), \
                patch.object(factor_ai, "_request") as request:
            with self.assertRaisesRegex(ValueError, "模型已变更"):
                jobs.worker(key)
            request.assert_not_called()
        jobs.finish(key, "退出")
        state = self.request()
        self.assertEqual(state["reports"][0]["generated"], 0)
        Path("runs").rename("archived")
        new = self.request(dict(action="retry", job=key, fingerprint=state["plan"]["fingerprint"],
                                snapshot=state["snapshot"]))["id"]
        with jobs.database() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (new,))
        with patch.object(screening, "execute") as execute:
            jobs.worker(new)
            execute.assert_called_once()
        self.assertEqual(screening.records(new)["plan"]["source"], self.plan["source"])

    def test_validation_pause_and_market_gate(self):
        for changes in (dict(count=True), dict(train_days=1), dict(prompt=" "), dict(provider={}),
                        dict(holdout_days=-1), dict(snapshot="old"), dict(rules={"holdout": False})):
            self.request(self.plan | changes, 400)
        self.request(self.plan)
        self.publish()
        source = snapshot.current() / "source.json"
        source.rename(source.with_suffix(".tmp"))
        self.assertIsNone(daily.tick(10))
        source.with_suffix(".tmp").rename(source)
        manager.save(manager.REQUEST, dict(action="update"))
        with self.assertRaises(jobs.Busy):
            daily.tick(10)
        manager.REQUEST.unlink()
        with self.assertRaises(jobs.Busy):
            daily.tick(0)
        self.request(dict(action="pause"))
        self.assertIsNone(daily.tick(10))
        state = self.request()
        body = dict(action="run", snapshot=state["snapshot"], fingerprint=state["plan"]["fingerprint"])
        key = self.request(body)["id"]
        self.assertEqual(self.request(body)["id"], key)
        self.request(dict(action="review", job=key, reviewed=True), 409)
        jobs.cancel(key)
        self.assertEqual(self.request()["reports"][0]["status"], "cancelled")
