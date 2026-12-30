"""Resource policy for backtest scheduling and market updates. All sizes are in MiB."""

import shutil
from dataclasses import dataclass
from pathlib import Path

from .config import runtime_section


@dataclass(frozen=True)
class Resources:
    max_concurrent_jobs: int = 1
    max_queued_jobs: int = 10
    min_available_memory_mb: int = 512
    min_free_disk_mb: int = 1024
    job_timeout_minutes: int = 30
    max_worker_memory_mb: int = 1024
    memory_reserve_mb: int = 128

    def __post_init__(self):
        for name, value in vars(self).items():
            minimum = 1 if name in ("max_concurrent_jobs", "max_queued_jobs", "job_timeout_minutes") else 0
            if type(value) is not int or value < minimum:
                raise ValueError(f"resources.{name} 必须是至少为 {minimum} 的整数")
        if self.max_concurrent_jobs != 1:
            raise ValueError("单进程调度只支持 max_concurrent_jobs = 1")


def load_resources(minimum=None):
    values = runtime_section("resources")
    if minimum is not None:
        values["min_available_memory_mb"] = minimum
    try:
        return Resources(**values)
    except TypeError as exc:
        raise ValueError(f"resources 设置错误，{exc}") from exc


def available_mb():
    try:
        info = Path("/proc/meminfo").read_text()
        free = int(info.split("MemAvailable:")[1].split()[0]) // 1024
    except (OSError, IndexError, ValueError):
        return None
    base = Path("/sys/fs/cgroup")
    try:
        rel = Path("/proc/self/cgroup").read_text().split("0::/")[1].splitlines()[0]
        group = (base / rel).resolve()
        if not group.is_relative_to(base):
            group = base
    except (OSError, IndexError):
        group = base
    while group.is_relative_to(base):
        try:
            limit = int((group / "memory.max").read_text())
            used = int((group / "memory.current").read_text())
            free = min(free, max(0, limit - used) // 2**20)
        except (OSError, ValueError):
            pass
        group = group.parent
    return free


def free_disk_bytes():
    try:
        return min(shutil.disk_usage(p).free for p in ("runs", "state", ".") if Path(p).is_dir())
    except OSError:
        return 0


def free_disk_mb():
    return free_disk_bytes() // 2**20


def worker_memory(pid):
    try:
        info = Path(f"/proc/{pid}/status").read_text()
        return tuple(int(info.split(k)[1].split()[0]) // 1024 for k in ("VmRSS:", "VmHWM:"))
    except (IndexError, OSError, ValueError):
        return 0, 0
