"""Factor research, factor lab, archives, AI proposals, candidates, screening, regimes, combinations, daily, and overview routes."""

from starlette.responses import JSONResponse
from starlette.routing import Route

from ...data import manager
from ...runtime import engine_lock
from .. import daily, factor_archive, jobs
from ..relative import combination_prices, screen_prices
from . import AppContext, json_endpoint


def _save_flag(payload):
    save = payload.get("save", True)
    if type(save) is not bool:
        raise ValueError("save 必须为布尔值")
    return save


def routes(ctx: AppContext):
    def factor_meta(request):
        from ...research import factor_catalog
        return JSONResponse(factor_catalog())

    def research_overview(request):
        from ..research_overview import overview
        return JSONResponse(overview())

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def daily_overview(request):
        params = request.query_params
        return JSONResponse(daily.overview(
            ctx.args.data,
            int(params.get("page", 1)),
            params.get("view", "current"),
            params.get("q", "").strip(),
            job=params.get("job"),
        ))

    def daily_write(body, request):
        return daily.command(body, ctx.args.data, ctx.policy.max_queued_jobs)

    def ai_configuration(request):
        from ..ai_config import configuration
        return JSONResponse(configuration())

    def ai_config_save(body, request):
        from ..ai_config import save
        return save(body)

    def ai_models(body, request):
        from ..ai_config import list_models
        return list_models(body)

    def ai_propose(body, request):
        from ..factor_ai import propose
        return propose(body)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def factor_candidates(request):
        from ..candidates import detail as candidate_detail, listing as list_candidates

        if "candidate_id" in request.path_params:
            detail = candidate_detail(request.path_params["candidate_id"])
            data = ctx.active()
            for run in detail["runs"]:
                screen_prices(data, run, [run])
            return JSONResponse(detail)
        q = request.query_params
        return JSONResponse(list_candidates(q.get("status"), q.get("q", "")))

    def create_candidate(body, request):
        from ..candidates import create
        return create(body)

    def mutate_candidate(body, request):
        from ..candidates import delete as delete_candidate, update as update_candidate

        cid = request.path_params["candidate_id"]
        if request.method == "DELETE":
            return delete_candidate(cid)
        return update_candidate(cid, body)

    def admit_candidate(body, request):
        from ..candidates import admit
        return admit(request.path_params["candidate_id"], body)

    def track_candidate(body, request):
        from ..tracking import activate
        return activate(request.path_params["candidate_id"], body, ctx.active)

    def regime_rules(request):
        from .. import regimes

        if "rule_id" in request.path_params:
            return JSONResponse(regimes.get_rule(request.path_params["rule_id"]))
        return JSONResponse(regimes.list_rules())

    def create_regime_rule(body, request):
        from .. import regimes
        return regimes.create_rule(body)

    def mutate_regime_rule(body, request):
        from .. import regimes

        rid = request.path_params["rule_id"]
        if request.method == "DELETE":
            return regimes.delete_rule(rid)
        return regimes.update_rule(rid, body)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def run_regime_classify(body, request):
        from .. import regimes

        payload = dict(body) if isinstance(body, dict) else body
        return regimes.classify(ctx.active(payload), payload)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def run_regime_factors(body, request):
        from .. import regimes

        payload = dict(body) if isinstance(body, dict) else body
        data = ctx.active(payload)
        with engine_lock():
            return regimes.analyze_factors(data, payload)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def run_regime_backtests(body, request):
        from ...cleanup import archive_lock
        from .. import regimes

        payload = dict(body) if isinstance(body, dict) else body
        data = ctx.active(payload)
        with archive_lock():
            return regimes.analyze_backtests(data, payload)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def combinations_get(request):
        from ...quality import calendar
        from ..combinations import catalog, records

        if "combo_id" in request.path_params:
            report = records(request.path_params["combo_id"])
            combination_prices(ctx.active(), report)
            return JSONResponse(report)
        groups = catalog()
        data = ctx.active()
        ready = any(len(g["members"]) >= 2 for g in groups)
        days = calendar(data) if ready and (data / "calendars/day.txt").is_file() else []
        return JSONResponse(dict(groups=groups, reports=records(), days=days))

    def enqueue_guarded(body, request, *, is_combination):
        from .. import candidates
        if is_combination:
            from ..combinations import prepare
        else:
            from ..screening import prepare

        token = request.headers.get("idempotency-key")
        with manager.backtest_submission(), candidates.guard():
            req = ["combination", body] if is_combination else body
            request_hash = jobs.screen_request_hash(req) if token else None
            prior = jobs.screen_replay(token, request_hash)
            if prior:
                return dict(id=prior)
            payload = prepare(body, ctx.active(body))
            key = jobs.submit(payload, ctx.policy.max_queued_jobs, token, screen_hash=request_hash)
            return dict(id=key)

    def enqueue_combination(body, request):
        return enqueue_guarded(body, request, is_combination=True)

    def track_combination(body, request):
        from ..tracking import activate_combination
        return activate_combination(request.path_params["combo_id"], body, ctx.active)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def screens_get(request):
        from ..screening import records
        job = request.path_params.get("job")
        report = records(job)
        if job:
            screen_prices(ctx.active(), report["plan"], report["items"])
        return JSONResponse(report)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def screen_check(body, request):
        from ..screening import check

        payload = dict(body) if isinstance(body, dict) else body
        return check(payload, ctx.active(payload))

    def enqueue_screen(body, request):
        return enqueue_guarded(body, request, is_combination=False)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def run_factor(body, request):
        if not isinstance(body, dict):
            raise ValueError("请求格式无效")
        allowed = {"key", "universe", "start", "end", "horizons", "groups", "params", "snapshot", "save"}
        unknown = set(body) - allowed
        if unknown:
            raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
        payload = dict(body)
        data = ctx.active(payload)
        with engine_lock():
            from ...research import evaluate_factor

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
    def run_corr(body, request):
        if not isinstance(body, dict):
            raise ValueError("请求格式无效")
        unknown = set(body) - {"items", "universe", "start", "end", "threshold", "snapshot", "save"}
        if unknown:
            raise ValueError(f"包含不支持的字段：{', '.join(sorted(unknown))}")
        payload = dict(body)
        data = ctx.active(payload)
        with engine_lock():
            from ...research.factor import DEFAULT_CORR_THRESHOLD, evaluate_correlation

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

    def factor_lab_get(request):
        from ...research.lab import get_factor, lab_catalog

        if "factor_id" in request.path_params:
            return JSONResponse(get_factor(request.path_params["factor_id"]))
        return JSONResponse(lab_catalog())

    def factor_lab_create(body, request):
        from ...research.lab import create_factor
        return create_factor(body)

    def factor_lab_preview(body, request):
        from ...research.lab import preview_factor

        payload = dict(body) if isinstance(body, dict) else body
        params = payload.pop("params", None) if isinstance(payload, dict) else None
        return preview_factor(payload, params)

    def factor_lab_mutate(body, request):
        from ...research.lab import delete_factor, set_favorite, update_factor

        factor_id = request.path_params["factor_id"]
        if request.method == "DELETE":
            return delete_factor(factor_id)
        if request.method == "PATCH":
            return set_favorite(factor_id, body)
        return update_factor(factor_id, body)

    def factor_archives_get(request):
        params = request.path_params
        if "archive_id" in params:
            return JSONResponse(factor_archive.detail(params["archive_id"]))
        q = request.query_params
        return JSONResponse(factor_archive.listing(
            q.get("kind"), q.get("favorite") in ("1", "true"), q.get("q", ""),
        ))

    def factor_compare_get(request):
        return JSONResponse(factor_archive.compare(request.query_params.get("ids", "")))

    def factor_compare_post(body, request):
        if not isinstance(body, dict) or set(body) != {"ids"}:
            raise ValueError("请选择要对比的研究归档")
        return factor_archive.compare(body["ids"])

    def factor_archive_mutate(body, request):
        archive_id = request.path_params["archive_id"]
        if request.method == "DELETE":
            return factor_archive.delete(archive_id)
        return factor_archive.update(archive_id, body)

    return [
        Route("/api/factor/catalog", factor_meta),
        Route("/api/research/overview", research_overview),
        Route("/api/factor/daily", daily_overview),
        Route("/api/factor/daily", json_endpoint(daily_write), methods=["POST"]),
        Route("/api/factor/ai", json_endpoint(ai_propose), methods=["POST"]),
        Route("/api/factor/ai/config", ai_configuration),
        Route("/api/factor/ai/config", json_endpoint(ai_config_save), methods=["POST"]),
        Route("/api/factor/ai/models", json_endpoint(ai_models), methods=["POST"]),
        Route("/api/factor/candidates", factor_candidates),
        Route("/api/factor/candidates", json_endpoint(create_candidate, status=201), methods=["POST"]),
        Route("/api/factor/candidates/{candidate_id:int}", factor_candidates),
        Route("/api/factor/candidates/{candidate_id:int}", json_endpoint(mutate_candidate, allow_empty="delete"), methods=["PATCH", "DELETE"]),
        Route("/api/factor/candidates/{candidate_id:int}/admit", json_endpoint(admit_candidate, allow_empty=True), methods=["POST"]),
        Route("/api/factor/candidates/{candidate_id:int}/track", json_endpoint(track_candidate, status=201), methods=["POST"]),
        Route("/api/regimes/rules", regime_rules),
        Route("/api/regimes/rules", json_endpoint(create_regime_rule, status=201), methods=["POST"]),
        Route("/api/regimes/rules/{rule_id:int}", regime_rules),
        Route("/api/regimes/rules/{rule_id:int}", json_endpoint(mutate_regime_rule, allow_empty="delete"), methods=["PUT", "DELETE"]),
        Route("/api/regimes/classify", json_endpoint(run_regime_classify), methods=["POST"]),
        Route("/api/regimes/factors", json_endpoint(run_regime_factors), methods=["POST"]),
        Route("/api/regimes/backtests", json_endpoint(run_regime_backtests), methods=["POST"]),
        Route("/api/combinations", combinations_get),
        Route("/api/combinations", json_endpoint(enqueue_combination, status=202), methods=["POST"]),
        Route("/api/combinations/{combo_id}", combinations_get),
        Route("/api/combinations/{combo_id}/track", json_endpoint(track_combination, status=201), methods=["POST"]),
        Route("/api/factor/screens", screens_get),
        Route("/api/factor/screens/check", json_endpoint(screen_check), methods=["POST"]),
        Route("/api/factor/screens/{job}", screens_get),
        Route("/api/factor/screens", json_endpoint(enqueue_screen, status=202), methods=["POST"]),
        Route("/api/factor/run", json_endpoint(run_factor), methods=["POST"]),
        Route("/api/factor/corr", json_endpoint(run_corr), methods=["POST"]),
        Route("/api/factor/lab", factor_lab_get),
        Route("/api/factor/lab", json_endpoint(factor_lab_create, status=201), methods=["POST"]),
        Route("/api/factor/lab/preview", json_endpoint(factor_lab_preview), methods=["POST"]),
        Route("/api/factor/lab/{factor_id:int}", factor_lab_get),
        Route("/api/factor/lab/{factor_id:int}", json_endpoint(factor_lab_mutate, allow_empty="delete"), methods=["PUT", "PATCH", "DELETE"]),
        Route("/api/factor/archive", factor_archives_get),
        Route("/api/factor/archive/compare", factor_compare_get),
        Route("/api/factor/archive/compare", json_endpoint(factor_compare_post, allow_empty=True), methods=["POST"]),
        Route("/api/factor/archive/{archive_id:int}", factor_archives_get),
        Route("/api/factor/archive/{archive_id:int}", json_endpoint(factor_archive_mutate, allow_empty=True), methods=["PATCH", "DELETE"]),
    ]
