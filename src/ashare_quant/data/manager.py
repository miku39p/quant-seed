"""One durable update request shared by the local Web server and the updater."""

import json
import math
import os
import re
import shutil
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pathlib import Path

from ..config import runtime_section
from ..web import jobs
from ..web.resources import load_resources
from . import snapshot
from .providers import PROVIDERS
from .providers import github

STATE = Path("state/market")
REQUEST = STATE / "request.json"
STATUS = STATE / "status.json"
SCHEDULE = STATE / "schedule.json"
DEFAULTS = dict(auto_update=False, update_time="22:00", timezone="Asia/Shanghai",
                retry_count=1, retry_interval_minutes=60)
FALLBACK_ARCHIVE = 600 * 1024**2
INSTALLED = {"新快照已启用", "新快照已启用，旧行情清理未完成"}
PROVIDER = PROVIDERS["github"]


def clock():
    return datetime.now(timezone.utc)


def now():
    return clock().isoformat(timespec="seconds")


def read(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def save(path, value):
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(json.dumps(value, ensure_ascii=False).encode())
        Path(tmp.name).replace(path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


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
    return dict(local=local, versions=versions, free=usage.free, pinned=pinned is not None,
                pending_cleanup=pinned is None and (any(obsolete(current)) or any(retired())),
                online=online() if pinned is None else False, task=read(STATUS),
                schedule=schedule(pinned), disk=disk_estimate(usage.free, read(STATUS), local, reserve_mb),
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


def market_settings():
    """Runtime defaults, overridden by the switch saved from the Web page."""
    values = DEFAULTS | runtime_section("market")
    if values.keys() - DEFAULTS.keys():
        raise ValueError("market 包含未知设置")
    if type(values["auto_update"]) is not bool:
        raise ValueError("market.auto_update 必须是布尔值")
    if not isinstance(values["update_time"], str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", values["update_time"]):
        raise ValueError("market.update_time 必须是 HH:MM 格式")
    try:
        tz = ZoneInfo(values["timezone"])
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise ValueError("market.timezone 无效") from None
    for name, low, high in (("retry_count", 0, 12), ("retry_interval_minutes", 1, 720)):
        if type(values[name]) is not int or not low <= values[name] <= high:
            raise ValueError(f"market.{name} 必须是 {low} 到 {high} 之间的整数")
    saved = read(SCHEDULE)
    enabled = saved.get("auto_update") if type(saved.get("auto_update")) is bool else values["auto_update"]
    return dict(values, tz=tz, enabled=enabled), saved


def window(settings, moment):
    """Today's plan: the scheduled instant, the retry slots and the end of the catch-up window."""
    local = moment.astimezone(settings["tz"])
    hour, minute = map(int, settings["update_time"].split(":"))
    start = datetime.combine(local.date(), time(hour, minute), settings["tz"])
    step = timedelta(minutes=settings["retry_interval_minutes"])
    slots = [start + step * i for i in range(settings["retry_count"] + 1)]
    # Attempts missed while stopped are caught up only until one interval after the last slot.
    tomorrow = datetime.combine(local.date() + timedelta(days=1), time(), settings["tz"])
    return local, start, slots, min(slots[-1] + step, tomorrow)


def iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def schedule(pinned=None):
    settings, saved = market_settings()
    local, start, slots, end = window(settings, clock())
    today = local.date().isoformat()
    same = saved.get("day") == today
    attempts = saved.get("attempts", 0) if same else 0
    done = bool(saved.get("done")) if same else False
    enabled = settings["enabled"] and pinned is None
    upcoming = None
    if enabled and not done and attempts < len(slots):
        if attempts == 0:
            upcoming = start if local < end else None
        else:
            upcoming = max(datetime.fromisoformat(saved["next_attempt"]), slots[attempts])
            upcoming = upcoming if upcoming < end else None
    if enabled and upcoming is None:
        upcoming = start + timedelta(days=1)
    return dict(enabled=enabled, time=settings["update_time"], timezone=settings["timezone"],
                retry_count=settings["retry_count"], retry_interval_minutes=settings["retry_interval_minutes"],
                next_run=iso(upcoming) if upcoming else None, last_run=saved.get("last_auto"),
                done_today=done)


def set_schedule(body, pinned=None):
    if pinned is not None:
        raise ValueError("当前以 --data 固定行情目录，请使用默认数据目录更新")
    if set(body) != {"action", "enabled"} or type(body["enabled"]) is not bool:
        raise ValueError("自动更新开关只接受 enabled 为 true 或 false")
    market_settings()
    with lock("submit.lock", wait=True):
        save(SCHEDULE, read(SCHEDULE) | dict(auto_update=body["enabled"]))
    return status()


def disk_estimate(free, task, local, reserve_mb=None):
    reserve = (load_resources().min_free_disk_mb if reserve_mb is None else reserve_mb) * 1024**2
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
    mib = lambda n: math.ceil(n / 1024**2)
    warning = None if enough else (f"磁盘空间不足：预计更新需要 {mib(required):,} MiB"
                                   f"（含预留 {mib(reserve):,} MiB），当前可用 {mib(free):,} MiB")
    return dict(free_bytes=free, required_bytes=required, reserve_bytes=reserve, archive_bytes=archive,
                basis=basis, estimated=basis == "fallback", enough=enough, warning=warning)


def record_auto(plan, state, stage, attempt):
    plan["last_auto"] = dict(time=now(), state=state, stage=stage, attempt=attempt)
    save(SCHEDULE, plan)


def finish_auto(task):
    settings, plan = market_settings()
    attempt = task.get("attempt", 1)
    if task["state"] == "success" and task["stage"] in INSTALLED:
        plan["done"] = True
    elif attempt > settings["retry_count"] or task["stage"].startswith("磁盘空间不足"):
        plan["done"] = True
    else:
        plan["next_attempt"] = iso(datetime.fromisoformat(task.get("auto_time") or now())
                                   + timedelta(minutes=settings["retry_interval_minutes"]))
    record_auto(plan, task["state"], task["stage"], attempt)


def schedule_tick(reserve, stop, moment=None):
    """Start one scheduled update when due. Runs only inside the updater loop."""
    if REQUEST.exists():
        return
    settings, plan = market_settings()
    if not settings["enabled"]:
        return
    moment = moment or clock()
    local, start, slots, end = window(settings, moment)
    today = local.date().isoformat()
    if plan.get("day") != today:
        plan = {k: v for k, v in plan.items() if k in ("auto_update", "last_auto")} | dict(day=today, attempts=0)
    attempts = plan.get("attempts", 0)
    if local < start or local >= end or plan.get("done") or attempts >= len(slots):
        return
    if attempts and moment < max(datetime.fromisoformat(plan["next_attempt"]), slots[attempts]):
        return
    attempt = attempts + 1
    plan.update(attempts=attempt, next_attempt=iso(moment + timedelta(minutes=settings["retry_interval_minutes"])))
    pointer = snapshot.ROOT / "current.json"
    installed = read(pointer).get("installed") if pointer.is_file() else None
    if installed and datetime.fromisoformat(installed).astimezone(settings["tz"]).date() == local.date():
        plan["done"] = True
        record_auto(plan, "skipped", "今天已更新过行情，跳过定时更新", attempt)
        return
    if jobs.has_pending():
        plan["done"] = attempt >= len(slots)
        record_auto(plan, "deferred", "有回测排队或运行，已推迟定时更新" + ("，稍后重试" if not plan["done"] else "，今天不再重试"), attempt)
        return
    current = snapshot.current()
    usage = shutil.disk_usage(current if current.is_dir() else snapshot.ROOT if snapshot.ROOT.is_dir() else ".")
    disk = disk_estimate(usage.free, read(STATUS), None, reserve // 1024**2)
    if not disk["enough"]:
        plan["done"] = True
        record_auto(plan, "skipped", "磁盘空间不足，已跳过定时更新。" + disk["warning"], attempt)
        return
    with lock("submit.lock", wait=True):
        if REQUEST.exists() or jobs.has_pending():
            plan["done"] = attempt >= len(slots)
            record_auto(plan, "deferred", "有回测排队或运行，已推迟定时更新" + ("，稍后重试" if not plan["done"] else "，今天不再重试"), attempt)
            return
        prior = read(STATUS)
        save(STATUS, dict(action="update", trigger="auto", attempt=attempt, state="queued", stage="等待更新进程",
                          progress=0, started=now(), latest=prior.get("latest"), checked=prior.get("checked")))
        save(REQUEST, dict(action="update", trigger="auto"))
    task = read(STATUS) | dict(auto_time=iso(moment))
    save(STATUS, task)
    save(SCHEDULE, plan)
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
    with lock("snapshot.lock", wait=True):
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
            snapshot.validate(target, previous, release.version)
            save(root / "current.json", info)
            return
    if target.exists() or target.is_symlink():
        raise ValueError("同名行情目录已存在，未覆盖已有数据")
    with tempfile.TemporaryDirectory(dir=root, prefix=".incoming-") as work:
        prepared = provider.prepare(release, Path(work), progress, reserve)
        progress("检查交易日历、股票池和行情文件", 93)
        count = snapshot.validate(prepared, previous, release.version)
        info = dict(**asdict(release), source=provider.key, installed=now(), days=count)
        save(prepared / "source.json", info)
        progress("启用新快照", 99)
        prepared.rename(target)
        try:
            save(root / "current.json", info)
        except OSError:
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
            snapshot.validate(active, None, active.name)
            progress("清理旧行情", 90)
            retire_old()
        return "旧行情已清理"
    if task["action"] not in ("check", "update"):
        raise ValueError("未知更新操作")
    progress("检查 GitHub 发布版本", 0)
    release = PROVIDER.latest()
    if not snapshot.dated(release.version):
        raise ValueError("发布版本日期无效")
    task.update(latest=asdict(release), checked=now())
    calendar = snapshot.current() / "calendars/day.txt"
    days = calendar.read_text().split() if calendar.is_file() else []
    if days and release.version <= days[-1]:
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
    try:
        if task.get("trigger") == "auto":
            finish_auto(task)
        elif task.get("action") == "update" and task["state"] == "success" and task["stage"] in INSTALLED:
            settings, plan = market_settings()
            today = clock().astimezone(settings["tz"]).date().isoformat()
            if plan.get("day") != today or not plan.get("done"):
                plan = {k: v for k, v in plan.items() if k != "next_attempt"} | dict(day=today, done=True)
                save(SCHEDULE, plan)
    except (OSError, ValueError):
        pass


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
            while not stop.wait(0.5):
                if REQUEST.is_file():
                    process(reserve_mb * 1024**2, stop)
                else:
                    try:
                        schedule_tick(reserve_mb * 1024**2, stop)
                    except Exception:
                        pass  # A broken schedule must not stop manual updates.


@contextmanager
def local_worker(pinned, reserve_mb):
    if pinned is not None or os.environ.get("QUANT_SEED_EXTERNAL_UPDATER") == "1" or online():
        yield
        return
    stop = threading.Event()
    thread = threading.Thread(target=worker, args=(reserve_mb, stop), name="market-update")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


if __name__ == "__main__":
    import signal
    from ..web.resources import load_resources

    shutdown = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: shutdown.set())
    worker(load_resources().min_free_disk_mb, shutdown)
