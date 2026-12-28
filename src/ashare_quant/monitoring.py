"""Rolling paper-account observations and immutable alert evidence."""

import json
import math
from collections import defaultdict
from datetime import datetime, timezone

SCHEMA = """
    CREATE TABLE IF NOT EXISTS monitors (
        account_id INTEGER PRIMARY KEY REFERENCES accounts ON DELETE CASCADE,
        track_id INTEGER UNIQUE NOT NULL, candidate_id INTEGER NOT NULL, job TEXT NOT NULL,
        start TEXT NOT NULL, rules TEXT NOT NULL, error TEXT,
        UNIQUE(candidate_id, job, start));
    CREATE TABLE IF NOT EXISTS observations (
        account_id INTEGER NOT NULL REFERENCES monitors ON DELETE CASCADE,
        day TEXT NOT NULL, start TEXT NOT NULL, days INTEGER NOT NULL,
        excess REAL NOT NULL, drawdown REAL NOT NULL, snapshot TEXT NOT NULL,
        execution REAL, fees REAL, gap REAL, comparison_snapshot TEXT,
        PRIMARY KEY(account_id, day));
    CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id INTEGER NOT NULL REFERENCES monitors ON DELETE CASCADE,
        day TEXT NOT NULL, start TEXT NOT NULL, metric TEXT NOT NULL,
        value REAL NOT NULL, threshold REAL NOT NULL, snapshot TEXT NOT NULL,
        conclusion TEXT, reviewed TEXT,
        UNIQUE(account_id, day, metric));
"""

PERFORMANCE = ("excess", "drawdown")
EXECUTION = ("execution", "fees")


def validate(rules):
    if not isinstance(rules, dict) or set(rules) != {"window", *PERFORMANCE, *EXECUTION}:
        raise ValueError("请填写观察期和四项预警阈值")
    if type(rules["window"]) is not int or not 1 <= rules["window"] <= 252:
        raise ValueError("观察期应为 1 至 252 个交易日")
    for metric in PERFORMANCE + EXECUTION:
        value = rules[metric]
        if type(value) not in (float, int) or not 0 < value <= (1 if metric in PERFORMANCE else 1e12):
            raise ValueError("跑输幅度和回撤须在 0 至 100% 之间，成交和费用偏差须为正数")
    return rules


def locked(db, key):
    return db.execute("SELECT 1 FROM monitors WHERE account_id=?", (key,)).fetchone() is not None


def _alerts(db, key, rules, start, day, snapshot, **values):
    for metric, value in values.items():
        threshold = rules[metric] * (-1 if metric in PERFORMANCE else 1)
        distance = -value if metric in PERFORMANCE else value
        if distance >= rules[metric] or math.isclose(distance, rules[metric], rel_tol=1e-12):
            db.execute("""INSERT INTO alerts(account_id,start,day,metric,value,threshold,snapshot)
                          VALUES (?,?,?,?,?,?,?) ON CONFLICT(account_id,day,metric) DO NOTHING""",
                       (key, start, day, metric, value, threshold, snapshot))


def observe(db, key, rules):
    """Called inside the settlement transaction. N returns require N+1 close prices."""
    rows = db.execute("""SELECT day,equity,benchmark_nav,snapshot FROM sessions
                         WHERE account_id=? ORDER BY day DESC LIMIT ?""",
                      (key, rules["window"] + 1)).fetchall()[::-1]
    base, last = rows[0], rows[-1]
    excess = last["equity"] / base["equity"] - last["benchmark_nav"] / base["benchmark_nav"]
    peak, drawdown = base["equity"], 0
    for row in rows:
        peak = max(peak, row["equity"])
        drawdown = min(drawdown, row["equity"] / peak - 1)
    db.execute("""INSERT INTO observations(account_id,day,start,days,excess,drawdown,snapshot)
                  VALUES (?,?,?,?,?,?,?)""", (key, last["day"], base["day"], len(rows) - 1,
                                              excess, drawdown, last["snapshot"]))
    if len(rows) > rules["window"]:
        _alerts(db, key, rules, base["day"], last["day"], last["snapshot"],
                excess=excess, drawdown=drawdown)


def fills(orders):
    """Compare gross traded value by instrument and side, without netting buys against sells."""
    totals = defaultdict(float)
    for order in orders:
        totals[order["instrument"], order["side"]] += order["value"]
    return totals


def reconcile(db, key, result):
    """Backfill every settled window in one replay, including days skipped by a fast-forward."""
    monitor = db.execute("SELECT * FROM monitors WHERE account_id=?", (key,)).fetchone()
    if not monitor:
        return
    rules = json.loads(monitor["rules"])
    window = rules["window"]
    points = result["points"]
    rows = db.execute("SELECT day,start FROM observations WHERE account_id=? ORDER BY day", (key,)).fetchall()
    if [row["day"] for row in rows] != [p["day"] for p in points]:
        raise ValueError("模拟盘已推进，请重新核对")
    # Accumulate cents so a long replay is linear and exactly reversible.
    execution_cents = fee_cents = 0
    for i, row in enumerate(rows):
        execution_cents += round(points[i]["execution_gap"] * 100)
        fee_cents += round(abs(points[i]["fee_gap"]) * 100)
        if i >= window:
            execution_cents -= round(points[i-window]["execution_gap"] * 100)
            fee_cents -= round(abs(points[i-window]["fee_gap"]) * 100)
        execution, fees = execution_cents / 100, fee_cents / 100
        db.execute("""UPDATE observations SET execution=?,fees=?,gap=?,comparison_snapshot=?
                      WHERE account_id=? AND day=?""",
                   (execution, fees, points[i]["gap"], result["snapshot"], key, row["day"]))
        if i + 1 >= window:
            _alerts(db, key, rules, row["start"], row["day"], result["snapshot"],
                    execution=execution, fees=fees)
    db.execute("UPDATE monitors SET error=NULL WHERE account_id=?", (key,))


def report(db, key, *, full=False):
    monitor = db.execute("SELECT * FROM monitors WHERE account_id=?", (key,)).fetchone()
    if not monitor:
        return None
    result = dict(monitor, rules=json.loads(monitor["rules"]))
    result["pending"] = db.execute("SELECT count(*) FROM alerts WHERE account_id=? AND reviewed IS NULL",
                                   (key,)).fetchone()[0]
    if full:
        result["observations"] = [dict(r) for r in db.execute(
            "SELECT * FROM observations WHERE account_id=? ORDER BY day DESC", (key,))]
        result["alerts"] = [dict(r, category="performance" if r["metric"] in PERFORMANCE else "execution")
                            for r in db.execute("SELECT * FROM alerts WHERE account_id=? "
                                                "ORDER BY reviewed IS NULL DESC,day DESC,id DESC", (key,))]
    return result


def review(db, key, alert, conclusion):
    if (type(alert) is not int or not 1 <= alert < 2**63
            or not isinstance(conclusion, str) or not 1 <= len(conclusion.strip()) <= 500):
        raise ValueError("请选择预警并填写 1 至 500 字的复核结论")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not db.execute("""UPDATE alerts SET conclusion=?, reviewed=?
                        WHERE id=? AND account_id=? AND reviewed IS NULL""",
                      (conclusion.strip(), now, alert, key)).rowcount:
        raise ValueError("预警不存在或已复核")
    return dict(id=alert, reviewed=now)
