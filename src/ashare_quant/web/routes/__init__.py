"""Shared HTTP helpers and route assembly for the Starlette workbench."""

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from ...config import _unique

MAX_BODY = 65536


@dataclass(frozen=True)
class AppContext:
    """Shared dependencies passed into domain route builders."""

    args: object
    policy: object
    static_dir: Path
    active: Callable
    archived: Callable


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("JSON 数值必须有限")
    return number


async def request_json(request, *, allow_empty=False):
    """Read and decode a bounded JSON request body consistently across write routes."""
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_BODY:
            return JSONResponse({"error": "请求超过 64 KiB"}, 413)
        raw.extend(chunk)
    if not raw:
        if allow_empty:
            return {}
        raise ValueError("请求体不能为空")
    try:
        return json.loads(
            raw,
            object_pairs_hook=_unique,
            parse_float=_finite,
            parse_constant=_finite,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("请求 JSON 无效") from exc


def json_endpoint(fn, *, status=200, allow_empty=False):
    """Wrap a synchronous JSON handler (body, request) -> payload for Starlette."""
    async def endpoint(request):
        empty_ok = (request.method == "DELETE") if allow_empty == "delete" else bool(allow_empty)
        body = await request_json(request, allow_empty=empty_ok)
        if isinstance(body, JSONResponse):
            return body
        result = await run_in_threadpool(fn, body, request)
        if isinstance(result, JSONResponse):
            return result
        return JSONResponse(result, status)

    return endpoint


def build_routes(ctx: AppContext):
    from . import research, runs, system, trading

    return [
        *system.routes(ctx),
        *research.routes(ctx),
        *trading.routes(ctx),
        *runs.routes(ctx),
    ]
