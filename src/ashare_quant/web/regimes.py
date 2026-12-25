"""Persistent market regime rules and web handlers for regime-conditioned analysis."""

import csv
import json
import math
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from ..config import BENCHMARKS, DEFAULT_BENCHMARK, UNIVERSES, benchmark_code
from ..research.factor import DEFAULT_GROUPS, _parse_iso_date
from ..research.regime import (
    DEFAULT_RULE_CONFIG,
    MAX_REGIME_FACTORS,
    REGIME_LABELS,
    REGIME_ORDER,
    classify_market,
    evaluate_factor_regimes,
    evaluate_return_regimes,
    validate_rule_config,
)
from ..storage import insert_row, sqlite_database, update_row
from . import results

DATABASE = Path("state/market-regimes.db")
SCHEMA_VERSION = 1
MAX_RULES = 50
MAX_BACKTEST_ITEMS = 5
_WRITE = threading.RLock()

SCHEMA = """
    CREATE TABLE IF NOT EXISTS regime_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        benchmark TEXT NOT NULL,
        effective_date TEXT NOT NULL,
        config_json TEXT NOT NULL,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    );
"""


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value, label, min_len, max_len, *, multiline=False):
    if not isinstance(value, str):
        raise ValueError(f"{label}必须为文本")
    if multiline:
        text = value.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ").strip()
        if any((ord(ch) < 32 and ch != "\n") or ord(ch) == 127 for ch in text):
            raise ValueError(f"{label}包含无效控制字符")
    else:
        text = value.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise ValueError(f"{label}必须为单行文本")
    if len(text) < min_len or len(text) > max_len:
        if min_len > 0:
            raise ValueError(f"{label}长度应为 {min_len} 至 {max_len} 字")
        raise ValueError(f"{label}最多 {max_len} 字")
    return text


def _valid_id(value):
    if type(value) is not int or value < 1:
        raise ValueError("规则编号无效")
    return value


@contextmanager
def database():
    with sqlite_database(DATABASE) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            db.executescript(SCHEMA)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        elif version != SCHEMA_VERSION:
            raise ValueError(f"市场状态规则库版本不受支持：{version}")
        yield db


def _hydrate(row):
    cfg = json.loads(row["config_json"])
    bm = row["benchmark"]
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "benchmark": bm,
        "benchmark_label": BENCHMARKS.get(bm, bm),
        "effective_date": row["effective_date"],
        "config": cfg,
        "created": row["created"],
        "updated": row["updated"],
    }


def list_rules():
    rules = []
    if DATABASE.is_file():
        with database() as db:
            rows = db.execute("SELECT * FROM regime_rules ORDER BY effective_date DESC, id DESC").fetchall()
        rules = [_hydrate(row) for row in rows]
    return {
        "default_benchmark": DEFAULT_BENCHMARK,
        "benchmarks": BENCHMARKS,
        "default_config": dict(DEFAULT_RULE_CONFIG),
        "order": list(REGIME_ORDER),
        "labels": dict(REGIME_LABELS),
        "max_factors": MAX_REGIME_FACTORS,
        "max_backtests": MAX_BACKTEST_ITEMS,
        "rules": rules,
    }


def get_rule(rule_id):
    rule_id = _valid_id(rule_id)
    if not DATABASE.is_file():
        raise FileNotFoundError("市场状态规则不存在或已删除")
    with database() as db:
        row = db.execute("SELECT * FROM regime_rules WHERE id=?", (rule_id,)).fetchone()
    if row is None:
        raise FileNotFoundError("市场状态规则不存在或已删除")
    return _hydrate(row)


def create_rule(body):
    if not isinstance(body, dict):
        raise ValueError("请提交市场状态规则配置")
    allowed = {"name", "description", "benchmark", "effective_date", "config"}
    unknown = set(body) - allowed
    if unknown:
        raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
    name = _text(body.get("name"), "规则名称", 1, 64)
    description = _text(body.get("description", ""), "规则说明", 0, 500, multiline=True)
    benchmark = benchmark_code(body.get("benchmark", DEFAULT_BENCHMARK))
    effective_date = _parse_iso_date(body.get("effective_date"), "生效日期")
    config = validate_rule_config(body.get("config"))
    now = _now()

    with _WRITE:
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute("SELECT COUNT(*) FROM regime_rules").fetchone()[0]
            if count >= MAX_RULES:
                raise ValueError(f"最多保存 {MAX_RULES} 条市场状态规则，请先删除旧规则")
            try:
                rid = insert_row(db, "regime_rules", {
                    "name": name,
                    "description": description,
                    "benchmark": benchmark,
                    "effective_date": effective_date,
                    "config_json": json.dumps(config, ensure_ascii=False, sort_keys=True, allow_nan=False),
                    "created": now,
                    "updated": now,
                })
            except sqlite3.IntegrityError:
                raise ValueError(f"已存在同名市场状态规则：{name}") from None
            row = db.execute("SELECT * FROM regime_rules WHERE id=?", (rid,)).fetchone()
        return _hydrate(row)


