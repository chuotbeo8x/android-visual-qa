"""Google Gemini Vision API client (uses x-goog-api-key header)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..config import VlmConfig
from .base import VlmClient, VlmError, VlmResponse, encode_image_base64, extract_json_object


class GeminiVlmClient(VlmClient):
    """Calls Gemini generateContent REST API using header authentication."""

    def __init__(self, config: VlmConfig) -> None:
        super().__init__(config)
        if not self.config.api_key:
            raise VlmError(
                "Thiếu GEMINI_API_KEY (hoặc GOOGLE_API_KEY) cho provider 'gemini'."
            )

    def complete_vision_json(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
        model_override: str | None = None,
    ) -> VlmResponse:
        model = model_override or self.config.model
        url = f"{self.config.base_url}/v1beta/models/{model}:generateContent"

        parts: list[dict[str, Any]] = []
        for img_path in image_paths:
            mime, b64 = encode_image_base64(img_path)
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})
        parts.append({"text": user_prompt})

        payload: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.1,
            },
        }
        headers = {"x-goog-api-key": self.config.api_key}

        t0 = time.monotonic()
        data = self._http_post_json(url, headers, payload)
        latency_ms = int((time.monotonic() - t0) * 1000)

        candidates = data.get("candidates") or []
        if not candidates:
            raise VlmError(f"Gemini không trả về candidate nào: {str(data)[:300]}")
        content_parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(str(p.get("text", "")) for p in content_parts if "text" in p)

        usage = data.get("usageMetadata") or {}
        parsed = extract_json_object(text)
        return VlmResponse(
            text=text,
            parsed_json=parsed,
            provider="gemini",
            model=model,
            input_tokens=int(usage.get("promptTokenCount") or 0),
            output_tokens=int(usage.get("candidatesTokenCount") or 0),
            latency_ms=latency_ms,
        )
