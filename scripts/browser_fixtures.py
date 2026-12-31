"""Read-only loopback fixture server for browser_benchmark.py."""

import gzip
import json
import math
import re
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import date, timedelta
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
CODE = "SH000300"
RUN = "backtest-20250101T120000000000Z"
CONFIG = dict(portfolio=dict(universe="csi300", exposure=1, interval=20),
              strategies=[dict(name="momentum", count=10, weight=1, params=dict(lookback=20))])
MODELS = {"momentum": dict(title="动量", parameters={})}
BENCHMARKS = {CODE: "沪深 300"}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


@lru_cache(maxsize=5)
def static_files(revision):
    base = "src/ashare_quant/web/static"
    paths = git("ls-tree", "-r", "--name-only", revision, base).decode().splitlines()
    paths.append("src/ashare_quant/report.js")
    return {"/static/" + Path(p).name: git("show", revision + ":" + p) for p in paths}


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def fixtures(count=100, points=243):
    days = [date(2015, 1, 1) + timedelta(days=i) for i in range(points * 2)]
    dates = [d.isoformat() for d in days if d.weekday() < 5][:points]
    start, end = dates[0], dates[-1]
    nav = [round(1 + i / 5000 + .02 * math.sin(i / 10), 6) for i in range(points)]
    bench = [round(1 + i / 9000, 6) for i in range(points)]
    options = dict(actual_start=start, actual_end=end, benchmark=CODE, cash=1000000)
    metrics = dict(initial_cash=1000000, net_return=.14, max_drawdown=-.16, annualized_return=.08,
                   sharpe_ratio=1.3, orders=0)
    case = dict(key="mom", config=CONFIG, status="success", metrics=metrics)
    runs = [dict(id=f"backtest-20250101T120000{i:06}Z", status="success", name=f"动量回测 {i:04}",
                 options=options, cases=[case], favorite=False, note="历史成分测试") for i in range(count)]
    spec = dict(CONFIG, trading={}, source={}, definitions=MODELS)
    account = dict(id=1, name="模拟组合", day=end, benchmark=CODE, upcoming=[], spec=spec,
                   equity=1000000, cash=1000000, remaining=0, track_id=1)
    return {
        "paper": dict(accounts=[account], tracks=[], benchmarks=BENCHMARKS, latest=end),
        "paper/accounts/1/history": dict(curve=[
            dict(day=day, nav=nav[i], benchmark_nav=bench[i], snapshot="test") for i, day in enumerate(dates)
        ], stats=metrics),
        "paper/accounts/1": dict(bindings=[dict(spec=spec)], logs=[], monitor=None),
        "paper/accounts/1/session": dict(book=dict(positions={
            f"SH6000{i:02}": dict(shares=100, price=10, value=1000) for i in range(10)
        }, actions=[], orders=[], equity=1000000, cash=990000)),
        "risk": {},
        "factor/catalog": dict(signals=MODELS, warnings=[]),
        "factor/lab": dict(factors=[]),
        "factor/archive": [
            dict(id=i, kind="single", name=f"检验 {i}", universe_title="沪深 300", universe="csi300",
                 factors=[dict(key="momentum", label="动量")], horizon=5, groups=5, rank_ic_mean=.01,
                 actual_start=start, actual_end=end, created="2025-12-01T12:00:00", params=dict(lookback=20),
                 rank_icir=.25, long_short=.08, win_rate=.55) for i in range(1, 501)
        ],
        "factor/candidates": [
            dict(id=i, key=f"m{i}", title=f"趋势因子 {i}", lifecycle="pending", source="rule", direction="high",
                 warmup=20, goal="价格趋势", reason="近期累计收益", failure="趋势反转", screen_count=0,
                 formula="$close/Ref($close,20)-1") for i in range(1, 501)
        ],
        "options": dict(first=start, last=end, models=MODELS, benchmarks=BENCHMARKS, default_benchmark=CODE,
                        universes={"csi300": "沪深 300"}, candidates=True, snapshot="test", max_cases=6),
        "jobs": dict(jobs=[], disk_bytes=1000, free=512),
        "runs": runs,
        f"runs/{RUN}/benchmark": dict(code=CODE, snapshot="test", dates=dates, nav=bench, returns=[bench[-1]-1]),
        f"runs/{RUN}/mom/series": dict(dates=dates, nav=nav, account=[
            dict(total=v * 1e6, cash=v * 1e6, value=0, positions=0, orders=0) for v in nav]),
    }


@lru_cache(maxsize=10)
def payloads(count, points):
    return {key: encode(value) for key, value in fixtures(count, points).items()}


def experiment(files, variant):
    """Modify responses in memory only. Never edit the application or its Git tree."""
    files = files.copy()
    if variant in {"offscreen", "offscreen-300"}:
        height = 300 if variant == "offscreen-300" else 280
        files["/static/style.css"] += b"""
.deck > .experiment, .deck > .candidateCard {
  content-visibility: auto;
  contain-intrinsic-block-size: auto %dpx;
}
""" % height
    if "bundle" in variant:
        # Only include the classic deferred entry scripts, in their original order.
        tag = re.compile(rb'<script defer src="(/static/[^"]+\.js)"></script>')
        index = files["/static/index.html"]
        sources = tag.findall(index)
        if not sources:
            raise ValueError("No entry scripts found")
        files["/static/combined.js"] = b"\n;\n".join(files[src.decode()] for src in sources)
        index = tag.sub(b"", index)
        files["/static/index.html"] = index.replace(b"</head>", b'<script defer src="/static/combined.js"></script></head>')
    if "gzip" in variant:
        files = {key: gzip.compress(value, compresslevel=6, mtime=0) for key, value in files.items()}
    return files


class Fixtures:
    def __init__(self, revision, busy, variant):
        self.files = experiment(static_files(revision), variant)
        self.busy = busy
        self.delay = 0
        self.ticks = 0
        self.configure()

    def configure(self, count=100, points=243):
        self.api = payloads(count, points)

    def read(self, path):
        if path == "/":
            path = "/static/index.html"
        if path.startswith("/api/"):
            if self.busy and path == "/api/jobs":
                self.ticks += 1
                return encode(dict(jobs=[dict(id="1", label="回测", status="running", progress=self.ticks % 100,
                                              stage="模拟", created=1700000000, seconds=self.ticks * 2, peak_mb=128)],
                                   disk_bytes=1000, free=512))
            return self.api.get(path[5:])
        return self.files.get(path)


@contextmanager
def serve(revision, busy=False, variant="original"):
    data = Fixtures(revision, busy, variant)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/runs" and data.delay:
                time.sleep(data.delay)
            body = data.read(path)
            if body is None:
                self.send_error(404)
                return
            mime = {".js": "text/javascript", ".css": "text/css", "": "text/html"}
            kind = "application/json" if path.startswith("/api/") else mime[Path(path).suffix]
            self.send_response(200)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            if "gzip" in variant and not path.startswith("/api/"):
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'")
            self.send_header("Content-Length", str(len(body)))
            try:
                self.end_headers()
                self.wfile.write(body)
            except ConnectionError:
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/", data
        finally:
            server.shutdown()
            thread.join()
