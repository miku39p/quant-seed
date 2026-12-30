"""One local SQLite queue, one scheduler, one memory-isolated backtest at a time."""

import json
import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from ..periods import case_status
from .resources import Resources, available_mb, free_disk_mb, worker_memory
from ..cli import parse_args, run_experiment, write_json
from ..storage import sqlite_database

STATE = Path("state")


@contextmanager
def engine_lock(name="engine"):
    import fcntl

    STATE.mkdir(mode=0o700, exist_ok=True)
    with (STATE / f"{name}.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Busy("已有回测或服务在运行") from exc
        yield handle


class Busy(ValueError):
    pass


@contextmanager
def database(timeout=5):
    with sqlite_database(STATE / "jobs.db", timeout=timeout, synchronous="NORMAL") as db:
        yield db


def schema_names(db):
    """Read available tables and views without migrating an older job store."""
    return {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}


def initialize():
    STATE.mkdir(mode=0o700, exist_ok=True)
    with database() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, created INTEGER, payload TEXT, label TEXT,
            status TEXT, stage TEXT, progress INTEGER DEFAULT 0, run_id TEXT, error TEXT,
            started REAL, seconds REAL, peak_mb INTEGER, last_stage TEXT)""")
        db.execute("CREATE INDEX IF NOT EXISTS job_status ON jobs(status)")
        db.execute("CREATE TABLE IF NOT EXISTS requests (token TEXT PRIMARY KEY, job TEXT NOT NULL, screen_hash TEXT)")
        if "screen_hash" not in {r["name"] for r in db.execute("PRAGMA table_info(requests)")}:
            db.execute("ALTER TABLE requests ADD COLUMN screen_hash TEXT")
        db.execute("""CREATE TABLE IF NOT EXISTS combinations (
            job TEXT PRIMARY KEY REFERENCES jobs(id), result TEXT, done INTEGER DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS screens (
            job TEXT PRIMARY KEY REFERENCES jobs(id), result TEXT, active_run TEXT, done INTEGER DEFAULT 0)""")
        db.execute("""CREATE TABLE IF NOT EXISTS daily_plan (
            id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL, baseline TEXT NOT NULL, enabled INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS daily_runs (
            job TEXT PRIMARY KEY REFERENCES jobs(id), fingerprint TEXT NOT NULL, snapshot TEXT NOT NULL,
            attempt INTEGER NOT NULL, reviewed INTEGER, UNIQUE(fingerprint, snapshot, attempt))""")
        if "archived" not in {r["name"] for r in db.execute("PRAGMA table_info(daily_runs)")}:
            db.execute("ALTER TABLE daily_runs ADD COLUMN archived INTEGER")
        db.execute("""CREATE VIEW IF NOT EXISTS daily_history AS
                      SELECT rowid AS sequence, job, fingerprint, snapshot, attempt, reviewed,
                             coalesce(archived, reviewed IS NOT NULL AND reviewed <= unixepoch()-90*86400) AS archived
                      FROM daily_runs""")
        db.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, stamp TEXT, summary TEXT)")


def _job_key(payload):
    if not isinstance(payload, dict) or "screen" not in payload:
        return payload
    screen = dict(payload["screen"])
    screen["items"] = [
        {k: v for k, v in item.items() if k not in ("duplicate", "trial_overlaps")}
        for item in screen["items"]
    ]
    return dict(payload, screen=screen)


def screen_request_hash(body):
    # Bind the token to the original request, before snapshot resolution and duplicate filtering.
    return sha256(json.dumps(body, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def screen_replay(token, request_hash):
    if not token:
        return None
    with database() as db:
        prior = db.execute("SELECT job,screen_hash FROM requests WHERE token=?", (token,)).fetchone()
    if prior is None or prior["screen_hash"] is None:
        return None  # Older requests are compared using their prepared payload in submit().
    if prior["screen_hash"] != request_hash:
        raise Busy("提交编号已用于其他参数，请重新提交")
    return prior["job"]


def submit(payload, limit=10, token=None, *, screen_hash=None):
    if token is not None and not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}", token):
        raise ValueError("提交编号无效")
    key_payload = _job_key(payload)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if token:
            prior = db.execute("SELECT id,payload,screen_hash FROM jobs JOIN requests ON job=id WHERE token=?", (token,)).fetchone()
            if prior:
                if prior["screen_hash"] is not None:
                    if prior["screen_hash"] != screen_hash:
                        raise Busy("提交编号已用于其他参数，请重新提交")
                    return prior["id"]
                if _job_key(json.loads(prior["payload"])) != key_payload:
                    raise Busy("提交编号已用于其他参数，请重新提交")
                return prior["id"]
        key = enqueue(db, payload, limit)
        if token:
            db.execute("INSERT INTO requests(token,job,screen_hash) VALUES(?,?,?)", (token, key, screen_hash))
    return key


def enqueue(db, payload, limit):
    """Insert or merge a job under the caller's immediate transaction."""
    raw = json.dumps(payload, allow_nan=False)
    key_payload = _job_key(payload)
    waiting = db.execute("SELECT id,status,payload FROM jobs WHERE status IN ('queued','running')").fetchall()
    key = next((r["id"] for r in waiting if _job_key(json.loads(r["payload"])) == key_payload), None)
    if not key:
        if sum(r["status"] == "queued" for r in waiting) >= limit:
            raise Busy(f"已有 {limit} 个排队任务，请稍后提交")
        key = uuid4().hex
        db.execute("""INSERT INTO jobs(id,created,payload,label,status,stage)
                    VALUES(?,?,?,?,'queued','等待执行')""",
                   (key, int(time.time()), raw, payload.get("name") or " · ".join(payload["config"]["cases"])))
        if "combination" in payload:
            db.execute("INSERT INTO combinations(job) VALUES(?)", (key,))
        if "screen" in payload:
            db.execute("INSERT INTO screens(job) VALUES(?)", (key,))
    return key


def retry_options(key):
    with database() as db:
        row = db.execute("SELECT payload FROM jobs WHERE id=?", (key,)).fetchone()
    if not row:
        raise FileNotFoundError
    data = json.loads(row["payload"])
    data.pop("data", None)
    return data


def has_pending():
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


def recent():
    with database() as db:
        return [dict(row) for row in db.execute("""
            SELECT id,created,label,status,stage,progress,run_id,error,started,seconds,peak_mb,last_stage,
                EXISTS(SELECT 1 FROM combinations WHERE job=jobs.id) AS combination,
                EXISTS(SELECT 1 FROM screens WHERE job=jobs.id) AS screening,
                EXISTS(SELECT 1 FROM daily_runs WHERE job=jobs.id) AS daily FROM jobs
            ORDER BY status IN ('running','cancelling') DESC, status='queued' DESC,
            CASE WHEN status='queued' THEN rowid ELSE -rowid END
            LIMIT (SELECT max(7,count(*)) FROM jobs WHERE status IN ('queued','running','cancelling'))""")]


def cancel(key):
    with database() as db:
        changed = db.execute("""UPDATE jobs SET
            status=CASE status WHEN 'queued' THEN 'cancelled' ELSE 'cancelling' END,
            stage=CASE status WHEN 'queued' THEN '已取消' ELSE '正在取消' END
            WHERE id=? AND status IN ('queued','running')""", (key,)).rowcount
    if not changed:
        raise Busy("任务不存在或已经结束")


def reconcile(run_id, reason):
    if not run_id:
        return False, None
    root = Path("runs") / run_id
    path = root / "manifest.json"
    if not re.fullmatch(r"backtest-[0-9]{8}T[0-9]{12}Z", run_id) or any(
            p.is_symlink() for p in (root.parent, root, path, path.with_suffix(".tmp"))):
        raise ValueError("运行路径无效")
    if not path.is_file():
        return False, None
    manifest = json.loads(path.read_bytes())
    cases = manifest["cases"]
    if not isinstance(cases, dict) or not cases or not all(isinstance(c, dict) for c in cases.values()):
        raise ValueError("无效的方案记录")
    if manifest["status"] == "success":
        if any(c.get("status") != "success" for c in cases.values()):
            raise ValueError("方案与回测状态不一致")
        return True, None
    from .. import trials
    trials.interrupt(run_id, reason)
    if manifest["status"] == "running":
        manifest["status"] = "incomplete"
        for case in [*cases.values(), *manifest.get("stress", [])]:
            for part in case.get("periods", [case]):
                if part.get("status") in ("pending", "running"):
                    part.update(status="failed", error=reason)
            if "periods" in case:
                case["status"] = case_status(case["periods"])
        write_json(path, manifest)
    errors = [s["error"] for s in manifest.get("stress", []) if s.get("error")]
    for key, case in cases.items():
        for index, part in enumerate(case.get("periods", [case]), 1):
            if part.get("error"):
                label = f"第 {index} 段 · {key}" if "periods" in case else key
                errors.append(f"{label} · {part['error']}")
    return False, " / ".join(errors)[:600] or manifest.get("error")


def recover_trials():
    """Recover CLI and worker attempts left by a hard stop. Caller holds engine_lock."""
    from .. import trials
    for run in trials.unfinished():
        reason = "回测进程中断"
        try:
            reconcile(run, reason)
        except (OSError, ValueError, KeyError, TypeError):
            logging.exception("无法核对回测归档 %s", run)
        trials.interrupt(run, reason)


def finish(key, reason, peak=0, seconds=None):
    """Handle corrupt archives independently, outside the SQLite write transaction."""
    with database() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
        combo = db.execute("SELECT done FROM combinations WHERE job=?", (key,)).fetchone()
        screen = db.execute("SELECT * FROM screens WHERE job=?", (key,)).fetchone()
    cancelled = row["status"] == "cancelling"
    try:
        interruption = "已取消" if cancelled else reason
        if combo:
            success, detail = bool(combo["done"]) and not cancelled, None
        elif screen:
            if screen["active_run"]:
                reconcile(screen["active_run"], interruption)
            success, detail = bool(screen["done"]), None
        else:
            success, detail = reconcile(row["run_id"], interruption)
    except (ValueError, TypeError, KeyError, OSError, AttributeError, RecursionError) as exc:
        success, detail = False, f"运行记录损坏或无法读取，{exc}"
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT status FROM jobs WHERE id=?", (key,)).fetchone()
        if not current or current["status"] in ("success", "failed", "cancelled"):
            return
        cancelled = current["status"] == "cancelling"
        success = success and not cancelled
        status, stage = ("success", "已完成") if success else (
            ("cancelled", "已取消") if cancelled else ("failed", "执行失败"))
        error = None if success or cancelled else detail or row["error"] or reason
        db.execute("""UPDATE jobs SET status=?, stage=?, progress=?, error=?, last_stage=stage,
                   seconds=coalesce(?,seconds), peak_mb=max(coalesce(peak_mb,0),?) WHERE id=?""",
                   (status, stage, 100 if success else row["progress"], str(error)[:600] if error else None,
                    seconds, peak, key))
    from .paper import notify
    notify()


def terminate(proc):
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


class Scheduler:
    def __init__(self, policy: Resources, *, daily_tick=None):
        self.daily_tick = daily_tick
        self.policy = policy
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.loop, name="backtest-queue")

    def loop(self):
        # Keep the WAL open across polls instead of checkpointing every status update.
        with database() as db:
            self.schedule(db)

    def schedule(self, db):
        startup = True
        next_check = 0
        while not self.stop.wait(0.5):
            try:
                if self.daily_tick and time.monotonic() >= next_check:
                    next_check = time.monotonic() + 10
                    try:
                        self.daily_tick()
                    except Busy:
                        pass  # The updater or a full queue will be checked again.
                    except Exception:
                        logging.exception("每日研究调度异常")
                if not startup and not db.execute(
                        "SELECT 1 FROM jobs WHERE status IN ('queued','running','cancelling') LIMIT 1").fetchone():
                    continue
                try:
                    with engine_lock() as lock:
                        recover_trials()
                        startup = False
                        self.dispatch(lock)
                except Busy:
                    self.waiting("等待其他回测结束")
            except Exception:
                logging.exception("回测任务调度异常")
                self.stop.wait(3)

    @staticmethod
    def waiting(stage):
        with database() as db:
            db.execute("UPDATE jobs SET stage=? WHERE status='queued' AND stage!=?", (stage, stage))

    def dispatch(self, lock):
        # Only reconcile orphaned tasks while holding the lock inherited by workers.
        with database() as db:
            stale = db.execute("SELECT id FROM jobs WHERE status IN ('running','cancelling')").fetchall()
            queue = db.execute("""SELECT id, (EXISTS(SELECT 1 FROM combinations WHERE job=jobs.id) OR
                                  EXISTS(SELECT 1 FROM screens WHERE job=jobs.id) OR
                                  EXISTS(SELECT 1 FROM daily_runs WHERE job=jobs.id)) AS screening
                                  FROM jobs WHERE status='queued' ORDER BY rowid LIMIT 1""").fetchone()
        for row in stale:
            finish(row["id"], "服务或回测进程中断")
        if not queue:
            return
        policy = self.policy
        free = available_mb()
        threshold = max(policy.min_available_memory_mb, policy.memory_reserve_mb)
        if free is not None and free < threshold:
            self.waiting(f"等待可用内存达到 {threshold} MiB")
            return
        if free_disk_mb() < policy.min_free_disk_mb:
            self.waiting(f"等待可用磁盘达到 {policy.min_free_disk_mb} MiB")
            return
        key = queue["id"]
        run_id = None if queue["screening"] else datetime.now(timezone.utc).strftime("backtest-%Y%m%dT%H%M%S%fZ")
        with database() as db:
            if not db.execute("""UPDATE jobs SET status='running',stage='初始化 Qlib',started=?,run_id=?
                                WHERE id=? AND status='queued'""", (time.time(), run_id, key)).rowcount:
                return
        env = dict(os.environ, OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
                   MKL_NUM_THREADS="1", NUMEXPR_NUM_THREADS="1")
        try:
            proc = subprocess.Popen([sys.executable, "-m", "ashare_quant.web.jobs", key],
                                    env=env, start_new_session=True, pass_fds=(lock.fileno(),),
                                    stdout=subprocess.DEVNULL)
        except OSError as exc:
            finish(key, f"无法启动回测，{exc}")
            return
        self.monitor(key, proc)

    def monitor(self, key, proc):
        start = time.monotonic()
        policy = self.policy
        peak = 0
        reason = None
        checkpoint = 0
        while proc.poll() is None:
            elapsed = time.monotonic() - start
            rss, high = worker_memory(proc.pid)
            peak = max(peak, rss, high)
            free = available_mb()
            if self.stop.is_set():
                reason = "服务停止"
            elif elapsed >= policy.job_timeout_minutes * 60:
                reason = f"超过运行时限 {policy.job_timeout_minutes} 分钟"
            elif policy.max_worker_memory_mb and rss > policy.max_worker_memory_mb:
                reason = f"回测内存超过 {policy.max_worker_memory_mb} MiB"
            elif free is not None and free < policy.memory_reserve_mb:
                reason = f"系统可用内存低于 {policy.memory_reserve_mb} MiB"
            elif free_disk_mb() < policy.min_free_disk_mb:
                reason = f"磁盘可用空间低于 {policy.min_free_disk_mb} MiB"
            if reason:
                break
            try:
                with database(timeout=0.1) as db:
                    row = db.execute("SELECT status FROM jobs WHERE id=?", (key,)).fetchone()
                    if row and row["status"] == "cancelling":
                        reason = "已取消"
                        break
                    if elapsed >= checkpoint:
                        db.execute("UPDATE jobs SET peak_mb=?,seconds=? WHERE id=?", (peak, elapsed, key))
                        checkpoint = elapsed + 2
            except sqlite3.OperationalError:
                # A missed heartbeat must never be interpreted as cancellation.
                pass
            self.stop.wait(0.5)
        if reason:
            terminate(proc)
        finish(key, reason or f"回测进程退出，状态码 {proc.returncode}", peak, time.monotonic() - start)


def run_backtest(payload, run_id, progress):
    argv = ["backtest", "--config", "web.json", "--data", payload["data"], "--cash", str(payload["cash"])]
    if "benchmark" in payload:
        argv.extend(["--benchmark", payload["benchmark"]])
    if "periods" in payload:
        for item in payload["periods"]:
            argv.extend(["--period", item["start"], item["end"]])
    else:
        argv.extend(["--start", payload["start"], "--end", payload["end"]])
    for field, value in payload["trading"].items():
        argv.extend(["--" + field.replace("_", "-"), str(value)])
    args = parse_args(argv)
    if "analysis" in payload:
        args.analysis = payload["analysis"]
    return run_experiment(args, progress=progress, raw=json.dumps(payload["config"]).encode(),
                          run_id=run_id, name=payload.get("name"), batch=payload.get("batch"))


def worker(key):
    with database() as db:
        row = db.execute("SELECT payload,run_id FROM jobs WHERE id=?", (key,)).fetchone()
        payload = json.loads(row["payload"])
    last = 0

    def progress(run_id, stage, percent):
        nonlocal last
        now = time.monotonic()
        if "模拟第" in stage and now - last < 0.5:
            return
        last = now
        try:
            with database(timeout=0.1) as db:
                db.execute("""UPDATE jobs SET stage=?,progress=?
                              WHERE id=? AND status='running'""", (stage, percent, key))
        except sqlite3.OperationalError:
            pass

    try:
        if "daily" in payload:
            from .daily import prepare_job
            prepare_job(key, payload, progress)
        if "combination" in payload:
            from .combinations import execute
            execute(key, payload, progress)
        elif "screen" in payload:
            from .screening import execute
            execute(key, payload, progress)
        else:
            run_backtest(payload, row["run_id"], progress)
    except Exception as exc:
        with database() as db:
            db.execute("UPDATE jobs SET error=? WHERE id=?", (str(exc)[:600], key))
        raise


if __name__ == "__main__":
    worker(sys.argv[1])
