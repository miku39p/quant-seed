"""Opening rules for ordinary sessions, including date boundaries and odd lots."""

import unittest
from decimal import Decimal

import pandas as pd
from qlib.backtest.decision import Order

from ashare_quant.exchange import OpenExchange, price_bounds, rule_for


class RuleTests(unittest.TestCase):
    def test_board_and_effective_date(self):
        day = pd.Timestamp("2020-08-24")
        self.assertEqual(rule_for("SZ300001", day - pd.Timedelta(days=1)).limit_pct, 10)
        self.assertEqual(rule_for("SZ300001", day).limit_pct, 20)
        self.assertEqual(rule_for("SH688001", day).limit_pct, 20)
        self.assertEqual(rule_for("SZ000001", day).limit_pct, 10)
        self.assertEqual(rule_for("BJ920001", pd.Timestamp("2024-01-01")).limit_pct, 30)
        with self.assertRaises(ValueError):
            rule_for("SH000300", day)
        with self.assertRaises(ValueError):
            rule_for("BJ920001", day)

    def test_tick_rounding_and_adjustment(self):
        self.assertEqual(price_bounds(10.05, 1, 10), (9.05, 11.06))
        self.assertEqual(price_bounds(5, 0.5, 20), (4, 6))
        self.assertEqual(price_bounds(0.03, 1, 10), (0.02, 0.04))

    def test_lot_size_and_factor(self):
        day = pd.Timestamp("2025-01-01")
        for code, amount, factor, expected in [
            ("SH600001", 199.99, 1, 100), ("SH600001", 199.99, 0.5, 0),
            ("SH600001", 201, 0.5, 200), ("SH688001", 199.99, 1, 0),
            ("SH688001", 215.99, 1, 215), ("BJ920001", 101.8, 1, 101),
        ]:
            with self.subTest(code=code, amount=amount):
                self.assertEqual(rule_for(code, day).round_amount(amount, factor), expected)

    def test_open_limit_is_directional_and_bounds_slippage(self):
        ex = OpenExchange.__new__(OpenExchange)
        ex.min_slippage_ticks = 1
        ex.slippage = Decimal("0.03")
        day = pd.Timestamp("2025-01-02")
        for price, code, blocked, buy, sell in [
            (11, "SH600001", Order.BUY, 11, 10.67),
            (9, "SH600001", Order.SELL, 9.27, 9),
            (10.95, "SZ000001", None, 11, 10.62),
            (11, "SZ300001", None, 11.33, 10.67),
            (12, "SH688001", Order.BUY, 12, 11.64),
        ]:
            quotes = {"$open": price, "Ref($close, 1)": 10, "$factor": 1}
            ex.get_quote_info = lambda *args: quotes[args[-1]]
            ex.get_factor = lambda *args: quotes["$factor"]
            for direction, deal in [(Order.BUY, buy), (Order.SELL, sell)]:
                self.assertEqual(ex.check_stock_limit(code, day, day, direction), direction == blocked)
                self.assertAlmostEqual(ex.get_deal_price(code, day, day, direction), deal)

    def test_slippage_on_raw_tick_with_adjustment(self):
        ex = OpenExchange.__new__(OpenExchange)
        day = pd.Timestamp("2025-01-02")
        ex.min_slippage_ticks = 0
        for raw, bps, buy, sell in [(10, 10, 10.01, 9.99), (20, 10, 20.02, 19.98),
                                    (10, 5, 10.01, 9.99), (5, 5, 5, 5), (30, 5, 30.02, 29.98),
                                    (10, 0, 10, 10), (8, 12.5, 8.01, 7.99)]:
            factor = 0.037
            ex.slippage = Decimal(str(bps)) / 10000
            quotes = {"$open": raw * factor - 1e-8, "Ref($close, 1)": raw * factor, "$factor": factor}
            ex.get_quote_info = lambda *args: quotes[args[-1]]
            ex.get_factor = lambda *args: factor
            for direction, expected in [(Order.BUY, buy), (Order.SELL, sell)]:
                fill = ex.get_deal_price("SH600001", day, day, direction)
                self.assertAlmostEqual(fill / factor, expected)
