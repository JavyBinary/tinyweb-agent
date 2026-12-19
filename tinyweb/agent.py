from __future__ import annotations

import json
import re
import http.client
import urllib.request
import urllib.error
import urllib.parse
from typing import TYPE_CHECKING, Any, Callable

from .http import Request, Response
from .routing import NotFound, MethodNotAllowed, normalize_path

if TYPE_CHECKING:
    from .app import App

ALLOWED_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
API_FORMATS = ("ollama", "openai")
MAX_PARSE_RETRIES = 2
MAX_RESULT_CHARS = 4000
BLOCKED = "blocked_by_policy"

SYSTEM_PROMPT_TEMPLATE = """You are the built-in API agent of a web application built with the "tinyweb" framework.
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
"""

RESULT_TEMPLATE = (
    "Step <<N>> result: <<METHOD>> <<PATH>> -> HTTP <<STATUS>>\n"
    "<<RESULT>>\n"
    "Decide the next action. Reply with ONE JSON object only."
)

BLOCKED_TEMPLATE = (
    "Step <<N>>: <<METHOD>> <<PATH>> is FORBIDDEN by server policy "
    "(allow_agent=False). It was NOT executed. Do not call it again. "
    "Choose another allowed route or reply with final_answer explaining "
    "that this action is not permitted."
)

LIMIT_TEMPLATE = (
    "Route call limit (<<MAX_STEPS>>) reached. Do not call any more routes. "
    "Reply now with {\"action\": \"final_answer\", \"answer\": \"...\"} "
    "summarising what was done."
)

CORRECTION_TEMPLATE = (
    "Your previous reply could not be used: <<ERROR>>. "
    "Reply again with exactly ONE valid JSON object matching the protocol "
    "(call_route or final_answer). No markdown, no code fences, no extra text."
)

ACTION_SCHEMA = {
    "oneOf": [
        {
            "type": "object",
            "required": ["action", "method", "path"],
            "properties": {
                "action": {"const": "call_route"},
                "method": {"enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
                "path": {"type": "string", "pattern": "^/[^{}]*$"},
                "query": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                },
                "body": {},
                "reason": {"type": "string"},
            },
        },
        {
            "type": "object",
            "required": ["action", "answer"],
            "properties": {
                "action": {"const": "final_answer"},
                "answer": {"type": "string"},
            },
        },
    ]
}


class AgentError(Exception):
    """Базовая ошибка агента; хранит уже выполненные шаги."""

    def __init__(self, message: str, *, steps: list | None = None) -> None:
        super().__init__(message)
        self.steps = list(steps or [])


class LLMUnavailable(AgentError):
    """LLM-сервер недоступен или ответил некорректной оболочкой."""


class LLMResponseError(AgentError):
    """Ответ модели не удалось разобрать после всех ретраев."""


def extract_json_object(text: str) -> dict:
    """Извлекает JSON-объект из ответа модели (с учётом think и code fences)."""
    if not isinstance(text, str):
        raise LLMResponseError("LLM output must be a string")

    s = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()

    m = re.search(r"```(?:json|JSON)?\s*(.*?)```", s, re.DOTALL)
    if m:
        s = m.group(1).strip()

    try:
        obj = json.loads(s)
    except ValueError as err:
        i = s.find("{")
        j = s.rfind("}")
        if i != -1 and j > i:
            try:
                obj = json.loads(s[i:j + 1])
            except ValueError as inner_err:
                raise LLMResponseError(f"Invalid JSON: {inner_err}") from inner_err
        else:
            raise LLMResponseError(f"Invalid JSON: {err}") from err

    if not isinstance(obj, dict):
        raise LLMResponseError("Top-level JSON value must be an object")
    return obj


def split_path_and_query(path: str) -> tuple[str, dict[str, str]]:
    """Разделяет путь и query-строку на путь и словарь параметров."""
    parts = urllib.parse.urlsplit(path)
    return (
        parts.path or "/",
        dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True)),
    )


