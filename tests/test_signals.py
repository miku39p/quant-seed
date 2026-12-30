"""Unit and integration tests for v0.8 daily stock selection and signal generation."""

import csv
import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from ashare_quant import strategies
from ashare_quant.backtest import Period, make_plan
from ashare_quant.cli import parse_args, run_signals
from ashare_quant.signals import (
    build_case,
    export_signals_csv,
    generate_signals,
    parse_positions,
    resolve_dates,
)
from ashare_quant.strategies._expressions import validate_expressions


def make_snapshot(root: Path):
    dates = pd.bdate_range("2025-01-06", periods=10).strftime("%Y-%m-%d")
    (root / "calendars").mkdir(parents=True, exist_ok=True)
    (root / "instruments").mkdir(parents=True, exist_ok=True)
    (root / "calendars/day.txt").write_text("\n".join(dates[:-1]) + "\n", encoding="utf-8")
    (root / "calendars/day_future.txt").write_text("\n".join(dates) + "\n", encoding="utf-8")

    # 6 instruments across Main(SH60), ChiNext(SZ30), STAR(SH688), BJ, plus one suspended/missing-price stock
    members = [
        ("SH600001", [10.0, 10.2, 10.5, 10.8, 11.2, 11.5, 12.0, 12.4, 13.0], [1.0] * 9),
        ("SZ300001", [20.0, 20.4, 20.8, 21.0, 21.5, 22.0, 22.6, 23.0, 24.0], [1.0] * 9),
        ("SH688001", [15.0, 15.5, 16.0, 16.5, 17.0, 17.5, 18.0, 18.8, 19.5], [1.0] * 9),
        ("BJ430001", [8.0, 8.2, 8.4, 8.6, 8.9, 9.1, 9.5, 9.8, 10.2], [1.0] * 9),
        # High-priced stock adjusted by factor=2.0 -> raw close 300.00 (100 shares = 30,000)
        ("SH600519", [560.0, 565.0, 570.0, 575.0, 580.0, 585.0, 590.0, 595.0, 600.0], [2.0] * 9),
        # Missing price (NaN) on the latest signal day
        ("SZ000002", [12.0, 12.1, 12.2, 12.3, 12.4, 12.5, 12.6, 12.7, np.nan], [1.0] * 9),
        # Limit-up stock (+10% on last day: 10.00 -> 11.00)
        ("SH600010", [9.0, 9.1, 9.2, 9.3, 9.4, 9.5, 9.8, 10.0, 11.0], [1.0] * 9),
    ]
    inst_lines = [f"{code}\t{dates[0]}\t{dates[-1]}" for code, _, _ in members]
    (root / "instruments/csi300.txt").write_text("\n".join(inst_lines) + "\n", encoding="utf-8")

    # Extra held stock outside csi300
    extra = [
        ("SZ000001", [10.0, 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7, 10.8], [1.0] * 9),
    ]
    for code, closes, factors in members + extra:
        folder = root / "features" / code.lower()
        folder.mkdir(parents=True, exist_ok=True)
        for field, arr in {
            "close": closes,
            "open": closes,
            "factor": factors,
            "volume": [1e6] * 9,
            "amount": [1e7] * 9,
            "change": [0.0] * 9,
        }.items():
            np.array([0.0, *arr], dtype="<f4").tofile(folder / f"{field}.day.bin")
    return dates


class SignalEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.tmp))
        self.dates = make_snapshot(self.tmp)

    def test_date_resolution_and_weekend_snapping(self):
        # Default latest trading day
        latest = resolve_dates(self.tmp)
        self.assertEqual(latest["signal_date"], self.dates[-2])
        self.assertEqual(latest["execution_date"], self.dates[-1])
        self.assertFalse(latest["date_snapped"])
        self.assertFalse(latest["execution_date_estimated"])

        # Weekend date 2025-01-12 (Sunday) snaps to Friday 2025-01-10
        snapped = resolve_dates(self.tmp, "2025-01-12")
        self.assertEqual(snapped["requested_date"], "2025-01-12")
        self.assertEqual(snapped["signal_date"], "2025-01-10")
        self.assertTrue(snapped["date_snapped"])
        self.assertEqual(snapped["execution_date"], "2025-01-13")

        with self.assertRaisesRegex(ValueError, "超出本地行情"):
            resolve_dates(self.tmp, self.dates[-1])
        future = self.tmp / "calendars/day_future.txt"
        future.write_text("2025-01-17")
        with self.assertRaisesRegex(ValueError, "日历"):
            resolve_dates(self.tmp)
        future.unlink()
        self.assertTrue(resolve_dates(self.tmp)["execution_date_estimated"])

        # Earlier than calendar start is rejected
        with self.assertRaisesRegex(ValueError, "早于本地行情起始日"):
            resolve_dates(self.tmp, "2024-01-01")

    def test_lookahead_expression_rejected(self):
        import qlib
        from qlib.constant import REG_CN

        qlib.init(provider_uri=str(self.tmp.resolve()), region=REG_CN, kernels=1, logging_level=40)
        validate_expressions(["$close", "Ref($close, 1)", "Ref($close, 5)"])
        with self.assertRaisesRegex(ValueError, "未来数据"):
            validate_expressions(["Ref($close, -1)"])
        with self.assertRaisesRegex(ValueError, "未来数据"):
            validate_expressions(["Delta($close, -1)"])
        with patch.object(strategies.load("momentum"), "fields", return_value={"future": "Delta($close, -1)"}):
            with self.assertRaisesRegex(ValueError, "未来数据"):
                self.top_one()

    def test_board_lot_rounding_fees_coverage_and_limit_flag(self):
        res = generate_signals(
            self.tmp,
            universe="csi300",
            topk=5,
            cash=40_000.0,
            strategy="momentum",
            params={"lookback": 3},
        )
        # Coverage: 7 members, 1 missing price (SZ000002), 6 valid
        self.assertEqual(res["coverage"]["universe_count"], 7)
        self.assertEqual(res["coverage"]["valid_price_count"], 6)
        self.assertEqual(res["coverage"]["missing_price_count"], 1)
        self.assertIn("SZ000002", res["coverage"]["missing_price_codes"])

        by_code = {t["instrument"]: t for t in res["targets"]}
        # SH600010 rose 10.0 -> 11.0 (+10%) on signal_date => flagged limit-up
        self.assertIn("SH600010", by_code)
        self.assertEqual(by_code["SH600010"]["note"], "涨停")

        # Check board-lot rules across SH60 (100/100), SZ30 (100/100), SH688 (200/1), BJ (100/1)
        for code, row in by_code.items():
            sh = row["target_shares"]
            if code.startswith(("SH60", "SZ00", "SZ30")):
                self.assertEqual(sh % 100, 0)
            elif code.startswith("SH688"):
                self.assertTrue(sh == 0 or sh >= 200)
            elif code.startswith("BJ"):
                self.assertTrue(sh == 0 or sh >= 100)

        # Total spend + fees never exceeds cash
        sm = res["summary"]
        self.assertLessEqual(sm["estimated_invested"] + sm["estimated_fees"], 40_000.0 + 1e-6)
        self.assertGreaterEqual(sm["estimated_cash_left"], 0.0)

    def test_multi_strategy_blend_and_unadjusted_price(self):
        res = generate_signals(
            self.tmp,
            universe="csi300",
            topk=3,
            cash=150_000.0,
            strategy_specs=[
                {"name": "momentum", "weight": 0.6, "count": 3, "params": {"lookback": 3}},
                {"name": "reversal", "weight": 0.4, "count": 3, "params": {"lookback": 3}},
            ],
        )
        self.assertTrue(res["multi_strategy"])
        self.assertEqual(len(res["strategies"]), 2)
        total_weight = sum(t["target_weight"] for t in res["targets"])
        self.assertAlmostEqual(total_weight, 1.0, places=5)
        # Reversal picks SH600519 (lowest return); verify unadjusted price = 600 / 2.0 = 300.00
        by_code = {t["instrument"]: t for t in res["targets"]}
        self.assertIn("SH600519", by_code)
        self.assertAlmostEqual(by_code["SH600519"]["reference_price"], 300.0, places=2)
        self.assertIn("sub_scores", by_code["SH600519"])

    def test_rebalance_orders_sell_first_odd_lot_and_unpriced_warning(self):
        # Hold:
        # - SZ000001 (outside csi300, odd lot 150 shares -> full exit allowed!)
        # - SH600001 (in target, overweight 2000 shares -> trim)
        # - SH600999 (no price data -> unpriced warning)
        res = generate_signals(
            self.tmp,
            universe="csi300",
            topk=3,
            cash=10_000.0,
            strategy="momentum",
            params={"lookback": 3},
            positions=[
                {"instrument": "SZ000001", "shares": 150},
                {"instrument": "SH600001", "shares": 2000},
                {"instrument": "SH600999", "shares": 100},
            ],
        )
        self.assertTrue(res["summary"]["has_positions"])
        self.assertEqual(len(res["unpriced_positions"]), 1)
        self.assertEqual(res["unpriced_positions"][0]["instrument"], "SH600999")

        orders = res["rebalance_orders"]
        actions = [o["action"] for o in orders]
        # Verify sell-first ordering: all 卖出 before 买入, 买入 before 保持/警告
        priority = {"卖出": 0, "买入": 1, "保持": 2, "警告": 3}
        self.assertEqual([priority[a] for a in actions], sorted(priority[a] for a in actions))

        by_code = {o["instrument"]: o for o in orders}
        # Odd-lot full exit for SZ000001
        self.assertEqual(by_code["SZ000001"]["action"], "卖出")
        self.assertEqual(by_code["SZ000001"]["delta_shares"], -150)
        self.assertEqual(by_code["SZ000001"]["target_shares"], 0)
        # Unpriced warning for SH600999
        self.assertEqual(by_code["SH600999"]["action"], "警告")
        self.assertEqual(by_code["SH600999"]["target_shares"], 100)
        self.assertEqual(by_code["SH600999"]["delta_shares"], 0)
        self.assertEqual(res["summary"]["total_budget"], 37620)
        self.assert_balanced(res)

    def assert_balanced(self, res):
        sm = res["summary"]
        self.assertGreaterEqual(sm["estimated_cash_left"], 0)
        self.assertEqual(round(sm["total_budget"] * 100), sum(round(sm[k] * 100) for k in (
            "estimated_cash_left", "estimated_fees", "estimated_slippage", "estimated_invested")))

    def top_one(self, **kwargs):
        return generate_signals(self.tmp, topk=1, params={"lookback": 3}, **kwargs)

    def test_existing_target_is_not_bought_again_or_liquidated(self):
        for shares in (100, 150):
            res = self.top_one(cash=0, positions={"SH600010": shares})
            order, = res["rebalance_orders"]
            self.assertEqual((order["action"], order["target_shares"], order["estimated_fee"]),
                             ("保持", shares, 0))
            self.assert_balanced(res)
        res = self.top_one(cash=0, positions={"SH600010": 150}, exposure=2/3)
        self.assertEqual(res["rebalance_orders"][0]["delta_shares"], -50)
        self.assert_balanced(res)

    def test_slippage_and_commission_use_one_cash_ledger(self):
        res = self.top_one(cash=10000)
        self.assertEqual(res["targets"][0]["target_shares"], 900)
        self.assertEqual(res["summary"]["estimated_cash_left"], 86)
        self.assertEqual(res["summary"]["estimated_slippage"], 9)
        self.assert_balanced(res)
        res = self.top_one(cash=0, positions={"SZ000001": 150})
        sell, buy = res["rebalance_orders"]
        self.assertEqual(sell["estimated_value"], 1618.5)
        self.assertEqual(buy["estimated_value"], 1101)
        self.assertEqual(res["summary"]["estimated_cash_left"], 507.5)
        self.assert_balanced(res)

    def test_sale_cannot_spend_missing_cash_on_minimum_fee(self):
        res = self.top_one(cash=0, positions={"SZ000001": 1}, trading_overrides={"min_cost": 15})
        held = next(o for o in res["rebalance_orders"] if o["instrument"] == "SZ000001")
        self.assertEqual(held["target_shares"], 1)
        self.assert_balanced(res)

    def test_capacity_binds_both_sides_and_unsold_shares_retain_value(self):
        res = self.top_one(cash=10000, positions={"SZ000001": 300},
                           trading_overrides={"max_participation": 1.2e-7})
        sell, buy = res["rebalance_orders"]
        self.assertEqual([sell["delta_shares"], buy["delta_shares"]], [-100, 100])
        self.assertIn("成交额限制", sell["note"])
        self.assertEqual(res["summary"]["estimated_invested"], 3260)
        self.assert_balanced(res)

    def test_rank_order_matches_backtest_and_ignores_later_quotes(self):
        specs = [dict(name=name, weight=0.5, params={"lookback": 3}, count=2)
                 for name in ("momentum", "reversal")]
        day = self.dates[-3]
        res = generate_signals(self.tmp, strategy_specs=specs, requested_date=day)
        case, _ = build_case(strategy_specs=specs)
        period = Period(pd.DatetimeIndex([self.dates[-2]]), pd.Timestamp(day), 7, pd.Series(dtype=float))
        plan, *_ = make_plan(case, period)
        expected = [(r["instrument"], r["target_weight"]) for r in plan[period.days[0]]]
        self.assertEqual([(r["instrument"], r["target_weight"]) for r in res["targets"]], expected)
        for field in ("open", "close", "factor"):
            path = self.tmp / f"features/sh600010/{field}.day.bin"
            arr = np.fromfile(path, dtype="<f4")
            arr[-1] = 9999
            arr.tofile(path)
        self.assertEqual(generate_signals(self.tmp, strategy_specs=specs, requested_date=day), res)

    def test_pure_signals_csv(self):
        path = export_signals_csv(self.top_one(pure=True), Path("pure.csv"))
        with path.open(encoding="utf-8-sig") as handle:
            row, = csv.DictReader(handle)
        self.assertEqual(row["instrument"], "SH600010")
        self.assertEqual(row["target_shares"], "")

    def test_missing_selected_factor_cannot_change_the_winner(self):
        path = self.tmp / "features/sh600010/factor.day.bin"
        np.array([0, *([1] * 8), np.nan], dtype="<f4").tofile(path)
        with self.assertRaisesRegex(ValueError, "SH600010"):
            self.top_one()

    def test_cli_respects_config_and_explicit_overrides(self):
        Path("instruments/csi500.txt").write_bytes(Path("instruments/csi300.txt").read_bytes())
        spec = dict(portfolio=dict(universe="csi500", interval=20, exposure=0.75),
                    strategies=[dict(name="momentum", count=2, weight=1, params={"lookback": 3})])
        Path("spec.json").write_text(json.dumps(dict(version=1, cases={"example": spec})))
        argv = ["signals", "--config", "spec.json", "--data", str(self.tmp)]
        with redirect_stdout(io.StringIO()):
            res = run_signals(parse_args(argv))
            override = run_signals(parse_args(argv + ["--universe", "csi300", "--exposure", "0.5", "--topk", "1"]))
        self.assertEqual((res["universe"], res["exposure"], res["interval"], len(res["targets"])),
                         ("csi500", 0.75, 20, 2))
        self.assertEqual((override["universe"], override["exposure"], len(override["targets"])),
                         ("csi300", 0.5, 1))


    def test_parse_positions_formats(self):
        parsed = parse_positions("SH600519 100\nsz000001:500\nSH600519,200")
        self.assertEqual(
            parsed,
            [{"instrument": "SH600519", "shares": 300}, {"instrument": "SZ000001", "shares": 500}],
        )
        with self.assertRaisesRegex(ValueError, "证券代码无效"):
            parse_positions("INVALID 100")

    def test_cli_signals_json_and_csv(self):
        json_out = self.tmp / "out/signals.json"
        csv_out = self.tmp / "out/signals.csv"
        buf = io.StringIO()
        args = parse_args([
            "signals",
            "--strategy", "momentum",
            "--param", "lookback=3",
            "--universe", "csi300",
            "--topk", "3",
            "--cash", "50000",
            "--data", str(self.tmp),
            "--json", str(json_out),
            "--export-csv", str(csv_out),
        ])
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            run_signals(args)
        self.assertIn("目标仓位清单", buf.getvalue())
        self.assertTrue(json_out.is_file())
        self.assertTrue(csv_out.is_file())
        loaded = json.loads(json_out.read_text(encoding="utf-8"))
        self.assertEqual(len(loaded["targets"]), 3)
        with csv_out.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["execution_date"], self.dates[-1])
        self.assertEqual(rows[0]["signal_date"], self.dates[-2])


if __name__ == "__main__":
    unittest.main()
