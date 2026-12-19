from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

from .errors import LLMResponseError

ALLOWED_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
MAX_RESULT_CHARS = 4000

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


def extract_json_object(text: str) -> dict:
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
    parts = urllib.parse.urlsplit(path)
    return (
        parts.path or "/",
        dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True)),
    )


def _query_value(v: Any) -> str:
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
        if isinstance(body, str) and body.strip().startswith(("{", "[")):
            try:
                body = json.loads(body)
            except ValueError:
                pass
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
    if isinstance(raw, dict):
        return validate_action(raw)
    return validate_action(extract_json_object(raw))


def decode_response_body(resp: Any) -> Any:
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
    s = json.dumps(obj, ensure_ascii=False, default=str)
    if len(s) > limit:
        return s[:limit] + f"... [truncated, {len(s)} chars total]"
    return s
