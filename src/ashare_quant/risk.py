"""Reusable signal-level and account-level risk control presets, snapshots, and engines."""

import json
import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from math import fsum
from pathlib import Path

import numpy as np
import pandas as pd

from .config import BENCHMARKS, DEFAULT_BENCHMARK, benchmark_code
from .storage import create_schema, migrate, preserve_legacy, insert_row, sqlite_database, update_row

DATABASE = Path("state/risk.db")
SCHEMA_VERSION = 1
KINDS = ("signal", "account")
KIND_LABELS = {"signal": "信号风控", "account": "账户风控"}
CAP_MODES = ("cash", "redistribute")
CAP_MODE_LABELS = {"cash": "超出留现金", "redistribute": "按比例重分配"}

SCHEMA = """
    CREATE TABLE IF NOT EXISTS presets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('signal', 'account')),
        description TEXT NOT NULL DEFAULT '',
        config TEXT NOT NULL,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS presets_kind ON presets(kind, id);
"""


def _upgrade(db, version):
    preserve_legacy(db, ("presets",))
    create_schema(db, SCHEMA)


@contextmanager
def database():
    with sqlite_database(DATABASE, foreign_keys=True) as db:
        migrate(db, SCHEMA_VERSION, _upgrade)
        yield db


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 64 or any(ord(c) < 32 for c in value):
        raise ValueError("风控名称应为 1 至 64 个单行字符")
    return value.strip()


def _clean_description(value):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value.strip()) > 300:
        raise ValueError("风控说明最多 300 个字符")
    return value.strip()


def _bool(value, label):
    if type(value) is not bool:
        raise ValueError(f"{label}必须为布尔值")
    return value


def _int(value, label, lo, hi):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f"{label}必须为 {lo} 至 {hi} 的整数")
    return value


def _float(value, label, lo, hi, *, lo_inclusive=True, hi_inclusive=True):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{label}必须为有限数字")
    val = float(value)
    if (val < lo if lo_inclusive else val <= lo) or (val > hi if hi_inclusive else val >= hi):
        lo_br = "[" if lo_inclusive else "("
        hi_br = "]" if hi_inclusive else ")"
        raise ValueError(f"{label}须在 {lo_br}{lo}, {hi}{hi_br} 范围内")
    return round(val, 6)


def validate_signal_config(raw, *, require_any=True):
    if not isinstance(raw, dict):
        raise ValueError("信号风控规则配置必须是对象")
    allowed = {"benchmark_ma", "max_weight", "min_amount"}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"信号风控包含未知规则：{', '.join(sorted(unknown))}")
    out = {}

    ma = raw.get("benchmark_ma")
    if ma is not None:
        if not isinstance(ma, dict):
            raise ValueError("基准均线择时规则必须是对象")
        if set(ma) - {"enabled", "benchmark", "window", "below_exposure"}:
            raise ValueError("基准均线择时规则包含未知字段")
        enabled = _bool(ma.get("enabled", True), "基准均线择时开关")
        if enabled:
            code = benchmark_code(ma.get("benchmark", DEFAULT_BENCHMARK))
            window = _int(ma.get("window"), "均线周期", 2, 250)
            below = _float(ma.get("below_exposure"), "低于均线仓位比例", 0.0, 1.0,
                           lo_inclusive=True, hi_inclusive=False)
            out["benchmark_ma"] = dict(enabled=True, benchmark=code, window=window, below_exposure=below)

    cap = raw.get("max_weight")
    if cap is not None:
        if not isinstance(cap, dict):
            raise ValueError("单票权重上限规则必须是对象")
        if set(cap) - {"enabled", "limit", "mode"}:
            raise ValueError("单票权重上限规则包含未知字段")
        enabled = _bool(cap.get("enabled", True), "单票权重上限开关")
        if enabled:
            limit = _float(cap.get("limit"), "单票最大权重", 0.0, 1.0, lo_inclusive=False, hi_inclusive=True)
            mode = cap.get("mode", "cash")
            if mode not in CAP_MODES:
                raise ValueError("超限权重处理方式只能为 cash 或 redistribute")
            out["max_weight"] = dict(enabled=True, limit=limit, mode=mode)

    liq = raw.get("min_amount")
    if liq is not None:
        if not isinstance(liq, dict):
            raise ValueError("流动性过滤规则必须是对象")
        if set(liq) - {"enabled", "window", "min_wan"}:
            raise ValueError("流动性过滤规则包含未知字段")
        enabled = _bool(liq.get("enabled", True), "流动性过滤开关")
        if enabled:
            window = _int(liq.get("window"), "成交额统计窗口", 1, 120)
            min_wan = _float(liq.get("min_wan"), "最低日均成交额（万元）", 0.0, 1e9,
                             lo_inclusive=False, hi_inclusive=True)
            out["min_amount"] = dict(enabled=True, window=window, min_wan=min_wan)

    if require_any and not out:
        raise ValueError("请至少启用一条信号风控规则")
    return out


