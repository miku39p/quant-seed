"""Small SQLite helpers shared by local state stores."""

import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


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
