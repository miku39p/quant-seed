"""One durable update request shared by the local Web server and the updater."""

import json
import logging
import math
import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from ..storage import atomic_text
from ..web import jobs
from ..web.resources import load_resources
from . import snapshot
from .providers import PROVIDERS, github
from .schedule import load_settings, next_run

STATE = Path("state/market")
REQUEST = STATE / "request.json"
STATUS = STATE / "status.json"
SCHEDULE = STATE / "schedule.json"
FALLBACK_ARCHIVE = 600 * 1024**2
INSTALLED = {"新快照已启用", "新快照已启用，旧行情清理未完成"}
PROVIDER = PROVIDERS["github"]


def clock():
    return datetime.now(timezone.utc)


def now():
    return clock().isoformat(timespec="seconds")


def read(path):
    try:
        value = json.loads(path.read_bytes())
        if not isinstance(value, dict):
            raise ValueError("行情状态不是对象")
        return value
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError):
        logging.exception("行情状态文件损坏，已忽略 %s", path)
        return {}


def save(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, allow_nan=False))


@contextmanager
def lock(name, *, shared=False, wait=False):
    import fcntl
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / name).open("a") as f:
        try:
            mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
            fcntl.flock(f, mode if wait else mode | fcntl.LOCK_NB)
        except BlockingIOError:
            raise jobs.Busy("行情更新任务正在运行") from None
        yield


def online():
    try:
        with lock("ready.lock"):
            return False
    except jobs.Busy:
        return True


def is_busy():
    return REQUEST.exists() or read(STATUS).get("state") in ("queued", "running")


@lock("snapshot.lock", shared=True, wait=True)
def status(pinned=None, reserve_mb=None):
    current = pinned if pinned is not None else snapshot.current()
    usage = shutil.disk_usage(current if current.is_dir() else snapshot.ROOT if snapshot.ROOT.is_dir() else ".")
    versions = []
    if pinned is None and snapshot.ROOT.is_dir():
        for entry in sorted(snapshot.ROOT.iterdir(), reverse=True):
            if snapshot.dated(entry.name) and not entry.is_symlink() and (entry / "calendars/day.txt").is_file():
                versions.append(entry.name)
    local = snapshot.describe(current)
    task = read(STATUS)
    reserve = (load_resources().min_free_disk_mb if reserve_mb is None else reserve_mb) * 1024**2
    return dict(local=local, versions=versions, free=usage.free, pinned=pinned is not None,
                pending_cleanup=pinned is None and (any(obsolete(current)) or any(retired())),
                online=online() if pinned is None else False, task=task,
                schedule=schedule(pinned), disk=disk_estimate(usage.free, task, reserve),
                sources=[dict(id=p.key, name=p.name, mode=p.mode, active=p is PROVIDER)
                         for p in PROVIDERS.values()])


@contextmanager
def backtest_submission():
    # Hold the same gate from snapshot selection through the SQLite commit.
    with lock("submit.lock", shared=True, wait=True):
        if read(REQUEST).get("action") in ("update", "cleanup"):
            raise jobs.Busy("正在更新或清理行情，请完成后再提交回测")
        yield


def submit(body, pinned=None):
    if pinned is not None:
        raise ValueError("当前以 --data 固定行情目录，请使用默认数据目录更新")
    if body not in ({"action": "check"}, {"action": "update"}, {"action": "cleanup"}):
        raise ValueError("仅支持检查更新、更新行情或重试清理")
    if not online():
        raise jobs.Busy("行情更新进程未启动，请检查服务状态")
    with lock("submit.lock", wait=True):
        if REQUEST.exists():
            raise jobs.Busy("已有行情任务，请等待完成")
        if body["action"] != "check" and jobs.has_pending():
            raise jobs.Busy("队列中还有未完成的回测，请等回测结束后再更新行情")
        prior = read(STATUS)
        task = dict(action=body["action"], state="queued", stage="等待更新进程", progress=0,
                    started=now(), latest=prior.get("latest"), checked=prior.get("checked"), trigger="manual")
        save(STATUS, task)
        save(REQUEST, body)
        return task


