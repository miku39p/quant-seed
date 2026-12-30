"""Paper accounts bound to capital-free daily signal tracks, with append-only sessions and operation logs."""

import json
import logging
import math
import re
from bisect import bisect_left
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import monitoring
from .config import BENCHMARKS, DEFAULT_BENCHMARK, benchmark_code, parse_config
from .quality import calendar
from .risk import AccountRiskTracker, resolve_risk_input, summarize_risk
from .rules import round_fee
from .storage import create_schema, migrate, preserve_legacy, sqlite_database

DATABASE = Path("state/paper.db")
SCHEMA_VERSION = 4
LOG_KINDS = ("开户", "调仓", "风控", "分红送转", "切换信号", "切换风控")

SCHEMA = """
    CREATE TABLE IF NOT EXISTS accounts (
        id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL,
        initial REAL NOT NULL, benchmark TEXT NOT NULL, start TEXT NOT NULL, opened_on TEXT NOT NULL,
        created TEXT NOT NULL, auto INTEGER NOT NULL, error TEXT, account_risk TEXT);
    CREATE TABLE IF NOT EXISTS bindings (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts,
        track_id INTEGER NOT NULL, track_name TEXT NOT NULL, track_start TEXT NOT NULL,
        case_key TEXT NOT NULL, spec TEXT NOT NULL, day TEXT NOT NULL, created TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions (
        account_id INTEGER NOT NULL REFERENCES accounts, day TEXT NOT NULL, seq INTEGER NOT NULL,
        snapshot TEXT NOT NULL, created TEXT NOT NULL, binding_id INTEGER NOT NULL REFERENCES bindings,
        signal TEXT, cancelled TEXT, equity REAL NOT NULL, cash REAL NOT NULL, benchmark_nav REAL NOT NULL,
        turnover REAL NOT NULL, fee REAL NOT NULL, book TEXT NOT NULL,
        PRIMARY KEY(account_id, day), UNIQUE(account_id, seq));
    CREATE TABLE IF NOT EXISTS logs (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts, day TEXT NOT NULL,
        kind TEXT NOT NULL, created TEXT NOT NULL, detail TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS logs_account_day ON logs(account_id, day);
"""


def _upgrade(db, version):
    if version < 3:
        preserve_legacy(db, ("sessions", "logs", "bindings", "signals", "accounts", "plans"))
        create_schema(db, SCHEMA)
    create_schema(db, monitoring.SCHEMA)


@contextmanager
def database():
    with sqlite_database(DATABASE, foreign_keys=True) as db:
        migrate(db, SCHEMA_VERSION, _upgrade)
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
        raise ValueError("找不到指定的模拟账户记录")
    return dict(row)


def _track(track_id):
    """Validate a signal track and freeze its definition for the binding."""
    from .web import signal_tracks

    track = signal_tracks.bound_track(track_id)
    spec = track["spec"]
    base = dict(portfolio=spec["portfolio"], strategies=spec["strategies"], trading=spec["trading"])
    if spec.get("signal_risk"):
        base["signal_risk"] = spec["signal_risk"]
    if spec.get("account_risk"):
        base["account_risk"] = spec["account_risk"]
    if spec.get("definitions"):
        base["definitions"] = spec["definitions"]
    return dict(track, spec=base)


def _binding(db, key):
    return _get(db, "SELECT * FROM bindings WHERE account_id=? ORDER BY id DESC LIMIT 1", key)


def _bindings(db, key):
    return [dict(row) for row in db.execute("SELECT * FROM bindings WHERE account_id=? ORDER BY id", (key,))]


def _spec(binding):
    return json.loads(binding["spec"])


def _calendar(data):
    days = calendar(data)
    path = data / "calendars/day_future.txt"
    future = path.read_text().split() if path.is_file() else []
    schedule = future if future[:len(days)] == days and future == sorted(set(future)) else days
    return days, schedule


def _is_signal_day(schedule, track_start, interval, day):
    """Signal days start on track_start and repeat every interval sessions going forward."""
    base, index = bisect_left(schedule, track_start), bisect_left(schedule, day)
    if schedule[base:base+1] != [track_start] or schedule[index:index+1] != [day]:
        return False
    offset = index - base
    return offset >= 0 and offset % interval == 0


def _project_day(schedule, idx):
    """Return (YYYY-MM-DD, estimated) for index idx in schedule, projecting weekdays past schedule end."""
    if idx < len(schedule):
        return schedule[idx], False
    candidate = date.fromisoformat(schedule[-1])
    steps = idx - (len(schedule) - 1)
    while steps > 0:
        candidate += timedelta(days=1)
        if candidate.weekday() < 5:
            steps -= 1
    return candidate.isoformat(), True


