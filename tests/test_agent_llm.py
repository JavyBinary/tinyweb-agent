import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _helpers

import io
import json
import unittest
import urllib.error
from unittest import mock

from _helpers import (
    make_todo_app,
    FakeHTTPResponse,
    make_request,
    body_json,
    free_port,
)
from tinyweb.agent import (
    OllamaClient,
    OpenAIClient,
    CallableClient,
    LLMUnavailable,
    LLMResponseError,
    make_client,
)
from tinyweb.agent.llm import _post_json


class TestTransport(unittest.TestCase):
    def test_ollama_payload_and_parse(self):
        captured = []
        final_content = json.dumps(
            {"action": "final_answer", "answer": "ok"}
        )

        def fake_urlopen(req, timeout=None):
            captured.append({
                "url": req.full_url,
                "payload": json.loads(req.data),
                "auth": req.get_header("Authorization"),
            })
            return FakeHTTPResponse({
                "message": {"role": "assistant", "content": final_content}
            })

        app, _ = make_todo_app()
        app.enable_agent(
            llm_url="http://llm.test/api/chat",
            model="test-model",
            llm_caller=None,
        )
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = app.agent.run("hi")

        self.assertEqual(result["answer"], "ok")
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["url"], "http://llm.test/api/chat")
        payload = captured[0]["payload"]
        self.assertEqual(payload["model"], "test-model")
        self.assertIs(payload["stream"], False)
        self.assertEqual(payload["format"], "json")
        self.assertEqual(payload["options"]["temperature"], 0.0)
        self.assertIsNone(captured[0]["auth"])

    def test_openai_payload_and_parse(self):
        captured = []
        final_content = json.dumps(
            {"action": "final_answer", "answer": "ok"}
        )

        def fake_urlopen(req, timeout=None):
            captured.append({
                "url": req.full_url,
                "payload": json.loads(req.data),
            })
            return FakeHTTPResponse({
                "choices": [{"message": {"content": final_content}}]
            })

        app, _ = make_todo_app()
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            app.enable_agent(
                llm_url="http://llm.test/v1/chat/completions",
                model="test-model",
                api_format="openai",
                api_key="sk-test",
                llm_caller=None,
            )
            result = app.agent.run("hi")

        self.assertEqual(result["answer"], "ok")
        payload = captured[0]["payload"]
        self.assertNotIn("response_format", payload)
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["temperature"], 0.0)
        self.assertIs(payload["stream"], False)

        headers_seen = {}

        def capture_auth(req, timeout=None):
            headers_seen["auth"] = req.get_header("Authorization")
            return FakeHTTPResponse({
                "choices": [{"message": {"content": final_content}}]
            })

        app2, _ = make_todo_app()
        app2.enable_agent(
            llm_url="http://llm.test/v1/chat/completions",
            model="test-model",
            api_format="openai",
            api_key="sk-test",
            llm_caller=None,
        )
        with mock.patch("urllib.request.urlopen", side_effect=capture_auth):
            app2.agent.run("hi")
        self.assertEqual(headers_seen["auth"], "Bearer sk-test")

    def test_http_error_is_503(self):
        err = urllib.error.HTTPError(
            "http://llm.test/api/chat",
            404,
            "Not Found",
            None,
            io.BytesIO(b'{"error":"model not found"}'),
        )
        app, _ = make_todo_app()
        app.enable_agent(llm_url="http://llm.test/api/chat")
        try:
            with mock.patch("urllib.request.urlopen", side_effect=err):
                resp = app.handle(
                    make_request("POST", "/agent", body={"prompt": "hi"})
                )
        finally:
            err.close()
        self.assertEqual(resp.status, 503)
        self.assertIn("404", body_json(resp)["detail"])

    def test_timeout_is_503(self):
        app, _ = make_todo_app()
        app.enable_agent(llm_url="http://llm.test/api/chat")
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=TimeoutError("timed out"),
        ):
            resp = app.handle(
                make_request("POST", "/agent", body={"prompt": "hi"})
            )
        self.assertEqual(resp.status, 503)

    def test_bad_envelope_is_503(self):
        app, _ = make_todo_app()
        app.enable_agent(llm_url="http://llm.test/api/chat")
        with mock.patch(
            "urllib.request.urlopen",
            return_value=FakeHTTPResponse({"foo": 1}),
        ):
            resp = app.handle(
                make_request("POST", "/agent", body={"prompt": "hi"})
            )
        self.assertEqual(resp.status, 503)

    def test_connection_refused_real_socket(self):
        import time

        port = free_port()
        app, _ = make_todo_app()
        app.enable_agent(
            llm_url=f"http://127.0.0.1:{port}/api/chat",
            timeout=2,
        )
        start = time.perf_counter()
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        elapsed = time.perf_counter() - start
        self.assertEqual(resp.status, 503)
        self.assertLess(elapsed, 3.0)

    def test_make_client_selects_class(self):
        ollama = make_client(
            "ollama", "http://x", "m", 0.0, None, None
        )
        self.assertIsInstance(ollama, OllamaClient)
        openai = make_client(
            "openai", "http://x", "m", 0.0, "k", None
        )
        self.assertIsInstance(openai, OpenAIClient)
        callable_client = make_client(
            "ollama", "http://x", "m", 0.0, None, lambda m: "ok"
        )
        self.assertIsInstance(callable_client, CallableClient)
        with self.assertRaises(ValueError):
            make_client("unknown", "http://x", "m", 0.0, None, None)

    def test_callable_client_gets_copy(self):
        original = [{"role": "user", "content": "hi"}]
        seen = []

        def func(messages):
            seen.append(messages)
            messages[0]["content"] = "changed"
            messages.append({"role": "assistant", "content": "extra"})
            return "ok"

        client = CallableClient(func)
        result = client.complete(original, timeout=1.0)
        self.assertEqual(result, "ok")
        self.assertEqual(original, [{"role": "user", "content": "hi"}])
        self.assertIsNot(seen[0], original)

    def test_callable_client_wraps_oserror(self):
        def fail(messages):
            raise ConnectionError("down")

        client = CallableClient(fail)
        with self.assertRaises(LLMUnavailable):
            client.complete([], timeout=1.0)

    def test_callable_client_preserves_agent_error(self):
        err = LLMResponseError("bad model output")

        def fail(messages):
            raise err

        client = CallableClient(fail)
        with self.assertRaises(LLMResponseError) as ctx:
            client.complete([], timeout=1.0)
        self.assertIs(ctx.exception, err)

    def test_timeout_passed_to_urlopen(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["timeout"] = timeout
            return FakeHTTPResponse({
                "message": {
                    "content": json.dumps(
                        {"action": "final_answer", "answer": "ok"}
                    )
                }
            })

        app, _ = make_todo_app()
        app.enable_agent(
            llm_url="http://llm.test/api/chat",
            timeout=7.0,
            deadline_s=None,
        )
        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            app.agent.run("hi")
        self.assertEqual(captured["timeout"], 7.0)

    def test_post_json_non_json_response_raises_unavailable(self):
        class BadResponse:
            def read(self):
                return b"not json"

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        with mock.patch(
            "urllib.request.urlopen", return_value=BadResponse()
        ):
            with self.assertRaises(LLMUnavailable):
                _post_json("http://x", {}, None, 1.0)


if __name__ == "__main__":
    unittest.main()
