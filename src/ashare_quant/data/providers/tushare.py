"""Tushare Pro incremental provider.

The provider deliberately uses the small HTTP API instead of importing the
optional ``tushare`` package.  A token is read at request time from
``TUSHARE_TOKEN`` so it never enters a snapshot, request status, or log.
"""

import hashlib
import json
import math
import os
import shutil
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from .base import Progress, Release

ENDPOINT = "https://api.tushare.pro"
MIB = 1024**2
FIELDS = ("open", "close", "high", "low", "volume", "amount", "factor")
DAILY_FIELDS = "ts_code,trade_date,open,high,low,close,vol,amount"
FACTOR_FIELDS = "ts_code,trade_date,adj_factor"
CALENDAR_FIELDS = "exchange,cal_date,is_open,pretrade_date"
INDEX_CODES = {"SH000300", "SH000905", "SH000906", "SH000852", "SH000985"}
INDEX_TS_CODES = {
    "SH000300": "000300.SH",
    "SH000905": "000905.SH",
    "SH000906": "000906.SH",
    "SH000852": "000852.SH",
    "SH000985": "000985.SH",
}


def _date(value):
    value = str(value)
    if len(value) == 8 and value.isdigit():
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    return date.fromisoformat(value).isoformat()


def _local_code(code):
    value = str(code).upper()
    if "." in value:
        number, exchange = value.split(".", 1)
        return exchange + number
    return value


def _number(value):
    if value is None or value == "":
        return math.nan
    try:
        number = float(value)
    except (TypeError, ValueError):
        return math.nan
    return number if math.isfinite(number) else math.nan


class TushareClient:
    """Small, retrying client for the JSON POST endpoint."""

    def __init__(self, token=None, endpoint=ENDPOINT, opener=None, sleep=time.sleep):
        self.token = token
        self.endpoint = endpoint
        self.opener = opener or urllib.request.urlopen
        self.sleep = sleep

    def call(self, api_name, params=None, fields=""):
        token = self.token or os.environ.get("TUSHARE_TOKEN", "").strip()
        if not token:
            raise ValueError("未设置 TUSHARE_TOKEN，无法访问 Tushare Pro")
        body = json.dumps({"api_name": api_name, "token": token, "params": params or {},
                           "fields": fields}, separators=(",", ":")).encode()
        request = urllib.request.Request(self.endpoint, data=body,
                                         headers={"Content-Type": "application/json",
                                                  "User-Agent": "quant-seed-market"})
        for attempt in range(3):
            try:
                with self.opener(request, timeout=30) as response:
                    payload = json.loads(response.read(16 * MIB + 1))
                break
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    raise ValueError("Tushare Pro token 无效或没有接口权限") from None
                if attempt == 2 or exc.code not in (429, 500, 502, 503, 504):
                    raise ValueError(f"Tushare Pro 请求失败（HTTP {exc.code}）") from None
                self.sleep(2**attempt)
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
                if attempt == 2:
                    raise ValueError("无法连接 Tushare Pro，请检查网络后重试") from None
                self.sleep(2**attempt)
        if not isinstance(payload, dict) or payload.get("code") != 0:
            message = payload.get("msg") if isinstance(payload, dict) else None
            raise ValueError(f"Tushare Pro 返回错误{f'：{message}' if message else ''}")
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("fields"), list) or not isinstance(data.get("items"), list):
            raise ValueError("Tushare Pro 返回格式无效")
        fields = data["fields"]
        return [dict(zip(fields, row)) for row in data["items"]]


