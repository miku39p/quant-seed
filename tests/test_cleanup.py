"""Exercise actual deletion only inside temporary directories."""

import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ashare_quant.cleanup import Retention, auto_clean, clean_runs, load_retention
from ashare_quant.cli import main, parse_args


class CleanupTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(folder))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))
        self.now = datetime.now(timezone.utc)
        self.settings = Path("configs/runtime.json")
        self.settings.parent.mkdir()

    def run_dir(self, age, status="success", case="success"):
        stamp = self.now - timedelta(days=age)
        path = Path("runs") / stamp.strftime("backtest-%Y%m%dT%H%M%S%fZ")
        path.mkdir(parents=True)
        config = {"run_id": path.name, "cases": {"a": {}}}
        manifest = {"status": status, "cases": {"a": {"status": case}}}
        (path / "config.json").write_text(json.dumps(config))
        (path / "manifest.json").write_text(json.dumps(manifest))
        return path

    def test_age_and_minimum_retention(self):
        paths = [self.run_dir(age) for age in range(10, 17)]
        clean_runs(Retention(), now=self.now)
        self.assertEqual(set(Path("runs").iterdir()), set(paths[:5]))
        boundary = self.run_dir(7)
        latest = self.run_dir(1)
        clean_runs(Retention(keep_latest=1), now=self.now)
        self.assertEqual(set(Path("runs").iterdir()), {boundary, latest})

    def test_preview_and_days_override(self):
        self.run_dir(1)
        old = self.run_dir(10, "incomplete", "failed")
        self.settings.write_text('{"cleanup": {"keep_latest": 1, "days": 30}}')
        with patch("sys.argv", ["quant-seed", "clean", "--days", "7", "--dry-run"]):
            main()
        self.assertTrue(old.exists())
        self.assertIn(old.name, self.output.getvalue())
        with patch("sys.argv", ["quant-seed", "clean", "--days", "7"]):
            main()
        self.assertFalse(old.exists())
        self.assertEqual(load_retention().days, 30)

    def test_unknown_active_and_protected_runs_survive(self):
        self.run_dir(1)
        (self.run_dir(9) / ".keep").touch()
        self.run_dir(10, "running", "pending")
        self.run_dir(11, "incomplete", "running")
        (self.run_dir(12) / "manifest.json").write_text("{")
        (self.run_dir(13) / "config.json").write_text('{"run_id": "mismatch"}')
        (self.run_dir(14) / "manifest.json").unlink()
        Path("runs/legacy").mkdir()
        target = self.run_dir(15)
        outside = target.rename("external")
        target.symlink_to(outside.resolve(), target_is_directory=True)
        before = set(Path("runs").iterdir())
        clean_runs(Retention(keep_latest=1), now=self.now)
        self.assertEqual(set(Path("runs").iterdir()), before)
        self.assertTrue((outside / "manifest.json").exists())

    def test_auto_cleanup_is_opt_in(self):
        latest, old = self.run_dir(1), self.run_dir(10)
        auto_clean()
        self.assertTrue(old.exists())
        self.settings.write_text('{"cleanup": {"auto_clean": true, "keep_latest": 1}}')
        auto_clean()
        self.assertTrue(latest.exists())
        self.assertFalse(old.exists())

    def test_invalid_settings_never_delete(self):
        self.run_dir(1)
        old = self.run_dir(30)
        for value in ['"days": 0', '"days": true', '"days": 1, "days": 2',
                      '"keep_latest": 0', '"auto_clean": "true"', '"typo": 1']:
            self.settings.write_text('{"cleanup": {' + value + '}}')
            with self.subTest(value=value), self.assertRaises(ValueError):
                load_retention()
            auto_clean()
            self.assertTrue(old.exists())
        with self.assertRaises(SystemExit):
            parse_args(["clean", "--days", "-1"])

    def test_missing_and_symlinked_root(self):
        clean_runs(Retention(), dry_run=True)
        self.assertFalse(Path("runs").exists())
        Path("external").mkdir()
        Path("runs").symlink_to("external", target_is_directory=True)
        with self.assertRaises(ValueError):
            clean_runs(Retention())
