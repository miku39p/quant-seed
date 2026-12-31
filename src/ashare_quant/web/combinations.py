"""Search frozen, compatible strategies in sample and validate only the locked winner."""

import json
from datetime import date
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from ..config import parse_config
from ..periods import resolve_periods
from ..quality import benchmark_windows, calendar
from ..research import lab
from ..risk import signal_risk_history
from ..storage import dump_json
from . import candidates, jobs

MAX_POOL = 12
MAX_TESTS = 100
METRICS = ("net_return", "max_drawdown", "sharpe_ratio", "average_daily_turnover")
DEFAULTS = dict(size=2, limit=20, correlation=.8, method="equal", cap=100,
                min_return=0, max_drawdown=.25)


def _json(obj):
    return dump_json(obj, sort_keys=True, compact=False)


def _template_key(value):
    """Match equivalent numbers from standard and archived templates without rounding."""
    if isinstance(value, dict):
        return frozenset((k, _template_key(v)) for k, v in value.items())
    if isinstance(value, list):
        return tuple(map(_template_key, value))
    if isinstance(value, bool):
        return (bool, value)  # Keep flags distinct from numeric 0 and 1.
    return value


def catalog():
    """Only expose the most recent matching pass per candidate and execution template."""
    groups = {}
    for c in candidates.listing("admitted", include_runs=True):
        # A later re-screen over older dates cannot erase previously observed data.
        ends = [w["actual_end"] for r in c["runs"] if r["expression"] == c["expression"]
                and r["job_status"] == "success" for w in (r["windows"] or [])]
        seen = set()
        for r in c["runs"]:
            if (r["job_status"] != "success" or r["status"] != "passed"
                    or r["expression"] != c["expression"] or not r["windows"] or not r["template"]):
                continue
            template = dict(r["template"])
            count = template.pop("count")
            key = _template_key(template)
            if key in seen:
                continue
            seen.add(key)
            group = groups.setdefault(key, dict(template=template, members=[]))
            member = dict(id=c["id"], title=c["title"], key=c["factor_key"], expression=c["expression"],
                          job=r["job"], count=count, end=max(ends), holdout=r["holdout"])
            member["ref"] = jobs.screen_request_hash([template, member])
            member["warmup"] = max(c["warmup"], signal_risk_history(template["case"].get("signal_risk")))
            group["members"].append(member)
    return sorted(groups.values(), key=lambda g: -len(g["members"]))


