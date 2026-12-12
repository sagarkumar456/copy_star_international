#!/usr/bin/env python3
import io
import json
import os
import unittest

import chat_proxy


class _FakeServer:
    pass


def _invoke_handler(handler_cls, method, path, body=None, headers=None):
    raw_body = b"" if body is None else json.dumps(body).encode("utf-8")
    hdrs = {"Host": "localhost", **(headers or {})}
    if body is not None:
        hdrs.setdefault("Content-Type", "application/json")
        hdrs.setdefault("Content-Length", str(len(raw_body)))
    raw_req = (
        f"{method} {path} HTTP/1.1\r\n"
        + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items())
        + "\r\n"
    ).encode("utf-8") + raw_body

    wfile = io.BytesIO()
    handler = handler_cls.__new__(handler_cls)
    handler.rfile = io.BytesIO(raw_req)
    handler.wfile = wfile
    handler.client_address = ("127.0.0.1", 54321)
    handler.server = _FakeServer()
    handler.request = None
    handler.close_connection = True
    handler.handle_one_request()

    raw_resp = wfile.getvalue().decode("utf-8")
    head, _, resp_body = raw_resp.partition("\r\n\r\n")
    status = int(head.splitlines()[0].split(" ")[1])
    return status, json.loads(resp_body)


class ChatProxyTests(unittest.TestCase):
    def setUp(self):
        self._orig_key = os.environ.get("GEMINI_API_KEY")
        self.limiter = chat_proxy.RateLimiter(max_requests=3, window_seconds=60)

        def fake_gemini(message, history, lang, api_key, model):
            self.assertEqual(api_key, "test-secret-key")
            return {
                "reply": f"Namaste! We can help with: {message}",
                "lang": "ne" if "kati" in message.lower() else lang,
                "show_card": "quote" in message.lower(),
                "chips": [{"icon": "💰", "label": "Get Quote", "query": "Send me a quote"}],
            }

        self.handler_cls = chat_proxy.make_handler(self.limiter, fake_gemini)

    def tearDown(self):
        if self._orig_key is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = self._orig_key

    def _req(self, path, method="GET", body=None, headers=None):
        return _invoke_handler(self.handler_cls, method, path, body=body, headers=headers)

    def test_health_and_missing_key_fallback(self):
        os.environ.pop("GEMINI_API_KEY", None)
        status, data = self._req("/api/chat/health")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertFalse(data["configured"])

        status, data = self._req("/api/chat", method="POST", body={"message": "hello"})
        self.assertEqual(status, 503)
        self.assertTrue(data["fallback"])

    def test_chat_success_and_contact_extraction(self):
        os.environ["GEMINI_API_KEY"] = "test-secret-key"
        status, data = self._req(
            "/api/chat",
            method="POST",
            body={
                "message": "Call me at +977 9851122595 for a Canon copier",
                "history": [{"role": "user", "text": "Hi"}],
                "lang": "en",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["action"], "show_card")
        self.assertIn("9851122595", data["prefilledPhone"])
        self.assertEqual(len(data["chips"]), 1)

    def test_rate_limit(self):
        os.environ["GEMINI_API_KEY"] = "test-secret-key"
        headers = {"X-Real-IP": "203.0.113.7"}
        for _ in range(3):
            status, _ = self._req("/api/chat", method="POST", body={"message": "hi"}, headers=headers)
            self.assertEqual(status, 200)
        status, data = self._req("/api/chat", method="POST", body={"message": "hi"}, headers=headers)
        self.assertEqual(status, 429)
        self.assertTrue(data["fallback"])

    def test_origin_and_daily_cap(self):
        os.environ["GEMINI_API_KEY"] = "test-secret-key"
        status, _ = self._req(
            "/api/chat",
            method="POST",
            body={"message": "hi"},
            headers={"Origin": "https://evil.example.com", "X-Real-IP": "198.51.100.2"},
        )
        self.assertEqual(status, 403)

        daily_limiter = chat_proxy.RateLimiter(max_requests=10, window_seconds=60, daily_max=2)
        handler_cls = chat_proxy.make_handler(
            daily_limiter,
            lambda m, h, l, k, mod: {"reply": "ok", "lang": "en", "show_card": False, "chips": []},
        )
        for idx in range(2):
            s, _ = _invoke_handler(
                handler_cls,
                "POST",
                "/api/chat",
                body={"message": "hi"},
                headers={"X-Real-IP": f"198.51.100.{idx + 10}"},
            )
            self.assertEqual(s, 200)
        s, _ = _invoke_handler(
            handler_cls,
            "POST",
            "/api/chat",
            body={"message": "hi"},
            headers={"X-Real-IP": "198.51.100.99"},
        )
        self.assertEqual(s, 429)

    def test_parse_markdown_fenced_json(self):
        parsed = chat_proxy.parse_gemini_payload(
            '```json\n{"reply":"Hello!","lang":"en","show_card":false,"chips":[]}\n```'
        )
        self.assertEqual(parsed["reply"], "Hello!")
        self.assertFalse(parsed["show_card"])


if __name__ == "__main__":
    unittest.main()
