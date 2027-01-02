"""Queue-backed screening execution, assessment, and persisted record queries."""

import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

from ..research.factor import evaluate_correlation, evaluate_factor
from ..research.lab import pinned_factors
from . import candidates as candidate_store, jobs, results
from .screening_plan import (
    DEFAULTS,
    STANDARD_SOURCE,
    _GATE_KEYS as _GATE_KEYS,
    _canonical as _canonical,
    _experiment_fingerprint as _experiment_fingerprint,
    _idea as _idea,
    _prior_experiments as _prior_experiments,
    _rank_key,
    _resolve_plan as _resolve_plan,
    _rules as _rules,
    _set_peer_fingerprints as _set_peer_fingerprints,
    _signal,
    _signal_identity as _signal_identity,
    _windows_overlap as _windows_overlap,
    check,
    prepare,
    resolve_source,
)

__all__ = [
    "DEFAULTS",
    "STANDARD_SOURCE",
    "check",
    "execute",
    "prepare",
    "records",
    "resolve_source",
]


def records(job=None):
    with jobs.database() as db:
        query = f"""SELECT id,created,label,status,stage,progress,error,seconds,
                   CASE WHEN json_type(payload,'$.daily')='object' THEN {jobs.RESEARCH_DAY} END AS research_day,
                   json_extract(payload,'$.screen') AS plan,result FROM jobs JOIN screens ON job=id"""
        if job is not None:
            row = db.execute(query + " WHERE id=?", (job,)).fetchone()
            if not row:
                raise FileNotFoundError
            return _record(row, True)
        return [_record(row, False) for row in db.execute(query + " ORDER BY jobs.rowid DESC")]


def _record(row, full):
    data = dict(row)
    plan = json.loads(data.pop("plan"))
    if data["research_day"]:
        data["market_end"] = plan["windows"][-1]["actual_end"]
    items = json.loads(data.pop("result") or "[]")
    data.update(total=len(plan["items"]), passed=sum(t["status"] == "passed" for t in items),
                rejected=sum(t["status"] == "rejected" for t in items),
                failed=sum(t["status"] == "failed" for t in items),
                universe=plan["case"]["portfolio"]["universe"], holdout=plan["rules"]["holdout"])
    if full:
        cids = [item["candidate_id"] for item in [*items, *plan.get("items", [])] if item.get("candidate_id")]
        states = candidate_store.states_for_ids(cids) if cids else {}
        for item in items:
            if item.get("run") and not (results.RUNS / item["run"] / "manifest.json").is_file():
                item["removed"] = True
            if item.get("candidate_id") in states:
                item["candidate_state"] = states[item["candidate_id"]]
        for item in plan.get("items", []):
            if item.get("candidate_id") in states:
                item["candidate_state"] = states[item["candidate_id"]]
        if data["status"] in ("failed", "cancelled"):
            for item in items:
                if item["status"] in ("running", "pending", "waiting"):
                    item.update(status="interrupted", reason="任务已取消" if data["status"] == "cancelled" else "任务中断")
        data.update(plan=plan, items=items)
    return data


def _test_factor(data, item, plan, windows):
    rules = plan["rules"]
    horizon = rules["horizon"]
    tests = item["tests"] = []
    for i, window in enumerate(windows, 1):
        result = evaluate_factor(data, key=item["key"], params=item["params"], horizons=[horizon],
                                 universe=plan["case"]["portfolio"]["universe"],
                                 start=window["actual_start"], end=window["signal_end"])
        h = result["results"][str(horizon)]
        tests.append(dict(days=h["evaluated_days"], coverage=h["paired_valid_ratio"],
                          rank_ic=h["rank_ic_mean"], win_rate=h["rank_ic_positive_ratio"]))
        for field, label in (("coverage", "样本覆盖率"), ("rank_ic", "Rank IC"), ("win_rate", "Rank IC 胜率")):
            value = tests[-1][field]
            if value is None:
                raise ValueError(f"第 {i} 段无法计算{label}")
            if value < rules[field]:
                return f"第 {i} 段 {label} 为 {value:.4f}，低于 {rules[field]:g}" if field == "rank_ic" else (
                    f"第 {i} 段 {label} 为 {value:.2%}，低于 {rules[field]:.2%}")
    item["score"] = mean(t["rank_ic"] for t in tests)


def _deduplicate(data, items, plan, windows):
    """Prefer higher mean Rank IC. A discarded item cannot block later items."""
    ordered = sorted(items, key=lambda x: (-x["score"], _rank_key(x)))
    if len(items) < 2:
        return ordered
    signals = [dict(key=t["key"], params=t["params"]) for t in ordered]
    threshold = plan["rules"]["correlation"]
    matrices = [evaluate_correlation(data, items=signals, universe=plan["case"]["portfolio"]["universe"],
                                     start=w["actual_start"], end=w["actual_end"],
                                     threshold=threshold)["rank_corr"] for w in windows]
    kept = []
    for i, item in enumerate(ordered):
        item["correlations"] = []
        for j in kept:
            values = [matrix[i][j] for matrix in matrices]
            peer = ordered[j]["title"]
            item["correlations"].append(dict(peer=peer, values=values))
            if None in values:
                item.update(status="failed", reason=f"与{peer}缺少有效相关性样本")
                break
            corr = mean(values)
            if abs(corr) >= threshold:
                item.update(status="rejected", reason=f"与{peer}的平均排名相关性为 {corr:+.4f}，达到去重阈值")
                break
        else:
            kept.append(i)
    return [ordered[i] for i in kept]


