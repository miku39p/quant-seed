"""Immutable strategy definitions, signal archives and append-only simulated sessions."""

import json
import math
import sqlite3
from bisect import bisect_left
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from . import strategies
from .config import BENCHMARKS, DEFAULT_BENCHMARK, benchmark_code, parse_config
from .quality import calendar
from .rules import RULESET, round_fee

DATABASE = Path("state/paper.db")


@contextmanager
def database():
    DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(DATABASE)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS plans (
                id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, spec TEXT NOT NULL, created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, plan_id INTEGER NOT NULL REFERENCES plans,
                initial REAL NOT NULL, benchmark TEXT NOT NULL, start TEXT NOT NULL, opened_on TEXT NOT NULL,
                created TEXT NOT NULL, auto INTEGER NOT NULL, error TEXT);
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY, plan_id INTEGER NOT NULL REFERENCES plans, account_id INTEGER REFERENCES accounts,
                day TEXT NOT NULL, snapshot TEXT NOT NULL, created TEXT NOT NULL, result TEXT NOT NULL,
                UNIQUE(account_id, day));
            CREATE TABLE IF NOT EXISTS sessions (
                account_id INTEGER NOT NULL REFERENCES accounts, day TEXT NOT NULL, seq INTEGER NOT NULL,
                snapshot TEXT NOT NULL, created TEXT NOT NULL, signal_id INTEGER REFERENCES signals,
                equity REAL NOT NULL, cash REAL NOT NULL, benchmark_nav REAL NOT NULL, turnover REAL NOT NULL,
                fee REAL NOT NULL, book TEXT NOT NULL,
                PRIMARY KEY(account_id, day), UNIQUE(account_id, seq));
        """)
        yield db


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 64 or any(ord(c) < 32 for c in value):
        raise ValueError("名称应为 1 至 64 个字符")
    return value.strip()


def _get(db, sql, *args):
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise ValueError("找不到指定的策略、信号或模拟账户记录")
    return dict(row)


def _fingerprint(items):
    root = Path(strategies.__path__[0])
    names = {"_base", "_expressions"} | {s["name"] for s in items}
    digest = sha256(RULESET.encode())
    for name in sorted(names):
        if not name.isidentifier():
            raise ValueError("策略名称无效")
        path = root / (name + ".py")
        if not path.is_file():
            raise ValueError(f"找不到已保存的策略 {name}")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _archive(db, plan_id, result, account_id=None):
    return db.execute("""INSERT INTO signals(plan_id, account_id, day, snapshot, created, result)
                         VALUES(?,?,?,?,?,?)""", (plan_id, account_id, result["signal_date"],
                                                  result["snapshot"], _now(), _json(result))).lastrowid


def save_plan(name, result):
    """Only accept results generated server-side. Never replace a saved definition."""
    name = _name(name)
    spec = {k: result[k] for k in ("universe", "exposure", "interval", "strategies", "trading")}
    spec["fingerprint"] = _fingerprint(spec["strategies"])
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO plans(name,spec,created) VALUES(?,?,?)", (name, _json(spec), _now()))
        plan = _get(db, "SELECT * FROM plans WHERE name=?", name)
        if json.loads(plan["spec"]) != spec:
            raise ValueError("同名策略的设置不同，请另取名称以保留原策略")
        return dict(plan_id=plan["id"], signal_id=_archive(db, plan["id"], result))


def _plan(db, plan_id):
    row = _get(db, "SELECT * FROM plans WHERE id=?", plan_id)
    spec = json.loads(row["spec"])
    if _fingerprint(spec["strategies"]) != spec["fingerprint"]:
        raise ValueError("策略代码或交易规则已变化，请另存新方案，旧账户保留原记录")
    return spec


def _signal(data, spec, day, cash, positions):
    from .signals import generate_signals

    return generate_signals(data, requested_date=day, universe=spec["universe"], cash=cash,
                            exposure=spec["exposure"], interval=spec["interval"], positions=positions,
                            strategy_specs=spec["strategies"], trading_overrides=spec["trading"])


def run_plan(data, plan_id, *, day=None, cash=100000, positions=None):
    with database() as db:
        spec = _plan(db, plan_id)
        result = _signal(data, spec, day, cash, positions)
        result["archive"] = dict(plan_id=plan_id, signal_id=_archive(db, plan_id, result))
        return result


def archives(page=1, account_id=None):
    if type(page) is not int or not 1 <= page <= 2**31:
        raise ValueError("页码无效")
    sql = """ FROM signals s JOIN plans p ON s.plan_id=p.id
              LEFT JOIN accounts a ON s.account_id=a.id WHERE (? IS NULL OR a.id=?)"""
    args = (account_id, account_id)
    with database() as db:
        total = db.execute("SELECT count(*)" + sql, args).fetchone()[0]
        rows = db.execute("""SELECT s.id,s.day,s.plan_id,s.account_id,s.created,s.snapshot,
                             p.name AS plan,a.name AS account""" + sql + " ORDER BY s.id DESC LIMIT 25 OFFSET ?",
                          (*args, (page - 1) * 25))
        return dict(page=page, total=total, items=[dict(row) for row in rows])


def archived_signal(signal_id):
    with database() as db:
        row = _get(db, "SELECT * FROM signals WHERE id=?", signal_id)
        row["result"] = json.loads(row["result"])
        return row


def follow_up(data, signal_id):
    """Compute ex-post labels on demand, without attaching them to any pending order."""
    from .research.labels import forward_returns

    signal = archived_signal(signal_id)
    days = calendar(data)
    if signal["day"] not in days:
        raise ValueError("当前快照不包含归档信号日")
    i = days.index(signal["day"])
    names = [row["instrument"] for row in signal["result"]["targets"]]
    labels = forward_returns(data, days, names, i, i + 1)
    periods = []
    for horizon in labels.horizons:
        values = [float(x) if math.isfinite(x) else None for x in labels.returns[horizon][0]]
        valid = [v for v in values if v is not None]
        end = i + 1 + horizon
        periods.append(dict(days=horizon, exit=days[end] if end < len(days) else None,
                            mean=math.fsum(valid) / len(valid) if valid else None,
                            valid=len(valid), returns=values))
    return dict(snapshot=data.resolve().name, latest=days[-1], instruments=names, periods=periods)


def _schedule(schedule, days, offset, seq, interval):
    """Count sessions from the first signal, without inventing future holidays."""
    due = offset + (seq // interval + 1) * interval

    def at(i):
        return schedule[i] if i < len(schedule) else None

    upcoming = [dict(signal=at(i), execution=at(i + 1))
                for i in range(due, min(due + interval * 6, len(schedule)), interval)]
    return dict(tomorrow=at(offset + seq + 1), remaining=len(days) - offset - seq - 1,
                next_signal=at(due), next_execution=at(due + 1), upcoming=upcoming,
                pending=at(offset + seq + 1) if seq % interval == 0 else None,
                until_signal=due - offset - seq)


def _record(db, account, day, seq, snapshot, book, signal):
    signal_id = _archive(db, account["plan_id"], signal, account["id"]) if signal else None
    db.execute("""INSERT INTO sessions(account_id,day,seq,snapshot,created,signal_id,equity,cash,
                  benchmark_nav,turnover,fee,book) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
               (account["id"], day, seq, snapshot, _now(), signal_id, book["equity"], book["cash"],
                book["benchmark_nav"], book["turnover"], book["fee"], _json(book)))


