"""Server-side provider settings and bounded Chat Completions transport."""

import http.client
import ipaddress
import json
import os
import socket
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from dotenv import dotenv_values, set_key

_DEMO = ("https://example.invalid/v1", "demo-key", "demo-model")
_LIMIT = 128 * 1024
_NAMES = ("AI_BASE_URL", "AI_API_KEY", "AI_MODEL")
_ENV = Path(".env")
_WRITE = threading.Lock()


def settings():
    try:
        values = dotenv_values(_ENV, interpolate=False)
    except (OSError, UnicodeError):
        values = {}
    return tuple((os.getenv(k, values.get(k)) or "").strip() for k in _NAMES)


def _endpoint(url):
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("AI 接口地址或端口无效") from None
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not url.isascii() or not parts.hostname or port == 0 or "\\" in url or "%" in parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or not url.isprintable() or " " in url
            or not (parts.scheme == "https" or (local and parts.scheme == "http"))):
        raise ValueError("AI 地址须使用 HTTPS，本机测试可使用 HTTP")
    path = parts.path.rstrip("/") or "/v1"
    if not path.endswith("/chat/completions"):
        path += "/chat/completions"
    return parts.scheme, parts.hostname, port, path


def status(values=None):
    values = values or settings()
    url, key, model = values
    if values == _DEMO:
        return dict(mode="demo", model=model)
    try:
        _endpoint(url)
    except ValueError:
        return dict(mode="unconfigured")
    model = _normalize_model(url, model)
    if (any(not value or value == fake for value, fake in zip((url, key, model), _DEMO))
            or not key.isascii() or not key.isprintable() or len(model) > 100 or key in model or key in url):
        return dict(mode="unconfigured")
    return dict(mode="live", model=model, url=url)


def _public_connection(address, timeout, source_address):
    # Connect to a checked numeric address. HTTPS still verifies the original hostname.
    host, port = address
    targets = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for *_, target in targets:
        ip = ipaddress.ip_address(target[0])
        if not ip.is_global or ip.is_multicast or getattr(ip, "is_site_local", False):
            raise ValueError("AI 接口须使用公网地址")
    for *_, target in targets:
        try:
            return socket.create_connection(target[:2], timeout, source_address)
        except OSError:
            continue
    raise OSError


def provider_request(url, key, payload=None):
    scheme, host, port, path = _endpoint(url)
    connection = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    listing = payload is None
    client = connection(host, port, timeout=12 if listing else 45)
    if scheme == "https":
        client._create_connection = _public_connection
    if listing:
        path = path.removesuffix("/chat/completions") + "/models"
    body = None if listing else json.dumps(payload, ensure_ascii=False).encode()
    try:
        # Never follow a redirect with the provider credential or return upstream error bodies.
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + key}
        client.request("GET" if listing else "POST", path, body, headers)
        with client.getresponse() as response:
            if response.status in (401, 403):
                raise ValueError("AI 接口鉴权失败，请核对服务端密钥和模型权限")
            if listing and response.status in (404, 405):
                raise ValueError("当前地址未提供模型列表")
            if response.status == 429:
                raise ValueError("AI 接口请求过多或额度不足，请稍后重试")
            if response.status != 200:
                raise ValueError(f"AI 接口返回 HTTP {response.status}，请检查地址和模型配置")
            limit = 1024 * 1024 if listing else _LIMIT
            raw = response.read(limit + 1)
            if len(raw) > limit and listing:
                raise ValueError("模型列表过大")
            if len(raw) > limit:
                raise ValueError("AI 回复过长，请减少候选数量")
    except TimeoutError:
        raise ValueError("AI 请求超时，请稍后重试") from None
    except (OSError, http.client.HTTPException, UnicodeError):
        raise ValueError("无法连接 AI 接口，请检查服务端配置") from None
    finally:
        client.close()
    return raw


