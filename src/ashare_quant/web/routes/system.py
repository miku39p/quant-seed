"""System, static asset, options, market update, and data-quality routes."""

from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from ...batch import MAX_ACCOUNTS
from ...config import BENCHMARKS, DEFAULT_BENCHMARK, UNIVERSES, trading_options
from ...data import manager
from ...risk import grouped_presets
from ...runtime import engine_lock
from ..models import catalog
from . import AppContext, json_endpoint

MAX_CASES = 6
MAX_STRATEGIES = 8

STATIC_ASSETS = frozenset({
    "index.html", "app.js", "benchmark.js", "batch.js", "robustness.js",
    "market.js", "quality.js", "attribution.js", "management.js",
    "http.js", "backtest-views.js", "comparison.js", "backtest-form.js", "account-view.js",
    "factor-lab.js", "factor-charts.js", "factor-create.js",
    "factor.js", "factor-ai.js", "candidates.js", "combinations.js",
    "overview.js", "regimes.js", "daily.js", "screening.js",
    "signals.js", "paper.js", "risk.js", "style.css",
})


def inputs(data):
    from ..ai_config import status as ai_status

    calendar = data / "calendars/day.txt"
    days = calendar.read_text().split() if calendar.is_file() else []
    return dict(
        screening=True,
        candidates=True,
        regimes=True,
        factor_ai=ai_status(),
        max_cases=MAX_CASES,
        max_strategies=MAX_STRATEGIES,
        max_batch_accounts=MAX_ACCOUNTS,
        **catalog(),
        universes=UNIVERSES,
        trading=trading_options({}),
        benchmarks=BENCHMARKS,
        default_benchmark=DEFAULT_BENCHMARK,
        risk_presets=grouped_presets(),
        first=days[0] if days else None,
        last=days[-1] if days else None,
        snapshot=data.resolve().name,
    )


def routes(ctx: AppContext):
    def asset(request):
        name = request.path_params.get("name", "index.html")
        if name == "report.js":
            return FileResponse(ctx.static_dir.parents[1] / name)
        if name not in STATIC_ASSETS:
            raise FileNotFoundError
        return FileResponse(ctx.static_dir / name)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def options(request):
        return JSONResponse(dict(**inputs(ctx.active()), timeout_minutes=ctx.policy.job_timeout_minutes))

    def market_write(body, request):
        if isinstance(body, dict) and body.get("action") == "schedule":
            return JSONResponse(manager.set_schedule(body, ctx.args.data))
        return JSONResponse(manager.submit(body, ctx.args.data), 202)

    def check_data(body, request):
        with engine_lock():
            from ...quality import scan
            return scan(ctx.active(body), body)

    return [
        Route("/", asset),
        Route("/static/{name}", asset),
        Route("/api/options", options),
        Route("/api/models", lambda r: JSONResponse(catalog())),
        Route("/api/market", lambda r: JSONResponse(manager.status(ctx.args.data))),
        Route("/api/market", json_endpoint(market_write), methods=["POST"]),
        Route("/api/quality", json_endpoint(check_data), methods=["POST"]),
    ]
