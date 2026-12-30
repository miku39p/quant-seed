"""Shared process locks and read-only queue inspection used by CLI, updater and web."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

STATE = Path("state")


class Busy(ValueError):
    """Raised when an exclusive runtime lock or conflicting active operation prevents progress."""


@contextmanager
def engine_lock(name="engine"):
    """Acquire a non-blocking exclusive advisory lock under state/<name>.lock."""
    import fcntl

    STATE.mkdir(mode=0o700, exist_ok=True)
    with (STATE / f"{name}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy("已有回测或服务在运行") from exc
        yield handle


def has_pending_jobs():
    """Read-only check for active or queued jobs, safe under a read-only state mount."""
    # The external updater sees a read-only state directory. Never create the store
    # or ignore a live WAL (it may contain newly queued jobs).
    path = STATE / "jobs.db"
    if not path.is_file():
        return False
    query = "SELECT 1 FROM jobs WHERE status IN ('queued','running','cancelling') LIMIT 1"
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            return db.execute(query).fetchone() is not None
    except sqlite3.OperationalError as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN):
            raise
        # Closed, checkpointed WAL stores can require creating sidecars even for mode=ro.
        wal = path.with_name("jobs.db-wal")
        if wal.exists():
            return True
        with closing(sqlite3.connect(uri + "&immutable=1", uri=True)) as db:
            return db.execute(query).fetchone() is not None or wal.exists()
