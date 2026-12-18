"""Accounting tests independent of Qlib and of network data."""

import csv
import tempfile
import unittest
from pathlib import Path

from ashare_quant.attribution import attribute


class AttributionTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.case = dict(portfolio=dict(interval=1, exposure=1), strategies=[
            dict(name="a", weight=.6, count=2), dict(name="b", weight=.4, count=1)])
        self.metrics = dict(initial_cash=10000, final_account=10319.92, fees=.08,
                            end="d4", trading_days=4, corporate_actions=1, corporate_action_cash=20,
                            fills=3, rebalances=4)
        # Day 1, a and b share X in proportion .3 : .4. Day 2 only a selects X.
        # Day 3 moves the selection to b, but no trade happens and ownership stays put.
        self.picks = []
        for date, x, y in (("d1", "X", "X"), ("d2", "X", "Z"), ("d3", "Z", "X"), ("d4", "Z", "Z")):
            self.picks.extend([(date, x, 0, "a", .3), (date, "Y", 0, "a", .3), (date, y, 1, "b", .4)])
        self.write("contributions", "trade_date instrument strategy_index strategy contribution", self.picks)
        self.write("fills", "trade_date instrument side filled_shares value cost price_cny", [
            ("d1", "X", "BUY", 700, 700, .07, 1),
            ("d2", "X", "BUY", 100, 100, .01, 1),
            ("d4", "X", "SELL", 500, 550, 0, 1.1)])
        self.write("actions", "date instrument shares_before shares_after cash dividend_cash lieu_cash", [
            ("d3", "X", 800, 1000, 20, 19.99, .01)])
        self.write("positions", "date instrument shares value", [
            ("d1", "X", 700, 770), ("d2", "X", 800, 800),
            ("d3", "X", 1000, 1000), ("d4", "X", 500, 550)])
        self.write("equity", "datetime value account", [
            ("d1", 770, 10069.93), ("d2", 800, 9999.92),
            ("d3", 1000, 10219.92), ("d4", 550, 10319.92)])

    def write(self, name, keys, records):
        with (self.folder / (name + ".csv")).open("w") as f:
            writer = csv.writer(f)
            writer.writerow(keys.split())
            writer.writerows(records)

    def test_weights_rebalance_partial_exit_and_split(self):
        data = attribute(self.folder, self.case, self.metrics)
        a, b = data["strategies"]
        self.assertEqual(data["total"], 319.92)
        self.assertEqual(a["curve"], [29.97, -.04, 109.96, 159.96])
        self.assertEqual(b["curve"], [39.96, -.04, 109.96, 159.96])
        self.assertEqual((a["income"], b["income"]), (10, 10))
        self.assertEqual((a["fees"], b["fees"]), (.04, .04))
        self.assertAlmostEqual(a["contribution"], .015996)
        self.assertEqual((data["held_days"], data["shared_days"]), (4, 4))
        self.assertEqual((data["selections"], data["shared_picks"]), (10, 2))
        self.assertEqual(a["stocks"][0]["held"], 4)
        self.assertEqual(a["stocks"][0]["picks"], 2)
        self.assertEqual(a["stocks"][1]["held"], 0)

    def test_inconsistent_archive_is_rejected(self):
        for field in ("fees", "final_account", "corporate_action_cash", "fills"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                attribute(self.folder, self.case, self.metrics | {field: 42})
        self.write("contributions", "trade_date instrument strategy_index strategy contribution", self.picks[1:])
        with self.assertRaisesRegex(ValueError, "选股记录不完整"):
            attribute(self.folder, self.case, self.metrics)

    def test_zero_fills_keep_selections_without_pnl(self):
        for name in ("fills", "actions", "positions"):
            self.write(name, "date", [])
        self.write("equity", "datetime value account", [(d, 0, 10000) for d in ("d1", "d2", "d3", "d4")])
        self.metrics.update(final_account=10000, fees=0, corporate_actions=0, corporate_action_cash=0, fills=0)
        data = attribute(self.folder, self.case, self.metrics)
        self.assertEqual(data["held_days"], 0)
        self.assertEqual(data["strategies"][0]["curve"], [0] * 4)
        self.assertTrue(data["strategies"][0]["stocks"])

    def test_daily_mismatch_is_rejected_even_if_final_matches(self):
        self.write("equity", "datetime value account", [("d1", 770, 10010)])
        with self.assertRaisesRegex(ValueError, "d1"):
            attribute(self.folder, self.case, self.metrics)
