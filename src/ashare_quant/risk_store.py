"""Signal-level and account-level risk preset validation, formatting, and SQLite storage."""

import json
import math
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .config import BENCHMARKS, DEFAULT_BENCHMARK, benchmark_code
from .storage import (
    bounded_int,
    clean_text,
    create_schema,
    dump_json,
    insert_row,
    migrate,
    preserve_legacy,
    sqlite_database,
    sqlite_id,
    update_row,
    utc_now,
)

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
    return dump_json(obj)


def _now():
    return utc_now()


def _clean_name(value):
    return clean_text(value, "风控名称", 1, 64)


def _clean_description(value):
    if value is None:
        return ""
    return clean_text(value, "风控说明", 0, 300, multiline=True)


def _bool(value, label):
    if type(value) is not bool:
        raise ValueError(f"{label}必须为布尔值")
    return value


def _int(value, label, lo, hi):
    return bounded_int(value, label, lo, hi)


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
    if preset_id is not None:
        sqlite_id(preset_id, "风控模板编号")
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
    sqlite_id(preset_id, "风控模板编号")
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
    sqlite_id(preset_id, "风控模板编号")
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
    sqlite_id(preset_id, "风控模板编号")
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
