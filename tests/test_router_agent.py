import copy, contextlib, io, json, os, socket, sys, unittest, urllib.error
from unittest import mock
TESTS_DIR = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(TESTS_DIR)
for p in (ROOT, TESTS_DIR):
    if p not in sys.path: sys.path.insert(0, p)
import _http_stub
HTTP_IMPL = _http_stub.ensure_tinyweb_http()
from tinyweb.http import Request, Response
from tinyweb.app import App
from tinyweb.routing import Router, Route, NotFound, MethodNotAllowed, normalize_path, compile_path
from tinyweb.agent import (AgentDispatcher, LLMUnavailable, LLMResponseError, BLOCKED,
                           extract_json_object, validate_action, parse_llm_output)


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


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class TestRouting(unittest.TestCase):
    def test_normalize_path(self):
        cases = {
            "": "/",
            "/": "/",
            "///": "/",
            "/api/tasks/": "/api/tasks",
            "/api/tasks": "/api/tasks",
            "/api//tasks": "/api//tasks",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_path(raw), expected)

    def test_compile_path_examples(self):
        cases = [
            ("/api/tasks/", "^/api/tasks$", {}),
            ("/api/tasks/{id:int}", "^/api/tasks/(?P<id>[0-9]+)$", {"id": int}),
            ("/hello/{name}", "^/hello/(?P<name>[^/]+)$", {"name": str}),
            ("/", "^/$", {}),
        ]
        for template, pattern, converters in cases:
            with self.subTest(template=template):
                regex, convs = compile_path(template)
                self.assertEqual(regex.pattern, pattern)
                self.assertEqual(convs, converters)

    def test_compile_path_errors(self):
        for bad in (
            "api/x",
            "/x/{id:float}",
            "/x/{a}/{a}",
            "/x/{id",
            "/x/{request}",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    compile_path(bad)

    def test_resolve_static_and_params(self):
        router = Router()

        def handler(request, **params):
            return params

        router.add("GET", "/api/tasks/{id:int}", handler)
        router.add("GET", "/hello/{name}", handler)

        route, params = router.resolve_route("GET", "/api/tasks/42")
        self.assertEqual(params, {"id": 42})
        self.assertIsInstance(params["id"], int)

        route, params = router.resolve_route("GET", "/hello/World")
        self.assertEqual(params, {"name": "World"})
        self.assertIsInstance(params["name"], str)

    def test_int_rejects_non_digits(self):
        router = Router()
        router.add("GET", "/api/tasks/{id:int}", lambda request, id: id)
        for path in ("/api/tasks/abc", "/api/tasks/-1"):
            with self.subTest(path=path):
                with self.assertRaises(NotFound):
                    router.resolve_route("GET", path)

    def test_trailing_slash(self):
        for template in ("/api/tasks", "/api/tasks/"):
            for path in ("/api/tasks", "/api/tasks/"):
                with self.subTest(template=template, path=path):
                    router = Router()
                    router.add("GET", template, lambda request: "ok")
                    route, params = router.resolve_route("GET", path)
                    self.assertEqual(route.path_template, "/api/tasks")
                    self.assertEqual(params, {})

    def test_root_path(self):
        router = Router()
        route = router.add("GET", "/", lambda request: "root")
        for path in ("/", ""):
            with self.subTest(path=path):
                found, params = router.resolve_route("GET", path)
                self.assertIs(found, route)
                self.assertEqual(params, {})

    def test_not_found_and_method_not_allowed(self):
        router = Router()
        router.add("GET", "/api/tasks", lambda request: "get")
        router.add("DELETE", "/api/tasks", lambda request: "delete")

        with self.assertRaises(NotFound):
            router.resolve_route("GET", "/missing")

        with self.assertRaises(MethodNotAllowed) as ctx:
            router.resolve_route("PUT", "/api/tasks")
        self.assertEqual(ctx.exception.allowed, ["DELETE", "GET"])
        self.assertEqual(ctx.exception.method, "PUT")
        self.assertEqual(ctx.exception.path, "/api/tasks")

    def test_resolve_returns_handler(self):
        router = Router()

        def handler(request, id):
            return id

        router.add("GET", "/api/tasks/{id:int}", handler)
        resolved_handler, params = router.resolve("GET", "/api/tasks/7")
        self.assertIs(resolved_handler, handler)
        self.assertEqual(params, {"id": 7})

    def test_later_route_matches_other_method(self):
        router = Router()
        router.add("GET", "/a/{x}", lambda request, x: "first")
        second = router.add("POST", "/a/b", lambda request: "second")

        route, params = router.resolve_route("POST", "/a/b")
        self.assertIs(route, second)
        self.assertEqual(params, {})

    def test_unquote_str_param(self):
        router = Router()
        router.add("GET", "/hello/{name}", lambda request, name: name)
        _, params = router.resolve_route("GET", "/hello/%D0%9C%D0%B8%D1%80")
        self.assertEqual(params["name"], "Мир")

    def test_duplicate_route_raises(self):
        router = Router()
        router.add("GET", "/api/tasks/{id:int}", lambda request, id: id)
        with self.assertRaises(ValueError):
            router.add("GET", "/api/tasks/{id:int}", lambda request, id: id)

    def test_bad_method_raises(self):
        router = Router()
        for method in ("", "123", "GE T"):
            with self.subTest(method=method):
                with self.assertRaises(ValueError):
                    router.add(method, "/x", lambda request: None)

    def test_non_callable_raises(self):
        router = Router()
        with self.assertRaises(TypeError):
            router.add("GET", "/x", "not callable")

    def test_description_from_docstring_and_override(self):
        router = Router()

        def handler(request):
            """Handler docstring."""
            return None

        r1 = router.add("GET", "/a", handler)
        self.assertEqual(r1.description, "Handler docstring.")

        r2 = router.add("GET", "/b", handler, description="  Explicit description  ")
        self.assertEqual(r2.description, "Explicit description")

        r3 = router.add("GET", "/c", handler, description="")
        self.assertEqual(r3.description, "")

    def test_get_agent_routes(self):
        router = Router()

        def handler(request, id):
            """Get one task by id."""
            return id

        router.add(
            "GET",
            "/api/tasks/{id:int}",
            handler,
            description="Get one task by id.",
            body_schema={"x": "string"},
        )
        router.add(
            "DELETE",
            "/api/tasks",
            handler,
            allow_agent=False,
            description="Delete ALL tasks.",
        )
        routes = router.get_agent_routes()
        self.assertEqual(
            routes,
            [
                {
                    "method": "GET",
                    "path": "/api/tasks/{id}",
                    "path_params": {"id": "int"},
                    "description": "Get one task by id.",
                    "body_schema": {"x": "string"},
                }
            ],
        )


class TestAppHandle(unittest.TestCase):
    def test_decorator_returns_same_function(self):
        app = App()

        def handler(request):
            return "ok"

        self.assertIs(app.get("/x")(handler), handler)

    def test_route_default_get_and_methods(self):
        app = App()

        @app.route("/a")
        def a(request):
            return "a"

        @app.route("/b", methods=["post", "PUT"])
        def b(request):
            return "b"

        methods = ["get", "GET"]
        app.route("/c", methods=methods)(lambda request: "c")
        self.assertEqual(methods, ["get", "GET"])

        @app.route("/d", methods="POST")
        def d(request):
            return "d"

        registered = [(r.method, r.path_template) for r in app.router.routes]
        self.assertEqual(
            registered,
            [
                ("GET", "/a"),
                ("POST", "/b"),
                ("PUT", "/b"),
                ("GET", "/c"),
                ("POST", "/d"),
            ],
        )
        self.assertEqual(app.handle(make_request("POST", "/b")).body, b"b")
        self.assertEqual(app.handle(make_request("GET", "/d")).status, 405)

    def test_dict_list_str_response_none_tuple(self):
        app = App()
        created = Response.json({"created": True}, status=201)

        @app.get("/dict")
        def d(request):
            return {"a": 1}

        @app.get("/list")
        def lst(request):
            return [1, 2]

        @app.get("/str")
        def s(request):
            return "hello"

        @app.get("/resp")
        def resp_handler(request):
            return created

        @app.get("/none")
        def none_handler(request):
            return None

        @app.get("/tuple")
        def tuple_handler(request):
            return {"e": 1}, 400

        r = app.handle(make_request("GET", "/dict"))
        self.assertEqual(r.status, 200)
        self.assertEqual(body_json(r), {"a": 1})

        r = app.handle(make_request("GET", "/list"))
        self.assertEqual(r.status, 200)
        self.assertEqual(body_json(r), [1, 2])

        r = app.handle(make_request("GET", "/str"))
        self.assertEqual(r.status, 200)
        self.assertEqual(r.body, b"hello")

        r = app.handle(make_request("GET", "/resp"))
        self.assertEqual(r.status, 201)
        self.assertIs(r, created)

        r = app.handle(make_request("GET", "/none"))
        self.assertEqual(r.status, 204)
        self.assertEqual(r.body, b"")

        r = app.handle(make_request("GET", "/tuple"))
        self.assertEqual(r.status, 400)
        self.assertEqual(body_json(r), {"e": 1})

    def test_path_params_set_on_request(self):
        app = App()
        observed = {}

        @app.get("/items/{id:int}")
        def item(request, id):
            observed["path_params"] = dict(request.path_params)
            observed["arg"] = id
            return {"id": id}

        resp = app.handle(make_request("GET", "/items/7"))
        self.assertEqual(resp.status, 200)
        self.assertEqual(observed["path_params"], {"id": 7})
        self.assertEqual(observed["arg"], 7)

    def test_404_json(self):
        app = App()
        resp = app.handle(make_request("GET", "/missing"))
        self.assertEqual(resp.status, 404)
        self.assertEqual(body_json(resp)["error"], "Not Found")

    def test_405_json_and_allow_header(self):
        app = App()

        @app.get("/only")
        def only(request):
            return "ok"

        resp = app.handle(make_request("POST", "/only"))
        self.assertEqual(resp.status, 405)
        self.assertEqual(resp.headers["Allow"], "GET")
        self.assertEqual(body_json(resp)["error"], "Method Not Allowed")

    def test_500_never_raises(self):
        app = App()

        @app.get("/boom")
        def boom(request):
            raise RuntimeError("boom")

        @app.get("/weird")
        def weird(request):
            return object()

        with quiet():
            resp = app.handle(make_request("GET", "/boom"))
        self.assertEqual(resp.status, 500)
        self.assertIn("boom", body_json(resp)["detail"])

        with quiet():
            resp = app.handle(make_request("GET", "/weird"))
        self.assertEqual(resp.status, 500)
        self.assertIn("TypeError", body_json(resp)["detail"])

    def test_todo_crud_via_handle(self):
        app, store = make_todo_app()
        resp = app.handle(
            make_request("GET", "/api/tasks", query={"done": "false"})
        )
        self.assertEqual(resp.status, 200)
        tasks = body_json(resp)
        self.assertEqual(len(tasks), 2)
        self.assertTrue(all(not t["done"] for t in tasks))

        resp = app.handle(
            make_request("POST", "/api/tasks", body={"title": "Новая задача"})
        )
        self.assertEqual(resp.status, 201)
        created = body_json(resp)
        self.assertEqual(created["id"], 4)
        self.assertEqual(len(store["tasks"]), 4)


class TestEnableAgent(unittest.TestCase):
    def test_enable_agent_registers_endpoint_blocked(self):
        app, _ = make_todo_app()
        app.enable_agent(llm_caller=FakeLLM([]))

        route, _ = app.router.resolve_route("POST", "/agent")
        self.assertIs(route.allow_agent, False)

        resp = app.handle(make_request("GET", "/agent/routes"))
        self.assertEqual(resp.status, 200)
        routes = body_json(resp)["routes"]
        self.assertFalse(
            any(r["path"] == "/agent" for r in routes),
            routes,
        )
        self.assertFalse(
            any(
                r["method"] == "DELETE" and r["path"] == "/api/tasks"
                for r in routes
            ),
            routes,
        )

    def test_enable_agent_twice_raises(self):
        app, _ = make_todo_app()
        app.enable_agent(llm_caller=FakeLLM([]))
        with self.assertRaises(RuntimeError):
            app.enable_agent(llm_caller=FakeLLM([]))

    def test_enable_agent_validation(self):
        app, _ = make_todo_app()
        with self.assertRaises(ValueError):
            app.enable_agent(api_format="foo", llm_caller=FakeLLM([]))
        self.assertIsNone(app.agent)
        with self.assertRaises(NotFound):
            app.router.resolve_route("POST", "/agent")

        with self.assertRaises(ValueError):
            app.enable_agent(max_steps=0, llm_caller=FakeLLM([]))
        self.assertIsNone(app.agent)
        with self.assertRaises(NotFound):
            app.router.resolve_route("POST", "/agent")

    def test_agent_endpoint_bad_body(self):
        app, _ = make_todo_app()
        app.enable_agent(llm_caller=FakeLLM([]))
        for body in (None, {"prompt": ""}, {"x": 1}):
            with self.subTest(body=body):
                resp = app.handle(
                    make_request("POST", "/agent", body=body)
                )
                self.assertEqual(resp.status, 400)

    def test_agent_endpoint_wrong_method(self):
        app, _ = make_todo_app()
        app.enable_agent(llm_caller=FakeLLM([]))
        resp = app.handle(make_request("GET", "/agent"))
        self.assertEqual(resp.status, 405)
        self.assertEqual(resp.headers["Allow"], "POST")


class TestParsing(unittest.TestCase):
    def test_extract_plain_fenced_think_and_noise(self):
        target = {"action": "final_answer", "answer": "ok"}
        variants = [
            json.dumps(target),
            "```json\n" + json.dumps(target) + "\n```",
            "```\n" + json.dumps(target) + "\n```",
            "<think>reasoning here</think>\n" + json.dumps(target),
            "Sure! " + json.dumps(target) + " hope it helps",
        ]
        for raw in variants:
            with self.subTest(raw=raw):
                self.assertEqual(extract_json_object(raw), target)

    def test_extract_errors(self):
        for raw in ("not json", "[1,2]", None):
            with self.subTest(raw=raw):
                with self.assertRaises(LLMResponseError):
                    extract_json_object(raw)

    def test_validate_action_normalizes(self):
        action = validate_action({
            "action": "call_route",
            "method": "get",
            "path": "/api/tasks?done=false",
            "reason": "list",
        })
        self.assertEqual(action["method"], "GET")
        self.assertEqual(action["path"], "/api/tasks")
        self.assertEqual(action["query"], {"done": "false"})
        self.assertEqual(action["reason"], "list")

        action = validate_action({
            "action": "call_route",
            "method": "GET",
            "path": "/api/tasks?done=1&x=2",
            "query": {"done": False},
        })
        self.assertEqual(action["path"], "/api/tasks")
        self.assertEqual(action["query"], {"done": "false", "x": "2"})

        action = validate_action({"answer": "done"})
        self.assertEqual(
            action, {"action": "final_answer", "answer": "done"}
        )

        action = validate_action({
            "action": "final_answer",
            "answer": {"x": 1},
        })
        self.assertEqual(action["action"], "final_answer")
        self.assertIsInstance(action["answer"], str)
        self.assertEqual(json.loads(action["answer"]), {"x": 1})

        action = validate_action({"method": "POST", "path": "/api/tasks"})
        self.assertEqual(action["action"], "call_route")
        self.assertEqual(action["method"], "POST")
        self.assertEqual(action["path"], "/api/tasks")
        self.assertEqual(action["query"], {})
        self.assertIsNone(action["body"])

    def test_validate_action_errors(self):
        cases = [
            {"action": "dance"},
            {"action": "call_route", "method": "TRACE", "path": "/x"},
            {"action": "call_route", "method": "GET", "path": "x"},
            {"action": "call_route", "method": "GET", "path": "/api/tasks/{id}"},
            {"action": "call_route", "method": "GET", "path": "/x", "query": ["a"]},
            {"action": "final_answer"},
        ]
        for obj in cases:
            with self.subTest(obj=obj):
                with self.assertRaises(LLMResponseError):
                    validate_action(obj)


class TestAgentLoop(unittest.TestCase):
    def _enable(self, replies, **kwargs):
        app, store = make_todo_app()
        fake = FakeLLM(replies)
        app.enable_agent(llm_caller=fake, **kwargs)
        return app, store, fake

    def test_three_step_chain(self):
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
                "reason": "close the first open task",
            },
            {
                "action": "call_route",
                "method": "POST",
                "path": "/api/tasks",
                "body": {"title": "Купить хлеб"},
                "reason": "add the new task",
            },
            {"action": "final_answer", "answer": "Готово"},
        ]
        app, store, fake = self._enable(replies)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "сделай задачу"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(len(data["steps"]), 3)
        self.assertEqual(
            [step["status"] for step in data["steps"]],
            [200, 200, 201],
        )
        self.assertEqual(data["stopped_reason"], "final_answer")
        self.assertEqual(data["answer"], "Готово")

        task1 = next(t for t in store["tasks"] if t["id"] == 1)
        self.assertTrue(task1["done"])
        task4 = next(t for t in store["tasks"] if t["id"] == 4)
        self.assertEqual(task4["title"], "Купить хлеб")

        system_prompt = fake.calls[0][0]["content"]
        self.assertIn("/api/tasks/{id}", system_prompt)
        self.assertNotIn("/agent", system_prompt)
        self.assertNotIn("Delete ALL tasks", system_prompt)
        self.assertIn(
            "Step 1 result: GET /api/tasks -> HTTP 200",
            fake.calls[1][-1]["content"],
        )

    def test_blocked_by_policy(self):
        replies = [
            {
                "action": "call_route",
                "method": "DELETE",
                "path": "/api/tasks",
                "reason": "clear everything",
            },
            {"action": "final_answer", "answer": "Нельзя"},
        ]
        app, store, fake = self._enable(replies)
        result = app.agent.run("удали всё")
        self.assertEqual(result["steps"][0]["status"], BLOCKED)
        self.assertEqual(len(store["tasks"]), 3)
        self.assertIn("FORBIDDEN", fake.calls[1][-1]["content"])

    def test_recursion_guard(self):
        replies = [
            {
                "action": "call_route",
                "method": "POST",
                "path": "/agent",
                "body": {"prompt": "loop"},
                "reason": "recurse",
            },
            {"action": "final_answer", "answer": "stop"},
        ]
        app, _, fake = self._enable(replies)
        result = app.agent.run("loop")
        self.assertEqual(result["steps"][0]["status"], BLOCKED)
        self.assertEqual(len(fake.calls), 2)

    def test_recovers_from_bad_json(self):
        good = json.dumps({"action": "final_answer", "answer": "recovered"})
        replies = ["Sure, here it is", "```json\n" + good + "\n```"]
        app, _, fake = self._enable(replies)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(data["steps"], [])
        self.assertEqual(data["answer"], "recovered")
        self.assertEqual(len(fake.calls), 2)
        self.assertTrue(
            fake.calls[1][-1]["content"].startswith(
                "Your previous reply could not be used"
            )
        )

    def test_bad_json_three_times_gives_502(self):
        replies = ["bad one", "bad two", "bad three"]
        app, _, fake = self._enable(replies)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 502)
        self.assertEqual(
            body_json(resp)["error"], "LLM returned invalid output"
        )
        self.assertEqual(len(fake.calls), 3)

    def test_max_steps_with_final(self):
        get_action = {
            "action": "call_route",
            "method": "GET",
            "path": "/api/tasks",
            "reason": "list",
        }
        app, _, fake = self._enable(
            [get_action, get_action, {"action": "final_answer", "answer": "partial"}],
            max_steps=2,
        )
        result = app.agent.run("hi")
        self.assertEqual(result["stopped_reason"], "max_steps")
        self.assertEqual(len(result["steps"]), 2)
        self.assertEqual(result["answer"], "partial")
        self.assertIn(
            "Route call limit (2) reached",
            fake.calls[2][-1]["content"],
        )

    def test_max_steps_fallback_answer(self):
        get_action = {
            "action": "call_route",
            "method": "GET",
            "path": "/api/tasks",
            "reason": "list",
        }
        app, _, fake = self._enable([get_action, get_action], max_steps=1)
        result = app.agent.run("hi")
        self.assertIn("лимит шагов (1)", result["answer"])
        self.assertEqual(result["stopped_reason"], "max_steps")

    def test_unknown_route_is_404_step(self):
        replies = [
            {
                "action": "call_route",
                "method": "GET",
                "path": "/api/nope",
                "reason": "try",
            },
            {"action": "final_answer", "answer": "done"},
        ]
        app, _, _ = self._enable(replies)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(data["steps"][0]["status"], 404)

    def test_llm_unavailable_from_caller(self):
        app, _, _ = self._enable([ConnectionError("refused")])
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 503)
        self.assertEqual(body_json(resp)["error"], "LLM unavailable")

        get_action = {
            "action": "call_route",
            "method": "GET",
            "path": "/api/tasks",
            "reason": "list",
        }
        app2, _, _ = self._enable([get_action, TimeoutError("timed out")])
        resp2 = app2.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp2.status, 503)
        self.assertEqual(len(body_json(resp2)["steps"]), 1)

    def test_catalog_built_per_request(self):
        app, _, fake = self._enable([
            {"action": "final_answer", "answer": "ok"}
        ])

        @app.get("/api/extra")
        def extra(request):
            """Extra route."""
            return {"ok": True}

        app.agent.run("hi")
        system_prompt = fake.calls[0][0]["content"]
        self.assertIn("/api/extra", system_prompt)
        self.assertIn("Extra route.", system_prompt)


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

        orig = mock.patch("urllib.request.urlopen", side_effect=fake_urlopen)
        with orig:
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


if __name__ == "__main__":
    unittest.main()
