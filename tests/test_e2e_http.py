import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _helpers

import json
import threading
import unittest
import urllib.error
import urllib.request

from _helpers import make_todo_app, FakeLLM, serve_app
from tinyweb.app import App


def http_call(base_url, method, path, body=None):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        base_url + path,
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read()
            status = resp.status
            resp_headers = dict(resp.headers.items())
    except urllib.error.HTTPError as e:
        raw = e.read()
        status = e.code
        resp_headers = dict(e.headers.items())
    try:
        parsed = json.loads(raw.decode("utf-8")) if raw else None
    except ValueError:
        parsed = raw
    return status, resp_headers, parsed


class TestE2EHttp(unittest.TestCase):
    def test_crud_over_http(self):
        app, store = make_todo_app()
        base_url, stop = serve_app(app)
        self.addCleanup(stop)

        status, _, data = http_call(
            base_url, "GET", "/api/tasks?done=false"
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(data), 2)

        status, _, created = http_call(
            base_url, "POST", "/api/tasks", {"title": "Через HTTP"}
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["id"], 4)

        status, _, task = http_call(base_url, "GET", "/api/tasks/4")
        self.assertEqual(status, 200)
        self.assertEqual(task["title"], "Через HTTP")

        status, _, updated = http_call(
            base_url, "PUT", "/api/tasks/4", {"done": True}
        )
        self.assertEqual(status, 200)
        self.assertTrue(updated["done"])

        status, _, deleted = http_call(
            base_url, "DELETE", "/api/tasks/4"
        )
        self.assertEqual(status, 200)
        self.assertEqual(deleted, {"deleted": 4})
        self.assertEqual(len(store["tasks"]), 3)

    def test_404_405_over_http(self):
        app = App()

        @app.get("/only")
        def only(request):
            return {"ok": True}

        base_url, stop = serve_app(app)
        self.addCleanup(stop)

        status, _, data = http_call(base_url, "GET", "/missing")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"], "Not Found")

        status, headers, data = http_call(base_url, "POST", "/only")
        self.assertEqual(status, 405)
        self.assertEqual(headers.get("Allow"), "GET")
        self.assertEqual(data["error"], "Method Not Allowed")

    def test_agent_over_http(self):
        replies = [
            {
                "action": "call_route",
                "method": "GET",
                "path": "/api/tasks",
                "query": {"done": "false"},
                "reason": "list open tasks",
            },
            {
                "action": "call_route",
                "method": "PUT",
                "path": "/api/tasks/1",
                "body": {"done": True},
                "reason": "close first task",
            },
            {
                "action": "call_route",
                "method": "POST",
                "path": "/api/tasks",
                "body": {"title": "Купить хлеб"},
                "reason": "add task",
            },
            {"action": "final_answer", "answer": "Готово"},
        ]
        app, store = make_todo_app()
        fake = FakeLLM(replies)
        app.enable_agent(llm_caller=fake)
        base_url, stop = serve_app(app)
        self.addCleanup(stop)

        status, _, data = http_call(
            base_url, "POST", "/agent", {"prompt": "сделай"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["answer"], "Готово")
        self.assertEqual(data["stopped_reason"], "final_answer")
        self.assertEqual(
            [s["status"] for s in data["steps"]],
            [200, 200, 201],
        )
        self.assertTrue(
            any(t["id"] == 4 and t["title"] == "Купить хлеб"
                for t in store["tasks"])
        )

    def test_concurrent_requests(self):
        app, store = make_todo_app()
        base_url, stop = serve_app(app)
        self.addCleanup(stop)

        results = []
        errors = []
        lock = threading.Lock()

        def worker():
            try:
                status, _, data = http_call(
                    base_url, "GET", "/api/tasks"
                )
                with lock:
                    results.append((status, len(data)))
            except Exception as exc:
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker) for _ in range(20)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 20)
        self.assertTrue(
            all(status == 200 and count == 3 for status, count in results)
        )

    def test_concurrent_agent_runs(self):
        def stateless_llm(messages):
            last = messages[-1]
            if last["content"].startswith("Step "):
                return {"action": "final_answer", "answer": "done"}
            return {
                "action": "call_route",
                "method": "GET",
                "path": "/api/tasks",
                "reason": "list",
            }

        app, _ = make_todo_app()
        app.enable_agent(llm_caller=stateless_llm)
        base_url, stop = serve_app(app)
        self.addCleanup(stop)

        results = []
        errors = []
        lock = threading.Lock()

        def worker(index):
            try:
                status, _, data = http_call(
                    base_url,
                    "POST",
                    "/agent",
                    {"prompt": f"list tasks {index}"},
                )
                with lock:
                    results.append((
                        status,
                        len(data.get("steps", [])) if isinstance(data, dict) else -1,
                        data.get("stopped_reason") if isinstance(data, dict) else None,
                    ))
            except Exception as exc:
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(i,))
            for i in range(5)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 5)
        for status, steps_count, stopped_reason in results:
            self.assertEqual(status, 200)
            self.assertEqual(steps_count, 1)
            self.assertEqual(stopped_reason, "final_answer")


if __name__ == "__main__":
    unittest.main()
