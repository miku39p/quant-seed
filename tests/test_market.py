"""Exercise real tar parsing, publication and restart without GitHub or production data."""

import hashlib
import io
import json
import struct
import tarfile
import tempfile
import threading
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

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


def metadata(blob):
    asset = dict(name=github.ARCHIVE, state="uploaded", size=len(blob),
                 digest="sha256:" + hashlib.sha256(blob).hexdigest())
    return dict(tag_name=NEW, draft=False, prerelease=False, assets=[asset])


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        jobs.initialize()
        self.old = snapshot.current()
        (self.old / "calendars").mkdir(parents=True)
        (self.old / "calendars/day.txt").write_text(OLD)
        self.blob = archive()
        self.doc = metadata(self.blob)
        self.fetch = self.enterContext(patch.object(github, "fetch", side_effect=lambda url:
            io.BytesIO(json.dumps(self.doc).encode() if url == github.LATEST else self.blob)))
        self.stop = threading.Event()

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
        self.assertEqual(self.fetch.call_count, 1)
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
        self.assertEqual(self.fetch.call_count, 4)
        (snapshot.ROOT / "current.json").unlink()
        self.assertEqual(self.job()["state"], "success")
        self.assertEqual(self.fetch.call_count, 5)
        self.assertEqual(snapshot.current(), active)

    def test_invalid_release_is_never_downloaded(self):
        for change in (dict(draft=True), dict(prerelease=True), dict(tag_name="../bad"), dict(assets=[]),
                       dict(assets=[self.doc["assets"][0] | dict(digest=None)])):
            with self.assertRaises(ValueError):
                github.release_info(self.doc | change)
        with self.assertRaises(ValueError):
            github.ReleaseRedirect().redirect_request(None, None, None, None, None, "https://example.com/")
        self.fetch.assert_not_called()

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
        self.assertEqual(self.fetch.call_count, 2)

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
