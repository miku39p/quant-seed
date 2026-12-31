"""Loopback-only HTTP interface. External access requires a trusted Cloudflare Tunnel."""

import base64
import hashlib
import logging
import re
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse, PlainTextResponse

from ..data import manager, snapshot
from ..periods import PeriodError
from ..resources import load_resources
from ..runtime import Busy, engine_lock
from ..storage import SQLITE_MAX_INT
from . import daily, jobs, paper as desk, results
from .access import Access
from .routes import AppContext, MAX_BODY, build_routes, request_json
from .routes.runs import validate
from .routes.system import MAX_CASES, MAX_STRATEGIES, accepts_gzip, inputs

STATIC = Path(__file__).parent / "static"


class NegotiatedGZip(GZipMiddleware):
    """Starlette's substring check also matches gzip;q=0, including on identity assets."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not accepts_gzip(Headers(scope=scope).get("accept-encoding", "")):
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)


def create_app(args):
    policy = load_resources(args.min_free_mb)
    host = args.public_host
    if host and not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
        raise ValueError("--public-host 需要小写域名，不含协议、端口和路径")
    access = Access() if host else None
    script = (STATIC.parents[1] / "report.js").read_text(encoding="utf-8").encode()
    report_hash = base64.b64encode(hashlib.sha256(script).digest()).decode()
    local = {f"127.0.0.1:{args.port}", f"localhost:{args.port}"}

    def active(body=None):
        data = args.data if args.data is not None else snapshot.current()
        tag = data.resolve().name
        if isinstance(body, dict) and body.pop("snapshot", tag) != tag:
            raise ValueError("行情版本已更新，请刷新后确认区间")
        return data

    def archived(run_id):
        _, config, _ = results.load(run_id)
        return snapshot.for_run(args.data, config)

    @asynccontextmanager
    async def lifespan(app):
        with engine_lock("server"), manager.local_worker(args.data, policy.min_free_disk_mb):
            jobs.initialize()
            tick = None if args.data is not None else lambda: daily.tick(policy.max_queued_jobs)
            scheduler = jobs.Scheduler(policy, daily_tick=tick)
            scheduler.thread.start()
            try:
                with desk.worker(active, policy):
                    yield
            finally:
                scheduler.stop.set()
                scheduler.thread.join()

    ctx = AppContext(args=args, policy=policy, static_dir=STATIC, active=active, archived=archived)
    app = Starlette(lifespan=lifespan, routes=build_routes(ctx))

    async def protect(request, call_next):
        h = request.headers
        target = h.get("host", "")
        if target in local:
            origin = "http://" + target
        elif access and target == host and await run_in_threadpool(access.valid, h.get("cf-access-jwt-assertion")):
            origin = "https://" + host
        else:
            return PlainTextResponse("无权访问", 403)
        needs_json = request.method not in ("GET", "HEAD", "DELETE") or bool(h.get("content-type"))
        if request.method not in ("GET", "HEAD") and (
                h.get("origin") != origin or h.get("x-quant-seed") != "1"
                or (needs_json and h.get("content-type", "").split(";")[0] != "application/json")):
            return PlainTextResponse("请求来源或格式错误", 403)
        if request.url.path.startswith("/api/"):
            for part in request.url.path.split("/"):
                if part.isdecimal() and (len(part) > 19 or int(part) > SQLITE_MAX_INT):
                    return JSONResponse({"error": "编号超出范围"}, 400)
        try:
            response = await call_next(request)
        except FileNotFoundError:
            response = JSONResponse({"error": "找不到结果，可能已被清理"}, 404)
        except sqlite3.IntegrityError:
            response = JSONResponse({"error": "记录已存在或被其他记录引用，请刷新后重试"}, 409)
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", 0) & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                response = JSONResponse({"error": "任务数据库忙，请稍后重试"}, 503)
            else:
                logging.exception("数据库操作失败")
                response = JSONResponse({"error": "数据库操作失败，请检查服务日志"}, 500)
        except Busy as exc:
            response = JSONResponse({"error": str(exc)}, 409)
        except PeriodError as exc:
            response = JSONResponse({"error": str(exc), "period": exc.index}, 400)
        except (ValueError, TypeError, OverflowError, RecursionError) as exc:
            response = JSONResponse({"error": str(exc)[:400]}, 400)
        response.headers.setdefault("Cache-Control", "private, no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        scripts = f"'self' 'sha256-{report_hash}'" if request.url.path.startswith("/reports/") else "'self'"
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src {scripts}; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        return response

    app.add_middleware(NegotiatedGZip, minimum_size=512, compresslevel=5)
    app.add_middleware(BaseHTTPMiddleware, dispatch=protect)
    return app


def serve(args):
    import uvicorn

    uvicorn.run(
        create_app(args),
        host="127.0.0.1",
        port=args.port,
        workers=1,
        proxy_headers=False,
        ws="none",
        access_log=False,
    )


__all__ = [
    "MAX_BODY",
    "MAX_CASES",
    "MAX_STRATEGIES",
    "STATIC",
    "create_app",
    "inputs",
    "request_json",
    "serve",
    "validate",
]
