"""In-process HTTP helpers. Route tests control the queue without starting background workers."""

import json
from contextlib import closing

from starlette.testclient import TestClient

BASE_URL = "http://127.0.0.1:8765"
RUN = "backtest-20261216T080943136782Z"


def http(app, path, body=None, host="127.0.0.1:8765", origin=BASE_URL, extra=None, *, method=None):
    headers = {"host": host, "origin": origin, "content-type": "application/json",
               "x-quant-seed": "1", **(extra or {})}
    # Encode explicitly so malformed numeric values reach the server's JSON validator.
    content = None if body is None else json.dumps(body).encode()
    with closing(TestClient(app, base_url=BASE_URL, follow_redirects=False)) as client:
        response = client.request(method or ("GET" if body is None else "POST"), path,
                                  headers=headers, content=content)
        return response.status_code, response.content


def call(app, method, path, body=None):
    if method != "GET" and body is None:
        body = {}
    status, data = http(app, path, body, method=method)
    try:
        return status, json.loads(data)
    except ValueError:
        return status, data.decode(errors="replace")
