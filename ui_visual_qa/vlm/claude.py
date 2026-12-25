"""Anthropic Claude Vision API client."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..config import VlmConfig
from .base import VlmClient, VlmError, VlmResponse, encode_image_base64, extract_json_object

ANTHROPIC_VERSION = "2023-06-01"


class ClaudeVlmClient(VlmClient):
    """Calls Anthropic Messages API with vision inputs."""

    def __init__(self, config: VlmConfig) -> None:
        super().__init__(config)
        if not self.config.api_key:
            raise VlmError("Thiếu ANTHROPIC_API_KEY cho provider 'claude'.")

    def complete_vision_json(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
        model_override: str | None = None,
    ) -> VlmResponse:
        model = model_override or self.config.model
        url = f"{self.config.base_url}/v1/messages"

        content: list[dict[str, Any]] = []
        for img_path in image_paths:
            mime, b64 = encode_image_base64(img_path)
            content.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": mime, "data": b64},
                }
            )
        content.append({"type": "text", "text": user_prompt})

        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": 2048,
            "temperature": 0.1,
            "system": system_prompt,
            "messages": [{"role": "user", "content": content}],
        }
        headers = {
            "x-api-key": self.config.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
        }

        t0 = time.monotonic()
        data = self._http_post_json(url, headers, payload)
        latency_ms = int((time.monotonic() - t0) * 1000)

        blocks = data.get("content") or []
        text = "".join(
            str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )
        usage = data.get("usage") or {}
        parsed = extract_json_object(text)
        return VlmResponse(
            text=text,
            parsed_json=parsed,
            provider="claude",
            model=model,
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            latency_ms=latency_ms,
        )
