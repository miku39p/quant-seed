"""Market update settings and the daily retry window shared by the UI and worker."""

import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..config import runtime_section

DEFAULTS = dict(auto_update=False, update_time="22:00", timezone="Asia/Shanghai",
                retry_count=1, retry_interval_minutes=60, providers=["github"])


def load_settings():
    raw = runtime_section("market")
    values = DEFAULTS | raw
    if values.keys() - DEFAULTS.keys():
        raise ValueError("market 包含未知设置")
    if type(values["auto_update"]) is not bool:
        raise ValueError("market.auto_update 必须是布尔值")
    providers = values["providers"]
    if (not isinstance(providers, list) or not providers
            or any(not isinstance(provider, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", provider)
                   for provider in providers)
            or len(set(providers)) != len(providers)):
        raise ValueError("market.providers 必须是一个不重复的来源列表")
    if not isinstance(values["update_time"], str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", values["update_time"]):
        raise ValueError("market.update_time 必须是 HH:MM 格式")
    try:
        ZoneInfo(values["timezone"])
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        raise ValueError("market.timezone 无效") from None
    for name, low, high in (("retry_count", 0, 12), ("retry_interval_minutes", 1, 720)):
        if type(values[name]) is not int or not low <= values[name] <= high:
            raise ValueError(f"market.{name} 必须是 {low} 到 {high} 之间的整数")
    return values


def next_run(settings, plan, local):
    """Catch up within today's window, respecting both retry slots and actual start times."""
    start = datetime.combine(local.date(), time.fromisoformat(settings["update_time"]), local.tzinfo)
    step = timedelta(minutes=settings["retry_interval_minutes"])
    slots = settings["retry_count"] + 1
    midnight = datetime.combine(local.date() + timedelta(days=1), time(), local.tzinfo)
    end = min(start + slots * step, midnight)
    attempts = plan.get("attempts", 0)
    if not plan.get("done") and attempts < slots and local < end:
        due = start + attempts * step
        if attempts:
            due = max(due, datetime.fromisoformat(plan["next_attempt"]))
        if due < end:
            return max(local, due)
    return start + timedelta(days=1)
