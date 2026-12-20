"""Factor research archive: auto-archiving, listing, editing, deletion and comparison."""

import asyncio
import http.client as http_client
import json
import sqlite3
import tempfile
import unittest
from contextlib import chdir
from datetime import date, timedelta
from urllib.parse import quote
from pathlib import Path

import numpy as np
import uvicorn

from ashare_quant.cli import parse_args
from ashare_quant.web import factor_archive
from ashare_quant.web.app import create_app

from test_web import LOCAL, _server_for


async def call(app, method, path, body=None):
    port = _server_for(app)
    conn = http_client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        headers = {"host": LOCAL, "origin": "http://" + LOCAL, "content-type": "application/json",
                   "x-quant-seed": "1"}
        raw = None if body is None and method == "GET" else json.dumps(body if body is not None else {}).encode()
        conn.request(method, path, raw, headers)
        response = conn.getresponse()
        data = response.read()
        try:
            return response.status, json.loads(data)
        except ValueError:
            return response.status, data.decode(errors="replace")
    finally:
        conn.close()


class FactorArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        d, days = date(2025, 1, 2), []
        while len(days) < 60:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        self.days = days
        Path("calendars").mkdir()
        Path("calendars/day.txt").write_text("\n".join(days))
        Path("instruments").mkdir()
        codes = [f"SH60000{i}" for i in range(1, 7)]
        for name in ("csi300", "csi500"):
            Path(f"instruments/{name}.txt").write_text("\n".join(f"{c}\t{days[0]}\t{days[-1]}" for c in codes) + "\n")
        for k, code in enumerate(codes, 1):
            folder = Path("features") / code.lower()
            folder.mkdir(parents=True)
            t = np.arange(len(days), dtype=np.float64)
            close = 10.0 * ((1.0 + 0.004 * k) ** t) * (1 + 0.01 * np.sin(t / (1 + k)))
            for field, arr in (("open", close * 0.999), ("close", close), ("high", close * 1.01),
                               ("low", close * 0.99), ("volume", np.full(len(days), 1000.0 * k)),
                               ("amount", close * 1000.0 * k)):
                np.asarray([0.0, *arr], dtype="<f4").tofile(folder / f"{field}.day.bin")
        self.app = create_app(parse_args(["serve", "--data", "."]))

    def request(self, method, path, body=None):
        return asyncio.run(call(self.app, method, path, body))

    def single(self, **extra):
        days = self.days
        body = dict(key="momentum", universe="csi300", start=days[10], end=days[40], horizons="1,5,10",
                    groups=5, params={"lookback": 5})
        body.update(extra)
        status, result = self.request("POST", "/api/factor/run", body)
        self.assertEqual(status, 200, result)
        return result

    def corr(self, **extra):
        days = self.days
        body = dict(items=[{"key": "momentum", "params": {"lookback": 5}}, {"key": "reversal", "params": {"lookback": 5}}],
                    universe="csi300", start=days[10], end=days[40])
        body.update(extra)
        status, result = self.request("POST", "/api/factor/corr", body)
        self.assertEqual(status, 200, result)
        return result

    def test_runs_are_archived_automatically_with_full_results(self):
        single = self.single()
        corr = self.corr()
        self.assertIsInstance(single["archive_id"], int)
        self.assertIsInstance(corr["archive_id"], int)
        self.assertTrue(Path("state/factor-research.db").is_file())
        with sqlite3.connect("state/factor-research.db") as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)

        status, record = self.request("GET", f"/api/factor/archive/{single['archive_id']}")
        self.assertEqual(status, 200)
        self.assertEqual(record["kind"], "single")
        self.assertEqual(record["name"], f"{single['factor']['title']} · 沪深300 · 2025")
        self.assertEqual((record["note"], record["favorite"]), ("", False))
        self.assertEqual(record["factor_key"], "momentum")
        self.assertEqual(record["universe"], "csi300")
        self.assertEqual(record["horizons"], [1, 5, 10])
        self.assertEqual(record["horizon"], 5)
        self.assertEqual(record["groups"], 5)
        hr = single["results"]["5"]
        self.assertEqual(record["rank_ic_mean"], hr["rank_ic_mean"])
        self.assertEqual(record["rank_icir"], hr["rank_icir"])
        self.assertEqual(record["ic_mean"], hr["ic_mean"])
        self.assertEqual(record["win_rate"], hr["rank_ic_positive_ratio"])
        self.assertEqual(record["long_short"], hr["long_short"]["mean_return"])
        self.assertEqual(record["coverage"], hr["paired_valid_ratio"])
        stored = dict(single)
        stored.pop("archive_id")
        self.assertEqual(record["result"], stored)

        status, record = self.request("GET", f"/api/factor/archive/{corr['archive_id']}")
        self.assertEqual(record["kind"], "corr")
        self.assertEqual(record["name"], "多因子相关性(2项) · 沪深300 · 2025")
        self.assertEqual(len(record["factors"]), 2)
        self.assertEqual(record["pair_count"], 1)
        self.assertEqual(record["high_corr_count"], len(corr["high_correlation"]))
        self.assertIsNotNone(record["max_abs_corr"])
        stored = dict(corr)
        stored.pop("archive_id")
        self.assertEqual(record["result"], stored)

    def test_save_flag_and_failed_runs(self):
        result = self.single(save=False)
        self.assertIsNone(result["archive_id"])
        self.assertIsNone(self.corr(save=False)["archive_id"])
        self.assertEqual(self.request("GET", "/api/factor/archive")[1], [])
        self.assertEqual(self.request("POST", "/api/factor/run", dict(
            key="momentum", start=self.days[10], end=self.days[40], save="yes"))[0], 400)
        self.assertEqual(self.request("POST", "/api/factor/run", dict(
            key="unknown", start=self.days[10], end=self.days[40]))[0], 400)
        self.assertEqual(self.request("GET", "/api/factor/archive")[1], [])

    def test_list_filters_edit_and_delete(self):
        a = self.single()["archive_id"]
        b = self.single(universe="csi500", params={"lookback": 10})["archive_id"]
        c = self.corr()["archive_id"]
        status, rows = self.request("GET", "/api/factor/archive")
        self.assertEqual(status, 200)
        self.assertEqual([r["id"] for r in rows], [c, b, a])
        self.assertNotIn("result", rows[0])
        self.assertEqual([r["id"] for r in self.request("GET", "/api/factor/archive?kind=corr")[1]], [c])
        self.assertEqual([r["id"] for r in self.request("GET", "/api/factor/archive?kind=single")[1]], [b, a])
        self.assertEqual(self.request("GET", "/api/factor/archive?kind=bad")[0], 400)

        status, updated = self.request("PATCH", f"/api/factor/archive/{b}",
                                       {"name": "中证500 动量观察", "note": "熊市区间表现一般", "favorite": True})
        self.assertEqual(status, 200, updated)
        self.assertEqual((updated["name"], updated["note"], updated["favorite"]),
                         ("中证500 动量观察", "熊市区间表现一般", True))
        self.assertEqual([r["id"] for r in self.request("GET", "/api/factor/archive?favorite=1")[1]], [b])
        self.assertEqual([r["id"] for r in self.request("GET", "/api/factor/archive?q=" + quote("熊市"))[1]], [b])
        self.assertEqual([r["id"] for r in self.request("GET", "/api/factor/archive?q=" + quote("中证 500"))[1]], [b])
        self.assertEqual([r["id"] for r in self.request("GET", "/api/factor/archive?q=%E7%9B%B8%E5%85%B3%E6%80%A7")[1]], [c])

        for bad in ({}, {"title": "x"}, {"favorite": 1}, {"name": "x" * 81}, {"note": "x" * 2001}, {"name": "a\nb"}):
            self.assertEqual(self.request("PATCH", f"/api/factor/archive/{b}", bad)[0], 400, bad)
        # Clearing the name restores the generated default.
        status, updated = self.request("PATCH", f"/api/factor/archive/{b}", {"name": "  "})
        self.assertEqual(updated["name"], updated["default_name"])

        # Favorites are protected like backtest history.
        self.assertEqual(self.request("DELETE", f"/api/factor/archive/{b}")[0], 409)
        self.request("PATCH", f"/api/factor/archive/{b}", {"favorite": False})
        self.assertEqual(self.request("DELETE", f"/api/factor/archive/{b}"), (200, {"ok": True}))
        self.assertEqual(self.request("GET", f"/api/factor/archive/{b}")[0], 404)
        self.assertEqual(self.request("DELETE", f"/api/factor/archive/{b}")[0], 404)
        self.assertEqual(self.request("PATCH", "/api/factor/archive/999", {"note": "x"})[0], 404)
        self.assertEqual([r["id"] for r in self.request("GET", "/api/factor/archive")[1]], [c, a])

    def test_compare_single_records(self):
        a = self.single()["archive_id"]
        b = self.single(start=self.days[20], end=self.days[55], horizons="5,20", groups=3)["archive_id"]
        c = self.single(key="reversal", params={"lookback": 5})["archive_id"]
        k = self.corr()["archive_id"]
        status, cmp = self.request("POST", "/api/factor/archive/compare", {"ids": [a, b, c]})
        self.assertEqual(status, 200, cmp)
        self.assertEqual([r["id"] for r in cmp["records"]], [a, b, c])
        self.assertTrue(all("result" not in r for r in cmp["records"]))
        settings = {s["key"]: s for s in cmp["settings"]}
        self.assertTrue(settings["factor"]["differs"])
        self.assertTrue(settings["period"]["differs"])
        self.assertTrue(settings["groups"]["differs"])
        self.assertFalse(settings["universe"]["differs"])
        metrics = {m["key"]: m for m in cmp["metrics"]}
        for key in ("rank_ic_mean", "ic_mean", "rank_icir", "win_rate", "long_short", "monotonicity", "coverage"):
            self.assertEqual(len(metrics[key]["values"]), 3)
        self.assertEqual([h["horizon"] for h in cmp["decay"]], [1, 5, 10, 20])
        self.assertIsNone(cmp["decay"][0]["rank_ic"][1])
        self.assertIsNotNone(cmp["decay"][1]["rank_ic"][1])
        self.assertEqual(len(cmp["quantiles"]), 3)
        self.assertEqual(cmp["quantiles"][1]["groups"], 3)
        self.assertEqual([v["position"] for v in cmp["quantiles"][1]["values"]], [0.0, 0.5, 1.0])
        status, again = self.request("GET", f"/api/factor/archive/compare?ids={a},{b},{c}")
        self.assertEqual((status, again), (200, cmp))

        self.assertEqual(self.request("POST", "/api/factor/archive/compare", {"ids": [a]})[0], 400)
        self.assertEqual(self.request("POST", "/api/factor/archive/compare", {"ids": [a, a]})[0], 400)
        self.assertEqual(self.request("POST", "/api/factor/archive/compare", {"ids": [a, k]})[0], 400)
        self.assertEqual(self.request("GET", "/api/factor/archive/compare?ids=a,b")[0], 400)
        self.assertEqual(self.request("POST", "/api/factor/archive/compare", {"ids": [a, 999]})[0], 404)

    def test_archive_module_validation(self):
        with self.assertRaises(ValueError):
            factor_archive.detail(0)


if __name__ == "__main__":
    unittest.main()
