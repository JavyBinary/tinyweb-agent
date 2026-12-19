import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _helpers

import json
import unittest

from _helpers import (
    make_todo_app,
    make_request,
    body_json,
    FakeLLM,
    FakeClock,
)
from tinyweb.agent import (
    AgentDispatcher,
    LLMUnavailable,
    BLOCKED,
)


class TestAgentLoop(unittest.TestCase):
    def _enable(self, replies, **kwargs):
        app, store = make_todo_app()
        fake = FakeLLM(replies)
        app.enable_agent(llm_caller=fake, **kwargs)
        return app, store, fake

    def test_three_step_chain(self):
        replies = [
            {
                "action": "call_route",
                "method": "GET",
                "path": "/api/tasks",
                "query": {"done": "false"},
                "reason": "list open tasks",
            },
            {
                "action": "call_route",
                "method": "PUT",
                "path": "/api/tasks/1",
                "body": {"done": True},
                "reason": "close the first open task",
            },
            {
                "action": "call_route",
                "method": "POST",
                "path": "/api/tasks",
                "body": {"title": "Купить хлеб"},
                "reason": "add the new task",
            },
            {"action": "final_answer", "answer": "Готово"},
        ]
        app, store, fake = self._enable(replies)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "сделай задачу"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(len(data["steps"]), 3)
        self.assertEqual(
            [step["status"] for step in data["steps"]],
            [200, 200, 201],
        )
        self.assertEqual(data["stopped_reason"], "final_answer")
        self.assertEqual(data["answer"], "Готово")

        task1 = next(t for t in store["tasks"] if t["id"] == 1)
        self.assertTrue(task1["done"])
        task4 = next(t for t in store["tasks"] if t["id"] == 4)
        self.assertEqual(task4["title"], "Купить хлеб")

        system_prompt = fake.calls[0][0]["content"]
        self.assertIn("/api/tasks/{id}", system_prompt)
        self.assertNotIn("/agent", system_prompt)
        self.assertNotIn("Delete ALL tasks", system_prompt)
        self.assertIn(
            "Step 1 result: GET /api/tasks -> HTTP 200",
            fake.calls[1][-1]["content"],
        )

    def test_blocked_by_policy(self):
        replies = [
            {
                "action": "call_route",
                "method": "DELETE",
                "path": "/api/tasks",
                "reason": "clear everything",
            },
            {"action": "final_answer", "answer": "Нельзя"},
        ]
        app, store, fake = self._enable(replies)
        result = app.agent.run("удали всё")
        self.assertEqual(result["steps"][0]["status"], BLOCKED)
        self.assertEqual(len(store["tasks"]), 3)
        self.assertIn("FORBIDDEN", fake.calls[1][-1]["content"])

    def test_recursion_guard(self):
        replies = [
            {
                "action": "call_route",
                "method": "POST",
                "path": "/agent",
                "body": {"prompt": "loop"},
                "reason": "recurse",
            },
            {"action": "final_answer", "answer": "stop"},
        ]
        app, _, fake = self._enable(replies)
        result = app.agent.run("loop")
        self.assertEqual(result["steps"][0]["status"], BLOCKED)
        self.assertEqual(len(fake.calls), 2)

    def test_recovers_from_bad_json(self):
        good = json.dumps({"action": "final_answer", "answer": "recovered"})
        replies = ["Sure, here it is", "```json\n" + good + "\n```"]
        app, _, fake = self._enable(replies)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(data["steps"], [])
        self.assertEqual(data["answer"], "recovered")
        self.assertEqual(len(fake.calls), 2)
        self.assertTrue(
            fake.calls[1][-1]["content"].startswith(
                "Your previous reply could not be used"
            )
        )

    def test_bad_json_three_times_gives_502(self):
        replies = ["bad one", "bad two", "bad three"]
        app, _, fake = self._enable(replies)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 502)
        self.assertEqual(
            body_json(resp)["error"], "LLM returned invalid output"
        )
        self.assertEqual(len(fake.calls), 3)

    def test_max_steps_with_final(self):
        get_action = {
            "action": "call_route",
            "method": "GET",
            "path": "/api/tasks",
            "reason": "list",
        }
        app, _, fake = self._enable(
            [get_action, get_action, {"action": "final_answer", "answer": "partial"}],
            max_steps=2,
        )
        result = app.agent.run("hi")
        self.assertEqual(result["stopped_reason"], "max_steps")
        self.assertEqual(len(result["steps"]), 2)
        self.assertEqual(result["answer"], "partial")
        self.assertIn(
            "Route call limit (2) reached",
            fake.calls[2][-1]["content"],
        )

    def test_max_steps_fallback_answer(self):
        get_action = {
            "action": "call_route",
            "method": "GET",
            "path": "/api/tasks",
            "reason": "list",
        }
        app, _, fake = self._enable([get_action, get_action], max_steps=1)
        result = app.agent.run("hi")
        self.assertIn("лимит шагов (1)", result["answer"])
        self.assertEqual(result["stopped_reason"], "max_steps")

    def test_unknown_route_is_404_step(self):
        replies = [
            {
                "action": "call_route",
                "method": "GET",
                "path": "/api/nope",
                "reason": "try",
            },
            {"action": "final_answer", "answer": "done"},
        ]
        app, _, _ = self._enable(replies)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(data["steps"][0]["status"], 404)

    def test_llm_unavailable_from_caller(self):
        app, _, _ = self._enable([ConnectionError("refused")])
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 503)
        self.assertEqual(body_json(resp)["error"], "LLM unavailable")

        get_action = {
            "action": "call_route",
            "method": "GET",
            "path": "/api/tasks",
            "reason": "list",
        }
        app2, _, _ = self._enable([get_action, TimeoutError("timed out")])
        resp2 = app2.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp2.status, 503)
        self.assertEqual(len(body_json(resp2)["steps"]), 1)

    def test_catalog_built_per_request(self):
        app, _, fake = self._enable([
            {"action": "final_answer", "answer": "ok"}
        ])

        @app.get("/api/extra")
        def extra(request):
            """Extra route."""
            return {"ok": True}

        app.agent.run("hi")
        system_prompt = fake.calls[0][0]["content"]
        self.assertIn("/api/extra", system_prompt)
        self.assertIn("Extra route.", system_prompt)

    def test_stringified_body_end_to_end(self):
        replies = [
            {
                "action": "call_route",
                "method": "POST",
                "path": "/api/tasks",
                "body": '{"title": "Из строки"}',
                "reason": "create task",
            },
            {"action": "final_answer", "answer": "Создано"},
        ]
        app, store, _ = self._enable(replies)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "создай"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(data["steps"][0]["status"], 201)
        self.assertEqual(data["steps"][0]["body"], {"title": "Из строки"})
        self.assertEqual(data["steps"][0]["result"]["title"], "Из строки")
        self.assertEqual(store["tasks"][-1]["title"], "Из строки")

    def test_deadline_stops_loop(self):
        app, store = make_todo_app()
        clock = FakeClock()
        fake = FakeLLM([
            {
                "action": "call_route",
                "method": "GET",
                "path": "/api/tasks",
                "reason": "list",
            }
        ])

        def caller(messages):
            clock.advance(6)
            return fake(messages)

        dispatcher = AgentDispatcher(
            app,
            llm_caller=caller,
            deadline_s=5,
            clock=clock,
        )
        resp = dispatcher.handle_request(
            make_request("POST", "/agent", body={"prompt": "list"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(data["stopped_reason"], "deadline")
        self.assertEqual(len(data["steps"]), 1)
        self.assertEqual(data["steps"][0]["status"], 200)
        self.assertIn("Превышено время выполнения (5 с)", data["answer"])
        self.assertEqual(len(fake.calls), 1)

    def test_deadline_before_first_call(self):
        app, _ = make_todo_app()
        fake = FakeLLM([])
        app.enable_agent(llm_caller=fake, deadline_s=0)
        resp = app.handle(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(data["stopped_reason"], "deadline")
        self.assertEqual(data["steps"], [])
        self.assertIn("Превышено время выполнения (0 с)", data["answer"])
        self.assertEqual(fake.calls, [])

    def test_per_call_timeout_shrinks(self):
        app, _ = make_todo_app()
        clock = FakeClock(100.0)
        seen_timeouts = []

        class RecordingClient:
            def __init__(self):
                self.calls = 0

            def complete(self, messages, timeout):
                seen_timeouts.append(timeout)
                self.calls += 1
                if self.calls == 1:
                    clock.advance(30)
                    return {
                        "action": "call_route",
                        "method": "GET",
                        "path": "/api/tasks",
                        "reason": "list",
                    }
                return {"action": "final_answer", "answer": "done"}

        dispatcher = AgentDispatcher(
            app,
            deadline_s=50.0,
            clock=clock,
            timeout=120.0,
        )
        dispatcher.client = RecordingClient()
        result = dispatcher.run("hi")
        self.assertEqual(result["answer"], "done")
        self.assertEqual(result["stopped_reason"], "final_answer")
        self.assertEqual(len(seen_timeouts), 2)
        self.assertLessEqual(seen_timeouts[0], 50.0)
        self.assertLessEqual(seen_timeouts[1], 20.0)
        self.assertAlmostEqual(seen_timeouts[0], 50.0)
        self.assertAlmostEqual(seen_timeouts[1], 20.0)

    def test_deadline_none_means_unlimited(self):
        app, _ = make_todo_app()
        clock = FakeClock(0.0)
        seen_timeouts = []

        class RecordingClient:
            def complete(self, messages, timeout):
                seen_timeouts.append(timeout)
                clock.advance(10000)
                return {"action": "final_answer", "answer": "ok"}

        dispatcher = AgentDispatcher(
            app,
            deadline_s=None,
            clock=clock,
            timeout=42.0,
        )
        dispatcher.client = RecordingClient()
        result = dispatcher.run("hi")
        self.assertEqual(result["answer"], "ok")
        self.assertEqual(result["stopped_reason"], "final_answer")
        self.assertEqual(seen_timeouts, [42.0])

    def test_deadline_converts_unavailable_after_deadline(self):
        app, _ = make_todo_app()
        clock = FakeClock(0.0)

        class SlowFailingClient:
            def complete(self, messages, timeout):
                clock.advance(10)
                raise LLMUnavailable("timeout")

        dispatcher = AgentDispatcher(
            app,
            deadline_s=5.0,
            clock=clock,
        )
        dispatcher.client = SlowFailingClient()
        resp = dispatcher.handle_request(
            make_request("POST", "/agent", body={"prompt": "hi"})
        )
        self.assertEqual(resp.status, 200)
        data = body_json(resp)
        self.assertEqual(data["stopped_reason"], "deadline")
        self.assertEqual(data["steps"], [])
        self.assertIn("Превышено время выполнения (5.0 с)", data["answer"])


if __name__ == "__main__":
    unittest.main()
