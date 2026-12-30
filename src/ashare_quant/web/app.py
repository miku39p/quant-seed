"""Loopback-only HTTP interface. External access requires a trusted Cloudflare Tunnel."""

import base64
import hashlib
import json
import logging
import math
import re
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route

from ..batch import MAX_ACCOUNTS, expand_grid, study_metadata
from ..config import (BENCHMARKS, DEFAULT_BENCHMARK, TRADING_DEFAULTS, UNIVERSES, _unique,
                      benchmark_code, parse_config, trading_options)
from ..data import manager, snapshot
from ..periods import PeriodError, resolve_periods
from ..risk import grouped_presets, resolve_risk_input
from . import daily, factor_archive, jobs, results, risk as risk_api, signal_tracks
from . import paper as desk
from .models import catalog
from .access import Access
from .resources import free_disk_bytes, load_resources

STATIC = Path(__file__).parent / "static"
MAX_BODY = 65536
MAX_CASES = 6
MAX_STRATEGIES = 8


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
        return json.loads(raw, object_pairs_hook=_unique, parse_float=_finite, parse_constant=_finite)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("请求 JSON 无效") from exc


def inputs(data):
    from .ai_config import status as ai_status
    calendar = data / "calendars/day.txt"
    days = calendar.read_text().split() if calendar.is_file() else []
    return dict(screening=True, candidates=True, regimes=True, factor_ai=ai_status(), max_cases=MAX_CASES, max_strategies=MAX_STRATEGIES, max_batch_accounts=MAX_ACCOUNTS,
                **catalog(), universes=UNIVERSES, trading=trading_options({}),
                benchmarks=BENCHMARKS, default_benchmark=DEFAULT_BENCHMARK,
                risk_presets=grouped_presets(),
                first=days[0] if days else None, last=days[-1] if days else None, snapshot=data.resolve().name)


def validate(body, data):
    from ..quality import benchmark_windows
    fields = {"cash", "config", "trading"}
    required = (fields | {"start", "end"}, fields | {"periods"})
    if not isinstance(body, dict) or set(body) - {"name", "batch", "benchmark", "analysis"} not in required:
        raise ValueError("请填写策略、时间、资金和交易设置")
    name = body.get("name", "")
    if not isinstance(name, str) or len(name) > 80 or any(ord(c) < 32 for c in name):
        raise ValueError("回测名称须为单行文本，最多 80 个字符")
    periods = resolve_periods(data, body["periods"] if "periods" in body else
                              [dict(start=body["start"], end=body["end"])])
    cash = body["cash"]
    if type(cash) not in (int, float) or not math.isfinite(cash) or cash <= 0:
        raise ValueError("初始资金必须为有限正数")
    costs = body["trading"]
    if not isinstance(costs, dict) or costs.keys() - TRADING_DEFAULTS.keys() or None in costs.values():
        raise ValueError("交易设置无效")
    raw_cfg = body["config"]
    if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("cases"), dict):
        raw_cfg = json.loads(json.dumps(raw_cfg, allow_nan=False))
        for case_obj in raw_cfg["cases"].values():
            if isinstance(case_obj, dict):
                if "signal_risk" in case_obj:
                    snap = resolve_risk_input(case_obj["signal_risk"], "signal")
                    if snap is None:
                        del case_obj["signal_risk"]
                    else:
                        case_obj["signal_risk"] = snap
                if "account_risk" in case_obj:
                    snap = resolve_risk_input(case_obj["account_risk"], "account")
                    if snap is None:
                        del case_obj["account_risk"]
                    else:
                        case_obj["account_risk"] = snap
    config, cases = parse_config(json.dumps(raw_cfg, allow_nan=False))
    if len(cases) > MAX_CASES:
        raise ValueError(f"每次回测最多 {MAX_CASES} 个方案，请分次提交")
    if any(len(c.signals) > MAX_STRATEGIES for c in cases.values()):
        raise ValueError(f"每个方案最多 {MAX_STRATEGIES} 个策略")
    if "analysis" in body:
        analysis = body["analysis"]
        if ("batch" in body or len(periods) < 2 or not isinstance(analysis, dict)
                or analysis.keys() - {"study", "source"}):
            raise ValueError("时间区间分析需要至少两个区间和有效的分析设置")
        if len(cases) * len(periods) > MAX_ACCOUNTS:
            raise ValueError(f"单次最多 {MAX_ACCOUNTS} 个独立账户")
        body = dict(body, analysis=study_metadata(analysis))
    if "batch" in body:
        expand_grid(config, cases, body["batch"], periods, trading=trading_options(costs), data=data)
    benchmark = benchmark_code(body.get("benchmark", DEFAULT_BENCHMARK))
    benchmark_windows(data, benchmark, periods)
    return dict(body, name=name.strip(), benchmark=benchmark, config=config,
                trading=trading_options(costs), data=str(data.resolve()))


