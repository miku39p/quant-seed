"""Scheduled stock-selection records backed by completed backtest cases."""

import json
import math
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from . import run_store
from .cleanup import archive_lock
from .config import TRADING_DEFAULTS, UNIVERSES, _trading_value, parse_config
from .data import manager
from .quality import calendar
from .runtime import Busy, engine_lock
from .storage import SQLITE_MAX_INT, create_schema, dump_json, migrate, preserve_legacy, sqlite_database, utc_now

DATABASE = Path("state/signal-tracks.db")
EVENT_PAGE_SIZE = 25
SCHEMA_VERSION = 3
SCHEMA = """
            CREATE TABLE IF NOT EXISTS tracks (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, case_key TEXT NOT NULL,
                name TEXT NOT NULL, spec TEXT NOT NULL, start TEXT NOT NULL,
                auto INTEGER NOT NULL DEFAULT 0, error TEXT,
                UNIQUE(run_id,case_key,start));
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, track_id INTEGER NOT NULL REFERENCES tracks ON DELETE CASCADE,
                day TEXT NOT NULL, snapshot TEXT NOT NULL, created TEXT NOT NULL, result TEXT NOT NULL,
                UNIQUE(track_id,day));
            CREATE INDEX IF NOT EXISTS tracks_auto ON tracks(auto);
            CREATE INDEX IF NOT EXISTS events_track_id_id ON events(track_id,id);
"""


def _upgrade(db, version):
    preserve_legacy(db, ("events", "tracks"))
    create_schema(db, SCHEMA)


@contextmanager
def database():
    with sqlite_database(DATABASE, foreign_keys=True) as db:
        migrate(db, SCHEMA_VERSION, _upgrade)
        yield db


def _json(value):
    return dump_json(value, sort_keys=True, compact=False)


def source_name(root, config):
    notes = run_store.read(root, "notes.json") if (root / "notes.json").is_file() else {}
    if notes.get("name"):
        return notes["name"]
    cases = list((config.get("batch", {}).get("base") or config["cases"]).values())
    pools = {case["portfolio"]["universe"] for case in cases}
    if len(pools) > 1:
        return "跨股票池 · 方案对比"
    pool = UNIVERSES[next(iter(pools))]
    if len(cases) > 1:
        return f"{pool} · 方案对比"
    models = cases[0]["strategies"]
    if len(models) > 1:
        return f"{pool} · 组合策略"
    name = models[0]["name"]
    try:
        from .research.lab import display_signal, load_signal

        title = display_signal(name, load_signal(name).parameters)["title"]
    except (AttributeError, ImportError, ValueError):
        title = name
    return f"{pool} · {title if len(title) <= 8 else title[:7] + '…'}"


def _case_source(root, config, manifest, key):
    state = manifest["cases"].get(key, {})
    if manifest.get("status") not in ("success", "incomplete") or state.get("status") != "success":
        raise FileNotFoundError("回测方案已删除或未成功完成")
    if manifest.get("batch"):
        if not state.get("periods") or any(part.get("status") != "success" or not part.get("metrics")
                                           for part in state["periods"]):
            raise FileNotFoundError("批量回测组合尚未通过")
    else:
        case_dir = run_store.folder(root, key)
        for label in (f"p{i}" for i in range(1, len(config.get("periods", [])) + 1)):
            run_store.child(run_store.child(case_dir, label), "metrics.json")
        if "periods" not in config:
            run_store.child(case_dir, "metrics.json")
    case = config["cases"][key]
    cash = config["cash"]
    if type(cash) not in (int, float) or not math.isfinite(cash) or cash <= 0:
        raise ValueError("回测初始资金无效")
    trading = {name: _trading_value(name, config[name], f"回测档案 {name}") for name in TRADING_DEFAULTS}
    spec = dict(portfolio=case["portfolio"], strategies=case["strategies"], cash=cash, trading=trading)
    if case.get("signal_risk"):
        spec["signal_risk"] = case["signal_risk"]
    if case.get("account_risk"):
        spec["account_risk"] = case["account_risk"]
    return dict(run_id=config["run_id"], case_key=key, spec=spec)


def case_label(config, manifest, key):
    """Sub-case label for runs holding several cases; empty for a single-case run."""
    if manifest.get("batch"):
        return f"第 {key[1:]} 组"
    return key if len(config["cases"]) > 1 else ""


