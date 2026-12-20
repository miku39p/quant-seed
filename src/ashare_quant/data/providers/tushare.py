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
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import numpy as np

from .. import snapshot
from .base import Progress, Release

ENDPOINT = "https://api.tushare.pro"
ALLOWED_HOSTS = {"api.tushare.pro"}
SHANGHAI = ZoneInfo("Asia/Shanghai")
MIB = 1024**2
MAX_RESPONSE_BYTES = 16 * MIB
PAGE_SIZE = 6000
MAX_PAGES = 20
DEFAULT_CALENDAR_LOOKBACK_DAYS = 90
DEFAULT_CALENDAR_LOOKAHEAD_DAYS = 60
FIELDS = ("open", "close", "high", "low", "volume", "amount", "factor")
PRICE_FIELDS = ("open", "close", "high", "low")
DAILY_FIELDS = "ts_code,trade_date,open,high,low,close,vol,amount"
FACTOR_FIELDS = "ts_code,trade_date,adj_factor"
CALENDAR_FIELDS = "exchange,cal_date,is_open,pretrade_date"
INDEX_TS_CODES = {
    "SH000300": "000300.SH",
    "SH000905": "000905.SH",
    "SH000906": "000906.SH",
    "SH000852": "000852.SH",
    "SH000985": "000985.SH",
    "SZ399300": "399300.SZ",
}
INDEX_CODES = frozenset(INDEX_TS_CODES)


def _shanghai_today():
    return datetime.now(SHANGHAI).date()


def _date(value):
    value = str(value)
    if len(value) == 8 and value.isdigit():
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    return date.fromisoformat(value).isoformat()


def _local_code(code):
    if not isinstance(code, str) or not code.strip():
        return None
    value = code.strip().upper()
    if "." in value:
        number, exchange = value.split(".", 1)
        if not number or not exchange:
            return None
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


def _is_rate_limit_error(code, message):
    if code == 40203:
        return True
    text = str(message or "").lower()
    return any(token in text for token in ("每分钟最多访问", "频率", "频次", "rate limit", "too many"))


class TushareRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme != "https" or url.netloc not in ALLOWED_HOSTS:
            raise ValueError("Tushare Pro 重定向地址无效")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_open(request, timeout=30):
    return urllib.request.build_opener(TushareRedirect).open(request, timeout=timeout)


