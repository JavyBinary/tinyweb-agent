import copy
import contextlib
import http.server
import io
import json
import os
import socket
import sys
import threading
import urllib.parse

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)
for p in (ROOT, TESTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import _http_stub

HTTP_IMPL = _http_stub.ensure_tinyweb_http()

from tinyweb.http import Request, Response
from tinyweb.app import App


def make_request(method, path, query=None, body=None, headers=None):
    if body is None:
        raw = b""
    elif isinstance(body, bytes):
        raw = body
    elif isinstance(body, (dict, list)):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    else:
        raw = str(body).encode("utf-8")
    return Request(
        method,
        path,
        query or {},
        headers or {"Content-Type": "application/json"},
        raw,
    )


def body_json(resp):
    return json.loads(resp.body.decode("utf-8"))


def quiet():
    return contextlib.redirect_stderr(io.StringIO())


def make_todo_app():
    app = App()
    store = {
        "tasks": [
            {"id": 1, "title": "Купить молоко", "done": False},
            {"id": 2, "title": "Сдать отчёт", "done": False},
            {"id": 3, "title": "Позвонить маме", "done": True},
        ],
        "next_id": 4,
    }

    def find_task(task_id):
        for task in store["tasks"]:
            if task["id"] == task_id:
                return task
        return None

    @app.get("/api/tasks")
    def list_tasks(request):
        """List tasks. Optional query: done=true|false."""
        done = request.query.get("done")
        tasks = store["tasks"]
        if done in ("true", "false"):
            flag = done == "true"
            tasks = [t for t in tasks if t["done"] is flag]
        return tasks

    @app.get("/api/tasks/{id:int}")
    def get_task(request, id):
        """Get one task by id."""
        task = find_task(id)
        if task is None:
            return Response.json({"error": "not found"}, status=404)
        return task

    @app.post("/api/tasks", body_schema={"title": "string, required", "done": "boolean, optional"})
    def create_task(request):
        """Create a new task."""
        data = request.json
        if not isinstance(data, dict) or not data.get("title"):
            return Response.json({"error": "title is required"}, status=400)
        task = {
            "id": store["next_id"],
            "title": data["title"],
            "done": bool(data.get("done", False)),
        }
        store["next_id"] += 1
        store["tasks"].append(task)
        return Response.json(task, status=201)

    @app.put("/api/tasks/{id:int}", body_schema={"title": "string, optional", "done": "boolean, optional"})
    def update_task(request, id):
        """Update a task."""
        task = find_task(id)
        if task is None:
            return Response.json({"error": "not found"}, status=404)
        data = request.json
        if isinstance(data, dict):
            if "title" in data:
                task["title"] = data["title"]
            if "done" in data:
                task["done"] = bool(data["done"])
        return task

    @app.delete("/api/tasks/{id:int}")
    def delete_task(request, id):
        """Delete one task by id."""
        task = find_task(id)
        if task is None:
            return Response.json({"error": "not found"}, status=404)
        store["tasks"].remove(task)
        return {"deleted": id}

    @app.delete("/api/tasks", allow_agent=False)
    def delete_all_tasks(request):
        """Delete ALL tasks."""
        store["tasks"].clear()
        return {"deleted": "all"}

    return app, store


class FakeLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, messages):
        self.calls.append(copy.deepcopy(messages))
        if not self.replies:
            raise AssertionError("FakeLLM: no more scripted replies")
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, type) and issubclass(reply, BaseException):
            raise reply()
        if isinstance(reply, dict):
            return json.dumps(reply, ensure_ascii=False)
        return reply


class FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeClock:
    def __init__(self, start=0.0):
        self._now = start

    @property
    def now(self):
        return self._now

    def advance(self, sec):
        self._now += sec
        return self._now

    def __call__(self):
        return self._now


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def serve_app(app):
    # Тестовый адаптер для e2e, а не server.py Человека 1.
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _handle(self):
            parts = urllib.parse.urlsplit(self.path)
            path = parts.path or "/"
            query = dict(
                urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            )
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length else b""
            req = Request(
                self.command,
                path,
                query,
                dict(self.headers),
                body,
            )
            resp = app.handle(req)
            self.send_response(resp.status)
            for key, value in resp.headers.items():
                if key.lower() == "content-length":
                    continue
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(resp.body)))
            self.end_headers()
            if resp.body:
                self.wfile.write(resp.body)

        do_GET = _handle
        do_POST = _handle
        do_PUT = _handle
        do_PATCH = _handle
        do_DELETE = _handle

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    return base_url, stop
