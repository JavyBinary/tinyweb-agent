# plan.md — tinyweb: роутинг, App и встроенный LLM-агент (Человек 2)

> Это ТЗ для кодинг-агента. Выполняй **сверху вниз**. Все архитектурные решения уже приняты — не придумывай альтернатив.
> Если какая-то мелочь не описана — выбирай самый простой вариант, **не меняющий** описанные здесь контракты.
> Язык кода/идентификаторов/сообщений для LLM — английский. Комментарии и docstring — можно по-русски.

---

## 0. TL;DR

- Создать ровно 6 файлов: `tinyweb/routing.py`, `tinyweb/app.py`, `tinyweb/agent.py`, `tests/_http_stub.py`, `tests/test_router_agent.py`, `tests/test_agent_live.py`.
- Только стандартная библиотека Python 3.10+ (локально стоит 3.14 — но код обязан работать на 3.10).
- Главная проверка: `python3 -m unittest discover -s tests -v` → `OK`, без сети, без Ollama, без чужих файлов.

---

## 1. Цель и границы ответственности

### 1.1 Что я создаю

| Файл | Назначение |
|---|---|
| `tinyweb/routing.py` | `NotFound`, `MethodNotAllowed`, `normalize_path`, `compile_path`, `Route`, `Router` |
| `tinyweb/app.py` | `App`: декораторы маршрутов, `handle`, `enable_agent`, `run` |
| `tinyweb/agent.py` | `AgentDispatcher` + протокол общения с локальной LLM (Ollama / OpenAI-совместимый) |
| `tests/_http_stub.py` | Заглушка `Request`/`Response` (ТОЛЬКО для тестов) + `ensure_tinyweb_http()` |
| `tests/test_router_agent.py` | Автономные юнит-тесты (`unittest`) |
| `tests/test_agent_live.py` | Ручной скрипт проверки с реально запущенной Ollama/LM Studio |

### 1.2 Что НЕ трогать и НЕ создавать (иначе git-конфликт)

- `tinyweb/__init__.py` — Человек 1. **В моей ветке его НЕТ.** Пакет `tinyweb` работает как namespace-пакет (PEP 420): `import tinyweb.routing` работает и без `__init__.py`.
- `tinyweb/http.py`, `tinyweb/server.py` — Человек 1.
- `tinyweb/orm.py` — Человек 3.
- `examples/*` — Человек 4.
- `README.md` — не трогать.

### 1.3 Жёсткие правила кода

1. Никаких pip-пакетов. Разрешённые импорты: `re`, `inspect`, `json`, `traceback`, `dataclasses`, `typing`, `urllib.parse`, `urllib.request`, `urllib.error`, `http.client`, `copy`; в тестах дополнительно `unittest`, `unittest.mock`, `io`, `contextlib`, `socket`, `os`, `sys`, `argparse`.
2. В каждом модуле пакета первой строкой кода: `from __future__ import annotations`.
3. Совместимость с 3.10: НЕ использовать `typing.Self`, `except*`, `type X = ...`, generic-синтаксис `def f[T]()`, `tomllib`.
4. Внутри пакета — **только относительные импорты** (`from .routing import Router`). Никогда `from tinyweb import ...` (это запускает `__init__.py` Человека 1 → риск циклического импорта).
5. `from .http import Request, Response` — на верхнем уровне `app.py` и `agent.py`. `server` импортируется **лениво** только внутри `App.run`.
6. `agent.py` НЕ импортирует `app.py` (для type hints — только под `if TYPE_CHECKING:`).
7. `routing.py` НЕ импортирует `http.py` вообще (он чистый, работает с `method: str` и `path: str`).
8. Граф импортов: `app.py → routing.py, agent.py, http.py`; `agent.py → routing.py, http.py`; `routing.py → (только stdlib)`.

---

## 2. Файловая структура моей ветки (`router-agent`)

```
tinyweb-agent/
├── README.md                  (не трогать)
├── plan.md                    (этот файл)
├── tinyweb/
│   ├── routing.py             ← создаю
│   ├── app.py                 ← создаю
│   └── agent.py               ← создаю
│   (НЕТ __init__.py, http.py, server.py, orm.py — их приносят коллеги)
└── tests/
    ├── _http_stub.py          ← создаю (не матчится паттерном test*.py — это правильно)
    ├── test_router_agent.py   ← создаю
    └── test_agent_live.py     ← создаю (на импорте ничего не делает, всё в main())
```
`tests/__init__.py` НЕ создавать.

---

## 3. Внешние контракты (используются 1-в-1)

### 3.1 `tinyweb/http.py` (Человек 1)
```python
Request(method: str, path: str, query: dict[str, str], headers: dict[str, str], body: bytes)
#   .method (UPPER), .path (без query), .query, .headers, .body (bytes),
#   .path_params (dict, изначально {}), @property .json -> распарсенный JSON или None
Response(body: str | bytes = b"", status: int = 200, headers: dict[str, str] | None = None)
#   .body (bytes), .status (int), .headers (dict)
#   Response.json(data, status=200), Response.html(text, status=200), Response.text(text, status=200)
```

**Что именно мой код трогает (и больше ничего):**
- Создание `Request` — **ТОЛЬКО позиционно, 5 аргументов**: `Request(method, path, query, headers, body)` (устойчиво к именам параметров).
- `request.method`, `request.path`, `request.json` (обёрнуто в `try`), присваивание `request.path_params = params`.
- `Response.json(data, status=...)`, `Response.text(text, status=...)`, `Response(body_bytes, status, headers)`.
- `resp.status`, `resp.body`, `resp.headers["Allow"] = ...` (headers — изменяемый dict).

### 3.2 `tinyweb/server.py` (Человек 1)
`run(app, host: str = "127.0.0.1", port: int = 8000) -> None` — для каждого запроса вызывает `app.handle(request) -> Response`.

### 3.3 Обработчики пользователя (Человек 4) — обязаны работать без изменений
```python
app = App()
@app.get("/api/tasks")
@app.get("/api/tasks/{id:int}")
@app.post("/api/tasks")
@app.put("/api/tasks/{id:int}")
@app.delete("/api/tasks/{id:int}")
app.run(port=8000)
# def handler(request: Request, **path_params) -> Response | dict | list | str
```

---

## 4. `tinyweb/routing.py`

### 4.1 Импорты
`re`, `inspect`, `urllib.parse`, `from dataclasses import dataclass`, `from typing import Any, Callable`.

### 4.2 Константы модуля
```python
_PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::([A-Za-z_]+))?\}")
_CONVERTERS: dict[str, tuple[str, type]] = {
    "int": (r"[0-9]+", int),   # НЕ \d — \d матчит юникод-цифры
    "str": (r"[^/]+", str),
}
```

### 4.3 `normalize_path(path: str) -> str`
- `if not path: return "/"`; иначе `return path.rstrip("/") or "/"`.
- Query не трогает (на вход приходит путь без query).

| вход | выход |
|---|---|
| `""` | `/` |
| `/` | `/` |
| `///` | `/` |
| `/api/tasks/` | `/api/tasks` |
| `/api/tasks` | `/api/tasks` |
| `/api//tasks` | `/api//tasks` (двойные слэши внутри НЕ схлопываем → 404, это ок) |

### 4.4 Исключения (наследуются напрямую от `Exception`)
```python
class NotFound(Exception):
    def __init__(self, path: str) -> None:
        super().__init__(f"No route matches path {path!r}")
        self.path = path

class MethodNotAllowed(Exception):
    def __init__(self, method: str, path: str, allowed: list[str]) -> None:
        super().__init__(f"Method {method} not allowed for {path!r}; allowed: {', '.join(sorted(set(allowed)))}")
        self.method = method
        self.path = path
        self.allowed = sorted(set(allowed))
```

