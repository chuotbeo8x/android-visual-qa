"""Unit tests for Gemini, Claude, OpenAI VLM clients and JSON extractor."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from android_visual_qa.config import VlmConfig
from android_visual_qa.vlm import (
    ClaudeVlmClient,
    GeminiVlmClient,
    OpenAiVlmClient,
    VlmError,
    extract_json_object,
)


class _FakeHttpResponse:
    def __init__(self, payload: dict) -> None:
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *args: object) -> None:
        pass


class TestVlmClients(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.img_path = Path(self._tmp.name) / "shot.png"
        self.img_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_extract_json_object_variants(self) -> None:
        self.assertEqual(extract_json_object('{"a": 1}'), {"a": 1})
        self.assertEqual(
            extract_json_object("Kết quả:\n```json\n{\"action\": \"done\"}\n```\nXong."),
            {"action": "done"},
        )
        self.assertEqual(
            extract_json_object('Intro text {"nested": {"k": "v}"}} trailing'),
            {"nested": {"k": "v}"}},
        )
        with self.assertRaises(VlmError):
            extract_json_object("No json here")

    def test_gemini_uses_header_key_not_url_query(self) -> None:
        cfg = VlmConfig(provider="gemini", model="gemini-2.5-flash", api_key="secret-gem-key")
        client = GeminiVlmClient(cfg)
        captured: dict = {}

        def fake_urlopen(req, timeout=90):
            captured["url"] = req.full_url
            captured["headers"] = dict(req.header_items())
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeHttpResponse(
                {
                    "candidates": [{"content": {"parts": [{"text": '{"action":"done"}'}]}}],
                    "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20},
                }
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = client.complete_vision_json("sys", "usr", [self.img_path])

        self.assertNotIn("secret-gem-key", captured["url"])
        self.assertEqual(captured["headers"].get("X-goog-api-key"), "secret-gem-key")
        self.assertEqual(resp.parsed_json, {"action": "done"})
        self.assertEqual(resp.input_tokens, 100)
        self.assertEqual(resp.output_tokens, 20)

    def test_claude_headers_and_parsing(self) -> None:
        cfg = VlmConfig(provider="claude", model="claude-sonnet-4-5", api_key="secret-ant-key")
        client = ClaudeVlmClient(cfg)
        captured: dict = {}

        def fake_urlopen(req, timeout=90):
            captured["url"] = req.full_url
            captured["headers"] = dict(req.header_items())
            return _FakeHttpResponse(
                {
                    "content": [{"type": "text", "text": '{"overall_status":"pass","issues":[]}'}],
                    "usage": {"input_tokens": 50, "output_tokens": 12},
                }
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = client.complete_vision_json("sys", "usr", [self.img_path])

        self.assertTrue(captured["url"].endswith("/v1/messages"))
        self.assertEqual(captured["headers"].get("X-api-key"), "secret-ant-key")
        self.assertEqual(captured["headers"].get("Anthropic-version"), "2023-06-01")
        self.assertEqual(resp.parsed_json["overall_status"], "pass")

    def test_openai_custom_base_url_and_bearer_auth(self) -> None:
        cfg = VlmConfig(
            provider="openai",
            model="gpt-4o",
            api_key="secret-oa-key",
            base_url="https://proxy.example.com/v1",
        )
        client = OpenAiVlmClient(cfg)
        captured: dict = {}

        def fake_urlopen(req, timeout=90):
            captured["url"] = req.full_url
            captured["headers"] = dict(req.header_items())
            return _FakeHttpResponse(
                {
                    "choices": [{"message": {"content": '{"action":"scroll_down"}'}}],
                    "usage": {"prompt_tokens": 70, "completion_tokens": 10},
                }
            )

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            resp = client.complete_vision_json("sys", "usr", [self.img_path])

        self.assertEqual(captured["url"], "https://proxy.example.com/v1/chat/completions")
        self.assertEqual(captured["headers"].get("Authorization"), "Bearer secret-oa-key")
        self.assertEqual(resp.parsed_json, {"action": "scroll_down"})

    def test_retries_on_http_429(self) -> None:
        cfg = VlmConfig(provider="openai", model="gpt-4o", api_key="k", max_retries=2)
        client = OpenAiVlmClient(cfg)
        attempts = 0

        def fake_urlopen(req, timeout=90):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise urllib.error.HTTPError(
                    req.full_url, 429, "Too Many Requests", hdrs=None, fp=io.BytesIO(b"rate limit")
                )
            return _FakeHttpResponse({"choices": [{"message": {"content": '{"action":"done"}'}}]})

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), mock.patch("time.sleep"):
            resp = client.complete_vision_json("sys", "usr", [self.img_path])

        self.assertEqual(attempts, 2)
        self.assertEqual(resp.parsed_json, {"action": "done"})


if __name__ == "__main__":
    unittest.main()
