"""SQLite schema, persistence helpers, and background due-account queries for paper trading."""

import json
from contextlib import contextmanager
from pathlib import Path

from . import monitoring, signal_tracks
from .storage import clean_text, create_schema, dump_json, migrate, preserve_legacy, sqlite_database, utc_now

DATABASE = Path("state/paper.db")
SCHEMA_VERSION = 4
LOG_KINDS = ("开户", "调仓", "风控", "分红送转", "切换信号", "切换风控")

SCHEMA = """
    CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
        initial REAL NOT NULL, benchmark TEXT NOT NULL, start TEXT NOT NULL, opened_on TEXT NOT NULL,
        created TEXT NOT NULL, auto INTEGER NOT NULL, error TEXT, account_risk TEXT);
    CREATE TABLE IF NOT EXISTS bindings (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts,
        track_id INTEGER NOT NULL, track_name TEXT NOT NULL, track_start TEXT NOT NULL,
        case_key TEXT NOT NULL, spec TEXT NOT NULL, day TEXT NOT NULL, created TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions (
        account_id INTEGER NOT NULL REFERENCES accounts, day TEXT NOT NULL, seq INTEGER NOT NULL,
        snapshot TEXT NOT NULL, created TEXT NOT NULL, binding_id INTEGER NOT NULL REFERENCES bindings,
        signal TEXT, cancelled TEXT, equity REAL NOT NULL, cash REAL NOT NULL, benchmark_nav REAL NOT NULL,
        turnover REAL NOT NULL, fee REAL NOT NULL, book TEXT NOT NULL,
        PRIMARY KEY(account_id, day), UNIQUE(account_id, seq));
    CREATE TABLE IF NOT EXISTS logs (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts, day TEXT NOT NULL,
        kind TEXT NOT NULL, created TEXT NOT NULL, detail TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS logs_account_day ON logs(account_id, day);
"""


def _upgrade(db, version):
    if version < 3:
        preserve_legacy(db, ("sessions", "logs", "bindings", "signals", "accounts", "plans"))
        create_schema(db, SCHEMA)
    create_schema(db, monitoring.SCHEMA)


@contextmanager
def database():
    with sqlite_database(DATABASE, foreign_keys=True) as db:
        migrate(db, SCHEMA_VERSION, _upgrade)
        yield db


def _json(obj):
    return dump_json(obj, sort_keys=False)


def _now():
    return utc_now()


def _name(value):
    return clean_text(value, "名称", 1, 64)


def _get(db, sql, *args):
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise ValueError("找不到指定的模拟账户记录")
    return dict(row)


def _account(db, key):
    return _get(db, "SELECT * FROM accounts WHERE id=?", key)


def _last(db, key):
    return _get(db, "SELECT * FROM sessions WHERE account_id=? ORDER BY day DESC LIMIT 1", key)


def _binding(db, key):
    return _get(db, "SELECT * FROM bindings WHERE account_id=? ORDER BY id DESC LIMIT 1", key)


def _bindings(db, key):
    return [dict(row) for row in db.execute("SELECT * FROM bindings WHERE account_id=? ORDER BY id", (key,))]


def _spec(binding):
    return json.loads(binding["spec"])


def _log(db, key, day, kind, detail):
    db.execute("INSERT INTO logs(account_id,day,kind,created,detail) VALUES(?,?,?,?,?)",
               (key, day, kind, _now(), _json(detail)))


def _lock_track(db, track_id):
    """Serialize the final binding with deletion in the attached track store."""
    db.execute("ATTACH DATABASE ? AS signals", (str(signal_tracks.DATABASE),))
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM signals.tracks WHERE id=?", (track_id,)).fetchone():
        raise ValueError("信号记录已删除，请重新选择")


def _bind(db, key, track, day):
    return db.execute("""INSERT INTO bindings(account_id,track_id,track_name,track_start,case_key,spec,day,created)
                         VALUES(?,?,?,?,?,?,?,?)""", (key, track["id"], track["name"], track["start"],
                                                      track["case_key"], _json(track["spec"]), day,
                                                      _now())).lastrowid


def has_automatic():
    if not DATABASE.is_file():
        return False
    with sqlite_database(DATABASE) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            return False
        return db.execute("SELECT 1 FROM accounts WHERE auto=1 AND error IS NULL LIMIT 1").fetchone() is not None


def due_accounts(latest):
    """Only the dashboard worker consumes this list, one session per turn."""
    if not DATABASE.is_file():
        return []
    with sqlite_database(DATABASE) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            return []
        return [row[0] for row in db.execute("""
            SELECT a.id FROM accounts a JOIN sessions s ON s.account_id=a.id
            WHERE a.auto=1 AND a.error IS NULL GROUP BY a.id
            HAVING MAX(s.day) < ? ORDER BY MAX(s.created),a.id""", (latest,))]


def record_error(key, message):
    with database() as db:
        db.execute("UPDATE accounts SET error=? WHERE id=? AND auto=1", (message[:350], key))