### 4.5 `compile_path(template: str) -> tuple[re.Pattern[str], dict[str, type]]`
Алгоритм:
1. `if not isinstance(template, str) or not template.startswith("/")` → `ValueError("Route path must be a string starting with '/': ...")`.
2. `template = normalize_path(template)`.
3. Идём по `_PARAM_RE.finditer(template)`. Для литерального куска между совпадениями: если в нём есть `{` или `}` → `ValueError("Malformed placeholder in route path ...")` (ловит `/a/{id`, `/a/{1x}`, `/a/{}`); иначе добавляем `re.escape(кусок)`.
4. Для каждого плейсхолдера `name`, `conv = m.group(2) or "str"`:
   - `conv not in _CONVERTERS` → `ValueError(f"Unknown converter {conv!r} in route {template!r}")` (например `{id:float}`);
   - `name` уже встречался → `ValueError("Duplicate path parameter ...")`;
   - `name == "request"` → `ValueError("Path parameter cannot be named 'request'")` (конфликт с первым аргументом обработчика);
   - добавить `f"(?P<{name}>{pattern})"`, `converters[name] = pytype`.
5. Хвостовой литерал — тоже проверка из п.3 + `re.escape`.
6. `regex = re.compile("^" + "".join(parts) + "$")`; вернуть `(regex, converters)`.

| шаблон | regex | converters |
|---|---|---|
| `/api/tasks/` | `^/api/tasks$` | `{}` |
| `/api/tasks/{id:int}` | `^/api/tasks/(?P<id>[0-9]+)$` | `{"id": int}` |
| `/hello/{name}` | `^/hello/(?P<name>[^/]+)$` | `{"name": str}` |
| `/` | `^/$` | `{}` |

### 4.6 `Route` (dataclass)
```python
@dataclass
class Route:
    method: str                    # UPPER
    path_template: str             # нормализованный шаблон, как зарегистрирован: "/api/tasks/{id:int}"
    regex: re.Pattern[str]
    converters: dict[str, type]    # имя -> int | str
    handler: Callable[..., Any]
    allow_agent: bool = True
    description: str = ""
    body_schema: dict | None = None

    def match(self, path: str) -> dict[str, Any] | None: ...
    @property
    def display_path(self) -> str: ...
    def to_agent_dict(self) -> dict[str, Any]: ...
```
- `match(path)` — `path` уже нормализован вызывающим. `m = self.regex.match(path)`; `None` → `None`. Для каждого `name, conv` в `converters`: `raw = urllib.parse.unquote(m.group(name))`; `try: value = conv(raw) except ValueError: return None`. Вернуть dict значений (для `int` — именно `int`).
- `display_path` — `_PARAM_RE.sub(lambda m: "{" + m.group(1) + "}", self.path_template)` → `"/api/tasks/{id}"`.
- `to_agent_dict()` возвращает РОВНО:
```json
{"method": "GET", "path": "/api/tasks/{id}", "path_params": {"id": "int"}, "description": "Get one task by id.", "body_schema": null}
```
  (`path_params`: `{name: conv.__name__}`).

### 4.7 `Router`
```python
class Router:
    def __init__(self) -> None: self._routes: list[Route] = []
    @property
    def routes(self) -> list[Route]: return list(self._routes)      # копия
    def add(self, method: str, path: str, handler: Callable[..., Any], allow_agent: bool = True,
            description: str | None = None, body_schema: dict | None = None) -> Route: ...
    def resolve_route(self, method: str, path: str) -> tuple[Route, dict[str, Any]]: ...
    def resolve(self, method: str, path: str) -> tuple[Callable[..., Any], dict[str, Any]]: ...
    def get_agent_routes(self) -> list[dict[str, Any]]: ...
```

