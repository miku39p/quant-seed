"""Exercise real tar parsing, publication and restart without GitHub or production data."""

import hashlib
import io
import json
import sqlite3
import struct
import tarfile
import tempfile
import threading
import unittest
from contextlib import chdir
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

from ashare_quant.cli import parse_args
from ashare_quant.config import UNIVERSES
from ashare_quant.data import manager, snapshot
from ashare_quant.data.providers import github
from ashare_quant.quality import FIELDS
from ashare_quant.web import jobs

OLD = "2026-12-14"
NEW = "2026-12-15"


def archive(extra=None, offset=0):
    entries = {
        "calendars/day.txt": f"{OLD}\n{NEW}\n".encode(),
        "calendars/day_future.txt": f"{OLD}\n{NEW}\n2026-12-16\n".encode(),
        **{f"instruments/{pool}.txt": f"SH000300 {OLD} {NEW}".encode() for pool in ["all", *UNIVERSES]},
        **{f"features/sh000300/{field}.day.bin": struct.pack("<3f", offset if field == "open" else 0, 1, 2)
           for field in FIELDS},
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in entries.items():
            item = tarfile.TarInfo("qlib_bin/" + name)
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))
        if extra:
            tar.addfile(extra)
    return buf.getvalue()


def metadata(blob, tag=NEW):
    asset = dict(name=github.ARCHIVE, state="uploaded", size=len(blob),
                 digest="sha256:" + hashlib.sha256(blob).hexdigest())
    manifest = dict(name=github.MANIFEST, state="uploaded", size=1, digest=None)
    return dict(tag_name=tag, draft=False, prerelease=False, assets=[asset, manifest])


class GitHubTransportTests(unittest.TestCase):
    def test_fetch_retries_transient_errors_and_returns_the_stream(self):
        response = io.BytesIO(b"release")
        unavailable = HTTPError(github.LATEST, 503, "Unavailable", {}, io.BytesIO())
        with patch.object(github, "build_opener") as build, patch.object(github.time, "sleep") as sleep:
            opener = build.return_value
            opener.open.side_effect = [URLError("offline"), unavailable, response]
            with github.fetch(github.LATEST) as stream:
                self.assertEqual(stream.read(), b"release")
            self.assertTrue(unavailable.closed)
            self.assertEqual(sleep.call_args_list, [call(1), call(2)])
            self.assertEqual(build.call_args_list, [call(github.ReleaseRedirect)] * 3)
            request = opener.open.call_args.args[0]
            self.assertEqual(request.full_url, github.LATEST)
            self.assertEqual(request.get_header("Accept-encoding"), "identity")

    def test_fetch_rejects_permanent_errors_and_limits_retries(self):
        for code, message, attempts in [(403, "拒绝", 1), (429, "频繁", 1), (404, "HTTP 404", 1),
                                        (502, "HTTP 502", 3), (None, "无法连接", 3)]:
            with (self.subTest(code=code), patch.object(github, "build_opener") as build,
                  patch.object(github.time, "sleep") as sleep):
                opener = build.return_value
                opener.open.side_effect = [HTTPError(github.LATEST, code, "error", {}, io.BytesIO())
                                           if code else TimeoutError() for _ in range(attempts)]
                with self.assertRaisesRegex(ValueError, message):
                    github.fetch(github.LATEST)
                self.assertEqual(opener.open.call_count, attempts)
                self.assertEqual(sleep.call_count, attempts - 1)

    def test_redirect_only_accepts_exact_https_release_hosts(self):
        def redirect(url):
            return github.ReleaseRedirect().redirect_request(Request(github.LATEST), None, 302, "", {}, url)

        for host in ("github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"):
            url = f"https://{host}/asset?token=example"
            self.assertEqual(redirect(url).full_url, url)
        for url in ("http://github.com/", "https://github.com.invalid/", "https://github.com@invalid/",
                    "https://user@github.com/", "https://github.com:8443/", "//github.com/file"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "重定向"):
                redirect(url)


