"""Schedule one study per Shanghai trading day using the latest published quotes."""

import json
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from ..data import manager, snapshot
from . import ai_config, jobs, research_memory, results

STAGES = ("单因子检验", "相关性去重", "分段回测", "稳健性检查", "样本外验证")
ACTIVE = ("queued", "running", "cancelling")
MARKET_TZ = ZoneInfo("Asia/Shanghai")


def _local_time():
    return manager.clock().astimezone(MARKET_TZ)


def _scheduled_day():
    now = _local_time()
    if now.weekday() < 5 and (now.hour, now.minute) >= (23, 30):
        return now.date().isoformat()


def _trading_day(data, today, target):
    from ..quality import calendar

    days = calendar(data)
    if days[-1] != target or target > today:
        return False
    if target == today:
        return True
    # A stale snapshot can still confirm today's session. Never guess holidays.
    path = data / "calendars/day_future.txt"
    if not path.is_file() or path.is_symlink():
        return False
    future = path.read_text().split()
    return (future[:len(days)] == days and future == sorted(set(future))
            and all(map(snapshot.dated, future[len(days):])) and today in future)


def periods(plan, data):
    from ..quality import calendar

    days = calendar(data)
    holdout = plan["holdout_days"]
    length = plan["train_days"] + holdout
    if len(days) < length:
        raise ValueError(f"行情仅有 {len(days)} 个交易日，研究计划需要 {length} 个交易日")
    ranges = [dict(start=days[-length], end=days[-1 - holdout])]
    if holdout:
        ranges.append(dict(start=days[-holdout], end=days[-1]))
    return ranges


def _configure(body, data, pinned):
    from . import factor_ai, screening

    mode = body.get("mode", "custom")
    if mode not in ("custom", "auto"):
        raise ValueError("请选择研究模式")
    required = {"action", "enabled", "count", "train_days", "holdout_days", "rules", "snapshot", "provider"}
    if mode == "auto":
        required.update(("mode", "memory_days"))
    else:
        required.update(("source", "prompt"))
        if "mode" in body:
            required.add("mode")
    if set(body) != required:
        raise ValueError("请完整填写每日研究计划")
    if type(body["enabled"]) is not bool:
        raise ValueError("请确认是否自动运行")
    if pinned and body["enabled"]:
        raise ValueError("固定行情模式只支持手动研究")
    if type(body["count"]) is not int or not 1 <= body["count"] <= 5:
        raise ValueError("请选择 1 至 5 个候选")
    train, holdout = body["train_days"], body["holdout_days"]
    if type(train) is not int or type(holdout) is not int or holdout < 0:
        raise ValueError("请填写有效的交易日数")
    rules = screening._rules(body["rules"], 1 + bool(holdout))
    if rules["holdout"] != bool(holdout) or train <= rules["horizon"] + 1 or holdout == 1:
        raise ValueError("样本内须至少比持有期多两天，样本外须为零或至少两天")
    provider = ai_config.status()
    if provider["mode"] == "unconfigured" or provider != body["provider"]:
        raise ValueError("请先配置 AI 或刷新页面确认当前模型")
    plan = dict(provider=provider, count=body["count"], train_days=train, holdout_days=holdout, rules=rules)
    if mode == "auto":
        if type(body["memory_days"]) is not int or body["memory_days"] not in research_memory.WINDOWS:
            raise ValueError("历史记忆窗口须为 7、30 或 90 天")
        plan.update(mode="auto", source=screening.STANDARD_SOURCE, memory_days=body["memory_days"],
                    prompt="依据历史研究和市场状态，自主选择沪深300日线研究方向。")
    else:
        try:
            prompt = factor_ai._text(body["prompt"], 500, multiline=True)
        except ValueError:
            raise ValueError("请填写 1 至 500 字的研究方向") from None
        plan.update(source=body["source"], prompt=prompt)
    plan["base"] = screening.resolve_source(plan["source"])
    periods(plan, data)
    # Renaming an archive must not turn the same study into a second paid request.
    plan["fingerprint"] = jobs.screen_request_hash({k: v for k, v in plan.items() if k != "base"})
    version = data.resolve().name
    with jobs.database() as db:
        db.execute("""INSERT INTO daily_plan VALUES(1,?,?,?)
                      ON CONFLICT(id) DO UPDATE SET config=excluded.config, enabled=excluded.enabled,
                      baseline=CASE WHEN daily_plan.enabled AND daily_plan.config=excluded.config
                                    THEN daily_plan.baseline ELSE excluded.baseline END""",
                   (json.dumps(plan, sort_keys=True, allow_nan=False), version, body["enabled"]))
    return dict(ok=True)