def preview_open(data, track_id, start):
    """Project the first signal day and first execution day for opening an account on start."""
    from .web import signal_tracks

    if not isinstance(start, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start):
        raise ValueError("开始日期格式应为 YYYY-MM-DD")
    track = signal_tracks.bound_track(track_id)
    days, schedule = _calendar(data)
    if not days:
        raise ValueError("暂无本地行情")
    latest = days[-1]
    interval = track["spec"]["portfolio"]["interval"]
    track_start = track["start"]
    base_result = dict(track_id=track["id"], start=start, track_start=track_start, interval=interval,
                       latest=latest, is_trading_day=False, warning=None,
                       first_signal=None, signal_estimated=False,
                       first_execution=None, execution_estimated=False,
                       wait_days=None, beyond_latest=False, before_track_start=False)
    if start < days[0] or start > latest:
        return base_result | dict(warning=f"开始日期需在本地行情区间 {days[0]} 至 {latest} 内")
    if start not in days:
        return base_result | dict(warning=f"{start} 不是交易日，开户需选择交易日")
    if track_start not in schedule:
        return base_result | dict(is_trading_day=True, warning="信号记录开始日期不在当前交易日历中")
    base = schedule.index(track_start)
    here = schedule.index(start)
    if here <= base:
        signal_idx = base
    else:
        rem = (here - base) % interval
        signal_idx = here if rem == 0 else here + (interval - rem)
    first_signal, signal_estimated = _project_day(schedule, signal_idx)
    first_execution, execution_estimated = _project_day(schedule, signal_idx + 1)
    return base_result | dict(
        is_trading_day=True,
        first_signal=first_signal, signal_estimated=signal_estimated,
        first_execution=first_execution, execution_estimated=execution_estimated,
        wait_days=signal_idx - here,
        beyond_latest=first_signal > latest,
        before_track_start=here < base,
    )


def _signal(data, binding, spec, day):
    from .web import signal_tracks

    result = signal_tracks.ensure_signal(data, binding["track_id"], day)
    return _signal_record(binding, day, result)


def _signal_record(binding, day, result):
    if result["signal_date"] != day:
        raise ValueError(f"{day} 不是交易日，无法生成信号")
    return dict(track_id=binding["track_id"], track_name=binding["track_name"], **{
        k: result[k] for k in ("signal_date", "execution_date", "execution_date_estimated", "snapshot",
                               "universe", "universe_label", "interval", "exposure", "strategies", "targets",
                               "signal_risk", "signal_risk_detail", "allocation", "allocation_detail")
        if k in result})


def _with_remaining(orders, positions):
    """Each order with the shares still held in that instrument after the day's trades."""
    return [dict(o, remaining_shares=positions.get(o["instrument"], {}).get("shares", 0)) for o in orders]


def _log(db, key, day, kind, detail):
    db.execute("INSERT INTO logs(account_id,day,kind,created,detail) VALUES(?,?,?,?,?)",
               (key, day, kind, _now(), _json(detail)))


def _lock_track(db, track_id):
    """Serialize the final binding with deletion in the attached track store."""
    from .web import signal_tracks
    db.execute("ATTACH DATABASE ? AS signals", (str(signal_tracks.DATABASE),))
    db.execute("BEGIN IMMEDIATE")
    if not db.execute("SELECT 1 FROM signals.tracks WHERE id=?", (track_id,)).fetchone():
        raise ValueError("信号记录已删除，请重新选择")


def _bind(db, key, track, day):
    return db.execute("""INSERT INTO bindings(account_id,track_id,track_name,track_start,case_key,spec,day,created)
                         VALUES(?,?,?,?,?,?,?,?)""", (key, track["id"], track["name"], track["start"],
                                                      track["case_key"], _json(track["spec"]), day,
                                                      _now())).lastrowid


def open_account(data, *, name, track_id, cash, start=None, benchmark=DEFAULT_BENCHMARK, auto=False,
                 account_risk="inherit"):
    track = _track(track_id)
    with database() as db:
        key = _open(db, data, track, name, cash, start, benchmark, auto, account_risk)
    return dict(id=key)


