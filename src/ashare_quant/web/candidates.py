"""Persistent research candidate store, traceability, duplicate lookup and manual admission."""

import json
import re
from contextlib import contextmanager
from pathlib import Path

from ..research import lab
from ..storage import create_schema, migrate, insert_row, sqlite_database, update_row
from . import jobs, results

DATABASE = Path("state/factor-candidates.db")
SCHEMA_VERSION = 1
MAX_CANDIDATES = 500
MAX_BATCH = 20
SOURCES = ("ai", "demo", "rule")
STATUSES = ("pending", "running", "passed", "rejected", "failed", "admitted")
KEY_PATTERN = re.compile(r"^candidate_([1-9][0-9]*)$")
guard = lab.submission_guard


SCHEMA = """
    CREATE TABLE IF NOT EXISTS candidates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT UNIQUE NOT NULL,
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL CHECK(direction IN ('high', 'low')),
        expression TEXT NOT NULL,
        formula TEXT NOT NULL,
        warmup INTEGER NOT NULL,
        spec TEXT NOT NULL,
        source TEXT NOT NULL CHECK(source IN ('ai', 'demo', 'rule')),
        model TEXT NOT NULL DEFAULT '',
        goal TEXT NOT NULL,
        reason TEXT NOT NULL,
        failure TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        factor_id INTEGER,
        factor_key TEXT,
        admitted_at TEXT,
        created TEXT NOT NULL,
        updated TEXT NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS candidates_expression ON candidates(expression);
    CREATE INDEX IF NOT EXISTS candidates_factor_key ON candidates(factor_key);
"""


@contextmanager
def database():
    with sqlite_database(DATABASE) as db:
        migrate(db, SCHEMA_VERSION, lambda db, version: create_schema(db, SCHEMA))
        yield db


def _json(value):
    from ..storage import dump_json
    return dump_json(value)


def _now():
    from ..storage import utc_now
    return utc_now()


def _text(value, label, lo, hi, *, multiline=False):
    from ..storage import clean_text
    return clean_text(value, label, lo, hi, multiline=multiline)


def _clean_idea(raw):
    allowed = {"model", "goal", "reason", "failure", "demo", "source", "generated"}
    if not isinstance(raw, dict) or set(raw) - allowed:
        raise ValueError("候选来源与假设信息无效")
    if "demo" in raw and type(raw["demo"]) is not bool:
        raise ValueError("候选来源标记无效")
    if "generated" in raw and type(raw["generated"]) is not bool:
        raise ValueError("候选生成标记无效")
    demo = raw.get("demo")
    source = raw.get("source")
    if source is None:
        source = "demo" if demo else "ai"
    if source not in SOURCES:
        raise ValueError("候选来源只能是 ai、demo 或 rule")
    if demo is not None and (source == "demo") != demo:
        raise ValueError("候选来源标记与 demo 不一致")
    model = raw.get("model", "")
    model_min = 0 if source == "rule" else 1
    model = _text(model, "模型名称", model_min, 100)
    goal = _text(raw.get("goal"), "研究方向", 1, 500, multiline=True)
    reason = _text(raw.get("reason"), "入选理由", 1, 140, multiline=True)
    failure = _text(raw.get("failure"), "失效条件", 1, 140, multiline=True)
    return dict(source=source, model=model, goal=goal, reason=reason, failure=failure)


def validate_formula(tree, params):
    """Check Qlib input types after lab validation, before loading any price data."""
    comparisons = {"Gt", "Ge", "Lt", "Le", "Eq", "Ne"}
    minimum = {"Std": 2, "Var": 2, "Corr": 2, "Cov": 2, "Skew": 3, "Kurt": 4,
               "Slope": 2, "Rsquare": 2, "Resi": 2}

    def scalar(node):
        if node["kind"] == "param":
            return params[node["name"]]
        return node.get("value")

    def visit(node):
        if node["kind"] == "field":
            return "series"
        if node["kind"] != "call":
            return "scalar"
        op, args = node["op"], node["args"]
        kinds = [visit(arg) for arg in args]
        if all(k == "scalar" for k in kinds):
            raise ValueError(f"{op} 不能仅对常数运算，请直接填写计算后的数值")
        if op in ("Not", "And", "Or"):
            if any(k != "bool" for k in kinds):
                raise ValueError(f"{op} 的输入须为比较或逻辑条件")
            return "bool"
        if op == "If":
            if kinds[0] != "bool":
                raise ValueError("If 的首个输入须为比较或逻辑条件")
            return "bool" if kinds[1:] == ["bool", "bool"] else "series"
        if op in ("Corr", "Cov") and "scalar" in kinds[:2]:
            raise ValueError(f"{op} 需要两条行情序列")
        if op in minimum and scalar(args[-1]) < minimum[op]:
            raise ValueError(f"{op} 窗口至少为 {minimum[op]} 日")
        if op == "Div":
            divisor = args[1]
            if scalar(divisor) == 0 or (divisor.get("op") == "Sub" and divisor["args"][0] == divisor["args"][1]):
                raise ValueError("候选公式的除数不能恒为零")
        return "bool" if op in comparisons else "series"

    visit(tree)


