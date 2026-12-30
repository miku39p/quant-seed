"""Custom factor lab: composition, explanations, persistence and evaluation."""

import asyncio
import http.client as http_client
import json
import tempfile
import unittest
from contextlib import chdir
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from ashare_quant.cli import parse_args
from ashare_quant.research import evaluate_factor, factor_catalog
from ashare_quant.research.lab import (
    EXCLUDED_OPERATORS,
    FIELDS,
    OPERATORS,
    compile_factor,
    create_factor,
    delete_factor,
    get_factor,
    lab_catalog,
    list_factors,
    preview_factor,
    update_factor,
)
from ashare_quant.web.app import create_app
from ashare_quant.web.models import catalog
from test_web import LOCAL, _server_for


async def call(app, method, path, body=None):
    conn = http_client.HTTPConnection("127.0.0.1", _server_for(app), timeout=20)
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


LOOKBACK = {
    "title": "回看天数",
    "description": "计算均值时向前回看的交易日数。",
    "type": "integer",
    "minimum": 1,
    "maximum": 250,
    "default": 5,
}

MEAN_CLOSE = {
    "title": "收盘均线",
    "description": "过去若干日收盘价的平均值，数值越大表示价格水平越高。",
    "direction": "high",
    "tree": {
        "kind": "call",
        "op": "Mean",
        "args": [
            {"kind": "field", "name": "$close"},
            {"kind": "param", "name": "lookback"},
        ],
    },
    "parameters": {"lookback": LOOKBACK},
}


class FactorLabTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.data = Path("snapshot")
        (self.data / "calendars").mkdir(parents=True)
        (self.data / "instruments").mkdir(parents=True)
        d = date(2025, 1, 2)
        days = []
        while len(days) < 40:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        self.days = days
        (self.data / "calendars/day.txt").write_text("\n".join(self.days))
        self.codes = [f"SH{600000 + i}" for i in range(1, 11)]
        lines = [f"{code}\t{self.days[0]}\t{self.days[-1]}" for code in self.codes]
        (self.data / "instruments/csi300.txt").write_text("\n".join(lines) + "\n")
        (self.data / "instruments/all.txt").write_text("\n".join(lines) + "\n")
        for k, code in enumerate(self.codes, 1):
            folder = self.data / "features" / code.lower()
            folder.mkdir(parents=True)
            rate = 0.002 * k
            t = np.arange(len(self.days), dtype=np.float64)
            close = 10.0 * ((1.0 + rate) ** t)
            for name, arr in (
                ("open", close * 0.998),
                ("close", close),
                ("high", close * 1.005),
                ("low", close * 0.995),
                ("volume", np.full(len(self.days), 1000.0 * k)),
                ("amount", close * 1000.0 * k),
                ("factor", np.ones(len(self.days))),
            ):
                np.asarray([0.0, *arr], dtype="<f4").tofile(folder / f"{name}.day.bin")

    def test_single_day_and_block_scores_use_the_same_history(self):
        from qlib.data import D
        from ashare_quant.qlib_ops import initialize

        initialize(provider_uri=str(self.data.resolve()))
        field = dict(kind="field", name="$close")
        n = dict(kind="number", value=5)
        delta = dict(kind="call", op="Delta", args=[field, n])
        ema = dict(kind="call", op="EMA", args=[delta, n])
        for op in ("Corr", "Cov"):
            pair = dict(kind="call", op=op, args=[field, delta, n])
            self.assertEqual(compile_factor(dict(tree=pair))["warmup"], 9)
            with self.assertRaises(ValueError):
                compile_factor(dict(tree=dict(pair, args=[n, field, n])))
        with self.assertRaises(ValueError):
            compile_factor(dict(tree=dict(kind="call", op="Mean", args=[n, n])))
        fields = [compile_factor(dict(tree=tree))["expression"] for tree in (delta, ema)]
        values = D.features(self.codes[:1], fields, self.days[5], self.days[30])
        self.assertTrue(np.isfinite(values).all().all())
        for i in (5, 20, 30):
            one = D.features(self.codes[:1], fields, self.days[i], self.days[i])
            np.testing.assert_allclose(one.iloc[0], values.iloc[i-5], rtol=1e-7)

    def test_catalog_explains_every_field_operator_and_argument(self):
        cat = lab_catalog()
        self.assertEqual(set(cat["fields"]), set(FIELDS))
        self.assertEqual(set(cat["operators"]), set(OPERATORS))
        self.assertTrue(EXCLUDED_OPERATORS.isdisjoint(cat["operators"]))
        for name, item in cat["fields"].items():
            with self.subTest(field=name):
                self.assertTrue(item["title"])
                self.assertTrue(item["description"])
        for name, item in cat["operators"].items():
            with self.subTest(operator=name):
                self.assertTrue(item["title"])
                self.assertTrue(item["description"])
                self.assertEqual(len(item["args"]), OPERATORS[name]["arity"])
                for arg in item["args"]:
                    self.assertTrue(arg["title"])
                    self.assertTrue(arg["description"])
        for key in ("title", "description", "direction", "tree", "parameters"):
            self.assertTrue(cat["form"][key]["title"])
            self.assertTrue(cat["form"][key]["description"])

    def test_compile_named_parameter_into_qlib_expression(self):
        compiled = compile_factor(MEAN_CLOSE)
        self.assertEqual(compiled["expression"], "Mean($close, 5)")
        self.assertEqual(compiled["params"]["lookback"], 5)
        preview = preview_factor(MEAN_CLOSE, params={"lookback": 8})
        self.assertEqual(preview["expression"], "Mean($close, 8)")
        nested = {
            **MEAN_CLOSE,
            "tree": {
                "kind": "call",
                "op": "Div",
                "args": [
                    {"kind": "field", "name": "$close"},
                    {"kind": "call", "op": "Ref", "args": [
                        {"kind": "field", "name": "$close"},
                        {"kind": "param", "name": "lookback"},
                    ]},
                ],
            },
        }
        self.assertEqual(compile_factor(nested)["expression"], "Div($close, Ref($close, 5))")

    def test_reject_handwriting_future_windows_and_excluded_operators(self):
        with self.assertRaisesRegex(ValueError, "拼接"):
            compile_factor({**MEAN_CLOSE, "formula": "Mean($close, 5)"})
        with self.assertRaisesRegex(ValueError, "不支持"):
            compile_factor({
                **MEAN_CLOSE,
                "tree": {"kind": "call", "op": "Mask", "args": [
                    {"kind": "field", "name": "$close"},
                    {"kind": "field", "name": "$volume"},
                ]},
            })
        with self.assertRaisesRegex(ValueError, "未来|正整数|回看"):
            compile_factor({
                **MEAN_CLOSE,
                "tree": {"kind": "call", "op": "Ref", "args": [
                    {"kind": "field", "name": "$close"},
                    {"kind": "number", "value": -1},
                ]},
                "parameters": {},
            })
        with self.assertRaisesRegex(ValueError, "未来|正整数|回看"):
            compile_factor({
                **MEAN_CLOSE,
                "tree": {"kind": "call", "op": "Delta", "args": [
                    {"kind": "field", "name": "$close"},
                    {"kind": "number", "value": 0},
                ]},
                "parameters": {},
            })
        with self.assertRaisesRegex(ValueError, "未知"):
            compile_factor({
                **MEAN_CLOSE,
                "tree": {"kind": "field", "name": "$vwap"},
                "parameters": {},
            })

    def test_save_list_update_and_delete_custom_factor(self):
        saved = create_factor(MEAN_CLOSE)
        self.assertTrue(saved["key"].startswith("custom_"))
        self.assertEqual(saved["expression"], "Mean($close, 5)")
        self.assertEqual(get_factor(saved["id"])["title"], "收盘均线")
        self.assertEqual([item["key"] for item in list_factors()], [saved["key"]])
        updated = update_factor(saved["id"], {**MEAN_CLOSE, "title": "五日均线"})
        self.assertEqual(updated["title"], "五日均线")
        self.assertEqual(updated["key"], saved["key"])
        delete_factor(saved["id"])
        self.assertEqual(list_factors(), [])
        with self.assertRaises(FileNotFoundError):
            get_factor(saved["id"])
        bare = create_factor({
            **MEAN_CLOSE,
            "parameters": {"lookback": {**LOOKBACK, "description": ""}},
        })
        self.assertEqual(bare["parameters"]["lookback"]["description"], "")
        delete_factor(bare["id"])

    def test_saved_factor_appears_in_catalog_and_can_be_evaluated(self):
        saved = create_factor(MEAN_CLOSE)
        signals = factor_catalog()["signals"]
        self.assertIn(saved["key"], signals)
        self.assertEqual(signals[saved["key"]]["title"], "收盘均线")
        self.assertTrue(signals[saved["key"]]["parameters"]["lookback"]["description"])
        self.assertIn(saved["key"], catalog()["models"])
        self.assertEqual(catalog()["models"][saved["key"]]["title"], "收盘均线")
        result = evaluate_factor(
            self.data,
            key=saved["key"],
            universe="csi300",
            start=self.days[10],
            end=self.days[25],
            horizons=(1, 5),
            groups=5,
            params={"lookback": 5},
        )
        self.assertEqual(result["factor"]["key"], saved["key"])
        self.assertEqual(result["factor"]["expression"], "score=Mean($close, 5)")
        self.assertEqual(result["results"]["1"]["evaluated_days"], 16)
        self.assertGreater(result["results"]["1"]["rank_ic_mean"], 0.9)

    def test_saved_factor_can_be_loaded_for_backtest_selection(self):
        from types import SimpleNamespace

        import pandas as pd

        from ashare_quant.config import parse_config
        from ashare_quant.research.lab import load_signal

        saved = create_factor(MEAN_CLOSE)
        _, cases = parse_config(json.dumps({
            "version": 1,
            "cases": {"a": {
                "portfolio": {"universe": "csi300", "exposure": 0.8, "interval": 2},
                "strategies": [{"name": saved["key"], "weight": 1, "count": 2, "params": {"lookback": 5}}],
            }},
        }))
        model = cases["a"].signals[0].model
        self.assertEqual(cases["a"].signals[0].name, saved["key"])
        sample = pd.DataFrame({
            "close": [10.0, 11.0, 12.0, 9.0],
            "score": [1.0, 3.0, 2.0, 4.0],
        }, index=list("abcd"))
        picks = model.rank_targets(sample, SimpleNamespace(count=2, lookback=5))
        self.assertEqual(picks.index.tolist(), ["d", "b"])
        self.assertIs(load_signal(saved["key"]).__class__, model.__class__)


class FactorLabApiTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        Path("calendars").mkdir()
        Path("calendars/day.txt").write_text("2025-01-02\n2025-01-03\n")
        self.app = create_app(parse_args(["serve", "--data", "."]))

    def request(self, method, path, body=None):
        return asyncio.run(call(self.app, method, path, body))

    def test_lab_api_preview_save_and_catalog(self):
        status, cat = self.request("GET", "/api/factor/lab")
        self.assertEqual(status, 200)
        self.assertIn("$close", cat["fields"])
        self.assertTrue(cat["fields"]["$close"]["description"])
        self.assertTrue(cat["operators"]["Mean"]["args"][1]["description"])
        self.assertNotIn("Mask", cat["operators"])

        status, preview = self.request("POST", "/api/factor/lab/preview", MEAN_CLOSE)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["expression"], "Mean($close, 5)")

        status, saved = self.request("POST", "/api/factor/lab", MEAN_CLOSE)
        self.assertEqual(status, 201, saved)
        self.assertEqual(saved["title"], "收盘均线")

        status, catalog_body = self.request("GET", "/api/factor/catalog")
        self.assertEqual(status, 200)
        self.assertIn(saved["key"], catalog_body["signals"])
        self.assertTrue(catalog_body["signals"][saved["key"]]["parameters"]["lookback"]["description"])

        status, updated = self.request("PUT", f"/api/factor/lab/{saved['id']}", {**MEAN_CLOSE, "title": "五日均线"})
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["title"], "五日均线")

        status, listed = self.request("GET", "/api/factor/lab")
        self.assertEqual([item["key"] for item in listed["factors"]], [saved["key"]])

        status, deleted = self.request("DELETE", f"/api/factor/lab/{saved['id']}")
        self.assertEqual(status, 200, deleted)
        self.assertEqual(self.request("GET", f"/api/factor/lab/{saved['id']}")[0], 404)

        status, rejected = self.request("POST", "/api/factor/lab/preview", {**MEAN_CLOSE, "formula": "Mean($close,5)"})
        self.assertEqual(status, 400)
        self.assertIn("拼接", rejected["error"])

    def test_lab_factor_can_be_favorited_and_must_be_unfavorited_before_delete(self):
        status, saved = self.request("POST", "/api/factor/lab", MEAN_CLOSE)
        self.assertEqual(status, 201, saved)
        self.assertFalse(saved["favorite"])

        status, bad = self.request("PATCH", f"/api/factor/lab/{saved['id']}", {"favorite": 1})
        self.assertEqual(status, 400, bad)

        status, starred = self.request("PATCH", f"/api/factor/lab/{saved['id']}", {"favorite": True})
        self.assertEqual(status, 200, starred)
        self.assertTrue(starred["favorite"])

        status, listed = self.request("GET", "/api/factor/lab")
        self.assertEqual(status, 200)
        self.assertTrue(listed["factors"][0]["favorite"])

        status, renamed = self.request("PUT", f"/api/factor/lab/{saved['id']}", {**MEAN_CLOSE, "title": "五日均线"})
        self.assertEqual(status, 200, renamed)
        self.assertTrue(renamed["favorite"])
        self.assertEqual(renamed["title"], "五日均线")

        status, blocked = self.request("DELETE", f"/api/factor/lab/{saved['id']}")
        self.assertEqual(status, 400, blocked)
        self.assertIn("取消收藏", blocked["error"])

        status, unstarred = self.request("PATCH", f"/api/factor/lab/{saved['id']}", {"favorite": False})
        self.assertEqual(status, 200, unstarred)
        self.assertFalse(unstarred["favorite"])

        status, deleted = self.request("DELETE", f"/api/factor/lab/{saved['id']}")
        self.assertEqual(status, 200, deleted)
        self.assertEqual(self.request("GET", f"/api/factor/lab/{saved['id']}")[0], 404)