def update_rule(rule_id, body):
    rule_id = _valid_id(rule_id)
    if not isinstance(body, dict) or not body:
        raise ValueError("请提供要修改的规则字段")
    allowed = {"name", "description", "benchmark", "effective_date", "config"}
    unknown = set(body) - allowed
    if unknown:
        raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
    changes = {}
    if "name" in body:
        changes["name"] = _text(body["name"], "规则名称", 1, 64)
    if "description" in body:
        changes["description"] = _text(body["description"], "规则说明", 0, 500, multiline=True)
    if "benchmark" in body:
        changes["benchmark"] = benchmark_code(body["benchmark"])
    if "effective_date" in body:
        changes["effective_date"] = _parse_iso_date(body["effective_date"], "生效日期")
    if "config" in body:
        cfg = validate_rule_config(body["config"])
        changes["config_json"] = json.dumps(cfg, ensure_ascii=False, sort_keys=True, allow_nan=False)

    with _WRITE:
        if not DATABASE.is_file():
            raise FileNotFoundError("市场状态规则不存在或已删除")
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM regime_rules WHERE id=?", (rule_id,)).fetchone()
            if existing is None:
                raise FileNotFoundError("市场状态规则不存在或已删除")
            changes["updated"] = _now()
            try:
                update_row(db, "regime_rules", changes, "id=?", (rule_id,))
            except sqlite3.IntegrityError:
                raise ValueError(f"已存在同名市场状态规则：{changes.get('name', '')}") from None
            row = db.execute("SELECT * FROM regime_rules WHERE id=?", (rule_id,)).fetchone()
        return _hydrate(row)


def delete_rule(rule_id):
    rule_id = _valid_id(rule_id)
    with _WRITE:
        if not DATABASE.is_file():
            raise FileNotFoundError("市场状态规则不存在或已删除")
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id FROM regime_rules WHERE id=?", (rule_id,)).fetchone()
            if existing is None:
                raise FileNotFoundError("市场状态规则不存在或已删除")
            db.execute("DELETE FROM regime_rules WHERE id=?", (rule_id,))
        return {"ok": True}


def _resolve_rule(body):
    rule_id = body.get("rule_id")
    if rule_id is not None:
        if body.get("benchmark") is not None or body.get("config") is not None:
            raise ValueError("使用已保存规则时，不能同时传入自定义 benchmark 或 config")
        saved = get_rule(rule_id)
        return saved["benchmark"], saved["config"], saved
    benchmark = benchmark_code(body.get("benchmark", DEFAULT_BENCHMARK))
    config = validate_rule_config(body.get("config"))
    return benchmark, config, None


def classify(data, body):
    if not isinstance(body, dict):
        raise ValueError("请求格式无效")
    unknown = set(body) - {"rule_id", "benchmark", "config", "start", "end", "snapshot"}
    if unknown:
        raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
    benchmark, config, rule = _resolve_rule(body)
    return classify_market(
        data,
        benchmark=benchmark,
        start=body.get("start"),
        end=body.get("end"),
        config=config,
        rule=rule,
    )


def analyze_factors(data, body):
    if not isinstance(body, dict):
        raise ValueError("请求格式无效")
    unknown = set(body) - {
        "rule_id", "benchmark", "config", "items", "universe", "start", "end", "horizon", "groups", "snapshot"
    }
    if unknown:
        raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
    benchmark, config, rule = _resolve_rule(body)
    return evaluate_factor_regimes(
        data,
        items=body.get("items"),
        universe=body.get("universe", "csi300"),
        benchmark=benchmark,
        start=body.get("start"),
        end=body.get("end"),
        horizon=body.get("horizon", 5),
        groups=body.get("groups", DEFAULT_GROUPS),
        config=config,
        rule=rule,
    )


def _read_equity_segment(path):
    rows = []
    prev_nav = 1.0
    prev_bench = 1.0
    prev_date = None
    try:
        with path.open(encoding="utf-8") as stream:
            for row in csv.DictReader(stream):
                d = (row.get("datetime") or "").strip()[:10]
                if not d or (prev_date is not None and d <= prev_date):
                    raise ValueError("归档日度净值日期无效或未严格递增")
                nav = float(row["nav"])
                bench = float(row["benchmark_nav"])
                if not (math.isfinite(nav) and math.isfinite(bench) and nav > 0 and bench > 0):
                    raise ValueError("归档日度净值包含无效数值")
                rows.append({
                    "date": d,
                    "net_return": nav / prev_nav - 1.0,
                    "benchmark_return": bench / prev_bench - 1.0,
                })
                prev_nav = nav
                prev_bench = bench
                prev_date = d
    except (KeyError, TypeError, csv.Error) as exc:
        raise ValueError("归档日度净值格式异常") from exc
    if not rows:
        raise ValueError("归档日度净值为空")
    return rows