def _assess(item, plan):
    run = item["run"]
    rules = plan["rules"]
    _, config, manifest = results.load(run)
    base = config["batch"]["baseline"]
    windows = config["periods"]
    n = len(windows) - int(rules["holdout"])
    cases = manifest["cases"]
    metrics = [p["metrics"] for p in cases[base]["periods"][:n]]
    item["returns"] = metrics
    item["wins"] = sum(m["excess_return"] > 0 for m in metrics)
    item["worst_drawdown"] = min(m["max_drawdown"] for m in metrics)
    if item["wins"] < rules["wins"]:
        return "跑赢基准的区间数不足"
    if item["worst_drawdown"] < -rules["drawdown"]:
        return "最大回撤超限"
    item["stage"] = "稳健性检查"
    item["attempts"].append("稳健性检查")
    losses = []
    for scenario, part in zip(config["batch"]["plan"], manifest["stress"], strict=True):
        original = metrics[scenario["period"] - 1]
        losses.append(original["net_return"] - part["metrics"]["net_return"])
    item["stress_loss"] = max(0, *losses)
    if item["stress_loss"] > rules["stress_loss"]:
        return "手续费或滑点翻倍后净收益降幅超限"
    if rules["neighbors"]:
        neighbors = [mean(p["metrics"]["net_return"] for p in c["periods"][:n])
                     for k, c in cases.items() if k != base]
        item["neighbors"] = neighbors
        if sum(v > 0 for v in neighbors) <= len(neighbors) / 2:
            return "平均净收益为正的相邻持股数组合未过半"
    if rules["holdout"]:
        item["stage"] = "样本外验证"
        item["attempts"].append("样本外验证")
        prior = results.robustness_details(run)
        item["prior"] = prior["prior"]
        item["unknown_source"] = prior.get("unknown_source", False)
        choice = dict(key=base, reason="自动筛选通过样本内规则与稳健性检查，锁定提交时的原始持股数")
        selected = results.robustness_details(run, choice)
        item["validation"] = selected["validation"]["metrics"]
        if item["validation"]["excess_return"] <= 0:
            return "样本外未跑赢基准"
        if item["validation"]["max_drawdown"] < -rules["drawdown"]:
            return "样本外最大回撤超限"


def execute(job, payload, progress):
    with pinned_factors(payload["definitions"]):
        _execute(job, payload, progress)


def _execute(job, payload, progress):
    plan = payload["screen"]
    data = Path(payload["data"])
    rules = plan["rules"]
    windows = [w for w in plan["windows"] if "signal_end" in w]
    items = [dict(c, status="pending", stage="等待检验", attempts=[]) for c in plan["items"]]

    def save(active=None, done=False):
        with jobs.database() as db:
            db.execute("UPDATE screens SET result=?,active_run=?,done=? WHERE job=?",
                       (json.dumps(items, ensure_ascii=False, allow_nan=False), active, done, job))

    for i, item in enumerate(items):
        item.update(status="running", stage="单因子检验")
        item["attempts"].append("单因子检验")
        save()
        progress(None, f"单因子检验 {i + 1}/{len(items)} · {item['title']}", 30*i//len(items))
        try:
            reason = _test_factor(data, item, plan, windows)
            if reason:
                item.update(status="rejected", reason=reason)
            else:
                item.update(stage="等待去重", status="waiting")
        except Exception as exc:
            item.update(status="failed", reason=str(exc)[:400])
    progress(None, "相关性去重", 30)
    eligible = [t for t in items if t["status"] == "waiting"]
    for item in eligible:
        item["stage"] = "相关性去重"
        item["attempts"].append("相关性去重")
    save()
    try:
        kept = _deduplicate(data, eligible, plan, windows)
    except Exception as exc:
        for item in eligible:
            item.update(status="failed", reason=str(exc)[:400])
        kept = []
    for item in kept:
        item.update(stage="等待回测")
    save()
    for i, item in enumerate(kept):
        run = datetime.now(timezone.utc).strftime("backtest-%Y%m%dT%H%M%S%fZ")
        item.update(stage="分段回测", status="running", run=run)
        item["attempts"].append("分段回测")
        save(active=run)
        counts = plan["counts"]
        case = dict(plan["case"], strategies=[_signal(item, counts[0])])
        batch = dict(grid={"0.count": counts} if rules["neighbors"] else {},
                     stress=dict(fees=True, slippage=True), study=payload["name"],
                     source="" if plan["source"] == STANDARD_SOURCE else plan["source"], holdout=rules["holdout"])
        request = dict(name=f"{payload['name']} · {item['title']}"[:80], data=str(data),
                       config=dict(version=1, cases=dict(candidate=case)), batch=batch,
                       periods=[dict(start=w["start"], end=w["end"]) for w in plan["windows"]],
                       **{k: plan[k] for k in ("cash", "benchmark", "trading")})

        def update(_, stage, pct, item=item, i=i):
            progress(None, f"{item['title']} · {stage}", 40 + int(59*(i+pct/100)/len(kept)))

        try:
            update(None, "准备回测", 0)
            jobs.run_backtest(request, run, update)
            reason = _assess(item, plan)
            if reason:
                item.update(status="rejected", reason=reason)
            else:
                item.update(status="passed", stage="通过", reason="样本外通过" if rules["holdout"] else "样本内通过")
        except Exception as exc:
            item.update(status="failed", reason=str(exc)[:400])
            if not (Path("runs") / run / "manifest.json").is_file():
                item.pop("run")
        save()
    if all(t["status"] == "failed" for t in items):
        raise ValueError("所有因子计算失败，请查看筛选详情")
    save(done=True)