def clean_spec(raw):
    spec = lab._clean_spec(raw, require_text=True)
    preview = lab.compile_factor(spec, calculate_warmup=False)
    validate_formula(spec["tree"], preview["params"])
    compiled = lab.compile_factor(spec)
    if "$" not in compiled["expression"] or compiled["warmup"] > 2500:
        raise ValueError("候选公式必须引用行情字段且预热窗口不超过 2500 日")
    return spec, compiled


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


def _fetch_row(db, candidate_id):
    if type(candidate_id) is not int or candidate_id < 1:
        raise ValueError("候选编号无效")
    row = db.execute("SELECT * FROM candidates WHERE id=?", (candidate_id,)).fetchone()
    if row is None:
        raise FileNotFoundError("候选因子不存在或已删除")
    return row


def _validate_item(item):
    if not isinstance(item, dict) or set(item) != {"spec", "idea"}:
        raise ValueError("请提供候选公式和研究假设")
    spec, compiled = clean_spec(item["spec"])
    idea = _clean_idea(item["idea"])
    return spec, compiled, idea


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


def create(body):
    if not isinstance(body, dict):
        raise ValueError("请求格式无效")
    batch_mode = "items" in body
    if batch_mode:
        if set(body) != {"items"}:
            raise ValueError("批量保存仅支持 items 字段")
        raw_items = body["items"]
        if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= MAX_BATCH:
            raise ValueError(f"每次最多保存 1 至 {MAX_BATCH} 个候选因子")
    else:
        raw_items = [body]
    prepared = [_validate_item(item) for item in raw_items]
    with guard():
        screens = _screen_rows()
        live_factors = _live_factors()
        live_by_expr = {f["expression"]: f for f in live_factors.values()}
        results_list = []
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            exprs = list({compiled["expression"] for _, compiled, _ in prepared})
            marks = ", ".join("?" for _ in exprs)
            by_expr = {
                row["expression"]: row
                for row in db.execute(f"SELECT * FROM candidates WHERE expression IN ({marks})", exprs).fetchall()
            }
            new_exprs = [expr for expr in exprs if expr not in by_expr]
            for expr in new_exprs:
                if expr in live_by_expr:
                    hit = live_by_expr[expr]
                    raise ValueError(f"公式已存在于因子实验：{hit['title']}（{hit['key']}）")
            archived = _archived_ids(screens)
            count = sum(not _retired(row, archived) for row in db.execute("SELECT id,note,factor_key FROM candidates"))
            if new_exprs and count + len(new_exprs) > MAX_CANDIDATES:
                raise ValueError(f"最多保存 {MAX_CANDIDATES} 个候选因子，请先清理")
            now = _now()
            for spec, compiled, idea in prepared:
                expr = compiled["expression"]
                if expr in by_expr:
                    results_list.append((by_expr[expr], True))
                    continue
                cid = insert_row(db, "candidates", dict(
                    key="pending",
                    title=spec["title"],
                    description=spec["description"],
                    direction=spec["direction"],
                    expression=expr,
                    formula=compiled["formula"],
                    warmup=compiled["warmup"],
                    spec=_json(spec),
                    source=idea["source"],
                    model=idea["model"],
                    goal=idea["goal"],
                    reason=idea["reason"],
                    failure=idea["failure"],
                    note="",
                    created=now,
                    updated=now,
                ))
                update_row(db, "candidates", {"key": f"candidate_{cid}"}, "id=?", (cid,))
                row = _fetch_row(db, cid)
                by_expr[expr] = row
                results_list.append((row, False))
        screen_index = _index_screens(screens)
        hydrated = [
            _hydrate(row, screens, live_factors, screen_index=screen_index) | {"duplicate": is_dup}
            for row, is_dup in results_list
        ]
        return {"items": hydrated} if batch_mode else hydrated[0]


def _record_bridge(row):
    spec = json.loads(row["spec"])
    return {
        "id": row["id"],
        "candidate_id": row["id"],
        "key": row["key"],
        "title": row["title"],
        "description": row["description"],
        "direction": row["direction"],
        "tree": spec["tree"],
        "parameters": spec["parameters"],
        "expression": row["expression"],
        "formula": row["formula"],
        "warmup": row["warmup"],
        "idea": _idea_dict(row),
    }


