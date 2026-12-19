from __future__ import annotations

import inspect
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any, Callable

_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::([A-Za-z_]+))?\}")

_CONVERTERS: dict[str, tuple[str, type]] = {
    "int": (r"[0-9]+", int),
    "str": (r"[^/]+", str),
}


def normalize_path(path: str) -> str:
    """Нормализует путь: убирает хвостовые слэши, кроме корня."""
    if not path:
        return "/"
    return path.rstrip("/") or "/"


class NotFound(Exception):
    """Ни один маршрут не подходит под путь."""

    def __init__(self, path: str) -> None:
        super().__init__(f"No route matches path {path!r}")
        self.path = path


class MethodNotAllowed(Exception):
    """Путь существует, но не для указанного HTTP-метода."""

    def __init__(self, method: str, path: str, allowed: list[str]) -> None:
        super().__init__(
            f"Method {method} not allowed for {path!r}; "
            f"allowed: {', '.join(sorted(set(allowed)))}"
        )
        self.method = method
        self.path = path
        self.allowed = sorted(set(allowed))


def compile_path(template: str) -> tuple[re.Pattern[str], dict[str, type]]:
    """Компилирует шаблон пути в regex и словарь конвертеров параметров."""
    if not isinstance(template, str) or not template.startswith("/"):
        raise ValueError(f"Route path must be a string starting with '/': {template!r}")

    template = normalize_path(template)
    parts: list[str] = []
    converters: dict[str, type] = {}
    pos = 0

    for m in _PARAM_RE.finditer(template):
        literal = template[pos:m.start()]
        if "{" in literal or "}" in literal:
            raise ValueError(f"Malformed placeholder in route path {template!r}")
        parts.append(re.escape(literal))

        name = m.group(1)
        conv = m.group(2) or "str"

        if conv not in _CONVERTERS:
            raise ValueError(f"Unknown converter {conv!r} in route {template!r}")
        if name in converters:
            raise ValueError(f"Duplicate path parameter {name!r} in route {template!r}")
        if name == "request":
            raise ValueError("Path parameter cannot be named 'request'")

        pattern, pytype = _CONVERTERS[conv]
        parts.append(f"(?P<{name}>{pattern})")
        converters[name] = pytype
        pos = m.end()

    tail = template[pos:]
    if "{" in tail or "}" in tail:
        raise ValueError(f"Malformed placeholder in route path {template!r}")
    parts.append(re.escape(tail))

    regex = re.compile("^" + "".join(parts) + "$")
    return regex, converters


@dataclass
class Route:
    """Зарегистрированный маршрут."""

    method: str
    path_template: str
    regex: re.Pattern[str]
    converters: dict[str, type]
    handler: Callable[..., Any]
    allow_agent: bool = True
    description: str = ""
    body_schema: dict | None = None

    def match(self, path: str) -> dict[str, Any] | None:
        """Проверяет путь (уже нормализованный) и возвращает параметры."""
        m = self.regex.match(path)
        if m is None:
            return None

        params: dict[str, Any] = {}
        for name, conv in self.converters.items():
            raw = urllib.parse.unquote(m.group(name))
            try:
                value = conv(raw)
            except ValueError:
                return None
            params[name] = value
        return params

    @property
    def display_path(self) -> str:
        """Путь без конвертеров: /api/tasks/{id:int} -> /api/tasks/{id}."""
        return _PARAM_RE.sub(lambda m: "{" + m.group(1) + "}", self.path_template)

    def to_agent_dict(self) -> dict[str, Any]:
        """Описание маршрута для каталога LLM-агента."""
        return {
            "method": self.method,
            "path": self.display_path,
            "path_params": {
                name: conv.__name__ for name, conv in self.converters.items()
            },
            "description": self.description,
            "body_schema": self.body_schema,
        }


class Router:
    """Таблица маршрутов.

    Приоритет определяется порядком регистрации: первый подходящий маршрут
    выигрывает. Поэтому статические маршруты следует регистрировать раньше
    динамических (иначе, например, /api/tasks/new будет затенён /api/tasks/{id}).
    """

    def __init__(self) -> None:
        self._routes: list[Route] = []

    @property
    def routes(self) -> list[Route]:
        """Копия списка маршрутов."""
        return list(self._routes)

    def add(
        self,
        method: str,
        path: str,
        handler: Callable[..., Any],
        allow_agent: bool = True,
        description: str | None = None,
        body_schema: dict | None = None,
    ) -> Route:
        """Регистрирует маршрут и возвращает созданный Route."""
        if not isinstance(method, str):
            raise ValueError(f"HTTP method must be a string: {method!r}")
        method = method.strip().upper()
        if not method or not method.isalpha():
            raise ValueError(f"Invalid HTTP method: {method!r}")

        if not callable(handler):
            raise TypeError("Route handler must be callable")

        regex, converters = compile_path(path)
        template = normalize_path(path)

        if description is None:
            desc = inspect.getdoc(handler) or ""
        else:
            desc = str(description).strip()

        if body_schema is not None and not isinstance(body_schema, dict):
            raise TypeError("body_schema must be a dict or None")

        if any(
            r.method == method and r.path_template == template
            for r in self._routes
        ):
            raise ValueError(f"Route {method} {template} is already registered")

        route = Route(
            method=method,
            path_template=template,
            regex=regex,
            converters=converters,
            handler=handler,
            allow_agent=bool(allow_agent),
            description=desc,
            body_schema=body_schema,
        )
        self._routes.append(route)
        return route

    def resolve_route(
        self, method: str, path: str
    ) -> tuple[Route, dict[str, Any]]:
        """Находит маршрут и параметры или бросает NotFound/MethodNotAllowed."""
        method = method.upper()
        path = normalize_path(path)
        allowed: list[str] = []

        for route in self._routes:
            params = route.match(path)
            if params is None:
                continue
            if route.method == method:
                return route, params
            allowed.append(route.method)

        if allowed:
            raise MethodNotAllowed(method, path, allowed)
        raise NotFound(path)

    def resolve(
        self, method: str, path: str
    ) -> tuple[Callable[..., Any], dict[str, Any]]:
        """Возвращает обработчик и параметры для запроса."""
        route, params = self.resolve_route(method, path)
        return route.handler, params

    def get_agent_routes(self) -> list[dict[str, Any]]:
        """Каталог маршрутов, доступных LLM-агенту."""
        return [r.to_agent_dict() for r in self._routes if r.allow_agent]
