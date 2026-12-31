"""Run the requested revision's ASGI delivery code with isolated benchmark data."""

import io
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

from browser_fixtures import git, payloads


class AppFixture:
    def __init__(self, process):
        self.process = process

    def configure(self, count=100, points=243):
        print(json.dumps([count, points]), file=self.process.stdin, flush=True)
        if self.process.stdout.readline().strip() != "ready":
            raise RuntimeError("Fixture server stopped")


@contextmanager
def serve_app(revision):
    """Use a separate interpreter per revision so Python imports never cross versions."""
    with tempfile.TemporaryDirectory() as tmp:
        with ZipFile(io.BytesIO(git("archive", "--format=zip", revision, "src"))) as source:
            source.extractall(tmp)
        with subprocess.Popen([sys.executable, str(Path(__file__).resolve())], cwd=tmp,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
            try:
                port = int(process.stdout.readline())
                yield f"http://127.0.0.1:{port}/", AppFixture(process)
            finally:
                process.stdin.close()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.terminate()


def main():
    sys.path.insert(0, str(Path.cwd() / "src"))
    import uvicorn
    from starlette.responses import Response
    from starlette.routing import Route

    from ashare_quant.cli import parse_args
    from ashare_quant.web.app import create_app

    data = payloads(100, 243)

    async def fixture(request):
        body = data.get(request.path_params["path"])
        return Response(body, media_type="application/json", status_code=200 if body else 404)

    # Match the TCP protocol that asyncio uses for Uvicorn host/port listeners.
    # A socket with proto=0 skips TCP_NODELAY and distorts keep-alive timings.
    with socket.socket(proto=socket.IPPROTO_TCP) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        app = create_app(parse_args(["serve", "--port", str(port), "--data", "."]))
        # Keep the real middleware and assets. Never start workers or expose business routes.
        app.routes[:] = [r for r in app.routes if r.path == "/" or r.path.startswith("/static/")]
        app.routes.append(Route("/api/{path:path}", fixture))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off", proxy_headers=False, ws="none"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            while not server.started:
                if not thread.is_alive():
                    raise RuntimeError("Uvicorn failed to start")
                time.sleep(.01)
            print(port, flush=True)
            for line in sys.stdin:
                data = payloads(*json.loads(line))
                print("ready", flush=True)
        finally:
            server.should_exit = True
            thread.join(timeout=3)


if __name__ == "__main__":
    main()