def daily_plan(moment):
    settings = load_settings()
    local = moment.astimezone(ZoneInfo(settings["timezone"]))
    plan = read(SCHEDULE)
    today = local.date().isoformat()
    if plan.get("day") != today:
        plan = {k: v for k, v in plan.items() if k in ("auto_update", "last_auto")} | dict(day=today)
    if type(plan.get("auto_update")) is bool:
        settings["auto_update"] = plan["auto_update"]
    return settings, plan, local


def iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def schedule(pinned=None):
    settings, plan, local = daily_plan(clock())
    enabled = settings["auto_update"] and pinned is None
    return dict(enabled=enabled, time=settings["update_time"], timezone=settings["timezone"],
                retry_count=settings["retry_count"], retry_interval_minutes=settings["retry_interval_minutes"],
                next_run=iso(next_run(settings, plan, local)) if enabled else None,
                last_run=plan.get("last_auto"), done_today=bool(plan.get("done")))


def set_schedule(body, pinned=None):
    if pinned is not None:
        raise ValueError("当前以 --data 固定行情目录，请使用默认数据目录更新")
    if set(body) != {"action", "enabled"} or type(body["enabled"]) is not bool:
        raise ValueError("自动更新开关只接受 enabled 为 true 或 false")
    load_settings()
    with lock("submit.lock", wait=True):
        save(SCHEDULE, read(SCHEDULE) | dict(auto_update=body["enabled"]))
    return status()


def disk_estimate(free, task, reserve):
    latest = task.get("latest") or {}
    pointer = snapshot.ROOT / "current.json"
    source = read(pointer) if pointer.is_file() and not pointer.is_symlink() else {}
    archive, basis = latest.get("size"), "latest"
    if type(archive) is not int or archive <= 0:
        archive, basis = source.get("size"), "local"
    if type(archive) is not int or archive <= 0:
        archive, basis = FALLBACK_ARCHIVE, "fallback"
    required = github.required_space(archive, reserve)
    enough = free >= required

    def mib(n):
        return math.ceil(n / 1024**2)

    warning = None if enough else (f"磁盘空间不足：预计更新需要 {mib(required):,} MiB"
                                   f"（含预留 {mib(reserve):,} MiB），当前可用 {mib(free):,} MiB")
    return dict(free_bytes=free, required_bytes=required, reserve_bytes=reserve, archive_bytes=archive,
                basis=basis, estimated=basis == "fallback", enough=enough, warning=warning)


def record_auto(plan, state, stage, attempt):
    plan["last_auto"] = dict(time=now(), state=state, stage=stage, attempt=attempt)
    save(SCHEDULE, plan)


@lock("submit.lock", wait=True)
def finish_auto(task):
    # The switch may have changed during the download. Always merge into the latest plan.
    plan = read(SCHEDULE)
    if task["stage"] in INSTALLED or task["stage"].startswith("磁盘空间不足"):
        plan["done"] = True
    record_auto(plan, task["state"], task["stage"], task["attempt"])


def queue_auto(reserve, moment):
    """Called under the submission and pin locks. Only the download runs outside them."""
    if REQUEST.exists():
        return False
    settings, plan, local = daily_plan(moment)
    if not settings["auto_update"] or next_run(settings, plan, local) > local:
        return False
    attempt = plan.get("attempts", 0) + 1
    retry = moment.astimezone(timezone.utc) + timedelta(minutes=settings["retry_interval_minutes"])
    plan.update(attempts=attempt, next_attempt=iso(retry))
    plan["done"] = next_run(settings, plan, local).date() != local.date()
    pointer = snapshot.ROOT / "current.json"
    info = read(pointer)
    # A download that completed after midnight belongs to the original trading day.
    prior = read(STATUS)
    try:
        manual_today = (prior.get("trigger") == "manual" and prior.get("stage") in INSTALLED and
                        datetime.fromisoformat(prior["started"]).astimezone(local.tzinfo).date() == local.date())
    except (TypeError, KeyError, ValueError):
        manual_today = False
    if manual_today or info.get("target", info.get("version")) == local.date().isoformat():
        plan["done"] = True
        record_auto(plan, "skipped", "今天已更新过行情，跳过定时更新", attempt)
        return False
    if jobs.has_pending():
        message = "有回测排队或运行，已推迟定时更新" + ("，今天不再重试" if plan["done"] else "，稍后重试")
        record_auto(plan, "deferred", message, attempt)
        return False
    current = snapshot.current()
    usage = shutil.disk_usage(current if current.is_dir() else snapshot.ROOT if snapshot.ROOT.is_dir() else ".")
    disk = disk_estimate(usage.free, prior, reserve)
    if not disk["enough"]:
        plan["done"] = True
        record_auto(plan, "skipped", "磁盘空间不足，已跳过定时更新。" + disk["warning"], attempt)
        return False
    save(STATUS, dict(action="update", trigger="auto", attempt=attempt, state="queued", stage="等待更新进程",
                      progress=0, started=now(), latest=prior.get("latest"), checked=prior.get("checked")))
    save(SCHEDULE, plan)
    save(REQUEST, dict(action="update", trigger="auto"))
    return True


