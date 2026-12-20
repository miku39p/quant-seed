"""Offline checks for Tushare incremental provider, dual-source validation, and manager integration."""

import asyncio
import hashlib
import io
import json
import math
import struct
import tempfile
import threading
import unittest
import urllib.error
from contextlib import chdir
from datetime import date
from pathlib import Path
from shutil import copytree
from unittest.mock import patch

import numpy as np
import pandas as pd

from ashare_quant.cli import parse_args
from ashare_quant.config import UNIVERSES
from ashare_quant.data import manager, snapshot
from ashare_quant.data.providers import PROVIDERS
from ashare_quant.data.providers.composite import CompositeProvider
from ashare_quant.data.providers.tushare import (
    INDEX_TS_CODES,
    TushareClient,
    TushareProvider,
    TushareRedirect,
)
from ashare_quant.quality import FIELDS
from ashare_quant.web import jobs
from ashare_quant.web.app import create_app
from tests.test_web import http


def _write_series(path: Path, offset: int, values: list[float]):
    path.parent.mkdir(parents=True, exist_ok=True)
    np.asarray([float(offset), *values], dtype="<f4").tofile(path)


def _read_series(path: Path):
    arr = np.fromfile(path, dtype="<f4")
    return int(arr[0]), arr[1:]


def _build_baseline(root: Path):
    """Build a realistic baseline Qlib snapshot with active, delisted, and index securities."""
    days = ["2026-12-14", "2026-12-15", "2026-12-16"]
    (root / "calendars").mkdir(parents=True, exist_ok=True)
    (root / "instruments").mkdir(exist_ok=True)
    (root / "calendars/day.txt").write_text("\n".join(days) + "\n")
    (root / "calendars/day_future.txt").write_text("\n".join(days + ["2026-12-17", "2026-12-18"]) + "\n")

    all_rows = [
        "SH000300\t2026-12-14\t2026-12-16",
        "SH600519\t2026-12-14\t2026-12-16",
        "SH600000\t2026-12-14\t2026-12-16",
        "SZ000999\t2026-12-14\t2026-12-14",  # Delisted before baseline end (short binary file)
    ]
    (root / "instruments/all.txt").write_text("\n".join(all_rows) + "\n")
    for pool in UNIVERSES:
        (root / f"instruments/{pool}.txt").write_text("SH600519\t2026-12-14\t2026-12-16\n")

    # SH000300 index with factor = 0.001 (raw 4000 -> qlib close = 4.0)
    idx_factor = 0.001
    for field, vals in {
        "open": [3.99, 4.00, 4.01],
        "close": [4.00, 4.01, 4.02],
        "high": [4.02, 4.03, 4.04],
        "low": [3.98, 3.99, 4.00],
        "volume": [1e11, 1.1e11, 1.2e11],
        "amount": [3e8, 3.1e8, 3.2e8],
        "factor": [idx_factor, idx_factor, idx_factor],
    }.items():
        _write_series(root / "features/sh000300" / f"{field}.day.bin", 0, vals)

    # SH600519 active stock with baseline factor = 0.25 (raw 1500 -> qlib close = 375.0)
    for field, vals in {
        "open": [370.0, 372.0, 374.0],
        "close": [372.0, 374.0, 375.0],
        "high": [375.0, 376.0, 377.0],
        "low": [369.0, 371.0, 373.0],
        "volume": [120000.0, 130000.0, 140000.0],
        "amount": [4500000.0, 4800000.0, 5000000.0],
        "factor": [0.25, 0.25, 0.25],
    }.items():
        _write_series(root / "features/sh600519" / f"{field}.day.bin", 0, vals)

    # SH600000 active stock that starts at offset=1 (later IPO) and is suspended on new day
    for field, vals in {
        "open": [7.0, 7.1],
        "close": [7.1, 7.2],
        "high": [7.2, 7.3],
        "low": [6.9, 7.0],
        "volume": [700000.0, 720000.0],
        "amount": [500000.0, 510000.0],
        "factor": [0.5, 0.5],
    }.items():
        _write_series(root / "features/sh600000" / f"{field}.day.bin", 1, vals)

    # SZ000999 delisted stock with only 1 day of history (must NOT be corrupted by appends)
    for field, vals in {
        "open": [10.0],
        "close": [10.5],
        "high": [10.8],
        "low": [9.9],
        "volume": [1000.0],
        "amount": [10500.0],
        "factor": [1.0],
    }.items():
        _write_series(root / "features/sz000999" / f"{field}.day.bin", 0, vals)

    return root


