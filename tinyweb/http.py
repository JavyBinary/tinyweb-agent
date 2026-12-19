import json


class Request:
    """HTTP-запрос, который App получает от сервера."""

    def __init__(
        self,
        method: str,
        path: str,
        query: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ):
        self.method = method.upper()
        self.path = path
        self.query = dict(query or {})
        self.headers = dict(headers or {})
        self.body = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.path_params = {}

    @property
    def json(self):
        """Возвращает тело как JSON или None, если тело пустое/невалидное."""
        if not self.body:
            return None
        try:
            return json.loads(self.body.decode("utf-8"))
        except ValueError:
            return None


class Response:
    """HTTP-ответ, который возвращает обработчик или App."""

    def __init__(
        self,
        body: str | bytes = b"",
        status: int = 200,
        headers: dict[str, str] | None = None,
    ):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.body = body
        self.status = int(status)
        self.headers = dict(headers or {})
        if not any(key.lower() == "content-type" for key in self.headers):
            self.headers["Content-Type"] = "text/plain; charset=utf-8"

    @classmethod
    def json(cls, data, status: int = 200) -> "Response":
        return cls(
            json.dumps(data, ensure_ascii=False),
            status=status,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )

    @classmethod
    def html(cls, text: str, status: int = 200) -> "Response":
        return cls(
            text,
            status=status,
            headers={"Content-Type": "text/html; charset=utf-8"},
        )

    @classmethod
    def text(cls, text: str, status: int = 200) -> "Response":
        return cls(
            text,
            status=status,
            headers={"Content-Type": "text/plain; charset=utf-8"},
        )
