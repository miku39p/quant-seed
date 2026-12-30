"""Queue-backed screening of existing scores with fixed, auditable selection rules."""

import json
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from statistics import mean

from .. import trials
from ..batch import MAX_ACCOUNTS
from ..config import DEFAULT_BENCHMARK, TRADING_DEFAULTS, benchmark_code, parse_config
from ..periods import PeriodError, resolve_periods
from ..quality import benchmark_windows, calendar
from ..research.factor import MAX_CORR_ITEMS, evaluate_correlation, evaluate_factor
from ..research.lab import compile_factor, display_signal, find_factor, load_signal, pinned_factors
from ..research.labels import parse_horizons
from ..research.params import resolve_parameters
from . import candidates as candidate_store, jobs, results, signal_tracks

# Fractions are stored unscaled. The web form converts percentage inputs once.
DEFAULTS = dict(horizon=5, coverage=.9, rank_ic=.02, win_rate=.52, correlation=.7,
                drawdown=.2, wins=1, stress_loss=.05, neighbors=False, holdout=False)
_GATE_KEYS = ("coverage", "rank_ic", "win_rate", "correlation", "drawdown", "wins", "stress_loss", "neighbors")


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def _rules(raw, count):
    if not isinstance(raw, dict) or raw.keys() - DEFAULTS.keys():
        raise ValueError("筛选规则无效")
    rules = DEFAULTS | raw
    for key in ("holdout", "neighbors"):
        if type(rules[key]) is not bool:
            raise ValueError("验证和相邻持股数设置无效")
    parse_horizons([rules["horizon"]])
    n = count - int(rules["holdout"])
    if n < 1:
        raise ValueError("请保留至少一段样本内区间")
    if type(rules["wins"]) is not int or not 0 <= rules["wins"] <= n:
        raise ValueError(f"最低跑赢段数应为 0 至 {n} 的整数")
    for key in ("coverage", "rank_ic", "win_rate", "correlation", "drawdown", "stress_loss"):
        lower = -1 if key == "rank_ic" else 0
        if type(rules[key]) not in (int, float) or not lower <= rules[key] <= 1:
            raise ValueError("筛选阈值超出范围")
    if not rules["correlation"]:
        raise ValueError("高相关阈值必须大于 0")
    return rules


def _idea(value):
    """Keep the original suggestion as a note, separate from executable parameters."""
    limits = {"model": 100, "goal": 500, "reason": 140, "failure": 140}
    required = set(limits) | {"demo", "generated"}
    if (not isinstance(value, dict) or set(value) - {"source"} != required
            or any(type(value[k]) is not bool for k in ("demo", "generated"))
            or any(not isinstance(value[k], str) or not 1 <= len(value[k].strip()) <= n
                   for k, n in limits.items())):
        raise ValueError("因子建议说明无效")
    cleaned = {k: v.strip() if k in limits else v for k, v in value.items() if k in required}
    if "source" in value:
        if value["source"] not in candidate_store.SOURCES:
            raise ValueError("因子建议来源无效")
        cleaned["source"] = value["source"]
    return cleaned


def _signal(item, count):
    return dict(name=item["key"], params=item["params"], count=count, weight=1)


def _signal_identity(key, params, expression):
    return ["expr", expression] if expression else ["builtin", key, params]


def _experiment_fingerprint(signal_identity, snapshot_name, spec, count, counts, template, windows, rules):
    payload = {
        "signal": signal_identity,
        "snapshot": snapshot_name,
        "portfolio": spec["portfolio"],
        "signal_risk_cfg": (spec.get("signal_risk") or {}).get("config"),
        "account_risk_cfg": (spec.get("account_risk") or {}).get("config"),
        "count": count,
        "counts": counts,
        "cash": template["cash"],
        "benchmark": template["benchmark"],
        "trading": template["trading"],
        "windows": [[w["actual_start"], w["actual_end"]] for w in windows],
        "horizon": rules["horizon"],
        "holdout": rules["holdout"],
        "gates": {k: rules[k] for k in _GATE_KEYS},
    }
    return sha256(_canonical(payload)).hexdigest()


def _rank_key(item):
    # Keep the original candidate's tie-break priority after admission.
    return item.get("rank_key", item["key"])


def _set_peer_fingerprints(items):
    # The correlation pass breaks Rank IC ties by key, regardless of checkbox order.
    # Pre-upgrade plans stored the single-signal fingerprint in "fingerprint".
    peers = [item["signal_key"] for item in sorted(items, key=_rank_key)]
    for item in items:
        base = item.setdefault("solo_fingerprint", item["fingerprint"])
        item["fingerprint"] = sha256(_canonical([base, peers])).hexdigest()


