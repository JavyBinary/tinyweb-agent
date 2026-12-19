from __future__ import annotations

import json
import traceback
from typing import Any, Callable

from .http import Request, Response
from .routing import Router, NotFound, MethodNotAllowed, normalize_path
from .agent import AgentDispatcher


class App:
    """Приложение tinyweb: маршруты, обработка запросов и встроенный агент."""

    def __init__(self, *, debug: bool = True) -> None:
        self.router: Router = Router()
        self.agent: AgentDispatcher | None = None
        self.debug = debug

    def route(
        self,
        path: str,
        methods: list[str] | None = None,
        *,
        allow_agent: bool = True,
        description: str | None = None,
        body_schema: dict | None = None,
    ) -> Callable[[Callable], Callable]:
        """Декоратор регистрации обработчика на одном или нескольких методах."""
        if methods is None:
            methods_list = ["GET"]
        elif isinstance(methods, str):
            methods_list = [methods]
        else:
            methods_list = list(methods)

        normalized: list[str] = []
        for m in methods_list:
            upper = str(m).strip().upper()
            if upper and upper not in normalized:
                normalized.append(upper)
        if not normalized:
            raise ValueError("Route must have at least one HTTP method")

        def decorator(func: Callable) -> Callable:
            for m in normalized:
                self.router.add(
                    m,
                    path,
                    func,
                    allow_agent=allow_agent,
                    description=description,
                    body_schema=body_schema,
                )
            return func

        return decorator

    def _shortcut(
        self,
        method: str,
        path: str,
        allow_agent: bool = True,
        description: str | None = None,
        body_schema: dict | None = None,
    ) -> Callable[[Callable], Callable]:
        return self.route(
            path, [method], allow_agent=allow_agent,
            description=description, body_schema=body_schema,
        )

    def get(
        self,
        path: str,
        *,
        allow_agent: bool = True,
        description: str | None = None,
        body_schema: dict | None = None,
    ) -> Callable[[Callable], Callable]:
        return self._shortcut("GET", path, allow_agent, description, body_schema)

    def post(
        self,
        path: str,
        *,
        allow_agent: bool = True,
        description: str | None = None,
        body_schema: dict | None = None,
    ) -> Callable[[Callable], Callable]:
        return self._shortcut("POST", path, allow_agent, description, body_schema)

    def put(
        self,
        path: str,
        *,
        allow_agent: bool = True,
        description: str | None = None,
        body_schema: dict | None = None,
    ) -> Callable[[Callable], Callable]:
        return self._shortcut("PUT", path, allow_agent, description, body_schema)

    def delete(
        self,
        path: str,
        *,
        allow_agent: bool = True,
        description: str | None = None,
        body_schema: dict | None = None,
    ) -> Callable[[Callable], Callable]:
        return self._shortcut("DELETE", path, allow_agent, description, body_schema)

    def patch(
        self,
        path: str,
        *,
        allow_agent: bool = True,
        description: str | None = None,
        body_schema: dict | None = None,
    ) -> Callable[[Callable], Callable]:
        return self._shortcut("PATCH", path, allow_agent, description, body_schema)

    def handle(self, request: Request) -> Response:
        """Обрабатывает запрос; никогда не бросает исключений наружу."""
        try:
            try:
                route, params = self.router.resolve_route(
                    request.method, request.path
                )
            except NotFound as e:
                return self._error(404, {"error": "Not Found", "path": e.path})
            except MethodNotAllowed as e:
                resp = self._error(
                    405,
                    {
                        "error": "Method Not Allowed",
                        "method": e.method,
                        "path": e.path,
                        "allowed": e.allowed,
                    },
                )
                resp.headers["Allow"] = ", ".join(e.allowed)
                return resp

            request.path_params = params
            result = route.handler(request, **params)
            return self._to_response(result)
        except Exception as exc:
            traceback.print_exc()
            payload = {"error": "Internal Server Error"}
            if self.debug:
                payload["detail"] = f"{type(exc).__name__}: {exc}"
            return self._error(500, payload)

    @staticmethod
    def _to_response(result: Any) -> Response:
        """Преобразует возвращаемое значение обработчика в Response."""
        if isinstance(result, Response):
            return result
        if isinstance(result, (dict, list)):
            return Response.json(result)
        if isinstance(result, str):
            return Response.text(result)
        if result is None:
            return Response(b"", status=204)
        if isinstance(result, (bytes, bytearray)):
            return Response(bytes(result))
        if (
            isinstance(result, tuple)
            and len(result) == 2
            and isinstance(result[1], int)
            and not isinstance(result[1], bool)
            and not isinstance(result[0], tuple)
        ):
            resp = App._to_response(result[0])
            resp.status = result[1]
            return resp
        raise TypeError(
            f"Handler returned unsupported type {type(result).__name__}"
        )

    @staticmethod
    def _error(status: int, payload: dict) -> Response:
        """Строит JSON-ответ об ошибке с запасным вариантом."""
        try:
            return Response.json(payload, status=status)
        except Exception:
            return Response(
                b'{"error": "Internal Server Error"}',
                status,
                {"Content-Type": "application/json"},
            )

    def enable_agent(
        self,
        llm_url: str = "http://localhost:11434/api/chat",
        model: str = "qwen2.5:7b",
        endpoint: str = "/agent",
        max_steps: int = 5,
        api_format: str = "ollama",
        llm_caller: Callable | None = None,
        *,
        api_key: str | None = None,
        timeout: float = 120.0,
        temperature: float = 0.0,
        deadline_s: float | None = 180.0,
    ) -> None:
        """Включает встроенного LLM-агента и регистрирует его endpoint'ы."""
        if self.agent is not None:
            raise RuntimeError("Agent is already enabled")

        endpoint = normalize_path(endpoint)
        dispatcher = AgentDispatcher(
            self,
            llm_url=llm_url,
            model=model,
            max_steps=max_steps,
            api_format=api_format,
            llm_caller=llm_caller,
            endpoint=endpoint,
            api_key=api_key,
            timeout=timeout,
            temperature=temperature,
            deadline_s=deadline_s,
        )

        def agent_endpoint(request: Request) -> Response:
            """Built-in LLM agent. Body: {"prompt": "..."}"""
            return dispatcher.handle_request(request)

        def agent_routes(request: Request) -> dict:
            return {"routes": dispatcher.build_catalog()}

        self.router.add(
            "POST", endpoint, agent_endpoint, allow_agent=False
        )
        routes_path = "/routes" if endpoint == "/" else endpoint + "/routes"
        self.router.add(
            "GET", routes_path, agent_routes, allow_agent=False
        )
        self.agent = dispatcher

    def run(self, host: str = "127.0.0.1", port: int = 8000) -> None:
        """Запускает HTTP-сервер (ленивый импорт server)."""
        from .server import run as _run

        _run(self, host, port)
