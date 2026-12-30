import io
import json
import shlex
import tempfile
import unittest
from contextlib import chdir, redirect_stderr
from pathlib import Path

from jsonschema import Draft202012Validator

from ashare_quant.cli import parse_args
from ashare_quant.config import parse_config, schema

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "configs/strategies"


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))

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

    def test_documented_backtest_examples(self):
        guide = (ROOT / "docs/config/README.md").read_text(encoding="utf-8")
        examples = guide.split("```bash\n")[1:]
        self.assertTrue(examples)
        for block in examples:
            command = block.split("```", 1)[0].replace("\\\n", " ")
            with self.subTest(command=command):
                argv = shlex.split(command)
                args = parse_args(argv[argv.index("quant-seed") + 1:])
                self.assertEqual(args.command, "backtest")
                self.assertTrue((ROOT / args.config).is_file())

    def test_only_config_entrypoint(self):
        cmd = "backtest --config f.json --start 2024-01-01 --end 2024-01-31".split()
        self.assertEqual(parse_args(cmd).cash, 1_000_000)
        for bad in ([], cmd[1:], cmd[:-2], cmd[:1] + cmd[3:], [*cmd, "--strategy", "momentum"],
                    [*cmd, "--interval", "5"], [*cmd, "--cash", "nan"], [*cmd, "--cash", "0"],
                    cmd[:-1] + ["2023-12-31"], cmd[:-1] + ["20240201"],
                    [*cmd, "--slippage-bps", "10000"], [*cmd, "--slippage-bps", "nan"],
                    [*cmd, "--open-cost", "-1"], [*cmd, "--close-cost", "1"],
                    [*cmd, "--min-cost", "inf"]):
            with self.subTest(bad=bad), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse_args(bad)

    def test_runtime_priority_and_cleanup(self):
        from ashare_quant.cleanup import load_retention

        cmd = "backtest --config f.json --start 2024-01-01 --end 2024-01-31".split()
        self.assertEqual(parse_args(cmd).slippage_bps, 10)
        self.assertEqual(parse_args(cmd).max_participation, 0)
        path = Path("configs/runtime.json")
        path.parent.mkdir()
        path.write_text('{"cleanup":{"days":14},"trading":{"slippage_bps":10,"min_cost":3,"max_participation":0.02}}')
        args = parse_args(cmd)
        self.assertEqual(args.max_participation, 0.02)
        self.assertEqual((args.slippage_bps, args.min_cost, args.open_cost), (10, 3, 0.0005))
        args = parse_args([*cmd, "--slippage-bps", "0", "--close-cost", "0.002"])
        self.assertEqual((args.slippage_bps, args.min_cost, args.close_cost), (0, 3, 0.002))
        custom = parse_args([*cmd, "--max-participation", "0", "--min-slippage-ticks", "2"])
        self.assertEqual((custom.max_participation, custom.min_slippage_ticks), (0, 2))
        self.assertEqual(load_retention().days, 14)
        self.assertFalse(load_retention().auto_clean)
        path.write_text('{"cleanup":{"auto_clean":false}}')
        self.assertEqual(parse_args(cmd).slippage_bps, 10)

    def test_bad_runtime_settings(self):
        cmd = "backtest --config f.json --start 2024-01-01 --end 2024-01-31".split()
        path = Path("configs/runtime.json")
        path.parent.mkdir()
        for raw in ['{"max_participation":1.01}', '{"max_participation":-0.01}',
                    '{"min_slippage_ticks":0.5}', '{"min_slippage_ticks":-1}',
                    '{"min_slippage_ticks":true}', '{"typo":1}', '{"slippage_bps":false}', '{"open_cost":"0.001"}',
                    '{"min_cost":null}', '{"close_cost":1}', '{"slippage_bps":-1}',
                    '{"min_cost":2,"min_cost":3}', '{"min_cost":1e999}', '[]']:
            path.write_text('{"trading":' + raw + '}')
            with self.subTest(raw=raw), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse_args(cmd)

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