def _open(db, data, track, name, cash, start, benchmark, auto, account_risk="inherit", initial_signal=None):
    track_id = track["id"]
    name = _name(name)
    benchmark_code(benchmark)
    if type(auto) is not bool or type(track_id) is not int:
        raise ValueError("请检查模拟账户的信号记录、基准和自动推进设置")
    if type(cash) not in (int, float) or not 0.01 <= cash <= (2**53 - 1) / 100:
        raise ValueError("模拟账户初始资金必须为正数")
    cash = round_fee(cash)
    days = calendar(data)
    start = days[-1] if start is None else start
    if start not in days:
        raise ValueError("开始日期必须是已有行情的交易日")
    if account_risk == "inherit":
        risk_snap = resolve_risk_input(track["spec"].get("account_risk"), "account")
    else:
        risk_snap = resolve_risk_input(account_risk, "account")
    if db.execute("SELECT 1 FROM accounts WHERE name=?", (name,)).fetchone():
        raise ValueError("模拟账户名称已存在")
    from .paper_engine import benchmark_prices
    benchmark_prices(data, benchmark, days.index(start), days.index(start), len(days))
    spec = track["spec"]
    signal = None
    if _is_signal_day(_calendar(data)[1], track["start"], spec["portfolio"]["interval"], start):
        binding = dict(track_id=track_id, track_name=track["name"])
        signal = (_signal_record(binding, start, initial_signal) if initial_signal is not None
                  else _signal(data, binding, spec, start))
    # Tracking activation already has a transaction and a precomputed initial signal.
    if not db.in_transaction:
        _lock_track(db, track_id)
    cur = db.execute("""INSERT INTO accounts(name,initial,benchmark,start,opened_on,created,auto,account_risk)
                        VALUES(?,?,?,?,?,?,?,?)""",
                     (name, cash, benchmark, start, days[-1], _now(), auto,
                      _json(risk_snap) if risk_snap else None))
    key = cur.lastrowid
    binding_id = _bind(db, key, track, start)
    book = dict(cash=cash, equity=cash, positions={}, orders=[], actions=[], benchmark_nav=1, turnover=0, fee=0)
    db.execute("""INSERT INTO sessions(account_id,day,seq,snapshot,created,binding_id,signal,
                  equity,cash,benchmark_nav,turnover,fee,book) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (key, start, 0, data.resolve().name, _now(), binding_id, _json(signal) if signal else None,
                cash, cash, 1, 0, 0, _json(book)))
    _log(db, key, start, "开户", dict(initial=cash, benchmark=benchmark, track_id=track["id"],
                                    track_name=track["name"], signal=bool(signal),
                                    account_risk=summarize_risk(risk_snap)))
    return key


def _last(db, key):
    return _get(db, "SELECT * FROM sessions WHERE account_id=? ORDER BY day DESC LIMIT 1", key)


def _account(db, key):
    return _get(db, "SELECT * FROM accounts WHERE id=?", key)


def delete_account(key):
    """Delete an account with its sessions, binding history and operation logs. Signal tracks are untouched."""
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM accounts WHERE id=?", (key,)).fetchone():
            raise ValueError("找不到模拟账户，可能已被删除")
        db.execute("DELETE FROM logs WHERE account_id=?", (key,))
        db.execute("DELETE FROM sessions WHERE account_id=?", (key,))
        db.execute("DELETE FROM bindings WHERE account_id=?", (key,))
        db.execute("DELETE FROM accounts WHERE id=?", (key,))
    return dict(id=key, deleted=True)


def set_account_risk(key, account_risk=None):
    """Switch or clear the snapshotted account risk control for a paper account."""
    risk_snap = resolve_risk_input(account_risk, "account")
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        account = _account(db, key)
        if monitoring.locked(db, key):
            raise ValueError("候选跟踪账户已锁定信号与风控配置")
        last = _last(db, key)
        old_snap = json.loads(account["account_risk"]) if account["account_risk"] else None
        book = json.loads(last["book"])
        if risk_snap is None:
            book["risk_state"] = None
        else:
            prev_state = book.get("risk_state") or {}
            prev_costs = prev_state.get("entry_costs") or {}
            prev_peaks = prev_state.get("peak_closes") or {}
            entry_costs = {}
            peak_closes = {}
            for code, pos in book.get("positions", {}).items():
                if pos.get("shares", 0) > 0 and pos.get("price", 0) > 0:
                    price = float(pos["price"])
                    entry_costs[code] = float(prev_costs.get(code, price))
                    peak_closes[code] = max(float(prev_peaks.get(code, price)), price)
            book["risk_state"] = dict(
                nav_peak=float(book["equity"]),
                dd_remaining=0,
                entry_costs=entry_costs,
                peak_closes=peak_closes,
                cooldowns={},
                pending_sells=[],
                pending_portfolio_reduce=None,
            )
        db.execute("UPDATE sessions SET book=? WHERE account_id=? AND day=?", (_json(book), key, last["day"]))
        db.execute("UPDATE accounts SET account_risk=?, error=NULL WHERE id=?",
                   (_json(risk_snap) if risk_snap else None, key))
        _log(db, key, last["day"], "切换风控", dict(
            old_risk=summarize_risk(old_snap),
            new_risk=summarize_risk(risk_snap),
            effective_after=last["day"],
        ))
    return dict(account_id=key, account_risk=risk_snap, summary=summarize_risk(risk_snap))


def toggle(key, enabled):
    if type(enabled) is not bool:
        raise ValueError("自动推进开关必须为布尔值")
    with database() as db:
        if not db.execute("UPDATE accounts SET auto=?, error=NULL WHERE id=?", (enabled, key)).rowcount:
            raise ValueError("找不到模拟账户")
    return dict(auto=enabled)


def bind_track(key, track_id):
    """Switch the bound signal track after the last settled day. Cash, positions and history stay unchanged.

    An unsettled pending signal from the previous track is cancelled; the account waits for the
    new track's next normal signal day strictly after the settled day.
    """
    track = _track(track_id)
    with database() as db:
        _lock_track(db, track_id)
        account = _account(db, key)
        if monitoring.locked(db, key):
            raise ValueError("候选跟踪账户已锁定信号与风控配置")
        last = _last(db, key)
        current = _binding(db, key)
        if current["track_id"] == track["id"]:
            raise ValueError("账户已绑定该信号记录")
        cancelled = None
        if last["signal"] and not last["cancelled"]:
            old = json.loads(last["signal"])
            cancelled = dict(signal_date=old["signal_date"], track_id=old.get("track_id"),
                             track_name=old.get("track_name"))
            db.execute("UPDATE sessions SET cancelled=? WHERE account_id=? AND day=?",
                       (_json(cancelled), key, last["day"]))
        _bind(db, key, track, last["day"])
        db.execute("UPDATE accounts SET error=NULL WHERE id=?", (key,))
        _log(db, key, last["day"], "切换信号", dict(
            old_track_id=current["track_id"], old_track_name=current["track_name"],
            track_id=track["id"], track_name=track["name"], effective_after=last["day"],
            cancelled_signal=cancelled, cash=last["cash"], equity=last["equity"]))
        del account
    return dict(track_id=track["id"], track_name=track["name"], settled=last["day"], cancelled_signal=cancelled)


def _rebalance_end(db, key, days, schedule, i, last):
    """Index in days of the next rebalance execution day, capped at the latest local market day."""
    if last["signal"] and not last["cancelled"]:
        return min(i + 1, len(days) - 1)
    binding = _binding(db, key)
    interval = json.loads(binding["spec"])["portfolio"]["interval"]
    if binding["track_start"] not in schedule or last["day"] not in schedule:
        return len(days) - 1
    base = schedule.index(binding["track_start"])
    for k in range(max(schedule.index(last["day"]) + 1, base), len(schedule)):
        if (k - base) % interval == 0:
            if k + 1 >= len(schedule):
                return len(days) - 1
            execution = schedule[k + 1]
            return days.index(execution) if execution in days else len(days) - 1
    return len(days) - 1


def advance(data, key, *, until=None, to_rebalance=False, automatic=False, limit=5):
    """Commit each close and any resulting signal together. A retry resumes on the following session.

    to_rebalance=True advances day by day to the next rebalance execution day (or the latest market day).
    """
    from .paper_engine import settle

    days = calendar(data)
    if type(to_rebalance) is not bool or (to_rebalance and until is not None):
        raise ValueError("推进方式无效")
    if until is not None and until not in days:
        raise ValueError("截止日必须是已有行情的交易日")
    end = len(days) - 1 if until is None else days.index(until)
    schedule = _calendar(data)[1]
    with database() as db:
        account = _account(db, key)
        monitor = db.execute("SELECT rules FROM monitors WHERE account_id=?", (key,)).fetchone()
        rules = json.loads(monitor["rules"]) if monitor else None
        if automatic and (not account["auto"] or account["error"]):
            return
        last = _last(db, key)
        first = days.index(account["start"]) if account["start"] in days else -1
        i = first + last["seq"]
        if first < 0 or i >= len(days) or days[i] != last["day"]:
            raise ValueError("交易日历已改变，请核对历史快照")
        if last["snapshot"] != data.resolve().name:
            existing = db.execute("SELECT day FROM sessions WHERE account_id=? ORDER BY day", (key,))
            if [r[0] for r in existing] != days[first:i + 1]:
                raise ValueError("交易日历已改变，请核对历史快照")
        if to_rebalance:
            end = max(_rebalance_end(db, key, days, schedule, i, last), i)
        if end < i:
            raise ValueError("不能倒退模拟账户日期")
        # A long fast-forward can revisit the same binding for hundreds of
        # sessions. The binding is immutable during this call, and the
        # engine lock prevents concurrent switches, so cache the spec locally.
        specs = {}
        for j in range(i + 1, min(end, i + limit) + 1):
            binding = _binding(db, key)
            spec = specs.get(binding["id"])
            if spec is None:
                spec = specs[binding["id"]] = _spec(binding)
            pending = json.loads(last["signal"]) if last["signal"] and not last["cancelled"] else None
            acc_risk = json.loads(account["account_risk"]) if account.get("account_risk") else None
            book = settle(data, days, j, account, spec, json.loads(last["book"]), pending,
                          snapshot_changed=last["snapshot"] != data.resolve().name,
                          account_risk=acc_risk)
            seq = j - first
            signal = None
            interval = spec["portfolio"]["interval"]
            if _is_signal_day(schedule, binding["track_start"], interval, days[j]):
                signal = _signal(data, binding, spec, days[j])
            db.execute("BEGIN IMMEDIATE")
            if automatic and not _account(db, key)["auto"]:
                db.rollback()
                break
            current = _last(db, key)
            if current["day"] != last["day"]:
                raise ValueError("账户已推进，请刷新后重试")
            if current["book"] != last["book"] or _account(db, key)["account_risk"] != account["account_risk"]:
                raise ValueError("账户风控已修改，请刷新后重试")
            if _binding(db, key)["id"] != binding["id"]:
                db.rollback()
                raise ValueError("账户绑定的信号记录已切换，请刷新后重试")
            db.execute("""INSERT INTO sessions(account_id,day,seq,snapshot,created,binding_id,signal,
                          equity,cash,benchmark_nav,turnover,fee,book) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (key, days[j], seq, data.resolve().name, _now(), binding["id"],
                        _json(signal) if signal else None, book["equity"], book["cash"],
                        book["benchmark_nav"], book["turnover"], book["fee"], _json(book)))
            if monitor:
                monitoring.observe(db, key, rules)
            if book["orders"]:
                _log(db, key, days[j], "调仓", dict(
                    signal_date=pending["signal_date"] if pending else days[j - 1],
                    track_id=pending.get("track_id") if pending else None,
                    track_name=pending.get("track_name") if pending else None,
                    risk_triggered=pending is None,
                    orders=_with_remaining(book["orders"], book["positions"]),
                    fee=book["fee"], cash=book["cash"], equity=book["equity"]))
            if book.get("risk_events"):
                _log(db, key, days[j], "风控", dict(
                    events=book["risk_events"], cash=book["cash"], equity=book["equity"]))
            if book["actions"]:
                _log(db, key, days[j], "分红送转", dict(actions=book["actions"], cash=book["cash"]))
            db.execute("UPDATE accounts SET error=NULL WHERE id=?", (key,))
            db.commit()
            last = _last(db, key)
    # A fast-forward can span several batches. Replay once at the target and
    # backfill all windows. A failed replay must never undo a settled close.
    if monitor and last["seq"] and last["seq"] + first == end:
        try:
            compare(data, key)
        except Exception as exc:
            logging.exception("模拟账户 %s 对照失败", key)
            with database() as db:
                db.execute("UPDATE monitors SET error=? WHERE account_id=?",
                           ((str(exc) or type(exc).__name__)[:350], key))
    return dict(day=last["day"], advanced=last["seq"] + first - i, remaining=end - first - last["seq"])


