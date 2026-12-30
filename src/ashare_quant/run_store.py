"""Validated read/reconcile helpers for local runs/ archives shared by CLI, signals and web."""

import json
import logging
import re
from pathlib import Path

from .periods import case_status
from .storage import write_json

RUNS = Path("runs")
RUN_ID = re.compile(r"backtest-[0-9]{8}T[0-9]{12}Z")
CASE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def child(root, name):
    path = root / name
    if path.is_symlink() or not path.exists():
        raise FileNotFoundError
    return path


def read(root, name):
    return json.loads(child(root, name).read_bytes())


def load(run_id):
    if RUNS.is_symlink() or not RUN_ID.fullmatch(run_id):
        raise FileNotFoundError
    root = child(RUNS, run_id)
    config = read(root, "config.json")
    manifest = read(root, "manifest.json")
    if (config["run_id"] != run_id or config["cases"].keys() != manifest["cases"].keys()
            or not all(CASE.fullmatch(k) for k in config["cases"])):
        raise FileNotFoundError
    if "batch" in config:
        if (not manifest.get("batch") or "periods" not in config or
                len(config["batch"]["base"]) != 1 or not CASE.fullmatch(next(iter(config["batch"]["base"])))):
            raise ValueError("批量测试记录不完整")
    if "periods" in config:
        periods = config["periods"]
        if not isinstance(periods, list) or len(periods) < (1 if "batch" in config else 2) or any(
                len(c["periods"]) != len(periods) for c in manifest["cases"].values()):
            raise ValueError("多区间回测记录不完整")
    return root, config, manifest


def folder(root, key):
    if not CASE.fullmatch(key):
        raise FileNotFoundError
    return child(child(root, "cases"), key)


def reconcile(run_id, reason):
    """Finalize any running/pending manifest entries after a worker or CLI interruption."""
    if not run_id:
        return False, None
    root = RUNS / run_id
    path = root / "manifest.json"
    if not RUN_ID.fullmatch(run_id) or any(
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
    from . import trials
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
    from . import trials
    for run in trials.unfinished():
        reason = "回测进程中断"
        try:
            reconcile(run, reason)
        except (OSError, ValueError, KeyError, TypeError):
            logging.exception("无法核对回测归档 %s", run)
        trials.interrupt(run, reason)
