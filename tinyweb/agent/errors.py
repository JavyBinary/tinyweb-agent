from __future__ import annotations


class AgentError(Exception):
    def __init__(self, message: str, *, steps: list | None = None) -> None:
        super().__init__(message)
        self.steps = list(steps or [])


class LLMUnavailable(AgentError):
    pass


class LLMResponseError(AgentError):
    pass


class AgentDeadlineExceeded(AgentError):
    pass
