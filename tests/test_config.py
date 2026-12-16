import io
import json
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from jsonschema import Draft202012Validator

from ashare_quant.cli import parse_args
from ashare_quant.config import parse_config, schema

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "configs/strategies"


class ConfigTests(unittest.TestCase):
    def test_examples_and_editor_schema(self):
        spec = schema()
        Draft202012Validator.check_schema(spec)
        self.assertEqual(spec, json.loads((ROOT / "docs/config/config.schema.json").read_text()))
        paths = sorted(CONFIGS.glob("*.json"))
        self.assertTrue(paths, "缺少策略配置示例")
        for path in paths:
            with self.subTest(path=path):
                doc, cases = parse_config(path.read_bytes())
                Draft202012Validator(spec).validate(doc)
                self.assertEqual(cases.keys(), doc["cases"].keys())

    def test_only_config_entrypoint(self):
        cmd = "backtest --config f.json --start 2024-01-01 --end 2024-01-31".split()
        self.assertEqual(parse_args(cmd).cash, 1_000_000)
        for bad in ([], cmd[1:], cmd[:-2], cmd[:1] + cmd[3:], [*cmd, "--strategy", "momentum"],
                    [*cmd, "--interval", "5"], [*cmd, "--cash", "nan"], [*cmd, "--cash", "0"],
                    cmd[:-1] + ["2023-12-31"], cmd[:-1] + ["20240201"]):
            with self.subTest(bad=bad), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse_args(bad)

    def test_invalid_inputs(self):
        raw = (CONFIGS / "combined.json").read_text()
        for old, new in [
            ('"version": 1', '"version": 2'), ('"version": 1', '"version": 1, "version": 1'),
            ('"version": 1', '"version": 1, "cash": 1'), ("mix60_40", "../bad"),
            ('"universe": "csi300",', ""), ("csi300", "all"), ("lookback", "lookbak"),
            ("momentum", "unknown"), ("0.95", "Infinity"), ("0.95", "1e999"),
            ("0.6", "0.5"), ('"fast": 5', '"fast": 20'), ('"count": 10', '"count": 0'),
        ]:
            with self.subTest(value=new), self.assertRaises(ValueError):
                parse_config(raw.replace(old, new))
        with self.assertRaisesRegex(ValueError, r"cases.mix60_40.strategies\[1\].params.fast"):
            parse_config(raw.replace('"fast": 5', '"fast": 0'))
        with self.assertRaises(ValueError):
            parse_config('{"version": 1, "cases": {}}')

    def test_single_weight(self):
        raw = (CONFIGS / "momentum.json").read_text()
        with self.assertRaises(ValueError):
            parse_config(raw.replace('"weight": 1', '"weight": 0.6'))
