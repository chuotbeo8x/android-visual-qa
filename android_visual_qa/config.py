"""Configuration dataclasses and environment-based provider detection."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

TOOL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CHECKLIST_PATH = TOOL_ROOT / "checklists" / "default.md"

DEFAULT_PACKAGE = "com.example.app"
DEFAULT_ACTIVITY = ""

DEFAULT_MISSION = (
    "Khám phá các màn hình chính của ứng dụng Android mục tiêu. "
    "Nếu gặp màn hình bắt đầu/đăng nhập, hãy chọn chế độ 'Dùng thử' / 'Xem mẫu' / 'Bỏ qua' "
    "(không bấm đăng nhập Google, OTP, Captcha hay thanh toán thật). "
    "Sau đó lần lượt đi qua các tab/màn hình chính, mở thử 1–2 màn con hoặc biểu mẫu rồi quay lại bằng Back. "
    "Tránh bấm các nút nguy hiểm như xoá dữ liệu, xoá tài khoản, đăng xuất, gọi khẩn cấp hoặc gửi tin nhắn thật."
)

DEFAULT_MODELS: dict[str, str] = {
    "gemini": "gemini-2.5-flash",
    "claude": "claude-sonnet-4-5",
    "openai": "gpt-4o",
    "mock": "mock-vlm-1",
}

PROVIDER_ENV_VARS: dict[str, tuple[str, ...]] = {
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "claude": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "mock": (),
}

SUPPORTED_PROVIDERS = ("gemini", "claude", "openai", "mock")


def detect_provider(explicit: str | None = None) -> str:
    """Resolve VLM provider from CLI arg, VLM_PROVIDER env var, or API keys."""
    if explicit:
        normalized = explicit.strip().lower()
        if normalized not in SUPPORTED_PROVIDERS:
            raise ValueError(
                f"Provider không hợp lệ: {explicit!r}. "
                f"Chọn một trong: {', '.join(SUPPORTED_PROVIDERS)}"
            )
        return normalized

    env_provider = os.environ.get("VLM_PROVIDER", "").strip().lower()
    if env_provider:
        if env_provider not in SUPPORTED_PROVIDERS:
            raise ValueError(
                f"VLM_PROVIDER không hợp lệ: {env_provider!r}. "
                f"Chọn một trong: {', '.join(SUPPORTED_PROVIDERS)}"
            )
        return env_provider

    for provider in ("gemini", "claude", "openai"):
        if any(os.environ.get(var, "").strip() for var in PROVIDER_ENV_VARS[provider]):
            return provider

    return "gemini"


def resolve_api_key(provider: str, explicit: str | None = None) -> str:
    """Resolve API key for the given provider without logging its value."""
    if explicit and explicit.strip():
        return explicit.strip()
    if provider == "mock":
        return ""
    for var in PROVIDER_ENV_VARS.get(provider, ()):
        value = os.environ.get(var, "").strip()
        if value:
            return value
    return ""


def resolve_base_url(provider: str, explicit: str | None = None) -> str:
    """Resolve optional base URL override for provider endpoints."""
    if explicit and explicit.strip():
        return explicit.strip().rstrip("/")
    if provider == "openai":
        return (
            os.environ.get("OPENAI_BASE_URL", "").strip().rstrip("/")
            or "https://api.openai.com/v1"
        )
    if provider == "claude":
        return (
            os.environ.get("ANTHROPIC_BASE_URL", "").strip().rstrip("/")
            or "https://api.anthropic.com"
        )
    if provider == "gemini":
        return (
            os.environ.get("GEMINI_BASE_URL", "").strip().rstrip("/")
            or "https://generativelanguage.googleapis.com"
        )
    return ""


@dataclass
class VlmConfig:
    provider: str = "gemini"
    model: str = ""
    qa_model: str = ""
    api_key: str = ""
    base_url: str = ""
    timeout_sec: float = 90.0
    max_retries: int = 3

    def __post_init__(self) -> None:
        self.provider = detect_provider(self.provider or None)
        if not self.model:
            self.model = os.environ.get("VLM_MODEL", "").strip() or DEFAULT_MODELS[self.provider]
        if not self.qa_model:
            self.qa_model = os.environ.get("VLM_QA_MODEL", "").strip() or self.model
        if not self.api_key:
            self.api_key = resolve_api_key(self.provider)
        if not self.base_url:
            self.base_url = resolve_base_url(self.provider)

    def to_safe_dict(self) -> dict[str, object]:
        """Serialize config without exposing any API key."""
        return {
            "provider": self.provider,
            "model": self.model,
            "qa_model": self.qa_model,
            "base_url": self.base_url,
            "has_api_key": bool(self.api_key),
            "timeout_sec": self.timeout_sec,
            "max_retries": self.max_retries,
        }


@dataclass
class EmulatorConfig:
    avd_name: str | None = None
    headless: bool = True
    no_audio: bool = True
    wipe_data: bool = False
    boot_timeout_sec: int = 180
    port: int | None = None
    gpu: str = "swiftshader_indirect"
    no_accel: bool = False


@dataclass
class RunConfig:
    apk_path: Path | None = None
    package: str = DEFAULT_PACKAGE
    activity: str = DEFAULT_ACTIVITY
    serial: str | None = None
    output_dir: Path = field(default_factory=lambda: Path("output/latest"))
    max_steps: int = 15
    step_delay_sec: float = 1.2
    mission: str = DEFAULT_MISSION
    checklist_path: Path = field(default_factory=lambda: DEFAULT_CHECKLIST_PATH)
    test_dark_mode: bool = True
    wm_size: str | None = None
    font_scale: float | None = None
    grant_permissions: bool = True
    max_stuck_steps: int = 3
    max_stale_steps: int = 5
    vlm: VlmConfig = field(default_factory=VlmConfig)
    emulator: EmulatorConfig = field(default_factory=EmulatorConfig)

    def to_safe_dict(self) -> dict[str, object]:
        """Serialize run configuration safely for reports and session.json."""
        return {
            "apk_path": str(self.apk_path) if self.apk_path else None,
            "package": self.package,
            "activity": self.activity,
            "serial": self.serial,
            "output_dir": str(self.output_dir),
            "max_steps": self.max_steps,
            "step_delay_sec": self.step_delay_sec,
            "mission": self.mission,
            "checklist_path": str(self.checklist_path),
            "test_dark_mode": self.test_dark_mode,
            "wm_size": self.wm_size,
            "font_scale": self.font_scale,
            "grant_permissions": self.grant_permissions,
            "max_stuck_steps": self.max_stuck_steps,
            "max_stale_steps": self.max_stale_steps,
            "vlm": self.vlm.to_safe_dict(),
        }