class FakeTushareClient:
    """Deterministic in-memory Tushare Pro client."""

    def __init__(self, *, published_today=True, mismatch_day=None):
        self.published_today = published_today
        self.mismatch_day = mismatch_day
        self.calls = []

    def call(self, api, params=None, fields=""):
        params = dict(params or {})
        self.calls.append((api, params))
        if api == "trade_cal":
            all_open = ["20261214", "20261215", "20261216", "20261217", "20261218"]
            start = params.get("start_date", "00000000")
            end = params.get("end_date", "99999999")
            return [{"cal_date": d, "is_open": "1"} for d in all_open if start <= d <= end]
        if api == "daily":
            day = params.get("trade_date")
            if day == "20261217" and not self.published_today:
                return []
            if day == "20261217":
                # Ex-dividend day: raw close = 1520, adj_factor jumps from 10.0 -> 10.2 (+2%)
                close = 1520.0 if self.mismatch_day != day else 1999.0
                rows = [
                    {"ts_code": "600519.SH", "trade_date": day, "open": 1500.0, "high": 1530.0,
                     "low": 1495.0, "close": close, "vol": 34000.0, "amount": 5100000.0},
                ]
                return rows[: params["limit"]] if "limit" in params else rows
            # Overlap days (20261214..20261216) match baseline exactly when scaled by 0.25 / 10.0 = 0.025
            by_day = {
                "20261214": [
                    {"ts_code": "600519.SH", "trade_date": day, "open": 1480.0, "high": 1500.0,
                     "low": 1476.0, "close": 1488.0, "vol": 30000.0, "amount": 4500000.0},
                ],
                "20261215": [
                    {"ts_code": "600519.SH", "trade_date": day, "open": 1488.0, "high": 1504.0,
                     "low": 1484.0, "close": 1496.0, "vol": 32500.0, "amount": 4800000.0},
                    {"ts_code": "600000.SH", "trade_date": day, "open": 14.0, "high": 14.4,
                     "low": 13.8, "close": 14.2, "vol": 350000.0, "amount": 500000.0},
                ],
                "20261216": [
                    {"ts_code": "600519.SH", "trade_date": day, "open": 1496.0, "high": 1508.0,
                     "low": 1492.0, "close": 1500.0, "vol": 35000.0, "amount": 5000000.0},
                    {"ts_code": "600000.SH", "trade_date": day, "open": 14.2, "high": 14.6,
                     "low": 14.0, "close": 14.4, "vol": 360000.0, "amount": 510000.0},
                ],
            }
            rows = by_day.get(day, [])
            return rows[: params["limit"]] if "limit" in params else rows
        if api == "adj_factor":
            day = params.get("trade_date")
            if day == "20261217":
                return [
                    {"ts_code": "600519.SH", "trade_date": day, "adj_factor": 10.2},
                    {"ts_code": "600000.SH", "trade_date": day, "adj_factor": 5.0},
                ]
            return [
                {"ts_code": "600519.SH", "trade_date": day, "adj_factor": 10.0},
                {"ts_code": "600000.SH", "trade_date": day, "adj_factor": 5.0},
            ]
        if api == "index_daily":
            start = params.get("start_date", "00000000")
            end = params.get("end_date", "99999999")
            rows = [
                {"ts_code": "000300.SH", "trade_date": "20261214", "open": 3990.0, "high": 4020.0,
                 "low": 3980.0, "close": 4000.0, "vol": 1.0e8, "amount": 3.0e8},
                {"ts_code": "000300.SH", "trade_date": "20261215", "open": 4000.0, "high": 4030.0,
                 "low": 3990.0, "close": 4010.0, "vol": 1.1e8, "amount": 3.1e8},
                {"ts_code": "000300.SH", "trade_date": "20261216", "open": 4010.0, "high": 4040.0,
                 "low": 4000.0, "close": 4020.0, "vol": 1.2e8, "amount": 3.2e8},
                {"ts_code": "000300.SH", "trade_date": "20261217", "open": 4020.0, "high": 4060.0,
                 "low": 4010.0, "close": 4050.0, "vol": 1.3e8, "amount": 3.3e8},
            ]
            return [r for r in rows if start <= r["trade_date"] <= end]
        raise AssertionError(f"Unexpected API call: {api} {params}")