def case_name(root, config, manifest, key):
    name = source_name(root, config)
    label = case_label(config, manifest, key)
    return f"{name} · {label}" if label else name


def _signals_known(spec):
    from .research.lab import known_signal

    return all(isinstance(s, dict) and known_signal(s.get("name")) for s in spec.get("strategies", ()))


def _source(run_id, case_key):
    if not isinstance(run_id, str) or not isinstance(case_key, str) or not run_store.CASE.fullmatch(case_key):
        raise ValueError("请选择已完成的回测方案")
    root, config, manifest = run_store.load(run_id)
    item = _case_source(root, config, manifest, case_key)
    if not _signals_known(item["spec"]):
        raise ValueError("回测方案包含未入库或已删除的评分信号")
    return dict(item, name=case_name(root, config, manifest, case_key))


def _sources():
    options = []
    if run_store.RUNS.is_dir() and not run_store.RUNS.is_symlink():
        for path in sorted(run_store.RUNS.iterdir(), reverse=True):
            try:
                root, config, manifest = run_store.load(path.name)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            for key in config["cases"]:
                try:
                    option = _case_source(root, config, manifest, key)
                    if not _signals_known(option["spec"]):
                        continue
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    continue
                kind = "batch" if manifest.get("batch") else "periods" if "periods" in config else "case"
                options.append(dict(option, name=case_name(root, config, manifest, key), kind=kind,
                                    start=config.get("actual_start"), end=config.get("actual_end")))
    return options


def _track(db, key):
    row = db.execute("SELECT * FROM tracks WHERE id=?", (key,)).fetchone()
    if row is None:
        raise FileNotFoundError("信号记录已删除")
    return row


def _latest(db, key):
    return db.execute("SELECT id,track_id,day,snapshot,created FROM events WHERE track_id=? "
                      "ORDER BY day DESC LIMIT 1", (key,)).fetchone()


def _calendar(data):
    if not (data / "calendars/day.txt").is_file():
        return [], []
    days = calendar(data)
    path = data / "calendars/day_future.txt"
    future = path.read_text().split() if path.is_file() else []
    try:
        valid = future[:len(days)] == days and all(
            prev < item and date.fromisoformat(item).isoformat() == item
            for prev, item in zip(future[len(days) - 1:], future[len(days):]))
    except ValueError:
        valid = False
    return days, future if valid else days


def _due_days(db, key, start, interval, days, schedule, *, day_set=None, schedule_index=None):
    """Scheduled signal days from start onwards not yet archived, split into due days and next date."""
    if not days:
        return [], None
    if day_set is None:
        day_set = set(days)
    if schedule_index is None:
        schedule_index = {d: i for i, d in enumerate(schedule)}
    if start not in day_set or start not in schedule_index:
        return [], None
    existing = {row[0] for row in db.execute("SELECT day FROM events WHERE track_id=?", (key,)).fetchall()}
    planned = schedule[schedule_index[start]::interval]
    missing = [day for day in planned if day not in existing]
    due = [day for day in missing if day <= days[-1]]
    return due, missing[0] if missing else None


def _metadata(row):
    return {key: row[key] for key in ("id", "track_id", "day", "snapshot", "created")}


def _refresh_source(db, row):
    if row["run_id"].startswith("tracking-"):
        return row["name"], "ready"
    try:
        source = _source(row["run_id"], row["case_key"])
    except FileNotFoundError:
        db.execute("UPDATE tracks SET auto=0 WHERE id=? AND auto=1", (row["id"],))
        return row["name"], "deleted"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        db.execute("UPDATE tracks SET auto=0 WHERE id=? AND auto=1", (row["id"],))
        return row["name"], "invalid"
    name = source["name"]
    if name != row["name"]:
        db.execute("UPDATE tracks SET name=? WHERE id=?", (name, row["id"]))
    if source["spec"] != json.loads(row["spec"]):
        db.execute("UPDATE tracks SET auto=0 WHERE id=? AND auto=1", (row["id"],))
        return name, "changed"
    return name, "ready"