def _schedule(schedule, days, account_start, binding, interval, last, pending):
    """Next dates of the currently bound track. A cancelled or absent signal waits for the next signal day."""
    offset = bisect_left(days, account_start)
    seq = last["seq"]
    here = offset + seq

    def at(i):
        return schedule[i] if 0 <= i < len(schedule) else None

    upcoming = []
    if binding["track_start"] in schedule and last["day"] in schedule:
        base = schedule.index(binding["track_start"])
        k = schedule.index(last["day"])
        step = max(k + 1, base)
        while len(upcoming) < 6 and step < len(schedule):
            if (step - base) % interval == 0:
                upcoming.append(dict(signal=at(step), execution=at(step + 1)))
            step += 1
    next_signal = upcoming[0]["signal"] if upcoming else None
    return dict(tomorrow=at(here + 1), remaining=len(days) - here - 1,
                next_signal=next_signal,
                next_execution=upcoming[0]["execution"] if upcoming else None,
                upcoming=upcoming,
                pending=at(here + 1) if pending else None,
                until_signal=(schedule.index(next_signal) - schedule.index(last["day"]))
                if next_signal and last["day"] in schedule else None)


def _pending_signal(last):
    if last["signal"] and not last["cancelled"]:
        return json.loads(last["signal"])
    return None


