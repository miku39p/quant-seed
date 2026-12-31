"""Candidate screening-history matching, lifecycle computation, and hydration."""

import json

from ..research import lab
from ..storage import dump_json as _json
from . import jobs, results


def _idea_dict(row):
    return {
        "model": row["model"] or ("local-rule" if row["source"] == "rule" else row["source"]),
        "demo": row["source"] == "demo",
        "goal": row["goal"],
        "reason": row["reason"],
        "failure": row["failure"],
        "generated": True,
        "source": row["source"],
    }


def _live_factors():
    return {f["key"]: f for f in lab.list_factors()}


def _live_expressions():
    """Lightweight map of custom factor key -> compiled scored expression without warmup calls."""
    if not lab.DATABASE.is_file():
        return {}
    with lab.database() as db:
        rows = db.execute("SELECT key, spec FROM factors").fetchall()
    expressions = {}
    for row in rows:
        spec = json.loads(row["spec"])
        expressions[row["key"]] = lab.compile_factor(spec, calculate_warmup=False)["expression"]
    return expressions


def _screen_rows(jobs_db=None):
    from .screening import _set_peer_fingerprints

    if jobs_db is None and not (jobs.STATE / "jobs.db").is_file():
        return []

    def load(db):
        schema = jobs.schema_names(db)
        if not {"jobs", "screens"} <= schema:
            return set(), []
        archived_jobs = set()
        if {"daily_runs", "daily_history"} <= schema:
            archived_jobs = {r[0] for r in db.execute("SELECT job FROM daily_history WHERE archived=1")}
        rows = db.execute("""
            SELECT id, created, label, status, stage, progress, error, seconds,
                   json_extract(payload, '$.screen') AS plan, result
            FROM jobs JOIN screens ON job = id WHERE json_valid(payload)
            ORDER BY jobs.rowid DESC
        """).fetchall()
        return archived_jobs, rows

    if jobs_db is not None:
        archived_jobs, rows = load(jobs_db)
    else:
        with jobs.database() as db:
            archived_jobs, rows = load(db)
    parsed = []
    for row in rows:
        try:
            plan = json.loads(row["plan"])
            items = json.loads(row["result"] or "[]")
        except (TypeError, ValueError):
            continue
        if not isinstance(plan, dict):
            continue
        plan_items = plan.get("items") or []
        if plan_items and all(isinstance(p, dict) and p.get("signal_key") and p.get("fingerprint")
                              for p in plan_items):
            _set_peer_fingerprints(plan_items)
        by_key = {p.get("key"): p for p in plan_items if isinstance(p, dict)}
        if not items:
            if row["status"] in ("failed", "cancelled"):
                reason = "任务已取消" if row["status"] == "cancelled" else "任务中断"
                items = [dict(p, status="interrupted", stage="已中断", reason=reason)
                         for p in plan_items if isinstance(p, dict)]
            else:
                items = [dict(p, status="pending", stage="等待检验") for p in plan_items if isinstance(p, dict)]
        else:
            merged = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                base = by_key.get(item.get("key"), {})
                entry = dict(item)
                if base.get("fingerprint"):
                    entry["fingerprint"] = base["fingerprint"]
                for field in ("candidate_id", "expression", "signal_key", "duplicate", "labels", "formula", "params"):
                    if field not in entry and field in base:
                        entry[field] = base[field]
                if row["status"] in ("failed", "cancelled") and entry.get("status") in ("running", "pending", "waiting"):
                    entry["status"] = "interrupted"
                    entry["reason"] = "任务已取消" if row["status"] == "cancelled" else "任务中断"
                merged.append(entry)
            items = merged
        parsed.append(dict(
            job=row["id"], created=row["created"], label=row["label"], job_status=row["status"],
            stage=row["stage"], progress=row["progress"], error=row["error"], seconds=row["seconds"],
            plan=plan, items=items, archived=row["id"] in archived_jobs,
        ))
    return parsed


