"""VLM client factory."""

from __future__ import annotations

from ..config import VlmConfig
from .base import VlmClient, VlmError, VlmResponse, extract_json_object
from .claude import ClaudeVlmClient
from .gemini import GeminiVlmClient
from .mock import MockVlmClient
from .openai import OpenAiVlmClient

__all__ = [
    "VlmClient",
    "VlmError",
    "VlmResponse",
    "GeminiVlmClient",
    "ClaudeVlmClient",
    "OpenAiVlmClient",
    "MockVlmClient",
    "create_vlm_client",
    "extract_json_object",
]


def create_vlm_client(config: VlmConfig) -> VlmClient:
    """Instantiate the concrete VLM client matching `config.provider`."""
    provider = config.provider.lower()
    if provider == "gemini":
        return GeminiVlmClient(config)
    if provider == "claude":
        return ClaudeVlmClient(config)
    if provider == "openai":
        return OpenAiVlmClient(config)
    if provider == "mock":
        return MockVlmClient(config)
    raise VlmError(f"Provider VLM chưa hỗ trợ: {config.provider}")