def _windows_overlap(left, right):
    return any(a["actual_start"] <= b["actual_end"] and a["actual_end"] >= b["actual_start"]
               for a in left for b in right)


def _prior_experiments(candidates, spec, windows):
    """Identify exact duplicate screening experiments, overlapping repeats and prior trial runs."""
    universe = spec["portfolio"]["universe"]
    exact = {c["key"]: [] for c in candidates}
    overlaps = {c["key"]: [] for c in candidates}
    if (jobs.STATE / "jobs.db").is_file():
        with jobs.database() as db:
            has_screens = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='screens'"
            ).fetchone()
            rows = db.execute("""
                SELECT id, created, label, status,
                       json_extract(payload, '$.screen') AS plan, result
                FROM jobs JOIN screens ON job = id
                WHERE status IN ('queued', 'running', 'success')
                ORDER BY jobs.rowid DESC
            """).fetchall() if has_screens else []
        for row in rows:
            try:
                prior_plan = json.loads(row["plan"])
                prior_items = json.loads(row["result"] or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(prior_plan, dict):
                continue
            by_key = {i.get("key"): i for i in prior_items if isinstance(i, dict)}
            p_windows = prior_plan.get("windows") or []
            p_case = prior_plan.get("case") or {}
            p_universe = p_case.get("portfolio", {}).get("universe")
            p_counts = prior_plan.get("counts") or [None]
            p_rules = prior_plan.get("rules") or {}
            p_template = {k: prior_plan.get(k) for k in ("cash", "benchmark", "trading")}
            prior_signals = [i for i in prior_plan.get("items") or [] if isinstance(i, dict)]
            for p_item in prior_signals:
                identity = _signal_identity(p_item["key"], p_item.get("params", {}), p_item.get("expression"))
                if not p_item.get("signal_key"):
                    p_item["signal_key"] = sha256(_canonical(identity)).hexdigest()
                if not p_item.get("fingerprint"):
                    p_item["fingerprint"] = _experiment_fingerprint(
                        identity, prior_plan.get("snapshot"), p_case, p_counts[0], p_counts,
                        p_template, p_windows, DEFAULTS | p_rules,
                    )
            _set_peer_fingerprints(prior_signals)
            partial = any(i.get("status") in ("failed", "interrupted") for i in by_key.values())
            for p_item in prior_signals:
                res = by_key.get(p_item.get("key"), {})
                if res.get("status") in ("interrupted", "failed"):
                    continue
                # A failed peer may enter the correlation ranking on retry. Only
                # independent first-stage rejections can be skipped in that case.
                independent = res.get("status") == "rejected" and "score" not in res
                entry = {
                    "job": row["id"],
                    "label": row["label"],
                    "created": row["created"],
                    "status": res.get("status") or ("pending" if row["status"] in ("queued", "running") else row["status"]),
                    "reason": res.get("reason", ""),
                }
                for cand in candidates:
                    if p_item["fingerprint"] == cand["fingerprint"] and (not partial or independent):
                        exact[cand["key"]].append(entry)
                    elif p_item["signal_key"] == cand["signal_key"] and p_universe == universe and _windows_overlap(p_windows, windows):
                        overlaps[cand["key"]].append(entry)
    trial_hits = {c["key"]: set() for c in candidates}
    if trials.DATABASE.is_file():
        with trials.database() as db:
            tables = {
                r[0] for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('trials', 'validation')"
                ).fetchall()
            }
            t_rows = db.execute("""
                SELECT DISTINCT t.run, t.start, t.end, t.context, t.parameters
                FROM trials t LEFT JOIN validation v ON t.run = v.run AND t.variant = v.variant
                WHERE t.status = 'success' AND (t.role != 'validation' OR v.run IS NOT NULL)
            """).fetchall() if tables == {"trials", "validation"} else []
        for t_row in t_rows:
            try:
                t_params = json.loads(t_row["parameters"])
                t_ctx = json.loads(t_row["context"])
            except (TypeError, ValueError):
                continue
            if t_params.get("portfolio", {}).get("universe") != universe:
                continue
            if not any(t_row["start"] <= w["actual_end"] and t_row["end"] >= w["actual_start"] for w in windows):
                continue
            t_formulas = t_ctx.get("formulas") or {}
            t_strategies = t_params.get("strategies") or []
            for cand in candidates:
                for strat in t_strategies:
                    s_name = strat.get("name")
                    s_formula = (t_formulas.get(s_name) or {}).get("formula", "")
                    if s_name == cand["key"] or (cand["formula"] and s_formula == cand["formula"]):
                        trial_hits[cand["key"]].add(t_row["run"])
                        break
    for cand in candidates:
        key = cand["key"]
        if exact[key]:
            head = exact[key][0]
            cand["duplicate"] = dict(head, kind="exact", count=len(exact[key]))
        elif overlaps[key]:
            head = overlaps[key][0]
            cand["duplicate"] = dict(head, kind="overlap", count=len(overlaps[key]))
        if trial_hits[key]:
            cand["trial_overlaps"] = len(trial_hits[key])