def _risk_pending(book):
    state = book.get("risk_state") or {}
    return bool(state.get("pending_sells")) or state.get("pending_portfolio_reduce") is not None


def _describe(db, row, days, schedule):
    last = _last(db, row["id"])
    binding = _binding(db, row["id"])
    spec = json.loads(binding["spec"])
    interval = spec["portfolio"]["interval"]
    pending = _pending_signal(last)
    if pending is None and _risk_pending(json.loads(last["book"])):
        pending = dict(signal_date=last["day"])
    history = _bindings(db, row["id"])
    acc_risk = json.loads(row["account_risk"]) if row.get("account_risk") else None
    account = dict(row, account_risk=acc_risk, account_risk_summary=summarize_risk(acc_risk),
                   day=last["day"], equity=last["equity"], cash=last["cash"],
                   net_return=last["equity"] / row["initial"] - 1,
                   track_id=binding["track_id"], track_name=binding["track_name"],
                   track_start=binding["track_start"], interval=interval,
                   switched=len({b["track_id"] for b in history}) > 1,
                   has_pending=pending is not None,
                   signal_date=pending["signal_date"] if pending else None,
                   cancelled_signal=json.loads(last["cancelled"]) if last["cancelled"] else None,
                   spec=dict(portfolio=spec["portfolio"], strategies=spec["strategies"], trading=spec["trading"],
                             signal_risk=spec.get("signal_risk")))
    offset = bisect_left(days, row["start"])
    i = offset + last["seq"]
    if days and i < len(days) and days[offset] == row["start"] and days[i] == last["day"]:
        account.update(_schedule(schedule, days, row["start"], binding, interval, last, pending))
    else:
        account.update(error="当前日历不覆盖账户区间，暂时只能查看历史记录", remaining=0,
                       upcoming=[], until_signal=None, pending=None, next_signal=None)
    account["monitor"] = monitoring.report(db, row["id"])
    return account


