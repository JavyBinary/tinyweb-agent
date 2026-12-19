from __future__ import annotations

import json
import http.client
import urllib.request
import urllib.error
from typing import Callable, Protocol

from .errors import AgentError, LLMUnavailable

API_FORMATS = ("ollama", "openai")


class LLMClient(Protocol):
    def complete(self, messages: list[dict], timeout: float) -> str | dict:
        ...


def _post_json(url: str, payload: dict, api_key: str | None, timeout: float) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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
            f"Cannot reach LLM at {url}: {getattr(e, 'reason', e)}"
        ) from e
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as e:
        raise LLMUnavailable("LLM server returned a non-JSON response") from e


class OllamaClient:
    def __init__(
        self,
        url: str,
        model: str,
        temperature: float,
        api_key: str | None = None,
    ) -> None:
        self.url = url
        self.model = model
        self.temperature = temperature
        self.api_key = api_key

    def complete(self, messages: list[dict], timeout: float) -> str | dict:
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "format": "json",
            "options": {"temperature": self.temperature},
        }
        data = _post_json(self.url, payload, self.api_key, timeout)
        try:
            return data["message"]["content"]
        except (KeyError, TypeError, IndexError) as e:
            raise LLMUnavailable(
                f"Unexpected Ollama response shape: {e}"
            ) from e


class OpenAIClient:
    def __init__(
        self,
        url: str,
        model: str,
        temperature: float,
        api_key: str | None = None,
    ) -> None:
        self.url = url
        self.model = model
        self.temperature = temperature
        self.api_key = api_key

    def complete(self, messages: list[dict], timeout: float) -> str | dict:
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "stream": False,
        }
        data = _post_json(self.url, payload, self.api_key, timeout)
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, TypeError, IndexError) as e:
            raise LLMUnavailable(
                f"Unexpected OpenAI-compatible response shape: {e}"
            ) from e


class CallableClient:
    def __init__(self, func: Callable, url: str | None = None) -> None:
        self.func = func
        self.url = url

    def complete(self, messages: list[dict], timeout: float) -> str | dict:
        try:
            return self.func([dict(m) for m in messages])
        except AgentError:
            raise
        except (OSError, http.client.HTTPException) as e:
            if self.url:
                raise LLMUnavailable(
                    f"Cannot reach LLM at {self.url}: {e}"
                ) from e
            raise LLMUnavailable(f"Cannot reach LLM: {e}") from e


def make_client(
    api_format: str,
    llm_url: str,
    model: str,
    temperature: float,
    api_key: str | None,
    llm_caller: Callable | None,
) -> LLMClient:
    if llm_caller is not None:
        return CallableClient(llm_caller, url=llm_url)
    fmt = api_format.lower() if isinstance(api_format, str) else api_format
    if fmt not in API_FORMATS:
        raise ValueError(
            f"Unsupported api_format {api_format!r}; "
            f"expected one of {', '.join(API_FORMATS)}"
        )
    if fmt == "ollama":
        return OllamaClient(llm_url, model, temperature, api_key)
    return OpenAIClient(llm_url, model, temperature, api_key)
