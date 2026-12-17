"""Identify the source tree, dependency lock and local Qlib snapshot of a run."""

import hashlib
import json
import os
import subprocess
import tomllib
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
PROJECT = PACKAGE.parents[1]


def file_sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tree_digest(root, paths):
    digest = hashlib.sha256()
    count = 0
    for path in paths:
        name = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(name + b"\0" + bytes.fromhex(file_sha256(path)))
        count += 1
    return digest.hexdigest(), count


def snapshot_info(root):
    def fail(error):
        raise error

    def inputs():
        for directory in ("calendars", "instruments", "features"):
            for base, dirs, names in os.walk(root / directory, onerror=fail):
                dirs.sort()
                for name in sorted(names):
                    if name.endswith((".txt", ".bin")):
                        yield Path(base, name)

    digest, count = tree_digest(root, inputs())
    return {"snapshot_sha256": digest, "snapshot_files": count, "snapshot_hash_format": "qlib-tree-v1"}


def project_info():
    build = PACKAGE / "_build_info.json"
    if build.exists():
        return json.loads(build.read_text(encoding="utf-8"))
    sources = sorted(path for path in PACKAGE.rglob("*") if path.suffix in {".py", ".js", ".css", ".html", ".json"})
    source, _ = tree_digest(PACKAGE, sources)
    info = dict(project_commit=None, project_dirty=None, source_sha256=source, lock_sha256=None)
    if PROJECT / "src/ashare_quant" != PACKAGE:
        return info
    if (PROJECT / "uv.lock").is_file():
        info["lock_sha256"] = file_sha256(PROJECT / "uv.lock")
    if (PROJECT / "pyproject.toml").is_file():
        info["quant_seed"] = tomllib.loads((PROJECT / "pyproject.toml").read_text())["project"]["version"]
    if (PROJECT / ".git").exists():
        try:
            commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=PROJECT, text=True)
            changes = subprocess.check_output(["git", "status", "--porcelain"], cwd=PROJECT, text=True)
        except (OSError, subprocess.CalledProcessError):
            return info
        info.update(project_commit=commit.strip(), project_dirty=bool(changes))
    return info


def case_digest(period, samples, coverage, quotes):
    """Fingerprint the values exposed to each strategy, exchange and benchmark."""
    import pandas as pd

    digest = hashlib.sha256()
    for frame in (period.benchmark.to_frame("benchmark"), samples, coverage, quotes):
        frame = frame.sort_index(axis=1)
        header = [list(frame.index.names), list(frame.columns), list(map(str, frame.dtypes)), len(frame)]
        digest.update(json.dumps(header).encode("utf-8") + b"\0")
        digest.update(pd.util.hash_pandas_object(frame, index=True).to_numpy(dtype="<u8").tobytes())
    return digest.hexdigest()