def _index_screens(screens):
    """Build O(S * I) inverted maps so candidate run matching avoids O(C * S * I) scans."""
    by_cid = {}
    by_key = {}
    by_expr = {}
    for s_idx, screen in enumerate(screens):
        seen_cid = set()
        seen_expr = set()
        for pos, item in enumerate(screen["items"]):
            cid = item.get("candidate_id")
            if cid is not None and cid not in seen_cid:
                seen_cid.add(cid)
                by_cid.setdefault(cid, []).append((s_idx, pos, item))
            key = item.get("key")
            if key is not None:
                by_key.setdefault(key, []).append((s_idx, pos, item))
            expr = item.get("expression")
            if expr and expr not in seen_expr:
                seen_expr.add(expr)
                by_expr.setdefault(expr, []).append((s_idx, pos, item))
    return dict(screens=screens, by_cid=by_cid, by_key=by_key, by_expr=by_expr)


def _run_entry(screen, item, *, check_removed=True):
    plan = screen["plan"]
    run_id = item.get("run")
    removed = bool(run_id and not (results.RUNS / run_id / "manifest.json").is_file()) if check_removed else False
    return dict(
        job=screen["job"],
        label=screen["label"],
        created=screen["created"],
        job_status=screen["job_status"],
        snapshot=plan.get("snapshot"),
        benchmark=plan.get("benchmark"),
        universe=plan.get("case", {}).get("portfolio", {}).get("universe"),
        source_name=plan.get("source_name"),
        template=dict(case=plan["case"], count=plan["counts"][0], cash=plan["cash"],
                      benchmark=plan["benchmark"], trading=plan["trading"])
        if plan.get("counts") and all(k in plan for k in ("case", "cash", "benchmark", "trading")) else None,
        holdout=bool(plan.get("rules", {}).get("holdout")),
        windows=plan.get("windows", []),
        rules=plan.get("rules", {}),
        expression=item.get("expression"),
        params=item.get("params", {}),
        labels=item.get("labels", {}),
        status=item.get("status", "pending"),
        stage=item.get("stage", ""),
        reason=item.get("reason", ""),
        score=item.get("score"),
        tests=item.get("tests"),
        correlations=item.get("correlations"),
        returns=item.get("returns"),
        wins=item.get("wins"),
        worst_drawdown=item.get("worst_drawdown"),
        stress_loss=item.get("stress_loss"),
        neighbors=item.get("neighbors"),
        validation=item.get("validation"),
        prior=item.get("prior"),
        unknown_source=item.get("unknown_source"),
        run=run_id,
        removed=removed,
        duplicate=item.get("duplicate"),
        fingerprint=item.get("fingerprint"),
    )


def _fingerprint_for(entry):
    if entry.get("fingerprint"):
        return entry["fingerprint"]
    windows = [(w.get("actual_start"), w.get("actual_end")) for w in entry.get("windows") or []]
    return _json([entry.get("snapshot"), entry.get("universe"), entry.get("params"), windows, entry.get("rules")])


def _match_screen_items(row, screen_index, *, factor_exists):
    """Return matched (screen, item) pairs in screen order with exact legacy precedence."""
    cid = row["id"]
    ckey = row["key"]
    fkey = row["factor_key"]
    expr = row["expression"]
    primary = {}
    for s_idx, pos, item in screen_index["by_cid"].get(cid, ()):
        if s_idx not in primary or pos < primary[s_idx][0]:
            primary[s_idx] = (pos, item)
    for s_idx, pos, item in screen_index["by_key"].get(ckey, ()):
        if s_idx not in primary or pos < primary[s_idx][0]:
            primary[s_idx] = (pos, item)
    if factor_exists and fkey:
        for s_idx, pos, item in screen_index["by_key"].get(fkey, ()):
            if not item.get("expression") or item.get("expression") == expr:
                if s_idx not in primary or pos < primary[s_idx][0]:
                    primary[s_idx] = (pos, item)
    fallback = {}
    for s_idx, _pos, item in screen_index["by_expr"].get(expr, ()):
        if s_idx not in primary and s_idx not in fallback:
            fallback[s_idx] = item
    screens = screen_index["screens"]
    hit_indices = sorted(primary.keys() | fallback.keys())
    return [(screens[i], primary[i][1] if i in primary else fallback[i]) for i in hit_indices]


def _match_runs(row, screens, *, factor_exists, screen_index=None, check_removed=True):
    idx = screen_index if screen_index is not None else _index_screens(screens)
    return [
        _run_entry(screen, item, check_removed=check_removed)
        for screen, item in _match_screen_items(row, idx, factor_exists=factor_exists)
    ]