class TushareProvider:
    key = "tushare"
    name = "Tushare Pro"
    mode = "incremental"
    lookback_days = 3

    def __init__(self, client=None, today=None, calendar_ttl=65 * 60):
        self.client = client or TushareClient()
        self.today = today or date.today
        self.calendar_ttl = calendar_ttl
        self._calendar_cache = None
        self._calendar_cached_at = 0.0

    def _calendar(self, start=None, end=None):
        end = end or self.today().isoformat()
        now = time.monotonic()
        if (self._calendar_cache is not None
                and now - self._calendar_cached_at < self.calendar_ttl
                and self._calendar_cache[0] >= end):
            return [day for day in self._calendar_cache[1]
                    if (start is None or day >= start) and day <= end]
        params = {"exchange": "SSE", "end_date": end.replace("-", "")}
        if start:
            params["start_date"] = start.replace("-", "")
        rows = self.client.call("trade_cal", params, CALENDAR_FIELDS)
        result = sorted((_date(r["cal_date"]) for r in rows if str(r.get("is_open")) == "1"), key=_date)
        if start is None:
            self._calendar_cache = (end, result)
            self._calendar_cached_at = now
        return result

    @staticmethod
    def _estimate_size(target, new_days):
        """Estimate candidate bytes for the status panel and disk guard."""
        root = Path("data/qlib")
        pointer = root / "current.json"
        try:
            version = json.loads(pointer.read_text())["version"]
            baseline = root / version
            old_days = (baseline / "calendars/day.txt").read_text().split()
            codes = [line for line in (baseline / "instruments/all.txt").read_text().splitlines()
                     if len(line.split()) == 3]
            # Seven float32 fields are appended for each existing security/day.
            added = sum(day > old_days[-1] for day in new_days) if old_days else len(new_days)
            return max(1, len(codes) * len(FIELDS) * 4 * max(1, added))
        except (FileNotFoundError, KeyError, OSError, TypeError, ValueError):
            return 0

    def latest(self):
        days = self._calendar(end=self.today().isoformat())
        if not days:
            raise ValueError("Tushare Pro 没有返回最近交易日")
        target = _date(days[-1])
        # There is no archive to hash.  A deterministic marker makes retries
        # idempotent while keeping the snapshot manifest self-describing.
        digest = hashlib.sha256(f"tushare:{target}".encode()).hexdigest()
        return Release(target, self._estimate_size(target, days), digest, target)

    def ping(self):
        """Validate the token and endpoint without downloading market data."""
        rows = self._calendar(end=self.today().isoformat())
        return rows[-1] if rows else None

    @staticmethod
    def required_space(size, reserve):
        """Incremental updates copy the current tree before publishing a candidate."""
        root = Path("data/qlib")
        current = 0
        if root.is_dir():
            current = sum(path.stat().st_size for path in root.rglob("*") if path.is_file() and not path.is_symlink())
        # Keep a useful estimate even when the first status request has no local tree.
        return reserve + max(64 * MIB, current * 2)

    @staticmethod
    def _append(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            raw = np.fromfile(path, dtype="<f4")
            if len(raw) < 2:
                raise ValueError(f"行情文件不完整：{path.name}")
            values = np.concatenate((raw, np.array([value], dtype="<f4")))
        else:
            values = np.array([0, value], dtype="<f4")
        values.astype("<f4", copy=False).tofile(path)

    @staticmethod
    def _write_at(path, calendar_index, value):
        """Replace one value in an existing Qlib series without changing its offset."""
        if not path.is_file():
            raise ValueError(f"缺少行情文件：{path}")
        values = np.fromfile(path, dtype="<f4")
        if len(values) < 2 or not float(values[0]).is_integer():
            raise ValueError(f"行情文件偏移无效：{path}")
        index = calendar_index - int(values[0]) + 1
        if index < 1 or index >= len(values):
            return
        values[index] = value
        values.astype("<f4", copy=False).tofile(path)

    @staticmethod
    def _codes(root):
        path = root / "instruments" / "all.txt"
        if not path.is_file() or path.is_symlink():
            raise ValueError("Tushare 增量更新需要当前快照的 instruments/all.txt")
        codes = []
        for line in path.read_text().splitlines():
            parts = line.split()
            if len(parts) == 3 and parts[0] not in codes:
                codes.append(parts[0])
        if not codes:
            raise ValueError("当前快照没有可更新的证券")
        return codes

    @staticmethod
    def _extend_membership(root, old_end, new_end):
        folder = root / "instruments"
        for path in folder.glob("*.txt"):
            if path.is_symlink():
                raise ValueError(f"股票池文件不允许使用符号链接：{path.name}")
            lines = []
            for line in path.read_text().splitlines():
                parts = line.split()
                if len(parts) == 3 and parts[2] == old_end:
                    parts[2] = new_end
                    line = " ".join(parts)
                lines.append(line)
            path.write_text("\n".join(lines) + ("\n" if lines else ""))

    def _fetch_day(self, day):
        text = day.replace("-", "")
        stocks = self.client.call("daily", {"trade_date": text}, DAILY_FIELDS)
        factors = self.client.call("adj_factor", {"trade_date": text}, FACTOR_FIELDS)
        values = {}
        for row in stocks:
            values[_local_code(row.get("ts_code"))] = {
                "open": _number(row.get("open")), "close": _number(row.get("close")),
                "high": _number(row.get("high")), "low": _number(row.get("low")),
                # Tushare volume is in lots. Qlib's volume is in shares.
                "volume": _number(row.get("vol")) * 100,
                "amount": _number(row.get("amount")), "factor": math.nan,
            }
        for row in factors:
            code = _local_code(row.get("ts_code"))
            values.setdefault(code, {field: math.nan for field in FIELDS})["factor"] = _number(row.get("adj_factor"))
        for code in INDEX_CODES:
            rows = self.client.call("index_daily", {"ts_code": INDEX_TS_CODES[code], "trade_date": text},
                                    "ts_code,trade_date,open,high,low,close,vol,amount")
            if rows:
                row = rows[0]
                values[code] = {"open": _number(row.get("open")), "close": _number(row.get("close")),
                                "high": _number(row.get("high")), "low": _number(row.get("low")),
                                "volume": _number(row.get("vol")) * 100, "amount": _number(row.get("amount")),
                                "factor": 1.0}
        return values

    def prepare(self, release: Release, work: Path, progress: Progress, reserve: int, previous=None) -> Path:
        if previous is None or not previous.is_dir():
            raise ValueError("Tushare 增量更新需要一个已发布的本地快照作为基线")
        old_calendar = previous / "calendars/day.txt"
        old_days = old_calendar.read_text().split() if old_calendar.is_file() else []
        if not old_days:
            raise ValueError("当前快照没有交易日历，不能执行增量更新")
        target = _date(release.target or release.version)
        if target <= old_days[-1]:
            raise ValueError("Tushare 目标交易日没有晚于当前快照")
        days = self._calendar(old_days[-1], target)
        days = [day for day in days if old_days[-1] < day <= target]
        if not days or days[-1] != target:
            raise ValueError("Tushare 交易日历与目标日期不一致")
        root = work / "snapshot"
        shutil.copytree(previous, root)
        codes = self._codes(root)
        overlap = old_days[max(0, len(old_days) - self.lookback_days):]
        fetch_days = overlap + days
        for index, day in enumerate(fetch_days, 1):
            rows = self._fetch_day(day)
            for code in codes:
                record = rows.get(code, {})
                folder = root / "features" / code.lower()
                if day in old_days:
                    day_index = old_days.index(day)
                    # An absent API row represents a suspension, and therefore
                    # keeps the already published value during a revision pass.
                    for field, value in record.items():
                        if field != "factor" and not math.isfinite(value):
                            continue
                        if field == "factor" and not math.isfinite(value):
                            continue
                        self._write_at(folder / f"{field}.day.bin", day_index, value)
                else:
                    for field in FIELDS:
                        self._append(folder / f"{field}.day.bin", record.get(field, math.nan))
            progress("增量抓取行情", 10 + index * 75 // len(fetch_days))
        (root / "calendars/day.txt").write_text("\n".join(old_days + days) + "\n")
        future = root / "calendars/day_future.txt"
        if future.is_file() and not future.is_symlink():
            future_days = future.read_text().split()
            future_days = [d for d in future_days if d > target]
        else:
            future_days = []
        if not future_days:
            horizon = (date.fromisoformat(target) + timedelta(days=45)).isoformat()
            future_days = [d for d in self._calendar(target, horizon) if d > target]
        if not future_days:
            raise ValueError("Tushare 没有返回目标日期之后的未来交易日历")
        future.write_text("\n".join(old_days + days + future_days) + "\n")
        self._extend_membership(root, old_days[-1], target)
        progress("完成 Tushare 增量快照", 90)
        return root
