"""Single-user paper desk. Keep snapshot changes and Qlib calls out of concurrent sessions."""

import logging
import threading
from contextlib import contextmanager

from starlette.responses import JSONResponse

from .. import paper
from ..data import manager
from ..quality import calendar
from . import jobs, signal_tracks


def read(request):
    params = request.path_params
    if "signal_id" in params:
        return JSONResponse(paper.archived_signal(params["signal_id"]))
    if "account_id" in params:
        key = params["account_id"]
        if request.url.path.endswith("/history"):
            return JSONResponse(paper.history(key))
        return JSONResponse(paper.session(key, request.query_params.get("day")))
    query = request.query_params
    key = int(query["account_id"]) if "account_id" in query else None
    return JSONResponse(paper.archives(int(query.get("page", "1")), key))


def command(body, active):
    if not isinstance(body, dict):
        raise ValueError("请提交模拟盘操作")
    values = dict(body)
    action = values.pop("action", None)
    commands = {
        "open": (paper.open_account, {"name", "plan_id", "start", "benchmark", "cash", "auto"}),
        "advance": (paper.advance, {"key", "until"}),
        "compare": (paper.compare, {"key"}),
        "run": (paper.run_plan, {"plan_id", "day", "cash", "positions"}),
        "auto": (paper.toggle, {"key", "enabled"}),
    }
    if action not in commands:
        raise ValueError("未知的模拟盘操作")
    handler, fields = commands[action]
    if values.keys() - fields - {"snapshot"} or any(
            type(values[k]) is not int for k in values.keys() & {"key", "plan_id"}):
        raise ValueError("模拟盘操作参数无效")
    if action == "auto":
        if values.keys() != fields:
            raise ValueError("请指定账户和自动推进状态")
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
        due = paper.due_accounts(calendar(data)[-1]) if paper.DATABASE.is_file() else []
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
