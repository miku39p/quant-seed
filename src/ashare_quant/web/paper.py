"""Single-user paper desk. Keep snapshot changes and Qlib calls out of concurrent sessions."""

import logging
import threading
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from starlette.responses import JSONResponse

from .. import paper
from ..data import manager, snapshot
from ..quality import calendar
from . import jobs

AUTO_TIMEZONE = ZoneInfo("Asia/Shanghai")
RETRY_SECONDS = 300
_wake = threading.Event()


def notify():
    """Wake the background worker immediately (e.g. when auto-run is enabled)."""
    _wake.set()


def next_midnight(now=None):
    current = datetime.now(AUTO_TIMEZONE) if now is None else now.astimezone(AUTO_TIMEZONE)
    return datetime.combine(current.date() + timedelta(days=1), time(0, 0), tzinfo=AUTO_TIMEZONE)


def seconds_until_midnight(now=None):
    current = datetime.now(AUTO_TIMEZONE) if now is None else now.astimezone(AUTO_TIMEZONE)
    return max(1.0, (next_midnight(current) - current).total_seconds())


def _file_stamp(path):
    try:
        st = path.stat()
    except OSError:
        return None
    return (str(path.resolve()), st.st_mtime_ns, st.st_size)


def market_stamp(active):
    """Lightweight fingerprint of the active local market files without parsing calendars."""
    pointer = _file_stamp(snapshot.ROOT / "current.json")
    try:
        data = active()
    except (OSError, ValueError):
        return (pointer, None)
    return (pointer, _file_stamp(data / "calendars/day.txt"))


def reader(active):
    def read(request):
        return _read(request, active)
    return read


def _read(request, active):
    key = request.path_params["account_id"]
    path = request.url.path
    if path.endswith("/history"):
        code = request.query_params.get("benchmark")
        if code is None:
            return JSONResponse(paper.history(key))
        with manager.lock("snapshot.lock", shared=True, wait=True), jobs.engine_lock():
            return JSONResponse(paper.history(key, active(), code))
    if path.endswith("/pending"):
        with manager.lock("snapshot.lock", shared=True, wait=True), jobs.engine_lock():
            return JSONResponse(paper.pending(active(), key))
    if path.endswith("/session"):
        return JSONResponse(paper.session(key, request.query_params.get("day")))
    if "/stocks" in path:
        return JSONResponse(paper.stock_pnl(key, request.path_params.get("instrument")))
    return JSONResponse(paper.detail(key))


def command(body, active):
    if not isinstance(body, dict):
        raise ValueError("请提交模拟盘操作")
    values = dict(body)
    action = values.pop("action", None)
    if action == "review":
        from .. import monitoring
        if (set(values) != {"key", "alert", "conclusion"}
                or type(values["key"]) is not int or not 1 <= values["key"] < 2**63):
            raise ValueError("请指定模拟账户、预警和结论")
        with paper.database() as db:
            return monitoring.review(db, **values)
    commands = {
        "open": (paper.open_account, {"name", "track_id", "start", "benchmark", "cash", "auto", "account_risk"}),
        "advance": (paper.advance, {"key", "until", "to_rebalance"}),
        "compare": (paper.compare, {"key"}),
        "bind": (paper.bind_track, {"key", "track_id"}),
        "risk": (paper.set_account_risk, {"key", "account_risk"}),
        "auto": (paper.toggle, {"key", "enabled"}),
        "delete": (paper.delete_account, {"key"}),
    }
    if action not in commands:
        raise ValueError("未知的模拟盘操作")
    handler, fields = commands[action]
    if action == "open" and not {"name", "track_id", "cash"} <= values.keys():
        raise ValueError("开户需要账户名称、信号记录和初始资金")
    if action in ("advance", "compare") and "key" not in values:
        raise ValueError("请指定模拟账户")
    if values.keys() - fields - {"snapshot"} or any(
            type(values[k]) is not int for k in values.keys() & {"key", "track_id"}):
        raise ValueError("模拟盘操作参数无效")
    if action == "auto":
        if values.keys() != fields:
            raise ValueError("请指定账户和自动推进状态")
        result = handler(**values)
        if values.get("enabled"):
            notify()
        return result
    if action == "delete":
        if values.keys() != {"key"} or type(values["key"]) is not int:
            raise ValueError("请指定要删除的模拟账户")
        # Serialize with advances and the background worker.
        with jobs.engine_lock():
            return paper.delete_account(values["key"])
    if action == "risk":
        if "key" not in values or type(values["key"]) is not int:
            raise ValueError("请指定要调整风控的模拟账户")
        values.pop("snapshot", None)
        with jobs.engine_lock():
            return handler(values["key"], values.get("account_risk"))
    if action == "bind":
        if not fields <= values.keys():
            raise ValueError("请指定账户和要绑定的信号记录")
        values.pop("snapshot", None)
        with manager.lock("snapshot.lock", shared=True, wait=True), jobs.engine_lock():
            result = handler(**values)
        if paper.has_automatic():
            notify()
        return result
    with manager.lock("snapshot.lock", shared=True, wait=True), jobs.engine_lock():
        data = active(values)
        result = handler(data, **values)
    if action == "open" and values.get("auto"):
        notify()
    return result


