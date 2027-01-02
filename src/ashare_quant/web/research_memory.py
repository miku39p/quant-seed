"""A bounded, in-sample view of previous daily experiments for autonomous generation."""

import json
from collections import Counter
from datetime import date, timedelta

from . import jobs

MAX_STUDIES = 60
MAX_EXAMPLES = 12
WINDOWS = (7, 30, 90)
PASS = "样本内通过"


def market_state(data, end, benchmark):
    from ..research.regime import classify_market

    try:
        latest = classify_market(data, benchmark=benchmark, start=end, end=end)["latest"]
    except ValueError:
        return dict(date=end, label="数据不足")
    return {key: latest[key] for key in ("date", "label", "trend", "volatility", "drawdown")}


def _outcome(item):
    # Entering validation already proves the in-sample gates passed. Never branch
    # on validation returns, failures, user decisions, or the final admission.
    if "样本外验证" in item.get("attempts", []) or item.get("stage") == "样本外验证":
        return PASS
    if item.get("status") == "passed":
        return PASS
    if item.get("status") == "failed":
        return "计算异常"
    if item.get("status") != "rejected":
        return None
    reason = item.get("reason", "")
    for marker, category in (("覆盖率", "覆盖率不足"), ("胜率", "Rank IC 胜率不足"),
                             ("Rank IC", "Rank IC 不足"), ("相关性", "相关性过高"),
                             ("跑赢", "跑赢段数不足"), ("回撤", "回撤超限"),
                             ("手续费", "成本敏感"), ("相邻", "参数敏感")):
        if marker in reason:
            return category
    return "其他样本内淘汰"


def _family(expression):
    if "$volume" in expression or "$amount" in expression:
        return "量价关系" if any(x in expression for x in ("$close", "$open", "$high", "$low")) else "成交活跃度"
    if any(x in expression for x in ("Std(", "Var(", "$high", "$low")):
        return "波动与区间"
    if any(x in expression for x in ("Delta(", "Ref(", "Slope(")):
        return "价格变化"
    return "其他价格特征"


def summarize(plan, cutoff, research_day):
    """Only use past daily runs from the same universe and AI endpoint.

    Keep a separate local expression set for deduplication. No raw prompts, user
    notes, account parameters, arbitrary errors or validation data enter the request.
    """
    days = plan["memory_days"]
    start = (date.fromisoformat(research_day) - timedelta(days=days)).isoformat()
    universe = plan["base"]["spec"]["portfolio"]["universe"]
    with jobs.database() as db:
        rows = db.execute(f"""
            SELECT {jobs.RESEARCH_DAY} AS study_date, json_extract(payload, '$.screen.windows') AS windows,
                   json_extract(payload, '$.suggestions.market.label') AS regime, result
            FROM daily_runs JOIN jobs ON job=id JOIN screens USING(job)
            WHERE study_date >= ? AND study_date < ? AND status IN ('success','failed')
              AND json_extract(payload, '$.screen.case.portfolio.universe')=?
              AND json_extract(payload, '$.daily.provider.mode')=?
              AND json_extract(payload, '$.daily.provider.url') IS ?
            ORDER BY study_date DESC, daily_runs.rowid DESC LIMIT ?
        """, (start, research_day, universe, plan["provider"]["mode"], plan["provider"].get("url"), MAX_STUDIES)).fetchall()

    counts = Counter()
    regimes = {}
    families = {}
    seen = set()
    examples = []
    for row in rows:
        windows = json.loads(row["windows"])
        if not windows or windows[0]["actual_end"] > cutoff:
            continue
        regime = row["regime"] or "未记录"
        for item in json.loads(row["result"] or "[]"):
            expression = item.get("expression")
            outcome = _outcome(item)
            if not outcome or not expression or expression in seen:
                continue
            seen.add(expression)
            counts[outcome] += 1
            for groups, label in ((regimes, regime), (families, _family(expression))):
                group = groups.setdefault(label, dict(total=0, passed=0))
                group["total"] += 1
                group["passed"] += int(outcome == PASS)
            if len(examples) < MAX_EXAMPLES:
                examples.append(dict(expression=expression[:180], result=outcome, regime=regime))
    return dict(days=days, total=len(seen), outcomes=dict(counts), regimes=regimes,
                families=families, examples=examples), seen