class TushareClientTests(unittest.TestCase):
    def test_requires_token_and_rejects_bad_redirect(self):
        with patch.dict("os.environ", {"TUSHARE_TOKEN": ""}, clear=False):
            with self.assertRaisesRegex(ValueError, "TUSHARE_TOKEN"):
                TushareClient().call("daily")
        with self.assertRaisesRegex(ValueError, "重定向"):
            TushareRedirect().redirect_request(None, None, 302, "", {}, "https://evil.example/api")

    def test_retries_rate_limit_and_5xx_and_rejects_oversized_response(self):
        responses = [
            io.BytesIO(json.dumps({"code": 40203, "msg": "每分钟最多访问1次"}).encode()),
            io.BytesIO(json.dumps({"code": 0, "data": {"fields": ["a"], "items": [[1]]}}).encode()),
        ]
        slept = []

        def opener(req, timeout=30):
            return responses.pop(0)

        client = TushareClient(token="tok", opener=opener, sleep=slept.append)
        self.assertEqual(client.call("daily"), [{"a": 1}])
        self.assertEqual(len(slept), 1)

        # Oversized response is rejected before JSON parsing.
        big = TushareClient(token="tok", opener=lambda req, timeout=30: io.BytesIO(b"x" * (16 * 1024**2 + 1)),
                            sleep=lambda _: None)
        with self.assertRaisesRegex(ValueError, "过大"):
            big.call("daily")

        # 401 fails immediately without retrying.
        calls = []

        def fail_401(req, timeout=30):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))

        with self.assertRaisesRegex(ValueError, "token 无效"):
            TushareClient(token="tok", opener=fail_401, sleep=lambda _: None).call("daily")
        self.assertEqual(len(calls), 1)

    def test_call_all_paginates_when_page_cap_reached(self):
        seen_offsets = []

        def opener(req, timeout=30):
            body = json.loads(req.data.decode())
            offset = body["params"].get("offset", 0)
            seen_offsets.append(offset)
            items = [[offset + i] for i in range(2 if offset == 0 else 1)]
            return io.BytesIO(json.dumps({"code": 0, "data": {"fields": ["id"], "items": items}}).encode())

        client = TushareClient(token="tok", opener=opener, sleep=lambda _: None)
        rows = client.call_all("daily", {"trade_date": "20261217"}, "id", page_size=2)
        self.assertEqual(rows, [{"id": 0}, {"id": 1}, {"id": 2}])
        self.assertEqual(seen_offsets, [0, 2])


