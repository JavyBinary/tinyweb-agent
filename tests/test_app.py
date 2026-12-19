import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _helpers

import unittest

from _helpers import (
    make_request,
    body_json,
    quiet,
    make_todo_app,
    FakeLLM,
)
from tinyweb.http import Request, Response
from tinyweb.app import App
from tinyweb.routing import NotFound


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

    def test_shortcuts_register_correct_method(self):
        for name in ("get", "post", "put", "delete", "patch"):
            with self.subTest(name=name):
                app = App()
                decorator = getattr(app, name)

                def handler(request):
                    return "ok"

                self.assertIs(decorator("/x")(handler), handler)
                routes = app.router.routes
                self.assertEqual(len(routes), 1)
                self.assertEqual(routes[0].method, name.upper())
                self.assertEqual(routes[0].path_template, "/x")
                resp = app.handle(make_request(name.upper(), "/x"))
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.body, b"ok")

    def test_debug_false_hides_detail(self):
        app = App(debug=False)

        @app.get("/boom")
        def boom(request):
            raise RuntimeError("boom")

        with quiet():
            resp = app.handle(make_request("GET", "/boom"))
        self.assertEqual(resp.status, 500)
        payload = body_json(resp)
        self.assertEqual(payload["error"], "Internal Server Error")
        self.assertNotIn("detail", payload)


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

    def test_enable_agent_deadline_param_passed(self):
        app, _ = make_todo_app()
        app.enable_agent(deadline_s=12.5, llm_caller=FakeLLM([]))
        self.assertEqual(app.agent.deadline_s, 12.5)


if __name__ == "__main__":
    unittest.main()
