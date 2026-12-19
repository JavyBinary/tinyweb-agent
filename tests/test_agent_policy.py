import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _helpers

import unittest

from tinyweb.routing import Router
from tinyweb.agent import AgentPolicy


class TestAgentPolicy(unittest.TestCase):
    def test_blocked_route(self):
        router = Router()
        router.add("DELETE", "/api/tasks", lambda request: None, allow_agent=False)
        router.add("GET", "/api/tasks", lambda request: None)
        policy = AgentPolicy(router, "/agent")
        self.assertTrue(policy.is_blocked("DELETE", "/api/tasks"))
        self.assertFalse(policy.is_blocked("GET", "/api/tasks"))

    def test_endpoint_guard(self):
        router = Router()
        policy = AgentPolicy(router, "/agent")
        self.assertTrue(policy.is_blocked("POST", "/agent"))
        self.assertTrue(policy.is_blocked("POST", "/agent/"))

    def test_unknown_route_not_blocked(self):
        router = Router()
        policy = AgentPolicy(router, "/agent")
        self.assertFalse(policy.is_blocked("GET", "/api/nope"))

    def test_method_not_allowed_not_blocked(self):
        router = Router()
        router.add("GET", "/api/tasks", lambda request: None)
        policy = AgentPolicy(router, "/agent")
        self.assertFalse(policy.is_blocked("POST", "/api/tasks"))

    def test_catalog_excludes_blocked_and_endpoint(self):
        router = Router()

        def handler(request):
            """Allowed route."""
            return None

        router.add("GET", "/api/tasks", handler)
        router.add(
            "DELETE",
            "/api/tasks",
            handler,
            allow_agent=False,
            description="Delete ALL tasks.",
        )
        router.add(
            "POST",
            "/agent",
            handler,
            allow_agent=True,
            description="Agent endpoint.",
        )
        policy = AgentPolicy(router, "/agent")
        catalog = policy.catalog()
        self.assertEqual(len(catalog), 1)
        self.assertEqual(catalog[0]["method"], "GET")
        self.assertEqual(catalog[0]["path"], "/api/tasks")


if __name__ == "__main__":
    unittest.main()
