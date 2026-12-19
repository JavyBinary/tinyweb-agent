import logging

from .http import Response
from .routing import Router, NotFound, MethodNotAllowed

logger = logging.getLogger("tinyweb")


class App:
    def __init__(self):
        self.router = Router()

    def route(self, path, methods=None):
        """Декоратор: регистрирует функцию как обработчик пути."""
        if methods is None:
            methods = ["GET"]

        def decorator(func):
            for method in methods:
                self.router.add(method, path, func)
            return func

        return decorator

    def get(self, path):
        return self.route(path, ["GET"])

    def post(self, path):
        return self.route(path, ["POST"])

    def put(self, path):
        return self.route(path, ["PUT"])

    def delete(self, path):
        return self.route(path, ["DELETE"])

    def handle(self, request):
        """Принимает Request, возвращает Response. Исключения наружу не кидает."""
        try:
            handler, params = self.router.resolve(request.method, request.path)
        except NotFound:
            return Response.json({"error": "not found"}, status=404)
        except MethodNotAllowed:
            return Response.json({"error": "method not allowed"}, status=405)

        request.path_params = params

        try:
            result = handler(request, **params)
        except Exception:
            logger.exception("Ошибка в обработчике %s", handler.__name__)
            return Response.json({"error": "internal server error"}, status=500)

        return self.make_response(result)

    @staticmethod
    def make_response(result):
        """Превращает то, что вернул обработчик, в Response."""
        if isinstance(result, Response):
            return result
        if isinstance(result, (dict, list)):
            return Response.json(result)
        if isinstance(result, str):
            return Response.text(result)
        if result is None:
            return Response(b"", status=204)
        raise TypeError(f"Обработчик вернул неподдерживаемый тип: {type(result)}")

    def run(self, host="127.0.0.1", port=8000):
        from .server import run
        run(self, host, port)
