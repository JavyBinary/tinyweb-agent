# Архитектура router-agent

## 1. Схема модулей

```mermaid
flowchart TD
    app["tinyweb/app.py<br/>App, декораторы, handle, enable_agent"] --> routing["tinyweb/routing.py<br/>Router, Route, compile_path"]
    app --> http["tinyweb/http.py<br/>(Человек 1)"]
    app --> agent_pkg["tinyweb/agent/__init__.py<br/>публичный API"]
    agent_pkg --> errors["errors.py<br/>исключения"]
    agent_pkg --> prompts["prompts.py<br/>шаблоны и рендер"]
    agent_pkg --> protocol["protocol.py<br/>парсинг и валидация действий"]
    agent_pkg --> llm["llm.py<br/>LLMClient и реализации"]
    agent_pkg --> policy["policy.py<br/>AgentPolicy, BLOCKED"]
    agent_pkg --> dispatcher["dispatcher.py<br/>AgentDispatcher"]
    dispatcher --> errors
    dispatcher --> prompts
    dispatcher --> protocol
    dispatcher --> llm
    dispatcher --> policy
    dispatcher --> http
    dispatcher --> routing
    protocol --> errors
    llm --> errors
    policy --> routing
```

## 2. Правила зависимостей

- `routing.py` — чистый модуль: не импортирует `http.py` и работает только с `method: str` и `path: str`.
- `agent` не импортирует `app.py` (только `App` под `TYPE_CHECKING` при необходимости).
- Внутри пакета `tinyweb` только относительные импорты; `agent.py` больше нет —
  публичный импорт остаётся `from tinyweb.agent import ...`.
- Граф ацикличен: `errors`, `prompts` → `protocol`, `llm`, `policy` → `dispatcher` → `__init__`;
  `app.py` импортирует `routing`, `http` и `agent.AgentDispatcher`.
- `AgentDispatcher` не хранит состояние запроса в `self`: `messages` и `steps` локальны для `run()`.

## 3. Путь HTTP-запроса

```mermaid
sequenceDiagram
    participant S as server.py (Человек 1)
    participant A as App.handle
    participant R as Router.resolve_route
    participant H as handler
    S->>A: handle(Request)
    A->>R: resolve_route(method, path)
    alt маршрут найден
        R-->>A: Route, path_params
        A->>H: handler(request, **params)
        H-->>A: dict/list/str/Response/...
        A->>A: _to_response(result)
        A-->>S: Response
    else NotFound
        R-->>A: NotFound
        A-->>S: 404 JSON
    else MethodNotAllowed
        R-->>A: MethodNotAllowed
        A-->>S: 405 JSON + Allow
    else исключение в handler
        H-->>A: Exception
        A-->>S: 500 JSON (detail при debug=True)
    end
```

## 4. Цикл LLM-агента

```mermaid
sequenceDiagram
    participant C as Client
    participant D as AgentDispatcher
    participant L as LLMClient
    participant P as AgentPolicy
    participant A as App.handle
    C->>D: POST /agent {"prompt": "..."}
    D->>P: catalog()
    P-->>D: доступные маршруты (без endpoint)
    D->>L: complete(messages, timeout)
    L-->>D: JSON действия
    D->>D: parse_llm_output / validate_action
    alt call_route
        D->>P: is_blocked(method, path)
        alt разрешён
            D->>A: handle(Request(...))
            A-->>D: Response
            D->>L: complete(messages + результат шага, timeout)
        else заблокирован
            D->>D: status = "blocked_by_policy"
            D->>L: complete(messages + FORBIDDEN, timeout)
        end
    else final_answer
        D-->>C: 200 {"answer", "steps", "stopped_reason": "final_answer"}
    end
```

При исчерпании `max_steps` выполняется одна финализирующая попытка. Кривой JSON
ретраится до `MAX_PARSE_RETRIES` раз и не расходует шаги. Дедлайн проверяется перед
каждым обращением к LLM; таймаут вызова равен `min(timeout, remaining)`.

## 5. Ошибки и HTTP-ответы

| Ситуация | Причина | Ответ |
|---|---|---|
| Нет маршрута | `NotFound` | `404` JSON `Not Found` |
| Путь есть, метод нет | `MethodNotAllowed` | `405` JSON + заголовок `Allow` |
| Исключение в обработчике | любой `Exception` (не `BaseException`) | `500` JSON; `detail` только при `debug=True` |
| Невалидный ответ LLM после ретраев | `LLMResponseError` | `502` JSON `LLM returned invalid output` |
| LLM недоступна / плохая оболочка | `LLMUnavailable` | `503` JSON `LLM unavailable` |
| Дедлайн выполнения | `AgentDeadlineExceeded` | `200`, `stopped_reason: "deadline"` |
| Заблокированный маршрут | `allow_agent=False` или `/agent` | шаг со статусом `blocked_by_policy` |
| Плохое тело `POST /agent` | нет `prompt` | `400` JSON |

## 6. Точки расширения

- **Новый LLM-бэкенд**: реализовать протокол `LLMClient` — класс с методом
  `complete(messages, timeout) -> str | dict`; подключение — в `make_client(...)`.
- **Новый конвертер пути**: добавить запись `"имя": (regex, python_type)` в
  `_CONVERTERS` в `routing.py`.
- **Политика доступа агента**: параметр `allow_agent=False` у маршрута и `AgentPolicy`
  (жёсткая защита endpoint'а агента от рекурсии).
- **Таймаут/дедлайн агента**: `timeout`, `deadline_s` и `clock` в `AgentDispatcher`.

## 7. Запуск тестов

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s tests -p "test_routing.py" -v
python3 tests/test_agent_live.py --help
# ручная проверка с запущенной Ollama/LM Studio:
python3 tests/test_agent_live.py --url http://localhost:11434/api/chat --model qwen2.5:7b
```

Тестовый HTTP-адаптер `serve_app()` живёт в `tests/_helpers.py` и не является
`tinyweb/server.py`.
