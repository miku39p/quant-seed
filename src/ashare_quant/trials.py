"""Small research journal, independent of disposable account and report files."""

import json
from hashlib import sha256
from pathlib import Path

from .batch import METRICS
from .config import TRADING_DEFAULTS
from .storage import sqlite_database

DATABASE = Path("state/trials.db")


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, default=str)


def database():
    return sqlite_database(DATABASE)


def initialize():
    with database() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS trials(
                run TEXT, variant TEXT, period INTEGER, study TEXT, family TEXT,
                start TEXT, end TEXT, role TEXT, setting TEXT, parameters TEXT, context TEXT,
                status TEXT, result TEXT, error TEXT,
                PRIMARY KEY(run,variant,period));
            CREATE INDEX IF NOT EXISTS trial_family ON trials(family,start,end);
            CREATE INDEX IF NOT EXISTS trial_pending ON trials(run) WHERE status IN ('pending','running');
            CREATE TABLE IF NOT EXISTS validation(
                run TEXT PRIMARY KEY, variant TEXT, reason TEXT, first_view TEXT DEFAULT CURRENT_TIMESTAMP,
                last_view TEXT DEFAULT CURRENT_TIMESTAMP, views INTEGER DEFAULT 1);
        """)


def family(case):
    return " + ".join(sorted(s["name"] for s in case["strategies"]))


def register(config, name, cases):
    """Register the full plan first so pending attempts survive interruption."""
    from .research.lab import display_signal

    initialize()
    batch = config.get("batch", {})
    research = batch or config.get("analysis", {})
    windows = config.get("periods") or [config]
    meta = {k: config.get(k) for k in ("snapshot", "source_sha256", "project_commit", "quant_seed",
                                       "ruleset", "benchmark", "cash", "qlib_commit")}
    meta.update(name=name, source=research.get("source"))
    fees = {k: config[k] for k in TRADING_DEFAULTS}
    formulas = {}
    for case in cases.values():
        for signal in case.signals:
            if signal.name not in formulas:
                model = display_signal(signal.name, signal.model.parameters)
                formulas[signal.name] = dict(title=model["title"], formula=model.get("formula", ""))
    rows = []

    def add(key, n, raw, role, change):
        w = windows[n - 1]
        signals = {s["name"]: formulas[s["name"]] for s in raw["strategies"]}
        label = " + ".join(s["title"] for s in signals.values())
        context = dict(meta, formulas=signals, scenario=change.get("label"), trading=fees | change.get("costs", {}),
                       requested_start=w["start"], requested_end=w["end"])
        params = _dump(raw)
        rules = {k: raw.get(k, {}).get("config") for k in ("signal_risk", "account_risk")}
        values = [raw["portfolio"], raw["strategies"], rules, context["trading"],
                  {k: v["formula"] for k, v in signals.items()}]
        setting = sha256(_dump(values).encode()).hexdigest()
        rows.append((config["run_id"], key, n, research.get("study") or label, family(raw),
                     change.get("start", w["actual_start"]), w["actual_end"], role, setting, params, _dump(context)))

    for key, raw in config["cases"].items():
        for n in range(1, len(windows) + 1):
            reserved = batch.get("holdout") and n == len(windows)
            role = "period" if len(windows) > 1 else "backtest"
            if batch:
                role = "control" if key == batch.get("control") else "ranking"
                if reserved:
                    role = "validation"
            add(key, n, raw, role, {})
    for i, change in enumerate(batch.get("plan", [])):
        raw = config["cases"][batch["baseline"]]
        if "universe" in change:
            raw = dict(raw, portfolio=dict(raw["portfolio"], universe=change["universe"]))
        add(f"stress-{i}", change["period"], raw, "stress", change)
    with database() as db:
        db.executemany("""INSERT INTO trials
            (run,variant,period,study,family,start,end,role,setting,parameters,context,status)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,'pending')""", rows)


def record(run, key, n, part, metrics=None):
    result = None
    if metrics:
        result = _dump({k: metrics.get(k) for k in (*METRICS, "top_profit", "profit_share", "trading_days")})
    with database() as db:
        db.execute("""UPDATE trials SET status=?, result=?, error=?
                      WHERE run=? AND variant=? AND period=?""",
                   (part["status"], result, part.get("error"), run, key, n))


def interrupt(run, reason):
    if DATABASE.is_file():
        with database() as db:
            db.execute("""UPDATE trials SET status='interrupted',error=?
                          WHERE run=? AND status IN ('pending','running')""", (reason, run))


def unfinished():
    if not DATABASE.is_file():
        return []
    with database() as db:
        return [r[0] for r in db.execute("SELECT DISTINCT run FROM trials WHERE status IN ('pending','running')")]


def validation(run, key=None, reason=None):
    """First reveal binds the report to one selection. Reopening it leaves an audit trace."""
    initialize()
    with database() as db:
        if key is not None:
            if not isinstance(reason, str) or not reason.strip() or len(reason) > 200:
                raise ValueError("请填写选定依据，最多 200 字")
            db.execute("""INSERT INTO validation(run,variant,reason) VALUES (?,?,?)
                          ON CONFLICT(run) DO UPDATE SET views=views+1,last_view=CURRENT_TIMESTAMP
                          WHERE variant=excluded.variant""", (run, key, reason.strip()))
        row = db.execute("SELECT * FROM validation WHERE run=?", (run,)).fetchone()
        if key is not None and row["variant"] != key:
            raise ValueError("该报告已锁定其他组合，不能更换验证参数")
        return dict(row) if row else None


def other_uses(run, case, window):
    if not DATABASE.is_file():
        return set()
    with database() as db:
        rows = db.execute("""SELECT DISTINCT t.run FROM trials t LEFT JOIN validation v
            ON t.run=v.run AND t.variant=v.variant
            WHERE t.run!=? AND family=? AND t.start<=? AND t.end>=?
              AND t.status='success' AND (role!='validation' OR v.run IS NOT NULL)""",
                          (run, family(case), window["actual_end"], window["actual_start"]))
        return {row[0] for row in rows}


def listing(query="", page=1, run=None, study=None):
    initialize()
    if not 1 <= page <= 1000000:
        raise ValueError("页码无效")
    where, args = "WHERE 1", []
    if query:
        where += " AND (instr(study,?) OR instr(family,?) OR instr(t.run,?))"
        args.extend([query] * 3)
    if run:
        where += " AND t.run=?"
        args.append(run)
    with database() as db:
        db.execute("BEGIN")
        groups = db.execute(f"""SELECT study, count(*) AS total, count(DISTINCT setting) AS variants,
                sum(status='failed') AS failed, sum(status='interrupted') AS interrupted
                FROM trials t {where} GROUP BY study ORDER BY max(rowid) DESC LIMIT 100""", args).fetchall()
        if study:
            where += " AND study=?"
            args.append(study)
        count, distinct, repeats, studies = db.execute(f"""
            WITH attempts AS (
                SELECT setting,study,start,end,json_extract(context,'$.snapshot') AS snapshot,
                       json_extract(context,'$.cash') AS cash,json_extract(context,'$.benchmark') AS benchmark,
                       json_extract(context,'$.source_sha256') AS code
                FROM trials t {where})
            SELECT count(*), count(DISTINCT setting), count(*) - (SELECT count(*) FROM
                (SELECT 1 FROM attempts GROUP BY setting,start,end,snapshot,cash,benchmark,code)),
                count(DISTINCT study) FROM attempts""", args).fetchone()
        rows = db.execute(f"""SELECT t.*, v.variant AS chosen, v.reason,v.views,v.first_view,v.last_view
            FROM trials t LEFT JOIN validation v ON t.run=v.run {where}
            ORDER BY t.rowid DESC LIMIT 25 OFFSET ?""", [*args, (page - 1) * 25])
        items = []
        for row in rows:
            item = dict(row)
            del item["setting"]
            if item["role"] == "validation" and item["variant"] != item["chosen"]:
                item["result"] = None
            for field in ("result", "context", "parameters"):
                if item[field]:
                    item[field] = json.loads(item[field])
            items.append(item)
    return dict(total=count, distinct=distinct, repeats=repeats, studies=studies,
                groups=[dict(row) for row in groups], page=page, items=items)