def overview(data):
    from .web import signal_tracks

    days, schedule = _calendar(data) if (data / "calendars/day.txt").is_file() else ([], [])
    with database() as db:
        accounts = [_describe(db, dict(row), days, schedule)
                    for row in db.execute("SELECT * FROM accounts ORDER BY id DESC")]
    return dict(accounts=accounts, tracks=signal_tracks.track_choices(),
                first=days[0] if days else None, latest=days[-1] if days else None,
                snapshot=data.resolve().name, benchmarks=BENCHMARKS, default_benchmark=DEFAULT_BENCHMARK)


def session(key, day=None):
    with database() as db:
        row = _last(db, key) if day is None else _get(
            db, "SELECT * FROM sessions WHERE account_id=? AND day=?", key, day)
        row["book"] = json.loads(row["book"])
        row["signal"] = json.loads(row["signal"]) if row["signal"] else None
        row["cancelled"] = json.loads(row["cancelled"]) if row["cancelled"] else None
        return row


def _benchmark_curve(data, code, wanted):
    """Benchmark NAV starting at 1 on the account start close, like the stored account benchmark."""
    from .paper_engine import benchmark_prices

    days = calendar(data)
    benchmark_code(code)
    index = [days.index(d) if d in days else -1 for d in wanted]
    if index[0] < 0 or any(b != a + 1 for a, b in zip(index, index[1:])):
        raise ValueError("当前行情交易日与账户记录不一致，无法切换基准")
    closes = benchmark_prices(data, code, index[0], index[-1], len(days))
    return [float(c) / float(closes[0]) for c in closes]


def is_replay(day, seq, opened_on):
    """Day zero at the latest close is a forward account's opening balance."""
    return day < opened_on or (day == opened_on and seq > 0)


def history(key, data=None, benchmark=None):
    """Daily curve with each session's signal. A benchmark query only changes the displayed comparison."""
    with database() as db:
        account = _account(db, key)
        rows = db.execute("""SELECT day,seq,snapshot,signal,cancelled,equity,cash,fee,turnover,benchmark_nav
                             FROM sessions WHERE account_id=? ORDER BY day""", (key,))
        curve = []
        peak = 1
        previous = 1
        for row in rows:
            nav = row["equity"] / account["initial"]
            peak = max(peak, nav)
            signal = json.loads(row["signal"]) if row["signal"] else None
            curve.append(dict(day=row["day"], seq=row["seq"], snapshot=row["snapshot"], equity=row["equity"],
                              cash=row["cash"], fee=row["fee"], turnover=row["turnover"],
                              benchmark_nav=row["benchmark_nav"], signal_date=signal["signal_date"] if signal else None,
                              signal=signal,
                              nav=nav, drawdown=nav / peak - 1, daily=nav / previous - 1,
                              replay=is_replay(row["day"], row["seq"], account["opened_on"]),
                              cancelled=bool(row["cancelled"])))
            previous = nav
    code = account["benchmark"] if benchmark is None else benchmark_code(benchmark)
    if code != account["benchmark"]:
        if data is None:
            raise ValueError("缺少行情，无法切换基准")
        for row, nav in zip(curve, _benchmark_curve(data, code, [r["day"] for r in curve]), strict=True):
            row["benchmark_nav"] = nav
    last = curve[-1]
    return dict(curve=curve, benchmark=code, account_benchmark=account["benchmark"], stats=dict(net_return=last["nav"] - 1, benchmark_return=last["benchmark_nav"] - 1,
                    excess_return=last["nav"] - last["benchmark_nav"], max_drawdown=min(x["drawdown"] for x in curve),
                    pnl=last["equity"] - account["initial"], fees=round(math.fsum(x["fee"] for x in curve), 2)))


def stock_pnl(key, instrument=None):
    """Return the backtest-style stock attribution for a paper account."""
    from .stock_pnl import analyze_records

    with database() as db:
        _account(db, key)
        rows = db.execute("SELECT day,book FROM sessions WHERE account_id=? ORDER BY day", (key,))
        days, fills, actions, holdings = [], [], [], {}
        last_book = {}
        for row in rows:
            day = row["day"]
            book = json.loads(row["book"])
            days.append(day)
            for order in book.get("orders", []):
                if float(order.get("filled_shares") or 0) <= 0:
                    continue
                fills.append(dict(order, trade_date=order.get("trade_date") or day))
            for action in book.get("actions", []):
                actions.append(dict(action, date=action.get("date") or day))
            last_book = book
        holdings = dict(last_book.get("positions", {}))
    return analyze_records(days, fills, actions, holdings, instrument)


