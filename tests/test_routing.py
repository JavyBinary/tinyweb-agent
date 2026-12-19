import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _helpers

import random
import unittest

from tinyweb.routing import (
    Router,
    Route,
    NotFound,
    MethodNotAllowed,
    normalize_path,
    compile_path,
)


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

    def test_fuzz_random_paths_never_crash(self):
        router = Router()
        router.add("GET", "/api/tasks", lambda request: "list")
        router.add("GET", "/api/tasks/{id:int}", lambda request, id: id)
        router.add("GET", "/hello/{name}", lambda request, name: name)
        router.add("POST", "/api/tasks", lambda request: "create")

        rng = random.Random(42)
        alphabet = "/abc{}%:0-9._~ "
        for _ in range(500):
            path = "".join(
                rng.choice(alphabet) for _ in range(rng.randint(0, 24))
            )
            try:
                route, params = router.resolve_route("GET", path)
            except (NotFound, MethodNotAllowed):
                continue
            self.assertIsInstance(route, Route)
            self.assertIsInstance(params, dict)


if __name__ == "__main__":
    unittest.main()