def settings(raw, n):
    if not isinstance(raw, dict) or raw.keys() - DEFAULTS.keys():
        raise ValueError("组合设置无效")
    rules = DEFAULTS | raw
    for key, low, high in (("size", 2, min(8, n)), ("limit", 1, MAX_TESTS), ("cap", 1, 100)):
        if type(rules[key]) is not int or not low <= rules[key] <= high:
            raise ValueError(f"{key} 应为 {low} 到 {high} 的整数")
    for key, low, high in (("correlation", 0, 1), ("max_drawdown", 0, 1), ("min_return", -1, 10)):
        if type(rules[key]) not in (int, float) or not low <= rules[key] <= high:
            raise ValueError("相关系数、收益或回撤阈值超出范围")
    if rules["method"] not in ("equal", "grid", "minimum_variance", "inverse_volatility"):
        raise ValueError("请选择有效的资金分配方式")
    if rules["cap"] * rules["size"] < 100:
        raise ValueError("单策略权重上限太低，无法分配全部资金")
    if rules["method"] in ("minimum_variance", "inverse_volatility"):
        # A model weight may reach one. Bound the blend even on future paper dates.
        k = rules["size"]
        rules["strength"] = min(80, (rules["cap"] * k - 100) // (k - 1))
        if not rules["strength"]:
            raise ValueError("权重上限不允许动态调整，请提高上限或选择等权")
    return rules


def prepare(body, data):
    if not isinstance(body, dict) or set(body) != {"name", "members", "periods", "rules"}:
        raise ValueError("请填写组合名称、候选、区间和筛选设置")
    name, refs = body["name"], body["members"]
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60 or any(ord(c) < 32 for c in name):
        raise ValueError("组合名称须为 1 至 60 个字符的单行文本")
    if (not isinstance(refs, list) or not 2 <= len(refs) <= MAX_POOL
            or not all(isinstance(r, str) for r in refs) or len(set(refs)) != len(refs)):
        raise ValueError(f"请选择 2 至 {MAX_POOL} 个不同的候选策略")
    for group in catalog():
        members = [m for m in group["members"] if m["ref"] in refs]
        if len(members) == len(refs):
            break
    else:
        raise ValueError("候选已变化或交易条件不同，请刷新后重新选择")
    members.sort(key=lambda m: m["id"])
    template = group["template"]
    rules = settings(body["rules"], len(members))
    windows = resolve_periods(data, body["periods"])
    if len(windows) != 2 or windows[0]["trading_days"] < 3 or windows[1]["trading_days"] < 2:
        raise ValueError("需要样本内和样本外两个区间，分别至少 3 和 2 个交易日")
    if windows[1]["actual_start"] <= max(windows[0]["actual_end"], *(m["end"] for m in members)):
        raise ValueError("样本外区间必须晚于样本内区间和所有入选策略的原筛选区间")
    if calendar(data).index(windows[0]["actual_start"]) <= max(m["warmup"] for m in members):
        raise ValueError("样本内首次交易前没有足够的信号预热期，请延后起始日")
    benchmark_windows(data, template["benchmark"], windows)
    definitions = {}
    for member in members:
        record = lab.find_factor(member["key"])
        if not record or record["expression"] != member["expression"]:
            raise ValueError("入库公式已变化，请重新选择")
        definitions[member["key"]] = record
        member["params"] = {k: v["default"] for k, v in record["parameters"].items()}
    plan = dict(template=template, members=members, windows=windows, rules=rules, snapshot=data.resolve().name)
    return dict(name=name.strip(), data=str(data.resolve()), combination=plan, definitions=definitions)


def _weights(rules):
    k, cap = rules["size"], rules["cap"]
    equal = (1 / k,) * k
    yield equal
    if rules["method"] == "grid":
        # Positive multiples of ten percentage points, nearest equal allocations first.
        options = []
        for cuts in combinations(range(1, 10), k - 1):
            w = tuple((b-a)/10 for a, b in zip((0, *cuts), (*cuts, 10)))
            if max(w) <= cap / 100 and w != equal:
                options.append(w)
        yield from sorted(options, key=lambda w: (sum(x*x for x in w), w))


def _rank(entries):
    """Equal-weight percentile ranks, ties share points. Higher drawdown (closer to zero) wins."""
    n = len(entries)
    for item in entries:
        item["score"] = 0.
    for metric in METRICS:
        sign = -1 if metric == "average_daily_turnover" else 1
        values = [sign * row["metrics"][metric] for row in entries]
        for item, value in zip(entries, values):
            better = sum(v < value for v in values)
            ties = values.count(value) - 1
            item["score"] += 25 * ((better + ties / 2) / (n - 1) if n > 1 else 1)
    entries.sort(key=lambda e: (-e["score"], -e["metrics"]["net_return"], e["ids"]))


def _case(plan, members, weights):
    spec = plan["template"]["case"]
    portfolio = dict(spec["portfolio"])
    rules = plan["rules"]
    if len(members) > 1 and "strength" in rules:
        portfolio["allocation"] = dict(method=rules["method"], window=60, strength=rules["strength"])
    strategies = [dict(name=m["key"], count=m["count"], params=m["params"], weight=w)
                  for m, w in zip(members, weights, strict=True)]
    return dict(spec, portfolio=portfolio, strategies=strategies)


def _period(payload, index):
    from ..paper_engine import prepare_replay_period

    plan = payload["combination"]
    window = plan["windows"][index]
    template = plan["template"]
    args = SimpleNamespace(data=Path(payload["data"]), cash=template["cash"], benchmark=template["benchmark"],
                           start=date.fromisoformat(window["actual_start"]),
                           end=date.fromisoformat(window["actual_end"]), **template["trading"])
    period = prepare_replay_period(args)
    return args, period.with_cache() if index == 0 else period


def _run(context, spec):
    from ..backtest import simulate
    from ..report import save_report

    args, period = context
    _, cases = parse_config(_json(dict(version=1, cases=dict(mix=spec))))
    case = cases["mix"]
    digest, daily, positions, strategy, parts, coverage = simulate(args, case, period)
    stats = save_report(None, "mix", case, args.cash, vars(args), daily, positions, strategy, parts, coverage)
    values = {k: stats[k] for k in (*METRICS, "benchmark_return", "fills", "fees")}
    values.update(inputs=digest, fallbacks=sum(bool(e["fallback"]) for e in strategy.allocations))
    nav = daily.account.to_numpy(dtype=float) / args.cash
    return values, nav / np.r_[1., nav[:-1]] - 1


def _save(job, result, done=False):
    with jobs.database() as db:
        db.execute("UPDATE combinations SET result=?,done=? WHERE job=?", (_json(result), done, job))


def _eligible(metrics):
    return metrics["fills"] and metrics["sharpe_ratio"] is not None


def _search(payload, result, progress):
    plan = payload["combination"]
    rules, members = plan["rules"], plan["members"]
    train = _period(payload, 0)
    series = {}
    for i, m in enumerate(members):
        progress(None, f"独立回测 {i+1}/{len(members)} · {m['title']}", 30*i//len(members))
        try:
            metrics, returns = _run(train, _case(plan, [m], [1]))
            if not _eligible(metrics) or not np.isfinite(returns).all() or np.std(returns) < 1e-14:
                raise ValueError("无成交或收益波动不足")
            series[m["id"]] = returns
            result["solo"].append(dict(ids=[m["id"]], metrics=metrics))
        except (ValueError, ArithmeticError) as exc:
            result["excluded"].append(dict(ids=[m["id"]], reason=str(exc)[:300]))
    pairs = {}
    for a, b in combinations(series, 2):
        corr = float(np.corrcoef(series[a], series[b])[0, 1])
        if not np.isfinite(corr):
            raise ValueError("候选的收益相关系数无法计算，请检查收益序列")
        pairs[a, b] = corr
        result["pairs"].append(dict(ids=[a, b], correlation=corr, excluded=abs(corr) > rules["correlation"]))
    pool = []
    for ids in combinations(series, rules["size"]):
        worst = max(abs(pairs[p]) for p in combinations(ids, 2))
        if worst <= rules["correlation"]:
            pool.append((worst, ids))
    pool.sort()
    options = list(_weights(rules))
    result["available"] = len(pool) * len(options)
    total = min(result["available"], rules["limit"])
    by_id = {m["id"]: m for m in members}
    for weights in options:
        if len(result["ranking"]) + len(result["failed"]) >= total:
            break
        for worst, ids in pool:
            i = len(result["ranking"]) + len(result["failed"])
            if i >= total:
                break
            progress(None, f"样本内组合回测 {i+1}/{total}", 30 + 60*i//total)
            spec = _case(plan, [by_id[k] for k in ids], weights)
            item = dict(ids=list(ids), weights=list(weights), correlation=worst)
            try:
                metrics, _ = _run(train, spec)
                if not _eligible(metrics):
                    raise ValueError("无成交或夏普比率无效")
                result["ranking"].append(dict(item, metrics=metrics))
            except (ValueError, ArithmeticError) as exc:
                result["failed"].append(dict(item, reason=str(exc)[:300]))
    _rank(result["ranking"])
    if result["ranking"]:
        winner = result["ranking"][0]
        result["winner"] = _case(plan, [by_id[k] for k in winner["ids"]], winner["weights"])


def execute(job, payload, progress):
    result = dict(solo=[], excluded=[], pairs=[], ranking=[], failed=[], winner=None, validation=None)
    with lab.pinned_factors(payload["definitions"]):
        _search(payload, result, progress)
        if result["winner"]:
            _save(job, result)  # Persist the locked selection before loading validation prices.
            progress(None, "已锁定第一名，进行样本外验证", 92)
            validation = _period(payload, 1)
            metrics, returns = _run(validation, result["winner"])
            rules = payload["combination"]["rules"]
            passed = bool(metrics["fills"] and metrics["net_return"] >= rules["min_return"]
                          and -metrics["max_drawdown"] <= rules["max_drawdown"])
            period = validation[1]
            result["validation"] = dict(
                metrics=metrics, passed=passed, dates=period.days.strftime("%Y-%m-%d").tolist(),
                nav=np.cumprod(1 + returns).tolist(),
                benchmark_nav=(1 + period.benchmark).cumprod().tolist())
        _save(job, result, done=True)


def records(job=None):
    with jobs.database() as db:
        sql = """SELECT j.id,j.created,j.label,j.status,j.progress,j.stage,j.error,
                 json_extract(j.payload,'$.combination.snapshot') AS snapshot"""
        if job:
            sql += ",json_extract(j.payload,'$.combination') AS plan,c.result"
        sql += " FROM jobs j JOIN combinations c ON c.job=j.id"
        if not job:
            return [dict(r) for r in db.execute(sql + " ORDER BY j.rowid DESC")]
        row = db.execute(sql + " WHERE j.id=?", (job,)).fetchone()
    if not row:
        raise FileNotFoundError
    return dict(dict(row), plan=json.loads(row["plan"]), result=json.loads(row["result"] or "null"))


def promotion(job):
    with jobs.database() as db:
        row = db.execute("""SELECT payload,result FROM jobs j JOIN combinations c ON j.id=c.job
                            WHERE j.id=? AND j.status='success' AND c.done=1""", (job,)).fetchone()
    if not row:
        raise ValueError("请先完成组合研究")
    payload, result = json.loads(row["payload"]), json.loads(row["result"])
    if not (result["validation"] or {}).get("passed"):
        raise ValueError("只有样本外验证通过的组合可以启动跟踪")
    plan = payload["combination"]
    template = plan["template"]
    winner = result["winner"]
    ids = result["ranking"][0]["ids"]
    source = dict(kind="combination", job=job, label=payload["name"], snapshot=plan["snapshot"],
                  holdout=True, end=plan["windows"][1]["actual_end"],
                  members=[m for m in plan["members"] if m["id"] in ids])
    spec = dict(winner, cash=template["cash"], trading=template["trading"], source=source,
                definitions={s["name"]: payload["definitions"][s["name"]] for s in winner["strategies"]})
    return payload["name"], spec, template["benchmark"]