def _summary(db, row, days, schedule, *, day_set=None, schedule_index=None):
    spec = json.loads(row["spec"])
    latest = _latest(db, row["id"])
    name, status = _refresh_source(db, row)
    due, next_date = _due_days(
        db, row["id"], row["start"], spec["portfolio"]["interval"], days, schedule,
        day_set=day_set, schedule_index=schedule_index,
    ) if status == "ready" else ([], None)
    return dict(id=row["id"], run_id=row["run_id"], case_key=row["case_key"], name=name,
                status=status, error=row["error"],
                start=row["start"], spec=spec, last=_metadata(latest) if latest else None,
                next_date=next_date, pending_count=len(due))


def overview(data, *, include_sources=True):
    days, schedule = _calendar(data)
    day_set = set(days)
    schedule_index = {d: i for i, d in enumerate(schedule)}
    with archive_lock():
        records = []
        if DATABASE.is_file():
            with database() as db:
                records = [_summary(db, row, days, schedule, day_set=day_set, schedule_index=schedule_index)
                           for row in db.execute("SELECT * FROM tracks ORDER BY id DESC").fetchall()]
        if not include_sources:
            return dict(records=records)
        sources = _sources()
    return dict(records=records, sources=sources, snapshot=data.resolve().name, universes=UNIVERSES,
                first=days[0] if days else None, latest=days[-1] if days else None)


def _generate(data, spec, key, start):
    """Pure, capital-free signal. Share counts belong to the accounts that follow it."""
    from .signals import generate_signals

    case_doc = dict(portfolio=spec["portfolio"], strategies=spec["strategies"])
    if spec.get("signal_risk"):
        case_doc["signal_risk"] = spec["signal_risk"]
    from .research.lab import pinned_factors

    with pinned_factors(spec.get("definitions")):
        _, cases = parse_config(_json(dict(version=1, cases={key: case_doc})))
        return generate_signals(data, requested_date=start, pure=True, trading_overrides=spec["trading"],
                                backtest_case=(cases[key], key))


def _save(db, key, result, *, attached=False):
    table = "signals.events" if attached else "main.events"
    db.execute(f"INSERT OR IGNORE INTO {table}(track_id,day,snapshot,created,result) VALUES (?,?,?,?,?)", (
        key, result["signal_date"], result["snapshot"], utc_now(), _json(result)))
    row = db.execute(f"SELECT id,track_id,day,snapshot,created FROM {table} WHERE track_id=? AND day=?",
                     (key, result["signal_date"])).fetchone()
    return _metadata(row)


def create(data, *, run_id, case_key, start):
    days, schedule = _calendar(data)
    if not isinstance(start, str) or start not in days:
        raise ValueError("信号开始日期必须是已有行情的交易日")
    with archive_lock(), database() as db:
        source = _source(run_id, case_key)
        existing = db.execute("SELECT * FROM tracks WHERE run_id=? AND case_key=? AND start=? ORDER BY id LIMIT 1",
                              (run_id, case_key, start)).fetchone()
        if existing:
            return _summary(db, existing, days, schedule)
    result = _generate(data, source["spec"], case_key, start)
    with archive_lock(), database() as db:
        current = _source(run_id, case_key)
        if current["spec"] != source["spec"]:
            raise Busy("回测方案已变化，请刷新后重试")
        key = db.execute("INSERT INTO tracks(run_id,case_key,name,spec,start) VALUES (?,?,?,?,?)",
                         (run_id, case_key, current["name"], _json(source["spec"]), start)).lastrowid
        _save(db, key, result)
        return _summary(db, _track(db, key), days, schedule)


def delete(key):
    with archive_lock(), database() as db:
        from . import paper
        db.execute("BEGIN IMMEDIATE")
        _track(db, key)
        if paper.DATABASE.is_file():
            with sqlite_database(paper.DATABASE) as desk:
                if desk.execute("PRAGMA user_version").fetchone()[0] >= 3 and desk.execute("""
                        SELECT 1 FROM bindings b WHERE b.track_id=? AND b.id=(
                            SELECT max(id) FROM bindings WHERE account_id=b.account_id)
                        LIMIT 1""", (key,)).fetchone():
                    raise ValueError("该信号正在用于模拟账户，请先切换信号或删除对应的跟踪账户")
        if not db.execute("DELETE FROM tracks WHERE id=?", (key,)).rowcount:
            raise FileNotFoundError("信号记录已删除")
    return dict(ok=True)


