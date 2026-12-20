"""Archived factor research runs: single-factor tests and multi-factor correlations."""

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from . import jobs

DATABASE = Path("state/factor-research.db")
SCHEMA_VERSION = 1
KINDS = ("single", "corr")
MAX_NAME = 80
MAX_NOTE = 2000
MAX_COMPARE = 6
SCHEMA = """
    CREATE TABLE IF NOT EXISTS archives (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK(kind IN ('single','corr')),
        name TEXT NOT NULL, default_name TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
        favorite INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL, updated TEXT NOT NULL,
        factor_key TEXT, factors TEXT NOT NULL, params TEXT NOT NULL,
        universe TEXT NOT NULL, universe_title TEXT NOT NULL,
        start TEXT NOT NULL, end TEXT NOT NULL, actual_start TEXT NOT NULL, actual_end TEXT NOT NULL,
        snapshot TEXT NOT NULL, horizons TEXT NOT NULL, horizon INTEGER, groups INTEGER, threshold REAL,
        ic_mean REAL, rank_ic_mean REAL, icir REAL, rank_icir REAL, win_rate REAL,
        long_short REAL, monotonicity REAL, coverage REAL,
        pair_count INTEGER, high_corr_count INTEGER, max_abs_corr REAL,
        result TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS archives_kind ON archives(kind, favorite);
"""
SUMMARY_COLUMNS = (
    "id", "kind", "name", "default_name", "note", "favorite", "created", "updated", "factor_key", "factors",
    "params", "universe", "universe_title", "start", "end", "actual_start", "actual_end", "snapshot",
    "horizons", "horizon", "groups", "threshold", "ic_mean", "rank_ic_mean", "icir", "rank_icir", "win_rate",
    "long_short", "monotonicity", "coverage", "pair_count", "high_corr_count", "max_abs_corr",
)
SUMMARY_SQL = ", ".join(SUMMARY_COLUMNS)
JSON_COLUMNS = ("factors", "params", "horizons")


