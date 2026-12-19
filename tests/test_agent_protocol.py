import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _helpers

import json
import unittest

from tinyweb.http import Response
from tinyweb.agent import (
    LLMResponseError,
    extract_json_object,
    validate_action,
    parse_llm_output,
)
from tinyweb.agent.protocol import (
    decode_response_body,
    truncate_for_llm,
    split_path_and_query,
    _query_value,
    MAX_RESULT_CHARS,
)


class TestParsing(unittest.TestCase):
    def test_extract_plain_fenced_think_and_noise(self):
        target = {"action": "final_answer", "answer": "ok"}
        variants = [
            json.dumps(target),
            "```json\n" + json.dumps(target) + "\n```",
            "```\n" + json.dumps(target) + "\n```",
            "<think>reasoning here</think>\n" + json.dumps(target),
            "Sure! " + json.dumps(target) + " hope it helps",
        ]
        for raw in variants:
            with self.subTest(raw=raw):
                self.assertEqual(extract_json_object(raw), target)

    def test_extract_errors(self):
        for raw in ("not json", "[1,2]", None):
            with self.subTest(raw=raw):
                with self.assertRaises(LLMResponseError):
                    extract_json_object(raw)

    def test_validate_action_normalizes(self):
        action = validate_action({
            "action": "call_route",
            "method": "get",
            "path": "/api/tasks?done=false",
            "reason": "list",
        })
        self.assertEqual(action["method"], "GET")
        self.assertEqual(action["path"], "/api/tasks")
        self.assertEqual(action["query"], {"done": "false"})
        self.assertEqual(action["reason"], "list")

        action = validate_action({
            "action": "call_route",
            "method": "GET",
            "path": "/api/tasks?done=1&x=2",
            "query": {"done": False},
        })
        self.assertEqual(action["path"], "/api/tasks")
        self.assertEqual(action["query"], {"done": "false", "x": "2"})

        action = validate_action({"answer": "done"})
        self.assertEqual(
            action, {"action": "final_answer", "answer": "done"}
        )

        action = validate_action({
            "action": "final_answer",
            "answer": {"x": 1},
        })
        self.assertEqual(action["action"], "final_answer")
        self.assertIsInstance(action["answer"], str)
        self.assertEqual(json.loads(action["answer"]), {"x": 1})

        action = validate_action({"method": "POST", "path": "/api/tasks"})
        self.assertEqual(action["action"], "call_route")
        self.assertEqual(action["method"], "POST")
        self.assertEqual(action["path"], "/api/tasks")
        self.assertEqual(action["query"], {})
        self.assertIsNone(action["body"])

    def test_validate_action_errors(self):
        cases = [
            {"action": "dance"},
            {"action": "call_route", "method": "TRACE", "path": "/x"},
            {"action": "call_route", "method": "GET", "path": "x"},
            {"action": "call_route", "method": "GET", "path": "/api/tasks/{id}"},
            {"action": "call_route", "method": "GET", "path": "/x", "query": ["a"]},
            {"action": "final_answer"},
        ]
        for obj in cases:
            with self.subTest(obj=obj):
                with self.assertRaises(LLMResponseError):
                    validate_action(obj)

    def test_stringified_body_is_parsed(self):
        action = validate_action({
            "action": "call_route",
            "method": "POST",
            "path": "/api/tasks",
            "body": '{"title": "X"}',
        })
        self.assertEqual(action["body"], {"title": "X"})

        action = validate_action({
            "action": "call_route",
            "method": "PUT",
            "path": "/api/tasks/1",
            "body": ' [1, 2] ',
        })
        self.assertEqual(action["body"], [1, 2])

    def test_plain_string_body_kept(self):
        action = validate_action({
            "action": "call_route",
            "method": "POST",
            "path": "/api/tasks",
            "body": "hello",
        })
        self.assertEqual(action["body"], "hello")

    def test_invalid_stringified_body_kept_as_string(self):
        for raw in ('{"title": broken', "[1, 2"):
            with self.subTest(raw=raw):
                action = validate_action({
                    "action": "call_route",
                    "method": "POST",
                    "path": "/api/tasks",
                    "body": raw,
                })
                self.assertEqual(action["body"], raw)

    def test_parse_llm_output_accepts_dict_and_string(self):
        expected = {"action": "final_answer", "answer": "ok"}
        self.assertEqual(parse_llm_output(expected), expected)
        self.assertEqual(
            parse_llm_output(json.dumps(expected)),
            expected,
        )

    def test_split_and_query_values(self):
        self.assertEqual(
            split_path_and_query("/x?a=1&b="),
            ("/x", {"a": "1", "b": ""}),
        )
        self.assertEqual(_query_value(True), "true")
        self.assertEqual(_query_value(False), "false")
        self.assertEqual(_query_value(None), "")
        self.assertEqual(_query_value({"a": "б"}), '{"a": "б"}')
        self.assertEqual(_query_value(5), "5")

    def test_decode_response_body_variants(self):
        self.assertIsNone(decode_response_body(Response(b"")))
        self.assertEqual(
            decode_response_body(Response(b'{"a": 1}')),
            {"a": 1},
        )
        self.assertEqual(
            decode_response_body(Response(b"plain text")),
            "plain text",
        )

    def test_truncate_for_llm(self):
        short = truncate_for_llm({"a": 1})
        self.assertEqual(short, '{"a": 1}')
        payload = {"a": "x" * 50}
        full = json.dumps(payload, ensure_ascii=False)
        expected = full[:10] + f"... [truncated, {len(full)} chars total]"
        self.assertEqual(truncate_for_llm(payload, limit=10), expected)
        self.assertGreater(MAX_RESULT_CHARS, 0)


if __name__ == "__main__":
    unittest.main()