def schedule_tick(reserve, stop, moment=None):
    # A pinned server or an in-flight submission can defer this poll without consuming a retry.
    try:
        with lock("pinned.lock"), lock("submit.lock"):
            queued = queue_auto(reserve, moment or clock())
    except jobs.Busy:
        return
    if queued:
        process(reserve, stop)


def obsolete(active):
    """Only retire older managed trees, including the original imported snapshot."""
    root = snapshot.ROOT
    if (root.is_symlink() or active.is_symlink() or not (active / "calendars/day.txt").is_file()
            or not (active / "source.json").is_file() or (active / "source.json").is_symlink()):
        return
    try:
        info = read(active / "source.json")
    except (ValueError, OSError):
        return
    if (not isinstance(info, dict) or info.get("version") != active.name or info.get("source") != PROVIDER.key
            or info != read(root / "current.json")):
        return
    for path in root.iterdir():
        if (not snapshot.dated(path.name) or path.name >= active.name or path.is_symlink()
                or not path.is_dir() or path.is_mount()):
            continue
        marker = path / "source.json"
        if marker.is_symlink():
            continue
        if marker.is_file():
            try:
                info = read(marker)
            except (ValueError, OSError):
                continue
            if not isinstance(info, dict) or info.get("version") != path.name or info.get("source") != PROVIDER.key:
                continue
        elif path.name != snapshot.INITIAL or not (path / "calendars/day.txt").is_file():
            continue
        if all(p.name in {"calendars", "features", "instruments", "source.json"} for p in path.iterdir()):
            yield path


def retired():
    if snapshot.ROOT.is_symlink():
        return
    for path in snapshot.ROOT.glob(".incoming-????????"):
        if (not path.is_symlink() and (path / "retired").is_dir()
                and not (path / "retired").is_symlink() and len(list(path.iterdir())) == 1):
            yield path


def retire_old():
    # Readers finish before rename, but need not wait for thousands of unlinks.
    with lock("pinned.lock"), lock("snapshot.lock", wait=True):
        for path in list(obsolete(snapshot.current())):
            trash = Path(tempfile.mkdtemp(dir=snapshot.ROOT, prefix=".incoming-"))
            try:
                path.rename(trash / "retired")
            except OSError:
                trash.rmdir()
                raise
    for trash in retired():
        shutil.rmtree(trash)


def install(provider, release, reserve, progress):
    root = snapshot.ROOT
    root.mkdir(parents=True, exist_ok=True)
    previous = snapshot.current()
    target = root / release.version
    # A crash may have happened between publishing the tree and moving the pointer.
    if target.is_dir() and not target.is_symlink() and (target / "source.json").is_file():
        info = read(target / "source.json")
        if info.get("source") == provider.key and all(info.get(k) == v for k, v in asdict(release).items()):
            snapshot.validate(target, previous, release.target)
            save(root / "current.json", info)
            return
    if target.exists() or target.is_symlink():
        raise ValueError("同名行情目录已存在，未覆盖已有数据")
    with tempfile.TemporaryDirectory(dir=root, prefix=".incoming-") as work:
        prepared = provider.prepare(release, Path(work), progress, reserve)
        progress("检查交易日历、股票池和行情文件", 93)
        count = snapshot.validate(prepared, previous, release.target)
        info = dict(**asdict(release), source=provider.key, installed=now(), days=count)
        save(prepared / "source.json", info)
        progress("启用新快照", 99)
        prepared.rename(target)
        try:
            save(root / "current.json", info)
        except OSError:
            # Directory fsync can fail after a successful pointer replacement.
            if read(root / "current.json") != info:
                target.rename(prepared)
            raise


