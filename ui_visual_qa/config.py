"""Configuration dataclasses, test profiles, JSON config loader, and provider detection."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .detectors import DetectorConfig


def resolve_tool_root() -> Path:
    """Return read-only resource root (PyInstaller _MEIPASS when frozen)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent


def resolve_writable_root() -> Path:
    """Return writable base directory (exe folder when frozen, else cwd)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd()


TOOL_ROOT = resolve_tool_root()
CHECKLISTS_DIR = TOOL_ROOT / "checklists"
DEFAULT_CHECKLIST_PATH = CHECKLISTS_DIR / "default.md"


def resolve_custom_checklists_dir(base_dir: Path | None = None) -> Path:
    """Return writable directory storing user-created or overridden checklists."""
    root = Path(base_dir) if base_dir is not None else resolve_writable_root()
    return root / "custom_checklists"


def resolve_checklist_path(raw: str | Path, custom_dir: Path | None = None) -> Path:
    """Resolve a checklist reference, preferring custom_checklists overrides over built-ins."""
    p = Path(raw)
    if p.is_absolute() and p.exists():
        return p
    raw_str = str(raw).replace("\\", "/")
    cdir = Path(custom_dir) if custom_dir is not None else resolve_custom_checklists_dir()
    if raw_str.startswith("custom_checklists/"):
        fname = Path(raw_str).name
        return cdir / fname
    if raw_str.startswith("checklists/"):
        fname = Path(raw_str).name
        override = cdir / fname
        if override.exists():
            return override
        return CHECKLISTS_DIR / fname
    for base in (resolve_writable_root(), TOOL_ROOT):
        cand = base / raw
        if cand.exists():
            return cand
    return TOOL_ROOT / raw

DEFAULT_PACKAGE = "com.example.app"
DEFAULT_ACTIVITY = ""

DEFAULT_MISSION = (
    "Duyệt qua toàn bộ các tab và màn hình chính của ứng dụng Android mục tiêu. "
    "Bỏ qua màn giới thiệu hoặc chọn 'Dùng thử' / 'Xem mẫu' nếu gặp cổng đăng nhập. "
    "Mở thử 1–2 màn chi tiết, cuộn xem nội dung dài rồi quay lại."
)


def mission_presets_for_platform(platform: str = "android") -> dict[str, str]:
    """Return concise, non-redundant exploration mission presets for a platform."""
    plat = (platform or "android").strip().lower()
    if plat == "web":
        return {
            "breadth": (
                "Duyệt qua thanh điều hướng và các trang chính của website mục tiêu. "
                "Đóng popup cookie hoặc chọn 'Xem demo' / 'Bỏ qua' nếu gặp cổng đăng nhập. "
                "Cuộn xem toàn bộ trang chính và mở thử 1–2 trang con quan trọng."
            ),
            "deep": (
                "Đi sâu vào các trang có biểu mẫu, tìm kiếm, bộ lọc, bảng dữ liệu hoặc giỏ hàng "
                "trên website mục tiêu. Thử mở dropdown, chọn bộ lọc, nhập dữ liệu mẫu an toàn "
                "và kiểm tra phản hồi validation mà không gửi giao dịch thật."
            ),
            "overlays": (
                "Tập trung mở các thành phần lớp phủ và trạng thái biên trên website mục tiêu: "
                "menu di động (hamburger), dropdown, bộ lọc, hộp thoại (modal), drawer, tab chuyển đổi "
                "và kết quả tìm kiếm rỗng."
            ),
            "chaos": (
                "Kiểm tra độ bền bố cục website mục tiêu: cuộn nhanh lên/xuống, chuyển đổi menu/tab "
                "liên tiếp, mở/đóng modal và dropdown, nhập chuỗi dài vào ô tìm kiếm để phát hiện vỡ "
                "bố cục hoặc kẹt hiển thị."
            ),
            "guided": (
                "Thực hiện đúng và đầy đủ từng bước trong danh sách Kịch bản guided trên website mục tiêu "
                "theo thứ tự; chỉ dừng khi hoàn thành các bước hoặc bị chặn rõ ràng."
            ),
        }
    os_label = "iOS" if plat == "ios" else "Android"
    return {
        "breadth": (
            f"Duyệt qua toàn bộ các tab và màn hình chính của ứng dụng {os_label} mục tiêu. "
            "Bỏ qua màn giới thiệu hoặc chọn 'Dùng thử' / 'Xem mẫu' nếu gặp cổng đăng nhập. "
            "Mở thử 1–2 màn chi tiết, cuộn xem nội dung dài rồi quay lại."
        ),
        "deep": (
            f"Đi sâu vào các màn hình có biểu mẫu, tìm kiếm, bộ lọc hoặc trang chi tiết của ứng dụng {os_label}. "
            "Thử mở dropdown, bộ chọn, nhập dữ liệu mẫu an toàn và kiểm tra phản hồi giao diện "
            "trước khi quay lại."
        ),
        "overlays": (
            f"Tập trung mở các thành phần lớp phủ và trạng thái biên của ứng dụng {os_label}: "
            "menu điều hướng, bộ lọc, hộp thoại xác nhận, bottom-sheet, danh sách rỗng hoặc mục tìm kiếm "
            "không có kết quả."
        ),
        "chaos": (
            f"Kiểm tra độ bền giao diện ứng dụng {os_label}: cuộn nhanh lên/xuống, chuyển tab liên tiếp, "
            "mở/đóng hộp thoại hoặc sheet, nhập chuỗi dài vào ô tìm kiếm và bấm Back giữa chừng để "
            "phát hiện kẹt hoặc vỡ bố cục."
        ),
        "guided": (
            f"Thực hiện đúng và đầy đủ từng bước trong danh sách Kịch bản guided trên ứng dụng {os_label} "
            "theo thứ tự; chỉ dừng khi hoàn thành các bước hoặc bị chặn rõ ràng."
        ),
    }


def default_mission_for_platform(platform: str = "android", strategy: str = "breadth") -> str:
    """Return a platform- and strategy-appropriate default exploration mission."""
    presets = mission_presets_for_platform(platform)
    strat = (strategy or "breadth").strip().lower()
    return presets.get(strat, presets["breadth"])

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
PLATFORM_CHOICES = ("android", "ios", "web")
WEB_BROWSER_CHOICES = ("auto", "chrome", "msedge", "chromium", "firefox", "webkit")
DEFAULT_WDA_URL = "http://127.0.0.1:8100"
STRATEGY_CHOICES = ("breadth", "deep", "chaos", "guided")
FAIL_ON_CHOICES = ("none", "critical", "high", "medium", "low")

DEFAULT_FORBIDDEN_LABELS: tuple[str, ...] = (
    "xoá tài khoản",
    "xóa tài khoản",
    "delete account",
    "factory reset",
    "đặt lại gốc",
    "sos",
    "gọi cấp cứu",
    "thanh toán",
    "pay now",
    "xoá vĩnh viễn",
    "xóa vĩnh viễn",
)


@dataclass
class TestProfile:
    name: str
    dark_mode: bool = False
    wm_size: str | None = None
    density: int | None = None
    font_scale: float | None = None
    orientation: str = "portrait"  # "portrait" | "landscape" | "auto"
    offline: bool = False
    description: str = ""

    @property
    def theme(self) -> str:
        return "dark" if self.dark_mode else "light"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "dark_mode": self.dark_mode,
            "wm_size": self.wm_size,
            "density": self.density,
            "font_scale": self.font_scale,
            "orientation": self.orientation,
            "offline": self.offline,
            "description": self.description,
        }


BUILTIN_PROFILES: dict[str, TestProfile] = {
    "light": TestProfile(
        name="light",
        dark_mode=False,
        font_scale=1.0,
        orientation="portrait",
        description="Chế độ sáng mặc định, cỡ chữ 1.0x, màn dọc.",
    ),
    "dark": TestProfile(
        name="dark",
        dark_mode=True,
        font_scale=1.0,
        orientation="portrait",
        description="Chế độ tối (kiểm tra tương phản và màu sáng hardcode).",
    ),
    "large-font": TestProfile(
        name="large-font",
        dark_mode=False,
        font_scale=1.35,
        orientation="portrait",
        description="Cỡ chữ lớn 1.35x (trợ năng / người lớn tuổi).",
    ),
    "xl-font": TestProfile(
        name="xl-font",
        dark_mode=False,
        font_scale=1.50,
        orientation="portrait",
        description="Cỡ chữ rất lớn 1.50x (stress-test tràn & đè chữ).",
    ),
    "dark-large-font": TestProfile(
        name="dark-large-font",
        dark_mode=True,
        font_scale=1.35,
        orientation="portrait",
        description="Kết hợp chế độ tối + chữ lớn 1.35x.",
    ),
    "compact": TestProfile(
        name="compact",
        dark_mode=False,
        wm_size="720x1280",
        density=320,
        orientation="portrait",
        description="Màn hình điện thoại nhỏ 720x1280 @320dpi.",
    ),
    "tablet": TestProfile(
        name="tablet",
        dark_mode=False,
        wm_size="1600x2560",
        density=320,
        orientation="portrait",
        description="Màn hình máy tính bảng 1600x2560 @320dpi.",
    ),
    "landscape": TestProfile(
        name="landscape",
        dark_mode=False,
        orientation="landscape",
        description="Xoay ngang màn hình (kiểm tra header/dialog/keyboard).",
    ),
    "offline": TestProfile(
        name="offline",
        dark_mode=False,
        offline=True,
        orientation="portrait",
        description="Tắt Wi-Fi/Data để soi trạng thái mất mạng & retry UI.",
    ),
    "web-desktop": TestProfile(
        name="web-desktop",
        dark_mode=False,
        wm_size="1440x900",
        orientation="landscape",
        description="Web Desktop 1440×900 (chế độ sáng).",
    ),
    "web-desktop-dark": TestProfile(
        name="web-desktop-dark",
        dark_mode=True,
        wm_size="1440x900",
        orientation="landscape",
        description="Web Desktop 1440×900 (chế độ tối — prefers-color-scheme: dark).",
    ),
    "web-tablet": TestProfile(
        name="web-tablet",
        dark_mode=False,
        wm_size="768x1024",
        orientation="portrait",
        description="Web Tablet 768×1024 (breakpoint máy tính bảng).",
    ),
    "web-mobile": TestProfile(
        name="web-mobile",
        dark_mode=False,
        wm_size="390x844",
        orientation="portrait",
        description="Web Mobile 390×844 (breakpoint điện thoại).",
    ),
    "web-mobile-dark": TestProfile(
        name="web-mobile-dark",
        dark_mode=True,
        wm_size="390x844",
        orientation="portrait",
        description="Web Mobile 390×844 (chế độ tối).",
    ),
}


def parse_profile_spec(spec: str) -> TestProfile:
    """Parse a preset name (e.g. `dark`) or inline spec (`custom:dark=1,font=1.3,size=720x1280`)."""
    raw = spec.strip()
    if not raw:
        raise ValueError("Tên profile rỗng.")
    if ":" not in raw:
        key = raw.lower()
        if key not in BUILTIN_PROFILES:
            available = ", ".join(sorted(BUILTIN_PROFILES))
            raise ValueError(f"Profile không tồn tại: {raw!r}. Có sẵn: {available}")
        p = BUILTIN_PROFILES[key]
        return TestProfile(**p.to_dict())

    name, opts_str = raw.split(":", 1)
    name = name.strip() or "custom"
    profile = TestProfile(name=name)
    for part in opts_str.split(","):
        item = part.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(f"Cú pháp profile không hợp lệ: {item!r} (dùng key=value).")
        k, v = item.split("=", 1)
        key = k.strip().lower()
        val = v.strip()
        if key in ("dark", "dark_mode"):
            profile.dark_mode = val.lower() in ("1", "true", "yes", "on")
        elif key in ("font", "font_scale"):
            profile.font_scale = float(val)
        elif key in ("size", "wm_size"):
            profile.wm_size = val
        elif key in ("density", "dpi"):
            profile.density = int(val)
        elif key in ("orient", "orientation"):
            norm = val.lower()
            if norm not in ("portrait", "landscape", "auto"):
                raise ValueError(f"orientation không hợp lệ: {val!r}")
            profile.orientation = norm
        elif key == "offline":
            profile.offline = val.lower() in ("1", "true", "yes", "on")
        else:
            raise ValueError(f"Thuộc tính profile không hỗ trợ: {key!r}")
    return profile


def load_config_file(path: Path) -> dict[str, Any]:
    """Load a JSON QA config file into a dictionary."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise ValueError(f"Không tìm thấy file cấu hình: {cfg_path}")
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"File cấu hình JSON không hợp lệ ({cfg_path}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"File cấu hình phải là JSON object ({cfg_path}).")
    return data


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
    platform: str = "android"
    wda_url: str = ""
    web_url: str = ""
    web_browser: str = "auto"
    web_headless: bool = True
    web_storage_state: Path | None = None
    web_full_page: bool = False
    web_trace: bool = False
    mask_selectors: list[str] = field(default_factory=list)
    ignore_file: Path | None = None
    expect_texts: list[str] = field(default_factory=list)
    forbid_texts: list[str] = field(default_factory=list)
    output_dir: Path = field(default_factory=lambda: Path("output/latest"))
    max_steps: int = 15
    step_delay_sec: float = 1.2
    mission: str = DEFAULT_MISSION
    checklist_path: Path = field(default_factory=lambda: DEFAULT_CHECKLIST_PATH)
    checklist_paths: list[Path] = field(default_factory=list)
    extra_checklist_rules: str = ""
    test_dark_mode: bool = True
    wm_size: str | None = None
    density: int | None = None
    font_scale: float | None = None
    grant_permissions: bool = True
    max_stuck_steps: int = 3
    max_stale_steps: int = 5
    strategy: str = "breadth"
    scenarios: list[str] = field(default_factory=list)
    forbidden_labels: list[str] = field(default_factory=lambda: list(DEFAULT_FORBIDDEN_LABELS))
    deep_links: list[str] = field(default_factory=list)
    matrix_profiles: list[TestProfile] = field(default_factory=list)
    baseline_dir: Path | None = None
    fail_on: str = "none"
    keep_awake: bool = False
    disable_animations: bool = False
    record_video: bool = False
    collect_perf: bool = True
    clear_data_before_run: bool = False
    detectors: DetectorConfig = field(default_factory=DetectorConfig)
    vlm: VlmConfig = field(default_factory=VlmConfig)
    emulator: EmulatorConfig = field(default_factory=EmulatorConfig)

    def resolved_checklists(self) -> list[Path]:
        if self.checklist_paths:
            return list(self.checklist_paths)
        return [self.checklist_path]

    def to_safe_dict(self) -> dict[str, object]:
        """Serialize run configuration safely for reports and session.json."""
        return {
            "apk_path": str(self.apk_path) if self.apk_path else None,
            "package": self.package,
            "activity": self.activity,
            "serial": self.serial,
            "platform": self.platform,
            "wda_url": self.wda_url,
            "web_url": self.web_url,
            "web_browser": self.web_browser,
            "web_headless": self.web_headless,
            "web_storage_state": str(self.web_storage_state) if self.web_storage_state else None,
            "web_full_page": self.web_full_page,
            "web_trace": self.web_trace,
            "mask_selectors": list(self.mask_selectors),
            "ignore_file": str(self.ignore_file) if self.ignore_file else None,
            "expect_texts": list(self.expect_texts),
            "forbid_texts": list(self.forbid_texts),
            "output_dir": str(self.output_dir),
            "max_steps": self.max_steps,
            "step_delay_sec": self.step_delay_sec,
            "mission": self.mission,
            "checklists": [str(p) for p in self.resolved_checklists()],
            "extra_checklist_rules": self.extra_checklist_rules,
            "test_dark_mode": self.test_dark_mode,
            "wm_size": self.wm_size,
            "density": self.density,
            "font_scale": self.font_scale,
            "grant_permissions": self.grant_permissions,
            "max_stuck_steps": self.max_stuck_steps,
            "max_stale_steps": self.max_stale_steps,
            "strategy": self.strategy,
            "scenarios": list(self.scenarios),
            "forbidden_labels": list(self.forbidden_labels),
            "deep_links": list(self.deep_links),
            "matrix_profiles": [p.to_dict() for p in self.matrix_profiles],
            "baseline_dir": str(self.baseline_dir) if self.baseline_dir else None,
            "fail_on": self.fail_on,
            "keep_awake": self.keep_awake,
            "disable_animations": self.disable_animations,
            "record_video": self.record_video,
            "collect_perf": self.collect_perf,
            "clear_data_before_run": self.clear_data_before_run,
            "detectors": self.detectors.to_dict(),
            "vlm": self.vlm.to_safe_dict(),
        }