def configuration():
    url, key, model = settings()
    try:
        _endpoint(url)
    except ValueError:
        url = ""
    if url == _DEMO[0] or (key and key in url):
        url = ""
    if url:
        model = _normalize_model(url, model)
    if model == _DEMO[2] or (key and key in model):
        model = ""
    return dict(url=url, model=model, has_key=bool(url and key and key != _DEMO[1]),
                locked=any(k in os.environ for k in _NAMES))


def _credentials(body, *, saving):
    fields = {"url", "key", "model"} if saving else {"url", "key"}
    if (not isinstance(body, dict) or set(body) != fields
            or any(not isinstance(x, str) or (x and not x.isprintable()) for x in body.values())):
        raise ValueError("请检查 AI 配置，每项须为单行文本")
    if any(k in os.environ for k in _NAMES):
        raise ValueError("系统环境变量已接管 AI 配置，请先在服务端移除覆盖项")
    url, key = body["url"].strip(), body["key"].strip()
    old_url, old_key, _ = settings()
    if not url or url == _DEMO[0] or len(url) > 2048:
        raise ValueError("请填写 AI 接口地址")
    scheme, *_ = _endpoint(url)
    if scheme == "http" and url != old_url:
        raise ValueError("网页只能设置 HTTPS 地址。本机测试地址需先在服务端配置")
    if not key:
        if url != old_url and old_key and old_key != _DEMO[1]:
            raise ValueError("更换接口地址时请重新填写 API Key")
        key = old_key if url == old_url else ""
    if (not key or key == _DEMO[1] or len(key) > 4096 or not key.isascii()
            or not key.isprintable() or " " in key or key in url):
        raise ValueError("请填写有效的 API Key，密钥不能放在地址中")
    return url, key


def _normalize_model(url, model):
    if isinstance(model, str) and _endpoint(url)[1] == "generativelanguage.googleapis.com":
        return model.removeprefix("models/")
    return model


def _valid_model(model, key):
    return (isinstance(model, str) and 0 < len(model) <= 100 and model == model.strip()
            and model.isprintable() and key not in model and model != _DEMO[2])


def list_models(body):
    url, key = _credentials(body, saving=False)
    raw = provider_request(url, key)
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("接口未返回有效的模型列表") from None
    rows = result.get("data") if isinstance(result, dict) else None
    if not isinstance(rows, list):
        raise ValueError("接口不支持标准模型列表")
    models = sorted({
        name for r in rows if isinstance(r, dict)
        and _valid_model(name := _normalize_model(url, r.get("id")), key)
    })
    if not models:
        raise ValueError("未找到可选模型")
    return dict(models=models)


def _write_env(values):
    # Prepare all three edits privately, then publish in a single rename.
    if _ENV.is_symlink() or (_ENV.exists() and not _ENV.is_file()):
        raise ValueError("请在服务端检查 .env 文件类型")
    try:
        original = _ENV.read_bytes() if _ENV.exists() else b""
        with TemporaryDirectory(dir=_ENV.parent, prefix=".env.") as folder:
            temp = Path(folder) / ".env"
            temp.write_bytes(original)
            for name, value in zip(_NAMES, values):
                set_key(temp, name, value)
            check = dotenv_values(temp, interpolate=False)
            if tuple(check.get(k) for k in _NAMES) != values:
                raise ValueError("无法验证 .env 内容，请检查文件格式")
            if (_ENV.read_bytes() if _ENV.exists() else b"") != original:
                raise ValueError(".env 在保存时发生变化，请重新打开配置")
            temp.chmod(0o600)
            temp.replace(_ENV)
    except (OSError, UnicodeError):
        raise ValueError("无法写入 .env，请检查服务端文件权限和编码") from None


def save(body):
    with _WRITE:
        url, key = _credentials(body, saving=True)
        model = _normalize_model(url, body["model"].strip())
        if not _valid_model(model, key):
            raise ValueError("请选择模型或填写有效的模型名")
        values = (url, key, model)
        _write_env(values)
        return status(values)