def detail(key):
    """Account detail payload for the page: every active-day operation log and the full binding history."""
    with database() as db:
        account = _account(db, key)
        current = _binding(db, key)
        monitor = monitoring.report(db, key, full=True)
        rows = db.execute("SELECT * FROM logs WHERE account_id=? ORDER BY day, id", (key,)).fetchall()
        history = [dict(b, spec=json.loads(b["spec"])) for b in _bindings(db, key)]
        grouped = {}
        for r in rows:
            grouped.setdefault(r["day"], []).append(dict(id=r["id"], day=r["day"], kind=r["kind"],
                                                         created=r["created"], detail=json.loads(r["detail"])))
    from .web import signal_tracks
    return dict(account_id=key, account_name=account["name"], monitor=monitor,
                logs=[dict(day=d, kinds=sorted({e["kind"] for e in items}, key=LOG_KINDS.index), entries=items)
                      for d, items in grouped.items()],
                bindings=history, backtest=signal_tracks.source_reference(current["track_id"]))


def bindings(key):
    with database() as db:
        _account(db, key)
        return [dict(b, spec=json.loads(b["spec"])) for b in _bindings(db, key)]


def logs(key, month=None, day=None):
    """Operation log grouped by day. Only days with an opening, trades, corporate actions or switches."""
    if month is not None and (not isinstance(month, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month)):
        raise ValueError("月份格式应为 YYYY-MM")
    if day is not None and (not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)):
        raise ValueError("日期格式应为 YYYY-MM-DD")
    with database() as db:
        account = _account(db, key)
        last = _last(db, key)
        months = [r[0] for r in db.execute(
            "SELECT DISTINCT substr(day,1,7) FROM logs WHERE account_id=? ORDER BY 1", (key,))]
        if day is not None:
            month = day[:7]
        if month is None:
            month = last["day"][:7]
        rows = db.execute("SELECT * FROM logs WHERE account_id=? AND day LIKE ? ORDER BY day, id",
                          (key, month + "-%")).fetchall()
        counts = {r[0]: r[1] for r in db.execute(
            "SELECT day, count(*) FROM logs WHERE account_id=? GROUP BY day", (key,))}
    entries = [dict(id=r["id"], day=r["day"], kind=r["kind"], created=r["created"], detail=json.loads(r["detail"]))
               for r in rows]
    grouped = {}
    for entry in entries:
        grouped.setdefault(entry["day"], []).append(entry)
    result = dict(account_id=key, account_name=account["name"], month=month, months=months,
                  start=account["start"], settled=last["day"],
                  days=[dict(day=d, kinds=sorted({e["kind"] for e in items}, key=LOG_KINDS.index), entries=items)
                        for d, items in grouped.items()],
                  active_dates=sorted(counts))
    if day is not None:
        result["day"] = day
        result["entries"] = grouped.get(day, [])
    return result


COMPARE_SWITCHED = "账户切换过信号记录，无法与单一策略的回测对照"


def compare(data, key):
    from .paper_engine import replay
    with database() as db:
        account = _account(db, key)
        history_bindings = _bindings(db, key)
        tracked = monitoring.locked(db, key)
        if db.execute("SELECT 1 FROM logs WHERE account_id=? AND kind='切换风控' AND day>?",
                      (key, account["start"])).fetchone():
            raise ValueError("账户中途切换过风控，无法使用同一配置对照回测")
        spec = _spec(history_bindings[-1])
        first = db.execute("SELECT signal FROM sessions WHERE account_id=? ORDER BY seq LIMIT 1", (key,)).fetchone()
    if len({b["track_id"] for b in history_bindings}) > 1:
        raise ValueError(COMPARE_SWITCHED)
    if first["signal"] is None:
        raise ValueError("账户开始日不是所绑定信号记录的信号日，无法与回测对照")
    curve = history(key)["curve"]
    if len(curve) < 2:
        raise ValueError("至少推进一个交易日才能对照回测")
    config = dict(portfolio=spec["portfolio"], strategies=spec["strategies"])
    if spec.get("signal_risk"):
        config["signal_risk"] = spec["signal_risk"]
    if account.get("account_risk"):
        config["account_risk"] = json.loads(account["account_risk"])
    from .research.lab import pinned_factors
    with database() as db:
        orders = {r["day"]: json.loads(r["orders"]) for r in db.execute(
            "SELECT day,json_extract(book,'$.orders') AS orders FROM sessions WHERE account_id=?", (key,))}
    with pinned_factors(spec.get("definitions")):
        _, cases = parse_config(_json(dict(version=1, cases=dict(paper=config))))
        result = replay(data, account, cases["paper"], spec["trading"], curve, orders)
    if not tracked:
        return result
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if _binding(db, key)["track_id"] != history_bindings[-1]["track_id"]:
            raise ValueError("信号记录已切换，请重新核对")
        monitoring.reconcile(db, key, result)
    return result