def renamed(run_id, name):
    # The archive lock is already held by the caller.
    if DATABASE.is_file():
        with database() as db:
            try:
                root, config, manifest = run_store.load(run_id)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                root = None
            for row in db.execute("SELECT id, case_key FROM tracks WHERE run_id=?", (run_id,)).fetchall():
                label = case_label(config, manifest, row["case_key"]) if root is not None else ""
                db.execute("UPDATE tracks SET name=? WHERE id=?", (f"{name} · {label}" if label else name, row["id"]))


def events(key, *, after=0):
    """A versioned, ordered feed for future delivery clients. Fetch full details by event ID."""
    if type(after) is not int or not 0 <= after <= SQLITE_MAX_INT:
        raise ValueError("无效的信号游标")
    with database() as db:
        _track(db, key)
        rows = db.execute("SELECT id,track_id,day,snapshot,created FROM events WHERE track_id=? AND id>? "
                          "ORDER BY id LIMIT ?", (key, after, EVENT_PAGE_SIZE + 1)).fetchall()
        items = [_metadata(row) for row in rows[:EVENT_PAGE_SIZE]]
    return dict(version=1, items=items, after=items[-1]["id"] if items else after, more=len(rows) > EVENT_PAGE_SIZE)


def detail(data, key, event_id=None):
    days, schedule = _calendar(data)
    schedule_index = {d: i for i, d in enumerate(schedule)}
    with archive_lock(), database() as db:
        track = _summary(db, _track(db, key), days, schedule, schedule_index=schedule_index)
        target_id = track["last"]["id"] if event_id is None and track["last"] else event_id
        event = db.execute("SELECT * FROM events WHERE track_id=? AND id=?", (key, target_id)).fetchone()
        if event is None:
            raise FileNotFoundError("找不到信号")
        history = [dict(row) for row in db.execute(
            "SELECT id,day FROM events WHERE track_id=? ORDER BY day DESC", (key,))]
        next_due = None
        if track["status"] == "ready" and days and track["start"] in schedule_index:
            planned = schedule[schedule_index[track["start"]]::track["spec"]["portfolio"]["interval"]]
            archived = {row["day"] for row in history}
            after = next((d for d in planned if d > event["day"]), None)
            if after is not None and after <= days[-1] and after not in archived:
                next_due = after
        return dict(version=1, track=track, signal=_metadata(event), history=history,
                    result=json.loads(event["result"]), snapshot=data.resolve().name,
                    latest=days[-1] if days else None, next_due=next_due)


def advance(data, key, *, single=False, day=None, limit=5):
    """Generate due signals for a track: a specific due day, one next signal, or up to limit per batch."""
    if type(single) is not bool:
        raise ValueError("推进方式无效")
    if day is not None and not isinstance(day, str):
        raise ValueError("信号日期无效")
    days, schedule = _calendar(data)
    day_set = set(days)
    schedule_index = {d: i for i, d in enumerate(schedule)}
    with archive_lock(), database() as db:
        row = _track(db, key)
        item = _summary(db, row, days, schedule, day_set=day_set, schedule_index=schedule_index)
        if item["status"] != "ready":
            raise ValueError("来源回测已删除或不可用")
        due, _ = _due_days(
            db, key, row["start"], item["spec"]["portfolio"]["interval"], days, schedule,
            day_set=day_set, schedule_index=schedule_index,
        )
    if day is not None:
        if day not in due:
            raise ValueError("该日期不是待生成的信号日")
        batch = [day]
    elif not due:
        return dict(generated=0, remaining=0, last=item["last"], latest_event=None, next_date=item["next_date"])
    else:
        batch = due[:1] if single else due[:limit]
    generated, latest_event = 0, None
    for target_day in batch:
        result = _generate(data, item["spec"], item["case_key"], target_day)
        with archive_lock(), database() as db:
            row = db.execute("SELECT * FROM tracks WHERE id=?", (key,)).fetchone()
            if row is None:
                raise FileNotFoundError("信号记录已删除")
            _, status = _refresh_source(db, row)
            if status != "ready":
                raise ValueError("来源回测已删除或不可用")
            latest_event = _save(db, key, result)
            db.execute("UPDATE tracks SET error=NULL WHERE id=?", (key,))
            generated += 1
    with archive_lock(), database() as db:
        updated = _summary(db, _track(db, key), days, schedule, day_set=day_set, schedule_index=schedule_index)
    return dict(generated=generated, remaining=updated["pending_count"], last=updated["last"],
                latest_event=latest_event, next_date=updated["next_date"])