def tick(active, policy):
    """Advance one due session for the oldest waiting automatic paper account."""
    if not paper.has_automatic():
        return "idle"
    if jobs.has_pending():
        return "deferred"
    free = jobs.available_mb()
    if free is not None and free < max(policy.min_available_memory_mb, policy.memory_reserve_mb):
        return "deferred"
    if jobs.free_disk_mb() < policy.min_free_disk_mb:
        return "deferred"
    with manager.lock("snapshot.lock", shared=True):
        data = active()
        if not (data / "calendars/day.txt").is_file():
            return "idle"
        trading_days = calendar(data)
        if not trading_days:
            return "idle"
        due = paper.due_accounts(trading_days[-1])
        if not due:
            return "idle"
        with jobs.engine_lock():
            try:
                paper.advance(data, due[0], automatic=True, limit=1)
            except jobs.Busy:
                raise
            except Exception as exc:
                logging.exception("模拟账户 %s 自动推进失败", due[0])
                paper.record_error(due[0], str(exc) or type(exc).__name__)
    return "advanced"


def sync_all(active, policy, *, state=None, force=False, stop=None):
    """Catch up all automatic accounts to the latest local market day.

    When force=False and the market files have not changed since the last clean run,
    returns 'skipped' without reading calendars or acquiring the engine lock.
    """
    if not paper.has_automatic():
        if state is not None:
            state["stamp"] = None
        return "idle"
    stamp = market_stamp(active)
    if not force and state is not None and stamp[1] is not None and stamp == state.get("stamp"):
        return "skipped"
    advanced = False
    while not (stop and stop.is_set()):
        status = tick(active, policy)
        if status == "advanced":
            advanced = True
            continue
        if status == "deferred":
            return "deferred"
        if state is not None:
            state["stamp"] = market_stamp(active)
        return "advanced" if advanced else "idle"
    return "stopped"


@contextmanager
def worker(active, policy):
    stop = threading.Event()
    _wake.clear()
    state = {"stamp": None}

    def run():
        # Also notice installations by a separate updater process.
        force = True
        while not stop.is_set():
            retry = False
            try:
                status = sync_all(active, policy, state=state, force=force, stop=stop)
                retry = status == "deferred"
            except jobs.Busy:
                retry = True
            except Exception:
                logging.exception("模拟盘调度异常")
                retry = True
            force = False
            wait_seconds = RETRY_SECONDS if retry else min(60, seconds_until_midnight())
            woken = _wake.wait(timeout=wait_seconds)
            if stop.is_set():
                break
            if woken:
                _wake.clear()
                force = True

    thread = threading.Thread(target=run, name="paper-accounts")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        _wake.set()
        thread.join()