def validate_account_config(raw, *, require_any=True):
    if not isinstance(raw, dict):
        raise ValueError("账户风控规则配置必须是对象")
    allowed = {"stop_loss", "trailing_stop", "cooldown_days", "portfolio_drawdown"}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"账户风控包含未知规则：{', '.join(sorted(unknown))}")
    out = {}

    sl = raw.get("stop_loss")
    if sl is not None:
        if not isinstance(sl, dict):
            raise ValueError("个股止损规则必须是对象")
        if set(sl) - {"enabled", "threshold"}:
            raise ValueError("个股止损规则包含未知字段")
        enabled = _bool(sl.get("enabled", True), "个股止损开关")
        if enabled:
            threshold = _float(sl.get("threshold"), "个股止损阈值", 0.01, 0.99)
            out["stop_loss"] = dict(enabled=True, threshold=threshold)

    ts = raw.get("trailing_stop")
    if ts is not None:
        if not isinstance(ts, dict):
            raise ValueError("移动止盈规则必须是对象")
        if set(ts) - {"enabled", "drawdown", "activation"}:
            raise ValueError("移动止盈规则包含未知字段")
        enabled = _bool(ts.get("enabled", True), "移动止盈开关")
        if enabled:
            drawdown = _float(ts.get("drawdown"), "移动止盈回撤阈值", 0.01, 0.99)
            activation = _float(ts.get("activation", 0.0), "移动止盈激活涨幅", 0.0, 5.0)
            out["trailing_stop"] = dict(enabled=True, drawdown=drawdown, activation=activation)

    if "stop_loss" in out or "trailing_stop" in out:
        cd = raw.get("cooldown_days", 0)
        out["cooldown_days"] = _int(cd, "冷却期交易日数", 0, 120)

    pd_rule = raw.get("portfolio_drawdown")
    if pd_rule is not None:
        if not isinstance(pd_rule, dict):
            raise ValueError("组合回撤风控规则必须是对象")
        if set(pd_rule) - {"enabled", "max_drawdown", "reduced_exposure", "recovery_days"}:
            raise ValueError("组合回撤风控规则包含未知字段")
        enabled = _bool(pd_rule.get("enabled", True), "组合回撤风控开关")
        if enabled:
            max_dd = _float(pd_rule.get("max_drawdown"), "组合最大回撤阈值", 0.01, 0.99)
            reduced = _float(pd_rule.get("reduced_exposure"), "触发后目标仓位比例", 0.0, 1.0,
                             lo_inclusive=True, hi_inclusive=False)
            recovery = _int(pd_rule.get("recovery_days", 20), "恢复观察期交易日数", 1, 250)
            out["portfolio_drawdown"] = dict(
                enabled=True, max_drawdown=max_dd, reduced_exposure=reduced, recovery_days=recovery
            )

    has_rule = any(k in out for k in ("stop_loss", "trailing_stop", "portfolio_drawdown"))
    if require_any and not has_rule:
        raise ValueError("请至少启用一条账户风控规则")
    return out


def validate_config(kind, config, *, require_any=True):
    if kind == "signal":
        return validate_signal_config(config, require_any=require_any)
    if kind == "account":
        return validate_account_config(config, require_any=require_any)
    raise ValueError("风控类型只能为 signal 或 account")


