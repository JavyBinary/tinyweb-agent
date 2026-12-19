from tinyweb.http import Response
from tinyweb.server import run


class FakeApp:
    """Заглушка App для проверки сервера без остального фреймворка."""

    def handle(self, request):
        return Response.json({
            "method": request.method,
            "path": request.path,
            "query": request.query,
            "json": request.json,
        })


if __name__ == "__main__":
    run(FakeApp(), host="127.0.0.1", port=8000)
