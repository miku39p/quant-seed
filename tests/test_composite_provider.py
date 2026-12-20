"""Offline checks for dual-source overlap validation and calendar throttling."""

import struct
import tempfile
import unittest
from contextlib import chdir
from datetime import date
from pathlib import Path
from shutil import copytree

from ashare_quant.data.providers.composite import CompositeProvider
from ashare_quant.data.providers.tushare import TushareProvider
from ashare_quant.quality import FIELDS


class CompositeProviderTests(unittest.TestCase):
    def fixture(self):
        root = Path("base")
        (root / "calendars").mkdir(parents=True)
        (root / "instruments").mkdir()
        (root / "features/sh000300").mkdir(parents=True)
        days = ["2026-12-14", "2026-12-15", "2026-12-16"]
        (root / "calendars/day.txt").write_text("\n".join(days) + "\n")
        (root / "instruments/all.txt").write_text("SH000300 2026-12-14 2026-12-16\n")
        for field in FIELDS:
            (root / "features/sh000300" / f"{field}.day.bin").write_bytes(struct.pack("<4f", 0, 1, 2, 3))
        return root

    def test_overlap_mismatch_blocks_publish(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            github = self.fixture()
            tushare = Path("tushare")
            copytree(github, tushare)
            (tushare / "features/sh000300/close.day.bin").write_bytes(struct.pack("<4f", 0, 1, 2, 30))
            provider = CompositeProvider(type("P", (), {"key": "tushare", "mode": "incremental", "name": "Tushare"})(),
                                        (type("P", (), {"key": "github", "mode": "full", "name": "GitHub"})(),),
                                        overlap_days=3)
            with self.assertRaisesRegex(ValueError, "双来源校验失败"):
                provider._compare(github, tushare, github, "github")
            self.assertEqual(provider.last_validation["mismatches"], 1)

    def test_overlap_passes_and_reports_counts(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            root = self.fixture()
            provider = CompositeProvider(type("P", (), {"key": "tushare", "mode": "incremental", "name": "Tushare"})(),
                                         (type("P", (), {"key": "github", "mode": "full", "name": "GitHub"})(),),
                                         overlap_days=3)
            result = provider._compare(root, root, root, "github")
            self.assertEqual((result["status"], result["overlap_days"], result["mismatches"]), ("passed", 3, 0))
            self.assertEqual(result["compared"], len(FIELDS) * 3)

    def test_trade_calendar_is_cached(self):
        class Client:
            calls = 0

            def call(self, api, params, fields):
                self.calls += 1
                return [{"cal_date": "20261215", "is_open": "1"}]

        client = Client()
        provider = TushareProvider(client=client, today=lambda: date(2026, 12, 15))
        self.assertEqual(provider._calendar(), ["2026-12-15"])
        self.assertEqual(provider._calendar(), ["2026-12-15"])
        self.assertEqual(client.calls, 1)