def execute(task, reserve, stop):
    def progress(stage, percent):
        if stop.is_set():
            raise ValueError("更新进程已停止，请重试")
        if (task["stage"], task["progress"]) != (stage, percent):
            task.update(state="running", stage=stage, progress=percent)
            save(STATUS, task)
    if task["action"] == "cleanup":
        progress("重新校验当前行情", 0)
        with jobs.engine_lock():
            active = snapshot.current()
            snapshot.validate(active, None, snapshot.expected_end(active))
            progress("清理旧行情", 90)
            retire_old()
        return "旧行情已清理"
    if task["action"] not in ("check", "update"):
        raise ValueError("未知更新操作")
    progress("检查 GitHub 发布版本", 0)
    release = PROVIDER.latest()
    if not snapshot.dated(release.version) or not snapshot.dated(release.target):
        raise ValueError("发布版本或交易日期无效")
    task.update(latest=asdict(release), checked=now())
    calendar = snapshot.current() / "calendars/day.txt"
    days = calendar.read_text().split() if calendar.is_file() else []
    if days and release.target <= days[-1]:
        return "当前行情已是最新"
    if task["action"] == "check":
        return "发现新版本"
    progress("准备下载", 0)
    with jobs.engine_lock():
        install(PROVIDER, release, reserve, progress)
        try:
            task.update(stage="新快照已启用，正在清理旧行情", progress=99)
            save(STATUS, task)
            retire_old()
        except (OSError, ValueError):
            return "新快照已启用，旧行情清理未完成"
    return "新快照已启用"


def process(reserve, stop):
    task = read(STATUS)
    try:
        stage = execute(task, reserve, stop)
        task.update(state="success", stage=stage, progress=100)
    except jobs.Busy:
        task.update(state="failed", stage="回测或行情检查正在运行，请稍后重试")
    except ValueError as exc:
        task.update(state="failed", stage=str(exc)[:200])
    except Exception as exc:
        task.update(state="failed", stage=f"更新失败（{type(exc).__name__}），请检查网络、磁盘及数据包后重试")
    task["finished"] = now()
    save(STATUS, task)
    REQUEST.unlink(missing_ok=True)
    if task.get("trigger") == "auto":
        try:
            finish_auto(task)
        except (OSError, ValueError):
            logging.exception("保存自动更新结果失败")


def worker(reserve_mb, stop):
    with lock("worker.lock"):
        # A killed download has no visible snapshot. Discard only our staging trees.
        for path in snapshot.ROOT.glob(".incoming-????????"):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
        if REQUEST.exists() or read(STATUS).get("state") in ("running", "queued"):
            task = read(STATUS)
            task.update(state="failed", stage="上次行情任务中断，请重试", finished=now())
            save(STATUS, task)
            REQUEST.unlink(missing_ok=True)
        with lock("ready.lock"):
            schedule_error = False
            while not stop.wait(0.5):
                if REQUEST.is_file():
                    process(reserve_mb * 1024**2, stop)
                else:
                    try:
                        schedule_tick(reserve_mb * 1024**2, stop)
                        schedule_error = False
                    except Exception:
                        if not schedule_error:
                            logging.exception("行情自动更新调度异常")
                        schedule_error = True


@contextmanager
def local_worker(pinned, reserve_mb):
    if pinned is not None:
        # The external updater must also respect --data, even if a download is already in progress.
        with lock("pinned.lock", shared=True, wait=True):
            yield
        return
    if os.environ.get("QUANT_SEED_EXTERNAL_UPDATER") == "1" or online():
        yield
        return
    stop = threading.Event()
    def supervise():
        while not stop.is_set():
            try:
                worker(reserve_mb, stop)
                return
            except jobs.Busy:
                return
            except Exception:
                logging.exception("行情更新线程意外退出，稍后重启")
                stop.wait(5)

    thread = threading.Thread(target=supervise, name="market-update")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


if __name__ == "__main__":
    import signal

    shutdown = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: shutdown.set())
    worker(load_resources().min_free_disk_mb, shutdown)
