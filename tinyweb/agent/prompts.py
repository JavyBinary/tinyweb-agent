from __future__ import annotations

import json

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


def render_system_prompt(catalog: list[dict], max_steps: int) -> str:
    return (
        SYSTEM_PROMPT_TEMPLATE
        .replace("<<CATALOG>>", json.dumps(catalog, ensure_ascii=False, indent=2))
        .replace("<<MAX_STEPS>>", str(max_steps))
    )


def render_result(
    n: int | str,
    method: str,
    path: str,
    status: int | str,
    result_text: str,
) -> str:
    return (
        RESULT_TEMPLATE
        .replace("<<N>>", str(n))
        .replace("<<METHOD>>", method)
        .replace("<<PATH>>", path)
        .replace("<<STATUS>>", str(status))
        .replace("<<RESULT>>", result_text)
    )


def render_blocked(n: int | str, method: str, path: str) -> str:
    return (
        BLOCKED_TEMPLATE
        .replace("<<N>>", str(n))
        .replace("<<METHOD>>", method)
        .replace("<<PATH>>", path)
    )


def render_limit(max_steps: int) -> str:
    return LIMIT_TEMPLATE.replace("<<MAX_STEPS>>", str(max_steps))


def render_correction(error: str) -> str:
    return CORRECTION_TEMPLATE.replace("<<ERROR>>", error)