def risk_tags(kind, config):
    """Concise human-readable rule tags for UI cards and summaries."""
    tags = []
    if not config:
        return tags
    if kind == "signal":
        ma = config.get("benchmark_ma")
        if ma and ma.get("enabled"):
            bname = BENCHMARKS.get(ma["benchmark"], ma["benchmark"])
            target = "空仓" if ma["below_exposure"] == 0 else f"降仓至 {ma['below_exposure']:.0%}"
            tags.append(f"{bname} 破 MA{ma['window']} {target}")
        cap = config.get("max_weight")
        if cap and cap.get("enabled"):
            mode = CAP_MODE_LABELS.get(cap["mode"], cap["mode"])
            tags.append(f"单票上限 {cap['limit']:.0%}（{mode}）")
        liq = config.get("min_amount")
        if liq and liq.get("enabled"):
            wan = liq["min_wan"]
            wan_text = f"{wan:g}"
            tags.append(f"{liq['window']}日均成交额 ≥ {wan_text}万")
    elif kind == "account":
        sl = config.get("stop_loss")
        if sl and sl.get("enabled"):
            tags.append(f"个股止损 -{sl['threshold']:.0%}")
        ts = config.get("trailing_stop")
        if ts and ts.get("enabled"):
            act = f"（盈利≥{ts['activation']:.0%}激活）" if ts.get("activation", 0) > 0 else ""
            tags.append(f"移动止盈 -{ts['drawdown']:.0%}{act}")
        if (sl or ts) and config.get("cooldown_days", 0) > 0:
            tags.append(f"冷却 {config['cooldown_days']} 交易日")
        pdd = config.get("portfolio_drawdown")
        if pdd and pdd.get("enabled"):
            action = "清仓" if pdd["reduced_exposure"] == 0 else f"降仓至 {pdd['reduced_exposure']:.0%}"
            tags.append(f"组合回撤 -{pdd['max_drawdown']:.0%} {action}（{pdd['recovery_days']}日恢复）")
    return tags


def summarize_risk(snapshot):
    if not snapshot:
        return "无"
    kind = snapshot.get("kind")
    name = snapshot.get("name") or KIND_LABELS.get(kind, "自定义风控")
    tags = risk_tags(kind, snapshot.get("config"))
    return f"{name}（{' · '.join(tags)}）" if tags else name


