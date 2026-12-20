"""Single-user paper desk. Keep snapshot changes and Qlib calls out of concurrent sessions."""

import logging
import threading
from contextlib import contextmanager

from starlette.responses import JSONResponse

from .. import paper
from ..data import manager
from ..quality import calendar
from . import jobs, signal_tracks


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
    return JSONResponse(paper.detail(key))


def command(body, active):
    if not isinstance(body, dict):
        raise ValueError("请提交模拟盘操作")
    values = dict(body)
    action = values.pop("action", None)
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
    if values.keys() - fields - {"snapshot"} or any(
            type(values[k]) is not int for k in values.keys() & {"key", "track_id"}):
        raise ValueError("模拟盘操作参数无效")
    if action == "auto":
        if values.keys() != fields:
            raise ValueError("请指定账户和自动推进状态")
        return handler(**values)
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
            return handler(**values)
    with manager.lock("snapshot.lock", shared=True, wait=True), jobs.engine_lock():
        data = active(values)
        return handler(data, **values)


def tick(active, policy):
    tracking = signal_tracks.has_automatic()
    if (not paper.DATABASE.is_file() and not tracking) or jobs.has_pending():
        return
    free = jobs.available_mb()
    if free is not None and free < max(policy.min_available_memory_mb, policy.memory_reserve_mb):
        return
    if jobs.free_disk_mb() < policy.min_free_disk_mb:
        return
    with manager.lock("snapshot.lock", shared=True):
        data = active()
        if not (data / "calendars/day.txt").is_file():
            return
        trading_days = calendar(data)
        if not trading_days:
            return
        due = paper.due_accounts(trading_days[-1]) if paper.DATABASE.is_file() else []
        if not due and not tracking:
            return
        with jobs.engine_lock():
            if tracking:
                signal_tracks.tick(data)
            if not due:
                return
            try:
                paper.advance(data, due[0], automatic=True, limit=1)
            except jobs.Busy:
                raise
            except Exception as exc:
                logging.exception("模拟账户 %s 自动推进失败", due[0])
                paper.record_error(due[0], str(exc) or type(exc).__name__)


@contextmanager
def worker(active, policy):
    stop = threading.Event()

    def run():
        while not stop.wait(15):
            try:
                tick(active, policy)
            except jobs.Busy:
                continue
            except Exception:
                logging.exception("模拟盘调度异常")
                stop.wait(45)

    thread = threading.Thread(target=run, name="paper-accounts")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
