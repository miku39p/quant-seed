"""Unit and end-to-end tests for signal-level and account-level risk control."""

import io
import json
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
from starlette.testclient import TestClient

from ashare_quant import paper, risk
from ashare_quant.backtest import make_plan, prepare_period, simulate
from ashare_quant.cli import parse_args, run_experiment
from ashare_quant.config import parse_config
from ashare_quant.signals import generate_signals
from ashare_quant.web import results, signal_tracks
from ashare_quant.web.app import create_app


def build_risk_snapshot(root: Path, *, bench_prices=None, stock_specs=None, n_days=14):
    """Create a deterministic local Qlib snapshot for testing signal and account risk."""
    dates = pd.bdate_range("2025-01-06", periods=n_days + 1).strftime("%Y-%m-%d")
    for folder in ("calendars", "instruments"):
        (root / folder).mkdir(parents=True, exist_ok=True)
    (root / "calendars/day.txt").write_text("\n".join(dates[:-1]) + "\n", encoding="utf-8")
    (root / "calendars/day_future.txt").write_text("\n".join(dates) + "\n", encoding="utf-8")

    if stock_specs is None:
        # SH600001: highest momentum but low liquidity (amount = 1000 千元 = 100 万元)
        # SH600002: second momentum, high liquidity (amount = 100000 千元 = 10000 万元), drops sharply mid-way
        # SH600003: third momentum, high liquidity, rises then pulls back (trailing stop test)
        # SH600004: steady stock, high liquidity
        stock_specs = {
            "SH600001": dict(
                prices=[10.0, 10.5, 11.0, 11.5, 12.0, 12.2, 12.3, 12.4, 12.5, 12.6, 12.7, 12.8, 12.9, 13.0],
                amounts=[1000.0] * n_days,  # 100 万元
            ),
            "SH600002": dict(
                prices=[10.0, 10.2, 10.5, 10.8, 11.0, 11.0, 9.5, 9.4, 9.3, 9.5, 9.6, 9.7, 9.8, 9.9],
                amounts=[100000.0] * n_days,  # 10000 万元
            ),
            "SH600003": dict(
                prices=[10.0, 10.1, 10.2, 10.3, 10.5, 11.5, 12.5, 10.5, 10.4, 10.4, 10.5, 10.6, 10.7, 10.8],
                amounts=[100000.0] * n_days,
            ),
            "SH600004": dict(
                prices=[10.0, 10.0, 10.0, 10.0, 10.0, 10.05, 10.1, 10.15, 10.2, 10.25, 10.3, 10.35, 10.4, 10.45],
                amounts=[100000.0] * n_days,
            ),
        }
    if bench_prices is None:
        # Starts at 100, dips below MA3 around index 4..6, then recovers
        bench_prices = [100.0, 101.0, 102.0, 103.0, 95.0, 94.0, 93.0, 105.0, 106.0, 107.0, 108.0, 109.0, 110.0, 111.0]

    inst_lines = [f"{code}\t{dates[0]}\t{dates[-2]}" for code in stock_specs]
    (root / "instruments/csi300.txt").write_text("\n".join(inst_lines) + "\n", encoding="utf-8")

    all_series = {code.lower(): spec for code, spec in stock_specs.items()}
    all_series["sh000300"] = dict(prices=bench_prices, amounts=[1e7] * n_days)

    for code, spec in all_series.items():
        folder = root / "features" / code
        folder.mkdir(parents=True, exist_ok=True)
        prices = spec["prices"]
        amounts = spec["amounts"]
        for field, series in {
            "close": prices,
            "open": prices,
            "factor": [1.0] * n_days,
            "volume": [1e6] * n_days,
            "amount": amounts,
            "change": [0.0] * n_days,
        }.items():
            np.array([0, *series], dtype="<f4").tofile(folder / f"{field}.day.bin")
    return list(dates[:-1])


class RiskPresetTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(temp))

    def test_crud_validation_and_snapshot_immutability(self):
        sig = risk.create_preset(
            name="沪深300均线过滤",
            kind="signal",
            description="跌破均线减半仓并过滤低成交额",
            config={
                "benchmark_ma": {"enabled": True, "benchmark": "SH000300", "window": 20, "below_exposure": 0.5},
                "max_weight": {"enabled": True, "limit": 0.2, "mode": "redistribute"},
                "min_amount": {"enabled": True, "window": 5, "min_wan": 5000},
            },
        )
        acc = risk.create_preset(
            name="个股止损与组合回撤",
            kind="account",
            config={
                "stop_loss": {"enabled": True, "threshold": 0.1},
                "trailing_stop": {"enabled": True, "drawdown": 0.12, "activation": 0.05},
                "cooldown_days": 5,
                "portfolio_drawdown": {"enabled": True, "max_drawdown": 0.15, "reduced_exposure": 0.0, "recovery_days": 10},
            },
        )
        grouped = risk.grouped_presets()
        self.assertEqual(len(grouped["signal"]), 1)
        self.assertEqual(len(grouped["account"]), 1)
        self.assertEqual(risk.get_preset(sig["id"])["name"], "沪深300均线过滤")

        # Duplicate name rejected
        with self.assertRaises(ValueError):
            risk.create_preset(name="沪深300均线过滤", kind="signal",
                               config={"max_weight": {"enabled": True, "limit": 0.2, "mode": "cash"}})
        # Empty rules rejected
        with self.assertRaises(ValueError):
            risk.create_preset(name="空规则", kind="signal", config={})
        with self.assertRaises(ValueError):
            risk.create_preset(name="空账户规则", kind="account", config={})

        # Snapshot before edit and delete
        snap = risk.snapshot_preset(sig["id"], "signal")
        risk.update_preset(
            sig["id"],
            name="修改后的名称",
            config={"max_weight": {"enabled": True, "limit": 0.1, "mode": "cash"}},
        )
        self.assertEqual(snap["name"], "沪深300均线过滤")
        self.assertIn("benchmark_ma", snap["config"])

        risk.delete_preset(sig["id"])
        with self.assertRaises(FileNotFoundError):
            risk.get_preset(sig["id"])
        # Snapshot still validates cleanly after preset deletion
        self.assertEqual(risk.normalize_signal_risk(snap)["config"]["max_weight"]["limit"], 0.2)
        self.assertEqual(len(risk.list_presets("account")), 1)
        self.assertEqual(risk.delete_preset(acc["id"]), {"id": acc["id"], "deleted": True})


class SignalRiskTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(temp))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.root = Path(temp)
        self.dates = build_risk_snapshot(self.root)

    def test_weight_cap_cash_and_redistribute(self):
        totals = {"SH600001": 0.5, "SH600002": 0.3, "SH600003": 0.1, "SH600004": 0.1}
        cash_risk = risk.normalize_signal_risk({
            "kind": "signal", "name": "留现金上限",
            "config": {"max_weight": {"enabled": True, "limit": 0.25, "mode": "cash"}},
        })
        capped, info = risk.apply_weight_cap(totals, cash_risk)
        self.assertAlmostEqual(capped["SH600001"], 0.25)
        self.assertAlmostEqual(capped["SH600002"], 0.25)
        self.assertAlmostEqual(capped["SH600003"], 0.10)
        self.assertAlmostEqual(sum(capped.values()), 0.70)
        self.assertEqual(info["capped_count"], 2)

        redist_risk = risk.normalize_signal_risk({
            "kind": "signal", "name": "重分配上限",
            "config": {"max_weight": {"enabled": True, "limit": 0.30, "mode": "redistribute"}},
        })
        redist, info2 = risk.apply_weight_cap(totals, redist_risk)
        self.assertAlmostEqual(redist["SH600001"], 0.30)
        self.assertAlmostEqual(redist["SH600002"], 0.30)
        self.assertAlmostEqual(redist["SH600003"], 0.20)
        self.assertAlmostEqual(redist["SH600004"], 0.20)
        self.assertAlmostEqual(sum(redist.values()), 1.0)
        self.assertEqual(info2["capped_count"], 1)

    def test_liquidity_filter_benchmark_ma_and_backtest_signal_consistency(self):
        sig_risk = {
            "kind": "signal",
            "name": "综合信号风控",
            "config": {
                "benchmark_ma": {"enabled": True, "benchmark": "SH000300", "window": 3, "below_exposure": 0.5},
                "min_amount": {"enabled": True, "window": 2, "min_wan": 5000},
                "max_weight": {"enabled": True, "limit": 0.2, "mode": "cash"},
            },
        }
        doc = {
            "version": 1,
            "cases": {
                "with_risk": {
                    "portfolio": {"universe": "csi300", "exposure": 1.0, "interval": 1},
                    "strategies": [{"name": "momentum", "weight": 1, "count": 2, "params": {"lookback": 2}}],
                    "signal_risk": sig_risk,
                }
            },
        }
        _, cases = parse_config(json.dumps(doc))
        case = cases["with_risk"]

        # Day index 4 (2025-01-10): benchmark close 95 < MA3((102+103+95)/3 = 100) -> below_exposure 0.5!
        # SH600001 has amount 100万 < 5000万 -> filtered out BEFORE Top 2!
        # Remaining top 2: SH600002, SH600003. Base share = 1.0 * 0.5 / 2 = 0.25 -> capped at 0.20 (cash)!
        sig_day = self.dates[4]
        res = generate_signals(self.root, requested_date=sig_day, pure=True, backtest_case=(case, "with_risk"))
        self.assertEqual([t["instrument"] for t in res["targets"]], ["SH600002", "SH600003"])
        self.assertNotIn("SH600001", [t["instrument"] for t in res["targets"]])
        self.assertTrue(res["signal_risk_detail"]["benchmark_ma"]["triggered"])
        self.assertEqual(res["signal_risk_detail"]["min_amount"]["filtered_out"], 1)
        for t in res["targets"]:
            self.assertAlmostEqual(t["target_weight"], 0.20, places=6)

        # Verify identical weights in backtest make_plan!
        args = SimpleNamespace(
            data=self.root, start=date.fromisoformat(self.dates[5]),
            end=date.fromisoformat(self.dates[8]), benchmark="SH000300",
        )
        period = prepare_period(args)
        plan, *_ = make_plan(case, period)
        bt_rows = plan[pd.Timestamp(self.dates[5])]
        self.assertEqual(
            [(r["instrument"], round(r["target_weight"], 6)) for r in bt_rows],
            [(t["instrument"], round(t["target_weight"], 6)) for t in res["targets"]],
        )

    def test_benchmark_ma_full_cash_backtest_runs_cleanly(self):
        # Benchmark below MA3 -> exposure 0.0 (full cash)
        doc = {
            "version": 1,
            "cases": {
                "full_cash": {
                    "portfolio": {"universe": "csi300", "exposure": 1.0, "interval": 1},
                    "strategies": [{"name": "momentum", "weight": 1, "count": 2, "params": {"lookback": 2}}],
                    "signal_risk": {
                        "kind": "signal", "name": "跌破空仓",
                        "config": {"benchmark_ma": {"enabled": True, "benchmark": "SH000300", "window": 3, "below_exposure": 0.0}},
                    },
                }
            },
        }
        Path("cash.json").write_text(json.dumps(doc))
        args = parse_args(["backtest", "--config", "cash.json", "--start", self.dates[5],
                           "--end", self.dates[7], "--data", ".", "--cash", "100000"])
        root = run_experiment(args)
        self.assertEqual(json.loads((root / "manifest.json").read_text())["status"], "success")
        metrics = json.loads((root / "cases/full_cash/metrics.json").read_text())
        self.assertAlmostEqual(metrics["final_cash"], 100000.0, places=2)



    def test_no_lookahead_benchmark_ma(self):
        sig_risk = {
            "kind": "signal", "name": "均线无未来验证",
            "config": {"benchmark_ma": {"enabled": True, "benchmark": "SH000300", "window": 3, "below_exposure": 0.5}},
        }
        res1 = generate_signals(self.root, requested_date=self.dates[4], pure=True,
                                universe="csi300", topk=2, strategy="momentum", params={"lookback": 2},
                                signal_risk=sig_risk)
        # Mutate future benchmark prices after dates[4] (indices 5..13) dramatically
        path = self.root / "features/sh000300/close.day.bin"
        arr = np.fromfile(path, dtype="<f4")
        arr[6:] = 500.0
        arr.tofile(path)
        res2 = generate_signals(self.root, requested_date=self.dates[4], pure=True,
                                universe="csi300", topk=2, strategy="momentum", params={"lookback": 2},
                                signal_risk=sig_risk)
        self.assertEqual(res1["targets"], res2["targets"])
        self.assertEqual(res1["signal_risk_detail"], res2["signal_risk_detail"])


class AccountRiskTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(temp))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.root = Path(temp)
        self.dates = build_risk_snapshot(self.root)

    def test_tracker_stop_loss_trailing_stop_cooldown_and_portfolio_drawdown(self):
        acc_risk = {
            "kind": "account",
            "name": "全量账户风控",
            "config": {
                "stop_loss": {"enabled": True, "threshold": 0.10},
                "trailing_stop": {"enabled": True, "drawdown": 0.10, "activation": 0.10},
                "cooldown_days": 2,
                "portfolio_drawdown": {"enabled": True, "max_drawdown": 0.15, "reduced_exposure": 0.5, "recovery_days": 2},
            },
        }
        tracker = risk.AccountRiskTracker(acc_risk, initial_equity=100_000.0)
        tracker.entry_costs = {"SH600001": 10.0, "SH600002": 10.0}
        tracker.peak_closes = {"SH600001": 10.0, "SH600002": 12.0}

        # Corporate action 2-for-1 split on SH600001 should halve entry cost & peak close
        tracker.on_corporate_action("SH600001", multiple=2.0, dividend=0.0, shares_after=200)
        self.assertAlmostEqual(tracker.entry_costs["SH600001"], 5.0)
        self.assertAlmostEqual(tracker.peak_closes["SH600001"], 5.0)

        # Day 1: SH600001 drops to 4.4 (-12% vs cost 5.0 -> stop_loss), SH600002 drops to 10.5 (-12.5% vs peak 12.0, activated +20% -> trailing_stop)
        # Portfolio drops to 84,000 (-16% vs peak 100,000 -> portfolio_drawdown)
        events = tracker.on_close("2025-01-10", 84_000.0, {"SH600001": 4.4, "SH600002": 10.5})
        rules = [e["rule"] for e in events]
        self.assertIn("stop_loss", rules)
        self.assertIn("trailing_stop", rules)
        self.assertIn("portfolio_drawdown", rules)
        self.assertEqual(tracker.cooldowns["SH600001"], 2)
        self.assertEqual(tracker.cooldowns["SH600002"], 2)
        self.assertEqual(tracker.dd_remaining, 2)

        # Next day open (non-rebalance): force sells and portfolio reduction returned and cleared
        act = tracker.consume_open_actions(is_rebalance=False)
        self.assertEqual(act["force_sells"], ["SH600001", "SH600002"])
        self.assertEqual(act["portfolio_reduce"], 0.5)

        # Day 2 close: cooldowns tick to 1, dd_remaining ticks to 1
        tracker.on_close("2025-01-13", 84_000.0, {})
        self.assertEqual(tracker.cooldowns["SH600001"], 1)
        self.assertEqual(tracker.dd_remaining, 1)
        # Rebalance on Day 3 open while still in cooldown & drawdown: blocked + exposure_scale 0.5
        rebal = tracker.consume_open_actions(is_rebalance=True)
        self.assertIn("SH600001", rebal["blocked"])
        self.assertEqual(rebal["exposure_scale"], 0.5)

        # Day 3 close: cooldowns expire, dd_remaining reaches 0 -> recovery & nav_peak reset to 84,000!
        events3 = tracker.on_close("2025-01-14", 84_000.0, {})
        self.assertEqual(tracker.cooldowns, {})
        self.assertEqual(tracker.dd_remaining, 0)
        self.assertAlmostEqual(tracker.nav_peak, 84_000.0)
        self.assertTrue(any(e["rule"] == "portfolio_recovery" for e in events3))

    def test_backtest_and_paper_end_to_end_consistency_with_non_rebalance_stop_loss(self):
        # Interval = 5 (only rebalances on day 5 and day 10), so SH600002 dropping on day 6 triggers
        # a stop-loss sell on day 7 (a NON-rebalance day!) in BOTH backtest and paper trading!
        sig_risk = {
            "kind": "signal", "name": "流动性过滤",
            "config": {"min_amount": {"enabled": True, "window": 2, "min_wan": 5000}},
        }
        acc_risk = {
            "kind": "account", "name": "个股止损10%",
            "config": {
                "stop_loss": {"enabled": True, "threshold": 0.10},
                "cooldown_days": 5,
            },
        }
        doc = {
            "version": 1,
            "cases": {
                "risk_case": {
                    "portfolio": {"universe": "csi300", "exposure": 0.9, "interval": 5},
                    "strategies": [{"name": "momentum", "weight": 1, "count": 2, "params": {"lookback": 2}}],
                    "signal_risk": sig_risk,
                    "account_risk": acc_risk,
                }
            },
        }
        Path("bt.json").write_text(json.dumps(doc))
        args = parse_args(["backtest", "--config", "bt.json", "--start", self.dates[5],
                           "--end", self.dates[10], "--data", ".", "--cash", "100000"])
        root = run_experiment(args)
        manifest = json.loads((root / "manifest.json").read_text())
        self.assertEqual(manifest["status"], "success")

        risk_ev = json.loads((root / "cases/risk_case/risk_events.json").read_text())
        self.assertTrue(any(e["rule"] == "stop_loss" and e["instrument"] == "SH600002"
                            for e in risk_ev["account_risk_events"]))
        # Verify the stop-loss sell order actually executed on a non-rebalance day (dates[7])!
        orders_df = pd.read_csv(root / "cases/risk_case/orders.csv")
        non_rebal_sells = orders_df[(orders_df["trade_date"] == self.dates[7]) &
                                    (orders_df["instrument"] == "SH600002") &
                                    (orders_df["side"] == "SELL")]
        self.assertEqual(len(non_rebal_sells), 1)

        # Now create a signal track from this backtest case and a paper account inheriting account_risk
        track = signal_tracks.create(self.root, run_id=root.name, case_key="risk_case", start=self.dates[4])
        opened = paper.open_account(
            self.root, name="风控模拟账户", track_id=track["id"], cash=100_000,
            start=self.dates[4], benchmark="SH000300", account_risk="inherit",
        )
        paper.advance(self.root, opened["id"], until=self.dates[10], limit=20)
        # Paper replay comparison vs backtest must match to the cent!
        cmp = paper.compare(self.root, opened["id"])
        self.assertAlmostEqual(cmp["gap"], 0.0, places=8)
        self.assertIsNone(cmp["first_difference"])
        # Paper operation log must contain a "风控" entry!
        detail = paper.detail(opened["id"])
        all_kinds = {k for d in detail["logs"] for k in d["kinds"]}
        self.assertIn("风控", all_kinds)


class RiskWebApiTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(chdir(temp))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.root = Path(temp)
        self.dates = build_risk_snapshot(self.root)
        app = create_app(SimpleNamespace(port=8765, data=self.root, public_host=None, min_free_mb=0))
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:8765"))
        self.headers = {
            "Origin": "http://127.0.0.1:8765",
            "X-Quant-Seed": "1",
            "Content-Type": "application/json",
        }

    def test_risk_api_crud_and_options(self):
        r = self.client.get("/api/risk")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["signal"], [])

        # Create signal preset
        created = self.client.post("/api/risk", headers=self.headers, json={
            "name": "API信号风控",
            "kind": "signal",
            "description": "测试",
            "config": {"max_weight": {"enabled": True, "limit": 0.15, "mode": "cash"}},
        })
        self.assertEqual(created.status_code, 201)
        pid = created.json()["id"]

        # Options endpoint exposes risk_presets
        opts = self.client.get("/api/options").json()
        self.assertEqual(len(opts["risk_presets"]["signal"]), 1)

        # Get detail & update
        got = self.client.get(f"/api/risk/{pid}")
        self.assertEqual(got.status_code, 200)
        self.assertEqual(got.json()["name"], "API信号风控")

        upd = self.client.put(f"/api/risk/{pid}", headers=self.headers, json={
            "name": "API信号风控v2",
            "config": {"max_weight": {"enabled": True, "limit": 0.20, "mode": "redistribute"}},
        })
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["name"], "API信号风控v2")

        # Delete
        deleted = self.client.request("DELETE", f"/api/risk/{pid}", headers=self.headers, json={})
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["deleted"])
        self.assertEqual(self.client.get(f"/api/risk/{pid}").status_code, 404)

    def test_paper_account_risk_switch_api(self):
        # Create an account preset and a minimal backtest + signal track
        p = self.client.post("/api/risk", headers=self.headers, json={
            "name": "止损10%", "kind": "account",
            "config": {"stop_loss": {"enabled": True, "threshold": 0.10}, "cooldown_days": 3},
        }).json()
        doc = {
            "version": 1,
            "cases": {
                "base": {
                    "portfolio": {"universe": "csi300", "exposure": 0.9, "interval": 2},
                    "strategies": [{"name": "momentum", "weight": 1, "count": 2, "params": {"lookback": 2}}],
                }
            },
        }
        Path("base.json").write_text(json.dumps(doc))
        args = parse_args(["backtest", "--config", "base.json", "--start", self.dates[5],
                           "--end", self.dates[8], "--data", ".", "--cash", "100000"])
        root = run_experiment(args)
        track = signal_tracks.create(self.root, run_id=root.name, case_key="base", start=self.dates[4])

        # Open paper account with explicit account_risk preset_id
        opened = self.client.post("/api/paper", headers=self.headers, json={
            "action": "open", "name": "带风控账户", "track_id": track["id"],
            "start": self.dates[4], "cash": 100000, "benchmark": "SH000300",
            "auto": False, "account_risk": {"preset_id": p["id"]},
        })
        self.assertEqual(opened.status_code, 200)
        aid = opened.json()["id"]

        # Delete preset — paper account still retains its snapshotted account_risk!
        self.client.request("DELETE", f"/api/risk/{p['id']}", headers=self.headers, json={})
        desk = self.client.get("/api/paper").json()
        acct = next(a for a in desk["accounts"] if a["id"] == aid)
        self.assertEqual(acct["account_risk"]["name"], "止损10%")

        # Clear account risk via API
        cleared = self.client.post("/api/paper", headers=self.headers, json={
            "action": "risk", "key": aid, "account_risk": None,
        })
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(cleared.json()["account_risk"])

    def test_backtest_validate_snapshots_preset_and_risk_events_endpoint(self):
        from ashare_quant.web.app import validate

        sig = self.client.post("/api/risk", headers=self.headers, json={
            "name": "回测快照信号", "kind": "signal",
            "config": {"max_weight": {"enabled": True, "limit": 0.3, "mode": "cash"}},
        }).json()
        acc = self.client.post("/api/risk", headers=self.headers, json={
            "name": "回测快照账户", "kind": "account",
            "config": {"stop_loss": {"enabled": True, "threshold": 0.1}, "cooldown_days": 3},
        }).json()
        payload = validate({
            "name": "风控测试",
            "start": self.dates[5],
            "end": self.dates[8],
            "cash": 100000,
            "trading": {"open_cost": 0.0005, "close_cost": 0.0015, "min_cost": 5.0,
                        "slippage_bps": 10.0, "min_slippage_ticks": 1, "max_participation": 0.0},
            "config": {
                "version": 1,
                "cases": {
                    "c1": {
                        "portfolio": {"universe": "csi300", "exposure": 0.9, "interval": 2},
                        "strategies": [{"name": "momentum", "weight": 1, "count": 2, "params": {"lookback": 2}}],
                        "signal_risk": {"preset_id": sig["id"]},
                        "account_risk": {"preset_id": acc["id"]},
                    }
                },
            },
        }, self.root)
        # Snapshotted full rules, not just preset_id!
        self.assertEqual(payload["config"]["cases"]["c1"]["signal_risk"]["name"], "回测快照信号")
        self.assertEqual(payload["config"]["cases"]["c1"]["account_risk"]["name"], "回测快照账户")
        # Delete both presets, then run experiment with snapshotted config & check /risk_events endpoint
        self.client.request("DELETE", f"/api/risk/{sig['id']}", headers=self.headers, json={})
        self.client.request("DELETE", f"/api/risk/{acc['id']}", headers=self.headers, json={})
        Path("snap.json").write_text(json.dumps(payload["config"]))
        args = parse_args(["backtest", "--config", "snap.json", "--start", self.dates[5],
                           "--end", self.dates[8], "--data", ".", "--cash", "100000"])
        root = run_experiment(args)
        ev_resp = self.client.get(f"/api/runs/{root.name}/c1/risk_events")
        self.assertEqual(ev_resp.status_code, 200)
        ev_data = ev_resp.json()
        self.assertEqual(ev_data["signal_risk"]["name"], "回测快照信号")
        self.assertEqual(ev_data["account_risk"]["name"], "回测快照账户")
