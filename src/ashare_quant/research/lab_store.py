"""SQLite persistence, locking, and pinned context for saved custom factors."""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from ..storage import (
    create_schema,
    dump_json,
    insert_row,
    migrate,
    sqlite_database,
    sqlite_id,
    update_row,
    utc_now,
)
from .lab_catalog import MAX_FACTORS
from .lab_compiler import _clean_spec, compile_factor

DATABASE = Path("state/custom-factors.db")
SCHEMA_VERSION = 2
SCHEMA = """
    CREATE TABLE IF NOT EXISTS factors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT UNIQUE NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL CHECK(direction IN ('high', 'low')),
        spec TEXT NOT NULL,
        favorite INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    );
"""

_write = threading.RLock()
_local = threading.local()
_pinned = ContextVar("pinned_factors", default=None)


@contextmanager
def submission_guard():
    """Serialize short candidate and factor edits, including nested admission and daily calls."""
    import fcntl

    with _write:
        if getattr(_local, "held", False):
            yield
            return
        DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (DATABASE.parent / "candidate-submission.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            _local.held = True
            try:
                yield
            finally:
                _local.held = False


def _upgrade(db, version):
    columns = {r[1] for r in db.execute("PRAGMA table_info(factors)")}
    if not columns:
        create_schema(db, SCHEMA)
    elif "favorite" not in columns:
        db.execute("ALTER TABLE factors ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")


@contextmanager
def database():
    with sqlite_database(DATABASE) as db:
        migrate(db, SCHEMA_VERSION, _upgrade)
        yield db


def _row(record):
    spec = json.loads(record["spec"])
    compiled = compile_factor(spec)
    return {
        "id": record["id"],
        "key": record["key"],
        "title": record["title"],
        "description": record["description"],
        "direction": record["direction"],
        "tree": spec["tree"],
        "parameters": spec["parameters"],
        "expression": compiled["expression"],
        "formula": compiled["formula"],
        "warmup": compiled["warmup"],
        "favorite": bool(record["favorite"]),
        "created": record["created"],
        "updated": record["updated"],
    }


def list_factors():
    if not DATABASE.is_file():
        return []
    with database() as db:
        rows = db.execute("SELECT * FROM factors ORDER BY id").fetchall()
    return [_row(row) for row in rows]


def get_factor(factor_id):
    sqlite_id(factor_id, "因子编号")
    with database() as db:
        row = db.execute("SELECT * FROM factors WHERE id = ?", (factor_id,)).fetchone()
    if row is None:
        raise FileNotFoundError
    return _row(row)


@contextmanager
def pinned_factors(records):
    """Keep every step of a queued study on its submitted custom definitions."""
    token = _pinned.set(records)
    try:
        yield
    finally:
        _pinned.reset(token)


def find_factor(key):
    if _pinned.get() is not None and isinstance(key, str):
        return _pinned.get().get(key)
    if not isinstance(key, str) or not DATABASE.is_file():
        return None
    with database() as db:
        row = db.execute("SELECT * FROM factors WHERE key = ?", (key,)).fetchone()
    return None if row is None else _row(row)


@submission_guard()
def create_factor(body):
    spec = _clean_spec(body, require_text=True)
    compiled = compile_factor(spec)
    stored = {
        "title": spec["title"],
        "description": spec["description"],
        "direction": spec["direction"],
        "tree": spec["tree"],
        "parameters": spec["parameters"],
    }
    now = utc_now()
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute("SELECT COUNT(*) FROM factors").fetchone()[0]
        if count >= MAX_FACTORS:
            raise ValueError(f"最多保存 {MAX_FACTORS} 个自定义因子")
        factor_id = insert_row(db, "factors", dict(
            key="pending", title=spec["title"], description=spec["description"],
            direction=spec["direction"], spec=dump_json(stored), created=now, updated=now,
        ))
        update_row(db, "factors", {"key": f"custom_{factor_id}"}, "id=?", (factor_id,))
    return get_factor(factor_id) | {"compiled": compiled["expression"]}


@submission_guard()
def update_factor(factor_id, body):
    current = get_factor(factor_id)
    spec = _clean_spec(body, require_text=True)
    compile_factor(spec)
    stored = {
        "title": spec["title"],
        "description": spec["description"],
        "direction": spec["direction"],
        "tree": spec["tree"],
        "parameters": spec["parameters"],
    }
    with database() as db:
        db.execute(
            "UPDATE factors SET title = ?, description = ?, direction = ?, spec = ?, updated = ? WHERE id = ?",
            (spec["title"], spec["description"], spec["direction"], dump_json(stored), utc_now(), current["id"]),
        )
    return get_factor(factor_id)


def set_favorite(factor_id, body):
    if not isinstance(body, dict) or set(body) != {"favorite"}:
        raise ValueError("只能修改收藏状态")
    if type(body["favorite"]) is not bool:
        raise ValueError("收藏状态无效")
    current = get_factor(factor_id)
    with database() as db:
        db.execute("UPDATE factors SET favorite = ? WHERE id = ?", (int(body["favorite"]), current["id"]))
    return get_factor(factor_id)


@submission_guard()
def delete_factor(factor_id):
    current = get_factor(factor_id)
    if current["favorite"]:
        raise ValueError("请先取消收藏再删除")
    with database() as db:
        db.execute("DELETE FROM factors WHERE id = ?", (current["id"],))
    return {"ok": True}