def open_account(data, *, name, plan_id, cash, start=None, benchmark=DEFAULT_BENCHMARK, auto=False):
    name = _name(name)
    benchmark_code(benchmark)
    if type(auto) is not bool or type(plan_id) is not int:
        raise ValueError("请检查模拟账户的策略、基准和自动推进设置")
    if type(cash) not in (int, float) or not 0.01 <= cash <= (2**53 - 1) / 100:
        raise ValueError("模拟账户初始资金必须为正数")
    cash = round_fee(cash)
    days = calendar(data)
    start = days[-1] if start is None else start
    if start not in days:
        raise ValueError("首个信号日必须是已有行情的交易日")
    with database() as db:
        spec = _plan(db, plan_id)
        if db.execute("SELECT 1 FROM accounts WHERE name=?", (name,)).fetchone():
            raise ValueError("模拟账户名称已存在")
        first = _signal(data, spec, start, cash, {})
        from .paper_engine import benchmark_prices
        benchmark_prices(data, benchmark, days.index(start), days.index(start), len(days))
        book = dict(cash=cash, equity=cash, positions={}, orders=[], actions=[], benchmark_nav=1, turnover=0, fee=0)
        cur = db.execute("""INSERT INTO accounts(name,plan_id,initial,benchmark,start,opened_on,created,auto)
                            VALUES(?,?,?,?,?,?,?,?)""", (name, plan_id, cash, benchmark, start, days[-1], _now(), auto))
        key = cur.lastrowid
        _record(db, dict(id=key, plan_id=plan_id), start, 0, first["snapshot"], book, first)
    return dict(id=key)


