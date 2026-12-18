"""One durable update request shared by the local Web server and the updater."""

import json
import os
import shutil
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from ..web import jobs
from . import snapshot
from .providers import PROVIDERS

STATE = Path("state/market")
REQUEST = STATE / "request.json"
STATUS = STATE / "status.json"
PROVIDER = PROVIDERS["github"]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
def lock(name):
    import fcntl
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / name).open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise jobs.Busy("行情更新任务正在运行") from None
        yield


def online():
    try:
        with lock("ready.lock"):
            return False
    except jobs.Busy:
        return True


def status(pinned=None):
    current = pinned if pinned is not None else snapshot.current()
    usage = shutil.disk_usage(current if current.is_dir() else snapshot.ROOT if snapshot.ROOT.is_dir() else ".")
    versions = []
    if pinned is None and snapshot.ROOT.is_dir():
        for entry in sorted(snapshot.ROOT.iterdir(), reverse=True):
            if snapshot.dated(entry.name) and not entry.is_symlink() and (entry / "calendars/day.txt").is_file():
                versions.append(entry.name)
    return dict(local=snapshot.describe(current), versions=versions, free=usage.free, pinned=pinned is not None,
                online=online() if pinned is None else False, task=read(STATUS),
                sources=[dict(id=p.key, name=p.name, mode=p.mode, active=p is PROVIDER)
                         for p in PROVIDERS.values()])


def submit(body, pinned=None):
    if pinned is not None:
        raise ValueError("当前以 --data 固定行情目录，请使用默认数据目录更新")
    if body not in ({"action": "check"}, {"action": "update"}):
        raise ValueError("仅支持检查更新或更新行情")
    if not online():
        raise jobs.Busy("行情更新进程未启动，请检查服务状态")
    with lock("submit.lock"):
        if REQUEST.exists():
            raise jobs.Busy("已有行情任务，请等待完成")
        prior = read(STATUS)
        task = dict(action=body["action"], state="queued", stage="等待更新进程", progress=0,
                    started=now(), latest=prior.get("latest"), checked=prior.get("checked"))
        save(STATUS, task)
        save(REQUEST, body)
        return task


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