class TushareClient:
    """Small, retrying client for the JSON POST endpoint."""

    def __init__(self, token=None, endpoint=ENDPOINT, opener=None, sleep=time.sleep):
        self.token = token
        self.endpoint = endpoint
        self.opener = opener or _default_open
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
        payload = None
        for attempt in range(3):
            try:
                with self.opener(request, timeout=30) as response:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ValueError("Tushare Pro 返回数据过大")
                payload = json.loads(raw)
            except urllib.error.HTTPError as exc:
                exc.close()
                if exc.code in (401, 403):
                    raise ValueError("Tushare Pro token 无效或没有接口权限") from None
                if attempt == 2 or exc.code not in (429, 500, 502, 503, 504):
                    raise ValueError(f"Tushare Pro 请求失败（HTTP {exc.code}）") from None
                self.sleep(2**attempt)
                continue
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
                if attempt == 2:
                    raise ValueError("无法连接 Tushare Pro，请检查网络后重试") from None
                self.sleep(2**attempt)
                continue
            if not isinstance(payload, dict):
                raise ValueError("Tushare Pro 返回格式无效")
            if payload.get("code") == 0:
                break
            message = payload.get("msg")
            if attempt < 2 and _is_rate_limit_error(payload.get("code"), message):
                self.sleep(2**(attempt + 1))
                continue
            raise ValueError(f"Tushare Pro 返回错误{f'：{message}' if message else ''}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not isinstance(data.get("fields"), list) or not isinstance(data.get("items"), list):
            raise ValueError("Tushare Pro 返回格式无效")
        header = data["fields"]
        return [dict(zip(header, row)) for row in data["items"]]

    def call_all(self, api_name, params=None, fields="", page_size=PAGE_SIZE):
        """Fetch all rows, transparently paginating only when an endpoint hits its page cap."""
        base = dict(params or {})
        rows = self.call(api_name, base, fields)
        if len(rows) < page_size:
            return rows
        collected = list(rows)
        offset = len(rows)
        for _ in range(MAX_PAGES - 1):
            page = self.call(api_name, base | {"limit": page_size, "offset": offset}, fields)
            if not page:
                break
            collected.extend(page)
            if len(page) < page_size:
                break
            offset += len(page)
        else:
            raise ValueError(f"Tushare Pro {api_name} 返回行数超出分页上限")
        return collected


def _call_rows(client, api_name, params=None, fields=""):
    if hasattr(client, "call_all"):
        return client.call_all(api_name, params, fields)
    return client.call(api_name, params, fields)


def _copy_tree_safe(src: Path, dst: Path):
    """Copy a snapshot tree while rejecting symlinks inside the source."""
    if src.is_symlink():
        raise ValueError("当前行情快照不允许使用符号链接")
    dst.mkdir(parents=True, exist_ok=False)
    for root_dir, dirs, files in os.walk(src, followlinks=False):
        current = Path(root_dir)
        rel = current.relative_to(src)
        target_dir = dst / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for name in dirs:
            if (current / name).is_symlink():
                raise ValueError(f"行情目录不允许包含符号链接：{rel / name}")
        for name in files:
            source_file = current / name
            if source_file.is_symlink():
                raise ValueError(f"行情文件不允许使用符号链接：{rel / name}")
            shutil.copyfile(source_file, target_dir / name)


def _read_series(path: Path):
    if not path.is_file():
        return None, None
    if path.is_symlink():
        raise ValueError(f"行情文件不允许使用符号链接：{path.name}")
    raw = np.fromfile(path, dtype="<f4")
    if len(raw) < 2 or not float(raw[0]).is_integer() or raw[0] < 0:
        raise ValueError(f"行情文件偏移无效：{path.name}")
    return int(raw[0]), raw[1:].astype(np.float64, copy=False)


def _series_value(offset, data, calendar_index):
    if offset is None or data is None:
        return math.nan
    pos = calendar_index - offset
    if 0 <= pos < len(data):
        value = float(data[pos])
        return value if math.isfinite(value) else math.nan
    return math.nan


def _last_valid_factor(offset, data):
    if offset is None or data is None:
        return math.nan
    for value in data[::-1]:
        number = float(value)
        if math.isfinite(number) and number > 0:
            return number
    return math.nan


class TushareProvider:
    key = "tushare"
    name = "Tushare Pro"
    mode = "incremental"
    lookback_days = 3

    def __init__(self, client=None, today=None, calendar_ttl=65 * 60, request_pause=0.0):
        self.client = client or TushareClient()
        self.today = today or _shanghai_today
        self.calendar_ttl = calendar_ttl
        self.request_pause = request_pause
        self._calendar_cache = None  # (start, end, days)
        self._calendar_cached_at = 0.0

    def _calendar(self, start=None, end=None):
        end_date = date.fromisoformat(_date(end)) if end else self.today()
        end_text = end_date.isoformat()
        start_text = _date(start) if start else (end_date - timedelta(days=DEFAULT_CALENDAR_LOOKBACK_DAYS)).isoformat()
        now = time.monotonic()
        if (self._calendar_cache is not None
                and now - self._calendar_cached_at < self.calendar_ttl
                and self._calendar_cache[0] <= start_text
                and self._calendar_cache[1] >= end_text):
            return [day for day in self._calendar_cache[2] if start_text <= day <= end_text]
        # Fetch past + future in one request when caching so trade_cal (often 1 req/min)
        # is only called once across latest(), prepare() and day_future.txt updates.
        fetch_end = (
            (end_date + timedelta(days=DEFAULT_CALENDAR_LOOKAHEAD_DAYS)).isoformat()
            if start is None else end_text
        )
        params = {
            "exchange": "SSE",
            "start_date": start_text.replace("-", ""),
            "end_date": fetch_end.replace("-", ""),
        }
        rows = _call_rows(self.client, "trade_cal", params, CALENDAR_FIELDS)
        all_days = sorted({_date(r["cal_date"]) for r in rows if str(r.get("is_open")) == "1"})
        if start is None:
            self._calendar_cache = (start_text, fetch_end, all_days)
            self._calendar_cached_at = now
        return [day for day in all_days if start_text <= day <= end_text]

    def _is_day_published(self, day):
        """Check whether Tushare has published end-of-day data for ``day`` using ``daily``."""
        text = day.replace("-", "")
        rows = self.client.call("daily", {"trade_date": text, "limit": 1}, "ts_code,trade_date,close")
        return any(math.isfinite(_number(row.get("close"))) and _number(row.get("close")) > 0 for row in rows)

    @staticmethod
    def _estimate_size(target, new_days):
        """Estimate candidate bytes for the status panel."""
        try:
            baseline = snapshot.current()
            old_days = (baseline / "calendars/day.txt").read_text().split()
            codes = [line for line in (baseline / "instruments/all.txt").read_text().splitlines()
                     if len(line.split()) == 3]
            added = sum(day > old_days[-1] for day in new_days) if old_days else len(new_days)
            return max(1, len(codes) * len(FIELDS) * 4 * max(1, added))
        except (FileNotFoundError, KeyError, OSError, TypeError, ValueError):
            return 0

    def latest(self):
        today_text = self.today().isoformat()
        days = self._calendar(end=today_text)
        if not days:
            raise ValueError("Tushare Pro 没有返回最近交易日")
        target = days[-1]
        # During trading hours today is already marked open in trade_cal, even though
        # end-of-day quotes are not published yet. Fall back to the prior open day.
        if target == today_text and not self._is_day_published(target):
            if len(days) < 2:
                raise ValueError("Tushare Pro 今日行情尚未发布，且没有更早的可用交易日")
            target = days[-2]
            days = days[:-1]
        digest = hashlib.sha256(f"tushare:{target}".encode()).hexdigest()
        return Release(target, self._estimate_size(target, days), digest, target)

    def ping(self):
        """Validate the token and endpoint without downloading market data."""
        rows = self._calendar(end=self.today().isoformat())
        return rows[-1] if rows else None

    @staticmethod
    def required_space(size, reserve):
        """Incremental updates copy the current snapshot before publishing a candidate."""
        try:
            current_size = snapshot.describe(snapshot.current()).get("size", 0)
        except (OSError, ValueError):
            current_size = 0
        # Keep a useful estimate even when the first status request has no local tree.
        return reserve + max(64 * MIB, int(current_size * 1.25))

    @staticmethod
    def _codes_and_active(root: Path, old_end: str):
        path = root / "instruments" / "all.txt"
        if not path.is_file() or path.is_symlink():
            raise ValueError("Tushare 增量更新需要当前快照的 instruments/all.txt")
        codes = []
        seen = set()
        active = set()
        for line in path.read_text().splitlines():
            parts = line.split()
            if len(parts) != 3:
                continue
            code, _, end = parts
            if code not in seen:
                seen.add(code)
                codes.append(code)
            if end == old_end:
                active.add(code)
        if not codes:
            raise ValueError("当前快照没有可更新的证券")
        return codes, active

    @staticmethod
    def _extend_membership(root: Path, old_end: str, new_end: str):
        folder = root / "instruments"
        for path in folder.glob("*.txt"):
            if path.is_symlink():
                raise ValueError(f"股票池文件不允许使用符号链接：{path.name}")
            lines = []
            for line in path.read_text().splitlines():
                parts = line.split()
                if len(parts) == 3 and parts[2] == old_end:
                    parts[2] = new_end
                    line = "\t".join(parts)
                lines.append(line)
            path.write_text("\n".join(lines) + ("\n" if lines else ""))

    def _fetch_stock_day(self, day: str):
        text = day.replace("-", "")
        stocks = _call_rows(self.client, "daily", {"trade_date": text}, DAILY_FIELDS)
        factors = _call_rows(self.client, "adj_factor", {"trade_date": text}, FACTOR_FIELDS)
        values = {}
        for row in stocks:
            code = _local_code(row.get("ts_code"))
            if not code:
                continue
            values[code] = {
                "open": _number(row.get("open")),
                "close": _number(row.get("close")),
                "high": _number(row.get("high")),
                "low": _number(row.get("low")),
                "vol": _number(row.get("vol")),
                "amount": _number(row.get("amount")),
                "adj_factor": math.nan,
            }
        for row in factors:
            code = _local_code(row.get("ts_code"))
            if not code:
                continue
            entry = values.setdefault(code, {
                "open": math.nan, "close": math.nan, "high": math.nan, "low": math.nan,
                "vol": math.nan, "amount": math.nan, "adj_factor": math.nan,
            })
            entry["adj_factor"] = _number(row.get("adj_factor"))
        return values, len(stocks)

    def _fetch_indices(self, start_day: str, end_day: str, index_codes):
        """Fetch each index once across the full date window to minimize API quota usage."""
        by_day = {}
        start_text = start_day.replace("-", "")
        end_text = end_day.replace("-", "")
        for code in index_codes:
            if self.request_pause > 0:
                time.sleep(self.request_pause)
            rows = _call_rows(
                self.client,
                "index_daily",
                {"ts_code": INDEX_TS_CODES[code], "start_date": start_text, "end_date": end_text},
                DAILY_FIELDS,
            )
            for row in rows:
                trade_date = row.get("trade_date")
                if not trade_date:
                    continue
                day = _date(trade_date)
                by_day.setdefault(day, {})[code] = {
                    "open": _number(row.get("open")),
                    "close": _number(row.get("close")),
                    "high": _number(row.get("high")),
                    "low": _number(row.get("low")),
                    "vol": _number(row.get("vol")),
                    "amount": _number(row.get("amount")),
                    "adj_factor": 1.0,
                }
        return by_day

    @staticmethod
    def _anchor_scale(code, overlap_indices, overlap_days, raw_by_day, factor_offset, factor_data):
        """Map Tushare adj_factor onto the baseline snapshot's Qlib factor scale.

        In Qlib's ``investment_data`` convention, prices are multiplied by ``$factor``
        (normalized backward-adjusted factor) and ``$volume`` is divided by ``$factor``
        (lots / factor). Anchoring ``scale = baseline_factor(t0) / tushare_adj(t0)`` on
        the latest valid overlap day keeps incremental rows continuous with history.
        """
        for day, idx in zip(overlap_days[::-1], overlap_indices[::-1], strict=True):
            base_f = _series_value(factor_offset, factor_data, idx)
            raw_adj = raw_by_day[day].get(code, {}).get("adj_factor", math.nan)
            if code in INDEX_CODES:
                raw_adj = 1.0
            if math.isfinite(base_f) and base_f > 0 and math.isfinite(raw_adj) and raw_adj > 0:
                return base_f / raw_adj
        if code in INDEX_CODES:
            return _last_valid_factor(factor_offset, factor_data)
        return math.nan

    @staticmethod
    def _convert_record(raw, scale):
        """Convert one raw Tushare row into Qlib's adjusted feature convention."""
        if not raw:
            return {}
        adj = raw.get("adj_factor", math.nan)
        qlib_factor = adj * scale if (math.isfinite(adj) and adj > 0 and math.isfinite(scale) and scale > 0) else math.nan
        if not (math.isfinite(qlib_factor) and qlib_factor > 0):
            return {field: math.nan for field in FIELDS}
        out = {
            field: (raw.get(field, math.nan) * qlib_factor if math.isfinite(raw.get(field, math.nan)) else math.nan)
            for field in PRICE_FIELDS
        }
        vol = raw.get("vol", math.nan)
        out["volume"] = vol / qlib_factor if math.isfinite(vol) else math.nan
        amt = raw.get("amount", math.nan)
        out["amount"] = amt if math.isfinite(amt) else math.nan
        out["factor"] = qlib_factor
        return out

    @staticmethod
    def _write_updates(path: Path, updates: dict[int, float]):
        """Apply calendar-indexed updates to a Qlib float32 series in one read/write pass."""
        if not updates:
            return
        max_index = max(updates)
        if path.is_file():
            offset, data = _read_series(path)
            existing_end = offset + len(data)
            new_len = max(len(data), max_index - offset + 1)
            if new_len > len(data):
                arr = np.full(new_len, np.nan, dtype="<f4")
                arr[:len(data)] = data.astype("<f4", copy=False)
            else:
                arr = data.astype("<f4", copy=True)
            for cal_idx, value in updates.items():
                pos = cal_idx - offset
                if pos >= 0:
                    arr[pos] = value
            out = np.empty(len(arr) + 1, dtype="<f4")
            out[0] = float(offset)
            out[1:] = arr
        else:
            min_index = min(updates)
            arr = np.full(max_index - min_index + 1, np.nan, dtype="<f4")
            for cal_idx, value in updates.items():
                arr[cal_idx - min_index] = value
            out = np.empty(len(arr) + 1, dtype="<f4")
            out[0] = float(min_index)
            out[1:] = arr
        path.parent.mkdir(parents=True, exist_ok=True)
        out.tofile(path)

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

        codes, active_codes = self._codes_and_active(previous, old_days[-1])
        index_codes = [code for code in INDEX_TS_CODES if code in set(codes)]
        overlap_start = max(0, len(old_days) - self.lookback_days)
        overlap_days = old_days[overlap_start:]
        overlap_indices = list(range(overlap_start, len(old_days)))
        new_indices = list(range(len(old_days), len(old_days) + len(days)))
        fetch_days = overlap_days + days

        raw_by_day = {}
        new_day_set = set(days)
        index_by_day = self._fetch_indices(fetch_days[0], fetch_days[-1], index_codes) if index_codes else {}
        for step, day in enumerate(fetch_days, 1):
            rows, stock_count = self._fetch_stock_day(day)
            if day in index_by_day:
                rows.update(index_by_day[day])
            if day in new_day_set:
                bench = rows.get("SH000300", {})
                has_bench = math.isfinite(bench.get("close", math.nan)) and bench.get("close", 0) > 0
                if stock_count == 0 and not has_bench:
                    raise ValueError(f"Tushare Pro {day} 行情数据尚未发布或为空")
            raw_by_day[day] = rows
            progress("增量抓取行情", 5 + step * 50 // len(fetch_days))

        root = work / "snapshot"
        progress("复制本地基线快照", 58)
        _copy_tree_safe(previous, root)

        total_codes = len(codes)
        for idx_code, code in enumerate(codes, 1):
            folder = root / "features" / code.lower()
            has_new_data = any(code in raw_by_day[day] for day in days)
            is_active = code in active_codes
            # Skip delisted / inactive securities that neither extend to old_end nor appear in API.
            if not is_active and not has_new_data:
                continue

            factor_offset, factor_data = _read_series(folder / "factor.day.bin")
            scale = self._anchor_scale(code, overlap_indices, overlap_days, raw_by_day, factor_offset, factor_data)

            field_updates = {field: {} for field in FIELDS}
            for day, cal_idx in zip(overlap_days, overlap_indices, strict=True):
                raw = raw_by_day[day].get(code)
                if not raw:
                    continue
                converted = self._convert_record(raw, scale)
                for field, value in converted.items():
                    if math.isfinite(value):
                        field_updates[field][cal_idx] = value

            for day, cal_idx in zip(days, new_indices, strict=True):
                raw = raw_by_day[day].get(code)
                converted = self._convert_record(raw, scale) if raw else {}
                for field in FIELDS:
                    field_updates[field][cal_idx] = converted.get(field, math.nan)

            for field in FIELDS:
                self._write_updates(folder / f"{field}.day.bin", field_updates[field])

            if idx_code % 500 == 0 or idx_code == total_codes:
                progress("写入增量行情", 60 + idx_code * 28 // total_codes)

        (root / "calendars/day.txt").write_text("\n".join(old_days + days) + "\n")
        future = root / "calendars/day_future.txt"
        if future.is_file() and not future.is_symlink():
            future_days = [d for d in future.read_text().split() if d > target]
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