class MarketFixture(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        jobs.initialize()
        self.old = snapshot.current()
        (self.old / "calendars").mkdir(parents=True)
        (self.old / "calendars/day.txt").write_text(OLD)
        self.blob = archive()
        self.doc = metadata(self.blob)
        self.target = None  # None: the manifest names the same day as the tag
        self.manifest_fields = {}
        self.fetch = self.enterContext(patch.object(github, "fetch", side_effect=self.serve))
        self.stop = threading.Event()

    def serve(self, url):
        if url == github.LATEST:
            return io.BytesIO(json.dumps(self.doc).encode())
        if url.endswith("/" + github.MANIFEST):
            return io.BytesIO(json.dumps(self.manifest()).encode())
        return io.BytesIO(self.blob)

    def manifest(self):
        fields = dict(release_tag=self.doc["tag_name"], target_trade_date=self.target or self.doc["tag_name"],
                      archive_sha256="sha256:" + hashlib.sha256(self.blob).hexdigest(),
                      archive_size_bytes=len(self.blob))
        return fields | self.manifest_fields


class MarketTests(MarketFixture):
    def job(self, action="update", reserve=0):
        with manager.lock("ready.lock"):
            manager.submit({"action": action})
            with self.assertRaises(jobs.Busy):
                manager.submit({"action": action})
            manager.process(reserve, self.stop)
        self.assertFalse(manager.REQUEST.exists())
        self.assertFalse(list(snapshot.ROOT.glob(".incoming-*")))
        return manager.status()["task"]

    def test_check_update_and_idempotent_retry(self):
        self.assertEqual(self.job("check")["latest"]["version"], NEW)
        self.assertEqual(self.fetch.call_count, 2)  # release JSON and manifest
        self.assertEqual(snapshot.current(), self.old)
        self.assertEqual(self.job()["state"], "success")
        active = snapshot.current()
        self.assertEqual(active.name, NEW)
        self.assertEqual(manager.status()["versions"], [NEW])
        self.assertFalse(self.old.exists())
        self.assertEqual(manager.read(active / "source.json"), manager.read(snapshot.ROOT / "current.json"))
        self.assertEqual(snapshot.for_run(None, dict(snapshot=OLD)), self.old)
        self.assertEqual(snapshot.for_run(None, dict(snapshot="../etc")), active)
        self.assertEqual(snapshot.for_run(self.old, dict(snapshot=NEW)), self.old)
        args = ["backtest", "--config", "test.json", "--start", OLD, "--end", NEW]
        self.assertEqual(parse_args(args).data, active)
        self.assertEqual(parse_args(args + ["--data", str(self.old)]).data, self.old)
        self.assertEqual(self.job()["stage"], "当前行情已是最新")
        self.assertEqual(self.fetch.call_count, 7)
        (snapshot.ROOT / "current.json").unlink()
        self.assertEqual(self.job()["state"], "success")
        self.assertEqual(self.fetch.call_count, 9)
        self.assertEqual(snapshot.current(), active)

    def test_truncated_state_and_pointer_recover_from_installed_snapshot(self):
        self.assertEqual(self.job()["state"], "success")
        pointer = snapshot.ROOT / "current.json"
        pointer.write_bytes(b'{"version":')
        manager.STATUS.write_bytes(b"{")
        with self.assertLogs(level="ERROR"):
            self.assertEqual(manager.read(manager.STATUS), {})
            self.assertEqual(snapshot.current().name, NEW)

    def test_short_reads_cross_disk_check_boundary(self):
        blob = b"0123456789" * 4

        class ShortReads(io.BytesIO):
            def read1(self, length):
                return self.read(3)

        release = github.Release(NEW, len(blob), hashlib.sha256(blob).hexdigest())
        with (patch.object(github, "MIB", 1), patch.object(github, "space") as space,
              patch.object(github, "fetch", return_value=ShortReads(blob))):
            github.download(release, Path("archive"), lambda *_: None, 0)
        self.assertEqual(space.call_count, 3)
        self.assertEqual(Path("archive").read_bytes(), blob)

    def test_readonly_queue_observes_live_wal(self):
        with jobs.database() as db:
            self.assertFalse(jobs.has_pending())
            jobs.enqueue(db, dict(name="待处理"), 10)
            db.commit()
            self.assertTrue(jobs.has_pending())

    def test_split_updater_reads_checkpointed_queue_without_creating_sidecars(self):
        # Simulate a read-only mount even when the test process can override chmod.
        connect = sqlite3.connect
        denied = sqlite3.OperationalError("cannot create WAL sidecars")
        denied.sqlite_errorcode = sqlite3.SQLITE_READONLY

        def readonly(uri, /, **options):
            self.assertIn("?mode=ro", uri)
            if "&immutable=1" not in uri:
                raise denied
            return connect(uri, **options)

        state = Path("state")
        for pending in (False, True):
            if pending:
                with jobs.database() as db:
                    jobs.enqueue(db, dict(name="等待回测"), 10)
            self.assertFalse(list(state.glob("jobs.db-*")))
            with patch.object(sqlite3, "connect", side_effect=readonly):
                self.assertEqual(jobs.has_pending(), pending)
            self.assertFalse(list(state.glob("jobs.db-*")))

        # An unreadable live WAL must block an update even when the main file looks idle.
        with jobs.database() as db:
            db.execute("DELETE FROM jobs")
            db.commit()
            self.assertTrue((state / "jobs.db-wal").exists())
            with patch.object(sqlite3, "connect", side_effect=readonly) as attempt:
                self.assertTrue(jobs.has_pending())
                self.assertEqual(attempt.call_count, 1)

    def test_invalid_release_is_never_downloaded(self):
        for change in (dict(draft=True), dict(prerelease=True), dict(tag_name="../bad"), dict(assets=[]),
                       dict(assets=[self.doc["assets"][0] | dict(digest=None)])):
            with self.assertRaises(ValueError):
                github.release_info(self.doc | change)
        with self.assertRaises(ValueError):
            github.ReleaseRedirect().redirect_request(None, None, None, None, None, "https://example.com/")
        self.fetch.assert_not_called()

    def test_publication_date_may_differ_from_last_trading_day(self):
        self.doc = metadata(self.blob, tag="2026-12-16")
        self.target = NEW
        self.assertEqual(self.job()["state"], "success")
        active = snapshot.current()
        self.assertEqual(active.name, "2026-12-16")
        self.assertEqual(manager.read(active / "source.json")["target"], NEW)
        self.assertEqual(snapshot.expected_end(active), NEW)
        self.assertEqual(snapshot.expected_end(self.old), OLD)
        self.assertEqual(self.job()["stage"], "当前行情已是最新")

    def test_manifest_must_match_release(self):
        for change in (dict(archive_sha256="sha256:" + "0" * 64), dict(archive_size_bytes=1),
                       dict(release_tag="2026-12-17"), dict(target_trade_date="2026-12-21"),
                       dict(target_trade_date="2026-12-15T00")):
            self.manifest_fields = change
            with self.assertRaises(ValueError):
                github.GitHubProvider().latest()
            self.assertEqual(self.job()["state"], "failed")
            self.assertEqual(snapshot.current(), self.old)
        self.manifest_fields = {}
        self.assertEqual(github.GitHubProvider().latest().target, NEW)

    def test_missing_manifest_is_never_downloaded(self):
        self.doc = self.doc | dict(assets=[self.doc["assets"][0]])
        self.assertEqual(self.job()["state"], "failed")
        self.assertEqual(snapshot.current(), self.old)
        self.assertFalse((snapshot.ROOT / NEW).exists())

    def test_publish_failure_keeps_original(self):
        save = manager.save

        def fail_pointer(path, info):
            if path == snapshot.ROOT / "current.json":
                raise OSError("disk full")
            save(path, info)

        with patch.object(manager, "save", side_effect=fail_pointer):
            self.assertEqual(self.job()["state"], "failed")
        self.assertEqual(snapshot.current(), self.old)
        self.assertEqual((self.old / "calendars/day.txt").read_text(), OLD)
        self.assertFalse((snapshot.ROOT / NEW).exists())

    def test_only_remove_managed_versions_after_activation(self):
        def prior(name, source):
            root = snapshot.ROOT / name
            root.mkdir()
            manager.save(root / "source.json", dict(version=name, source=source))
            return root

        managed = prior("2026-12-10", "github")
        custom = prior("2026-12-11", "other")
        newer = prior("2026-12-18", "github")
        extra = prior("2026-12-12", "github")
        (extra / "notes.txt").write_text("keep")
        link = snapshot.ROOT / "2026-12-13"
        link.symlink_to(newer.resolve(), target_is_directory=True)
        self.job("check")
        self.assertTrue(managed.is_dir())
        self.assertTrue(self.old.is_dir())
        self.assertEqual(self.job()["state"], "success")
        self.assertFalse(managed.exists())
        self.assertFalse(self.old.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(custom.is_dir())
        self.assertTrue(newer.is_dir())
        self.assertTrue((extra / "notes.txt").is_file())
        self.assertFalse(manager.status()["pending_cleanup"])

    def test_cleanup_failure_retries_without_download(self):
        with patch.object(manager, "retire_old", side_effect=OSError("busy")):
            task = self.job()
        self.assertIn("清理未完成", task["stage"])
        self.assertEqual(task["state"], "success")
        self.assertTrue(manager.status()["pending_cleanup"])
        self.assertEqual(snapshot.current().name, NEW)
        self.assertTrue(self.old.exists())
        self.assertEqual(self.job("cleanup")["state"], "success")
        self.assertFalse(manager.status()["pending_cleanup"])
        self.assertFalse(self.old.exists())
        self.assertEqual(self.fetch.call_count, 3)

    def test_interrupted_removal_retries_only_after_validation(self):
        with patch.object(manager, "retire_old", side_effect=OSError("busy")):
            self.job()
        close = snapshot.current() / "features/sh000300/close.day.bin"
        raw = close.read_bytes()
        close.write_bytes(b"")
        self.assertEqual(self.job("cleanup")["state"], "failed")
        self.assertTrue(self.old.exists())
        close.write_bytes(raw)
        with patch.object(manager.shutil, "rmtree", side_effect=OSError("busy")):
            with self.assertRaises(OSError):
                manager.retire_old()
        self.assertTrue(manager.status()["pending_cleanup"])
        self.assertEqual(self.job("cleanup")["state"], "success")
        self.assertFalse(manager.status()["pending_cleanup"])
        self.assertTrue(close.is_file())

    def test_failures_preserve_previous_then_retry(self):
        with jobs.engine_lock():
            self.assertEqual(self.job()["state"], "failed")
        self.assertIn("磁盘空间不足", self.job(reserve=10**18)["stage"])
        self.blob = self.blob[:-1]
        self.assertIn("SHA-256", self.job()["stage"])
        self.blob = archive(offset=2)
        self.doc = metadata(self.blob)
        self.assertIn("日历不匹配", self.job()["stage"])
        self.assertEqual(snapshot.current(), self.old)
        self.assertFalse((snapshot.ROOT / NEW).exists())
        self.blob = archive()
        self.doc = metadata(self.blob)
        self.assertEqual(self.job()["state"], "success")
        self.assertFalse(self.old.exists())

    def test_forbid_traversal_and_links(self):
        link = tarfile.TarInfo("qlib_bin/instruments/linked.txt")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        for item in (link, tarfile.TarInfo("qlib_bin/../../escape"), tarfile.TarInfo("/tmp/escape")):
            self.blob = archive(item)
            self.doc = metadata(self.blob)
            self.assertEqual(self.job()["state"], "failed")
            self.assertEqual(snapshot.current(), self.old)
        self.assertFalse((snapshot.ROOT / "escape").exists())

    def test_reject_special_duplicate_and_oversized_archive_members(self):
        for kind in (tarfile.LNKTYPE, tarfile.FIFOTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE):
            item = tarfile.TarInfo("qlib_bin/instruments/extra.txt")
            item.type, item.linkname = kind, "qlib_bin/calendars/day.txt"
            with self.subTest(kind=kind):
                self.blob = archive(item)
                self.doc = metadata(self.blob)
                self.assertEqual(self.job()["state"], "failed")
                self.assertEqual(snapshot.current(), self.old)

        duplicate = tarfile.TarInfo("qlib_bin/calendars/day.txt")
        oversized = tarfile.TarInfo("qlib_bin/instruments/extra.txt")
        oversized.size = 8 * github.MIB + 1
        for item in (duplicate, oversized):
            with self.subTest(name=item.name):
                self.blob = archive(item)
                self.doc = metadata(self.blob)
                self.assertEqual(self.job()["state"], "failed")
                self.assertEqual(snapshot.current(), self.old)
                self.assertFalse((snapshot.ROOT / NEW).exists())

    def test_restart_discards_partial_work_only(self):
        partial = snapshot.ROOT / ".incoming-abcdefgh"
        partial.mkdir()
        with manager.lock("ready.lock"):
            manager.submit(dict(action="update"))
        self.stop.set()
        manager.worker(0, self.stop)
        self.assertFalse(partial.exists())
        self.assertFalse(manager.REQUEST.exists())
        self.assertEqual(manager.status()["task"]["state"], "failed")
        self.assertTrue(self.old.is_dir())
        self.fetch.assert_not_called()

    def test_refuse_unrelated_target_and_calendar_rewrite(self):
        (self.old / "calendars/day.txt").write_text("2026-12-11")
        self.assertIn("延续", self.job()["stage"])
        target = snapshot.ROOT / NEW
        target.mkdir()
        self.assertIn("未覆盖", self.job()["stage"])
        self.assertEqual(snapshot.current(), self.old)


class ScheduleTests(MarketFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(manager.shutil, "disk_usage", return_value=SimpleNamespace(free=4 * 1024**3)))
        manager.STATE.mkdir(parents=True, exist_ok=True)
        manager.save(manager.SCHEDULE, dict(auto_update=True))

    def at(self, text):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo("Asia/Shanghai"))

    def tick(self, text, reserve=0):
        with manager.lock("ready.lock"), patch.object(manager, "clock", return_value=self.at(text)):
            manager.schedule_tick(reserve, self.stop)
        return manager.read(manager.SCHEDULE), manager.read(manager.STATUS)

    def test_defaults_and_saved_switch(self):
        manager.SCHEDULE.unlink()
        info = manager.schedule()
        self.assertEqual((info["enabled"], info["time"], info["timezone"], info["retry_count"],
                          info["retry_interval_minutes"], info["next_run"]),
                         (False, "22:00", "Asia/Shanghai", 1, 60, None))
        Path("configs").mkdir()
        Path("configs/runtime.json").write_text('{"market":{"auto_update":true,"update_time":"21:30"}}')
        self.assertTrue(manager.schedule()["enabled"])
        self.assertEqual(manager.schedule()["time"], "21:30")
        manager.set_schedule(dict(action="schedule", enabled=False))
        self.assertFalse(manager.schedule()["enabled"])
        self.assertIs(manager.read(manager.SCHEDULE)["auto_update"], False)
        self.assertIn('"auto_update":true', Path("configs/runtime.json").read_text())
        for bad in ('{"market":{"update_time":"25:00"}}', '{"market":{"auto_update":1}}',
                    '{"market":{"timezone":"Mars/Base"}}', '{"market":{"retry_count":-1}}', '{"market":{"x":1}}'):
            Path("configs/runtime.json").write_text(bad)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                manager.schedule()

    def test_before_window_and_successful_install(self):
        plan, task = self.tick("2026-12-18T21:59")
        self.assertEqual(plan, dict(auto_update=True))
        self.fetch.assert_not_called()
        plan, task = self.tick("2026-12-18T22:00")
        self.assertEqual((task["trigger"], task["state"], task["stage"]), ("auto", "success", "新快照已启用"))
        self.assertTrue(plan["done"])
        self.assertEqual(plan["last_auto"]["stage"], "新快照已启用")
        self.assertEqual(snapshot.current().name, NEW)
        self.tick("2026-12-18T23:00")
        self.assertEqual(self.fetch.call_count, 3)
        self.assertFalse(manager.REQUEST.exists())

    def test_no_new_release_retries_once_after_an_hour(self):
        self.doc["tag_name"] = OLD
        plan, task = self.tick("2026-12-18T22:00")
        self.assertEqual(task["stage"], "当前行情已是最新")
        self.assertFalse(plan.get("done"))
        self.tick("2026-12-18T22:30")
        self.assertEqual(self.fetch.call_count, 2)
        plan, task = self.tick("2026-12-18T23:00")
        self.assertEqual(self.fetch.call_count, 4)
        self.assertTrue(plan["done"])
        self.assertEqual(plan["last_auto"]["attempt"], 2)
        self.tick("2026-12-18T23:59")
        self.assertEqual(self.fetch.call_count, 4)
        plan, _ = self.tick("2026-12-19T10:00")
        self.assertEqual(self.fetch.call_count, 4)
        self.tick("2026-12-19T22:00")
        self.assertEqual(self.fetch.call_count, 6)

    def test_retry_installs_late_release(self):
        self.doc["tag_name"] = OLD
        self.tick("2026-12-18T22:00")
        self.doc["tag_name"] = NEW
        plan, task = self.tick("2026-12-18T23:00")
        self.assertEqual(task["stage"], "新快照已启用")
        self.assertTrue(plan["done"])

    def test_late_start_catches_up_only_within_window(self):
        self.doc["tag_name"] = OLD
        self.tick("2026-12-18T10:00")
        self.fetch.assert_not_called()
        plan, _ = self.tick("2026-12-18T22:20")
        self.assertEqual(self.fetch.call_count, 2)
        self.tick("2026-12-18T23:10")
        self.assertEqual(self.fetch.call_count, 2)
        self.tick("2026-12-18T23:20")
        self.assertEqual(self.fetch.call_count, 4)
        manager.STATE.mkdir(parents=True, exist_ok=True)
        manager.save(manager.SCHEDULE, dict(auto_update=True))
        self.tick("2026-12-20T23:30")
        self.assertEqual(self.fetch.call_count, 6)
        # The retry would fall after midnight, outside today's window.
        self.tick("2026-12-20T23:59")
        self.assertEqual(self.fetch.call_count, 6)
        manager.STATE.mkdir(parents=True, exist_ok=True)
        manager.save(manager.SCHEDULE, dict(auto_update=True))
        self.tick("2026-12-21T00:10")
        self.assertEqual(self.fetch.call_count, 6)

    def test_timezone_is_asia_shanghai(self):
        from datetime import datetime, timezone
        self.doc["tag_name"] = OLD
        with manager.lock("ready.lock"):
            # 13:59 UTC is 21:59 in Shanghai, 14:00 UTC is 22:00.
            manager.schedule_tick(0, self.stop, datetime(2026, 12, 18, 13, 59, tzinfo=timezone.utc))
            self.fetch.assert_not_called()
            manager.schedule_tick(0, self.stop, datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc))
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(manager.read(manager.SCHEDULE)["day"], "2026-12-18")

    def test_network_failure_retries(self):
        self.fetch.side_effect = ValueError("无法连接 GitHub，请检查网络后重试")
        plan, task = self.tick("2026-12-18T22:00")
        self.assertEqual((task["state"], plan["last_auto"]["state"]), ("failed", "failed"))
        self.assertFalse(plan.get("done"))
        self.fetch.side_effect = self.serve
        plan, task = self.tick("2026-12-18T23:00")
        self.assertEqual(task["stage"], "新快照已启用")

    def test_pending_backtest_defers_without_running(self):
        from ashare_quant import runtime
        with patch.object(runtime, "has_pending_jobs", return_value=True):
            plan, task = self.tick("2026-12-18T22:00")
            self.assertEqual(plan["last_auto"]["state"], "deferred")
            self.assertIn("推迟", plan["last_auto"]["stage"])
            self.assertEqual(task, {})
            plan, _ = self.tick("2026-12-18T23:00")
            self.assertTrue(plan["done"])
            self.assertIn("不再重试", plan["last_auto"]["stage"])
        self.fetch.assert_not_called()
        self.assertEqual(snapshot.current(), self.old)

    def test_low_disk_skips_without_download(self):
        plan, task = self.tick("2026-12-18T22:00", reserve=10**18)
        self.assertTrue(plan["done"])
        self.assertEqual(plan["last_auto"]["state"], "skipped")
        self.assertIn("磁盘空间不足，已跳过定时更新", plan["last_auto"]["stage"])
        self.assertEqual(task, {})
        self.fetch.assert_not_called()
        self.tick("2026-12-18T23:00")
        self.fetch.assert_not_called()

    def test_manual_install_today_skips_schedule(self):
        with manager.lock("ready.lock"), patch.object(manager, "clock", return_value=self.at("2026-12-18T11:00")):
            manager.submit({"action": "update"})
            manager.process(0, self.stop)
        self.assertEqual(manager.read(manager.STATUS)["trigger"], "manual")
        plan, _ = self.tick("2026-12-18T22:00")
        self.assertTrue(plan["done"])
        self.assertEqual(plan["last_auto"]["state"], "skipped")
        self.assertEqual(self.fetch.call_count, 3)

    def test_overnight_install_does_not_skip_next_day(self):
        with manager.lock("ready.lock"), patch.object(manager, "clock", return_value=self.at("2026-12-17T23:58")):
            manager.submit({"action": "update"})
        with patch.object(manager, "clock", return_value=self.at("2026-12-18T00:10")):
            manager.process(0, self.stop)
        plan, _ = self.tick("2026-12-18T22:00")
        self.assertNotEqual(plan["last_auto"]["state"], "skipped")
        self.assertEqual(self.fetch.call_count, 5)

    def test_manual_check_keeps_last_auto_result(self):
        self.doc["tag_name"] = OLD
        self.tick("2026-12-18T22:00")
        with manager.lock("ready.lock"):
            manager.submit({"action": "check"})
            manager.process(0, self.stop)
        info = manager.status()
        self.assertEqual(info["task"]["trigger"], "manual")
        self.assertEqual(info["schedule"]["last_run"]["stage"], "当前行情已是最新")

    def test_disabled_or_pending_request_does_nothing(self):
        manager.save(manager.SCHEDULE, dict(auto_update=False))
        self.tick("2026-12-18T22:00")
        self.fetch.assert_not_called()
        manager.STATE.mkdir(parents=True, exist_ok=True)
        manager.save(manager.SCHEDULE, dict(auto_update=True))
        manager.save(manager.REQUEST, dict(action="check"))
        self.tick("2026-12-18T22:00")
        self.fetch.assert_not_called()
        self.assertTrue(manager.REQUEST.exists())

    def test_disk_estimate_sources_and_warning(self):
        disk = manager.status()["disk"]
        self.assertEqual((disk["basis"], disk["estimated"], disk["archive_bytes"]), ("fallback", True, 600 * 1024**2))
        self.assertEqual(disk["required_bytes"], github.required_space(600 * 1024**2, disk["reserve_bytes"]))
        manager.save(snapshot.ROOT / "current.json", dict(version=OLD, size=100 * 1024**2))
        disk = manager.status()["disk"]
        self.assertEqual((disk["basis"], disk["estimated"], disk["archive_bytes"]), ("local", False, 100 * 1024**2))
        manager.save(manager.STATUS, dict(latest=dict(version=NEW, size=200 * 1024**2)))
        required = (500 + 1024) * 1024**2
        with patch.object(manager.shutil, "disk_usage", return_value=SimpleNamespace(free=required)):
            disk = manager.status()["disk"]
        self.assertEqual((disk["basis"], disk["archive_bytes"]), ("latest", 200 * 1024**2))
        self.assertEqual(disk["required_bytes"], 200 * 1024**2 * 5 // 2 + disk["reserve_bytes"])
        self.assertTrue(disk["enough"])
        self.assertIsNone(disk["warning"])
        with patch.object(manager.shutil, "disk_usage", return_value=SimpleNamespace(free=required - 1)):
            disk = manager.status()["disk"]
        self.assertFalse(disk["enough"])
        self.assertIn("磁盘空间不足", disk["warning"])

    def test_pinned_server_pauses_external_worker_without_consuming_retry(self):
        with manager.local_worker(self.old, 0):
            self.assertFalse(manager.status(self.old)["schedule"]["enabled"])
            plan, task = self.tick("2026-12-18T22:00")
            self.assertEqual((plan, task), (dict(auto_update=True), {}))
            self.fetch.assert_not_called()
            self.assertTrue(self.old.is_dir())
        plan, _ = self.tick("2026-12-18T22:01")
        self.assertEqual(plan["last_auto"]["attempt"], 1)
        self.assertEqual(snapshot.current().name, NEW)

    def test_pin_during_download_prevents_retirement(self):
        fetch = self.fetch.side_effect

        def pin_before_install(url):
            if url.endswith(github.ARCHIVE):
                self.enterContext(manager.local_worker(self.old, 0))
            return fetch(url)

        self.fetch.side_effect = pin_before_install
        plan, task = self.tick("2026-12-18T22:00")
        self.assertTrue(plan["done"])
        self.assertEqual(task["stage"], "新快照已启用，旧行情清理未完成")
        self.assertTrue(self.old.is_dir())
        self.assertTrue(manager.status()["pending_cleanup"])

    def test_switch_and_schedule_share_submission_lock(self):
        with manager.lock("submit.lock"):
            plan, task = self.tick("2026-12-18T22:00")
        self.assertEqual((plan, task), (dict(auto_update=True), {}))
        self.fetch.assert_not_called()
        manager.set_schedule(dict(action="schedule", enabled=False))
        self.tick("2026-12-18T22:01")
        self.fetch.assert_not_called()

    def test_disable_during_download_survives_completion(self):
        self.doc["tag_name"] = OLD

        def disable(url):
            result = manager.set_schedule(dict(action="schedule", enabled=False))
            self.assertFalse(result["schedule"]["enabled"])
            return self.serve(url)

        self.fetch.side_effect = disable
        plan, task = self.tick("2026-12-18T22:00")
        self.assertEqual(task["stage"], "当前行情已是最新")
        self.assertFalse(plan["auto_update"])
        self.assertEqual(plan["last_auto"]["attempt"], 1)
        self.tick("2026-12-18T23:00")
        self.assertEqual(self.fetch.call_count, 2)

    def test_next_run_respects_end_of_retry_window(self):
        Path("configs").mkdir()
        Path("configs/runtime.json").write_text('{"market":{"update_time":"18:00"}}')
        self.doc["tag_name"] = OLD
        self.tick("2026-12-18T18:00")
        for hour, expected in (("18:30", "2026-12-18T19:00"), ("19:30", "2026-12-18T19:30"),
                               ("20:00", "2026-12-19T18:00"), ("21:00", "2026-12-19T18:00")):
            with self.subTest(hour=hour), patch.object(manager, "clock", return_value=self.at("2026-12-18T" + hour)):
                self.assertEqual(manager.schedule()["next_run"], manager.iso(self.at(expected)))
        self.tick("2026-12-18T21:00")
        self.assertEqual(self.fetch.call_count, 2)

    def test_schedule_failure_logged_once_and_manual_check_still_runs(self):
        with patch.object(self.stop, "wait", side_effect=[False, False, False, True]), \
                patch.object(manager, "schedule_tick") as tick, \
                self.assertLogs(level="ERROR") as logs:
            def fail(*_):
                if tick.call_count == 2:
                    manager.submit({"action": "check"})
                raise ValueError("bad plan")

            tick.side_effect = fail
            manager.worker(0, self.stop)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("行情自动更新调度异常", logs.output[0])
        self.assertEqual(manager.read(manager.STATUS)["state"], "success")
