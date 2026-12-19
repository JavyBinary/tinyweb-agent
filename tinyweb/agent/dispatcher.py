from __future__ import annotations

import json
import time
from typing import Any, Callable

from ..http import Request, Response
from ..routing import normalize_path
from .errors import (
    AgentError,
    LLMUnavailable,
    LLMResponseError,
    AgentDeadlineExceeded,
)
from .prompts import (
    render_system_prompt,
    render_result,
    render_blocked,
    render_limit,
    render_correction,
)
from .protocol import (
    parse_llm_output,
    decode_response_body,
    truncate_for_llm,
)
from .llm import API_FORMATS, make_client
from .policy import AgentPolicy, BLOCKED

MAX_PARSE_RETRIES = 2


class AgentDispatcher:
    def __init__(
        self,
        app,
        llm_url: str = "http://localhost:11434/api/chat",
        model: str = "qwen2.5:7b",
        max_steps: int = 5,
        api_format: str = "ollama",
        llm_caller: Callable | None = None,
        endpoint: str = "/agent",
        api_key: str | None = None,
        timeout: float = 120.0,
        temperature: float = 0.0,
        *,
        deadline_s: float | None = 180.0,
        clock: Callable[[], float] = time.monotonic,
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
        self.deadline_s = deadline_s
        self.clock = clock
        self.client = make_client(
            self.api_format,
            llm_url,
            model,
            temperature,
            api_key,
            llm_caller,
        )
        self.policy = AgentPolicy(app.router, self.endpoint)

    def build_catalog(self) -> list[dict]:
        return self.policy.catalog()

    def build_system_prompt(self, catalog: list[dict]) -> str:
        return render_system_prompt(catalog, self.max_steps)

    def is_blocked(self, method: str, path: str) -> bool:
        return self.policy.is_blocked(method, path)

    def call_llm(self, messages: list[dict[str, str]]) -> str | dict:
        return self.client.complete(messages, self.timeout)

    def _call_client(
        self, messages: list[dict[str, str]], timeout: float
    ) -> str | dict:
        return self.client.complete(messages, timeout)

    def ask_llm(
        self,
        messages: list[dict[str, str]],
        *,
        deadline: float | None = None,
    ) -> dict:
        last_error: LLMResponseError | None = None
        for _attempt in range(MAX_PARSE_RETRIES + 1):
            call_timeout = self.timeout
            if deadline is not None:
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise AgentDeadlineExceeded("Agent deadline exceeded")
                call_timeout = min(self.timeout, remaining)
            try:
                raw = self._call_client(messages, call_timeout)
            except LLMUnavailable as e:
                if deadline is not None and self.clock() >= deadline:
                    raise AgentDeadlineExceeded("Agent deadline exceeded") from e
                raise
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
                    "content": render_correction(str(e)),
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

    def execute_call(self, action: dict) -> tuple[int, Any]:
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
        deadline = None
        if self.deadline_s is not None:
            deadline = self.clock() + self.deadline_s
        catalog = self.build_catalog()
        messages = [
            {"role": "system", "content": self.build_system_prompt(catalog)},
            {"role": "user", "content": prompt},
        ]
        steps: list[dict] = []

        try:
            for step_no in range(1, self.max_steps + 1):
                action = self.ask_llm(messages, deadline=deadline)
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
                    feedback = render_blocked(
                        step_no, action["method"], action["path"]
                    )
                else:
                    status, result = self.execute_call(action)
                    record["status"] = status
                    record["result"] = result
                    feedback = render_result(
                        step_no,
                        action["method"],
                        action["path"],
                        status,
                        truncate_for_llm(result),
                    )

                steps.append(record)
                messages.append({"role": "user", "content": feedback})

            messages.append({
                "role": "user",
                "content": render_limit(self.max_steps),
            })
            answer = None
            try:
                action = self.ask_llm(messages, deadline=deadline)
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
        except AgentDeadlineExceeded:
            return {
                "answer": (
                    f"Превышено время выполнения ({self.deadline_s} с); "
                    "задача могла быть выполнена не полностью."
                ),
                "steps": steps,
                "stopped_reason": "deadline",
            }
        except AgentError as e:
            e.steps = list(steps)
            raise

    def handle_request(self, request: Request) -> Response:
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
