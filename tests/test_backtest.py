"""End-to-end Qlib checks with a tiny local snapshot, no external data needed."""

import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from ashare_quant.cli import parse_args, run_experiment
from ashare_quant.web import results
from ashare_quant.web.audit import audit


def snapshot(root):
    dates = pd.bdate_range("2025-01-06", periods=9).strftime("%Y-%m-%d")
    for folder in ["calendars", "instruments"]:
        (root / folder).mkdir()
    for name, values in [("day", dates[:-1]), ("day_future", dates)]:
        (root / f"calendars/{name}.txt").write_text("\n".join(values) + "\n")
    # A leaves at the first fill. Its prior-day eligibility and later liquidation both matter.
    (root / "instruments/csi300.txt").write_text(
        f"SH600001\t{dates[0]}\t{dates[2]}\nSH600002\t{dates[0]}\t{dates[-1]}\n"
    )
    (root / "instruments/csi500.txt").write_text(f"SH600002\t{dates[0]}\t{dates[-1]}\n")
    for name, prices in [
        ("sh600001", [10, 10.3, 10.6, 10.7, 10.9, 11, 11, 11]),
        ("sh600002", [10, 10, 10, 10, 10.1, 10.2, 10.3, 10.4]),
        ("sh000300", [100] * 8),
        ("sh000905", [100, 100, 100, 110, 120, 130, 140, 150]),
    ]:
        folder = root / "features" / name
        folder.mkdir(parents=True)
        for field, series in {"close": prices, "open": prices, "factor": [1] * 8,
                              "volume": [1e6] * 8, "amount": [100000] * 8, "change": [0] * 8}.items():
            np.array([0, *series], dtype="<f4").tofile(folder / f"{field}.day.bin")


def case(universe="csi300", interval=2, count=1, windows=(2,)):
    return dict(portfolio=dict(universe=universe, exposure=0.8, interval=interval),
                strategies=[dict(name="momentum", weight=1 / len(windows), count=count,
                                 params=dict(lookback=w)) for w in windows])


class BacktestTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(temp))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        snapshot(Path(temp))

    def set_quote(self, field, index, value):
        path = Path(f"features/sh600001/{field}.day.bin")
        data = np.fromfile(path, dtype="<f4")
        data[index + 1] = value
        data.tofile(path)

    def test_valuation_uses_stock_code_order_even_when_qlib_returns_an_unordered_list(self):
        from qlib.backtest.position import Position
        from ashare_quant.portfolio import OrderedPosition

        position = OrderedPosition(cash=0, position_dict={
            code: {"amount": 1, "price": price} for code, price in (("C", 1e16), ("A", 1.), ("B", 1.))
        })
        with patch.object(Position, "get_stock_list", return_value=["C", "B", "A"]):
            self.assertEqual(position.get_stock_list(), ["A", "B", "C"])
            self.assertEqual(position.calculate_value(), 1e16 + 2)

    def test_shared_period_matches_independent_cases_and_preserves_account_isolation(self):
        from qlib.data import D
        from ashare_quant.backtest import prepare_period, simulate
        from ashare_quant.config import parse_config
        from ashare_quant.portfolio import OrderedPosition

        args = parse_args("backtest --config test.json --start 2025-01-09 --end 2025-01-15 --data .".split())
        _, cases = parse_config(json.dumps(dict(version=1, cases={
            "a": case(windows=(1,)), "b": case(), "mix": case(windows=(1, 2)),
        })))
        period = prepare_period(args)
        shared = period.with_cache()
        first = simulate(args, cases["a"], shared)
        simulate(args, cases["b"], shared)
        with patch.object(D, "features", wraps=D.features) as read:
            mix = simulate(args, cases["mix"], shared)
            read.assert_not_called()
        self.assertIsNot(first[3].trade_exchange, mix[3].trade_exchange)
        self.assertIsNot(first[3].trade_exchange.audit, mix[3].trade_exchange.audit)
        self.assertIs(first[3].trade_exchange.quote, mix[3].trade_exchange.quote)
        self.assertTrue(all(isinstance(p, OrderedPosition) for p in mix[2].values()))
        expected = simulate(args, cases["mix"], period)
        self.assertEqual(mix[0], expected[0])
        pd.testing.assert_frame_equal(mix[1], expected[1])
        self.assertEqual(mix[3].orders, expected[3].orders)
        args.slippage_bps = 80
        changed = simulate(args, cases["mix"], shared)
        self.assertNotEqual(mix[3].orders, changed[3].orders)
        pd.testing.assert_frame_equal(changed[1], simulate(args, cases["mix"], period)[1])

    def test_quote_cache_fetches_only_new_codes_and_respects_capacity_fields(self):
        from qlib.data import D
        from ashare_quant.backtest import prepare_period
        from ashare_quant.exchange import OpenExchange, PREVIOUS_AMOUNT

        args = parse_args("backtest --config test.json --start 2025-01-09 --end 2025-01-15 --data .".split())
        period = prepare_period(args).with_cache()
        options = dict(start_time=period.days[0], end_time=period.days[-1], slippage_bps=0)
        a, b = "SH600001", "SH600002"
        OpenExchange(**options, codes=[a], quote_cache=period.quotes)
        with patch.object(D, "features", wraps=D.features) as read:
            both = OpenExchange(**options, codes=[a, b], quote_cache=period.quotes)
            only_b = OpenExchange(**options, codes=[b], quote_cache=period.quotes)
            self.assertEqual([c.args[0] for c in read.call_args_list], [[b]])
        for codes, cached in (([a, b], both), ([b], only_b)):
            independent = OpenExchange(**options, codes=codes)
            pd.testing.assert_frame_equal(cached.quote_df, independent.quote_df)
            self.assertEqual(set(cached.quote.get_all_stock()), set(codes))
        limited = OpenExchange(**options, codes=[a], max_participation=.1, quote_cache=period.quotes)
        self.assertIn(PREVIOUS_AMOUNT, limited.quote_df)
        self.assertNotIn(PREVIOUS_AMOUNT, both.quote_df)

    def test_signal_cache_is_bounded_and_grid_specific(self):
        from ashare_quant.backtest import SignalCache
        cache = SignalCache()
        frame = pd.DataFrame({"$close": [1.0], "$factor": [2.0]})
        grid = ("csi300", (1, 3))
        fields = list(frame)
        self.assertIsNone(cache.lookup(grid, fields))
        cache.store(frame)
        frame.iloc[0, 0] = 99
        self.assertEqual(cache.lookup(grid, fields).iloc[0, 0], 1)
        self.assertIsNone(cache.lookup(grid, ["$close"]))
        self.assertIsNone(cache.lookup(("csi300", (1, 2)), fields))
        cache.max_bytes = 1
        cache.store(frame)
        self.assertIsNone(cache.lookup(("csi300", (1, 2)), fields))

    def execute(self, cases, end="2025-01-15", extra=(), export=True, name=None):
        config = {"version": 1, "cases": cases}
        Path("test.json").write_text(json.dumps(config))
        flags = ["--export-html"] if export else []
        args = parse_args(["backtest", *flags, "--config", "test.json", "--start", "2025-01-09",
                           "--end", end, "--data", ".", "--cash", "100000", *extra])
        root = run_experiment(args, name=name)
        self.assertEqual(json.loads((root / "input.json").read_text()), config)
        self.assertEqual(json.loads((root / "manifest.json").read_text())["status"], "success")
        return root

    def test_benchmark_only_changes_relative_performance(self):
        default = self.execute({"a": case()})
        self.assertEqual(json.loads((default / "config.json").read_text())["benchmark"], "SH000300")
        root = self.execute({"a": case(), "b": case("csi500")}, extra=["--benchmark", "SH000905"])
        for name in ("orders", "positions", "fills"):
            path = f"cases/a/{name}.csv"
            self.assertEqual((default / path).read_bytes(), (root / path).read_bytes())
        np.testing.assert_allclose(pd.read_csv(root / "equity.csv").SH000905, [1.1, 1.2, 1.3, 1.4, 1.5])
        comparison = pd.read_csv(root / "comparison.csv")
        self.assertEqual(comparison.benchmark.tolist(), ["SH000905"] * 2)
        np.testing.assert_allclose(comparison.benchmark_return, 0.5)
        np.testing.assert_allclose(comparison.excess_return, comparison.net_return - 0.5)
        for html in ((root / "comparison.html").read_text(), (root / "cases/a/report.html").read_text(),
                     results.report(root.name, None), results.report(root.name, "a")):
            self.assertIn("中证 500", html)
            self.assertIn("SH000905", html)
            self.assertNotIn("SH000300", html)
        stats = audit(Path("."), root.name, "a")
        self.assertEqual((stats["benchmark_days"], stats["errors"]), (5, 0))
        path = root / "cases/a/equity.csv"
        daily = pd.read_csv(path)
        daily.loc[0, "benchmark_nav"] = 1.2
        daily.to_csv(path, index=False)
        self.assertIn("基准净值", audit(Path("."), root.name, "a")["samples"][0]["message"])
        with self.assertRaisesRegex(ValueError, "基准净值"):
            results.report(root.name, None)

    def test_result_benchmark_matches_independent_report_without_writes(self):
        cases = {"a": case(), "b": case("csi500")}
        root = self.execute(cases)
        files = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        reference = self.execute(cases, extra=["--benchmark", "SH000905"])
        Path("calendars").rename("removed-calendar")
        Path("features").rename("removed-quotes")
        for key in ("a", None):
            switched = results.report(root.name, key, benchmark="SH000905")
            expected = results.report(reference.name, key)
            self.assertIn("中证 500", switched)
            self.assertIn("+50.00%", switched)
            self.assertNotIn("SH000300", switched)
            if key is None:
                self.assertIn('href="cases/a/report.html?benchmark=SH000905"', switched)
            for html in (switched, expected):
                series = json.loads(html.split('id="series">')[1].split("</script>")[0])
                self.assertEqual(series["lines"][-1]["nav"], [1.1, 1.2, 1.3, 1.4, 1.5])
        self.assertEqual(files, {p: p.read_bytes() for p in root.rglob("*") if p.is_file()})
        self.assertIn("SH000300", results.report(root.name, "a"))
        with self.assertRaisesRegex(ValueError, "回测基准"):
            results.report(root.name, "a", benchmark="../bad")

    def test_missing_curves_backfilled_once_and_verified_against_equity(self):
        from ashare_quant.benchmarks import archive_benchmarks

        root = self.execute({"a": case()})
        archive = root / "benchmarks.json"
        config = results.read(root, "config.json")
        manifest = results.read(root, "manifest.json")
        before = results.read(root, archive.name)["periods"][0]["curves"]
        self.assertEqual(set(before), {"SH000300", "SH000905"})
        archive.unlink()
        with self.assertRaisesRegex(ValueError, "补录"):
            results.report(root.name, "a", benchmark="SH000905")
        data = Path("fresh")
        data.mkdir()
        snapshot(data)

        def fill(**kwargs):
            return archive_benchmarks(root, config, data, manifest=manifest, **kwargs)

        self.assertEqual(fill(dry_run=True)[0], 2)
        self.assertFalse(archive.exists())
        source = data / "features/sh000300/close.day.bin"
        prices = np.fromfile(source, dtype="<f4")
        prices[5] = 90  # Mismatch in the middle, with an unchanged final return.
        prices.tofile(source)
        with self.assertRaisesRegex(ValueError, "原基准曲线"):
            fill()
        self.assertFalse(archive.exists())
        prices[5] = 100
        prices.tofile(source)
        self.assertEqual(fill()[0], 2)
        folder = data / "features/sh000906"
        folder.mkdir()
        prices.tofile(folder / "close.day.bin")
        (prices * np.arange(9, dtype="<f4")).tofile(data / "features/sh000905/close.day.bin")
        self.assertEqual(fill()[0], 1)
        saved = results.read(root, archive.name)["periods"][0]["curves"]
        self.assertEqual(saved["SH000300"]["snapshot"], config["snapshot"])
        self.assertEqual(saved["SH000905"]["snapshot"], "fresh")
        self.assertEqual(saved["SH000905"]["nav"], before["SH000905"]["nav"])
        self.assertEqual(saved["SH000906"]["nav"], [1.0] * 5)
        stamp = archive.stat().st_mtime_ns
        self.assertEqual(fill()[0], 0)
        self.assertEqual(archive.stat().st_mtime_ns, stamp)

    def test_partial_coverage_is_per_period_and_never_repaired_on_read(self):
        raw = json.dumps({"version": 1, "cases": {"a": case()}}).encode()
        args = parse_args("backtest --config test.json --data . --period 2025-01-09 2025-01-10 "
                          "--period 2025-01-13 2025-01-15".split())
        path = Path("features/sh000905/close.day.bin")
        prices = np.fromfile(path, dtype="<f4")
        prices[-1] = np.nan
        prices.tofile(path)
        root = run_experiment(args, raw=raw)
        config = results.read(root, "config.json")
        prices[-1] = 150
        prices.tofile(path)
        view = results.benchmark_view(root, config, "SH000905", 1)
        self.assertEqual(view["nav"], [1.1, 1.2])
        self.assertIsNone(view["returns"][1])
        for period in (None, 2):
            with self.assertRaisesRegex(ValueError, "第 2 段.*2025-01-15"):
                results.benchmark_view(root, config, "SH000905", period)
        self.assertIn("中证 500", results.report(root.name, "a~1", benchmark="SH000905"))

    def test_benchmark_requires_previous_and_daily_closes(self):
        for index in (2, 4):
            prices = np.ones(8)
            prices[index] = np.nan
            np.array([0, *prices], dtype="<f4").tofile("features/sh000905/close.day.bin")
            with self.assertRaisesRegex(ValueError, "基准 中证 500.*缺少有效收盘价"):
                self.execute({"a": case()}, extra=["--benchmark", "SH000905"])
        self.assertFalse(Path("runs").exists())

    def test_factor_library_strategies_run_in_independent_accounts(self):
        # Only the initial signal has two members for the cross-sectional ranking.
        cases = {}
        for name in ("low_volatility", "multi_factor", "volume_momentum"):
            config = case(interval=20)
            signal = config["strategies"][0]
            signal["name"] = name
            if name == "volume_momentum":
                signal["params"]["short_window"] = 1
            cases[name] = config
        root = self.execute(cases)
        for name in cases:
            with self.subTest(name=name):
                folder = root / "cases" / name
                self.assertFalse(pd.read_csv(folder / "fills.csv").empty)
                self.assertEqual(pd.read_csv(folder / "contributions.csv").strategy.tolist(), [name])

    def test_future_expression_is_rejected(self):
        from unittest.mock import patch
        from ashare_quant import strategies
        with patch.object(strategies.load("momentum"), "fields",
                          return_value={"previous": "Mean(Ref($close, -1), 2)"}):
            with self.assertRaisesRegex(ValueError, "实验未完成"):
                self.execute({"a": case()})
        root, = Path("runs").iterdir()
        state = json.loads((root / "manifest.json").read_text())
        self.assertIn("未来数据", state["cases"]["a"]["error"])

    def test_trade_day_close_cannot_change_open_decision(self):
        first = self.execute({"a": case()}, "2025-01-09") / "cases/a"
        self.set_quote("close", 3, 99)
        second = self.execute({"a": case()}, "2025-01-09") / "cases/a"
        for name in ("targets.csv", "orders.csv"):
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())

    def test_archive_audit_uses_signal_membership_and_limits(self):
        self.set_quote("open", 5, 9.81)
        root = self.execute({"a": case()}, "2025-01-13")
        checked = audit(Path("."), root.name, "a")
        self.assertEqual((checked["errors"], checked["limits"], checked["orders"]), (0, 1, 3))
        folder = root / "cases/a"
        orders = folder / "orders.csv"
        orders.write_text(orders.read_text().replace("limit_down", "lot"))
        picks = folder / "targets.csv"
        picks.write_text(picks.read_text().replace("2025-01-08", "2025-01-09"))
        members = Path("instruments/csi300.txt")
        members.write_text(members.read_text().replace("2025-01-08", "2025-01-07"))
        checked = audit(Path("."), root.name, "a")
        self.assertEqual(checked["errors"], 3, checked)

    def test_audit_detects_missing_action_even_if_counts_agree(self):
        for index in range(4, 8):
            self.set_quote("factor", index, 1.1)
        root = self.execute({"a": case()}, "2025-01-13")
        folder = root / "cases/a"
        actions = folder / "actions.csv"
        actions.write_text(actions.read_text().splitlines()[0] + "\n")
        metrics = folder / "metrics.json"
        metrics.write_text(json.dumps(json.loads(metrics.read_text()) | dict(corporate_actions=0)))
        checked = audit(Path("."), root.name, "a")
        self.assertEqual(checked["errors"], 1)
        self.assertIn("缺少分红", checked["samples"][0]["message"])

    def test_batch_summary_matches_independent_accounts(self):
        from ashare_quant.web import jobs
        jobs.initialize()
        raw = json.dumps({"version": 1, "cases": {"base": case()}}).encode()
        argv = ["backtest", "--config", "web.json", "--data", ".", "--cash", "100000"]
        argv.extend(["--benchmark", "SH000905"])
        args = parse_args([*argv, "--period", "2025-01-09", "2025-01-11",
                           "--period", "2025-01-12", "2025-01-15"])
        batch = dict(grid={"0.params.lookback": [1, 2], "interval": [1, 2]}, holdout=True)
        root = run_experiment(args, raw=raw, batch=batch)
        self.assertFalse((root / "cases").exists())
        self.assertTrue((root / "manifest.json").is_file())
        self.assertEqual({f.name for f in root.iterdir()}, {"manifest.json", "input.json", "config.json", "benchmarks.json"})
        item, = results.history()
        self.assertEqual(item["options"]["benchmark"], "SH000905")
        self.assertEqual(item["batch"]["completed"], 8)
        from ashare_quant.benchmarks import archive_benchmarks
        cfg = results.read(root, "config.json")
        manifest = results.read(root, "manifest.json")
        (root / "benchmarks.json").unlink()
        part = next(iter(manifest["cases"].values()))["periods"][1]
        part["metrics"]["benchmark_return"] = -0.5
        with self.assertRaisesRegex(ValueError, "第 2 段.*原基准收益"):
            archive_benchmarks(root, cfg, Path("."), manifest=manifest)
        self.assertFalse((root / "benchmarks.json").exists())
        archive_benchmarks(root, cfg, Path("."), manifest=results.read(root, "manifest.json"))
        self.assertEqual(item["batch"]["groups"], 4)
        saved = results.read(root, "config.json")
        summary = results.benchmark_view(root, saved, "SH000300")
        self.assertEqual(summary["returns"], [0, 0])
        series = results.benchmark_view(root, saved, "SH000905", 2)
        np.testing.assert_allclose(series["returns"], [0.2, 0.25])
        self.assertEqual(series["dates"][0], "2025-01-13")
        self.assertEqual(series["nav"][-1], 1.25)
        self.assertTrue(item["batch"]["holdout"])
        self.assertEqual(item["cases"][0]["config"], case())
        rows = results.batch_details(root.name)
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[-1]["config"], case())
        other = run_experiment(args, raw=raw)
        for i, part in enumerate(rows[-1]["parts"], 1):
            metrics = json.loads((other / f"cases/base/p{i}/metrics.json").read_text())
            for name, number in part["metrics"].items():
                self.assertAlmostEqual(metrics[name], number)
        with self.assertRaises(FileNotFoundError):
            results.report(root.name, None)
        with self.assertRaises(FileNotFoundError):
            results.artifact(root.name, "g1~1", "equity.csv")
        with self.assertRaises(FileNotFoundError):
            results.delete_case(root.name, "g1", ["g1"])
        results.delete_case(root.name, "base", ["base"])
        self.assertFalse(root.exists())
        self.assertTrue(other.exists())

    def test_single_custom_interval_batch_keeps_partial_results(self):
        from ashare_quant.web import jobs
        jobs.initialize()
        raw = json.dumps({"version": 1, "cases": {"base": case()}}).encode()
        args = parse_args(["backtest", "--config", "web.json", "--data", ".",
                           "--start", "2025-01-09", "--end", "2025-01-15"])
        with self.assertRaisesRegex(ValueError, "实验未完成"):
            run_experiment(args, raw=raw, batch=dict(grid={"0.count": [1, 500]}))
        item, = results.history()
        self.assertEqual(item["status"], "incomplete")
        self.assertEqual(item["batch"]["completed"], 1)
        self.assertEqual(item["batch"]["failed"], 1)
        first, second = results.batch_details(item["id"])
        self.assertIn("net_return", first["parts"][0]["metrics"])
        self.assertIn("error", second["parts"][0])
        self.assertNotIn("metrics", second["parts"][0])

    def test_independent_periods_match_standalone_and_keep_case_identity(self):
        from ashare_quant.web import jobs
        jobs.initialize()
        config = {"version": 1, "cases": {"a": case(), "b": case("csi500")}}
        raw = json.dumps(config).encode()
        argv = ["backtest", "--config", "test.json", "--data", ".", "--cash", "100000"]
        argv.extend(["--benchmark", "SH000905"])
        args = parse_args([*argv, "--period", "2025-01-09", "2025-01-11",
                           "--period", "2025-01-12", "2025-01-15", "--export-html"])
        updates = []
        root = run_experiment(args, raw=raw, progress=lambda _, stage, value: updates.append((stage, value)))
        self.assertTrue(any("第 2/2 段" in stage for stage, _ in updates))
        self.assertEqual([p for _, p in updates], sorted(p for _, p in updates))
        self.assertEqual(updates[-1][1], 99)
        self.assertEqual((root / "input.json").read_bytes(), raw)
        self.assertFalse((root / "equity.csv").exists())
        summary = pd.read_csv(root / "periods.csv")
        self.assertEqual(list(summary["benchmark"]), ["SH000905"] * 4)
        self.assertIn("中证 500", results.report(root.name, None))
        self.assertAlmostEqual(summary.benchmark_return.iloc[-1], 150 / 120 - 1)
        switched = results.report(root.name, None, benchmark="SH000300")
        self.assertIn('href="cases/a~2/report.html?benchmark=SH000300"', switched)
        self.assertIn(f'href="/#periods/{root.name}/2"', switched)
        self.assertNotIn('class="periodLink"', results.report(root.name, None, link_cases=False))
        self.assertNotIn("SH000905", switched)
        self.assertIn("SH000300", results.report(root.name, "a~2", benchmark="SH000300"))
        self.assertEqual(list(summary["period"]), [1, 1, 2, 2])
        self.assertEqual(list(summary["case"]), ["a", "b"] * 2)
        self.assertEqual(list(summary["initial_cash"]), [100000] * 4)
        self.assertEqual(summary.actual_start.iloc[-1], "2025-01-13")
        self.assertEqual(summary.trading_days.tolist(), [2, 2, 3, 3])
        history, = results.history()
        self.assertEqual(history["status"], "success")
        self.assertEqual(history["options"]["periods"][0]["end"], "2025-01-11")
        self.assertIn("net_return", history["cases"][0]["periods"][1])
        self.assertIn('href="cases/a/p2/report.html"', (root / "comparison.html").read_text())
        self.assertIn('href="cases/a~2/report.html"', results.report(root.name, None))
        self.assertNotIn('href="cases/', results.report(root.name, None, link_cases=False))
        self.assertIn("个股盈亏", results.report(root.name, "a~2"))
        self.assertEqual(results.series(root.name, "a~2", daily=True)["dates"][0], "2025-01-13")
        self.assertEqual(results.records(root.name, "a~2", "orders", "2025-01-13", 1)["rows"][0]["side"], "BUY")
        self.assertAlmostEqual(results.stock_pnl(root.name, "a~2")["total"],
                               summary.final_account.iloc[2] - 100000)
        for key in ("a", "a~0", "a~01", "a~3", "a~..", "a~1~1", "../a~1"):
            with self.subTest(key=key), self.assertRaises(FileNotFoundError):
                results.series(root.name, key)
        solo = run_experiment(parse_args([*argv, "--start", "2025-01-12", "--end", "2025-01-15"]), raw=raw)
        for key in ("a", "b"):
            for name in ("equity", "positions", "orders", "actions", "targets"):
                pd.testing.assert_frame_equal(pd.read_csv(root / "cases" / key / "p2" / f"{name}.csv"),
                                              pd.read_csv(solo / "cases" / key / f"{name}.csv"),
                                              rtol=1e-12, atol=1e-12)
        results.delete_case(root.name, "a", ["a", "b"])
        self.assertFalse((root / "cases/a").exists())
        self.assertEqual(pd.read_csv(root / "periods.csv")["case"].tolist(), ["b", "b"])
        self.assertNotIn("cases/a/", (root / "comparison.html").read_text())
        self.assertIn('class="periodLink" href="cases/b~2/report.html"', results.report(root.name, None))
        self.assertEqual(len(results.series(root.name, "b~1")["nav"]), 2)

    def test_multi_period_strategy_attribution_and_matched_accounts(self):
        mixed = case(windows=(1, 2))
        cases = {"combined": mixed, "solo_1": case(windows=(1,)), "solo_2": case(windows=(2,))}
        args = parse_args(["backtest", "--config", "test.json", "--data", ".", "--cash", "100000",
                           "--period", "2025-01-09", "2025-01-11", "--period", "2025-01-12", "2025-01-15"])
        root = run_experiment(args, raw=json.dumps({"version": 1, "cases": cases}).encode())
        for period in (1, 2):
            name = "combined~" + str(period)
            data = results.attribution(root.name, name)
            self.assertEqual(data["dates"], results.series(root.name, name)["dates"])
            self.assertAlmostEqual(data["total"], results.stock_pnl(root.name, name)["total"])
        with self.assertRaises(FileNotFoundError):
            results.attribution(root.name, "combined")
        file = root / "cases/combined/p2/contributions.csv"
        file.unlink()
        file.symlink_to("../p1/contributions.csv")
        with self.assertRaises(FileNotFoundError):
            results.attribution(root.name, "combined~2")

    def test_failed_period_preserves_other_accounts(self):
        from ashare_quant.web import jobs
        jobs.initialize()
        args = parse_args(["backtest", "--config", "test.json", "--data", ".",
                           "--period", "2025-01-06", "2025-01-07",
                           "--period", "2025-01-09", "2025-01-10",
                           "--period", "2025-01-13", "2025-01-15"])
        raw = json.dumps({"version": 1, "cases": {"a": case(), "b": case(windows=(4,))}}).encode()
        with self.assertRaisesRegex(ValueError, "实验未完成"):
            run_experiment(args, raw=raw)
        summary, = results.history()
        self.assertEqual(summary["status"], "incomplete")
        self.assertEqual([w["status"] for w in summary["cases"][1]["periods"]], ["failed", "failed", "success"])
        self.assertEqual(len(results.series(summary["id"], "b~3")["nav"]), 3)
        self.assertEqual(len(results.series(summary["id"], "a~2")["nav"]), 2)
        html = results.report(summary["id"], None)
        self.assertIn("预热", html)
        self.assertNotIn('class="periodLink" href="cases/a~1/', html)
        self.assertIn('class="periodLink" href="cases/a~2/report.html"', html)
        with self.assertRaises(FileNotFoundError):
            results.series(summary["id"], "b~2")

    def test_run_name_reaches_history_and_can_be_edited(self):
        from ashare_quant.web import jobs
        jobs.initialize()
        root = self.execute({"a": case()}, name="自选组合")
        self.assertEqual(results.history()[0]["name"], "自选组合")
        results.annotate(root.name, {"name": "新名称"})
        self.assertEqual(results.history(force=True)[0]["name"], "新名称")

    def test_compact_run_and_on_demand_reports(self):
        root = self.execute({"a": case(), "b": case("csi500")}, export=False)
        html = results.report(root.name, "a")
        for title in ("个股盈亏", "完整交易", "期末模拟持仓", "成本/股", "最近交易记录", "委托参考价/股", "成交股数"):
            self.assertIn(title, html)
        series = results.series(root.name, "a", daily=True)
        days = series["account"]
        self.assertEqual([row["positions"] for row in days], [1] * 5)
        self.assertEqual([row["orders"] for row in days[:3]], [1, 0, 2])
        self.assertAlmostEqual(days[0]["cash"] + days[0]["value"], days[0]["total"])
        first = results.records(root.name, "a", "orders", series["dates"][0], 1)["rows"][0]
        # The order itself is rounded to a board lot, so it fills in full.
        self.assertEqual(first["execution"], "全部成交")
        self.assertEqual(float(first["reference_cny"]), 10.70)
        self.assertEqual(float(first["price_cny"]), 10.71)
        self.assertEqual(float(first["filled_shares"]), 7500)
        self.assertEqual(float(first["requested_shares"]), 7500)
        self.assertIn('href="cases/a/report.html"', results.report(root.name, None))
        download = results.report(root.name, None, link_cases=False)
        self.assertIn("绩效对比", download)
        self.assertNotIn('href="cases/', download)
        self.assertFalse(list(root.rglob("*.html")))
        self.assertFalse(list(root.rglob("*.png")))
        equity = root / "cases/a/equity.csv"
        equity.unlink()
        equity.symlink_to((root / "cases/b/equity.csv").resolve())
        with self.assertRaises(FileNotFoundError):
            results.report(root.name, "a")

    def test_net_orders_and_independent_accounts(self):
        mixed = case(windows=(1, 2))
        other = case("csi500", interval=1)
        root = self.execute({"mixed": mixed, "other": other})
        self.assertTrue((root / "comparison.html").is_file())
        folder = root / "cases/mixed"
        daily = pd.read_csv(folder / "equity.csv")
        np.testing.assert_allclose(daily.net_return, daily["return"] - daily.cost, atol=1e-12)
        self.assertAlmostEqual(daily.net_return.iloc[0], daily.nav.iloc[0] - 1)
        monthly = pd.read_csv(root / "monthly.csv").set_index("case")
        self.assertEqual(set(monthly.index), {"mixed", "other"})
        self.assertAlmostEqual(monthly.loc["mixed", "net_return"], daily.nav.iloc[-1] - 1)
        attribution = results.attribution(root.name, "mixed")
        self.assertEqual(attribution["dates"], daily.datetime.tolist())
        self.assertEqual(attribution["held_days"], attribution["shared_days"])
        first, second = attribution["strategies"]
        np.testing.assert_allclose(np.add(first["curve"], second["curve"]), daily.account - 100000, atol=.01)
        self.assertAlmostEqual(first["total"], second["total"], delta=.05)
        comparison = pd.read_csv(root / "comparison.csv").set_index("case")
        metrics = json.loads((folder / "metrics.json").read_text())
        for field in ("annualized_return", "max_drawdown", "average_daily_turnover", "monthly_win_rate"):
            self.assertAlmostEqual(comparison.loc["mixed", field], metrics[field])
        for path in (folder / "report.html", root / "comparison.html"):
            html = path.read_text(encoding="utf-8")
            self.assertIn('min="-1" step="1" id="timeline"', html)
            self.assertIn("累计收益曲线", html)
            self.assertIn(f'<b>{metrics["net_return"]:+.2%}</b>', html)
            self.assertIn("样本不足一个交易年", html)
            self.assertNotIn("<script src=", html)
        targets = pd.read_csv(folder / "targets.csv")
        self.assertEqual(targets.instrument.tolist(), ["SH600001", "SH600002", "SH600002"])
        np.testing.assert_allclose(targets.target_weight, 0.8)
        parts = pd.read_csv(folder / "contributions.csv")
        self.assertEqual(parts.strategy_index.tolist(), [0, 1] * 3)
        np.testing.assert_allclose(parts.contribution, 0.4)
        self.assertNotEqual(parts.score.iloc[0], parts.score.iloc[1])
        orders = pd.read_csv(folder / "orders.csv")
        self.assertFalse(orders.duplicated(["trade_date", "instrument"]).any())
        self.assertEqual(orders.side.tolist()[:3], ["BUY", "SELL", "BUY"])
        other_targets = pd.read_csv(root / "cases/other/targets.csv")
        self.assertEqual(other_targets.instrument.tolist(), ["SH600002"] * 5)
        alone = self.execute({"mixed": mixed})
        self.assertFalse((alone / "comparison.html").exists())
        self.assertFalse((alone / "monthly.csv").exists())
        pd.testing.assert_frame_equal(pd.read_csv(folder / "monthly.csv"),
                                      pd.read_csv(alone / "cases/mixed/monthly.csv"))
        pd.testing.assert_frame_equal(pd.read_csv(folder / "equity.csv"),
                                      pd.read_csv(alone / "cases/mixed/equity.csv"))

    def test_failure_retains_successful_cases(self):
        with self.assertRaisesRegex(ValueError, "实验未完成"):
            self.execute({"too_many": case(count=3), "warmup": case(windows=(10,)),
                          "missing": case("csi800"), "ok": case()})
        root, = Path("runs").iterdir()
        status = json.loads((root / "manifest.json").read_text())
        self.assertEqual(status["status"], "incomplete")
        self.assertIn("预热", status["cases"]["warmup"]["error"])
        self.assertIn("csi800", status["cases"]["missing"]["error"])
        self.assertIn("有效成分", status["cases"]["too_many"]["error"])
        self.assertTrue((root / "cases/ok/report.html").is_file())
        self.assertFalse((root / "comparison.html").exists())

    def test_failed_sale_does_not_fund_next_buy(self):
        self.set_quote("open", 5, 9.81)  # previous close 10.90
        folder = self.execute({"a": case()}, "2025-01-13") / "cases/a"
        buy, sell, next_buy = pd.read_csv(folder / "orders.csv").itertuples()
        self.assertEqual(sell.reason, "limit_down")
        self.assertEqual(sell.status, "unfilled")
        self.assertEqual((sell.value, sell.cost), (0, 0))
        self.assertEqual(sell.reference_cny, 9.81)
        self.assertAlmostEqual(sell.requested_shares, buy.filled_shares)
        self.assertEqual(sell.filled_shares, 0)
        self.assertTrue(pd.isna(sell.price_cny))
        self.assertEqual(next_buy.reason, "cash")
        self.assertEqual(next_buy.status, "reduced")
        self.assertAlmostEqual(next_buy.cash_before, buy.cash_after)
        self.assertLessEqual(next_buy.value + next_buy.cost, next_buy.cash_before)
        self.assertGreaterEqual(next_buy.cash_after, 0)
        self.assertEqual(json.loads((folder / "metrics.json").read_text())["stale_end_holdings"], 0)

    def test_no_affordable_lot_keeps_cash_and_empty_reports(self):
        root = self.execute({"a": case(), "b": case("csi500")}, extra=["--cash", "1000"])
        folder = root / "cases/a"
        for name in ("orders", "fills", "positions"):
            frame = pd.read_csv(folder / f"{name}.csv")
            self.assertTrue(frame.empty)
            self.assertIn("instrument", frame)
            self.assertEqual(results.records(root.name, "a", name, None, 1)["total"], 0)
        daily = results.series(root.name, "a", daily=True)["account"]
        self.assertEqual(len(daily), 5)
        for day in daily:
            self.assertEqual((day["cash"], day["total"], day["value"]), (1000, 1000, 0))
            self.assertEqual((day["orders"], day["positions"]), (0, 0))
        self.assertIn("共 0 笔委托", results.report(root.name, "a"))
        pnl = results.stock_pnl(root.name, "a")
        self.assertEqual(pnl["stocks"], [])
        self.assertEqual(pnl["total"], 0)
        self.assertIsNone(pnl["win_rate"])
        self.assertIn("本次回测没有成交", results.report(root.name, "a"))
        self.assertTrue((root / "comparison.html").exists())

    def test_missing_open_cannot_use_close(self):
        self.set_quote("open", 3, np.nan)
        folder = self.execute({"a": case()}, "2025-01-09") / "cases/a"
        order, = pd.read_csv(folder / "orders.csv").itertuples()
        self.assertEqual(order.reason, "invalid_open")
        self.assertEqual((order.cash_after, order.value, order.cost), (100000, 0, 0))
        self.assertTrue(pd.read_csv(folder / "positions.csv").empty)

    def test_missing_factor_affects_only_bad_security(self):
        self.set_quote("factor", 3, np.nan)
        folder = self.execute({"a": case(count=2)}, "2025-01-09") / "cases/a"
        first, second = pd.read_csv(folder / "orders.csv").itertuples()
        checked = audit(Path("."), folder.parents[1].name, "a")
        self.assertEqual((checked["missing"], checked["errors"]), (1, 0), checked)
        self.assertEqual(first.reason, "invalid_factor")
        # Sized with the signal day's factor, still a whole board lot.
        self.assertGreater(first.requested_shares, 0)
        self.assertEqual(first.requested_shares % 100, 0)
        self.assertTrue(pd.isna(first.reference_cny))
        self.assertEqual(first.filled_shares, 0)
        self.assertEqual(second.filled_shares, 4000)
        self.assertEqual(second.reason, "filled")

    def test_adjusted_shares_and_buy_fees(self):
        self.set_quote("factor", 3, 0.5)
        folder = self.execute({"a": case()}, "2025-01-10") / "cases/a"
        buy, = pd.read_csv(folder / "orders.csv").itertuples()
        first, second = pd.read_csv(folder / "positions.csv").itertuples()
        self.assertEqual(buy.filled_shares, 3700)
        self.assertEqual(buy.reference_cny, 21.4)
        self.assertEqual(first.shares, buy.filled_shares)
        self.assertAlmostEqual(first.cost_per_share, (buy.value + buy.cost) / first.shares)
        self.assertEqual(second.shares, 2 * first.shares)
        self.assertAlmostEqual(second.cost_per_share, first.cost_per_share / 2)
        action, = pd.read_csv(folder / "actions.csv").itertuples()
        self.assertEqual((action.shares_before, action.shares_after, action.cash), (3700, 7400, 0))

    def test_inferred_cash_dividend_keeps_shares(self):
        for index in range(4, 8):
            self.set_quote("factor", index, 1.037)  # a cash dividend of about 3.6% of the close
        folder = self.execute({"a": case()}, "2025-01-13") / "cases/a"
        orders = pd.read_csv(folder / "orders.csv")
        fills = pd.read_csv(folder / "fills.csv")
        positions = pd.read_csv(folder / "positions.csv")
        for column in (orders.requested_shares, fills.filled_shares, positions.shares):
            np.testing.assert_array_equal(column, column.round())
        np.testing.assert_allclose(fills.value, fills.filled_shares * fills.price_cny, rtol=0, atol=1e-6)
        np.testing.assert_allclose(positions.value, positions.shares * positions.price_cny, rtol=0, atol=1e-6)
        action, = pd.read_csv(folder / "actions.csv").itertuples()
        ratio = float(np.float32(1.037))  # factors are stored as float32
        self.assertAlmostEqual(action.ratio, ratio)
        self.assertEqual(action.kind, "cash_dividend")
        self.assertEqual((action.shares_before, action.shares_after, action.bonus_multiple), (7500, 7500, 1))
        dividend = 10.70 * (1 - 1 / ratio)  # D = P * (1 - s / ratio)
        self.assertAlmostEqual(action.dividend_per_share, dividend, places=4)
        self.assertAlmostEqual(action.dividend_cash, 7500 * dividend, delta=0.01)
        self.assertEqual(action.lieu_cash, 0)
        self.assertEqual(action.cash, action.dividend_cash)
        self.assertAlmostEqual(action.reference_cny, 10.70 - dividend)
        buy, sell, _ = orders.itertuples()
        self.assertEqual(buy.requested_shares % 100, 0)
        self.assertEqual((sell.side, sell.requested_shares, sell.filled_shares), ("SELL", 7500, 7500))
        self.assertAlmostEqual(sell.cash_before, buy.cash_after + action.cash)
        held = positions[positions.instrument == "SH600001"]
        self.assertEqual(held.shares.tolist(), [7500, 7500])
        # Total cost is unchanged, so the cost per share is unchanged too.
        self.assertAlmostEqual(held.cost_per_share.iloc[1], held.cost_per_share.iloc[0])
        metrics = json.loads((folder / "metrics.json").read_text())
        self.assertEqual(metrics["corporate_actions"], 1)
        self.assertAlmostEqual(metrics["corporate_action_cash"], action.cash)
        self.assertIn("按复权因子推算", results.report(folder.parents[1].name, "a"))

    def test_inferred_bonus_with_dividend_and_cash_in_lieu(self):
        # 10-for-3 bonus plus 0.20 yuan per share, against the 10.70 close before the ex-date.
        ratio = 10.70 * 1.3 / (10.70 - 0.20)
        for index in range(4, 8):
            self.set_quote("factor", index, ratio)
        folder = self.execute({"a": case()}, "2025-01-13") / "cases/a"
        action, = pd.read_csv(folder / "actions.csv").itertuples()
        checked = audit(Path("."), folder.parents[1].name, "a")
        self.assertEqual((checked["errors"], checked["actions"]), (0, 1), checked)
        self.assertEqual(action.kind, "bonus_and_dividend")
        self.assertAlmostEqual(action.bonus_per_10, 3)
        self.assertAlmostEqual(action.dividend_per_share, 0.20, places=4)
        self.assertEqual((action.shares_before, action.shares_after), (7500, 9750))
        self.assertAlmostEqual(action.dividend_cash, 1500, delta=0.01)
        self.assertEqual(action.lieu_cash, 0)
        stock = results.stock_pnl(folder.parents[1].name, "a", "SH600001")
        self.assertEqual(stock["closed"], 1)
        self.assertAlmostEqual(stock["income"], action.cash)
        self.assertEqual(stock["events"][1]["remaining"], 9750)
        positions = pd.read_csv(folder / "positions.csv")
        np.testing.assert_array_equal(positions.shares, positions.shares.round())
        orders = pd.read_csv(folder / "orders.csv")
        self.assertEqual(orders.requested_shares.iloc[1], 9750)

    def test_average_cost_after_add_trim_sell_and_reentry(self):
        from ashare_quant.report import holding_details

        holdings = pd.DataFrame(dict(date=[1, 2, 3, 5], instrument=["A"] * 4, shares=[100, 300, 200, 100]))
        fills = pd.DataFrame([
            (1, "A", "BUY", 100, 1000, 5), (2, "A", "BUY", 200, 2400, 5),
            (3, "A", "SELL", 100, 1500, 5), (4, "A", "SELL", 200, 2800, 5),
            (5, "A", "BUY", 100, 800, 5),
        ], columns=["trade_date", "instrument", "side", "filled_shares", "value", "cost"])
        holding_details(holdings, fills)
        np.testing.assert_allclose(holdings.cost_per_share, [10.05, 3410/300, 3410/300, 8.05])
        # A 10-for-3 bonus issue keeps the total cost and spreads it over more shares.
        holdings = pd.DataFrame(dict(date=[1, 2], instrument=["A"] * 2, shares=[100, 130]))
        actions = pd.DataFrame(dict(date=[2], instrument=["A"], shares_before=[100], shares_after=[130]))
        holding_details(holdings, fills.iloc[:1], actions)
        np.testing.assert_allclose(holdings.cost_per_share, [10.05, 1005 / 130])
        holdings = pd.DataFrame(dict(date=[1], instrument=["A"], shares=[100.5]))
        with self.assertRaisesRegex(ValueError, "持仓股数不是整数"):
            holding_details(holdings, fills.iloc[:1].assign(filled_shares=100.5))

    def test_close_not_used_at_open_and_stale_valuation_flagged(self):
        self.set_quote("close", 3, np.nan)
        self.set_quote("close", 4, 0)
        self.set_quote("volume", 3, 0)
        folder = self.execute({"a": case()}, "2025-01-10") / "cases/a"
        order, = pd.read_csv(folder / "orders.csv").itertuples()
        self.assertGreater(order.value, 0)
        positions = pd.read_csv(folder / "positions.csv")
        self.assertEqual(positions.stale.tolist(), [True, True])
        np.testing.assert_allclose(positions.price_cny, order.price_cny)
        self.assertIn("期末仍有 1 只", (folder / "report.html").read_text())

    def test_invalid_previous_after_leaving_universe(self):
        self.set_quote("close", 4, np.nan)
        folder = self.execute({"a": case()}, "2025-01-13") / "cases/a"
        orders = pd.read_csv(folder / "orders.csv")
        self.assertEqual(orders.reason.iloc[1], "invalid_previous")
        self.assertEqual(pd.read_csv(folder / "coverage.csv").members.tolist(), [2, 1])
        self.assertEqual(json.loads((folder / "metrics.json").read_text())["stale_holding_days"], 1)

    def test_signal_coverage_includes_excluded_codes(self):
        self.set_quote("close", 2, np.nan)
        folder = self.execute({"a": case()}, "2025-01-09") / "cases/a"
        day, = pd.read_csv(folder / "coverage.csv").itertuples()
        self.assertEqual((day.members, day.valid_close, day.missing_close), (2, 1, 1))
        self.assertEqual(day.missing_codes, "SH600001")
        self.assertEqual(pd.read_csv(folder / "targets.csv").instrument.tolist(), ["SH600002"])

    def test_zero_fee_cash_limit_and_rounding(self):
        self.set_quote("open", 3, 11.50)
        full = case()
        full["portfolio"]["exposure"] = 1
        folder = self.execute({"a": full}, "2025-01-09",
                              ["--open-cost", "0", "--min-cost", "0", "--slippage-bps", "0"]) / "cases/a"
        order, = pd.read_csv(folder / "orders.csv").itertuples()
        self.assertEqual(order.reason, "cash")
        self.assertEqual(order.filled_shares, 8600)
        self.assertEqual(order.cash_after, 1100)

    def test_slippage_and_fee_override(self):
        Path("configs").mkdir()
        Path("configs/runtime.json").write_text(json.dumps({
            "trading": {"slippage_bps": 10, "open_cost": 0, "close_cost": 0, "min_cost": 5},
            "cleanup": {"auto_clean": False},
        }))
        root = self.execute({"a": case()}, "2025-01-13", ["--min-cost", "2"])
        folder = root / "cases/a"
        orders = pd.read_csv(folder / "orders.csv")
        np.testing.assert_allclose(orders.price_cny, [10.71, 10.99, 10.21])
        np.testing.assert_allclose(orders.cost, 2)
        expected = orders.filled_shares.sum() * 0.01
        self.assertAlmostEqual(orders.slippage_cost.sum(), expected, places=6)
        settings = json.loads((root / "config.json").read_text())
        self.assertEqual((settings["slippage_bps"], settings["min_cost"], settings["tick_cny"]), (10, 2, 0.01))
        self.assertIn("滑点成本", (folder / "report.html").read_text())

    def test_fees_are_whole_cents_and_no_adjusted_columns(self):
        folder = self.execute({"a": case()}, "2025-01-13",
                              ["--open-cost", "0.00037", "--close-cost", "0.00123", "--min-cost", "0",
                               "--slippage-bps", "0"]) / "cases/a"
        orders = pd.read_csv(folder / "orders.csv")
        raw = [orders.value.iloc[0] * 0.00037, orders.value.iloc[1] * 0.00123]
        self.assertGreater(abs(raw[0] * 100 - round(raw[0] * 100)), 1e-3)  # not whole cents before rounding
        np.testing.assert_allclose(orders.cost * 100, (orders.cost * 100).round(), rtol=0, atol=1e-6)
        np.testing.assert_allclose(orders.cost.iloc[:2], np.round(np.array(raw) + 1e-9, 2), rtol=0, atol=1e-9)
        buy = orders.iloc[0]
        self.assertAlmostEqual(buy.cash_after, buy.cash_before - buy.value - buy.cost, places=6)
        for name in ("orders", "fills", "positions"):
            frame = pd.read_csv(folder / f"{name}.csv")
            self.assertEqual([c for c in frame.columns if c.endswith("_adj")], [])

    def test_capacity_uses_previous_amount_on_both_sides(self):
        self.set_quote("amount", 2, 350)  # 350,000 yuan -> 3,500 yuan
        self.set_quote("amount", 3, 0)  # never use same-day turnover
        self.set_quote("amount", 4, 120)
        folder = self.execute({"a": case()}, "2025-01-13", ["--max-participation", "0.01"]) / "cases/a"
        buy, sell, _ = pd.read_csv(folder / "orders.csv").itertuples()
        for order, shares, limit in [(buy, 300, 3500), (sell, 100, 1200)]:
            self.assertEqual((order.reason, order.status), ("capacity", "reduced"))
            self.assertEqual(order.filled_shares, shares)
            self.assertGreater(order.requested_shares, shares)
            self.assertEqual(order.capacity_cny, limit)
            self.assertLessEqual(order.value, limit)
        self.assertAlmostEqual(sell.cash_after, sell.cash_before + sell.value - sell.cost)
        self.assertIn("超过成交额上限", (folder / "report.html").read_text())

    def test_invalid_prior_capacity_or_switch_off(self):
        self.set_quote("amount", 2, np.nan)
        folder = self.execute({"a": case()}, "2025-01-09", ["--max-participation", "0.01"]) / "cases/a"
        order, = pd.read_csv(folder / "orders.csv").itertuples()
        self.assertEqual((order.reason, order.value, order.cost), ("invalid_amount", 0, 0))
        folder = self.execute({"a": case()}, "2025-01-09") / "cases/a"
        order, = pd.read_csv(folder / "orders.csv").itertuples()
        self.assertGreater(order.value, 0)
        self.assertTrue(pd.isna(order.capacity_cny))
        self.assertIn("未限制成交容量", (folder / "report.html").read_text())

    def test_minimum_tick_and_zero_slippage(self):
        self.set_quote("close", 2, 3)
        self.set_quote("open", 3, 3)
        self.set_quote("close", 0, 2)
        self.set_quote("close", 3, 3)
        self.set_quote("close", 4, 3)
        self.set_quote("open", 5, 3)
        for extra, expected in [([], 2.99), (["--slippage-bps", "0"], 3),
                                (["--min-slippage-ticks", "0"], 3)]:
            folder = self.execute({"a": case()}, "2025-01-13", extra) / "cases/a"
            orders = pd.read_csv(folder / "orders.csv")
            self.assertAlmostEqual(orders.price_cny.iloc[0], 6 - expected)
            self.assertAlmostEqual(orders.price_cny.iloc[1], expected)

    def test_large_request_can_still_buy_one_lot(self):
        from qlib.backtest.decision import Order
        from qlib.backtest.position import Position
        from ashare_quant.backtest import prepare_period
        from ashare_quant.exchange import OpenExchange

        args = parse_args("backtest --config test.json --start 2025-01-09 --end 2025-01-09 --data .".split())
        day = prepare_period(args).days[0]
        exchange = OpenExchange(slippage_bps=10, start_time=day, end_time=day, codes=["SH600002"],
                                open_cost=0.0005, close_cost=0.0015, min_cost=5, max_participation=0)
        for cash, shares in [(2000, 100), (1006, 100), (1005.99, 0), (4, 0),
                             (20030.01, 2000), (20030, 1900),
                             (21031.50, 2000), (21031.51, 2100), (21031.52, 2100)]:
            position = Position(cash=cash)
            order = Order("SH600002", 500000, Order.BUY, day, day + pd.Timedelta(hours=23))
            value, fee, _ = exchange.deal_order(order, position=position, dealt_order_amount={})
            self.assertEqual(order.amount, 500000)
            self.assertEqual(order.deal_amount, shares)
            self.assertAlmostEqual(fee, round(max(5, value * 0.0005) + 1e-9, 2) if shares else 0)
            self.assertAlmostEqual(position.get_cash(), cash - value - fee)
            self.assertGreaterEqual(position.get_cash(), -1e-8)
            self.assertEqual(exchange.audit[day, order.stock_id]["reason"], "cash")

    def test_large_partial_sale_preserves_last_share_until_liquidation(self):
        from shutil import copytree
        from qlib.backtest.decision import Order
        from qlib.backtest.position import Position
        from ashare_quant.backtest import prepare_period
        from ashare_quant.exchange import OpenExchange

        copytree("features/sh600002", "features/sh688001")
        args = parse_args("backtest --config test.json --start 2025-01-09 --end 2025-01-10 --data .".split())
        start, end = prepare_period(args).days
        code = "SH688001"
        exchange = OpenExchange(slippage_bps=0, start_time=start, end_time=end, codes=[code],
                                open_cost=0.0005, close_cost=0.0015, min_cost=5)
        position = Position(cash=0, position_dict={code: {"amount": 200000, "price": 9.5}})
        position.add_count_all("day")
        for day, shares in [(start, 199999), (end, 1)]:
            order = Order(code, shares, Order.SELL, day, day + pd.Timedelta(hours=23))
            cash = position.get_cash()
            value, fee, price = exchange.deal_order(order, position=position, dealt_order_amount={})
            self.assertEqual(order.deal_amount, shares)
            self.assertEqual(value, shares * price)
            self.assertAlmostEqual(position.get_cash(), cash + value - fee)
            if day == start:
                self.assertEqual(position.get_stock_amount(code), 1)
                self.assertEqual(position.get_stock_price(code), 9.5)
                self.assertEqual(position.get_stock_count(code, "day"), 1)
        self.assertFalse(position.check_stock(code))

    def test_fingerprints_are_stable_and_detect_mutations(self):
        def record():
            root = self.execute({"a": case()}, "2025-01-09", ["--hash-snapshot"])
            config = json.loads((root / "config.json").read_text())
            self.assertIn("project_commit", config)
            self.assertIn("project_dirty", config)
            self.assertRegex(config["source_sha256"], r"^[a-f0-9]{64}$")
            self.assertRegex(config["lock_sha256"], r"^[a-f0-9]{64}$")
            self.assertGreater(config["snapshot_files"], 0)
            manifest = json.loads((root / "manifest.json").read_text())
            return config["snapshot_sha256"], manifest["cases"]["a"]["inputs_sha256"]

        original = record()
        self.assertEqual(record(), original)
        self.set_quote("open", 3, 10.65)
        changed = record()
        self.assertNotEqual(original[0], changed[0])
        self.assertNotEqual(original[1], changed[1])

    def test_capacity_smaller_than_one_lot(self):
        self.set_quote("amount", 2, 100)
        folder = self.execute({"a": case()}, "2025-01-09", ["--max-participation", "0.01"]) / "cases/a"
        order, = pd.read_csv(folder / "orders.csv").itertuples()
        self.assertEqual((order.reason, order.status, order.value, order.cost), ("capacity", "unfilled", 0, 0))
        self.assertEqual(order.cash_after, order.cash_before)

    def test_deleting_one_case_updates_comparison_and_keeps_other_reports(self):
        from ashare_quant.web import jobs
        jobs.initialize()
        root = self.execute({"alpha": case(), "beta": case("csi500"), "gamma": case()})
        results.annotate(root.name, {"note": "保留备注"})
        results.delete_case(root.name, "beta", ["alpha", "beta", "gamma"])
        self.assertFalse((root / "cases/beta").exists())
        for name in ("input.json", "config.json", "manifest.json"):
            self.assertEqual(list(results.read(root, name)["cases"]), ["alpha", "gamma"])
        for name in ("comparison.csv", "monthly.csv"):
            self.assertEqual(set(pd.read_csv(root / name)["case"]), {"alpha", "gamma"})
        self.assertNotIn("beta", pd.read_csv(root / "equity.csv").columns)
        self.assertNotIn("cases/beta/", (root / "comparison.html").read_text())
        self.assertIn("cases/gamma/", results.report(root.name, None))
        results.delete_case(root.name, "alpha", ["alpha", "gamma"])
        for name in ("comparison.csv", "monthly.csv", "equity.csv", "comparison.html"):
            self.assertFalse((root / name).exists())
        record, = results.history(force=True)
        self.assertFalse(record["comparison"])
        self.assertEqual(record["note"], "保留备注")
        self.assertIn("期末模拟持仓", results.report(root.name, "gamma"))