def _estimate(data, signal, book, costs, risk, *, exits=False):
    """Estimate next-open orders from the account's own cash and holdings at the signal close."""
    import pandas as pd
    from .qlib_ops import initialize
    from qlib.data import D

    from .signals import PREVIOUS, _quotes, _rebalance

    day = pd.Timestamp(signal["signal_date"])
    targets = {t["instrument"]: t for t in signal["targets"]}
    rows = [dict(instrument=t["instrument"], target_weight=t["target_weight"],
                 ref_close=t["ref_close"], ref_factor=t["ref_factor"]) for t in signal["targets"]]
    holdings = {code: p["shares"] for code, p in book["positions"].items()}
    codes = sorted(set(targets) | set(holdings))
    quotes = {}
    if codes:
        initialize(provider_uri=str(data.resolve()))
        fields = [PREVIOUS, "$amount"]
        frame = D.features(codes, ["$close", "$factor", *fields], day, day, freq="day")
        if not frame.empty:
            quotes = _quotes(frame.droplevel("datetime"), day.date())
    desired = None
    if exits:
        prices = {c: p["price"] for c, p in book["positions"].items()}
        desired = risk.exit_targets(holdings, prices, book["equity"])
    orders, unpriced, summary = _rebalance(rows, quotes, holdings, book["cash"],
                                           date.fromisoformat(signal["execution_date"])
                                           if not signal.get("execution_date_estimated") else
                                           date.fromisoformat(signal["signal_date"]), costs, desired=desired,
                                           risk=risk)
    priority = {"卖出": 0, "买入": 1, "保持": 2, "警告": 3}
    result = []
    for order in sorted(orders.values(), key=lambda o: (priority[o["action"]], o["instrument"])):
        item = dict(order)
        if item["action"] == "保持" and item["delta_shares"] == 0 and "不足交易单位" in item["note"]:
            item["action"] = "跳过"
        elif item["action"] == "买入" and "现金限制" in item["note"] and item["delta_shares"] == 0:
            item["action"] = "跳过"
        item["target_weight"] = targets[item["instrument"]]["target_weight"] if item["instrument"] in targets else 0
        result.append(item)
    return result, unpriced, summary


def pending(data, key):
    """Read-only next-open plan: pure signal targets plus orders sized by this account."""
    days, schedule = _calendar(data)
    with database() as db:
        account = _account(db, key)
        last = _last(db, key)
        binding = _binding(db, key)
        spec = json.loads(binding["spec"])
        described = _describe(db, account, days, schedule)
    signal = _pending_signal(last)
    book = json.loads(last["book"])
    risk = AccountRiskTracker(described["account_risk"], book["equity"], book.get("risk_state"))
    exits = signal is None and _risk_pending(book)
    if exits:
        signal = dict(signal_date=last["day"], targets=[], execution_date=described.get("tomorrow"),
                      execution_date_estimated=not described.get("tomorrow"))
    elif signal:
        signal = dict(signal, targets=risk.eligible_targets(signal["targets"]))
    positions = [dict(instrument=code, shares=p["shares"], price=p["price"], value=p["value"])
                 for code, p in sorted(book["positions"].items())]
    result = dict(risk_only=exits, account_id=key, account_name=account["name"], track_id=binding["track_id"],
                  track_name=binding["track_name"], settled_date=last["day"],
                  signal_date=signal["signal_date"] if signal else None,
                  execution_date=described.get("tomorrow") if signal else None,
                  has_pending=signal is not None,
                  next_signal_date=described.get("next_signal"),
                  cancelled_signal=described.get("cancelled_signal"),
                  account_state=dict(cash=book["cash"], equity=book["equity"], positions=positions),
                  targets=[], orders=[], unpriced_positions=[], estimate=None)
    if signal is None:
        return result
    orders, unpriced, summary = _estimate(data, signal, book, spec["trading"], risk, exits=exits)
    result.update(targets=[dict(instrument=t["instrument"], target_weight=t["target_weight"],
                                ref_close=t["ref_close"], ref_factor=t["ref_factor"],
                                rank=t.get("rank"), score=t.get("score"),
                                reference_price=t.get("reference_price"), status=t.get("status"))
                           for t in signal["targets"]],
                  orders=orders, unpriced_positions=unpriced,
                  estimate=dict(equity=summary["total_budget"], cash_left=summary["estimated_cash_left"],
                                fees=summary["estimated_fees"], price_basis="按信号日收盘价估算"))
    return result


def has_automatic():
    if not DATABASE.is_file():
        return False
    with sqlite_database(DATABASE) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            return False
        return db.execute("SELECT 1 FROM accounts WHERE auto=1 AND error IS NULL LIMIT 1").fetchone() is not None


def due_accounts(latest):
    """Only the dashboard worker consumes this list, one session per turn."""
    if not DATABASE.is_file():
        return []
    with sqlite_database(DATABASE) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            return []
        return [row[0] for row in db.execute("""
            SELECT a.id FROM accounts a JOIN sessions s ON s.account_id=a.id
            WHERE a.auto=1 AND a.error IS NULL GROUP BY a.id
            HAVING MAX(s.day) < ? ORDER BY MAX(s.created),a.id""", (latest,))]


def record_error(key, message):
    with database() as db:
        db.execute("UPDATE accounts SET error=? WHERE id=? AND auto=1", (message[:350], key))
