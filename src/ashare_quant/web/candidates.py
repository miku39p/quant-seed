"""Persistent research candidate store, traceability, duplicate lookup and manual admission."""

import json
import re
from contextlib import contextmanager
from pathlib import Path

from ..research import lab
from ..storage import create_schema, migrate, insert_row, sqlite_database, update_row
from . import jobs
from .candidates_lifecycle import (
    _archived_ids,
    _hydrate,
    _idea_dict,
    _index_screens,
    _lifecycle_for,
    _live_expressions,
    _live_factors,
    _match_runs as _match_runs,
    _match_screen_items,
    _passed_variants as _passed_variants,
    _retired,
    _run_entry as _run_entry,
    _screen_rows,
)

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
