import json
from pathlib import Path
import tempfile
import unittest

from arena_authoring.services.token_usage import aggregate_usage, export_token_usage


class TokenUsageTests(unittest.TestCase):
    def export(self, events):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "attempt-test.jsonl"
            log.write_text("plain output\n" + "\n".join(json.dumps(e) for e in events), encoding="utf-8")
            result = export_token_usage(log, attempt_id="test")
            self.assertEqual(result.name, "attempt-test.usage.json")
            return json.loads(result.read_text(encoding="utf-8"))

    def test_summary_replaces_messages_and_retries_accumulate(self):
        result = self.export([
            {"type": "assistant", "message": {"usage": {"input_tokens": 10, "output_tokens": 2}}},
            {"type": "result", "usage": {"input_tokens": 30, "output_tokens": 4}},
            {"type": "arena_retry"},
            {"type": "result", "usage": {"input_tokens": 20, "output_tokens": 3}},
        ])
        self.assertEqual(result["totals"]["total_tokens"], 57)
        self.assertEqual(len(result["records"]), 2)

    def test_acp_turns_and_cache_counts(self):
        result = self.export([
            {"type": "acp_session_update", "update": {"sessionUpdate": "usage_update", "used": 9000}},
            {"type": "acp_turn_complete", "usage": {"inputTokens": 100, "outputTokens": 20, "totalTokens": 120, "cachedReadTokens": 80}},
            {"type": "acp_turn_complete", "usage": {"inputTokens": 200, "outputTokens": 30, "totalTokens": 230, "cachedReadTokens": 150}},
        ])
        self.assertEqual(result["totals"]["total_tokens"], 350)
        self.assertEqual(result["totals"]["cached_input_tokens"], 230)

    def test_unavailable_is_not_zero_and_invalid_counts_are_ignored(self):
        result = self.export([{"type": "result", "usage": {"input_tokens": True, "output_tokens": -1}}])
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["totals"]["total_tokens"])

    def test_failed_turn_keeps_reported_usage_without_final_result(self):
        result = self.export([{"type": "assistant", "message": {"usage": {"input_tokens": 10, "output_tokens": 2}}}])
        self.assertEqual(result["totals"]["total_tokens"], 12)

    def test_zcode_terminal_trace_usage(self):
        result = self.export([{
            "type": "arena_zcode_trace", "event": "turn.completed",
            "usage": json.dumps({"prompt_tokens": 10, "completion_tokens": 3}),
        }])
        self.assertEqual(result["totals"]["total_tokens"], 13)

    def test_missing_provider_usage_gets_labeled_local_estimate(self):
        result = self.export([
            {"type": "arena_user_message", "content": "Build breakfast table"},
            {
                "type": "acp_session_update",
                "update": {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": "需要先创建场景"},
                },
            },
            {
                "type": "acp_session_update",
                "update": {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "Done"},
                },
            },
        ])

        self.assertEqual(result["status"], "estimated")
        self.assertTrue(result["estimation"]["lower_bound"])
        self.assertGreater(result["totals"]["total_tokens"], 0)

    def test_game_aggregate_marks_reported_and_estimated_attempts_mixed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reported = root / "reported.usage.json"
            estimated = root / "estimated.usage.json"
            reported.write_text(json.dumps({
                "attempt_id": "reported",
                "status": "reported",
                "totals": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
            }), encoding="utf-8")
            estimated.write_text(json.dumps({
                "attempt_id": "estimated",
                "status": "estimated",
                "totals": {"input_tokens": 8, "output_tokens": 3, "total_tokens": 11},
            }), encoding="utf-8")

            result = aggregate_usage([reported, estimated])

        self.assertEqual(result["status"], "mixed")
        self.assertEqual(result["totals"]["total_tokens"], 23)

    def test_gpt6_registered_for_evaluation_and_authoring(self):
        from app.config import get_harness_spec
        from arena_authoring.config import AUTHORING_ADAPTER_SPECS

        self.assertIn("gpt-6-astra", get_harness_spec("codex+gpt-6-astra").args_template)
        specs = {spec.id: spec for spec in AUTHORING_ADAPTER_SPECS}
        self.assertEqual(specs["codex+gpt-6-astra"].acp_model_id, "gpt-6-astra")
        self.assertFalse(any(name.startswith("codex-acp+") for name in specs))
        from arena_authoring.services.authoring_adapters import get_authoring_adapter_spec
        legacy = get_authoring_adapter_spec("codex-acp+gpt-6-astra")
        self.assertEqual(legacy.acp_model_id, "gpt-6-astra")

    def test_mimo_turn_usage_is_collected_from_its_trace(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "attempt-mimo.jsonl"
            log.write_text("\n".join([
                json.dumps({"type": "arena_mimo_trace", "event": "ui", "kind": "text"}),
                json.dumps({
                    "type": "arena_mimo_trace",
                    "event": "turn.completed",
                    "usage": {"input_tokens": 120, "output_tokens": 30},
                }),
            ]) + "\n", encoding="utf-8")
            destination = export_token_usage(log, attempt_id="attempt-mimo", round_position=1)
            payload = json.loads(destination.read_text(encoding="utf-8"))

        self.assertEqual(payload["status"], "reported")
        self.assertEqual(payload["totals"]["input_tokens"], 120)
        self.assertEqual(payload["totals"]["output_tokens"], 30)