def _query_value(v: Any) -> str:
    """Преобразует значение query-параметра в строку."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def validate_action(obj: dict) -> dict:
    """Нормализует и валидирует действие модели."""
    if not isinstance(obj, dict):
        raise LLMResponseError("Action must be a JSON object")

    action = str(obj.get("action") or "").strip().lower()
    if not action:
        if "answer" in obj:
            action = "final_answer"
        elif "method" in obj and "path" in obj:
            action = "call_route"

    if action == "final_answer":
        answer = obj.get("answer")
        if answer is None:
            raise LLMResponseError("final_answer requires a non-empty 'answer'")
        if not isinstance(answer, str):
            answer = json.dumps(answer, ensure_ascii=False)
        return {"action": "final_answer", "answer": answer}

    if action == "call_route":
        method = obj.get("method")
        if not isinstance(method, str) or method.strip().upper() not in ALLOWED_METHODS:
            raise LLMResponseError("Unsupported or missing 'method'")
        method = method.strip().upper()

        path = obj.get("path")
        if not isinstance(path, str):
            raise LLMResponseError("'path' must be a string starting with '/'")
        path = path.strip()
        if not path.startswith("/"):
            raise LLMResponseError("'path' must be a string starting with '/'")

        path_only, path_query = split_path_and_query(path)
        if "{" in path_only or "}" in path_only:
            raise LLMResponseError(
                "Path contains an unresolved placeholder; substitute a real "
                "value, e.g. /api/tasks/1"
            )

        query = obj.get("query")
        if query is None:
            query = {}
        elif not isinstance(query, dict):
            raise LLMResponseError("'query' must be an object")

        merged = {
            **path_query,
            **{str(k): _query_value(v) for k, v in query.items()},
        }
        body = obj.get("body")
        reason = str(obj.get("reason") or "")

        return {
            "action": "call_route",
            "method": method,
            "path": path_only,
            "query": merged,
            "body": body,
            "reason": reason,
        }

    raise LLMResponseError("Unknown action; use 'call_route' or 'final_answer'")


def parse_llm_output(raw: str | dict) -> dict:
    """Парсит и нормализует ответ LLM (сырой текст или готовый dict)."""
    if isinstance(raw, dict):
        return validate_action(raw)
    return validate_action(extract_json_object(raw))


def decode_response_body(resp: Response) -> Any:
    """Декодирует тело Response в JSON-значение или текст (пустое -> None)."""
    raw = resp.body
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    elif not isinstance(raw, str):
        raw = str(raw)
    if raw == "":
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def truncate_for_llm(obj: Any, limit: int = MAX_RESULT_CHARS) -> str:
    """Сериализует результат шага в JSON и обрезает длинные ответы."""
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) > limit:
        return s[:limit] + f"... [truncated, {len(s)} chars total]"
    return s


class AgentDispatcher:
    """Цикл «LLM → вызов маршрута → результат» без состояния между запросами."""

    def __init__(
        self,
        app: "App",
        llm_url: str = "http://localhost:11434/api/chat",
        model: str = "qwen2.5:7b",
        max_steps: int = 5,
        api_format: str = "ollama",
        llm_caller: Callable | None = None,
        endpoint: str = "/agent",
        api_key: str | None = None,
        timeout: float = 120.0,
        temperature: float = 0.0,
    ) -> None:
        if not isinstance(api_format, str) or api_format.lower() not in API_FORMATS:
            raise ValueError(
                f"Unsupported api_format {api_format!r}; "
                f"expected one of {', '.join(API_FORMATS)}"
            )
        if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1:
            raise ValueError("max_steps must be an integer >= 1")
        if llm_caller is not None and not callable(llm_caller):
            raise TypeError("llm_caller must be callable or None")

        self.app = app
        self.llm_url = llm_url
        self.model = model
        self.max_steps = max_steps
        self.api_format = api_format.lower()
        self.llm_caller = llm_caller
        self.endpoint = normalize_path(endpoint)
        self.api_key = api_key
        self.timeout = timeout
        self.temperature = temperature

    def build_catalog(self) -> list[dict]:
        """Каталог доступных агенту маршрутов (без самого /agent)."""
        return [
            r for r in self.app.router.get_agent_routes()
            if normalize_path(r["path"]) != self.endpoint
        ]

    def build_system_prompt(self, catalog: list[dict]) -> str:
        """Подставляет каталог и лимит шагов в системный промпт."""
        return (
            SYSTEM_PROMPT_TEMPLATE
            .replace("<<CATALOG>>", json.dumps(catalog, ensure_ascii=False, indent=2))
            .replace("<<MAX_STEPS>>", str(self.max_steps))
        )

    def call_llm(self, messages: list[dict[str, str]]) -> str | dict:
        """Вызывает LLM через llm_caller или по сети."""
        try:
            if self.llm_caller is not None:
                return self.llm_caller([dict(m) for m in messages])
            if self.api_format == "ollama":
                return self._call_ollama(messages)
            return self._call_openai(messages)
        except AgentError:
            raise
        except (OSError, http.client.HTTPException) as e:
            raise LLMUnavailable(f"Cannot reach LLM at {self.llm_url}: {e}") from e

    def _post_json(self, payload: dict) -> dict:
        """Отправляет JSON POST-запрос к LLM и возвращает распарсенный ответ."""
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            self.llm_url, data=data, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            try:
                detail = e.read()[:500].decode("utf-8", errors="replace")
            except Exception:
                detail = ""
            raise LLMUnavailable(
                f"LLM server returned HTTP {e.code}: {detail}"
            ) from e
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            raise LLMUnavailable(
                f"Cannot reach LLM at {self.llm_url}: {getattr(e, 'reason', e)}"
            ) from e
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as e:
            raise LLMUnavailable("LLM server returned a non-JSON response") from e

    def _call_ollama(self, messages: list[dict[str, str]]) -> str:
        """Вызов Ollama /api/chat."""
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "format": "json",
            "options": {"temperature": self.temperature},
        }
        data = self._post_json(payload)
        try:
            return data["message"]["content"]
        except (KeyError, TypeError, IndexError) as e:
            raise LLMUnavailable(
                f"Unexpected Ollama response shape: {e}"
            ) from e

    def _call_openai(self, messages: list[dict[str, str]]) -> str:
        """Вызов OpenAI-совместимого /v1/chat/completions (без response_format)."""
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "stream": False,
        }
        data = self._post_json(payload)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, TypeError, IndexError) as e:
            raise LLMUnavailable(
                f"Unexpected OpenAI-compatible response shape: {e}"
            ) from e

    def ask_llm(self, messages: list[dict[str, str]]) -> dict:
        """Просит LLM вернуть действие; ретраит кривой JSON (не расходуя шаги)."""
        last_error: LLMResponseError | None = None
        for _attempt in range(MAX_PARSE_RETRIES + 1):
            raw = self.call_llm(messages)
            try:
                action = parse_llm_output(raw)
            except LLMResponseError as e:
                last_error = e
                if isinstance(raw, str):
                    raw_text = raw
                else:
                    raw_text = json.dumps(raw, ensure_ascii=False, default=str)
                messages.append({"role": "assistant", "content": raw_text[:2000]})
                messages.append({
                    "role": "user",
                    "content": CORRECTION_TEMPLATE.replace("<<ERROR>>", str(e)),
                })
                continue
            messages.append({
                "role": "assistant",
                "content": json.dumps(action, ensure_ascii=False),
            })
            return action
        raise LLMResponseError(
            f"LLM returned invalid output {MAX_PARSE_RETRIES + 1} times in a row: "
            f"{last_error}"
        )

    def is_blocked(self, method: str, path: str) -> bool:
        """Проверяет политику allow_agent до выполнения маршрута."""
        npath = normalize_path(path)
        if npath == self.endpoint:
            return True
        try:
            route, _ = self.app.router.resolve_route(method, npath)
        except (NotFound, MethodNotAllowed):
            return False
        return not route.allow_agent

    def execute_call(self, action: dict) -> tuple[int, Any]:
        """Выполняет действие call_route через App.handle внутри процесса."""
        body = action["body"]
        raw_body = (
            b""
            if body is None
            else json.dumps(body, ensure_ascii=False).encode("utf-8")
        )
        req = Request(
            action["method"],
            action["path"],
            dict(action["query"]),
            {
                "Content-Type": "application/json",
                "X-Tinyweb-Agent": "1",
            },
            raw_body,
        )
        resp = self.app.handle(req)
        return resp.status, decode_response_body(resp)

    def run(self, prompt: str) -> dict:
        """Выполняет задачу пользователя: цикл вызовов маршрутов до ответа/лимита."""
        catalog = self.build_catalog()
        messages = [
            {"role": "system", "content": self.build_system_prompt(catalog)},
            {"role": "user", "content": prompt},
        ]
        steps: list[dict] = []

        try:
            for step_no in range(1, self.max_steps + 1):
                action = self.ask_llm(messages)
                if action["action"] == "final_answer":
                    return {
                        "answer": action["answer"],
                        "steps": steps,
                        "stopped_reason": "final_answer",
                    }

                record = {
                    "step": step_no,
                    "method": action["method"],
                    "path": action["path"],
                    "query": action["query"],
                    "body": action["body"],
                    "reason": action["reason"],
                }

                if self.is_blocked(action["method"], action["path"]):
                    record["status"] = BLOCKED
                    record["result"] = {
                        "error": (
                            "Route is not available to the agent "
                            "(allow_agent=False)"
                        )
                    }
                    feedback = (
                        BLOCKED_TEMPLATE
                        .replace("<<N>>", str(step_no))
                        .replace("<<METHOD>>", action["method"])
                        .replace("<<PATH>>", action["path"])
                    )
                else:
                    status, result = self.execute_call(action)
                    record["status"] = status
                    record["result"] = result
                    feedback = (
                        RESULT_TEMPLATE
                        .replace("<<N>>", str(step_no))
                        .replace("<<METHOD>>", action["method"])
                        .replace("<<PATH>>", action["path"])
                        .replace("<<STATUS>>", str(status))
                        .replace("<<RESULT>>", truncate_for_llm(result))
                    )

                steps.append(record)
                messages.append({"role": "user", "content": feedback})

            messages.append({
                "role": "user",
                "content": LIMIT_TEMPLATE.replace(
                    "<<MAX_STEPS>>", str(self.max_steps)
                ),
            })
            answer = None
            try:
                action = self.ask_llm(messages)
                if action["action"] == "final_answer":
                    answer = action["answer"]
            except LLMResponseError:
                pass
            if answer is None:
                answer = (
                    f"Достигнут лимит шагов ({self.max_steps}); "
                    "задача могла быть выполнена не полностью."
                )
            return {
                "answer": answer,
                "steps": steps,
                "stopped_reason": "max_steps",
            }
        except AgentError as e:
            e.steps = list(steps)
            raise

    def handle_request(self, request: Request) -> Response:
        """HTTP-обработчик POST /agent."""
        try:
            data = request.json
        except Exception:
            data = None
        prompt = data.get("prompt") if isinstance(data, dict) else None
        if not isinstance(prompt, str) or not prompt.strip():
            return Response.json(
                {"error": "Request body must be JSON like {\"prompt\": \"...\"}"},
                status=400,
            )
        try:
            result = self.run(prompt.strip())
        except LLMUnavailable as e:
            return Response.json(
                {
                    "error": "LLM unavailable",
                    "detail": str(e),
                    "llm_url": self.llm_url,
                    "model": self.model,
                    "steps": e.steps,
                },
                status=503,
            )
        except LLMResponseError as e:
            return Response.json(
                {
                    "answer": None,
                    "error": "LLM returned invalid output",
                    "detail": str(e),
                    "steps": e.steps,
                },
                status=502,
            )
        return Response.json(result, status=200)
