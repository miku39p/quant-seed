"""Backtest submission, job queue, archived runs, trials, and HTML report routes."""

import json
import math

from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from ...batch import MAX_ACCOUNTS, expand_grid, study_metadata
from ...config import DEFAULT_BENCHMARK, TRADING_DEFAULTS, benchmark_code, parse_config, trading_options
from ...data import manager
from ...periods import resolve_periods
from ...resources import free_disk_bytes
from ...risk import resolve_risk_input
from ...runtime import engine_lock
from .. import jobs, results
from . import AppContext, json_endpoint
from .system import MAX_CASES, MAX_STRATEGIES


def validate(body, data):
    from ...quality import benchmark_windows

    fields = {"cash", "config", "trading"}
    required = (fields | {"start", "end"}, fields | {"periods"})
    if not isinstance(body, dict) or set(body) - {"name", "batch", "benchmark", "analysis"} not in required:
        raise ValueError("请填写策略、时间、资金和交易设置")
    name = body.get("name", "")
    if not isinstance(name, str) or len(name) > 80 or any(ord(c) < 32 for c in name):
        raise ValueError("回测名称须为单行文本，最多 80 个字符")
    periods = resolve_periods(
        data,
        body["periods"] if "periods" in body else [dict(start=body["start"], end=body["end"])],
    )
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
    return dict(
        body,
        name=name.strip(),
        benchmark=benchmark,
        config=config,
        trading=trading_options(costs),
        data=str(data.resolve()),
    )


def routes(ctx: AppContext):
    def enqueue_backtest(body, request):
        with manager.backtest_submission():
            payload = validate(body, ctx.active(body))
            key = jobs.submit(payload, ctx.policy.max_queued_jobs, request.headers.get("idempotency-key"))
        return dict(id=key)

    def cancel(request):
        jobs.cancel(request.path_params["key"])
        return JSONResponse({"ok": True})

    def queue(request):
        return JSONResponse(dict(
            jobs=jobs.recent(),
            free=jobs.available_mb(),
            minimum=ctx.policy.min_available_memory_mb,
            disk=jobs.free_disk_mb(),
            disk_bytes=free_disk_bytes(),
            disk_minimum=ctx.policy.min_free_disk_mb,
            market_busy=manager.is_busy(),
        ))

    def experiments(request):
        from ...trials import listing

        q = request.query_params
        return JSONResponse(listing(q.get("q", ""), int(q.get("page", "1")), q.get("run"), q.get("study")))

    def validation_details(body, request):
        return results.robustness_details(request.path_params["run_id"], body)

    def annotate_run(body, request):
        return results.annotate(request.path_params["run_id"], body)

    def delete_case(body, request):
        if not isinstance(body, dict) or set(body) != {"cases"} or not isinstance(body["cases"], list):
            raise ValueError("请确认要删除的方案")
        try:
            results.delete_case(**request.path_params, expected_keys=body["cases"])
        except (OSError, KeyError, IndexError, StopIteration) as exc:
            if isinstance(exc, FileNotFoundError):
                raise
            raise ValueError("归档异常，无法删除方案") from exc
        return {"ok": True}

    def check_account(request):
        from ...cleanup import archive_lock
        with engine_lock(), archive_lock():
            from ..audit import audit
            try:
                data = ctx.archived(request.path_params["run_id"])
                if not (data / "calendars/day.txt").is_file():
                    raise ValueError("原行情快照已清理或不可用，无法核对。仍可查看归档结果。")
                return JSONResponse(audit(data, **request.path_params))
            except (KeyError, IndexError, ZeroDivisionError) as exc:
                raise ValueError("回测归档或行情记录不完整，无法核对") from exc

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
        _, config, manifest = results.load(request.path_params["run_id"])
        required = None
        if curve is None and "periods" in config and "batch" not in config:
            required = {i for case in manifest["cases"].values()
                        for i, part in enumerate(case["periods"], 1) if part["status"] == "success"}
        return JSONResponse(results.benchmark_view(
            ctx.active(), config, query.get("code"), curve, required=required,
        ))

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def report(request):
        key = request.path_params.get("key")
        run_id = request.path_params["run_id"]
        try:
            content = results.report(
                run_id,
                key,
                link_cases=request.query_params.get("download") != "1",
                data=ctx.active(),
                benchmark=request.query_params.get("benchmark"),
            )
        except (KeyError, IndexError, TypeError, OSError):
            raise FileNotFoundError from None
        response = HTMLResponse(content)
        if request.query_params.get("download") == "1":
            response.headers["Content-Disposition"] = f'attachment; filename="{run_id}-{key or "comparison"}.html"'
        return response

    prefix = "/api/runs/{run_id}/{key}"
    return [
        Route("/api/runs", lambda r: JSONResponse(results.history())),
        Route("/api/runs/reindex", lambda r: JSONResponse(results.history(force=True)), methods=["POST"]),
        Route("/api/runs/{run_id}/batch", lambda r: JSONResponse(
            results.batch_details(r.path_params["run_id"], hide_validation=True))),
        Route("/api/trials", experiments),
        Route("/api/runs/{run_id}/robustness", lambda r: JSONResponse(results.robustness_details(r.path_params["run_id"]))),
        Route("/api/runs/{run_id}/validation", json_endpoint(validation_details), methods=["POST"]),
        Route("/api/runs/{run_id}/notes", json_endpoint(annotate_run), methods=["POST"]),
        Route("/api/jobs/{key}/options", lambda r: JSONResponse(jobs.retry_options(r.path_params["key"]))),
        Route("/api/jobs", queue),
        Route("/api/jobs", json_endpoint(enqueue_backtest, status=202), methods=["POST"]),
        Route("/api/jobs/{key}/cancel", cancel, methods=["POST"]),
        Route("/api/runs/{run_id}/benchmark", benchmark),
        Route(prefix + "/delete", json_endpoint(delete_case), methods=["POST"]),
        Route(prefix + "/audit", check_account),
        Route(prefix + "/series", series),
        Route(prefix + "/attribution", lambda r: JSONResponse(results.attribution(**r.path_params))),
        Route(prefix + "/risk_events", lambda r: JSONResponse(results.risk_events(**r.path_params))),
        Route(prefix + "/stocks", stock_pnl),
        Route(prefix + "/stocks/{instrument}", stock_pnl),
        Route(prefix + "/{name}", records),
        Route("/reports/{run_id}/comparison.html", report),
        Route("/reports/{run_id}/cases/{key}/report.html", report),
    ]