def _existing_study(db, day):
    row = db.execute(f"""SELECT job FROM daily_runs JOIN jobs ON id=job
                         WHERE {jobs.RESEARCH_DAY}=? ORDER BY daily_runs.rowid DESC LIMIT 1""",
                     (day,)).fetchone()
    if row:
        return dict(id=row["job"], reused=True)


def _submit(data, limit, *, scheduled_day=None, retry=None, expected=None):
    automatic = scheduled_day is not None
    version = data.resolve().name
    with jobs.database() as db:
        db.execute("BEGIN IMMEDIATE")
        config = db.execute("SELECT * FROM daily_plan").fetchone()
        if automatic:
            if not config or not config["enabled"] or scheduled_day != _scheduled_day():
                return
            # A new plan, a newer snapshot or a restart must not trigger another paid call.
            existing = _existing_study(db, scheduled_day)
            if existing:
                return existing
        if not config:
            raise ValueError("请先保存每日研究计划")
        plan = json.loads(config["config"])
        fingerprint = plan["fingerprint"]
        if not automatic and expected != fingerprint:
            raise ValueError("研究计划已变更，请刷新后确认")
        prior = db.execute(f"""SELECT job,attempt,status,payload,{jobs.RESEARCH_DAY} AS research_day
                              FROM daily_runs JOIN jobs ON id=job
                              WHERE fingerprint=? AND snapshot=? ORDER BY attempt DESC LIMIT 1""",
                           (fingerprint, version)).fetchone()
        day = scheduled_day or _local_time().date().isoformat()
        # The database sequence is per snapshot. Only explicit retries belong to the same study.
        attempt = prior["attempt"] + 1 if prior else 1
        payload = dict(daily=plan, data=str(data.resolve()), snapshot=version, study_attempt=1,
                       trigger="auto" if automatic else "manual")
        if retry is not None:
            if not prior or retry != prior["job"] or prior["status"] not in ("failed", "cancelled"):
                raise jobs.Busy("仅可重试当前计划和快照最近一次失败或取消的研究")
            day = prior["research_day"]
            saved = json.loads(prior["payload"])
            payload["study_attempt"] = saved.get("study_attempt", prior["attempt"]) + 1
            if "suggestions" in saved:
                payload["suggestions"] = saved["suggestions"]
        elif prior and not automatic:
            return dict(id=prior["job"], reused=True)
        end = periods(plan, data)[-1]["end"]
        payload.update(research_day=day, market_end=end, name=f"每日研究 · {day}（行情截至 {end}）")
        key = jobs.enqueue(db, payload, limit)
        db.execute("INSERT INTO daily_runs(job,fingerprint,snapshot,attempt) VALUES(?,?,?,?)",
                   (key, fingerprint, version, attempt))
    return dict(id=key, reused=False)


def tick(limit):
    """Poll until Shanghai midnight. Never enumerate or replay missed sessions."""
    today = _scheduled_day()
    if not today:
        return
    with jobs.database() as db:
        if not db.execute("SELECT 1 FROM daily_plan WHERE enabled=1").fetchone():
            return
        # Avoid reopening calendars on every poll. Recheck under the enqueue transaction.
        existing = _existing_study(db, today)
        if existing:
            return existing
    with manager.backtest_submission():
        data = snapshot.current()
        pointer = manager.read(snapshot.ROOT / "current.json")
        if (pointer.get("version") != data.name or pointer != manager.read(data / "source.json")
                or not _trading_day(data, today, pointer.get("target"))):
            return
        return _submit(data, limit, scheduled_day=today)