def _last(db, key):
    return _get(db, "SELECT * FROM sessions WHERE account_id=? ORDER BY day DESC LIMIT 1", key)


def _account(db, key):
    return _get(db, "SELECT * FROM accounts WHERE id=?", key)


def toggle(key, enabled):
    if type(enabled) is not bool:
        raise ValueError("自动推进开关必须为布尔值")
    with database() as db:
        if not db.execute("UPDATE accounts SET auto=?, error=NULL WHERE id=?", (enabled, key)).rowcount:
            raise ValueError("找不到模拟账户")
    return dict(auto=enabled)


def advance(data, key, *, until=None, automatic=False, limit=5):
    """Commit each close and any resulting signal together. A retry resumes on the following session."""
    from .paper_engine import settle

    days = calendar(data)
    if until is not None and until not in days:
        raise ValueError("截止日必须是已有行情的交易日")
    end = len(days) - 1 if until is None else days.index(until)
    with database() as db:
        account = _account(db, key)
        if automatic and (not account["auto"] or account["error"]):
            return
        spec = _plan(db, account["plan_id"])
        last = _last(db, key)
        first = days.index(account["start"]) if account["start"] in days else -1
        i = first + last["seq"]
        if first < 0 or i >= len(days) or days[i] != last["day"]:
            raise ValueError("交易日历已改变，请核对历史快照")
        if last["snapshot"] != data.resolve().name:
            existing = db.execute("SELECT day FROM sessions WHERE account_id=? ORDER BY day", (key,))
            if [r[0] for r in existing] != days[first:i + 1]:
                raise ValueError("交易日历已改变，请核对历史快照")
        if end < i:
            raise ValueError("不能倒退模拟账户日期")
        for j in range(i + 1, min(end, i + limit) + 1):
            pending = None
            if last["signal_id"]:
                pending = json.loads(_get(db, "SELECT result FROM signals WHERE id=?", last["signal_id"])["result"])
            book = settle(data, days, j, account, spec, json.loads(last["book"]), pending,
                          snapshot_changed=last["snapshot"] != data.resolve().name)
            seq = j - first
            signal = None
            if seq % spec["interval"] == 0:
                positions = {code: p["shares"] for code, p in book["positions"].items()}
                signal = _signal(data, spec, days[j], book["cash"], positions)
            db.execute("BEGIN IMMEDIATE")
            if automatic and not _account(db, key)["auto"]:
                db.rollback()
                break
            if _last(db, key)["day"] != last["day"]:
                raise ValueError("账户已推进，请刷新后重试")
            _record(db, account, days[j], seq, data.resolve().name, book, signal)
            db.execute("UPDATE accounts SET error=NULL WHERE id=?", (key,))
            db.commit()
            last = _last(db, key)
    return dict(day=last["day"], advanced=last["seq"] + first - i, remaining=end - first - last["seq"])