@contextmanager
def database():
    DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(DATABASE, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            db.executescript(SCHEMA)
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        yield db


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _years(start, end):
    a, b = start[:4], end[:4]
    return a if a == b else f"{a}~{b}"


def primary_horizon(result):
    """Same default as the factor page: 5 days when evaluated, else the first evaluated horizon."""
    horizons, results = result["horizons"], result["results"]
    if 5 in horizons and results["5"]["evaluated_days"] > 0:
        return 5
    for h in horizons:
        if results[str(h)]["evaluated_days"] > 0:
            return h
    return horizons[0]


def _summary(row):
    item = {key: row[key] for key in SUMMARY_COLUMNS}
    for key in JSON_COLUMNS:
        item[key] = json.loads(item[key])
    item["favorite"] = bool(item["favorite"])
    return item


def _row(db, archive_id, *, full=False):
    if type(archive_id) is not int or archive_id <= 0:
        raise ValueError("研究归档编号无效")
    cols = "*" if full else SUMMARY_SQL
    row = db.execute(f"SELECT {cols} FROM archives WHERE id=?", (archive_id,)).fetchone()
    if row is None:
        raise FileNotFoundError("研究归档不存在或已删除")
    return row


def save_single(result):
    factor = result["factor"]
    horizon = primary_horizon(result)
    hr = result["results"][str(horizon)]
    pool = result["universe_title"].replace(" ", "")
    name = f"{factor['title']} · {pool} · {_years(result['actual_start'], result['actual_end'])}"
    now = _now()
    values = dict(
        kind="single", name=name, default_name=name, created=now, updated=now,
        factor_key=factor["key"], factors=_json([dict(key=factor["key"], label=factor["title"],
                                                      params=factor["params"])]),
        params=_json(factor["params"]), universe=result["universe"], universe_title=result["universe_title"],
        start=result["start"], end=result["end"], actual_start=result["actual_start"],
        actual_end=result["actual_end"], snapshot=result["snapshot"], horizons=_json(result["horizons"]),
        horizon=horizon, groups=result["groups"], threshold=None,
        ic_mean=hr["ic_mean"], rank_ic_mean=hr["rank_ic_mean"], icir=hr["icir"], rank_icir=hr["rank_icir"],
        win_rate=hr["rank_ic_positive_ratio"], long_short=hr["long_short"]["mean_return"],
        monotonicity=hr["monotonicity"], coverage=hr["paired_valid_ratio"],
        pair_count=None, high_corr_count=None, max_abs_corr=None, result=_json(result),
    )
    return _insert(values)


def save_corr(result):
    items = result["items"]
    pool = result["universe_title"].replace(" ", "")
    name = f"多因子相关性({len(items)}项) · {pool} · {_years(result['actual_start'], result['actual_end'])}"
    correlations = [abs(p["rank_corr_mean"]) for p in result["pairs"] if p["rank_corr_mean"] is not None]
    now = _now()
    values = dict(
        kind="corr", name=name, default_name=name, created=now, updated=now,
        factor_key=None,
        factors=_json([dict(key=i["key"], label=i["label"], params=i["params"]) for i in items]),
        params=_json({}), universe=result["universe"], universe_title=result["universe_title"],
        start=result["start"], end=result["end"], actual_start=result["actual_start"],
        actual_end=result["actual_end"], snapshot=result["snapshot"], horizons=_json([]),
        horizon=None, groups=None, threshold=result["threshold"],
        ic_mean=None, rank_ic_mean=None, icir=None, rank_icir=None, win_rate=None,
        long_short=None, monotonicity=None, coverage=None,
        pair_count=len(result["pairs"]), high_corr_count=len(result["high_correlation"]),
        max_abs_corr=max(correlations) if correlations else None, result=_json(result),
    )
    return _insert(values)


def _insert(values):
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    with database() as db:
        cursor = db.execute(f"INSERT INTO archives ({columns}) VALUES ({marks})", tuple(values.values()))
        return cursor.lastrowid


def listing(kind=None, favorite=False, query=""):
    if kind not in (None, "", *KINDS):
        raise ValueError("归档类型只能是 single 或 corr")
    sql, args = f"SELECT {SUMMARY_SQL} FROM archives WHERE 1=1", []
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if favorite:
        sql += " AND favorite=1"
    with database() as db:
        rows = [_summary(row) for row in db.execute(sql + " ORDER BY id DESC", args)]
    words = str(query or "").lower().split()
    if words:
        def text(item):
            parts = [item["name"], item["note"], item["universe_title"], item["universe"], item["actual_start"],
                     item["actual_end"], item["start"], item["end"], item["created"][:10],
                     "单因子检验" if item["kind"] == "single" else "多因子相关性"]
            parts += [f["label"] + " " + f["key"] for f in item["factors"]]
            return " ".join(str(p) for p in parts).lower()
        rows = [item for item in rows if all(word in text(item) for word in words)]
    return rows


def detail(archive_id):
    with database() as db:
        row = _row(db, archive_id, full=True)
        return dict(_summary(row), result=json.loads(row["result"]))


def _text(value, field, limit):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError(f"{'名称' if field == 'name' else '备注'}须为文本，最多 {limit} 字")
    if field == "name" and any(ord(c) < 32 for c in value):
        raise ValueError("名称须为单行文本")
    return value.strip()


def update(archive_id, body):
    if not isinstance(body, dict) or not body or body.keys() - {"name", "note", "favorite"}:
        raise ValueError("只能编辑名称、备注和收藏")
    changes = {}
    if "name" in body:
        changes["name"] = _text(body["name"], "name", MAX_NAME)
    if "note" in body:
        changes["note"] = _text(body["note"], "note", MAX_NOTE)
    if "favorite" in body:
        if type(body["favorite"]) is not bool:
            raise ValueError("收藏状态无效")
        changes["favorite"] = int(body["favorite"])
    with database() as db:
        row = _row(db, archive_id)
        if "name" in changes and not changes["name"]:
            changes["name"] = row["default_name"]
        changes["updated"] = _now()
        db.execute(f"UPDATE archives SET {', '.join(k + '=?' for k in changes)} WHERE id=?",
                   (*changes.values(), archive_id))
        return _summary(_row(db, archive_id))


def delete(archive_id):
    with database() as db:
        if _row(db, archive_id)["favorite"]:
            raise jobs.Busy("请先取消收藏再删除")
        db.execute("DELETE FROM archives WHERE id=?", (archive_id,))
    return dict(ok=True)


METRICS = (
    # key, label, better direction ("abs": larger magnitude, "high": larger value)
    ("rank_ic_mean", "Rank IC", "abs"),
    ("ic_mean", "IC", "abs"),
    ("rank_icir", "Rank ICIR", "abs"),
    ("icir", "ICIR", "abs"),
    ("win_rate", "Rank IC 胜率", "high"),
    ("long_short", "多空收益", "abs"),
    ("monotonicity", "单调性", "abs"),
    ("coverage", "覆盖率", "high"),
)
SETTINGS = (
    ("factor", "因子"), ("params", "因子参数"), ("universe", "股票池"), ("period", "区间"),
    ("horizons", "持有期"), ("groups", "分组数"), ("snapshot", "行情快照"),
)


def _ids(raw):
    if isinstance(raw, str):
        raw = [part for part in raw.split(",") if part.strip()]
        try:
            raw = [int(part) for part in raw]
        except ValueError:
            raise ValueError("对比编号无效") from None
    if not isinstance(raw, list) or any(type(i) is not int or i <= 0 for i in raw):
        raise ValueError("请选择要对比的研究归档")
    ids = list(dict.fromkeys(raw))
    if len(ids) < 2:
        raise ValueError("请至少选择 2 条单因子检验归档进行对比")
    if len(ids) > MAX_COMPARE:
        raise ValueError(f"一次最多对比 {MAX_COMPARE} 条研究归档")
    return ids


def compare(ids):
    ids = _ids(ids)
    with database() as db:
        rows = [_row(db, i, full=True) for i in ids]
    if any(row["kind"] != "single" for row in rows):
        raise ValueError("跨区间对比仅支持单因子检验归档")
    records = [dict(_summary(row), result=json.loads(row["result"])) for row in rows]

    settings = []
    for key, label in SETTINGS:
        values = []
        for rec in records:
            if key == "factor":
                value = rec["factors"][0]["label"]
            elif key == "params":
                value = "，".join(f"{k}={v}" for k, v in rec["params"].items()) or "默认"
            elif key == "universe":
                value = rec["universe_title"]
            elif key == "period":
                value = f"{rec['actual_start']} 至 {rec['actual_end']}"
            elif key == "horizons":
                value = "、".join(f"{h} 日" for h in rec["horizons"])
            elif key == "groups":
                value = f"{rec['groups']} 组"
            else:
                value = rec["snapshot"]
            values.append(value)
        settings.append(dict(key=key, label=label, values=values, differs=len(set(values)) > 1))

    metrics = [dict(key="horizon", label="指标持有期", values=[rec["horizon"] for rec in records],
                    best=[], differs=len({rec["horizon"] for rec in records}) > 1)]
    for key, label, direction in METRICS:
        values = [rec[key] for rec in records]
        scored = [(abs(v) if direction == "abs" else v) for v in values if v is not None]
        best = []
        if scored and len(set(scored)) > 1:
            top = max(scored)
            best = [i for i, v in enumerate(values)
                    if v is not None and (abs(v) if direction == "abs" else v) == top]
        metrics.append(dict(key=key, label=label, direction=direction, values=values, best=best))

    horizons = sorted({h for rec in records for h in rec["horizons"]})
    decay = []
    for h in horizons:
        entry = dict(horizon=h, rank_ic=[], ic=[], rank_icir=[], long_short=[])
        for rec in records:
            hr = rec["result"]["results"].get(str(h))
            entry["rank_ic"].append(hr["rank_ic_mean"] if hr else None)
            entry["ic"].append(hr["ic_mean"] if hr else None)
            entry["rank_icir"].append(hr["rank_icir"] if hr else None)
            entry["long_short"].append(hr["long_short"]["mean_return"] if hr else None)
        decay.append(entry)

    quantiles = []
    for rec in records:
        hr = rec["result"]["results"][str(rec["horizon"])]
        groups = rec["groups"]
        means = {q["group"]: q["mean_return"] for q in hr["quantiles"]}
        quantiles.append(dict(
            id=rec["id"], horizon=rec["horizon"], groups=groups,
            # Normalize to relative position so 3, 5 and 10 groups can be drawn together.
            values=[dict(group=g, position=round((g - 1) / (groups - 1), 4) if groups > 1 else 0.0,
                         mean_return=means.get(g)) for g in range(1, groups + 1)],
            long_short=hr["long_short"]["mean_return"],
        ))

    for rec in records:
        del rec["result"]
    return dict(records=records, settings=settings, metrics=metrics, decay=decay, quantiles=quantiles)
