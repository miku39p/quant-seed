"""Snapshot calendar alignment, missing data and safe paths."""

import tempfile
import unittest
from pathlib import Path

import numpy as np

from ashare_quant.quality import FIELDS, scan


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("calendars", "instruments", "features/sh600001", "features/sh000300"):
            (self.data / folder).mkdir(parents=True)
        self.days = [f"2025-01-0{i}" for i in range(6, 10)]
        (self.data / "calendars/day.txt").write_text("\n".join(self.days))
        self.pool = self.data / "instruments/csi300.txt"
        self.pool.write_text("SH600001 2025-01-06 2025-01-09\nSH600001 2025-01-08 2025-01-08\n")
        (self.data / "instruments/all.txt").write_text("SH600001 2025-01-06 2025-01-08\n")
        self.query = dict(universe="csi300", start=self.days[1], end=self.days[3])
        self.write("close", [0, 0, 1, 1, 1], "sh000300")
        for field in FIELDS:
            self.write(field, [0, 1, 1, 1, 1])

    def write(self, field, values, code="sh600001"):
        np.asarray(values, dtype="<f4").tofile(self.data / f"features/{code}/{field}.day.bin")

    def test_selected_benchmark_detail(self):
        (self.data / "features/sh000905").mkdir()
        self.write("close", [0, 1, 1, np.nan, 1], "sh000905")
        query = dict(self.query, benchmark="SH000905")
        summary = scan(self.data, query)
        self.assertEqual(summary["benchmark"], "SH000905")
        self.assertEqual(summary["issues"]["benchmark"]["samples"][0]["code"], "SH000905")
        query.update(issue="benchmark", code="SH000905")
        self.assertEqual(scan(self.data, query)["records"][0]["date"], self.days[2])
        with self.assertRaises(ValueError):
            scan(self.data, dict(query, code="SH000300"))

    def test_snapshot_offsets_and_history(self):
        self.write("close", [2, 2])
        self.write("factor", [0, 1, 1.01, 1, np.nan])
        self.write("volume", [0, 0, 0, np.inf, 1])
        result = scan(self.data, self.query)
        self.assertEqual((result["stocks"], result["expected"], result["valid_close"]), (1, 3, 1))
        issues = result["issues"]
        for name in ("duplicate", "inside_close", "outside_close", "range", "factor", "jump", "fall", "benchmark"):
            self.assertEqual(issues[name]["count"], 1, name)
        self.assertEqual(issues["volume"]["count"], 2)
        self.assertEqual(issues["benchmark"]["samples"][0]["first"], self.days[0])
        self.assertEqual(issues["jump"]["samples"][0]["first"], self.days[1])
        self.assertEqual(issues["outside_close"]["samples"][0]["first"], self.days[3])

    def test_detail_returns_only_affected_dates_and_distinguishes_values(self):
        self.write("high", [0, 1, np.nan, 1, 0])
        self.write("volume", [0, 1, np.inf, 1, 1])
        result = scan(self.data, self.query)["issues"]["high"]
        self.assertEqual((result["count"], result["days"], result["missing"]), (2, 2, 1))
        self.assertEqual(result["samples"][0]["missing"], 1)
        query = dict(self.query, issue="high", code="SH600001")
        rows = scan(self.data, query)["records"]
        self.assertEqual([r["date"] for r in rows], [self.days[1], self.days[3]])
        self.assertIsNone(rows[0]["fields"]["high"])
        self.assertEqual(rows[0]["fields"]["volume"], "∞")
        self.assertEqual(rows[1]["fields"]["high"], 0)
        self.assertTrue(rows[1]["outside"])
        for change in ({"code": "../all"}, {"code": "SH600002"}, {"issue": "bad"}, {"code": []}):
            with self.assertRaises(ValueError):
                scan(self.data, query | change)

    def test_shared_dates_and_more_than_twelve_stocks(self):
        self.pool.write_text("".join(f"SH{600010+i} 2025-01-07 2025-01-08\n" for i in range(14)))
        issues = scan(self.data, self.query)["issues"]
        self.assertEqual(len(issues["high"]["samples"]), 14)
        self.assertEqual((issues["high"]["count"], issues["high"]["days"]), (28, 2))
        rows = scan(self.data, dict(self.query, issue="high", code="SH600023"))["records"]
        self.assertEqual(len(rows), 2)
        for name, code in (("benchmark", "SH000300"), ("empty", "csi300"), ("size", "csi300")):
            rows = scan(self.data, dict(self.query, issue=name, code=code))["records"]
            self.assertEqual(len(rows), issues[name]["count"])
            self.assertEqual(rows[0]["date"], issues[name]["samples"][0]["first"])

    def test_first_day_and_absent_members(self):
        result = scan(self.data, self.query | dict(start=self.days[0], end=self.days[0]))
        self.assertFalse(result["has_previous"])
        self.assertNotIn("jump", result["issues"])
        self.pool.write_text("SH600001 2025-01-06 2025-01-06\n")
        result = scan(self.data, self.query)
        self.assertEqual(result["expected"], 0)
        self.assertEqual(result["issues"]["empty"]["count"], 3)

    def test_invalid_files_and_calendar(self):
        path = self.data / "features/sh600001/open.day.bin"
        for offset in (0.5, -1, 4, np.inf):
            self.write("open", [offset, 1])
            with self.assertRaisesRegex(ValueError, "不匹配"):
                scan(self.data, self.query)
        path.unlink()
        path.symlink_to("close.day.bin")
        with self.assertRaisesRegex(ValueError, "符号链接"):
            scan(self.data, self.query)
        self.pool.write_text("../bad 2025-01-06 2025-01-08")
        with self.assertRaisesRegex(ValueError, "清单第 1 行"):
            scan(self.data, self.query)
        (self.data / "calendars/day.txt").write_text("2025-01-06\n2025-01-06")
        with self.assertRaisesRegex(ValueError, "严格递增"):
            scan(self.data, self.query)
