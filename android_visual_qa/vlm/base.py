"""Base VLM client interface, JSON extraction, and stdlib HTTP retry helper."""

from __future__ import annotations

import base64
import json
import mimetypes
import re
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import VlmConfig

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


class VlmError(RuntimeError):
    """Raised when a Vision LLM API call fails or returns invalid JSON."""


@dataclass
class VlmResponse:
    text: str
    parsed_json: dict[str, Any]
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0


def encode_image_base64(image_path: Path) -> tuple[str, str]:
    """Return (mime_type, base64_ascii_string) for an image path."""
    mime, _ = mimetypes.guess_type(str(image_path))
    if not mime or not mime.startswith("image/"):
        mime = "image/png"
    raw = Path(image_path).read_bytes()
    return (mime, base64.b64encode(raw).decode("ascii"))


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract the first valid JSON object from raw or markdown-fenced model output."""
    if not text or not text.strip():
        raise VlmError("Phản hồi VLM rỗng, không có JSON.")

    cleaned = text.strip()

    # 1. Direct parse
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    # 2. Markdown code fence
    for match in _FENCE_RE.finditer(cleaned):
        candidate = match.group(1).strip()
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue

    # 3. Balanced outermost braces scan
    start = cleaned.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escape = False
        for idx in range(start, len(cleaned)):
            ch = cleaned[idx]
            if escape:
                escape = False
                continue
            if ch == "\\" and in_str:
                escape = True
                continue
            if ch == '"':
                in_str = not in_str
                continue
            if in_str:
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = cleaned[start : idx + 1]
                    try:
                        obj = json.loads(candidate)
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        break
        start = cleaned.find("{", start + 1)

    raise VlmError(f"Không tách được JSON hợp lệ từ phản hồi VLM: {cleaned[:300]}")


class VlmClient(ABC):
    """Abstract Vision-Language Model client."""

    def __init__(self, config: VlmConfig) -> None:
        self.config = config

    @abstractmethod
    def complete_vision_json(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
        model_override: str | None = None,
    ) -> VlmResponse:
        """Send prompts + images to the VLM and return parsed JSON response."""

    def _http_post_json(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """POST JSON using stdlib urllib with exponential backoff retries."""
        body = json.dumps(payload).encode("utf-8")
        req_headers = {"Content-Type": "application/json", **headers}
        attempts = max(1, self.config.max_retries)
        last_err: Exception | None = None

        for attempt in range(attempts):
            req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=self.config.timeout_sec) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        raise VlmError(f"API {self.config.provider} trả về JSON không phải object.")
                    return data
            except urllib.error.HTTPError as exc:
                err_body = ""
                try:
                    err_body = exc.read().decode("utf-8", errors="replace")[:400]
                except Exception:
                    pass
                # Never echo API key if a proxy ever reflected it back.
                if self.config.api_key and self.config.api_key in err_body:
                    err_body = err_body.replace(self.config.api_key, "***")
                last_err = VlmError(
                    f"API {self.config.provider} trả lỗi HTTP {exc.code}: {err_body}"
                )
                if exc.code in _RETRYABLE_STATUS and attempt + 1 < attempts:
                    time.sleep(min(8.0, 1.5 * (2**attempt)))
                    continue
                raise last_err from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last_err = VlmError(f"Lỗi mạng khi gọi {self.config.provider}: {exc}")
                if attempt + 1 < attempts:
                    time.sleep(min(8.0, 1.5 * (2**attempt)))
                    continue
                raise last_err from exc
            except json.JSONDecodeError as exc:
                raise VlmError(f"Phản hồi từ {self.config.provider} không phải JSON hợp lệ.") from exc

        raise last_err or VlmError(f"Gọi API {self.config.provider} thất bại.")