def _load_case_returns(run_id, case_key):
    if not isinstance(run_id, str) or not isinstance(case_key, str):
        raise ValueError("请选择有效的回测编号和方案名称")
    root, config, manifest = results.load(run_id)
    if "batch" in config:
        raise ValueError("批量测试未保存日度净值，请选择普通回测或多区间回测方案")
    state = manifest["cases"].get(case_key)
    if state is None:
        raise FileNotFoundError(f"回测 {run_id} 中不存在方案 {case_key}")
    case_cfg = config["cases"][case_key]
    for idx, part in enumerate(state.get("periods", []), 1):
        if part.get("status") != "success":
            raise ValueError(f"方案 {case_key} 第 {idx} 段未成功完成，无法分析整个方案")
    if state.get("status") != "success":
        raise ValueError(f"方案 {case_key} 未成功完成，无法分析")

    notes = {}
    if (root / "notes.json").is_file() and not (root / "notes.json").is_symlink():
        try:
            notes = results.read(root, "notes.json")
        except (OSError, ValueError):
            notes = {}
    run_bm = config.get("benchmark", DEFAULT_BENCHMARK)
    universe = case_cfg["portfolio"]["universe"]
    meta = {
        "run_id": run_id,
        "run_name": (notes.get("name") or "").strip() or run_id,
        "case_key": case_key,
        "strategies": [s["name"] for s in case_cfg["strategies"]],
        "universe": universe,
        "universe_title": UNIVERSES.get(universe, universe),
        "run_benchmark": run_bm,
        "run_benchmark_label": BENCHMARKS.get(run_bm, run_bm),
        "run_snapshot": config.get("snapshot"),
    }
    # Each period starts with fresh capital and holdings. Even overlapping dates
    # belong to distinct accounts and must never share a NAV or drawdown peak.
    for idx, window in enumerate(config.get("periods", [config]), 1):
        period = idx if "periods" in config else None
        token = f"{case_key}~{idx}" if period else case_key
        _, out = results.account(root, manifest, token)
        daily = _read_equity_segment(results.child(out, "equity.csv"))
        start, end = daily[0]["date"], daily[-1]["date"]
        if (window.get("actual_start", start) != start or window.get("actual_end", end) != end
                or window.get("trading_days", len(daily)) != len(daily)):
            raise ValueError(f"方案 {case_key} 第 {idx} 段日度净值与归档区间不一致")
        yield daily, dict(meta, period=period, actual_start=start, actual_end=end, trading_days=len(daily))


def analyze_backtests(data, body):
    if not isinstance(body, dict):
        raise ValueError("请求格式无效")
    unknown = set(body) - {"rule_id", "benchmark", "config", "items", "snapshot"}
    if unknown:
        raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
    items = body.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("请至少选择一个已完成的回测方案")
    if len(items) > MAX_BACKTEST_ITEMS:
        raise ValueError(f"一次最多对比 {MAX_BACKTEST_ITEMS} 个回测方案")
    benchmark, config, rule = _resolve_rule(body)

    seen = set()
    cases_out = []
    shared_meta = None
    for raw in items:
        if (not isinstance(raw, dict) or set(raw) != {"run_id", "case_key"}
                or not isinstance(raw["run_id"], str) or not isinstance(raw["case_key"], str)):
            raise ValueError("回测方案项目必须包含有效的 run_id 和 case_key")
        pair = (raw["run_id"], raw["case_key"])
        if pair in seen:
            raise ValueError(f"重复选择了同一回测方案：{pair[0]} / {pair[1]}")
        seen.add(pair)
        for daily, meta in _load_case_returns(*pair):
            res = evaluate_return_regimes(
                data,
                daily_returns=daily,
                benchmark=benchmark,
                config=config,
                rule=rule,
            )
            shared_meta = res
            cases_out.append({
                **meta,
                "snapshot_mismatch": bool(meta["run_snapshot"] and meta["run_snapshot"] != res["snapshot"]),
                "overall": res["overall"],
                "regimes": res["regimes"],
            })

    return {
        "snapshot": shared_meta["snapshot"],
        "benchmark": shared_meta["benchmark"],
        "benchmark_label": shared_meta["benchmark_label"],
        "warmup_days": shared_meta["warmup_days"],
        "min_samples": shared_meta["min_samples"],
        "alignment": shared_meta["alignment"],
        "alignment_note": shared_meta["alignment_note"],
        "rule": shared_meta["rule"],
        "order": shared_meta["order"],
        "cases": cases_out,
    }