def overview(data):
    days = calendar(data) if (data / "calendars/day.txt").is_file() else []
    path = data / "calendars/day_future.txt"
    future = path.read_text().split() if path.is_file() else []
    schedule = future if future[:len(days)] == days and future == sorted(set(future)) else days
    with database() as db:
        plans = [dict(row, spec=json.loads(row["spec"]))
                 for row in db.execute("SELECT * FROM plans ORDER BY id DESC")]
        specs = {p["id"]: p["spec"] for p in plans}
        accounts = []
        for row in db.execute("SELECT * FROM accounts ORDER BY id DESC"):
            last = _last(db, row["id"])
            interval = specs[row["plan_id"]]["interval"]
            account = dict(row, day=last["day"], equity=last["equity"], cash=last["cash"],
                           signal_id=last["signal_id"], net_return=last["equity"] / row["initial"] - 1)
            offset = bisect_left(days, row["start"])
            i = offset + last["seq"]
            if i < len(days) and days[offset] == row["start"] and days[i] == last["day"]:
                account.update(_schedule(schedule, days, offset, last["seq"], interval))
            else:
                account.update(error="当前日历不覆盖账户区间，暂时只能查看历史记录", remaining=0,
                               upcoming=[], until_signal=interval - last["seq"] % interval)
            accounts.append(account)
    return dict(plans=plans, accounts=accounts, first=days[0] if days else None, latest=days[-1] if days else None,
                snapshot=data.resolve().name, benchmarks=BENCHMARKS, default_benchmark=DEFAULT_BENCHMARK)


def session(key, day=None):
    with database() as db:
        row = _last(db, key) if day is None else _get(
            db, "SELECT * FROM sessions WHERE account_id=? AND day=?", key, day)
        return dict(row, book=json.loads(row["book"]))


def history(key):
    with database() as db:
        account = _account(db, key)
        rows = db.execute("""SELECT day,seq,snapshot,signal_id,equity,cash,fee,turnover,benchmark_nav
                             FROM sessions WHERE account_id=? ORDER BY day""", (key,))
        curve = []
        peak = 1
        previous = 1
        for row in rows:
            nav = row["equity"] / account["initial"]
            peak = max(peak, nav)
            curve.append(dict(row, nav=nav, drawdown=nav / peak - 1, daily=nav / previous - 1,
                              replay=row["day"] <= account["opened_on"]))
            previous = nav
        last = curve[-1]
        return dict(curve=curve, stats=dict(net_return=last["nav"] - 1, benchmark_return=last["benchmark_nav"] - 1,
                    excess_return=last["nav"] - last["benchmark_nav"], max_drawdown=min(x["drawdown"] for x in curve),
                    pnl=last["equity"] - account["initial"], fees=round(math.fsum(x["fee"] for x in curve), 2)))


def compare(data, key):
    from .paper_engine import replay
    with database() as db:
        account = _account(db, key)
        spec = _plan(db, account["plan_id"])
    curve = history(key)["curve"]
    if len(curve) < 2:
        raise ValueError("至少推进一个交易日才能对照回测")
    config = dict(portfolio={k: spec[k] for k in ("universe", "interval", "exposure")},
                  strategies=spec["strategies"])
    _, cases = parse_config(_json(dict(version=1, cases=dict(paper=config))))
    return replay(data, account, cases["paper"], spec["trading"], curve)


def due_accounts(latest):
    """Only the dashboard worker consumes this list, one session per turn."""
    if not DATABASE.is_file():
        return []
    with database() as db:
        return [row[0] for row in db.execute("""
            SELECT a.id FROM accounts a JOIN sessions s ON s.account_id=a.id
            WHERE a.auto=1 AND a.error IS NULL GROUP BY a.id
            HAVING MAX(s.day) < ? ORDER BY MAX(s.created),a.id""", (latest,))]


def record_error(key, message):
    with database() as db:
        db.execute("UPDATE accounts SET error=? WHERE id=? AND auto=1", (message[:350], key))