def command(body, active):
    if not isinstance(body, dict):
        raise ValueError("无效的信号操作")
    args = dict(body)
    action = args.pop("action", None)
    if action == "create":
        if args.keys() - {"run_id", "case_key", "start", "snapshot"}:
            raise ValueError("信号的策略参数由回测方案决定，信号记录不绑定资金或持仓")
        if not {"run_id", "case_key", "start"} <= args.keys():
            raise ValueError("请选择回测方案并填写信号开始日期")
        with manager.lock("snapshot.lock", shared=True, wait=True), engine_lock():
            return create(active(args), **args)
    if type(args.get("key")) is int:
        if action == "delete" and args.keys() == {"key"}:
            return delete(**args)
        if action == "advance" and not (args.keys() - {"key", "single", "day", "snapshot"}):
            single = args.pop("single", False)
            day = args.pop("day", None)
            with manager.lock("snapshot.lock", shared=True, wait=True), engine_lock():
                return advance(active(args), key=args["key"], single=single, day=day)
    raise ValueError("无效的信号操作")


def bound_track(key):
    """Read a signal track for a paper account: identity, frozen spec, start and source status."""
    if type(key) is not int:
        raise ValueError("请选择要绑定的信号记录")
    if not DATABASE.is_file():
        raise FileNotFoundError("信号记录不存在，请先在每日选股生成信号")
    with archive_lock(), database() as db:
        row = db.execute("SELECT * FROM tracks WHERE id=?", (key,)).fetchone()
        if row is None:
            raise FileNotFoundError("信号记录不存在或已删除")
        name, status = _refresh_source(db, row)
        if status != "ready":
            raise ValueError("信号记录来源回测已删除或不可用")
        return dict(id=row["id"], name=name, status=status, start=row["start"], case_key=row["case_key"],
                    spec=json.loads(row["spec"]))


def track_choices():
    """Signal tracks offered when opening or rebinding a paper account."""
    if not DATABASE.is_file():
        return []
    with archive_lock(), database() as db:
        choices = []
        for row in db.execute("SELECT * FROM tracks ORDER BY id DESC").fetchall():
            name, status = _refresh_source(db, row)
            if status != "ready":
                continue
            spec = json.loads(row["spec"])
            choices.append(dict(id=row["id"], name=name, status=status, start=row["start"],
                                universe=spec["portfolio"]["universe"], exposure=spec["portfolio"]["exposure"],
                                interval=spec["portfolio"]["interval"], strategies=spec["strategies"],
                                allocation=spec["portfolio"].get("allocation"),
                                definitions=spec.get("definitions"),
                                signal_risk=spec.get("signal_risk"), account_risk=spec.get("account_risk")))
        return choices


def source_reference(track_id):
    """Return the archived backtest destination for a track, if it still exists."""
    if not DATABASE.is_file():
        return dict(available=False)
    with archive_lock(), database() as db:
        row = db.execute("SELECT run_id,case_key FROM tracks WHERE id=?", (track_id,)).fetchone()
    if row is None:
        return dict(available=False)
    if row["run_id"].startswith("tracking-"):
        return dict(available=False)
    reference = dict(run_id=row["run_id"], case_key=row["case_key"], available=False)
    try:
        root, config, manifest = run_store.load(row["run_id"])
        _case_source(root, config, manifest, row["case_key"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return reference
    reference["available"] = True
    reference["kind"] = "batch" if manifest.get("batch") else "periods" if "periods" in config else "case"
    return reference


def stored_signal(key, day):
    """Return the archived signal for a track day, or None."""
    if not DATABASE.is_file():
        return None
    with database() as db:
        row = db.execute("SELECT result FROM events WHERE track_id=? AND day=?", (key, day)).fetchone()
    if row is None:
        return None
    result = json.loads(row["result"])
    return result


def ensure_signal(data, key, day):
    """Return the archived signal, asking this track to generate and save it when missing."""
    stored = stored_signal(key, day)
    if stored is not None:
        return stored
    advance(data, key, day=day)
    stored = stored_signal(key, day)
    if stored is None:
        raise ValueError(f"信号记录未能生成 {day} 的信号")
    return stored
