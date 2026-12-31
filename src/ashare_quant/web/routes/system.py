"""System, static asset, options, market update, and data-quality routes."""

import gzip
import hashlib
import re
import threading
from pathlib import Path

from starlette.responses import FileResponse, JSONResponse, Response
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

_DEFER_SCRIPT = re.compile(r'<script defer src="/static/([^"]+\.js)"></script>\s*')
_IMMUTABLE_CACHE = "private, max-age=31536000, immutable"
_REVALIDATE_CACHE = "private, no-cache"


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    target = etag.removeprefix("W/")
    for part in header.split(","):
        token = part.strip()
        if token == "*" or token.removeprefix("W/") == target:
            return True
    return False


def accepts_gzip(raw: str) -> bool:
    wildcard = False
    for part in raw.split(","):
        token, *params = [p.strip().lower() for p in part.split(";")]
        if token not in ("gzip", "x-gzip", "*"):
            continue
        q = 1.0
        for param in params:
            if param.startswith("q="):
                try:
                    q = float(param[2:])
                except ValueError:
                    q = 0.0
        if token != "*":
            return 0 < q <= 1
        wildcard = 0 < q <= 1
    return wildcard


class _StaticDelivery:
    """Serve classic entry scripts and style.css as pre-gzipped versioned assets with minimal RAM."""

    def __init__(self, static_dir: Path):
        self.static_dir = static_dir
        self._lock = threading.Lock()
        self._cache = None

    def _source_path(self, name: str) -> Path:
        if name == "report.js":
            return self.static_dir.parents[1] / name
        return self.static_dir / name

    def _current_stamp(self, names: tuple[str, ...]):
        index_st = (self.static_dir / "index.html").stat()
        css_st = (self.static_dir / "style.css").stat()
        script_stats = tuple((s.st_mtime_ns, s.st_size) for s in (self._source_path(n).stat() for n in names))
        return ((index_st.st_mtime_ns, index_st.st_size), (css_st.st_mtime_ns, css_st.st_size), script_stats)

    def _snapshot(self):
        cached = self._cache
        if cached is not None:
            stamp, state = cached
            if self._current_stamp(state["names"]) == stamp:
                return state

        with self._lock:
            cached = self._cache
            if cached is not None:
                stamp, state = cached
                if self._current_stamp(state["names"]) == stamp:
                    return state

            index_path = self.static_dir / "index.html"
            css_path = self.static_dir / "style.css"
            index_st = index_path.stat()
            css_st = css_path.stat()
            index_text = index_path.read_text(encoding="utf-8")
            names = tuple(_DEFER_SCRIPT.findall(index_text))
            stats = []
            parts = []
            for name in names:
                path = self._source_path(name)
                st = path.stat()
                stats.append((st.st_mtime_ns, st.st_size))
                parts.append(path.read_bytes())
            # Keep strict mode active across the merged classic scripts even though report.js leads.
            raw_bundle = b"'use strict';\n" + b"\n;\n".join(parts)
            bundle_hash = hashlib.sha256(raw_bundle).hexdigest()[:12]
            # Keep only gzipped entry assets (~130 KiB total) in RAM to stay lean on 600 MiB hosts.
            bundle_gzip = gzip.compress(raw_bundle, compresslevel=6, mtime=0)
            raw_css = css_path.read_bytes()
            style_hash = hashlib.sha256(raw_css).hexdigest()[:12]
            style_gzip = gzip.compress(raw_css, compresslevel=6, mtime=0)
            if names:
                first_tag = f'<script defer src="/static/workbench.js?v={bundle_hash}"></script>\n'
                replaced = False

                def _replace(_match):
                    nonlocal replaced
                    if replaced:
                        return ""
                    replaced = True
                    return first_tag

                rendered_index = _DEFER_SCRIPT.sub(_replace, index_text)
            else:
                rendered_index = index_text
            rendered_index = rendered_index.replace(
                'href="/static/style.css"',
                f'href="/static/style.css?v={style_hash}"',
                1,
            )
            index_bytes = rendered_index.encode("utf-8")
            index_hash = hashlib.sha256(index_bytes).hexdigest()[:12]
            stamp = ((index_st.st_mtime_ns, index_st.st_size), (css_st.st_mtime_ns, css_st.st_size), tuple(stats))
            state = {
                "names": names,
                "bundle_hash": bundle_hash,
                "bundle_etag": f'W/"{bundle_hash}"',
                "bundle_gzip": bundle_gzip,
                "style_hash": style_hash,
                "style_etag": f'W/"{style_hash}"',
                "style_gzip": style_gzip,
                "index_bytes": index_bytes,
                "index_etag": f'W/"{index_hash}"',
            }
            self._cache = (stamp, state)
            return state

    def _serve_precompressed(self, request, etag: str, cache: str, gz_bytes: bytes, media_type: str):
        headers = {"ETag": etag, "Cache-Control": cache, "Vary": "Accept-Encoding"}
        if _etag_matches(request.headers.get("if-none-match"), etag):
            return Response(status_code=304, headers=headers)
        if accepts_gzip(request.headers.get("accept-encoding", "")):
            headers["Content-Encoding"] = "gzip"
            return Response(gz_bytes, media_type=media_type, headers=headers)
        return Response(gzip.decompress(gz_bytes), media_type=media_type, headers=headers)

    def serve(self, request):
        name = request.path_params.get("name", "index.html")
        inm = request.headers.get("if-none-match")

        if name == "index.html":
            state = self._snapshot()
            headers = {"ETag": state["index_etag"], "Cache-Control": _REVALIDATE_CACHE, "Vary": "Accept-Encoding"}
            if _etag_matches(inm, state["index_etag"]):
                return Response(status_code=304, headers=headers)
            return Response(state["index_bytes"], media_type="text/html; charset=utf-8", headers=headers)

        if name == "workbench.js":
            state = self._snapshot()
            cache = _IMMUTABLE_CACHE if request.query_params.get("v") == state["bundle_hash"] else _REVALIDATE_CACHE
            return self._serve_precompressed(
                request, state["bundle_etag"], cache, state["bundle_gzip"], "text/javascript; charset=utf-8",
            )

        if name == "style.css":
            state = self._snapshot()
            cache = _IMMUTABLE_CACHE if request.query_params.get("v") == state["style_hash"] else _REVALIDATE_CACHE
            return self._serve_precompressed(
                request, state["style_etag"], cache, state["style_gzip"], "text/css; charset=utf-8",
            )

        if name == "report.js":
            path = self.static_dir.parents[1] / name
        elif name in STATIC_ASSETS:
            path = self.static_dir / name
        else:
            raise FileNotFoundError

        st = path.stat()
        etag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'
        headers = {"ETag": etag, "Cache-Control": _REVALIDATE_CACHE, "Vary": "Accept-Encoding"}
        if _etag_matches(inm, etag):
            return Response(status_code=304, headers=headers)
        return FileResponse(path, headers=headers, stat_result=st)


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
    delivery = _StaticDelivery(ctx.static_dir)

    def asset(request):
        return delivery.serve(request)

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
