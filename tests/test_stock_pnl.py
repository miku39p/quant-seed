"""Account attribution from archived trades, independent of Qlib and a live provider."""

import tempfile
import unittest
from pathlib import Path

from ashare_quant.stock_pnl import analyze


class StockPnlTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.folder / "equity.csv").write_text(
            "datetime\n2025-01-03\n2025-01-06\n2025-01-07\n2025-01-08\n2025-01-09\n2025-01-10\n")
        self.fills = self.folder / "fills.csv"
        self.fills.write_text(
            "trade_date,instrument,side,filled_shares,price_cny,value,cost\n"
            "2025-01-03,A,BUY,100,10,1000,5\n"
            "2025-01-03,B,BUY,100,5,500,5\n"
            "2025-01-06,A,BUY,200,12,2400,5\n"
            "2025-01-06,B,SELL,100,5.1,510,5\n"
            "2025-01-07,A,SELL,100,15,1500,5\n"
            "2025-01-08,A,SELL,200,14,2800,5\n"
            "2025-01-09,A,BUY,100,8,800,5\n"
            "2025-01-10,A,SELL,100,7,700,5\n")
        self.actions = self.folder / "actions.csv"
        self.actions.write_text("date,instrument,shares_before,shares_after,dividend_cash,lieu_cash,cash\n")
        self.holdings = self.folder / "positions.csv"
        self.holdings.write_text("date,instrument,shares,value,stale\n")
        self.metrics = dict(initial_cash=10000, final_account=10770, trading_days=6, end="2025-01-10",
                            fills=8, fees=40, corporate_actions=0, corporate_action_cash=0)

    def test_closed_round_trips_trim_reentry_flat_and_weekend(self):
        data = analyze(self.folder, self.metrics)
        self.assertEqual((data["total"], data["realized"], data["unrealized"]), (770, 770, 0))
        self.assertEqual([s["instrument"] for s in data["stocks"]], ["A", "B"])
        self.assertEqual((data["closed"], data["wins"], data["losses"], data["flat"]), (3, 1, 1, 1))
        self.assertAlmostEqual(data["win_rate"], 1/3)
        self.assertEqual(data["payoff"], 8)
        self.assertAlmostEqual(data["average_days"], 5/3)
        stock = analyze(self.folder, self.metrics, "A")
        self.assertEqual(stock["fees"], 30)
        self.assertEqual(stock["events"][2]["realized"], 358.33)
        self.assertEqual([r["profit"] for r in stock["events"] if "profit" in r], [880, -110])
        self.assertEqual(sum(round(r["realized"] * 100) for r in stock["events"]), 77000)
        with self.assertRaises(FileNotFoundError):
            analyze(self.folder, self.metrics, "unknown")

    def test_same_day_bonus_income_and_partial_sale_leave_open_shares(self):
        self.fills.write_text(self.fills.read_text().splitlines()[0] + "\n"
                              "2025-01-03,A,BUY,100,10,1000,5\n"
                              "2025-01-06,A,SELL,100,8,800,5\n")
        self.actions.write_text(self.actions.read_text()+"2025-01-06,A,100,150,20,0.12,20.12\n")
        self.holdings.write_text(self.holdings.read_text()+"2025-01-10,A,50,350,True\n")
        self.metrics.update(fills=2, fees=10, corporate_actions=1, corporate_action_cash=20.12,
                            final_account=10160.12)
        data = analyze(self.folder, self.metrics)
        self.assertEqual(data["closed"], 0)
        for key in ("win_rate", "average_days", "payoff"):
            self.assertIsNone(data[key])
        stock = analyze(self.folder, self.metrics, "A")
        self.assertEqual((stock["total"], stock["realized"], stock["unrealized"]), (160.12, 145.12, 15))
        self.assertEqual(stock["shares"], 50)
        self.assertTrue(stock["stale"])
        self.assertEqual([e["side"] for e in stock["events"]], ["BUY", "ACTION", "SELL"])
        self.assertEqual(stock["events"][1]["remaining"], 150)
        self.assertEqual(stock["events"][1]["lieu"], .12)

    def test_refuse_unreconciled_or_missing_records(self):
        for changes in (dict(fills=7), dict(fees=39), dict(final_account=10760), dict(corporate_actions=1)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                analyze(self.folder, self.metrics | changes)
        self.actions.unlink()
        self.actions.symlink_to(self.fills)
        with self.assertRaises(FileNotFoundError):
            analyze(self.folder, self.metrics)