def normalize_snapshot(raw, expected_kind):
    """Validate and canonicalize an immutable risk snapshot (or return None)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{KIND_LABELS[expected_kind]}快照格式无效")
    allowed = {"preset_id", "name", "kind", "description", "config"}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(f"{KIND_LABELS[expected_kind]}快照包含未知字段：{', '.join(sorted(unknown))}")
    kind = raw.get("kind", expected_kind)
    if kind != expected_kind:
        raise ValueError(f"风控类型不匹配，需要 {KIND_LABELS[expected_kind]}")
    cfg = validate_config(expected_kind, raw.get("config"), require_any=True)
    name = raw.get("name")
    clean_name = _clean_name(name) if name is not None else KIND_LABELS[expected_kind]
    preset_id = raw.get("preset_id")
    if preset_id is not None and (type(preset_id) is not int or preset_id < 1):
        raise ValueError("风控模板编号无效")
    desc = _clean_description(raw.get("description", ""))
    result = dict(kind=expected_kind, name=clean_name, config=cfg)
    if preset_id is not None:
        result["preset_id"] = preset_id
    if desc:
        result["description"] = desc
    return result


def normalize_signal_risk(raw):
    return normalize_snapshot(raw, "signal")


def normalize_account_risk(raw):
    return normalize_snapshot(raw, "account")


def _row_to_preset(row):
    cfg = json.loads(row["config"])
    return dict(
        id=row["id"],
        name=row["name"],
        kind=row["kind"],
        kind_label=KIND_LABELS[row["kind"]],
        description=row["description"],
        config=cfg,
        tags=risk_tags(row["kind"], cfg),
        created=row["created"],
        updated=row["updated"],
    )


def list_presets(kind=None):
    if kind is not None and kind not in KINDS:
        raise ValueError("风控类型只能为 signal 或 account")
    if not DATABASE.is_file():
        return []
    with database() as db:
        if kind is None:
            rows = db.execute("SELECT * FROM presets ORDER BY kind, id DESC").fetchall()
        else:
            rows = db.execute("SELECT * FROM presets WHERE kind=? ORDER BY id DESC", (kind,)).fetchall()
        return [_row_to_preset(row) for row in rows]


def grouped_presets():
    items = list_presets()
    return dict(
        signal=[item for item in items if item["kind"] == "signal"],
        account=[item for item in items if item["kind"] == "account"],
    )


def get_preset(preset_id):
    if type(preset_id) is not int or preset_id < 1:
        raise ValueError("风控模板编号无效")
    if not DATABASE.is_file():
        raise FileNotFoundError("找不到指定的风控模板")
    with database() as db:
        row = db.execute("SELECT * FROM presets WHERE id=?", (preset_id,)).fetchone()
        if row is None:
            raise FileNotFoundError("找不到指定的风控模板")
        return _row_to_preset(row)


def create_preset(*, name, kind, config, description=""):
    clean_name = _clean_name(name)
    if kind not in KINDS:
        raise ValueError("风控类型只能为 signal 或 account")
    clean_desc = _clean_description(description)
    clean_cfg = validate_config(kind, config, require_any=True)
    now = _now()
    with database() as db:
        try:
            key = insert_row(db, "presets", dict(
                name=clean_name, kind=kind, description=clean_desc,
                config=_json(clean_cfg), created=now, updated=now,
            ))
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"风控名称「{clean_name}」已存在") from exc
        row = db.execute("SELECT * FROM presets WHERE id=?", (key,)).fetchone()
        return _row_to_preset(row)


def update_preset(preset_id, *, name=None, config=None, description=None):
    if type(preset_id) is not int or preset_id < 1:
        raise ValueError("风控模板编号无效")
    with database() as db:
        row = db.execute("SELECT * FROM presets WHERE id=?", (preset_id,)).fetchone()
        if row is None:
            raise FileNotFoundError("找不到指定的风控模板")
        new_name = row["name"] if name is None else _clean_name(name)
        new_desc = row["description"] if description is None else _clean_description(description)
        new_cfg = json.loads(row["config"]) if config is None else validate_config(row["kind"], config, require_any=True)
        now = _now()
        try:
            update_row(db, "presets", dict(
                name=new_name, description=new_desc, config=_json(new_cfg), updated=now,
            ), "id=?", (preset_id,))
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"风控名称「{new_name}」已存在") from exc
        updated = db.execute("SELECT * FROM presets WHERE id=?", (preset_id,)).fetchone()
        return _row_to_preset(updated)


def delete_preset(preset_id):
    if type(preset_id) is not int or preset_id < 1:
        raise ValueError("风控模板编号无效")
    if not DATABASE.is_file():
        raise FileNotFoundError("找不到指定的风控模板")
    with database() as db:
        if not db.execute("DELETE FROM presets WHERE id=?", (preset_id,)).rowcount:
            raise FileNotFoundError("找不到指定的风控模板")
    return dict(id=preset_id, deleted=True)


def snapshot_preset(preset_id, expected_kind):
    preset = get_preset(preset_id)
    if preset["kind"] != expected_kind:
        raise ValueError(f"模板「{preset['name']}」不是{KIND_LABELS[expected_kind]}")
    snap = dict(preset_id=preset["id"], name=preset["name"], kind=preset["kind"], config=preset["config"])
    if preset["description"]:
        snap["description"] = preset["description"]
    return snap


def resolve_risk_input(value, expected_kind):
    """Accept None, an int preset_id, {'preset_id': id}, or an already-snapshotted dict."""
    if value is None or value == "":
        return None
    if type(value) is int:
        return snapshot_preset(value, expected_kind)
    if isinstance(value, dict) and set(value) == {"preset_id"}:
        return snapshot_preset(value["preset_id"], expected_kind)
    return normalize_snapshot(value, expected_kind)


# ---------------------------------------------------------------------------
# Signal-level risk helpers (shared by backtest and daily signals)
# ---------------------------------------------------------------------------

def signal_risk_history(signal_risk):
    """Extra warmup trading days required before the first signal date."""
    if not signal_risk:
        return 0
    cfg = signal_risk["config"]
    days = 0
    ma = cfg.get("benchmark_ma")
    if ma and ma.get("enabled"):
        days = max(days, ma["window"] - 1)
    liq = cfg.get("min_amount")
    if liq and liq.get("enabled"):
        days = max(days, liq["window"] - 1)
    return days


def liquidity_field(signal_risk):
    if not signal_risk:
        return None
    liq = signal_risk["config"].get("min_amount")
    if not liq or not liq.get("enabled"):
        return None
    return "$amount" if liq["window"] == 1 else f"Mean($amount, {liq['window']})"


def signal_risk_fields(signal_risk):
    field = liquidity_field(signal_risk)
    return [field] if field else []


def load_benchmark_ma(signal_risk, signal_dates):
    """Load benchmark close and MA(N) on signal_dates using only data up to each signal_date."""
    if not signal_risk:
        return {}
    ma = signal_risk["config"].get("benchmark_ma")
    if not ma or not ma.get("enabled"):
        return {}
    from qlib.data import D

    code = ma["benchmark"]
    window = ma["window"]
    ma_field = f"Mean($close, {window})"
    dates = pd.DatetimeIndex(signal_dates)
    frame = D.features([code], ["$close", ma_field], dates[0], dates[-1], freq="day")
    if frame.empty:
        raise ValueError(f"基准 {BENCHMARKS[code]} 缺少均线择时所需行情")
    series = frame.droplevel("instrument").reindex(dates)
    result = {}
    for day in dates:
        row = series.loc[day]
        close = float(row["$close"])
        ma_val = float(row[ma_field])
        if not (math.isfinite(close) and close > 0 and math.isfinite(ma_val) and ma_val > 0):
            raise ValueError(f"基准 {BENCHMARKS[code]} 在 {day.date()} 缺少有效均线（MA{window}）数据")
        triggered = close < ma_val
        scale = float(ma["below_exposure"]) if triggered else 1.0
        result[day] = dict(
            benchmark=code,
            benchmark_label=BENCHMARKS[code],
            window=window,
            close=round(close, 4),
            ma=round(ma_val, 4),
            triggered=triggered,
            exposure_scale=scale,
        )
    return result


def apply_liquidity_filter(sample, signal_risk):
    """Filter candidate stocks by N-day average turnover (in 万元) BEFORE ranking."""
    field = liquidity_field(signal_risk)
    if not field:
        return sample, None
    liq = signal_risk["config"]["min_amount"]
    # Qlib cn_data $amount is in 千元 (thousands of CNY); 1 万元 = 10 千元.
    threshold_k = liq["min_wan"] * 10.0
    if field not in sample.columns:
        raise ValueError(f"缺少流动性过滤字段 {field}")
    values = sample[field].astype(float)
    keep = np.isfinite(values) & (values >= threshold_k)
    filtered = sample.loc[keep]
    info = dict(
        window=liq["window"],
        min_wan=liq["min_wan"],
        before=int(len(sample)),
        after=int(len(filtered)),
        filtered_out=int(len(sample) - len(filtered)),
    )
    return filtered, info


def apply_weight_cap(totals, signal_risk):
    """Enforce single-stock weight cap, either leaving excess as cash or redistributing."""
    if not signal_risk or not totals:
        return dict(totals), None
    cap = signal_risk["config"].get("max_weight")
    if not cap or not cap.get("enabled"):
        return dict(totals), None
    limit = float(cap["limit"])
    mode = cap["mode"]
    weights = {k: float(v) for k, v in totals.items()}
    capped_codes = []

    if mode == "cash":
        for code, val in list(weights.items()):
            if val > limit + 1e-12:
                capped_codes.append(code)
                weights[code] = limit
    else:
        locked = set()
        while True:
            over = [c for c, v in weights.items() if c not in locked and v > limit + 1e-12]
            if not over:
                break
            excess = 0.0
            for c in over:
                excess += weights[c] - limit
                weights[c] = limit
                locked.add(c)
                if c not in capped_codes:
                    capped_codes.append(c)
            free = [c for c in weights if c not in locked and weights[c] < limit - 1e-12]
            free_sum = fsum(weights[c] for c in free)
            if not free or free_sum <= 0:
                break
            for c in free:
                weights[c] += excess * (weights[c] / free_sum)

    info = dict(
        limit=limit,
        mode=mode,
        mode_label=CAP_MODE_LABELS[mode],
        capped_codes=sorted(capped_codes),
        capped_count=len(capped_codes),
        weight_before=round(fsum(totals.values()), 6),
        weight_after=round(fsum(weights.values()), 6),
    )
    return weights, info


# ---------------------------------------------------------------------------
# Account-level risk engine (shared by backtest and paper trading)
# ---------------------------------------------------------------------------

def default_account_risk_state(initial_equity):
    return dict(
        nav_peak=float(initial_equity),
        dd_remaining=0,
        entry_costs={},
        peak_closes={},
        cooldowns={},
        pending_sells=[],
        pending_portfolio_reduce=None,
    )


class AccountRiskTracker:
    """Deterministic close-evaluated, next-open-executed account risk state machine."""

    def __init__(self, account_risk, initial_equity, state=None):
        self.account_risk = normalize_account_risk(account_risk)
        self.cfg = self.account_risk["config"] if self.account_risk else {}
        base = default_account_risk_state(initial_equity)
        if state:
            base.update(
                nav_peak=float(state.get("nav_peak", initial_equity)),
                dd_remaining=int(state.get("dd_remaining", 0)),
                entry_costs={k: float(v) for k, v in state.get("entry_costs", {}).items()},
                peak_closes={k: float(v) for k, v in state.get("peak_closes", {}).items()},
                cooldowns={k: int(v) for k, v in state.get("cooldowns", {}).items()},
                pending_sells=list(state.get("pending_sells", [])),
                pending_portfolio_reduce=state.get("pending_portfolio_reduce"),
            )
        self.nav_peak = base["nav_peak"]
        self.dd_remaining = base["dd_remaining"]
        self.entry_costs = base["entry_costs"]
        self.peak_closes = base["peak_closes"]
        self.cooldowns = base["cooldowns"]
        self.pending_sells = base["pending_sells"]
        self.pending_portfolio_reduce = base["pending_portfolio_reduce"]
        self.events = []

    @property
    def active(self):
        return bool(self.cfg)

    def to_state(self):
        return dict(
            nav_peak=round(self.nav_peak, 6),
            dd_remaining=int(self.dd_remaining),
            entry_costs={k: round(v, 6) for k, v in sorted(self.entry_costs.items())},
            peak_closes={k: round(v, 6) for k, v in sorted(self.peak_closes.items())},
            cooldowns={k: int(v) for k, v in sorted(self.cooldowns.items()) if v > 0},
            pending_sells=sorted(set(self.pending_sells)),
            pending_portfolio_reduce=self.pending_portfolio_reduce,
        )

    def on_corporate_action(self, code, multiple, dividend, shares_after):
        """Adjust cost basis and peak close on ex-date so splits/dividends never trigger false stops."""
        if not shares_after:
            self.entry_costs.pop(code, None)
            self.peak_closes.pop(code, None)
            return
        if code in self.entry_costs and multiple > 0:
            adjusted_cost = (self.entry_costs[code] - dividend) / multiple
            self.entry_costs[code] = max(adjusted_cost, 1e-6)
        if code in self.peak_closes and multiple > 0:
            adjusted = (self.peak_closes[code] - dividend) / multiple
            if adjusted > 0:
                self.peak_closes[code] = adjusted

    def blocked_codes(self):
        return set(self.cooldowns) | set(self.pending_sells)

    def portfolio_exposure_cap(self):
        if self.dd_remaining > 0 and "portfolio_drawdown" in self.cfg:
            return float(self.cfg["portfolio_drawdown"]["reduced_exposure"])
        return None

    def consume_open_actions(self, *, is_rebalance):
        """Return pending open actions queued at previous close.

        Pending sells/reductions stay queued until on_fills/on_close confirms liquidation
        so limit-down or suspended stocks are retried on the next session without duplicate events.
        """
        sells = sorted(set(self.pending_sells))
        reduce_to = self.pending_portfolio_reduce
        if is_rebalance:
            return dict(blocked=set(self.cooldowns) | set(sells), exposure_cap=self.portfolio_exposure_cap())
        return dict(force_sells=sells, portfolio_reduce=reduce_to)

    def eligible_targets(self, rows):
        """Apply the same close-time restrictions to execution and order previews."""
        blocked = self.blocked_codes()
        eligible = [r for r in rows if r["instrument"] not in blocked and r["target_weight"] > 0]
        total = fsum(r["target_weight"] for r in eligible)
        cap = self.portfolio_exposure_cap()
        if cap is None or total <= cap:
            return eligible
        return [dict(r, target_weight=r["target_weight"] * cap / total) for r in eligible] if cap else []

    def exit_targets(self, holdings, prices, equity):
        """Off-cycle desired shares. Recompute from outstanding positions, never compound a cut."""
        active = holdings.keys() - set(self.pending_sells)
        invested = fsum(holdings[c] * prices[c] for c in active)
        cap = self.pending_portfolio_reduce
        scale = min(1., cap * equity / invested) if cap is not None and invested > 0 else 1.
        return {c: holdings[c] * scale if c in active else 0 for c in sorted(holdings)}

    def cap_targets(self, targets, holdings, prices, equity, day):
        """Round extra sales only if ordinary lot rounding would breach the overall cap."""
        from .rules import rule_for

        cap = self.portfolio_exposure_cap()
        if cap is None:
            return
        excess = -cap * equity
        options = []
        for code in sorted(holdings.keys() | targets.keys()):
            held, price = holdings.get(code, 0), prices.get(code)
            if not price:
                continue
            delta = targets.get(code, 0) - held
            rule = rule_for(code, day)
            if delta < 0:
                sold = rule.round_sell(-delta, held)
                extra = rule.reduce_sell(-delta, held) - sold
                if extra:
                    options.append((extra * price, code, held - sold - extra))
                excess += (held - sold) * price
            else:
                excess += (held + rule.round_buy(delta)) * price
        for value, code, target in sorted(options):
            if excess <= 1e-6:
                break
            targets[code] = target
            excess -= value

    def on_fills(self, fills, holdings_after):
        """Update weighted average entry cost per share and clear completed risk actions after fills."""
        for order, value, cost, price in fills:
            code = order.stock_id
            if not value:
                continue
            if order.direction.name == "BUY":
                after_shares = holdings_after.get(code, 0.0)
                filled = float(order.deal_amount)
                carried = max(after_shares - filled, 0.0)
                prev_cost = self.entry_costs.get(code, 0.0)
                if after_shares > 0:
                    self.entry_costs[code] = (prev_cost * carried + float(value) + float(cost)) / after_shares
                if code not in self.peak_closes and price and price > 0:
                    self.peak_closes[code] = float(price)
        for code in list(self.entry_costs):
            if holdings_after.get(code, 0.0) <= 0:
                self.entry_costs.pop(code, None)
                self.peak_closes.pop(code, None)
        self.pending_sells = [c for c in self.pending_sells if holdings_after.get(c, 0.0) > 0]
        if self.pending_portfolio_reduce is not None:
            has_holdings = any(v > 0 for v in holdings_after.values())
            if self.pending_portfolio_reduce == 0.0:
                if not has_holdings:
                    self.pending_portfolio_reduce = None
            else:
                had_incomplete_sell = any(
                    order.direction.name == "SELL" and order.stock_id not in self.pending_sells
                    and (not value or float(order.deal_amount) < float(order.amount) - 1e-6)
                    for order, value, _, _ in fills
                )
                if not has_holdings or not had_incomplete_sell:
                    self.pending_portfolio_reduce = None

    def on_close(self, day_str, equity, holdings_close):
        """Evaluate end-of-day closes to queue risk actions for the NEXT trading day's open."""
        if not self.active:
            return []
        today_events = []

        # Drop any pending sell/reduce items for positions that are no longer held.
        self.pending_sells = [c for c in self.pending_sells if c in holdings_close]
        if not holdings_close:
            self.pending_portfolio_reduce = None
        existing_pending = set(self.pending_sells)

        # 1. Tick down active per-stock cooldowns by 1 trading day.
        for code in list(self.cooldowns):
            self.cooldowns[code] -= 1
            if self.cooldowns[code] <= 0:
                del self.cooldowns[code]

        # 2. Update peak closes and evaluate per-stock stop-loss / trailing stop-profit.
        sl = self.cfg.get("stop_loss")
        ts = self.cfg.get("trailing_stop")
        cooldown = int(self.cfg.get("cooldown_days", 0))
        pending_sells = []

        for code in sorted(holdings_close):
            close = holdings_close[code]
            if not (math.isfinite(close) and close > 0):
                continue
            prev_peak = self.peak_closes.get(code)
            peak = max(prev_peak, close) if prev_peak is not None else close
            self.peak_closes[code] = peak
            if code in existing_pending:
                # Already queued for liquidation (e.g. unfilled due to limit-down); retry without duplicate event.
                continue
            cost = self.entry_costs.get(code)
            if not (cost and math.isfinite(cost) and cost > 0):
                continue

            triggered = False
            if sl and sl.get("enabled"):
                ret = close / cost - 1.0
                if ret <= -sl["threshold"] + 1e-12:
                    triggered = True
                    pending_sells.append(code)
                    if cooldown > 0:
                        self.cooldowns[code] = cooldown
                    today_events.append(dict(
                        date=day_str, rule="stop_loss", rule_label="个股止损",
                        instrument=code, trigger_value=round(ret, 6), threshold=-sl["threshold"],
                        action="次日开盘清仓",
                        detail=f"收盘价 {close:.2f} 较成本 {cost:.2f} 下跌 {-ret * 100:.2f}%（阈值 -{sl['threshold'] * 100:.0f}%）",
                    ))

            if not triggered and ts and ts.get("enabled"):
                peak_gain = peak / cost - 1.0
                dd = close / peak - 1.0
                if peak_gain >= ts.get("activation", 0.0) - 1e-12 and dd <= -ts["drawdown"] + 1e-12:
                    pending_sells.append(code)
                    if cooldown > 0:
                        self.cooldowns[code] = cooldown
                    today_events.append(dict(
                        date=day_str, rule="trailing_stop", rule_label="移动止盈",
                        instrument=code, trigger_value=round(dd, 6), threshold=-ts["drawdown"],
                        action="次日开盘清仓",
                        detail=f"收盘价 {close:.2f} 较持仓高点 {peak:.2f} 回撤 {-dd * 100:.2f}%（阈值 -{ts['drawdown'] * 100:.0f}%）",
                    ))

        if pending_sells:
            self.pending_sells = sorted(set(self.pending_sells) | set(pending_sells))

        # 3. Evaluate portfolio max-drawdown protection.
        pdd = self.cfg.get("portfolio_drawdown")
        if pdd and pdd.get("enabled") and math.isfinite(equity) and equity > 0:
            if self.dd_remaining > 0:
                self.dd_remaining -= 1
                if self.dd_remaining == 0:
                    self.pending_portfolio_reduce = None
                    self.nav_peak = float(equity)
                    today_events.append(dict(
                        date=day_str, rule="portfolio_recovery", rule_label="回撤恢复",
                        instrument="", trigger_value=0.0, threshold=0.0,
                        action="恢复正常仓位",
                        detail=f"恢复期结束，重置净值高点为 {equity:,.2f}",
                    ))
            else:
                if equity > self.nav_peak:
                    self.nav_peak = float(equity)
                dd = equity / self.nav_peak - 1.0 if self.nav_peak > 0 else 0.0
                if dd <= -pdd["max_drawdown"] + 1e-12:
                    self.dd_remaining = int(pdd["recovery_days"])
                    reduced = float(pdd["reduced_exposure"])
                    self.pending_portfolio_reduce = reduced
                    action = "次日开盘清仓" if reduced == 0 else f"次日开盘降仓至 {reduced:.0%}"
                    today_events.append(dict(
                        date=day_str, rule="portfolio_drawdown", rule_label="组合回撤风控",
                        instrument="", trigger_value=round(dd, 6), threshold=-pdd["max_drawdown"],
                        action=action,
                        detail=f"总资产 {equity:,.2f} 较峰值 {self.nav_peak:,.2f} 回撤 {-dd * 100:.2f}%（阈值 -{pdd['max_drawdown'] * 100:.0f}%）",
                    ))

        self.events.extend(today_events)
        return today_events
