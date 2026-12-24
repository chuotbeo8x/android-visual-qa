"""OpenAI-compatible Vision API client (supports OPENAI_BASE_URL)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..config import VlmConfig
from .base import VlmClient, VlmError, VlmResponse, encode_image_base64, extract_json_object


class OpenAiVlmClient(VlmClient):
    """Calls OpenAI /v1/chat/completions (or any OpenAI-compatible proxy/vLLM/OpenRouter)."""

    def __init__(self, config: VlmConfig) -> None:
        super().__init__(config)
        if not self.config.api_key:
            raise VlmError("Thiếu OPENAI_API_KEY cho provider 'openai'.")

    def complete_vision_json(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
        model_override: str | None = None,
    ) -> VlmResponse:
        model = model_override or self.config.model
        url = f"{self.config.base_url}/chat/completions"

        user_content: list[dict[str, Any]] = []
        for img_path in image_paths:
            mime, b64 = encode_image_base64(img_path)
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                }
            )
        user_content.append({"type": "text", "text": user_prompt})

        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
        headers = {"Authorization": f"Bearer {self.config.api_key}"}

        t0 = time.monotonic()
        data = self._http_post_json(url, headers, payload)
        latency_ms = int((time.monotonic() - t0) * 1000)

        choices = data.get("choices") or []
        if not choices:
            raise VlmError(f"OpenAI không trả về choices nào: {str(data)[:300]}")
        message = choices[0].get("message") or {}
        content = message.get("content", "")
        if isinstance(content, list):
            text = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        else:
            text = str(content)

        usage = data.get("usage") or {}
        parsed = extract_json_object(text)
        return VlmResponse(
            text=text,
            parsed_json=parsed,
            provider="openai",
            model=model,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=latency_ms,
        )