def command(body, pinned, limit):
    if not isinstance(body, dict):
        raise ValueError("每日研究请求格式无效")
    action = body.get("action")
    if action == "pause" and set(body) == {"action"}:
        with jobs.database() as db:
            db.execute("UPDATE daily_plan SET enabled=0")
        return dict(ok=True)
    if action == "archive" and set(body) == {"action", "job", "archived"}:
        if not isinstance(body["job"], str) or type(body["archived"]) is not bool:
            raise ValueError("归档状态无效")
        with jobs.database() as db:
            updated = db.execute("UPDATE daily_runs SET archived=? WHERE job=? AND reviewed IS NOT NULL",
                                 (body["archived"], body["job"]))
            if not updated.rowcount:
                raise jobs.Busy("请先复核日报再归档")
        return dict(ok=True)
    if action == "review" and set(body) == {"action", "job", "reviewed"}:
        if not isinstance(body["job"], str) or type(body["reviewed"]) is not bool:
            raise ValueError("复核状态无效")
        stamp = int(time.time()) if body["reviewed"] else None
        with jobs.database() as db:
            updated = db.execute("""UPDATE daily_runs SET reviewed=?, archived=NULL WHERE job=? AND job IN
                                    (SELECT id FROM jobs WHERE status IN ('success','failed','cancelled'))""",
                                 (stamp, body["job"]))
            if not updated.rowcount:
                raise jobs.Busy("请等待研究结束后复核")
        return dict(ok=True)
    with manager.backtest_submission():
        data = pinned if pinned is not None else snapshot.current()
        if body.get("snapshot") != data.resolve().name:
            raise ValueError("行情已更新，请刷新后确认")
        if action == "save":
            return _configure(body, data, pinned is not None)
        if action == "run" and set(body) == {"action", "snapshot", "fingerprint"}:
            return _submit(data, limit, expected=body["fingerprint"])
        if (action == "retry" and set(body) == {"action", "job", "snapshot", "fingerprint"}
                and isinstance(body["job"], str)):
            return _submit(data, limit, expected=body["fingerprint"], retry=body["job"])
    raise ValueError("每日研究操作无效")


def prepare_job(key, payload, progress):
    from . import candidates, factor_ai, screening

    plan = payload["daily"]
    data = Path(payload["data"])
    ranges = periods(plan, data)
    if payload.get("market_end", ranges[-1]["end"]) != ranges[-1]["end"]:
        raise ValueError("行情截止日期已变更，请重新确认")
    if "suggestions" not in payload:
        research, exclude = None, set()
        if plan.get("mode") == "auto":
            progress(None, "汇总样本内历史和市场状态", 0)
            cutoff = ranges[0]["end"]
            memory, exclude = research_memory.summarize(plan, cutoff, payload.get("research_day", ranges[-1]["end"]))
            market = research_memory.market_state(data, cutoff, plan["base"]["template"]["benchmark"])
            research = dict(memory=memory, market=market, horizon=plan["rules"]["horizon"])
        # A queued study can wait for resources past Shanghai midnight.
        if payload.get("trigger") == "auto" and payload.get("research_day", ranges[-1]["end"]) != _scheduled_day():
            raise ValueError("已跳过自动研究，已超出当日运行时间。可手动重试。")
        progress(None, "AI 自主选题与生成候选" if research else "AI 生成候选", 0)
        suggestions = factor_ai.propose(dict(mode="generate", prompt=plan["prompt"], count=plan["count"]),
                                        expected=plan["provider"], research=research, exclude=exclude)
        if research:
            suggestions.update(research)
        payload["suggestions"] = suggestions
        # A retry can reuse the validated response even if candidate registration was interrupted.
        with jobs.database() as db:
            db.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps(payload, allow_nan=False), key))
    progress(None, "登记候选并准备筛选", 0)
    response = payload["suggestions"]
    demo = response["mode"] == "demo"
    origin = dict(source="demo" if demo else "ai", demo=demo, generated=True,
                  model=response["model"], goal=response.get("topic", plan["prompt"]))
    proposals = [dict(spec=item["spec"], idea=dict(origin, reason=item["reason"], failure=item["failure"]))
                 for item in response["items"]]
    with candidates.guard():
        saved = candidates.create(dict(items=proposals))["items"]
        items = [dict(key=row["key"], idea=proposal["idea"]) for row, proposal in zip(saved, proposals, strict=True)]
        body = dict(name=payload["name"], source=plan["source"], periods=ranges, items=items,
                    rules=plan["rules"], skip_duplicates=True)
        payload.update(screening.prepare(body, data, frozen_source=plan["base"]))
        with jobs.database() as db:
            db.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps(payload, allow_nan=False), key))
            db.execute("INSERT INTO screens(job) VALUES(?)", (key,))


