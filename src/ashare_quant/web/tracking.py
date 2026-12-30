"""Manually promote one admitted, screened strategy into a frozen paper account."""

from uuid import uuid4

from .. import monitoring, paper, signal_tracks
from ..cleanup import archive_lock
from ..data import manager
from ..quality import calendar
from ..research import lab
from ..runtime import Busy, engine_lock
from ..storage import dump_json
from . import candidates


def _resolve(candidate_id, job, factor_key):
    candidate = candidates.detail(candidate_id)
    if not candidate["factor_exists"] or factor_key != candidate["factor_key"]:
        raise ValueError("请先确认入库并刷新候选版本")
    run = next((r for r in candidate["runs"] if r["job"] == job), None)
    if (not run or run["job_status"] != "success" or run["status"] != "passed"
            or run["expression"] != candidate["expression"] or not run["template"] or not run["windows"]):
        raise ValueError("请选择与入库公式一致且已通过的筛选方案")
    record = lab.get_factor(candidate["factor_id"])
    if record["key"] != factor_key or record["expression"] != run["expression"]:
        raise ValueError("因子定义已变化，请重新确认")
    template = run["template"]
    params = {k: field["default"] for k, field in record["parameters"].items()}
    strategy = dict(name=factor_key, params=params, weight=1, count=template["count"])
    spec = dict(template["case"], strategies=[strategy], trading=template["trading"],
                cash=template["cash"], definitions={factor_key: record},
                source=dict(job=job, candidate_id=candidate_id, label=run["label"], snapshot=run["snapshot"],
                            run=run["run"], holdout=run["holdout"], end=run["windows"][-1]["actual_end"]))
    return candidate["title"], spec, template["benchmark"]


def activate(candidate_id, body, active):
    return _activate(candidate_id, body, active)


def activate_combination(job, body, active):
    # Candidate IDs start at one. Combination monitors are identified by their job.
    return _activate(0, body, active, combo_job=job)


def _activate(candidate_id, body, active, *, combo_job=None):
    fields = {"confirm", "start", "name", "auto", "rules", "snapshot"}
    if combo_job is None:
        fields.update(("screen_job", "factor_key"))
    if not isinstance(body, dict) or set(body) != fields or body["confirm"] is not True:
        raise ValueError("请人工确认跟踪方案和预警设置")
    if type(body["auto"]) is not bool:
        raise ValueError("请确认自动推进设置")
    rules = monitoring.validate(body["rules"])
    name = paper._name(body["name"])
    job = body["screen_job"] if combo_job is None else combo_job
    case_key = "candidate" if combo_job is None else "combination"
    start = body["start"]
    with manager.lock("snapshot.lock", shared=True, wait=True), engine_lock(), candidates.guard():
        data = active(dict(body))
        if combo_job is None:
            title, spec, benchmark = _resolve(candidate_id, job, body["factor_key"])
        else:
            from .combinations import promotion
            title, spec, benchmark = promotion(job)
        if start not in calendar(data) or start < spec["source"]["end"]:
            raise ValueError("开始日须为已有交易日，且不早于最后一个筛选区间的结束日")
        signal = signal_tracks._generate(data, spec, case_key, start)
        # Initialize the signal schema before attaching. Both files use SQLite's
        # rollback journal so the account and its first signal commit together.
        with archive_lock(), signal_tracks.database(), paper.database() as db:
            db.execute("ATTACH DATABASE ? AS signals", (str(signal_tracks.DATABASE),))
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM monitors WHERE candidate_id=? AND job=? AND start=?",
                          (candidate_id, job, start)).fetchone():
                raise Busy("此方案已从该日期开始跟踪，请查看模拟盘")
            label = name if name.startswith(title) else f"{title} · {name}"
            track_id = db.execute("""INSERT INTO signals.tracks(run_id,case_key,name,spec,start)
                                     VALUES (?,?,?,?,?)""",
                                  ("tracking-" + uuid4().hex, case_key, label, dump_json(spec, sort_keys=False), start)).lastrowid
            signal_tracks._save(db, track_id, signal, attached=True)
            track = dict(id=track_id, name=label, start=start, spec=spec, case_key=case_key)
            key = paper._open(db, data, track, name, spec["cash"], start, benchmark, body["auto"],
                              initial_signal=signal)
            db.execute("""INSERT INTO monitors(account_id,track_id,candidate_id,job,start,rules)
                          VALUES (?,?,?,?,?,?)""", (key, track_id, candidate_id, job, start, dump_json(rules, sort_keys=False)))
    if body["auto"]:
        from .paper import notify
        notify()
    return dict(id=key, track_id=track_id)