STANDARD_SOURCE = "standard:csi300"


def resolve_source(source):
    if source == STANDARD_SOURCE:
        return dict(name="标准沪深 300", count=5,
                    spec=dict(portfolio=dict(universe="csi300", interval=20, exposure=1)),
                    template=dict(cash=60000, benchmark=DEFAULT_BENCHMARK, trading=TRADING_DEFAULTS.copy()))
    if not isinstance(source, str) or source.count("/") != 1:
        raise ValueError("请选择已完成的回测方案")
    run, key = source.split("/")
    root, config, manifest = results.load(run)
    if "batch" in config:
        raise ValueError("请选择普通回测或时间区间分析方案")
    spec = signal_tracks._case_source(root, config, manifest, key)["spec"]
    if len(spec["strategies"]) != 1:
        raise ValueError("请使用单策略方案，确保每个候选沿用相同的持股数")
    count = spec.pop("strategies")[0]["count"]
    template = dict(cash=spec.pop("cash"), trading=spec.pop("trading"),
                    benchmark=benchmark_code(config.get("benchmark", DEFAULT_BENCHMARK)))
    return dict(spec=spec, count=count, template=template,
                name=signal_tracks.case_name(root, config, manifest, key))


def _resolve_plan(body, data, frozen_source=None):
    if not isinstance(body, dict) or set(body) - {"skip_duplicates"} != {"name", "source", "items", "periods", "rules"}:
        raise ValueError("请填写研究名称、回测方案、候选因子、区间和筛选规则")
    skip_duplicates = body.get("skip_duplicates", False)
    if type(skip_duplicates) is not bool:
        raise ValueError("skip_duplicates 必须为布尔值")
    name, source, items = body["name"], body["source"], body["items"]
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60 or any(ord(c) < 32 for c in name):
        raise ValueError("研究名称须为 1 至 60 字的单行文本")
    base = frozen_source or resolve_source(source)
    spec, count, template = base["spec"], base["count"], base["template"]
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_CORR_ITEMS:
        raise ValueError(f"每次请选择 1 至 {MAX_CORR_ITEMS} 个因子")
    windows = resolve_periods(data, body["periods"])
    rules = _rules(body["rules"], len(windows))
    ranking = windows[:-1] if rules["holdout"] else windows
    counts = [count]
    if rules["neighbors"]:
        counts.extend(v for v in (count - 1, count + 1) if v > 0)
    accounts = len(items) * (len(counts) * len(windows) + 2 * len(ranking))
    if accounts > MAX_ACCOUNTS:
        raise ValueError(f"最多 {MAX_ACCOUNTS} 个回测账户，请减少因子或区间")
    days = calendar(data)
    for i, window in enumerate(windows):
        if i and window["actual_start"] <= windows[i - 1]["actual_end"]:
            raise PeriodError(i + 1, "须晚于前一段，不能重叠")
        if i < len(ranking):
            # Entry at T+1, exit at T+1+h. No label may use the next window.
            if window["trading_days"] <= rules["horizon"] + 1:
                raise PeriodError(i + 1, "太短，请延长区间或缩短持有期")
            window["signal_end"] = days[days.index(window["actual_end"]) - rules["horizon"] - 1]
    benchmark_windows(data, template["benchmark"], windows)
    snapshot_name = data.resolve().name
    records_by_key, candidates, cases, seen_signals = {}, [], {}, set()
    for item in items:
        if not isinstance(item, dict) or item.keys() - {"key", "params", "idea"} or not isinstance(item.get("key"), str):
            raise ValueError("因子设置无效")
        code = item["key"]
        if any(c["key"] == code for c in candidates):
            raise ValueError("请勿重复选择同一因子")
        record = find_factor(code)
        cand_bridge = None
        if record is None:
            record = candidate_store.find_candidate_record(code)
            cand_bridge = record
        else:
            cand_bridge = candidate_store.find_by_factor_key(code)
        if record:
            records_by_key[code] = record
        with pinned_factors(records_by_key):
            display = display_signal(code, load_signal(code).parameters)
        params = resolve_parameters(display["parameters"], item.get("params"))
        candidate = dict(key=code, title=display["title"], formula=display.get("formula", ""), params=params,
                         labels={k: v.get("title", k) for k, v in display["parameters"].items()})
        if "idea" in item:
            candidate["idea"] = _idea(item["idea"])
        elif record and "idea" in record:
            candidate["idea"] = _idea(record["idea"])
        if cand_bridge:
            if any(c.get("candidate_id") == cand_bridge["candidate_id"] for c in candidates):
                raise ValueError("请勿同时选择候选和对应的已入库因子")
            candidate["candidate_id"] = cand_bridge["candidate_id"]
            candidate["rank_key"] = cand_bridge["key"]
        if code in records_by_key:
            rec = records_by_key[code]
            expr = compile_factor({
                "title": rec["title"],
                "description": rec["description"],
                "direction": rec["direction"],
                "tree": rec["tree"],
                "parameters": rec["parameters"],
            }, params=params, calculate_warmup=False)["expression"]
            if cand_bridge:
                candidate_store.validate_formula(rec["tree"], params)
        else:
            expr = ""
        signal_identity = _signal_identity(code, params, expr)
        signal_key = sha256(_canonical(signal_identity)).hexdigest()
        if signal_key in seen_signals:
            raise ValueError("候选列表中包含公式与参数完全相同的重复项")
        seen_signals.add(signal_key)
        candidate["expression"] = expr
        candidate["signal_key"] = signal_key
        candidate["fingerprint"] = _experiment_fingerprint(
            signal_identity, snapshot_name, spec, count, counts, template, windows, rules
        )
        candidates.append(candidate)
        cases[f"c{len(candidates)}"] = dict(spec, strategies=[_signal(candidate, count)])
    with pinned_factors(records_by_key):
        parse_config(json.dumps(dict(version=1, cases=cases), allow_nan=False))
    _set_peer_fingerprints(candidates)
    _prior_experiments(candidates, spec, windows)
    return dict(
        name=name.strip(), source=source, source_name=base["name"],
        spec=spec, count=count, counts=counts, ranking=ranking, template=template, windows=windows, rules=rules,
        snapshot=snapshot_name, candidates=candidates, cases=cases, records_by_key=records_by_key,
        accounts=accounts, skip_duplicates=skip_duplicates,
    )


