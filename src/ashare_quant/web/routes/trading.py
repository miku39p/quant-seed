"""Risk presets, paper trading accounts, and daily signal track routes."""

from starlette.responses import JSONResponse
from starlette.routing import Route

from ... import signal_tracks
from ...data import manager
from .. import paper as desk, risk as risk_api
from . import AppContext, json_endpoint


def routes(ctx: AppContext):
    def create_risk(body, request):
        return risk_api.create(body)

    def mutate_risk(body, request):
        pid = request.path_params["preset_id"]
        if request.method == "DELETE":
            return risk_api.delete(pid)
        return risk_api.update(pid, body)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def paper_overview(request):
        from ...paper import overview
        return JSONResponse(overview(ctx.active()))

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def paper_preview(request):
        from ...paper import preview_open

        raw_id = request.query_params.get("track_id", "")
        if not raw_id.isdigit():
            raise ValueError("请选择有效的信号记录")
        start = request.query_params.get("start", "")
        return JSONResponse(preview_open(ctx.active(), int(raw_id), start))

    def paper_command(body, request):
        return desk.command(body, ctx.active)

    @manager.lock("snapshot.lock", shared=True, wait=True)
    def tracked_signals(request):
        params = request.path_params
        if "key" in params:
            return JSONResponse(signal_tracks.detail(ctx.active(), **params))
        return JSONResponse(signal_tracks.overview(ctx.active(), include_sources="records" not in request.query_params))

    def signal_events(request):
        return JSONResponse(signal_tracks.events(
            request.path_params["key"],
            after=int(request.query_params.get("after", "0")),
        ))

    def signal_command(body, request):
        return signal_tracks.command(body, ctx.active)

    return [
        Route("/api/risk", lambda r: JSONResponse(risk_api.overview())),
        Route("/api/risk", json_endpoint(create_risk, status=201), methods=["POST"]),
        Route("/api/risk/{preset_id:int}", lambda r: JSONResponse(risk_api.detail(r.path_params["preset_id"]))),
        Route("/api/risk/{preset_id:int}", json_endpoint(mutate_risk, allow_empty="delete"), methods=["PUT", "DELETE"]),
        Route("/api/paper", paper_overview),
        Route("/api/paper", json_endpoint(paper_command), methods=["POST"]),
        Route("/api/paper/preview", paper_preview),
        Route("/api/paper/accounts/{account_id:int}", desk.reader(ctx.active)),
        Route("/api/paper/accounts/{account_id:int}/history", desk.reader(ctx.active)),
        Route("/api/paper/accounts/{account_id:int}/session", desk.reader(ctx.active)),
        Route("/api/paper/accounts/{account_id:int}/pending", desk.reader(ctx.active)),
        Route("/api/paper/accounts/{account_id:int}/stocks", desk.reader(ctx.active)),
        Route("/api/paper/accounts/{account_id:int}/stocks/{instrument}", desk.reader(ctx.active)),
        Route("/api/signals/records", tracked_signals),
        Route("/api/signals/records", json_endpoint(signal_command), methods=["POST"]),
        Route("/api/signals/records/{key:int}", tracked_signals),
        Route("/api/signals/records/{key:int}/events", signal_events),
        Route("/api/signals/records/{key:int}/events/{event_id:int}", tracked_signals),
    ]
