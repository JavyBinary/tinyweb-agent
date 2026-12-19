from __future__ import annotations

import json
import sys


class Request:
    """Тестовая заглушка Request, совместимая по контракту с tinyweb.http."""

    def __init__(self, method, path, query=None, headers=None, body=b""):
        self.method = method.upper()
        self.path = path
        self.query = dict(query or {})
        self.headers = dict(headers or {})
        self.body = body if isinstance(body, bytes) else str(body).encode("utf-8")
        self.path_params = {}

    @property
    def json(self):
        if not self.body:
            return None
        try:
            return json.loads(self.body.decode("utf-8"))
        except ValueError:
            return None


class Response:
    """Тестовая заглушка Response, совместимая по контракту с tinyweb.http."""

    def __init__(self, body=b"", status=200, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        elif not isinstance(body, bytes):
            body = bytes(body)
        self.body = body
        self.status = int(status)
        self.headers = dict(headers or {})

    @classmethod
    def json(cls, data, status=200):
        return cls(
            json.dumps(data, ensure_ascii=False),
            status=status,
            headers={"Content-Type": "application/json; charset=utf-8"},
        )

    @classmethod
    def html(cls, text, status=200):
        return cls(
            text,
            status=status,
            headers={"Content-Type": "text/html; charset=utf-8"},
        )

    @classmethod
    def text(cls, text, status=200):
        return cls(
            text,
            status=status,
            headers={"Content-Type": "text/plain; charset=utf-8"},
        )


def ensure_tinyweb_http() -> str:
    """Использует реальный tinyweb.http, если он есть, иначе подставляет заглушку."""
    try:
        import tinyweb.http
        return "real"
    except ModuleNotFoundError as e:
        if e.name != "tinyweb.http":
            raise
    import tinyweb

    sys.modules["tinyweb.http"] = sys.modules[__name__]
    tinyweb.http = sys.modules[__name__]
    return "stub"
