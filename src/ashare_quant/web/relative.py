"""Apply current index prices to research responses without revising stored decisions."""

from ..quality import benchmark_windows


def _relative(metrics, value):
    metrics.update(benchmark_return=value, excess_return=None if value is None else metrics["net_return"] - value)


def screen_prices(data, plan, items):
    """A screen's candidates share the same benchmark and windows."""
    if not any(item.get("returns") or item.get("validation") for item in items):
        return
    windows = plan["windows"]
    try:
        values = benchmark_windows(data, plan["benchmark"], windows)["returns"]
    except ValueError as exc:
        values = [None] * len(windows)
        for item in items:
            item["benchmark_error"] = str(exc)
    for item in items:
        returns = item.get("returns")
        if returns:
            for i, metrics in enumerate(returns):
                _relative(metrics, values[i])
            item["wins"] = None if item.get("benchmark_error") else sum(m["excess_return"] > 0 for m in returns)
        if item.get("validation"):
            _relative(item["validation"], values[-1])


def combination_prices(data, report):
    result = report["result"]
    if not result:
        return
    plan = report["plan"]
    validation = result.get("validation")
    try:
        view = benchmark_windows(data, plan["template"]["benchmark"], plan["windows"], curve=2 if validation else None)
        if validation and view["dates"] != validation["dates"]:
            raise ValueError("基准与组合交易日不一致")
        sample, holdout = view["returns"]
        if validation:
            validation["benchmark_nav"] = view["nav"]
    except ValueError as exc:
        report["benchmark_error"] = str(exc)
        sample = holdout = None
        if validation:
            validation["benchmark_nav"] = None
    for row in result["solo"] + result["ranking"]:
        _relative(row["metrics"], sample)
    if validation:
        _relative(validation["metrics"], holdout)
