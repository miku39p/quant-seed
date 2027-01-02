"""Compact projections for the research dashboard. Review state lives in the source records."""

import json
import time
from collections import Counter

from .. import paper
from ..storage import sqlite_database
from . import candidates, jobs


def _tracking():
    if not paper.DATABASE.is_file():
        return [], []
    # Reading the dashboard must not initialize or upgrade a legacy paper database.
    with sqlite_database(paper.DATABASE) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitors'").fetchone():
            return [], []
        alerts = [dict(r, kind="alert") for r in db.execute("""
            SELECT x.id,x.account_id,a.name AS title,x.day,x.start,x.metric,x.value,x.threshold,
                   x.day<=a.opened_on AS replay
            FROM alerts x JOIN accounts a ON a.id=x.account_id
            WHERE x.reviewed IS NULL ORDER BY x.day DESC,x.id DESC""")]
        pending = Counter(a["account_id"] for a in alerts)
        accounts = []
        for row in db.execute("""
            SELECT a.id,a.name AS title,a.auto,a.start,a.error,m.error AS comparison_error,
                   m.candidate_id,m.job,json_extract(m.rules,'$.window') AS window,
                   s.day,s.equity/a.initial-1 AS net_return,s.seq,a.opened_on,
                   o.days,o.excess,o.drawdown
            FROM monitors m JOIN accounts a ON a.id=m.account_id
            JOIN sessions s ON s.account_id=a.id AND s.day=(
                SELECT max(day) FROM sessions WHERE account_id=a.id)
            LEFT JOIN observations o ON o.account_id=a.id AND o.day=s.day
            ORDER BY s.day DESC,a.id DESC"""):
            account = dict(row, pending=pending[row["id"]])
            account["replay"] = int(paper.is_replay(account["day"], account.pop("seq"), account.pop("opened_on")))
            accounts.append(account)
    return accounts, alerts


def _research(jobs_db=None):
    if jobs_db is None and not (jobs.STATE / "jobs.db").is_file():
        return [], []

    def load(db):
        schema = jobs.schema_names(db)
        if "jobs" not in schema:
            return [], []
        reports = []
        if {"daily_runs", "daily_history"} <= schema:
            reports = [dict(row, kind="daily") for row in db.execute(f"""
                SELECT job,snapshot,{jobs.STUDY_DATES},status,created,error,
                       coalesce(json_extract(payload,'$.suggestions.topic'),
                                json_extract(payload,'$.daily.prompt'),label) AS title
                FROM daily_history JOIN jobs ON job=id
                WHERE json_valid(payload) AND reviewed IS NULL AND archived=0 AND status IN ('success','failed','cancelled')
                ORDER BY sequence DESC""")]
        if "combinations" not in schema:
            return [], reports
        combinations = []
        # Skip the full ranking, curves, strategy definitions and account settings.
        for row in db.execute("""
            SELECT job,label AS title,created,status,stage,progress,done,error,
                   json_extract(payload,'$.combination.snapshot') AS snapshot,
                   json_extract(payload,'$.combination.members') AS members,
                   json_extract(result,'$.ranking[0].ids') AS winners,
                   json_extract(result,'$.validation.passed') AS passed,
                   json_extract(result,'$.validation.metrics.net_return') AS net_return,
                   json_extract(result,'$.validation.metrics.max_drawdown') AS drawdown
            FROM combinations JOIN jobs ON job=id
            WHERE json_valid(payload) AND (result IS NULL OR json_valid(result)) ORDER BY jobs.rowid DESC"""):
            item = dict(row)
            try:
                names = {m["id"]: m["title"] for m in json.loads(item.pop("members"))}
                ids = json.loads(item.pop("winners") or "[]")
                item["winners"] = [names[i] for i in ids]
            except (KeyError, TypeError, ValueError, RecursionError):
                continue
            item["pool_size"] = len(names)
            done, passed = item.pop("done"), item.pop("passed")
            if item["status"] == "success" and done:
                item["status"] = "empty" if not ids else "passed" if passed else "rejected"
            combinations.append(item)
        return combinations, reports

    if jobs_db is not None:
        return load(jobs_db)
    with jobs.database() as db:
        db.execute("BEGIN")
        return load(db)


def overview():
    accounts, alerts = _tracking()
    if (jobs.STATE / "jobs.db").is_file():
        with jobs.database() as db:
            db.execute("BEGIN")
            combinations, reports = _research(db)
            pool = candidates.overview_listing(jobs_db=db)
    else:
        combinations, reports = [], []
        pool = candidates.overview_listing()
    return dict(created=int(time.time()), reviews=alerts + reports, candidates=pool,
                combinations=combinations, accounts=accounts)
