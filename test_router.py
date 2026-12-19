import json
import logging
import unittest

from tinyweb.app import App
from tinyweb.http import Request, Response
from tinyweb.routing import Router, NotFound, MethodNotAllowed


def handler(request, **params):
    return params


class TestRouter(unittest.TestCase):
    def setUp(self):
        self.router = Router()
        self.router.add("GET", "/", handler)
        self.router.add("GET", "/notes/{id:int}", handler)
        self.router.add("GET", "/hello/{name}", handler)

    def test_simple_path(self):
        h, params = self.router.resolve("GET", "/")
        self.assertIs(h, handler)
        self.assertEqual(params, {})

    def test_int_param(self):
        _, params = self.router.resolve("GET", "/notes/5")
        self.assertEqual(params, {"id": 5})
        self.assertIsInstance(params["id"], int)

    def test_str_param(self):
        _, params = self.router.resolve("get", "/hello/vasya")
        self.assertEqual(params, {"name": "vasya"})

    def test_not_found(self):
        with self.assertRaises(NotFound):
            self.router.resolve("GET", "/nope")
        # id должен быть числом
        with self.assertRaises(NotFound):
            self.router.resolve("GET", "/notes/abc")

    def test_method_not_allowed(self):
        with self.assertRaises(MethodNotAllowed):
            self.router.resolve("POST", "/notes/5")


class TestApp(unittest.TestCase):
    def setUp(self):
        self.app = App()

        @self.app.get("/")
        def index(request):
            return "hello"

        @self.app.route("/notes/{id:int}", methods=["GET", "DELETE"])
        def note(request, id):
            return {"id": id, "method": request.method}

        @self.app.post("/notes")
        def create(request):
            return Response.json(request.json, status=201)

        @self.app.get("/error")
        def error(request):
            return 1 / 0

    def body(self, response):
        return json.loads(response.body.decode("utf-8"))

    def test_str_to_text(self):
        resp = self.app.handle(Request("GET", "/"))
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body, b"hello")

    def test_dict_to_json(self):
        resp = self.app.handle(Request("DELETE", "/notes/7"))
        self.assertEqual(resp.status, 200)
        self.assertEqual(self.body(resp), {"id": 7, "method": "DELETE"})

    def test_path_params_saved(self):
        req = Request("GET", "/notes/3")
        self.app.handle(req)
        self.assertEqual(req.path_params, {"id": 3})

    def test_response_as_is(self):
        req = Request("POST", "/notes", body=b'{"title": "test"}')
        resp = self.app.handle(req)
        self.assertEqual(resp.status, 201)
        self.assertEqual(self.body(resp), {"title": "test"})

    def test_404(self):
        self.assertEqual(self.app.handle(Request("GET", "/nope")).status, 404)

    def test_405(self):
        self.assertEqual(self.app.handle(Request("PUT", "/notes/1")).status, 405)

    def test_500(self):
        logging.disable(logging.CRITICAL)
        resp = self.app.handle(Request("GET", "/error"))
        logging.disable(logging.NOTSET)
        self.assertEqual(resp.status, 500)


if __name__ == "__main__":
    unittest.main()