def check(body, data):
    """Preview duplicate screening experiments without enqueuing a job."""
    resolved = _resolve_plan(body, data)
    items = [
        {
            "key": c["key"],
            "title": c["title"],
            "fingerprint": c["fingerprint"],
            "duplicate": c.get("duplicate"),
            "trial_overlaps": c.get("trial_overlaps", 0),
        }
        for c in resolved["candidates"]
    ]
    return {
        "items": items,
        "exact_count": sum(1 for i in items if (i["duplicate"] or {}).get("kind") == "exact"),
        "overlap_count": sum(1 for i in items if (i["duplicate"] or {}).get("kind") == "overlap"),
    }


def prepare(body, data, *, frozen_source=None):
    """Resolve the source and candidate definitions before entering the queue."""
    resolved = _resolve_plan(body, data, frozen_source)
    candidates = resolved["candidates"]
    records_by_key = resolved["records_by_key"]
    spec = resolved["spec"]
    counts = resolved["counts"]
    windows = resolved["windows"]
    ranking = resolved["ranking"]
    accounts = resolved["accounts"]
    if resolved["skip_duplicates"]:
        candidates = [c for c in candidates if (c.get("duplicate") or {}).get("kind") != "exact"]
        if not candidates:
            raise ValueError("所选候选均为已执行过的完全重复实验")
        _set_peer_fingerprints(candidates)
        kept_keys = {c["key"] for c in candidates}
        records_by_key = {k: v for k, v in records_by_key.items() if k in kept_keys}
        accounts = len(candidates) * (len(counts) * len(windows) + 2 * len(ranking))
    screen = dict(source=resolved["source"], source_name=resolved["source_name"],
                  case=spec, counts=counts, items=candidates, windows=windows, rules=resolved["rules"],
                  snapshot=resolved["snapshot"], accounts=accounts, **resolved["template"])
    return dict(name=resolved["name"], data=str(data.resolve()), screen=screen, definitions=records_by_key)


def records(job=None):
    with jobs.database() as db:
        query = """SELECT id,created,label,status,stage,progress,error,seconds,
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