def _passed_variants(spec, default_expression, runs):
    """Only offer parameters that reproduce the actual scored expression of a successful run."""
    defaults = {k: v["default"] for k, v in spec["parameters"].items()}
    variants = []
    for run in runs:
        if run["job_status"] != "success" or run["status"] != "passed" or not run["expression"]:
            continue
        # Equivalent expressions can come from a different parameter schema.
        params = defaults
        if run["expression"] != default_expression:
            try:
                compiled = lab.compile_factor(spec, params=run["params"], calculate_warmup=False)
            except ValueError:
                continue
            if compiled["expression"] != run["expression"]:
                continue
            params = compiled["params"]
        variants.append(dict(job=run["job"], label=run["label"], params=params, expression=run["expression"]))
    return variants


def _lifecycle_for(row, factor_exists, runs, *, spec=None):
    active_job = any(r["job_status"] in ("queued", "running", "cancelling") for r in runs)
    finished = [r for r in runs if r["job_status"] not in ("queued", "running", "cancelling")]
    completed = [r for r in finished if r["status"] != "interrupted"]
    if factor_exists:
        return "admitted", active_job, []
    if active_job:
        return "running", active_job, []
    parsed_spec = json.loads(row["spec"]) if spec is None else spec
    variants = _passed_variants(parsed_spec, row["expression"], completed)
    if variants:
        return "passed", active_job, variants
    if completed and completed[0]["status"] == "rejected":
        return "rejected", active_job, variants
    if completed:
        return "failed", active_job, variants
    return "pending", active_job, variants


def _hydrate(row, screens, live_factors, *, include_runs=False, screen_index=None):
    fkey = row["factor_key"]
    live = live_factors.get(fkey) if fkey else None
    factor_exists = bool(live and live["expression"] == row["expression"])
    runs = _match_runs(row, screens, factor_exists=factor_exists, screen_index=screen_index)
    spec = json.loads(row["spec"])
    lifecycle, active_job, variants = _lifecycle_for(row, factor_exists, runs, spec=spec)
    if include_runs and lifecycle in ("admitted", "running"):
        finished = [r for r in runs if r["job_status"] not in ("queued", "running", "cancelling")]
        completed = [r for r in finished if r["status"] != "interrupted"]
        variants = _passed_variants(spec, row["expression"], completed)
    non_interrupted = [r for r in runs if r["status"] != "interrupted"]
    distinct = {_fingerprint_for(r) for r in non_interrupted}
    screen_count = len(runs)
    latest = None
    if runs:
        head = runs[0]
        latest = {k: head[k] for k in ("job", "label", "created", "job_status", "status", "stage", "reason", "score", "run", "removed")}
    data = {
        "id": row["id"],
        "key": row["key"],
        "title": row["title"],
        "description": row["description"],
        "direction": row["direction"],
        "expression": row["expression"],
        "formula": row["formula"],
        "warmup": live["warmup"] if factor_exists else row["warmup"],
        "spec": spec,
        "source": row["source"],
        "model": row["model"],
        "goal": row["goal"],
        "reason": row["reason"],
        "failure": row["failure"],
        "idea": _idea_dict(row),
        "note": row["note"],
        "factor_id": row["factor_id"] if factor_exists else None,
        "factor_key": fkey if factor_exists else None,
        "factor_exists": factor_exists,
        "admitted_at": row["admitted_at"] if factor_exists else None,
        "lifecycle": lifecycle,
        "active_job": active_job,
        "screen_count": screen_count,
        "repeat_count": max(0, len(non_interrupted) - len(distinct)),
        "latest_screen": latest,
        "created": row["created"],
        "updated": row["updated"],
    }
    if include_runs:
        data["passed_variants"] = variants
        for r in runs:
            r.pop("fingerprint", None)
        data["runs"] = runs
    return data



def _archived_ids(screens):
    """Only retire candidates whose entire screening history is archived and unsuccessful."""
    retired, protected = set(), set()
    for screen in screens:
        for item in screen["items"]:
            cid = item.get("candidate_id")
            if not cid:
                continue
            if screen.get("archived") and item["status"] in ("rejected", "failed"):
                retired.add(cid)
            else:
                protected.add(cid)
    return retired - protected


def _retired(row, archived):
    return row["id"] in archived and not row["note"] and not row["factor_key"]