def _report(row, states, data):
    from .relative import screen_prices

    report = dict(row)
    payload = json.loads(report.pop("payload"))
    plan = payload["daily"]
    suggestions = payload.get("suggestions", {})
    screen = payload.get("screen", {})
    entries = report.pop("result")
    if screen:
        screen_prices(data, screen, entries)
    stages = STAGES if plan["holdout_days"] else STAGES[:-1]
    attempts = dict.fromkeys(stages, 0)
    review = 0
    for item in entries:
        for stage in item.get("attempts", []):
            if stage in attempts:
                attempts[stage] += 1
        if report["status"] not in ACTIVE and item["status"] in ("running", "waiting", "pending"):
            item.update(status="interrupted", stage="已中断", reason="任务已取消或中断")
        state = states.get(item["candidate_id"])
        item["lifecycle"] = state["lifecycle"] if state else "deleted"
        if item.get("run"):
            item["removed"] = not (results.RUNS / item["run"] / "manifest.json").is_file()
        if item["status"] == "passed" and state and not state["admitted"] and not report["reviewed"]:
            review += 1
    return dict(report, prompt=suggestions.get("topic", plan["prompt"]), mode=plan.get("mode", "custom"),
                rationale=suggestions.get("rationale"), memory=suggestions.get("memory"), market=suggestions.get("market"),
                model=plan["provider"]["model"], demo=plan["provider"]["mode"] == "demo",
                trigger=payload["trigger"], requested=plan["count"], generated=len(suggestions.get("items", [])),
                skipped=suggestions.get("skipped", 0), screening=bool(screen), attempts=attempts,
                windows=screen.get("windows", []), items=entries, review=review,
                passed=sum(i["status"] == "passed" for i in entries),
                rejected=sum(i["status"] == "rejected" for i in entries),
                failed=sum(i["status"] == "failed" for i in entries))


def overview(pinned, page=1, view="current", query="", *, job=None):
    from . import candidates

    if not 1 <= page <= 100000:
        raise ValueError("页码无效")
    filters = {"current": "archived=0", "pending": "reviewed IS NULL",
               "reviewed": "reviewed IS NOT NULL AND archived=0", "archive": "archived=1"}
    if view not in filters or len(query) > 100:
        raise ValueError("日报筛选条件无效")
    with jobs.database() as db:
        config = db.execute("SELECT * FROM daily_plan").fetchone()
        plan = json.loads(config["config"]) if config else None
        data = pinned if pinned is not None else snapshot.current()
        version = data.resolve().name
        latest = db.execute("""SELECT job FROM daily_runs WHERE snapshot=? AND fingerprint=?
                               ORDER BY attempt DESC LIMIT 1""",
                            (version, plan["fingerprint"] if plan else "")).fetchone()
        counts = dict(db.execute("""SELECT count(*) AS total, coalesce(sum(archived),0) AS archived,
                                    count(*)-count(reviewed) AS pending FROM daily_history""").fetchone())
        condition = "job=:job" if job is not None else filters[view]
        rows = db.execute(f"""SELECT job,{jobs.STUDY_DATES},fingerprint,snapshot,reviewed,archived,created,status,stage,
                             progress,error,payload,result FROM daily_history JOIN jobs ON id=job
                             LEFT JOIN screens USING(job) WHERE {condition}
                             AND (:q='' OR instr(snapshot, :q) OR instr(research_day, :q) OR instr(market_end, :q)
                                  OR instr(json_extract(payload,'$.daily.prompt'), :q)
                                  OR instr(json_extract(payload,'$.suggestions.topic'), :q)
                                  OR EXISTS (SELECT 1 FROM json_each(result) WHERE instr(json_extract(value,'$.title'), :q)))
                             ORDER BY sequence DESC LIMIT 11 OFFSET :offset""",
                          dict(job=job, q=query, offset=(page - 1) * 10)).fetchall()
    reports = [dict(row) for row in rows[:10]]
    for report in reports:
        report["result"] = json.loads(report["result"] or "[]")
    ids = [item["candidate_id"] for report in reports for item in report["result"]]
    states = candidates.states_for_ids(ids) if ids else {}
    return dict(plan=plan, counts=counts, latest=latest["job"] if latest else None,
                enabled=bool(config and config["enabled"]), pinned=pinned is not None,
                snapshot=version, market=manager.schedule(pinned), more=len(rows) > 10,
                reports=[_report(row, states, data) for row in reports])
