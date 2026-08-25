import unittest

from scripts.gemini_cli_modelhub import (
    BridgeConfig,
    _gemini_response,
    _messages,
    _upstream_payload,
)


class GeminiCliModelHubBridgeTests(unittest.TestCase):
    def setUp(self):
        self.config = BridgeConfig(
            api_key="fixture-secret",
            upstream_url="https://gateway.test/v2/crawl",
            model="gemini-3.1-p",
            thinking_budget=2000,
            timeout_seconds=30,
        )

    def test_native_request_becomes_chat_completion_payload(self):
        payload = _upstream_payload(
            {
                "systemInstruction": {"parts": [{"text": "system"}]},
                "contents": [{"role": "user", "parts": [{"text": "write a file"}]}],
                "generationConfig": {
                    "maxOutputTokens": 512,
                    "thinkingConfig": {"includeThoughts": True, "thinkingBudget": 1024},
                },
                "tools": [{
                    "functionDeclarations": [{
                        "name": "write_file",
                        "description": "Write a file",
                        "parametersJsonSchema": {
                            "$schema": "https://json-schema.org/draft/2020-12/schema",
                            "type": "object",
                            "properties": {"file_path": {"type": "string"}},
                            "required": ["file_path"],
                        },
                    }],
                }],
            },
            self.config,
        )

        self.assertEqual(payload["model"], "gemini-3.1-p")
        self.assertEqual(payload["messages"][0], {"role": "system", "content": "system"})
        self.assertEqual(payload["messages"][1], {"role": "user", "content": "write a file"})
        self.assertEqual(payload["max_tokens"], 512)
        self.assertEqual(payload["thinking"], {"include_thoughts": True, "budget_tokens": 1024})
        schema = payload["tools"][0]["function"]["parameters"]
        self.assertEqual(schema["required"], ["file_path"])
        self.assertNotIn("$schema", schema)

    def test_tool_call_and_message_signatures_are_replayed_exactly(self):
        stored_call = {
            "index": 0,
            "id": "upstream-call",
            "type": "function",
            "function": {"name": "write_file", "arguments": '{"file_path":"x"}'},
            "signature": "tool-signature",
        }
        messages = _messages(
            {
                "contents": [
                    {"role": "user", "parts": [{"text": "write"}]},
                    {
                        "role": "model",
                        "parts": [{
                            "functionCall": {
                                "id": "cli-rewritten-id",
                                "name": "write_file",
                                "args": {"file_path": "x"},
                            },
                            "thoughtSignature": "cli-round-trip",
                        }],
                    },
                    {
                        "role": "user",
                        "parts": [{
                            "functionResponse": {
                                "id": "cli-rewritten-id",
                                "name": "write_file",
                                "response": {"output": "ok"},
                            }
                        }],
                    },
                ]
            },
            {
                "write_file": {
                    "message_signature": "message-signature",
                    "tool_call": stored_call,
                }
            },
        )

        self.assertEqual(messages[1]["signature"], "message-signature")
        self.assertEqual(messages[1]["tool_calls"], [stored_call])
        self.assertEqual(messages[2]["role"], "function")
        self.assertEqual(messages[2]["name"], "write_file")

    def test_chat_tool_call_becomes_native_function_call(self):
        response = _gemini_response(
            {
                "model": "deployment-gemini-3.1-p",
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": None,
                        "signature": "message-signature",
                        "tool_calls": [{
                            "id": "call-1",
                            "type": "function",
                            "signature": "tool-signature",
                            "function": {
                                "name": "write_file",
                                "arguments": '{"file_path":"x"}',
                            },
                        }],
                    },
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
            },
            "gemini-3.1-p",
        )

        part = response["candidates"][0]["content"]["parts"][0]
        self.assertEqual(part["functionCall"]["name"], "write_file")
        self.assertEqual(part["functionCall"]["args"], {"file_path": "x"})
        self.assertEqual(part["thoughtSignature"], "tool-signature")


if __name__ == "__main__":
    unittest.main()