def find_candidate_record(key):
    """Return a CustomFactor-compatible dict for screening only; never in public catalog."""
    if not isinstance(key, str) or not DATABASE.is_file():
        return None
    if not KEY_PATTERN.fullmatch(key):
        return None
    with database() as db:
        row = db.execute("SELECT * FROM candidates WHERE key=?", (key,)).fetchone()
    return None if row is None else _record_bridge(row)


def find_by_factor_key(key):
    """Locate the originating candidate record when re-screening an unmodified admitted factor."""
    if not isinstance(key, str) or not key or not DATABASE.is_file():
        return None
    live = lab.find_factor(key)
    if live is None:
        return None
    with database() as db:
        row = db.execute("SELECT * FROM candidates WHERE factor_key=? ORDER BY id DESC LIMIT 1", (key,)).fetchone()
    if row is None or live["expression"] != row["expression"]:
        return None
    return _record_bridge(row)


def listing(status=None, query="", *, include_archived=False, include_runs=False):
    if status not in (None, "", "all", *STATUSES):
        raise ValueError("筛选状态无效")
    if not DATABASE.is_file():
        return []
    screens = _screen_rows()
    screen_index = _index_screens(screens)
    live_factors = _live_factors()
    with database() as db:
        rows = db.execute("SELECT * FROM candidates ORDER BY id DESC").fetchall()
    archived = set() if include_archived else _archived_ids(screens)
    items = [_hydrate(row, screens, live_factors, include_runs=include_runs, screen_index=screen_index)
             for row in rows if not _retired(row, archived)]
    if status and status != "all":
        items = [item for item in items if item["lifecycle"] == status]
    words = str(query or "").lower().split()
    if words:
        def haystack(item):
            return " ".join((
                item["title"], item["key"], item["formula"], item["expression"], item["description"],
                item["goal"], item["reason"], item["failure"], item["note"], item["model"], item["source"],
                item["factor_key"] or "",
            )).lower()
        items = [item for item in items if all(word in haystack(item) for word in words)]
    return items


def overview_listing(*, jobs_db=None):
    """Lightweight candidate projection for the research overview dashboard."""
    if not DATABASE.is_file():
        return []
    screens = _screen_rows(jobs_db=jobs_db)
    screen_index = _index_screens(screens)
    live_exprs = _live_expressions()
    with database() as db:
        rows = db.execute(
            "SELECT id, key, title, source, created, note, factor_key, expression, spec "
            "FROM candidates ORDER BY id DESC"
        ).fetchall()
    archived = _archived_ids(screens)
    out = []
    for row in rows:
        if _retired(row, archived):
            continue
        fkey = row["factor_key"]
        factor_exists = bool(fkey and live_exprs.get(fkey) == row["expression"])
        matched = _match_screen_items(row, screen_index, factor_exists=factor_exists)
        runs = [
            dict(
                job=screen["job"],
                label=screen["label"],
                job_status=screen["job_status"],
                status=item.get("status", "pending"),
                expression=item.get("expression"),
                params=item.get("params", {}),
            )
            for screen, item in matched
        ]
        lifecycle, _, _ = _lifecycle_for(row, factor_exists, runs)
        out.append(dict(
            id=row["id"],
            title=row["title"],
            source=row["source"],
            created=row["created"],
            lifecycle=lifecycle,
            screen_count=len(runs),
            job=runs[0]["job"] if runs else None,
        ))
    return out


def by_expression():
    """Read-only index for annotating existing candidates during AI generation."""
    if not DATABASE.is_file():
        return {}
    return {item["expression"]: item for item in listing(include_archived=True)}


def states_for_ids(ids):
    unique_ids = sorted({i for i in ids if type(i) is int and i > 0})
    if not unique_ids or not DATABASE.is_file():
        return {}
    screens = _screen_rows()
    screen_index = _index_screens(screens)
    live_factors = _live_factors()
    marks = ", ".join("?" for _ in unique_ids)
    with database() as db:
        rows = db.execute(f"SELECT * FROM candidates WHERE id IN ({marks})", unique_ids).fetchall()
    result = {}
    for row in rows:
        item = _hydrate(row, screens, live_factors, screen_index=screen_index)
        admitted = item["lifecycle"] == "admitted"
        result[item["id"]] = {
            "id": item["id"],
            "key": item["key"],
            "lifecycle": item["lifecycle"],
            "active_job": item["active_job"],
            "admitted": admitted,
            "factor_id": item["factor_id"] if admitted else None,
            "factor_key": item["factor_key"] if admitted else None,
        }
    return result


