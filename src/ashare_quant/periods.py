"""Calendar validation and archive conventions shared by the CLI and Web workbench."""

import csv
import json
from bisect import bisect_left, bisect_right
from datetime import date

from .config import DEFAULT_BENCHMARK

SUMMARY_METRICS = (
    "initial_cash", "final_account", "net_return", "benchmark_return", "excess_return",
    "max_drawdown", "annualized_return", "sharpe_ratio", "fees",
)
ACCOUNT_METRICS = (
    *SUMMARY_METRICS, "annualized_volatility", "calmar_ratio", "monthly_win_rate",
    "average_daily_turnover", "fills", "orders", "corporate_actions", "corporate_action_cash",
)


class PeriodError(ValueError):
    """Identify the date row to correct in the workbench."""

    def __init__(self, index, message):
        self.index = index
        super().__init__(f"第 {index} 段{message}")


def resolve_periods(data, ranges):
    calendar = data / "calendars/day.txt"
    if not calendar.is_file():
        raise ValueError("本地行情未就绪")
    days = calendar.read_text().split()
    if not days:
        raise ValueError("本地交易日历为空")
    if not isinstance(ranges, list) or not ranges:
        raise ValueError("请至少选择一个回测区间")
    periods, seen = [], {}
    for index, item in enumerate(ranges, 1):
        if not isinstance(item, dict) or set(item) != {"start", "end"}:
            raise PeriodError(index, "需要开始和结束日期")
        start, end = item["start"], item["end"]
        try:
            if any(date.fromisoformat(d).isoformat() != d for d in (start, end)):
                raise ValueError
        except (ValueError, TypeError):
            raise PeriodError(index, "日期无效，请使用 YYYY-MM-DD 格式") from None
        if start > end:
            raise PeriodError(index, "开始日期不能晚于结束日期")
        if start < days[0] or end > days[-1]:
            raise PeriodError(index, f"超出行情范围，请选择 {days[0]} 至 {days[-1]} 之间的日期")
        left, right = bisect_left(days, start), bisect_right(days, end)
        if left >= right:
            raise PeriodError(index, "没有交易日，请调整起止日期")
        if (left, right) in seen:
            raise PeriodError(index, f"与第 {seen[left, right]} 段的实际交易日完全相同，请调整或移除重复区间")
        seen[left, right] = index
        periods.append(dict(start=start, end=end, actual_start=days[left], actual_end=days[right - 1],
                            trading_days=right - left))
    return periods


def case_status(parts):
    if all(p["status"] == "success" for p in parts):
        return "success"
    if any(p["status"] == "pending" for p in parts):
        return "pending"
    return "failed"


def period_rows(root, config, manifest):
    """Read only successful account summaries. Never concatenate independent NAVs."""
    for index, period in enumerate(config["periods"], 1):
        for key, state in manifest["cases"].items():
            part = state["periods"][index - 1]
            record = dict(period=index, case=key, benchmark=config.get("benchmark", DEFAULT_BENCHMARK),
                          **period, status=part["status"], error=part.get("error"))
            if part["status"] == "success":
                path = root
                for name in ("cases", key, f"p{index}", "metrics.json"):
                    path = path / name
                    if path.is_symlink():
                        raise FileNotFoundError
                metrics = json.loads(path.read_bytes())
                record.update({k: metrics[k] for k in ACCOUNT_METRICS if k in metrics})
            yield record


def save_period_summary(root, destination, config, manifest, title):
    from .report_view import render_periods

    records = list(period_rows(root, config, manifest))
    fields = ["period", "case", "benchmark", "start", "end", "actual_start", "actual_end", "trading_days",
              "status", "error", *SUMMARY_METRICS]
    with (destination / "periods.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)
    if config["export_html"]:
        html = render_periods(title, config, records)
        (destination / "comparison.html").write_text(html, encoding="utf-8")
