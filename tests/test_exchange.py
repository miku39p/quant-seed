"""Opening rules for ordinary sessions, including date boundaries and odd lots."""

import unittest
from decimal import Decimal

import numpy as np
import pandas as pd
from qlib.backtest.decision import Order

from ashare_quant.exchange import (OpenExchange, corporate_action, infer_action, price_bounds,
                                  round_fee, rule_for, whole_shares)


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

    def test_capacity_and_reverse_split_to_zero_then_repurchase(self):
        from ashare_quant.report import holding_details

        rule = rule_for("SH600001", pd.Timestamp("2025-01-10"))
        self.assertEqual(rule.round_buy(rule.capacity(3000 - 2e-6, 30)), 0)
        self.assertEqual(rule.round_buy(rule.capacity(3000, 30)), 100)
        holdings = pd.DataFrame(dict(date=[1, 2], instrument=["A", "A"], shares=[1, 100]))
        fills = pd.DataFrame(dict(trade_date=[1, 2], instrument=["A", "A"], side=["BUY", "BUY"],
                                  filled_shares=[1, 100], value=[10, 2000], cost=[0, 5]))
        actions = pd.DataFrame([dict(date=2, instrument="A", shares_before=1, shares_after=0)])
        holding_details(holdings, fills, actions)
        self.assertEqual(holdings.cost_per_share.tolist(), [10, 20.05])

    def test_tick_rounding_and_adjustment(self):
        self.assertEqual(price_bounds(10.05, 1, 10), (9.05, 11.06))
        self.assertEqual(price_bounds(5, 0.5, 20), (4, 6))
        self.assertEqual(price_bounds(0.03, 1, 10), (0.02, 0.04))

    def test_buy_lot_size_by_board(self):
        day = pd.Timestamp("2025-01-01")
        for code, shares, expected in [
            ("SH600001", 199.99, 100), ("SH600001", 99.99, 0), ("SZ000001", 1828.43, 1800),
            ("SZ300001", 250, 200), ("SH688001", 199.99, 0), ("SH688001", 215.99, 215),
            ("SH689009", 200, 200), ("BJ920001", 99.9, 0), ("BJ920001", 101.8, 101),
        ]:
            with self.subTest(code=code, shares=shares):
                rounded = rule_for(code, day).round_buy(shares)
                self.assertEqual(rounded, expected)
                self.assertIsInstance(rounded, int)

    def test_sell_odd_lots_by_board(self):
        day = pd.Timestamp("2025-01-01")
        for code, shares, holding, expected in [
            ("SH600001", 2520, 2520, 2520),  # clear an odd lot in one order
            ("SH600001", 9999, 2520, 2520),
            ("SH600001", 1050, 2520, 1020),  # round lots plus the whole odd remainder
            ("SH600001", 1010, 2520, 1000),
            ("SH600001", 30, 2520, 20),
            ("SH600001", 10, 2520, 0),
            ("SH600001", 50, 80, 0),  # a balance under one lot leaves only in full
            ("SZ300001", 250, 1000, 200),
            ("SH688001", 150, 1000, 0),  # STAR asks need at least 200 shares
            ("SH688001", 333.7, 1000, 333),
            ("SH688001", 100, 150, 0),
            ("SH688001", 150, 150, 150),
            ("BJ920001", 99, 500, 0),
            ("BJ920001", 101.5, 500, 101),
        ]:
            with self.subTest(code=code, shares=shares, holding=holding):
                self.assertEqual(rule_for(code, day).round_sell(shares, holding), expected)
        with self.assertRaisesRegex(ValueError, "股数必须为整数"):
            rule_for("SH600001", day).round_sell(100, 2520.5)

    def test_infer_bonus_and_dividend_from_factor_ratio(self):
        def check(ratio, previous, kind, multiple, dividend, places=4):
            action = infer_action(ratio, previous)
            self.assertEqual(action.kind, kind)
            self.assertAlmostEqual(action.multiple, multiple)
            self.assertAlmostEqual(action.dividend, dividend, places=places)

        # 10-for-4 transfer plus 0.50 yuan per share: ratio = P * s / (P - D).
        check(90.52 * 1.4 / (90.52 - 0.5), 90.52, "bonus_and_dividend", 1.4, 0.5)
        # The SZ300394 ratio from the 2025 momentum run.
        check(1.407782, 90.52, "bonus_and_dividend", 1.4, 0.50, places=3)
        check(25 / 24.5, 25, "cash_dividend", 1.0, 0.5)
        check(2.0, 21.4, "bonus", 2.0, 0)
        check(1.3, 10, "bonus", 1.3, 0)
        # Just below a bonus multiple is factor noise, not a negative dividend.
        check(1.299, 10, "bonus", 1.3, 0)
        # A falling factor cannot hold a dividend.
        check(0.5, 20, "proportional", 0.5, 0)
        with self.assertRaises(ValueError):
            infer_action(1.1, 0)

    def test_corporate_action_keeps_whole_shares(self):
        self.assertEqual(corporate_action(3700, 2, 10.7), (7400, 0.0))
        self.assertEqual(corporate_action(1000, 1.3, 10), (1300, 0.0))  # 10-for-3 bonus issue
        self.assertEqual(corporate_action(7500, 1.037, 10.0), (7777, 5.0))
        self.assertEqual(corporate_action(150, 0.5, 20), (75, 0.0))
        self.assertEqual(whole_shares(100.0000000001), 100)

    def test_fee_rounds_half_up_to_the_cent(self):
        self.assertEqual(round_fee(46.4945), 46.49)
        self.assertEqual(round_fee(46.4949999), 46.49)
        self.assertEqual(round_fee(46.495), 46.5)
        self.assertEqual(round_fee(42.544), 42.54)
        self.assertEqual(round_fee(0.005), 0.01)
        self.assertEqual(round_fee(5), 5.0)
        self.assertEqual(round_fee(0), 0.0)

    def test_quotes_are_converted_to_shares_and_yuan(self):
        ex = OpenExchange.__new__(OpenExchange)
        index = pd.MultiIndex.from_tuples([("SH600001", pd.Timestamp("2025-01-02")),
                                           ("SH600001", pd.Timestamp("2025-01-03"))])
        ex.quote_df = pd.DataFrame({"$open": [0.37, 0.37], "$close": [0.3774, 0.38],
                                    "Ref($close, 1)": [0.37, 0.3774], "$factor": [0.037, np.nan]},
                                   index=index)
        ex._update_limit(None)
        q = ex.quote_df
        np.testing.assert_allclose(q["$open"].iloc[0], 10)
        np.testing.assert_allclose(q["$close"].iloc[0], 10.2)
        self.assertEqual(q["$factor"].iloc[0], 1)
        self.assertEqual(q["$adj_factor"].iloc[0], 0.037)
        # Without a factor the raw close is unknown and the row is rejected at the open.
        self.assertTrue(np.isnan(q["$close"].iloc[1]))
        self.assertTrue(np.isnan(q["$factor"].iloc[1]))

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
            quotes = {"$open": price, "Ref($close, 1)": 10, "$factor": 1, "$adj_factor": 0.5}
            ex.get_quote_info = lambda *args, quotes=quotes: quotes[args[-1]]
            ex.get_factor = lambda *args, quotes=quotes: quotes["$factor"]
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
            # _update_limit divides float32 adjusted quotes by the factor. Prices arrive near a tick.
            quotes = {"$open": (raw * factor - 1e-8) / factor, "Ref($close, 1)": raw,
                      "$factor": 1, "$adj_factor": factor}
            ex.get_quote_info = lambda *args, quotes=quotes: quotes[args[-1]]
            ex.get_factor = lambda *args: 1
            for direction, expected in [(Order.BUY, buy), (Order.SELL, sell)]:
                fill = ex.get_deal_price("SH600001", day, day, direction)
                self.assertAlmostEqual(fill, expected)