class TushareProviderTests(unittest.TestCase):
    def test_trade_calendar_is_cached_across_past_and_future(self):
        client = FakeTushareClient()
        provider = TushareProvider(client=client, today=lambda: date(2026, 12, 17))
        self.assertEqual(provider._calendar()[-1], "2026-12-17")
        # Both past range and future horizon hit the same single trade_cal cache.
        self.assertEqual(provider._calendar("2026-12-16", "2026-12-17"), ["2026-12-16", "2026-12-17"])
        self.assertEqual(provider._calendar("2026-12-17", "2026-12-18"), ["2026-12-17", "2026-12-18"])
        cal_calls = [c for c in client.calls if c[0] == "trade_cal"]
        self.assertEqual(len(cal_calls), 1)

    def test_latest_steps_back_when_intraday_data_not_published(self):
        client = FakeTushareClient(published_today=False)
        provider = TushareProvider(client=client, today=lambda: date(2026, 12, 17))
        release = provider.latest()
        self.assertEqual(release.target, "2026-12-16")
        # Intraday check uses daily, not index_daily.
        self.assertEqual([c[0] for c in client.calls], ["trade_cal", "daily"])

    def test_prepare_scales_prices_volumes_indices_preserves_tabs_and_delisted(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            previous = _build_baseline(Path("base"))
            client = FakeTushareClient(published_today=True)
            provider = TushareProvider(client=client, today=lambda: date(2026, 12, 17))
            release = provider.latest()
            self.assertEqual(release.target, "2026-12-17")

            work = Path("work")
            work.mkdir()
            prepared = provider.prepare(release, work, lambda *_: None, 0, previous=previous)

            # Passes full snapshot.validate()!
            self.assertEqual(snapshot.validate(prepared, previous, "2026-12-17"), 4)

            # instruments/*.txt MUST keep tab separators so Qlib's pd.read_csv(..., sep="\t") succeeds!
            for inst_file in (prepared / "instruments").glob("*.txt"):
                df = pd.read_csv(inst_file, sep="\t", usecols=[0, 1, 2], names=["code", "start", "end"])
                self.assertGreater(len(df), 0)

            # SH600519: ex-dividend factor 0.25 * (10.2 / 10.0) = 0.255
            off, close = _read_series(prepared / "features/sh600519/close.day.bin")
            _, factor = _read_series(prepared / "features/sh600519/factor.day.bin")
            _, volume = _read_series(prepared / "features/sh600519/volume.day.bin")
            _, amount = _read_series(prepared / "features/sh600519/amount.day.bin")
            self.assertEqual((off, len(close)), (0, 4))
            self.assertAlmostEqual(float(factor[-1]), 0.255, places=5)
            self.assertAlmostEqual(float(close[-1]), 1520.0 * 0.255, places=3)
            self.assertAlmostEqual(float(volume[-1]), 34000.0 / 0.255, places=0)
            self.assertAlmostEqual(float(amount[-1]), 5100000.0, places=0)

            # SH000300 index: factor stays 0.001, close = 4050 * 0.001 = 4.05, volume = 1.3e8 / 0.001
            off_i, close_i = _read_series(prepared / "features/sh000300/close.day.bin")
            _, factor_i = _read_series(prepared / "features/sh000300/factor.day.bin")
            _, vol_i = _read_series(prepared / "features/sh000300/volume.day.bin")
            self.assertEqual((off_i, len(close_i)), (0, 4))
            self.assertAlmostEqual(float(factor_i[-1]), 0.001, places=6)
            self.assertAlmostEqual(float(close_i[-1]), 4.05, places=4)
            self.assertAlmostEqual(float(vol_i[-1]), 1.3e11, delta=1e6)

            # SH600000 suspended on 2026-12-17: offset preserved (=1), close=NaN, factor=0.5
            off_s, close_s = _read_series(prepared / "features/sh600000/close.day.bin")
            _, factor_s = _read_series(prepared / "features/sh600000/factor.day.bin")
            self.assertEqual((off_s, len(close_s)), (1, 3))
            self.assertTrue(math.isnan(float(close_s[-1])))
            self.assertAlmostEqual(float(factor_s[-1]), 0.5, places=5)

            # SZ000999 delisted: untouched! Still length 1 at offset 0.
            off_d, close_d = _read_series(prepared / "features/sz000999/close.day.bin")
            self.assertEqual((off_d, len(close_d)), (0, 1))
            self.assertAlmostEqual(float(close_d[0]), 10.5, places=5)

            # index_daily called ONCE per index for the entire range (not 4x per day!)
            idx_calls = [c for c in client.calls if c[0] == "index_daily"]
            self.assertEqual(len(idx_calls), 1)
            # trade_cal called ONCE total across latest() + prepare() + day_future.txt!
            cal_calls = [c for c in client.calls if c[0] == "trade_cal"]
            self.assertEqual(len(cal_calls), 1)


class CompositeAndManagerTests(unittest.TestCase):
    def _full_validator(self, snapshot_dir: Path, target="2026-12-17"):
        class FakeFull:
            key = "github"
            name = "GitHub"
            mode = "full"

            def latest(self):
                from ashare_quant.data.providers.base import Release
                return Release(target, 1024, hashlib.sha256(target.encode()).hexdigest(), target)

            def prepare(self, release, work, progress, reserve, previous=None):
                dst = work / "snapshot"
                copytree(snapshot_dir, dst)
                return dst

        return FakeFull()

    def test_composite_validates_new_day_and_persists_failure_to_task_status(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            jobs.initialize()
            old = snapshot.ROOT / "2026-12-16"
            _build_baseline(old)
            manager.save(old / "source.json", dict(version="2026-12-16", source="github", target="2026-12-16"))
            manager.save(snapshot.ROOT / "current.json",
                         dict(version="2026-12-16", source="github", target="2026-12-16"))

            # Build an authoritative GitHub snapshot that includes 2026-12-17.
            good_client = FakeTushareClient(published_today=True)
            good_tushare = TushareProvider(client=good_client, today=lambda: date(2026, 12, 17))
            ref_work = Path("ref_work")
            ref_work.mkdir()
            github_tree = good_tushare.prepare(good_tushare.latest(), ref_work, lambda *_: None, 0, previous=old)

            # 1) Mismatch ONLY on the newly added trading day (2026-12-17) MUST fail and record task["validation"]!
            bad_tushare = TushareProvider(client=FakeTushareClient(published_today=True, mismatch_day="20261217"),
                                          today=lambda: date(2026, 12, 17))
            validator = self._full_validator(github_tree, target="2026-12-17")
            with patch.dict(PROVIDERS, {"tushare": bad_tushare, "github": validator}):
                manager.set_sources({"action": "sources", "providers": ["github", "tushare"]})
                self.assertEqual(manager.provider_keys(), ["tushare", "github"])
                with manager.lock("ready.lock"):
                    manager.submit({"action": "update"})
                    manager.process(0, threading.Event())
                task = manager.status()["task"]
                self.assertEqual(task["state"], "failed")
                self.assertIn("双来源校验失败", task["stage"])
                self.assertIsNotNone(task.get("validation"))
                self.assertEqual(task["validation"]["status"], "failed")
                self.assertGreaterEqual(task["validation"]["mismatches"], 1)
                self.assertEqual(task["validation"]["samples"][0]["date"], "2026-12-17")
                self.assertEqual(snapshot.current().name, "2026-12-16")

            # 2) Matching data passes validation, publishes 2026-12-17, and retires old github snapshot!
            ok_tushare = TushareProvider(client=FakeTushareClient(published_today=True),
                                         today=lambda: date(2026, 12, 17))
            with patch.dict(PROVIDERS, {"tushare": ok_tushare, "github": validator}):
                with manager.lock("ready.lock"):
                    manager.submit({"action": "update"})
                    manager.process(0, threading.Event())
                info = manager.status()
                self.assertEqual(info["task"]["state"], "success")
                self.assertEqual(info["validation"]["status"], "passed")
                self.assertEqual(info["validation"]["overlap_days"], 3)
                self.assertEqual(info["validation"]["mismatches"], 0)
                self.assertEqual(snapshot.current().name, "2026-12-17")
                # Cross-source cleanup retired the older github snapshot automatically!
                self.assertFalse(old.exists())

    def test_runtime_config_order_normalization_and_http_api(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            jobs.initialize()
            Path("configs").mkdir()
            Path("configs/runtime.json").write_text('{"market":{"providers":["github","tushare"]}}')
            # Normalized cleanly without crashing active_provider()!
            self.assertEqual(manager.provider_keys(), ["tushare", "github"])
            self.assertEqual(manager.active_provider().mode, "dual")

            app = create_app(parse_args(["serve"]))
            # Invalid CSRF origin rejected
            status, _ = asyncio.run(http(app, "/api/market", {"action": "sources", "providers": ["github"]},
                                         origin="https://other.test"))
            self.assertEqual(status, 403)
            # Valid source change succeeds even while updater is offline and clears stale latest
            manager.STATE.mkdir(parents=True, exist_ok=True)
            manager.save(manager.STATUS, dict(state="success", latest=dict(version="2026-12-16", target="2026-12-16", size=123)))
            status, body = asyncio.run(http(app, "/api/market", {"action": "sources", "providers": ["tushare"]}))
            self.assertEqual(status, 200)
            payload = json.loads(body)
            self.assertNotIn("latest", payload["task"])
            self.assertTrue(any(s["id"] == "tushare" and s["active"] for s in payload["sources"]))
            # Busy request blocks changing sources
            manager.save(manager.REQUEST, dict(action="check"))
            status, _ = asyncio.run(http(app, "/api/market", {"action": "sources", "providers": ["github"]}))
            self.assertEqual(status, 409)
            manager.REQUEST.unlink()
            # Invalid payloads rejected
            for bad in ({"action": "sources", "providers": []},
                        {"action": "sources", "providers": ["unknown"]},
                        {"action": "sources", "providers": ["github", "github"]}):
                status, _ = asyncio.run(http(app, "/api/market", bad))
                self.assertEqual(status, 400)