**`add`** (по порядку):
1. `method` должен быть `str`; `method = method.strip().upper()`; пустой или `not method.isalpha()` → `ValueError`.
2. `not callable(handler)` → `TypeError`.
3. `regex, converters = compile_path(path)`; `template = normalize_path(path)`.
4. `description is None` → `inspect.getdoc(handler) or ""`; иначе `str(description).strip()` (явная пустая строка `""` остаётся `""`, НЕ подменяется docstring'ом).
5. `body_schema` не `None` и не `dict` → `TypeError`.
6. Если уже есть маршрут с тем же `(method, template)` → `ValueError(f"Route {method} {template} is already registered")`.
7. Создать `Route(..., allow_agent=bool(allow_agent))`, добавить в конец списка, вернуть его.

**`resolve_route`** (порядок регистрации = приоритет, первый подходящий выигрывает):
```
method = method.upper(); path = normalize_path(path); allowed = []
for route in self._routes:
    params = route.match(path)
    if params is None: continue
    if route.method == method: return route, params
    allowed.append(route.method)          # НЕ бросаем сразу — другой маршрут ниже может подойти по методу
if allowed: raise MethodNotAllowed(method, path, allowed)
raise NotFound(path)
```
**`resolve`** — `route, params = self.resolve_route(method, path); return route.handler, params` (строго по контракту).
**`get_agent_routes`** — `[r.to_agent_dict() for r in self._routes if r.allow_agent]`.

### 4.8 Краевые случаи routing (все покрыты тестами)
- `/api/tasks` и `/api/tasks/` резолвятся одинаково (и шаблон со слэшем на конце тоже).
- `/api/tasks/abc` при `{id:int}` → `NotFound`; `/api/tasks/-1` → `NotFound`.
- `/hello/%D0%9C%D0%B8%D1%80` при `{name}` → `name == "Мир"`.
- Путь совпал, метод нет → `MethodNotAllowed` с `.allowed` (отсортированный, без дублей).
- Статический маршрут, зарегистрированный ПОСЛЕ `{name}`-маршрута с тем же префиксом, будет затенён — это задокументированное поведение (в docstring `Router`: «регистрируйте статические маршруты раньше динамических»).

---

## 5. `tinyweb/app.py`

### 5.1 Импорты
`json`, `traceback`, `from typing import Any, Callable`, `from .http import Request, Response`, `from .routing import Router, NotFound, MethodNotAllowed, normalize_path`, `from .agent import AgentDispatcher`.

### 5.2 `class App`
```python
def __init__(self) -> None:
    self.router: Router = Router()
    self.agent: AgentDispatcher | None = None
```

### 5.3 `route`
```python
def route(self, path: str, methods: list[str] | None = None, *, allow_agent: bool = True,
          description: str | None = None, body_schema: dict | None = None) -> Callable[[Callable], Callable]:
```
- `methods is None` → `["GET"]`; `isinstance(methods, str)` → `[methods]` (защита от `methods="POST"`); иначе `list(methods)` — **копия**, чужой список не мутируем.
- Uppercase + дедупликация с сохранением порядка (`["GET", "get"]` → `["GET"]`). Пустой список → `ValueError`.
- Внутренний `decorator(func)`: для каждого метода `self.router.add(m, path, func, allow_agent=allow_agent, description=description, body_schema=body_schema)`; **`return func`** (та же функция, без обёрток). Ошибки шаблона всплывают в момент декорирования (при импорте модуля пользователя) — это желаемо.

### 5.4 Обёртки (все параметры кроме `path` — keyword-only с дефолтами)
```python
def get(self, path: str, *, allow_agent: bool = True, description: str | None = None, body_schema: dict | None = None)
def post(...)   # то же
def put(...)
def delete(...)
def patch(...)
# каждая: return self.route(path, ["GET"], allow_agent=allow_agent, description=description, body_schema=body_schema)
# (для post/put/delete/patch — соответствующий метод вместо "GET")
```

### 5.5 `handle(self, request: Request) -> Response` — НИКОГДА не бросает исключение
```
try:
    try:
        route, params = self.router.resolve_route(request.method, request.path)
    except NotFound as e:
        return self._error(404, {"error": "Not Found", "path": e.path})
    except MethodNotAllowed as e:
        resp = self._error(405, {"error": "Method Not Allowed", "method": e.method, "path": e.path, "allowed": e.allowed})
        resp.headers["Allow"] = ", ".join(e.allowed)
        return resp
    request.path_params = params
    result = route.handler(request, **params)
    return self._to_response(result)          # конвертация ВНУТРИ try: ошибка json.dumps → тоже 500
except Exception as exc:                      # НЕ BaseException: KeyboardInterrupt не глотаем
    traceback.print_exc()
    return self._error(500, {"error": "Internal Server Error", "detail": f"{type(exc).__name__}: {exc}"})
```

### 5.6 `_to_response(result) -> Response` (staticmethod), порядок проверок важен
1. `isinstance(result, Response)` → как есть.
2. `dict | list` → `Response.json(result)`.
3. `str` → `Response.text(result)`.
4. `None` → `Response(b"", status=204)`.
5. `bytes | bytearray` → `Response(bytes(result))`.
6. `tuple` длины 2, где `result[1]` — `int` и не `bool`, а `result[0]` не `tuple` → `resp = _to_response(result[0]); resp.status = result[1]; return resp` (Flask-стиль `return {"error": "..."}, 400` — расширение, контракт не ломает).
7. Иначе → `TypeError(f"Handler returned unsupported type {type(result).__name__}")` (→ 500 в `handle`).

### 5.7 `_error(status: int, payload: dict) -> Response` (staticmethod)
`try: return Response.json(payload, status=status)`; `except Exception:` → `Response(b'{"error": "Internal Server Error"}', status, {"Content-Type": "application/json"})`.

### 5.8 `enable_agent`
```python
def enable_agent(self, llm_url: str = "http://localhost:11434/api/chat", model: str = "qwen2.5:7b",
                 endpoint: str = "/agent", max_steps: int = 5, api_format: str = "ollama",
                 llm_caller: Callable | None = None, *, api_key: str | None = None,
                 timeout: float = 120.0, temperature: float = 0.0) -> None:
```
1. `self.agent is not None` → `RuntimeError("Agent is already enabled")`.
2. `endpoint = normalize_path(endpoint)`.
3. `dispatcher = AgentDispatcher(self, llm_url=..., model=..., max_steps=..., api_format=..., llm_caller=..., endpoint=endpoint, api_key=..., timeout=..., temperature=...)` — валидация параметров внутри конструктора; если она упала, ничего не зарегистрировано.
4. Локальные функции:
   - `agent_endpoint(request)` (docstring: `Built-in LLM agent. Body: {"prompt": "..."}`) → `return dispatcher.handle_request(request)`;
   - `agent_routes(request)` → `return {"routes": dispatcher.build_catalog()}`.
5. `self.router.add("POST", endpoint, agent_endpoint, allow_agent=False)` — **allow_agent=False обязательно** (агент не вызовет сам себя).
6. `routes_path = "/routes" if endpoint == "/" else endpoint + "/routes"`; `self.router.add("GET", routes_path, agent_routes, allow_agent=False)` (каталог для HTML-UI Человека 4).
7. `self.agent = dispatcher` (присваивать последним).
- Можно вызывать до или после регистрации маршрутов: каталог строится заново на каждый запрос.
- `llm_url` используется **как есть** (полный URL). Для OpenAI-формата пользователь передаёт, напр., `http://localhost:1234/v1/chat/completions`.

### 5.9 `run`
```python
def run(self, host: str = "127.0.0.1", port: int = 8000) -> None:
    from .server import run as _run    # лениво!
    _run(self, host, port)
```

---

## 6. `tinyweb/agent.py`

### 6.1 Импорты
`json`, `re`, `http.client`, `urllib.request`, `urllib.error`, `urllib.parse`, `from typing import TYPE_CHECKING, Any, Callable`, `from .http import Request, Response`, `from .routing import NotFound, MethodNotAllowed, normalize_path`; `if TYPE_CHECKING: from .app import App`.

> ВАЖНО: вызывать `urllib.request.urlopen(...)` через атрибут модуля (НЕ `from urllib.request import urlopen`), иначе тесты не смогут его замокать.

### 6.2 Константы
```python
ALLOWED_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
API_FORMATS = ("ollama", "openai")
MAX_PARSE_RETRIES = 2          # => максимум 3 обращения к LLM за одно решение
MAX_RESULT_CHARS = 4000        # обрезка результата шага при отправке в LLM
BLOCKED = "blocked_by_policy"
SYSTEM_PROMPT_TEMPLATE = "..."  # раздел 7.1 дословно
RESULT_TEMPLATE / BLOCKED_TEMPLATE / LIMIT_TEMPLATE / CORRECTION_TEMPLATE  # раздел 7.3 дословно
ACTION_SCHEMA = {...}          # раздел 7.2 (документация, руками валидируем в validate_action)
```
> Подстановка в шаблоны — ТОЛЬКО через `.replace("<<NAME>>", value)`. **Не использовать `str.format` / f-строки** — в шаблонах фигурные скобки JSON.

### 6.3 Исключения
```python
class AgentError(Exception):
    def __init__(self, message: str, *, steps: list | None = None) -> None:
        super().__init__(message); self.steps = list(steps or [])
class LLMUnavailable(AgentError): ...    # транспорт/сервер LLM недоступен или ответил мусором → HTTP 503
class LLMResponseError(AgentError): ...  # ответ модели непригоден после всех ретраев → HTTP 502
```

### 6.4 Чистые функции уровня модуля (тестируются отдельно)

**`extract_json_object(text: str) -> dict`**
1. Не `str` → `LLMResponseError("LLM output must be a string")`.
2. `s = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()` (reasoning-модели типа qwen3/deepseek-r1).
3. `m = re.search(r"```(?:json|JSON)?\s*(.*?)```", s, re.DOTALL)`; если нашли → `s = m.group(1).strip()`.
4. `try: obj = json.loads(s)`; при ошибке: `i = s.find("{")`, `j = s.rfind("}")`; если `i != -1 and j > i` → `json.loads(s[i:j+1])` (во втором `try`); иначе/при повторной ошибке → `LLMResponseError(f"Invalid JSON: {err}")`.
5. `not isinstance(obj, dict)` → `LLMResponseError("Top-level JSON value must be an object")`.

**`split_path_and_query(path: str) -> tuple[str, dict[str, str]]`**
`parts = urllib.parse.urlsplit(path)`; `return parts.path or "/", dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))`.

**`_query_value(v) -> str`**: `bool` → `"true"/"false"` (проверять ДО int); `None` → `""`; `str` → как есть; `dict|list` → `json.dumps(v, ensure_ascii=False)`; иначе `str(v)`.

**`validate_action(obj: dict) -> dict`** — возвращает НОРМАЛИЗОВАННОЕ действие ровно одного из двух видов:
```python
{"action": "call_route", "method": "GET", "path": "/api/tasks", "query": {"done": "false"}, "body": None, "reason": "..."}
{"action": "final_answer", "answer": "..."}
```
Правила (все ошибки — `LLMResponseError` с английским текстом, он уходит модели):
- `action = str(obj.get("action") or "").strip().lower()`. Толерантность: нет `action`, но есть `answer` → `final_answer`; нет `action`, но есть `method` и `path` → `call_route`.
- `final_answer`: `answer = obj.get("answer")`; `None` → ошибка `"final_answer requires a non-empty 'answer'"`; не `str` → `json.dumps(answer, ensure_ascii=False)`.
- `call_route`:
  - `method` — `str`, `.strip().upper()` ∈ `ALLOWED_METHODS`, иначе `"Unsupported or missing 'method'"`.
  - `path` — `str`, `.strip()`, начинается с `/`, иначе `"'path' must be a string starting with '/'"`.
  - `path_only, path_query = split_path_and_query(path)`; если в `path_only` есть `{` или `}` → `"Path contains an unresolved placeholder; substitute a real value, e.g. /api/tasks/1"`.
  - `query = obj.get("query")`: `None` → `{}`; не `dict` → `"'query' must be an object"`. Итог: `merged = {**path_query, **{str(k): _query_value(v) for k, v in query.items()}}` (явный `query` важнее).
  - `body = obj.get("body")` — любой JSON или `None`, как есть.
  - `reason = str(obj.get("reason") or "")`.
  - В нормализованном действии `path` = `path_only` (без query-строки), `query` = `merged`.
- Неизвестное `action` → `"Unknown action; use 'call_route' or 'final_answer'"`.

**`parse_llm_output(raw: str | dict) -> dict`**: `dict` → `validate_action(raw)`; иначе `validate_action(extract_json_object(raw))`.

**`decode_response_body(resp: Response) -> Any`**: `raw = resp.body`; если `bytes` → `raw.decode("utf-8", errors="replace")`; пустая строка → `None`; `try json.loads` иначе вернуть текст.

**`truncate_for_llm(obj: Any, limit: int = MAX_RESULT_CHARS) -> str`**: `s = json.dumps(obj, ensure_ascii=False, default=str)`; если `len(s) > limit` → `s[:limit] + f"... [truncated, {len(s)} chars total]"`.

### 6.5 `class AgentDispatcher`

```python
def __init__(self, app: "App", llm_url: str = "http://localhost:11434/api/chat", model: str = "qwen2.5:7b",
             max_steps: int = 5, api_format: str = "ollama", llm_caller: Callable | None = None,
             endpoint: str = "/agent", api_key: str | None = None, timeout: float = 120.0,
             temperature: float = 0.0) -> None:
```
Валидация: `api_format.lower()` ∈ `API_FORMATS` иначе `ValueError`; `max_steps` — `int` (не `bool`) и `>= 1` иначе `ValueError`; `llm_caller` — `None` или `callable` иначе `TypeError`. Сохранить всё (`self.app`, `self.llm_url`, `self.model`, `self.max_steps`, `self.api_format`, `self.llm_caller`, `self.api_key`, `self.timeout`, `self.temperature`); `self.endpoint = normalize_path(endpoint)`. Состояние между запросами НЕ хранить (сервер многопоточный — `messages`/`steps` только локальные переменные `run`).

**Контракт `llm_caller`**: `llm_caller(messages: list[dict[str, str]]) -> str | dict` — получает **копию** списка сообщений (`[dict(m) for m in messages]`), возвращает сырой текст ответа модели (или уже распарсенный dict). Может бросить `ConnectionError`/`TimeoutError`/`OSError` → это `LLMUnavailable`.

Методы:

1. **`build_catalog() -> list[dict]`** — `self.app.router.get_agent_routes()` минус элементы, у которых `normalize_path(r["path"]) == self.endpoint` (двойная защита). Строится на каждый `run`.

2. **`build_system_prompt(catalog) -> str`** — `SYSTEM_PROMPT_TEMPLATE.replace("<<CATALOG>>", json.dumps(catalog, ensure_ascii=False, indent=2)).replace("<<MAX_STEPS>>", str(self.max_steps))`.

3. **`call_llm(messages) -> str | dict`**
```
try:
    if self.llm_caller is not None: return self.llm_caller([dict(m) for m in messages])
    if self.api_format == "ollama": return self._call_ollama(messages)
    return self._call_openai(messages)
except AgentError: raise
except (OSError, http.client.HTTPException) as e:      # ConnectionError, TimeoutError, URLError ⊂ OSError
    raise LLMUnavailable(f"Cannot reach LLM at {self.llm_url}: {e}") from e
```

4. **`_post_json(payload: dict) -> dict`**
```
data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
headers = {"Content-Type": "application/json", "Accept": "application/json"}
if self.api_key: headers["Authorization"] = f"Bearer {self.api_key}"
req = urllib.request.Request(self.llm_url, data=data, headers=headers, method="POST")
try:
    with urllib.request.urlopen(req, timeout=self.timeout) as resp: raw = resp.read()
except urllib.error.HTTPError as e:                     # ДОЛЖЕН идти ПЕРВЫМ (подкласс URLError)
    detail = (тело e.read()[:500] decode utf-8 replace, в try/except -> "")
    raise LLMUnavailable(f"LLM server returned HTTP {e.code}: {detail}") from e
except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
    raise LLMUnavailable(f"Cannot reach LLM at {self.llm_url}: {getattr(e, 'reason', e)}") from e
try: return json.loads(raw.decode("utf-8"))
except ValueError as e: raise LLMUnavailable("LLM server returned a non-JSON response") from e
```

5. **`_call_ollama(messages) -> str`** — payload:
```json
{"model": "<model>", "messages": [...], "stream": false, "format": "json", "options": {"temperature": 0.0}}
```
Ответ: `data["message"]["content"]`; `KeyError/TypeError/IndexError` → `LLMUnavailable("Unexpected Ollama response shape: ...")`.

6. **`_call_openai(messages) -> str`** — payload:
```json
{"model": "<model>", "messages": [...], "temperature": 0.0, "stream": false}
```
**НЕ отправлять `response_format`** (LM Studio отвечает 400 на `{"type": "json_object"}`; JSON обеспечиваем промптом + парсером). Ответ: `data["choices"][0]["message"]["content"] or ""`; ошибки формы → `LLMUnavailable("Unexpected OpenAI-compatible response shape: ...")`.

7. **`ask_llm(messages) -> dict`** (мутирует `messages`)
```
last_error = None
for attempt in range(MAX_PARSE_RETRIES + 1):
    raw = self.call_llm(messages)                       # LLMUnavailable пробрасывается сразу
    try:
        action = parse_llm_output(raw)
    except LLMResponseError as e:
        last_error = e
        raw_text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False, default=str)
        messages.append({"role": "assistant", "content": raw_text[:2000]})
        messages.append({"role": "user", "content": CORRECTION_TEMPLATE.replace("<<ERROR>>", str(e))})
        continue
    messages.append({"role": "assistant", "content": json.dumps(action, ensure_ascii=False)})
    return action
raise LLMResponseError(f"LLM returned invalid output {MAX_PARSE_RETRIES + 1} times in a row: {last_error}")
```
Ретраи НЕ расходуют шаги (`max_steps`).

8. **`is_blocked(method: str, path: str) -> bool`** — проверка политики ДО выполнения:
```
npath = normalize_path(path)
if npath == self.endpoint: return True                  # жёсткая защита от рекурсии
try: route, _ = self.app.router.resolve_route(method, npath)
except (NotFound, MethodNotAllowed): return False      # пусть app.handle вернёт честные 404/405
return not route.allow_agent
```

9. **`execute_call(action) -> tuple[int, Any]`** — исполнение ВНУТРИ фреймворка:
```
body = action["body"]
raw_body = b"" if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
req = Request(action["method"], action["path"], dict(action["query"]),
              {"Content-Type": "application/json", "X-Tinyweb-Agent": "1"}, raw_body)   # ПОЗИЦИОННО
resp = self.app.handle(req)                              # handle никогда не бросает
return resp.status, decode_response_body(resp)
```

10. **`run(prompt: str) -> dict`**
```
catalog = self.build_catalog()
messages = [{"role": "system", "content": self.build_system_prompt(catalog)},
            {"role": "user", "content": prompt}]
steps = []
try:
    for step_no in range(1, self.max_steps + 1):
        action = self.ask_llm(messages)
        if action["action"] == "final_answer":
            return {"answer": action["answer"], "steps": steps, "stopped_reason": "final_answer"}
        record = {"step": step_no, "method": action["method"], "path": action["path"],
                  "query": action["query"], "body": action["body"], "reason": action["reason"]}
        if self.is_blocked(action["method"], action["path"]):
            record["status"] = BLOCKED
            record["result"] = {"error": "Route is not available to the agent (allow_agent=False)"}
            feedback = BLOCKED_TEMPLATE (подставить <<N>>, <<METHOD>>, <<PATH>>)
        else:
            status, result = self.execute_call(action)
            record["status"] = status; record["result"] = result
            feedback = RESULT_TEMPLATE (подставить <<N>>, <<METHOD>>, <<PATH>>, <<STATUS>>, <<RESULT>>=truncate_for_llm(result))
        steps.append(record)
        messages.append({"role": "user", "content": feedback})
    # лимит исчерпан: одна финализирующая попытка
    messages.append({"role": "user", "content": LIMIT_TEMPLATE.replace("<<MAX_STEPS>>", str(self.max_steps))})
    answer = None
    try:
        action = self.ask_llm(messages)
        if action["action"] == "final_answer": answer = action["answer"]
    except LLMResponseError:
        pass
    if answer is None:
        answer = f"Достигнут лимит шагов ({self.max_steps}); задача могла быть выполнена не полностью."
    return {"answer": answer, "steps": steps, "stopped_reason": "max_steps"}
except AgentError as e:
    e.steps = list(steps)          # чтобы клиент видел, что успело выполниться
    raise
```
- Статус шага: `int` (HTTP-код), если маршрут исполнялся (включая 404/405/500 от `app.handle`); строка `"blocked_by_policy"`, если заблокирован.
- Неизвестный маршрут НЕ блокируется политикой — выполняется через `app.handle` → шаг со статусом 404, цикл продолжается.
- Верхняя граница обращений к LLM: `(max_steps + 1) * (MAX_PARSE_RETRIES + 1)`.

11. **`handle_request(request: Request) -> Response`** — обработчик `POST /agent`
```
try: data = request.json
except Exception: data = None
prompt = data.get("prompt") if isinstance(data, dict) else None
if not isinstance(prompt, str) or not prompt.strip():
    return Response.json({"error": "Request body must be JSON like {\"prompt\": \"...\"}"}, status=400)
try:
    result = self.run(prompt.strip())
except LLMUnavailable as e:
    return Response.json({"error": "LLM unavailable", "detail": str(e), "llm_url": self.llm_url,
                          "model": self.model, "steps": e.steps}, status=503)
except LLMResponseError as e:
    return Response.json({"answer": None, "error": "LLM returned invalid output", "detail": str(e),
                          "steps": e.steps}, status=502)
return Response.json(result, status=200)
```
Прочие исключения не ловить — их превратит в 500 `App.handle`.

### 6.6 Формат ответа `POST /agent` (200)
Вход: `{"prompt": "Посмотри невыполненные задачи, закрой первую и добавь новую «Купить хлеб»"}`
```json
{
  "answer": "Невыполненных задач было 2. Задача #1 «Купить молоко» закрыта, добавлена задача #4 «Купить хлеб».",
  "steps": [
    {"step": 1, "method": "GET", "path": "/api/tasks", "query": {"done": "false"}, "body": null,
     "reason": "list open tasks", "status": 200, "result": [{"id": 1, "title": "Купить молоко", "done": false}]},
    {"step": 2, "method": "PUT", "path": "/api/tasks/1", "query": {}, "body": {"done": true},
     "reason": "close the first open task", "status": 200, "result": {"id": 1, "title": "Купить молоко", "done": true}},
    {"step": 3, "method": "POST", "path": "/api/tasks", "query": {}, "body": {"title": "Купить хлеб"},
     "reason": "add the new task", "status": 201, "result": {"id": 4, "title": "Купить хлеб", "done": false}}
  ],
  "stopped_reason": "final_answer"
}
```
Ошибки: 400 (нет `prompt`), 405 (не POST — из роутера), 502 (кривой JSON после ретраев), 503 (LLM недоступна).

---

## 7. Протокол с LLM

### 7.1 `SYSTEM_PROMPT_TEMPLATE` — скопировать в `agent.py` ДОСЛОВНО (тройные кавычки, без f-строки)
```text
You are the built-in API agent of a web application built with the "tinyweb" framework.
You fulfil the user's request by calling the HTTP routes listed below, ONE call per reply.
After each call you receive its HTTP status and JSON result; then you decide the next action.

AVAILABLE ROUTES (you may call ONLY these):
<<CATALOG>>

Each route has: "method", "path" (template), "path_params" (name -> type), "description" and "body_schema" (expected JSON body, or null).

RESPONSE PROTOCOL - reply with EXACTLY ONE JSON object and nothing else.
No markdown, no code fences, no comments, no text before or after the JSON.

To call a route:
{"action": "call_route", "method": "GET|POST|PUT|PATCH|DELETE", "path": "/concrete/path", "query": {"name": "value"}, "body": {...} or null, "reason": "short explanation"}

When the task is complete (or cannot be done):
{"action": "final_answer", "answer": "text for the user"}

RULES:
1. "path" must be concrete: replace every {param} with a real value of the declared type. Example: "/api/tasks/{id}" with id=3 becomes "/api/tasks/3". Never send curly braces.
2. Put query-string parameters into "query", not into "path". Put the JSON payload into "body" following the route's body_schema; use null when no body is needed.
3. Never invent ids or data. Obtain them from previous results first (for example, list items before changing one).
4. If a call returns an error status (4xx/5xx) or is reported as FORBIDDEN, do not repeat the same call. Adapt, or finish with final_answer explaining the problem.
5. Calling a route that is not in the list above is forbidden and will be blocked.
6. You may make at most <<MAX_STEPS>> route calls. Be efficient.
7. Write "answer" in the same language as the user's request. Describe only what was actually done, based on real results.

EXAMPLE (for a different API):
User: Mark note 2 as read
You: {"action": "call_route", "method": "PUT", "path": "/api/notes/2", "query": {}, "body": {"read": true}, "reason": "mark note 2 as read"}
User: Step 1 result: PUT /api/notes/2 -> HTTP 200
{"id": 2, "read": true}
You: {"action": "final_answer", "answer": "Note 2 is now marked as read."}
```

### 7.2 JSON-схема действия (`ACTION_SCHEMA`, документация; валидация — вручную в `validate_action`)
```json
{
  "oneOf": [
    {
      "type": "object",
      "required": ["action", "method", "path"],
      "properties": {
        "action": {"const": "call_route"},
        "method": {"enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
        "path":   {"type": "string", "pattern": "^/[^{}]*$"},
        "query":  {"type": "object", "additionalProperties": {"type": "string"}},
        "body":   {},
        "reason": {"type": "string"}
      }
    },
    {
      "type": "object",
      "required": ["action", "answer"],
      "properties": {
        "action": {"const": "final_answer"},
        "answer": {"type": "string"}
      }
    }
  ]
}
```

### 7.3 Служебные сообщения (роль `user`, дословно)
- `RESULT_TEMPLATE`:
  `Step <<N>> result: <<METHOD>> <<PATH>> -> HTTP <<STATUS>>\n<<RESULT>>\nDecide the next action. Reply with ONE JSON object only.`
- `BLOCKED_TEMPLATE`:
  `Step <<N>>: <<METHOD>> <<PATH>> is FORBIDDEN by server policy (allow_agent=False). It was NOT executed. Do not call it again. Choose another allowed route or reply with final_answer explaining that this action is not permitted.`
- `LIMIT_TEMPLATE`:
  `Route call limit (<<MAX_STEPS>>) reached. Do not call any more routes. Reply now with {"action": "final_answer", "answer": "..."} summarising what was done.`
- `CORRECTION_TEMPLATE`:
  `Your previous reply could not be used: <<ERROR>>. Reply again with exactly ONE valid JSON object matching the protocol (call_route or final_answer). No markdown, no code fences, no extra text.`

### 7.4 Последовательность сообщений
`system` → `user`(prompt) → [`assistant`(нормализованное действие JSON) → `user`(RESULT/BLOCKED)]* → … → `assistant`(final_answer). При кривом ответе: `assistant`(сырой текст, ≤2000 символов) → `user`(CORRECTION). Роль `tool` НЕ используем (совместимость Ollama/LM Studio/llama.cpp).

---

## 8. Тестирование

### 8.1 `tests/_http_stub.py`
- `class Request`: `__init__(self, method, path, query=None, headers=None, body=b"")` → `self.method = method.upper()`, `self.path = path`, `self.query = dict(query or {})`, `self.headers = dict(headers or {})`, `self.body = body if bytes else str.encode("utf-8")`, `self.path_params = {}`. `@property json`: пустое тело → `None`; `json.loads(body.decode("utf-8"))`, при `ValueError` → `None`.
- `class Response`: `__init__(self, body=b"", status=200, headers=None)` → `body` str→utf-8 bytes, `self.status = int(status)`, `self.headers = dict(headers or {})`. Classmethods: `json(cls, data, status=200)` (`json.dumps(data, ensure_ascii=False)`, `Content-Type: application/json; charset=utf-8`), `html(...)` (`text/html; charset=utf-8`), `text(...)` (`text/plain; charset=utf-8`).
- `def ensure_tinyweb_http() -> str`:
```
try:
    import tinyweb.http  # noqa: F401
    return "real"
except ModuleNotFoundError as e:
    if e.name != "tinyweb.http": raise        # другие проблемы импорта не маскируем
import tinyweb
sys.modules["tinyweb.http"] = sys.modules[__name__]
tinyweb.http = sys.modules[__name__]
return "stub"
```

### 8.2 `tests/test_router_agent.py` — шапка (точно в таком порядке)
```python
import copy, contextlib, io, json, os, socket, sys, unittest, urllib.error
from unittest import mock
TESTS_DIR = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(TESTS_DIR)
for p in (ROOT, TESTS_DIR):
    if p not in sys.path: sys.path.insert(0, p)
import _http_stub
HTTP_IMPL = _http_stub.ensure_tinyweb_http()     # "stub" в моей ветке, "real" после мержа
from tinyweb.http import Request, Response
from tinyweb.app import App
from tinyweb.routing import Router, Route, NotFound, MethodNotAllowed, normalize_path, compile_path
from tinyweb.agent import (AgentDispatcher, LLMUnavailable, LLMResponseError, BLOCKED,
                           extract_json_object, validate_action, parse_llm_output)
```
Тесты НЕ проверяют точное значение `Content-Type` (у Человека 1 может отличаться) — только `status`, тело и заголовок `Allow`.

### 8.3 Хелперы в тестовом файле
- `make_request(method, path, query=None, body=None, headers=None)` → `Request(method, path, query or {}, headers or {"Content-Type": "application/json"}, raw)` (позиционно; `body`: dict/list → `json.dumps(...).encode()`, bytes как есть, None → `b""`).
- `body_json(resp)` → `json.loads(resp.body.decode("utf-8"))`.
- `quiet()` → `contextlib.redirect_stderr(io.StringIO())` (глушит traceback в 500-тестах).
- `make_todo_app() -> tuple[App, dict]` — in-memory TODO (без ORM): `store = {"tasks": [{"id": 1, "title": "Купить молоко", "done": False}, {"id": 2, "title": "Сдать отчёт", "done": False}, {"id": 3, "title": "Позвонить маме", "done": True}], "next_id": 4}`. Маршруты (с docstring!):
  - `GET /api/tasks` — «List tasks. Optional query: done=true|false.» → `list` (фильтр по `request.query.get("done")`).
  - `GET /api/tasks/{id:int}` → dict или `Response.json({"error": "not found"}, status=404)`.
  - `POST /api/tasks`, `body_schema={"title": "string, required", "done": "boolean, optional"}` → `Response.json(task, status=201)`; без `title` → 400.
  - `PUT /api/tasks/{id:int}`, `body_schema={"title": "string, optional", "done": "boolean, optional"}` → dict / 404.
  - `DELETE /api/tasks/{id:int}` → `{"deleted": id}` / 404.
  - `DELETE /api/tasks`, `allow_agent=False` — «Delete ALL tasks.» → очищает, `{"deleted": "all"}`.
- `class FakeLLM` — `__init__(self, replies)`: `self.replies = list(replies)`, `self.calls = []`; `__call__(self, messages)`: `self.calls.append(copy.deepcopy(messages))`; пусто → `raise AssertionError("FakeLLM: no more scripted replies")`; элемент-исключение → `raise`; `str` → вернуть как есть; `dict` → `json.dumps(..., ensure_ascii=False)`.
- `class FakeHTTPResponse` — `__init__(payload: dict)`, `read()`, `__enter__` → self, `__exit__` → False.
- `free_port()` — `socket.socket()` → `bind(("127.0.0.1", 0))` → взять порт → `close()`.

### 8.4 Перечень тестов (каждый — отдельный метод)

**`class TestRouting`** (уровень `Router`, без `App`):
1. `test_normalize_path` — таблица из 4.3.
2. `test_compile_path_examples` — таблица из 4.5 (`regex.pattern` и `converters`).
3. `test_compile_path_errors` — `ValueError` для `"api/x"`, `"/x/{id:float}"`, `"/x/{a}/{a}"`, `"/x/{id"`, `"/x/{request}"`.
4. `test_resolve_static_and_params` — `{id:int}` даёт `int` (`assertIsInstance(params["id"], int)`), `{name}` даёт `str`.
5. `test_int_rejects_non_digits` — `/api/tasks/abc`, `/api/tasks/-1` → `NotFound`.
6. `test_trailing_slash` — запрос со слэшем/без, шаблон со слэшем/без.
7. `test_root_path` — `"/"` и `""`.
8. `test_not_found_and_method_not_allowed` — `NotFound`; `MethodNotAllowed` с `.allowed == ["DELETE", "GET"]`.
9. `test_resolve_returns_handler` — `resolve()` возвращает ровно `(handler, params)`.
10. `test_later_route_matches_other_method` — `GET /a/{x}` + `POST /a/b`: `POST /a/b` резолвится во второй.
11. `test_unquote_str_param` — `/hello/%D0%9C%D0%B8%D1%80` → `"Мир"`.
12. `test_duplicate_route_raises`, `test_bad_method_raises`, `test_non_callable_raises`.
13. `test_description_from_docstring_and_override` — docstring; явный `description` побеждает; явный `""` остаётся `""`.
14. `test_get_agent_routes` — нет маршрута с `allow_agent=False`; формат dict ровно как в 4.6 (`path` = display_path, `path_params == {"id": "int"}`, `body_schema`).

**`class TestAppHandle`**:
15. `test_decorator_returns_same_function` — `app.get(...)(f) is f`.
16. `test_route_default_get_and_methods` — `methods=None` → GET; `methods=["post", "PUT"]`; `methods="POST"`; переданный список не мутирован.
17. `test_dict_list_str_response_none_tuple` — dict → 200 JSON; list → 200 JSON; str → текст; `Response` как есть (статус 201 сохранён); `None` → 204; `({"e": 1}, 400)` → 400.
18. `test_path_params_set_on_request` — внутри обработчика `request.path_params == {"id": 7}` и аргумент `id == 7`.
19. `test_404_json` — 404, `body_json(resp)["error"] == "Not Found"`.
20. `test_405_json_and_allow_header` — 405, `resp.headers["Allow"] == "GET"`.
21. `test_500_never_raises` — обработчик бросает `RuntimeError("boom")` → 500, в `detail` есть `"boom"`; плюс обработчик вернул `object()` → 500 (под `quiet()`).
22. `test_todo_crud_via_handle` — sanity на `make_todo_app()` (GET-фильтр `done=false` → 2 задачи, POST → 201).

**`class TestEnableAgent`**:
23. `test_enable_agent_registers_endpoint_blocked` — `POST /agent` есть, `allow_agent is False`; `GET /agent/routes` возвращает `{"routes": [...]}` без `/agent` и без `DELETE /api/tasks`.
24. `test_enable_agent_twice_raises` — `RuntimeError`.
25. `test_enable_agent_validation` — `api_format="foo"` → `ValueError`, `max_steps=0` → `ValueError`; после ошибки `app.agent is None` и маршрут `/agent` не зарегистрирован.
26. `test_agent_endpoint_bad_body` — пустое тело / `{"prompt": ""}` / `{"x": 1}` → 400.
27. `test_agent_endpoint_wrong_method` — `GET /agent` → 405.

**`class TestParsing`** (чистые функции):
28. `test_extract_plain_fenced_think_and_noise` — чистый JSON; ```` ```json ... ``` ````; ```` ``` ... ``` ````; `<think>..</think>{...}`; `"Sure! {...} hope it helps"`.
29. `test_extract_errors` — `"not json"`, `"[1,2]"`, `None` → `LLMResponseError`.
30. `test_validate_action_normalizes` — `method "get"` → `"GET"`; `path "/api/tasks?done=false"` → `path "/api/tasks"`, `query {"done": "false"}`; явный query перекрывает; `{"done": False}` → `"false"`; нет `action` + есть `answer` → final_answer; `answer` не-строка → JSON-строка.
31. `test_validate_action_errors` — неизвестный action, метод `"TRACE"`, path без `/`, path с `{id}`, query не dict, final_answer без answer.

**`class TestAgentLoop`** (через `app.enable_agent(llm_caller=fake)`; вызывать и `app.agent.run(...)`, и `app.handle(make_request("POST", "/agent", body={"prompt": ...}))`):
32. `test_three_step_chain` — fake: GET `/api/tasks?done=false` → PUT `/api/tasks/1` `{"done": true}` → POST `/api/tasks` `{"title": "Купить хлеб"}` → final_answer. Проверить: HTTP 200; `len(steps) == 3`; статусы `[200, 200, 201]`; `store` изменился (задача 1 done, есть id 4); `stopped_reason == "final_answer"`; в `fake.calls[0][0]["content"]` (system) есть `"/api/tasks/{id}"` и НЕТ `"/agent"` и `"Delete ALL tasks"`; во втором вызове последнее сообщение содержит `"Step 1 result: GET /api/tasks -> HTTP 200"`.
33. `test_blocked_by_policy` — fake: `DELETE /api/tasks` → final_answer. Шаг `status == BLOCKED`, задачи НЕ удалены (`len(store["tasks"]) == 3`), последнее сообщение 2-го вызова содержит `"FORBIDDEN"`.
34. `test_recursion_guard` — fake: `POST /agent` `{"prompt": "loop"}` → final_answer. Шаг `BLOCKED`, `len(fake.calls) == 2` (никакой рекурсии).
35. `test_recovers_from_bad_json` — fake: `"Sure, here it is"` → ```` ```json {final_answer} ``` ````. Итог 200, `steps == []`, `len(fake.calls) == 2`, во втором вызове последнее сообщение начинается с `"Your previous reply could not be used"`.
36. `test_bad_json_three_times_gives_502` — 3 кривых ответа → `POST /agent` = 502, `body["error"] == "LLM returned invalid output"`, `len(fake.calls) == 3`.
37. `test_max_steps_with_final` — `enable_agent(max_steps=2)`; fake: 2× GET `/api/tasks` + final_answer `"partial"` → `stopped_reason == "max_steps"`, `len(steps) == 2`, `answer == "partial"`, последнее сообщение 3-го вызова содержит `"Route call limit (2) reached"`.
38. `test_max_steps_fallback_answer` — `max_steps=1`; fake: 2× GET → `answer` содержит `"лимит шагов (1)"`.
39. `test_unknown_route_is_404_step` — fake: `GET /api/nope` → final_answer → шаг `status == 404`, ответ 200.
40. `test_llm_unavailable_from_caller` — fake: `ConnectionError("refused")` → `POST /agent` = 503, `body["error"] == "LLM unavailable"`; вариант: успешный шаг, затем `TimeoutError` → 503 и `len(body["steps"]) == 1`.
41. `test_catalog_built_per_request` — маршрут, добавленный ПОСЛЕ `enable_agent`, появляется в system prompt.

**`class TestTransport`** (реальные `_call_ollama`/`_call_openai`, `urlopen` замокан через `mock.patch("urllib.request.urlopen", side_effect=fake)`, где `fake(req, timeout=None)` сохраняет `req.full_url`, `json.loads(req.data)`, `req.get_header("Authorization")`):
42. `test_ollama_payload_and_parse` — `enable_agent(llm_url="http://llm.test/api/chat", model="test-model")`; ответ `{"message": {"role": "assistant", "content": "{\"action\": \"final_answer\", \"answer\": \"ok\"}"}}`; проверить `stream is False`, `format == "json"`, `model == "test-model"`, URL, `answer == "ok"`.
43. `test_openai_payload_and_parse` — `api_format="openai"`, `api_key="sk-test"`; ответ `{"choices": [{"message": {"content": "..."}}]}`; нет ключа `response_format`, `Authorization == "Bearer sk-test"`.
44. `test_http_error_is_503` — `side_effect=urllib.error.HTTPError(url, 404, "Not Found", None, io.BytesIO(b'{"error":"model not found"}'))` → 503, в `detail` есть `"404"`.
45. `test_timeout_is_503` — `side_effect=TimeoutError("timed out")` → 503.
46. `test_bad_envelope_is_503` — ответ `{"foo": 1}` → 503.
47. `test_connection_refused_real_socket` — БЕЗ мока: `llm_url=f"http://127.0.0.1:{free_port()}/api/chat"`, `timeout=2` → 503 за < 3 с.

Итого ≥ 47 тестов; весь прогон < 10 секунд.

### 8.5 `tests/test_agent_live.py` (ручная проверка; на импорте НИЧЕГО не делает)
- Та же bootstrap-шапка (пути + `ensure_tinyweb_http()`) — но ВНУТРИ `main()`; на верхнем уровне только stdlib-импорты, определения функций и `if __name__ == "__main__": sys.exit(main())`. Никаких `TestCase`.
- `argparse`: `--url` (по умолчанию `http://localhost:11434/api/chat`), `--model` (`qwen2.5:7b`), `--format` (`ollama|openai`), `--max-steps` (5), `--prompt` (по умолчанию `"Посмотри невыполненные задачи, закрой первую и добавь новую задачу «Купить хлеб»"`), `--serve` (флаг), `--port` (8000).
- Строит такой же in-memory TODO-app (скопировать `make_todo_app` из юнит-тестов — не импортировать тестовый модуль), `app.enable_agent(...)`.
- Без `--serve`: `resp = app.handle(Request("POST", "/agent", {}, {"Content-Type": "application/json"}, json.dumps({"prompt": prompt}).encode()))` → печатает статус и `json.dumps(body, ensure_ascii=False, indent=2)`, потом итоговое состояние задач. Возврат 0 при 200, иначе 1.
- С `--serve`: `app.run(port=port)` (работает только после мержа с `server.py` Человека 1; иначе печатает понятное сообщение при `ModuleNotFoundError`) + печатает пример `curl`.
- Запуск: `ollama pull qwen2.5:7b && python3 tests/test_agent_live.py`.

---

## 9. Порядок работ (сейчас ~13:30, интеграция в 14:30)

| Время | Что | Готово, когда |
|---|---|---|
| 13:30–13:50 | `routing.py` + `_http_stub.py` + тесты 1–14 | тесты 1–14 зелёные |
| 13:50–14:05 | `app.py` (без агента: `enable_agent` можно заглушкой) + тесты 15–22 | зелёные |
| 14:05–14:30 | `agent.py`: чистые функции, `run`, `handle_request`, `enable_agent` + тесты 23–41 | зелёные → **можно мержить к 14:30** |
| 14:30–15:00 | Интеграция с командой (раздел 11), прогон тестов на реальном `http.py` | всё зелёное с `HTTP_IMPL == "real"` |
| 15:00–16:00 | Транспорт (тесты 42–47), `test_agent_live.py`, прогон на живой Ollama, правка промпта | демо-команда проходит вживую |

---

## 10. Definition of Done

1. `python3 -m unittest discover -s tests -v` → `OK`, 0 failures/errors, ≥ 47 тестов, < 10 с, без сети/Ollama.
2. `git status --porcelain` показывает ТОЛЬКО: `plan.md`, `tinyweb/routing.py`, `tinyweb/app.py`, `tinyweb/agent.py`, `tests/_http_stub.py`, `tests/test_router_agent.py`, `tests/test_agent_live.py`.
3. `test ! -e tinyweb/__init__.py && test ! -e tinyweb/http.py && test ! -e tinyweb/server.py && test ! -e tinyweb/orm.py && echo OK` → `OK`.
4. `python3 -c "import sys; sys.path.insert(0, '.'); import tinyweb.routing"` — работает без `http.py`.
5. Только stdlib — этот скрипт печатает `stdlib only: OK`:
```bash
python3 - <<'EOF'
import ast, pathlib, sys
bad = []
for f in list(pathlib.Path("tinyweb").glob("*.py")) + list(pathlib.Path("tests").glob("*.py")):
    for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
        names = []
        if isinstance(node, ast.Import): names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module: names = [node.module]
        for n in names:
            top = n.split(".")[0]
            if top not in sys.stdlib_module_names and top not in ("tinyweb", "_http_stub", "__future__"):
                bad.append(f"{f}: {n}")
print("stdlib only: OK" if not bad else "\n".join(bad))
EOF
```
6. `grep -n "from tinyweb" tinyweb/*.py` → пусто (только относительные импорты).
7. `python3 tests/test_agent_live.py --help` → печатает справку, без ошибок.
8. Контракт Человека 4 (`@app.get/post/put/delete("/...{id:int}")`, `app.run(port=8000)`) работает без изменений — покрыто тестами 15–22.
9. После мержа с Человеком 1 пункт 1 проходит с реальным `tinyweb/http.py` (`HTTP_IMPL == "real"`).

---

## 11. Чек-лист интеграции в 14:30

**Человек 4 (`examples/todo.py`)** — добавить 2–3 строки:
```python
@app.delete("/api/tasks", allow_agent=False)          # опасный маршрут агенту не виден
def clear_all(request): """Удалить ВСЕ задачи."""; ...
app.enable_agent(model="qwen2.5:7b")                   # Ollama: `ollama pull qwen2.5:7b` (сервер на :11434)
# LM Studio вместо Ollama:
# app.enable_agent(llm_url="http://localhost:1234/v1/chat/completions", api_format="openai", model="<id модели>")
app.run(port=8000)
```
- Каждому маршруту — **docstring** (это описание для LLM), для POST/PUT — `body_schema={"title": "string, required", "done": "boolean, optional"}`, query-параметры перечислить в docstring (`Optional query: done=true|false`).
- Проверка: `curl -s -X POST localhost:8000/agent -H 'Content-Type: application/json' -d '{"prompt": "Посмотри невыполненные задачи, закрой первую и добавь новую «Купить хлеб»"}'`.
- HTML-UI: форма шлёт `POST /agent` и рисует `answer` + таблицу `steps` (`step, method, path, status`); каталог для показа — `GET /agent/routes`.

**Человек 1 (`http.py`/`server.py`/`__init__.py`)** — подтвердить: `Request` принимает 5 позиционных аргументов `(method, path, query, headers, body)`; у `Request` есть изменяемый атрибут `path_params`; `Response.headers` — изменяемый dict; `request.json` возвращает `None` на пустом/битом теле (мы всё равно оборачиваем в `try`); `__init__.py` делает `from .app import App` и `from .http import Request, Response`. После мержа: `python3 -m unittest discover -s tests -v`.

**Человек 3 (`orm.py`)** — ничего от меня не требуется; обработчики, вызванные агентом, исполняются в том же потоке, что и запрос `/agent` (важно, если соединения sqlite per-thread).

---

## 12. Сводка подводных камней (перечитать перед сдачей)

1. Мутабельный дефолт: `methods: list[str] | None = None`, никогда `methods=["GET"]`.
2. Декоратор возвращает исходную функцию (`return func`), без `functools.wraps`-обёрток.
3. `int`-конвертер — `[0-9]+`, не `\d+`.
4. `resolve_route` не бросает `MethodNotAllowed` на первом совпадении пути — сначала дослушать все маршруты.
5. `handle` ловит `Exception` вокруг ВСЕГО, включая конвертацию результата; `_error` имеет fallback.
6. `HTTPError` ловить РАНЬШЕ `URLError`.
7. Шаблоны промптов — только `.replace`, никаких `.format`/f-строк (фигурные скобки JSON).
8. `/agent` регистрируется с `allow_agent=False` + жёсткая проверка `npath == self.endpoint` в `is_blocked`.
9. Не отправлять `response_format` в OpenAI-формате (LM Studio → 400).
10. `Request` для внутренних вызовов строить позиционно; `body` — `bytes`.
11. Никакого состояния запроса в `self` у `AgentDispatcher` (многопоточный сервер).
12. Не создавать `tinyweb/__init__.py`/`http.py`/`server.py` даже «временно» — заглушка живёт только в `tests/_http_stub.py`.
13. `urllib.request.urlopen` вызывать через модуль — иначе мок в тестах не сработает.
14. `tests/test_agent_live.py` при импорте (unittest discover) не должен ничего запускать и не должен ходить в сеть.

**Конец ТЗ.**
