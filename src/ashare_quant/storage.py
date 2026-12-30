"""Small SQLite, atomic file, serialization and validation helpers shared by local state stores."""

import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SQLITE_MAX_INT = 2**63 - 1


def dump_json(value, *, sort_keys=True, compact=True):
    """Serialize JSON canonically without NaN/Infinity or ASCII-escaping Chinese text."""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=sort_keys,
        allow_nan=False,
        separators=(",", ":") if compact else None,
    )


def write_json(path, obj):
    """Atomically write pretty-printed UTF-8 JSON without NaN/Infinity."""
    atomic_text(Path(path), json.dumps(obj, default=str, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def utc_now():
    """Return an explicit UTC ISO-8601 timestamp (seconds precision, +00:00)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_text(
    value,
    label,
    minimum,
    maximum,
    *,
    multiline=False,
    normalize=False,
    check_raw_length=False,
):
    """Validate and trim a single-line or multi-line string without unsafe control characters."""
    if not isinstance(value, str):
        raise ValueError(f"{label}须为文本")
    if multiline:
        if normalize:
            text = value.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ").strip()
            if any((ord(ch) < 32 and ch != "\n") or ord(ch) == 127 or (not ch.isprintable() and ch != "\n") for ch in text):
                raise ValueError(f"{label}不能包含控制字符")
        else:
            text = value.strip()
            if any((not ch.isprintable() or ord(ch) == 127) and ch not in "\n\r\t" for ch in value):
                raise ValueError(f"{label}不能包含控制字符")
    else:
        text = value.strip()
        checked = text if normalize else value
        if any(ord(ch) < 32 or ord(ch) == 127 or not ch.isprintable() for ch in checked):
            raise ValueError(f"{label}必须为单行且不能包含控制字符")
    measured = value if check_raw_length else text
    if not minimum <= len(measured) <= maximum:
        if minimum > 0:
            raise ValueError(f"{label}应为 {minimum} 至 {maximum} 个字符")
        raise ValueError(f"{label}最多 {maximum} 个字符")
    return text


def bounded_int(value, label, minimum, maximum=SQLITE_MAX_INT):
    """Validate an integer (excluding bool) within an inclusive range."""
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label}应为 {minimum} 至 {maximum} 的整数")
    return value


def sqlite_id(value, label="编号"):
    """Validate a positive 64-bit signed SQLite integer identifier."""
    if type(value) is not int or not 1 <= value <= SQLITE_MAX_INT:
        raise ValueError(f"{label}无效")
    return value


@contextmanager
def sqlite_database(path: Path, *, timeout=5, foreign_keys=False, synchronous=None):
    """Open a local SQLite database with the project's common connection setup."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=timeout)) as db, db:
        db.row_factory = sqlite3.Row
        if foreign_keys:
            db.execute("PRAGMA foreign_keys=ON")
        if synchronous is not None:
            db.execute(f"PRAGMA synchronous={synchronous}")
        yield db


def _identifier(value):
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError("SQLite 表名或字段名无效")
    return value


def insert_row(db, table, values):
    """Insert a mapping and return its generated row id."""
    table = _identifier(table)
    columns = [_identifier(column) for column in values]
    if not columns:
        raise ValueError("SQLite 插入记录不能为空")
    marks = ", ".join("?" for _ in columns)
    cursor = db.execute(
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({marks})",
        tuple(values[column] for column in columns),
    )
    return cursor.lastrowid


def update_row(db, table, values, where, where_args=()):
    """Update a mapping using a parameterized WHERE clause and return rowcount."""
    table = _identifier(table)
    columns = [_identifier(column) for column in values]
    if not columns:
        raise ValueError("SQLite 更新记录不能为空")
    assignments = ", ".join(f"{column}=?" for column in columns)
    cursor = db.execute(
        f"UPDATE {table} SET {assignments} WHERE {where}",
        tuple(values[column] for column in columns) + tuple(where_args),
    )
    return cursor.rowcount


def fetch_row(db, sql, args=(), *, missing=None):
    """Fetch one row, optionally raising the supplied exception when absent."""
    row = db.execute(sql, tuple(args)).fetchone()
    if row is None and missing is not None:
        raise missing
    return row


def row_dict(row):
    return None if row is None else dict(row)


def atomic_text(path, text):
    """Publish a complete UTF-8 file, including a durable directory entry."""
    path = Path(path)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8")
    try:
        with tmp:
            tmp.write(text)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def migrate(db, target, upgrade):
    """Only serialize writers that need a migration. Recheck after taking the lock."""
    def version():
        return db.execute("PRAGMA user_version").fetchone()[0]

    if version() < target:
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = version()
            if current < target:
                upgrade(db, current)
                db.execute(f"PRAGMA user_version={target}")


def create_schema(db, schema):
    # executescript implicitly commits the migration. Execute complete statements instead.
    statement = ""
    for line in schema.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError("数据库初始化语句不完整")


def preserve_legacy(db, names):
    """Keep incompatible pre-migration tables for recovery in the same database."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for name in names:
        if name in tables:
            db.execute(f"ALTER TABLE {_identifier(name)} RENAME TO legacy_{name}")
