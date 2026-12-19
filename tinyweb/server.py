from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .http import Request


def run(app, host: str = "127.0.0.1", port: int = 8000) -> None:
    """Запускает ThreadingHTTPServer и передаёт запросы в app.handle."""

    class Handler(BaseHTTPRequestHandler):
        def _handle(self):
            parts = urlsplit(self.path)
            path = parts.path or "/"
            query = {
                key: values[0]
                for key, values in parse_qs(parts.query).items()
            }

            length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(length) if length else b""
            headers = dict(self.headers)

            request = Request(self.command, path, query, headers, body)
            response = app.handle(request)

            self.send_response(response.status)
            for name, value in response.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(response.body)))
            self.end_headers()
            self.wfile.write(response.body)

        do_GET = _handle
        do_POST = _handle
        do_PUT = _handle
        do_DELETE = _handle
        do_PATCH = _handle

    server = ThreadingHTTPServer((host, port), Handler)
    print(f"tinyweb запущен на http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен")
    finally:
        server.server_close()
