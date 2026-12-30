"""Exercise the local demo and the provider boundary without external requests."""

import asyncio
import io
import json
import os
import socket
import tempfile
import threading
import unittest
from contextlib import chdir
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from ashare_quant.cli import parse_args
from ashare_quant.research import lab
from ashare_quant.web import ai_config, factor_ai, jobs
from ashare_quant.web.app import create_app
from test_web import http


class FactorAITests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ))
        for key in ("AI_BASE_URL", "AI_MODEL", "AI_API_KEY"):
            os.environ.pop(key, None)
        jobs.initialize()
        Path("state/ai.env").write_bytes((Path(__file__).resolve().parents[1] / ".env.example").read_bytes())
        self.app = create_app(parse_args(["serve", "--data", "."]))
        self.body = dict(mode="select", count=3, prompt="趋势市场")

    def request(self, body=None, path="factor/ai", expected=200):
        status, raw = asyncio.run(http(self.app, "/api/" + path, body))
        self.assertEqual(status, expected, raw[:300])
        return json.loads(raw)

    def test_demo_does_not_connect_or_write_until_saved(self):
        with patch.object(factor_ai, "_request", side_effect=AssertionError):
            self.assertEqual(self.request(path="options")["factor_ai"]["mode"], "demo")
            result = self.request(self.body)
            self.assertEqual(len(result["items"]), 3)
            self.assertEqual(result["items"][0]["key"], "momentum")
            idea = self.request(dict(self.body, mode="generate", count=1))["items"][0]
            self.assertEqual(lab.list_factors(), [])
            saved = self.request(idea["spec"], "factor/lab", 201)
            self.assertEqual(saved["expression"], idea["formula"])
            result = self.request(dict(self.body, mode="generate"))
            self.assertEqual(result["skipped"], 1)
            self.assertEqual(len(lab.list_factors()), 1)

    def test_bad_input_and_partial_settings(self):
        for changes in (dict(count=True), dict(count=6), dict(prompt=" "), dict(mode="custom"),
                        dict(url="http://example.com")):
            self.request(dict(self.body, **changes), expected=400)
        os.environ["AI_API_KEY"] = "private-key"
        self.assertEqual(self.request(path="options")["factor_ai"], {"mode": "unconfigured"})
        self.request(self.body, expected=400)
        for url in ("http://example.org", "https://key@example.org", "https://example.org?key=private"):
            self.assertEqual(ai_config.status((url, "private-key", "test"))["mode"], "unconfigured")

    def test_unsafe_or_duplicate_suggestions_filtered(self):
        os.environ.update(AI_BASE_URL="http://127.0.0.1:9999", AI_API_KEY="secret", AI_MODEL="test")
        row = dict(reason="趋势延续", failure="趋势反转", direction="high", title="趋势")
        valid = dict(row, formula=["Mean", "$close", 5])
        rows = [dict(row, formula=["Ref", "$close", -1]), dict(row, formula=["bad", "$close"]),
                dict(row, formula="Mean($close, 5)"), valid, valid]
        with patch.object(factor_ai, "_request", return_value=dict(items=rows)) as provider:
            result = self.request(dict(self.body, mode="generate", count=5))
            self.assertEqual(result["skipped"], 4)
            self.assertEqual(result["items"][0]["formula"], "Mean($close, 5)")
            self.assertNotIn("catalog", json.loads(provider.call_args.args[1][1]["content"]))
            provider.return_value = dict(items=[dict(row, key="missing")])
            self.request(self.body, expected=400)

    def test_local_chat_completions_and_secret_redaction(self):
        calls = []
        item = dict(key="momentum", reason="有趋势", failure="震荡")
        content = "```json\n" + json.dumps(dict(items=[item])) + "\n```"
        responses = [(200, json.dumps(dict(choices=[dict(message=dict(content=content))]))),
                     (401, "private-key"), (302, "private-key"), (200, "private-key")]

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                calls.append((self.path, self.headers["Authorization"],
                              json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                status, data = responses.pop(0)
                self.send_response(status)
                self.end_headers()
                self.wfile.write(data.encode())

        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Handler))
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        os.environ.update(AI_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
                          AI_API_KEY="private-key", AI_MODEL="test")
        opts = self.request(path="options")
        self.assertEqual(opts["factor_ai"], dict(mode="live", model="test", url=os.environ["AI_BASE_URL"]))
        self.assertNotIn("private-key", json.dumps(opts))
        result = self.request(self.body)
        self.assertEqual(result["items"][0]["key"], "momentum")
        path, auth, payload = calls[0]
        self.assertEqual((path, auth, payload["model"]), ("/v1/chat/completions", "Bearer private-key", "test"))
        user = json.loads(payload["messages"][1]["content"])
        self.assertEqual(set(user), {"catalog", "goal", "count"})
        self.assertEqual(set(user["catalog"][0]), {"key", "title", "formula"})
        for _ in range(3):
            self.assertNotIn("private-key", json.dumps(self.request(self.body, expected=400)))

    def test_settings_round_trip_and_key_bound_to_address(self):
        path = "factor/ai/config"
        env = Path("state/ai.env")
        extra = "# keep this\nDATA='multi\nAI_MODEL=dummy\nline'\n"
        env.write_text(extra + env.read_text())
        self.assertEqual(self.request(path=path), dict(url="", model="", has_key=False, locked=False))
        body = dict(url="https://api.example.org/v1", key="secret#'\\$demo", model="my/model")
        result = self.request(body, path)
        self.assertEqual(result, dict(url=body["url"], model=body["model"], mode="live"))
        self.assertTrue(env.read_text().startswith(extra))
        self.assertEqual(env.stat().st_mode & 0o777, 0o600)
        current = self.request(path=path)
        self.assertEqual(current, dict(url=body["url"], model=body["model"], has_key=True, locked=False))
        self.assertNotIn("secret", json.dumps(self.request(path="options")))
        self.request(dict(body, model="new", key=""), path)
        self.assertEqual(ai_config.settings(), (body["url"], body["key"], "new"))
        before = env.read_bytes()
        with patch.object(ai_config, "provider_request") as provider:
            self.request(dict(url="https://other.example.org/v1", key=""), "factor/ai/models", 400)
            self.request(dict(self.body, provider=""), expected=400)
            provider.assert_not_called()
        for changes in (dict(url="https://other.example.org/v1", key=""), dict(key="x\nEXTRA=x"),
                        dict(model=""), dict(model="x\nY=z"), dict(url="http://127.0.0.1:9001/v1"),
                        dict(url="https://user:secret@example.org"), dict(unknown="x")):
            self.request(dict(body, **changes), path, 400)
        self.assertEqual(env.read_bytes(), before)

    def test_model_listing_uses_saved_key_without_writing_or_echoing_secrets(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                calls.append((self.path, self.headers["Authorization"]))
                self.send_response(200)
                self.end_headers()
                items = [dict(id=k) for k in ("z", "a", "a", None, "bad\nname", "my-private-key")]
                self.wfile.write(json.dumps(dict(data=items)).encode())

        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Handler))
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/api/v1/chat/completions"
        env = Path("state/ai.env")
        env.write_text(f"AI_BASE_URL={url}\nAI_API_KEY=my-private-key\nAI_MODEL=test\n")
        before = env.read_bytes()
        body = dict(url=url, key="")
        self.assertEqual(self.request(body, "factor/ai/models"), dict(models=["a", "z"]))
        self.request(dict(body, key="alternate-key"), "factor/ai/models")
        self.assertEqual(calls, [("/api/v1/models", "Bearer my-private-key"),
                                 ("/api/v1/models", "Bearer alternate-key")])
        self.assertEqual(env.read_bytes(), before)
        with patch.object(ai_config, "provider_request") as upstream:
            for data in (b"no", b"{}", b'{"data": []}', b'{"data": ["test"]}'):
                upstream.return_value = data
                self.request(body, "factor/ai/models", 400)
        self.assertEqual(env.read_bytes(), before)

    def test_new_file_failure_and_overrides(self):
        env = Path("state/ai.env")
        env.unlink()
        self.assertEqual(ai_config.status(), {"mode": "unconfigured"})
        body = dict(url="https://api.example.org", key="private-key", model="first")
        self.request(body, "factor/ai/config")
        self.assertFalse(Path(".env").exists())
        self.assertEqual(env.stat().st_mode & 0o777, 0o600)
        before = env.read_bytes()
        with patch.object(ai_config, "set_key", side_effect=OSError("private-key")):
            result = self.request(dict(body, model="second"), "factor/ai/config", 400)
            self.assertNotIn("private-key", json.dumps(result))
        os.environ["AI_MODEL"] = "system"
        self.assertTrue(self.request(path="factor/ai/config")["locked"])
        self.request(body, "factor/ai/config", 400)
        self.assertEqual(env.read_bytes(), before)

    def test_private_config_link_survives_atomic_replacements(self):
        entry = Path("state/ai.env")
        entry.unlink()
        entry.symlink_to("private/ai.env")
        target = Path("state/private/ai.env")
        for model in ("first", "second"):
            ai_config.save(dict(url="https://api.example.org/v1", model=model, key="test-key"))
            self.assertTrue(entry.is_symlink())
            self.assertTrue(entry.samefile(target))
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(ai_config.settings()[-1], model)

    def test_config_does_not_follow_unexpected_links(self):
        entry = Path("state/ai.env")
        entry.unlink()
        other = Path("state/other")
        other.write_text("AI_API_KEY=private-key")

        def check_rejected():
            self.assertEqual(ai_config.settings(), ("", "", ""))
            with self.assertRaises(ValueError):
                ai_config.save(dict(url="https://api.example.org", key="new-key", model="model"))
            self.assertEqual(other.read_text(), "AI_API_KEY=private-key")

        entry.symlink_to("other")
        check_rejected()
        entry.unlink()
        entry.symlink_to("private/ai.env")
        Path("state/private").mkdir()
        Path("state/private/ai.env").symlink_to("../other")
        check_rejected()

    def test_model_list_deadline_and_concurrency_limit(self):
        started, release = threading.Event(), threading.Event()

        def blocked(url, key, payload, expired, sockets):
            started.set()
            release.wait(5)
            return b"{}"

        with (patch.object(ai_config, "_request", blocked), patch.object(ai_config, "_LIST_TIMEOUT", .1),
              patch.object(ai_config, "_LISTINGS", threading.BoundedSemaphore(1))):
            try:
                with self.assertRaisesRegex(ValueError, "超时"):
                    ai_config.provider_request("https://api.example.org", "test")
                self.assertTrue(started.is_set())
                with self.assertRaisesRegex(ValueError, "正在进行"):
                    ai_config.provider_request("https://api.example.org", "test")
            finally:
                release.set()

    def test_presets_and_custom_provider_use_direct_https(self):
        for host, path, base in [
            ("generativelanguage.googleapis.com", "/v1beta/openai/", "/v1beta/openai"),
            ("api.deepseek.com", "/chat/completions", ""),
            ("api.example.org", "/v1", "/v1"),
        ]:
            with (patch.object(ai_config, "_public_connection") as connect,
                  patch("ssl.SSLContext.wrap_socket") as tls):
                tls.return_value.makefile.return_value = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
                url = f"https://{host}{path}"
                self.assertEqual(ai_config._endpoint(url)[3], base + "/chat/completions")
                self.assertEqual(ai_config.provider_request(url, "test-key"), b"{}")
                connect.assert_called_once_with((host, 443), 12, None)
                tls.assert_called_once_with(connect.return_value, server_hostname=host)
                self.assertIn(f"GET {base}/models ".encode(), tls.return_value.sendall.call_args.args[0])

    def test_provider_errors_show_message_and_redact_key(self):
        cases = [
            (402, '{"error":{"message":"Insufficient credits","debug":"internal"}}', "HTTP 402 · Insufficient credits"),
            (400, '{"message":"模型不可用"}', "HTTP 400 · 模型不可用"),
            (401, '{"error":"Invalid key private-key"}', "HTTP 401 · Invalid key [已隐藏]"),
            (429, "Too many requests", "HTTP 429 · Too many requests"),
            (503, "<html>gateway failure</html>", "HTTP 503"),
            (502, "", "HTTP 502"),
            (500, "x" * (ai_config._LIMIT + 1), "HTTP 500"),
        ]
        for url, payload in [("https://generativelanguage.googleapis.com/v1beta/openai/", None),
                             ("https://api.example.org/v1", {"model": "test", "messages": []})]:
            for code, raw, expected in cases:
                with self.subTest(code=code, url=url), patch("http.client.HTTPSConnection") as https:
                    response = https.return_value.getresponse.return_value.__enter__.return_value
                    response.status = code
                    response.read.return_value = raw.encode()
                    with self.assertRaises(ValueError) as failure:
                        ai_config.provider_request(url, "private-key", payload)
                    self.assertEqual(str(failure.exception), expected)
                    response.read.assert_called_once_with(ai_config._LIMIT + 1)
                    https.return_value.request.assert_called_once()

    def test_https_connection_checks_resolved_destination_before_sending(self):
        with patch.object(socket, "getaddrinfo") as resolve, patch.object(socket, "create_connection") as connect:
            for ip in ("127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "::ffff:127.0.0.1",
                       "64:ff9b::127.0.0.1", "64:ff9b:1::a9fe:a9fe"):
                resolve.return_value = [(0, 0, 0, "", (ip, 443))]
                with self.assertRaisesRegex(ValueError, "公网"):
                    ai_config.provider_request("https://api.example.org", "private-key")
            connect.assert_not_called()
            resolve.return_value = [(0, 0, 0, "", ("1.1.1.1", 443))]
            ai_config._public_connection(("api.example.org", 443), 12, None)
            connect.assert_called_once_with(("1.1.1.1", 443), 12, None)

    def test_prose_and_uppercase_fenced_json_and_secret_redaction(self):
        payload = json.dumps({"items": [{"key": "momentum", "reason": "趋势延续", "failure": "震荡"}]})
        for reply in (f"说明文字：\n```JSON\n{payload}\n```\n结束。", f"结果如下：{payload} 以上。"):
            parsed = factor_ai._parse_content(reply, "my-secret")
            self.assertEqual(parsed["items"][0]["key"], "momentum")
        with self.assertRaises(ValueError):
            factor_ai._parse_content(f"my-secret ```json\n{payload}\n```", "my-secret")
        with self.assertRaises(ValueError):
            factor_ai._parse_content("[]", "my-secret")

    def test_fallback_past_invalid_and_div_zero_and_existing_candidate(self):
        from ashare_quant.web import candidates

        os.environ.update(AI_BASE_URL="http://127.0.0.1:9999", AI_API_KEY="secret", AI_MODEL="test")
        base = dict(reason="检验趋势", failure="震荡失效", direction="high")
        rows = [
            "not-a-dict",
            dict(base, title="除零", formula=["Div", "$close", 0]),
            dict(base, title="均线一", formula=["Mean", "$close", 3]),
            dict(base, title="均线二", formula=["Mean", "$close", 5]),
        ]
        saved = candidates.create({
            "spec": dict(title="均线一", direction="high", description="测试",
                         tree={"kind": "call", "op": "Mean", "args": [{"kind": "field", "name": "$close"}, {"kind": "number", "value": 3}]},
                         parameters={}),
            "idea": dict(model="test", demo=False, source="ai", goal="趋势", reason="检验", failure="震荡", generated=True),
        })
        with patch.object(factor_ai, "_request", return_value=dict(items=rows)):
            result = self.request(dict(self.body, mode="generate", count=2))
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(result["items"][0]["existing_candidate"]["id"], saved["id"])
        self.assertEqual(result["items"][0]["existing_candidate"]["key"], saved["key"])
        self.assertNotIn("existing_candidate", result["items"][1])

    def test_rejects_unexecutable_generated_formulas_before_saving(self):
        from ashare_quant.web import candidates

        os.environ.update(AI_BASE_URL="http://127.0.0.1:9999", AI_API_KEY="secret", AI_MODEL="test")
        bad = [
            ["If", 1, "$close", "$open"], ["Not", "$close"], ["Div", "$close", ["Sub", 1, 1]],
            ["Std", "$close", 1], ["Corr", "$close", 1, 5], ["And", ["Gt", "$close", 1], "$open"],
            ["Div", "$close", ["Sub", "$open", "$open"]], ["Cov", "$high", "$low", 1],
        ]
        good = [["If", ["Not", ["Gt", "$close", "$open"]], 1, 0], ["Div", "$close", 2]]
        rows = [dict(title="候选", formula=f, direction="high", reason="趋势", failure="反转") for f in bad + good]
        with patch.object(factor_ai, "_request", return_value=dict(items=rows)):
            result = self.request(dict(self.body, mode="generate", count=5))
        self.assertEqual(result["skipped"], len(bad))
        self.assertEqual([i["formula"] for i in result["items"]],
                         ["If(Not(Gt($close, $open)), 1, 0)", "Div($close, 2)"])
        spec = dict(result["items"][0]["spec"], tree=dict(kind="call", op="Not",
                                                         args=[dict(kind="field", name="$close")]))
        idea = dict(model="test", goal="趋势", reason="检验", failure="震荡")
        self.request(dict(spec=spec, idea=idea), "factor/candidates", 400)
        self.assertEqual(candidates.listing(), [])

    def test_gemini_model_prefix_normalized(self):
        gemini_url = "https://generativelanguage.googleapis.com/v1beta/openai"
        other_url = "https://api.example.org/v1"
        models_raw = json.dumps({"data": [{"id": "models/gemini-2.5-flash"}, {"id": "gemini-2.5-flash"},
                                          {"id": "models/gemini-2.5-pro"}, {"id": "models/my-secret"}]}).encode()
        with patch.object(ai_config, "provider_request", return_value=models_raw):
            listed = self.request({"url": gemini_url, "key": "my-secret"}, "factor/ai/models")
            self.assertEqual(listed, {"models": ["gemini-2.5-flash", "gemini-2.5-pro"]})
            other_listed = self.request({"url": other_url, "key": "my-secret"}, "factor/ai/models")
            self.assertIn("models/gemini-2.5-flash", other_listed["models"])

        saved = self.request({"url": gemini_url, "key": "my-secret", "model": "models/gemini-2.5-flash"}, "factor/ai/config")
        self.assertEqual(saved["model"], "gemini-2.5-flash")
        self.assertEqual(ai_config.settings(), (gemini_url, "my-secret", "gemini-2.5-flash"))

        saved_other = self.request({"url": other_url, "key": "my-secret", "model": "models/custom"}, "factor/ai/config")
        self.assertEqual(saved_other["model"], "models/custom")

        reply = json.dumps({"choices": [{"message": {"content": '{"items": []}'}}]}).encode()
        with patch.object(ai_config, "provider_request", return_value=reply) as provider:
            factor_ai._request((gemini_url, "my-secret", "models/gemini-2.5-flash"), [])
            self.assertEqual(provider.call_args.args[2]["model"], "gemini-2.5-flash")
            factor_ai._request((other_url, "my-secret", "models/custom"), [])
            self.assertEqual(provider.call_args.args[2]["model"], "models/custom")

        os.environ.update(AI_BASE_URL=gemini_url, AI_API_KEY="my-secret", AI_MODEL="models/gemini-2.5-flash")
        self.assertEqual(ai_config.status()["model"], "gemini-2.5-flash")
        self.assertEqual(ai_config.configuration()["model"], "gemini-2.5-flash")

    def test_multi_fence_json_and_text_validation(self):
        first = json.dumps({"items": [{"key": "momentum", "reason": "趋势延续", "failure": "震荡"}]})
        reply = f"```json\n{first}\n```\n说明：\n```text\n补充示例\n```"
        self.assertEqual(factor_ai._parse_content(reply, "secret")["items"][0]["key"], "momentum")

        os.environ.update(AI_BASE_URL="http://127.0.0.1:9999", AI_API_KEY="secret", AI_MODEL="test")
        self.request(dict(self.body, prompt="坏\x00输入"), expected=400)
        bad_title = dict(reason="趋势", failure="反转", direction="high", title="第一行\n第二行", formula=["Mean", "$close", 3])
        with patch.object(factor_ai, "_request", return_value={"items": [bad_title]}):
            self.request(dict(self.body, mode="generate", count=1), expected=400)