def _save_flag(payload):
    save = payload.get("save", True)
    if type(save) is not bool:
        raise ValueError("save 必须为布尔值")
    return save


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

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def tracked_signals(request):
        params = request.path_params
        if "key" in params:
            return JSONResponse(signal_tracks.detail(active(), **params))
        return JSONResponse(signal_tracks.overview(active(), include_sources="records" not in request.query_params))

    def signal_events(request):
        return JSONResponse(signal_tracks.events(request.path_params["key"],
                                                 after=int(request.query_params.get("after", "0"))))

    def archived(run_id):
        _, config, _ = results.load(run_id)
        return snapshot.for_run(args.data, config)

    @asynccontextmanager
    async def lifespan(app):
        with jobs.engine_lock("server"), manager.local_worker(args.data, policy.min_free_disk_mb):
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

    def factor_archives(request):
        params = request.path_params
        if "archive_id" in params:
            return JSONResponse(factor_archive.detail(params["archive_id"]))
        q = request.query_params
        return JSONResponse(factor_archive.listing(q.get("kind"), q.get("favorite") in ("1", "true"),
                                                   q.get("q", "")))

    def factor_compare(request):
        return JSONResponse(factor_archive.compare(request.query_params.get("ids", "")))

    async def factor_archive_write(request):
        body = await request_json(request, allow_empty=True)
        if isinstance(body, JSONResponse):
            return body
        params = request.path_params
        if "archive_id" in params:
            if request.method == "DELETE":
                return JSONResponse(await run_in_threadpool(factor_archive.delete, params["archive_id"]))
            return JSONResponse(await run_in_threadpool(factor_archive.update, params["archive_id"], body))
        if not isinstance(body, dict) or set(body) != {"ids"}:
            raise ValueError("请选择要对比的研究归档")
        return JSONResponse(await run_in_threadpool(factor_archive.compare, body["ids"]))

    def check_data(body):
        with jobs.engine_lock():
            from ..quality import scan
            return scan(active(body), body)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def run_factor(body):
        if not isinstance(body, dict):
            raise ValueError("请求格式无效")
        allowed = {"key", "universe", "start", "end", "horizons", "groups", "params", "snapshot", "save"}
        unknown = set(body) - allowed
        if unknown:
            raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
        payload = dict(body)
        data = active(payload)
        with jobs.engine_lock():
            from ..research import evaluate_factor
            save = _save_flag(payload)
            result = evaluate_factor(
                data,
                key=payload.get("key"),
                universe=payload.get("universe", "csi300"),
                start=payload.get("start"),
                end=payload.get("end"),
                horizons=payload.get("horizons"),
                groups=payload.get("groups", 5),
                params=payload.get("params"),
            )
            return dict(result, archive_id=factor_archive.save_single(result) if save else None)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def run_corr(body):
        if not isinstance(body, dict):
            raise ValueError("请求格式无效")
        unknown = set(body) - {"items", "universe", "start", "end", "threshold", "snapshot", "save"}
        if unknown:
            raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
        payload = dict(body)
        data = active(payload)
        with jobs.engine_lock():
            from ..research.factor import DEFAULT_CORR_THRESHOLD, evaluate_correlation
            save = _save_flag(payload)
            result = evaluate_correlation(
                data,
                items=payload.get("items"),
                universe=payload.get("universe", "csi300"),
                start=payload.get("start"),
                end=payload.get("end"),
                threshold=payload.get("threshold", DEFAULT_CORR_THRESHOLD),
            )
            return dict(result, archive_id=factor_archive.save_corr(result) if save else None)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def run_regime_classify(body):
        from . import regimes
        payload = dict(body) if isinstance(body, dict) else body
        return regimes.classify(active(payload), payload)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def run_regime_factors(body):
        from . import regimes
        payload = dict(body) if isinstance(body, dict) else body
        data = active(payload)
        with jobs.engine_lock():
            return regimes.analyze_factors(data, payload)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def run_regime_backtests(body):
        from ..cleanup import archive_lock
        from . import regimes
        payload = dict(body) if isinstance(body, dict) else body
        data = active(payload)
        with archive_lock():
            return regimes.analyze_backtests(data, payload)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def paper_overview(request):
        from ..paper import overview
        return JSONResponse(overview(active()))

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def paper_preview(request):
        from ..paper import preview_open
        raw_id = request.query_params.get("track_id", "")
        if not raw_id.isdigit():
            raise ValueError("请选择有效的信号记录")
        start = request.query_params.get("start", "")
        return JSONResponse(preview_open(active(), int(raw_id), start))

    def check_account(request):
        from ..cleanup import archive_lock
        with jobs.engine_lock(), archive_lock():
            from .audit import audit
            try:
                data = archived(request.path_params["run_id"])
                if not (data / "calendars/day.txt").is_file():
                    raise ValueError("原行情快照已清理或不可用，无法核对。仍可查看归档结果。")
                return JSONResponse(audit(data, **request.path_params))
            except (KeyError, IndexError, ZeroDivisionError) as exc:
                raise ValueError("回测归档或行情记录不完整，无法核对") from exc

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def screen_check(body):
        from .screening import check
        payload = dict(body) if isinstance(body, dict) else body
        return check(payload, active(payload))

    def enqueue(body, token, kind):
        with manager.backtest_submission():
            if kind in ("/api/factor/screens", "/api/combinations"):
                from . import candidates
                if kind == "/api/combinations":
                    from .combinations import prepare
                else:
                    from .screening import prepare
                # Candidate delete/admit must not interleave between resolving candidates and queueing the job.
                with candidates.guard():
                    request = ["combination", body] if kind == "/api/combinations" else body
                    request_hash = jobs.screen_request_hash(request) if token else None
                    prior = jobs.screen_replay(token, request_hash)
                    if prior:
                        return prior
                    payload = prepare(body, active(body))
                    return jobs.submit(payload, policy.max_queued_jobs, token, screen_hash=request_hash)
            payload = validate(body, active(body))
            return jobs.submit(payload, policy.max_queued_jobs, token)

    async def submit(request):
        body = await request_json(request, allow_empty=request.method == "DELETE" or request.url.path.endswith("/admit"))
        if isinstance(body, JSONResponse):
            return body
        if request.url.path == "/api/market":
            if isinstance(body, dict) and body.get("action") == "schedule":
                return JSONResponse(await run_in_threadpool(manager.set_schedule, body, args.data))
            return JSONResponse(await run_in_threadpool(manager.submit, body, args.data), 202)
        if request.url.path == "/api/factor/daily":
            return JSONResponse(await run_in_threadpool(daily.command, body, args.data, policy.max_queued_jobs))
        if request.url.path == "/api/quality":
            return JSONResponse(await run_in_threadpool(check_data, body))
        if request.url.path in ("/api/factor/ai/config", "/api/factor/ai/models"):
            from .ai_config import list_models, save
            action = save if request.url.path.endswith("/config") else list_models
            return JSONResponse(await run_in_threadpool(action, body))
        if request.url.path == "/api/factor/ai":
            from .factor_ai import propose
            return JSONResponse(await run_in_threadpool(propose, body))
        if request.url.path == "/api/factor/candidates":
            from .candidates import create as create_candidate
            return JSONResponse(await run_in_threadpool(create_candidate, body), 201)
        if "candidate_id" in request.path_params:
            from .candidates import admit as admit_candidate, delete as delete_candidate, update as update_candidate
            cid = request.path_params["candidate_id"]
            if request.url.path.endswith("/track"):
                from .tracking import activate
                return JSONResponse(await run_in_threadpool(activate, cid, body, active), 201)
            if request.url.path.endswith("/admit"):
                return JSONResponse(await run_in_threadpool(admit_candidate, cid, body))
            if request.method == "DELETE":
                return JSONResponse(await run_in_threadpool(delete_candidate, cid))
            return JSONResponse(await run_in_threadpool(update_candidate, cid, body))
        if "combo_id" in request.path_params:
            from .tracking import activate_combination
            return JSONResponse(await run_in_threadpool(
                activate_combination, request.path_params["combo_id"], body, active), 201)
        if request.url.path == "/api/factor/screens/check":
            return JSONResponse(await run_in_threadpool(screen_check, body))
        if request.url.path == "/api/factor/run":
            return JSONResponse(await run_in_threadpool(run_factor, body))
        if request.url.path == "/api/factor/corr":
            return JSONResponse(await run_in_threadpool(run_corr, body))
        if request.url.path == "/api/regimes/rules":
            from . import regimes
            return JSONResponse(await run_in_threadpool(regimes.create_rule, body), 201)
        if "rule_id" in request.path_params:
            from . import regimes
            rid = request.path_params["rule_id"]
            if request.method == "DELETE":
                return JSONResponse(await run_in_threadpool(regimes.delete_rule, rid))
            return JSONResponse(await run_in_threadpool(regimes.update_rule, rid, body))
        if request.url.path == "/api/regimes/classify":
            return JSONResponse(await run_in_threadpool(run_regime_classify, body))
        if request.url.path == "/api/regimes/factors":
            return JSONResponse(await run_in_threadpool(run_regime_factors, body))
        if request.url.path == "/api/regimes/backtests":
            return JSONResponse(await run_in_threadpool(run_regime_backtests, body))
        if request.url.path == "/api/factor/lab":
            from ..research.lab import create_factor
            return JSONResponse(await run_in_threadpool(create_factor, body), 201)
        if request.url.path == "/api/factor/lab/preview":
            from ..research.lab import preview_factor
            payload = dict(body) if isinstance(body, dict) else body
            params = payload.pop("params", None) if isinstance(payload, dict) else None
            return JSONResponse(await run_in_threadpool(preview_factor, payload, params))
        if "factor_id" in request.path_params:
            from ..research.lab import delete_factor, set_favorite, update_factor
            factor_id = request.path_params["factor_id"]
            if request.method == "DELETE":
                return JSONResponse(await run_in_threadpool(delete_factor, factor_id))
            if request.method == "PATCH":
                return JSONResponse(await run_in_threadpool(set_favorite, factor_id, body))
            return JSONResponse(await run_in_threadpool(update_factor, factor_id, body))
        if request.url.path == "/api/risk":
            return JSONResponse(await run_in_threadpool(risk_api.create, body), 201)
        if "preset_id" in request.path_params:
            pid = request.path_params["preset_id"]
            if request.method == "DELETE":
                return JSONResponse(await run_in_threadpool(risk_api.delete, pid))
            return JSONResponse(await run_in_threadpool(risk_api.update, pid, body))
        if request.url.path == "/api/paper":
            return JSONResponse(await run_in_threadpool(desk.command, body, active))
        if request.url.path == "/api/signals/records":
            return JSONResponse(await run_in_threadpool(signal_tracks.command, body, active))
        if request.url.path.endswith("/validation"):
            return JSONResponse(await run_in_threadpool(results.robustness_details, request.path_params["run_id"], body))
        if "key" in request.path_params:
            if not isinstance(body, dict) or set(body) != {"cases"} or not isinstance(body["cases"], list):
                raise ValueError("请确认要删除的方案")
            try:
                await run_in_threadpool(results.delete_case, **request.path_params, expected_keys=body["cases"])
            except (OSError, KeyError, IndexError, StopIteration) as exc:
                if isinstance(exc, FileNotFoundError):
                    raise
                raise ValueError("归档异常，无法删除方案") from exc
            return JSONResponse({"ok": True})
        if "run_id" in request.path_params:
            updated = await run_in_threadpool(results.annotate, request.path_params["run_id"], body)
            return JSONResponse(updated)
        key = await run_in_threadpool(enqueue, body, request.headers.get("idempotency-key"),
                                      request.url.path)
        return JSONResponse(dict(id=key), 202)

    def cancel(request):
        jobs.cancel(request.path_params["key"])
        return JSONResponse({"ok": True})

    def records(request):
        q = request.query_params
        return JSONResponse(results.records(**request.path_params, date=q.get("date"), page=int(q.get("page", 1))))

    def stock_pnl(request):
        return JSONResponse(results.stock_pnl(**request.path_params))

    def series(request):
        return JSONResponse(results.series(**request.path_params, daily=request.query_params.get("daily") == "1"))

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def benchmark(request):
        query = request.query_params
        curve = int(query["period"]) if "period" in query else None
        _, config, _ = results.load(request.path_params["run_id"])
        return JSONResponse(results.benchmark_view(snapshot.for_run(args.data, config), config,
                                                   query.get("code"), curve))

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def report(request):
        key = request.path_params.get("key")
        run_id = request.path_params["run_id"]
        try:
            content = results.report(run_id, key, link_cases=request.query_params.get("download") != "1",
                                     data=archived(run_id), benchmark=request.query_params.get("benchmark"))
        except (KeyError, IndexError, TypeError, OSError):
            raise FileNotFoundError from None
        response = HTMLResponse(content)
        if request.query_params.get("download") == "1":
            response.headers["Content-Disposition"] = f'attachment; filename="{run_id}-{key or "comparison"}.html"'
        return response

    def asset(request):
        name = request.path_params.get("name", "index.html")
        if name == "report.js":
            return FileResponse(STATIC.parents[1] / name)
        if name not in ("index.html", "app.js", "benchmark.js", "batch.js", "robustness.js", "market.js", "quality.js", "attribution.js", "management.js", "factor.js", "factor-ai.js", "candidates.js", "combinations.js", "overview.js", "regimes.js", "daily.js", "screening.js", "signals.js", "paper.js", "risk.js", "style.css"):
            raise FileNotFoundError
        return FileResponse(STATIC / name)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def options(request):
        return JSONResponse(dict(**inputs(active()), timeout_minutes=policy.job_timeout_minutes))

    def factor_meta(request):
        from ..research import factor_catalog
        return JSONResponse(factor_catalog())

    def ai_configuration(request):
        from .ai_config import configuration
        return JSONResponse(configuration())

    def factor_candidates(request):
        from .candidates import detail as candidate_detail, listing as list_candidates
        if "candidate_id" in request.path_params:
            return JSONResponse(candidate_detail(request.path_params["candidate_id"]))
        q = request.query_params
        return JSONResponse(list_candidates(q.get("status"), q.get("q", "")))

    def regime_rules(request):
        from . import regimes
        if "rule_id" in request.path_params:
            return JSONResponse(regimes.get_rule(request.path_params["rule_id"]))
        return JSONResponse(regimes.list_rules())

    def factor_lab(request):
        from ..research.lab import get_factor, lab_catalog
        if "factor_id" in request.path_params:
            return JSONResponse(get_factor(request.path_params["factor_id"]))
        return JSONResponse(lab_catalog())

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def daily_overview(request):
        params = request.query_params
        return JSONResponse(daily.overview(args.data, int(params.get("page", 1)), params.get("view", "current"),
                                           params.get("q", "").strip(), job=params.get("job")))

    def research_overview(request):
        from .research_overview import overview
        return JSONResponse(overview())

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def combinations(request):
        from ..quality import calendar
        from .combinations import catalog, records
        if "combo_id" in request.path_params:
            return JSONResponse(records(request.path_params["combo_id"]))
        groups = catalog()
        data = active()
        ready = any(len(g["members"]) >= 2 for g in groups)
        days = calendar(data) if ready and (data / "calendars/day.txt").is_file() else []
        return JSONResponse(dict(groups=groups, reports=records(), days=days))

    def screens(request):
        from .screening import records
        return JSONResponse(records(request.path_params.get("job")))

    def experiments(request):
        from ..trials import listing
        q = request.query_params
        return JSONResponse(listing(q.get("q", ""), int(q.get("page", "1")), q.get("run"), q.get("study")))

    def queue(request):
        return JSONResponse(dict(jobs=jobs.recent(), free=jobs.available_mb(), minimum=policy.min_available_memory_mb,
                                 disk=jobs.free_disk_mb(), disk_bytes=free_disk_bytes(),
                                 disk_minimum=policy.min_free_disk_mb, market_busy=manager.is_busy()))

    prefix = "/api/runs/{run_id}/{key}"
    app = Starlette(lifespan=lifespan, routes=[
        Route("/", asset), Route("/static/{name}", asset),
        Route("/api/options", options),
        Route("/api/market", lambda r: JSONResponse(manager.status(args.data))),
        Route("/api/market", submit, methods=["POST"]),
        Route("/api/quality", submit, methods=["POST"]),
        Route("/api/factor/catalog", factor_meta),
        Route("/api/research/overview", research_overview),
        Route("/api/factor/daily", daily_overview),
        Route("/api/factor/daily", submit, methods=["POST"]),
        Route("/api/factor/ai", submit, methods=["POST"]),
        Route("/api/factor/ai/config", ai_configuration),
        Route("/api/factor/ai/config", submit, methods=["POST"]),
        Route("/api/factor/ai/models", submit, methods=["POST"]),
        Route("/api/factor/candidates", factor_candidates),
        Route("/api/factor/candidates", submit, methods=["POST"]),
        Route("/api/factor/candidates/{candidate_id:int}", factor_candidates),
        Route("/api/factor/candidates/{candidate_id:int}", submit, methods=["PATCH", "DELETE"]),
        Route("/api/factor/candidates/{candidate_id:int}/admit", submit, methods=["POST"]),
        Route("/api/factor/candidates/{candidate_id:int}/track", submit, methods=["POST"]),
        Route("/api/regimes/rules", regime_rules),
        Route("/api/regimes/rules", submit, methods=["POST"]),
        Route("/api/regimes/rules/{rule_id:int}", regime_rules),
        Route("/api/regimes/rules/{rule_id:int}", submit, methods=["PUT", "DELETE"]),
        Route("/api/regimes/classify", submit, methods=["POST"]),
        Route("/api/regimes/factors", submit, methods=["POST"]),
        Route("/api/regimes/backtests", submit, methods=["POST"]),
        Route("/api/combinations", combinations),
        Route("/api/combinations", submit, methods=["POST"]),
        Route("/api/combinations/{combo_id}", combinations),
        Route("/api/combinations/{combo_id}/track", submit, methods=["POST"]),
        Route("/api/factor/screens", screens),
        Route("/api/factor/screens/check", submit, methods=["POST"]),
        Route("/api/factor/screens/{job}", screens),
        Route("/api/factor/screens", submit, methods=["POST"]),
        Route("/api/factor/run", submit, methods=["POST"]),
        Route("/api/factor/corr", submit, methods=["POST"]),
        Route("/api/factor/lab", factor_lab),
        Route("/api/factor/lab", submit, methods=["POST"]),
        Route("/api/factor/lab/preview", submit, methods=["POST"]),
        Route("/api/factor/lab/{factor_id:int}", factor_lab),
        Route("/api/factor/lab/{factor_id:int}", submit, methods=["PUT", "PATCH", "DELETE"]),
        Route("/api/factor/archive", factor_archives),
        Route("/api/factor/archive/compare", factor_compare),
        Route("/api/factor/archive/compare", factor_archive_write, methods=["POST"]),
        Route("/api/factor/archive/{archive_id:int}", factor_archives),
        Route("/api/factor/archive/{archive_id:int}", factor_archive_write, methods=["PATCH", "DELETE"]),
        Route("/api/risk", lambda r: JSONResponse(risk_api.overview())),
        Route("/api/risk", submit, methods=["POST"]),
        Route("/api/risk/{preset_id:int}", lambda r: JSONResponse(risk_api.detail(r.path_params["preset_id"]))),
        Route("/api/risk/{preset_id:int}", submit, methods=["PUT", "DELETE"]),
        Route("/api/paper", paper_overview),
        Route("/api/paper", submit, methods=["POST"]),
        Route("/api/paper/preview", paper_preview),
        Route("/api/paper/accounts/{account_id:int}", desk.reader(active)),
        Route("/api/paper/accounts/{account_id:int}/history", desk.reader(active)),
        Route("/api/paper/accounts/{account_id:int}/session", desk.reader(active)),
        Route("/api/paper/accounts/{account_id:int}/pending", desk.reader(active)),
        Route("/api/paper/accounts/{account_id:int}/stocks", desk.reader(active)),
        Route("/api/paper/accounts/{account_id:int}/stocks/{instrument}", desk.reader(active)),
        Route("/api/signals/records", tracked_signals),
        Route("/api/signals/records", submit, methods=["POST"]),
        Route("/api/signals/records/{key:int}", tracked_signals),
        Route("/api/signals/records/{key:int}/events", signal_events),
        Route("/api/signals/records/{key:int}/events/{event_id:int}", tracked_signals),
        Route("/api/models", lambda r: JSONResponse(catalog())),
        Route("/api/runs", lambda r: JSONResponse(results.history())),
        Route("/api/runs/reindex", lambda r: JSONResponse(results.history(force=True)), methods=["POST"]),
        Route("/api/runs/{run_id}/batch", lambda r: JSONResponse(
            results.batch_details(r.path_params["run_id"], hide_validation=True))),
        Route("/api/trials", experiments),
        Route("/api/runs/{run_id}/robustness", lambda r: JSONResponse(results.robustness_details(r.path_params["run_id"]))),
        Route("/api/runs/{run_id}/validation", submit, methods=["POST"]),
        Route("/api/runs/{run_id}/notes", submit, methods=["POST"]),
        Route("/api/jobs/{key}/options", lambda r: JSONResponse(jobs.retry_options(r.path_params["key"]))),
        Route("/api/jobs", queue), Route("/api/jobs", submit, methods=["POST"]),
        Route("/api/jobs/{key}/cancel", cancel, methods=["POST"]),
        Route("/api/runs/{run_id}/benchmark", benchmark),
        Route(prefix + "/delete", submit, methods=["POST"]),
        Route(prefix + "/audit", check_account),
        Route(prefix + "/series", series),
        Route(prefix + "/attribution", lambda r: JSONResponse(results.attribution(**r.path_params))),
        Route(prefix + "/risk_events", lambda r: JSONResponse(results.risk_events(**r.path_params))),
        Route(prefix + "/stocks", stock_pnl),
        Route(prefix + "/stocks/{instrument}", stock_pnl),
        Route(prefix + "/{name}", records),
        Route("/reports/{run_id}/comparison.html", report),
        Route("/reports/{run_id}/cases/{key}/report.html", report),
    ])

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
                if part.isdecimal() and (len(part) > 19 or int(part) > 2**63 - 1):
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
        except jobs.Busy as exc:
            response = JSONResponse({"error": str(exc)}, 409)
        except PeriodError as exc:
            response = JSONResponse({"error": str(exc), "period": exc.index}, 400)
        except (ValueError, TypeError, OverflowError, RecursionError) as exc:
            response = JSONResponse({"error": str(exc)[:400]}, 400)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        scripts = f"'self' 'sha256-{report_hash}'" if request.url.path.startswith("/reports/") else "'self'"
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src {scripts}; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
        return response

    app.add_middleware(BaseHTTPMiddleware, dispatch=protect)
    return app


def serve(args):
    import uvicorn

    uvicorn.run(create_app(args), host="127.0.0.1", port=args.port, workers=1, proxy_headers=False,
                ws="none", access_log=False)