def detail(candidate_id):
    if not DATABASE.is_file():
        if type(candidate_id) is not int or candidate_id < 1:
            raise ValueError("候选编号无效")
        raise FileNotFoundError("候选因子不存在或已删除")
    screens = _screen_rows()
    live_factors = _live_factors()
    with database() as db:
        row = _fetch_row(db, candidate_id)
    return _hydrate(row, screens, live_factors, include_runs=True)


def update(candidate_id, body):
    if not isinstance(body, dict) or not body or set(body) - {"title", "note"}:
        raise ValueError("只能修改名称和备注")
    changes = {}
    if "title" in body:
        changes["title"] = _text(body["title"], "因子名称", 1, 64)
    if "note" in body:
        changes["note"] = _text(body["note"], "备注", 0, 1000, multiline=True)
    with guard():
        if not DATABASE.is_file():
            raise FileNotFoundError("候选因子不存在或已删除")
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            row = _fetch_row(db, candidate_id)
            if "title" in changes:
                spec = json.loads(row["spec"])
                spec["title"] = changes["title"]
                changes["spec"] = _json(spec)
            changes["updated"] = _now()
            update_row(db, "candidates", changes, "id=?", (candidate_id,))
        return detail(candidate_id)


def delete(candidate_id):
    with guard():
        if not DATABASE.is_file():
            raise FileNotFoundError("候选因子不存在或已删除")
        cand = detail(candidate_id)
        if cand["active_job"]:
            raise jobs.Busy("该候选正在排队或筛选中，请等待任务结束后再删除")
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            _fetch_row(db, candidate_id)
            db.execute("DELETE FROM candidates WHERE id=?", (candidate_id,))
        return {"ok": True}


def admit(candidate_id, body):
    if not isinstance(body, dict) or set(body) - {"title", "description", "note", "force", "screen_job"}:
        raise ValueError("入库参数无效")
    job = body.get("screen_job")
    if "screen_job" in body and (not isinstance(job, str) or not job):
        raise ValueError("请选择有效的筛选记录")
    force = body.get("force", False)
    if type(force) is not bool:
        raise ValueError("force 必须为布尔值")
    title = _text(body["title"], "因子名称", 1, 64) if "title" in body else None
    description = _text(body["description"], "因子说明", 0, 300, multiline=True) if "description" in body else None
    note = _text(body["note"], "备注", 0, 1000, multiline=True) if "note" in body else None
    with guard():
        cand = detail(candidate_id)
        if cand["lifecycle"] == "admitted":
            raise jobs.Busy(f"该候选已入库为 {cand['factor_key']}")
        if cand["active_job"]:
            raise jobs.Busy("该候选正在排队或筛选中，请等待任务结束后再入库")
        variant = next((v for v in cand["passed_variants"] if job is None or v["job"] == job), None)
        if job is not None and not variant:
            raise ValueError("该筛选记录未通过或与当前候选不匹配，请重新选择")
        if not variant and not force:
            raise ValueError("该候选尚未通过自动筛选，请先完成筛选或在确认框中勾选人工破格入库")
        spec = dict(cand["spec"])
        if variant:
            spec["parameters"] = {k: dict(field, default=variant["params"][k])
                                  for k, field in spec["parameters"].items()}
        if title is not None:
            spec["title"] = title
        if description is not None:
            spec["description"] = description
        spec, compiled = clean_spec(spec)
        expr = compiled["expression"]
        if variant and expr != variant["expression"]:
            raise ValueError("入库公式与筛选通过的公式不一致")
        for factor in _live_factors().values():
            if factor["expression"] == expr:
                raise ValueError(f"因子实验中已有相同公式：{factor['title']}（{factor['key']}）")
        with database() as db:
            conflict = db.execute("SELECT key FROM candidates WHERE expression=? AND id<>?",
                                  (expr, candidate_id)).fetchone()
        if conflict:
            raise ValueError(f"所选参数对应的公式已有候选 {conflict['key']}，请从该候选入库")
        new_note = cand["note"] if note is None else note
        saved = lab.create_factor(spec)
        try:
            now = _now()
            with database() as db:
                db.execute("BEGIN IMMEDIATE")
                _fetch_row(db, candidate_id)
                update_row(db, "candidates", {
                    "title": spec["title"],
                    "description": spec["description"],
                    "spec": _json(spec),
                    "expression": expr,
                    "formula": compiled["formula"],
                    "warmup": compiled["warmup"],
                    "note": new_note,
                    "factor_id": saved["id"],
                    "factor_key": saved["key"],
                    "admitted_at": now,
                    "updated": now,
                }, "id=?", (candidate_id,))
        except BaseException:
            lab.delete_factor(saved["id"])
            raise
        return detail(candidate_id)
