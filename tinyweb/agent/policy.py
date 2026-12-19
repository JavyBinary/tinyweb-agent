from __future__ import annotations

from ..routing import NotFound, MethodNotAllowed, normalize_path

BLOCKED = "blocked_by_policy"


class AgentPolicy:
    def __init__(self, router, endpoint: str) -> None:
        self.router = router
        self.endpoint = normalize_path(endpoint)

    def is_blocked(self, method: str, path: str) -> bool:
        npath = normalize_path(path)
        if npath == self.endpoint:
            return True
        try:
            route, _ = self.router.resolve_route(method, npath)
        except (NotFound, MethodNotAllowed):
            return False
        return not route.allow_agent

    def catalog(self) -> list[dict]:
        return [
            r for r in self.router.get_agent_routes()
            if normalize_path(r["path"]) != self.endpoint
        ]
