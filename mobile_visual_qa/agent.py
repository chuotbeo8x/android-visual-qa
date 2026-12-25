"""Layer 3 Exploration Agent: strategies, guardrails, real-phone helpers, and zero-VLM matrix replay."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .adb import AdbClient, DeviceInfo, LogcatFinding, PerfSnapshot, parse_logcat_issues
from .annotator import compute_image_dhash, draw_set_of_mark, get_image_size
from .config import RunConfig, TestProfile
from .ui_tree import UIElement, compute_screen_signature, format_elements_for_prompt, parse_uiautomator_xml
from .vlm.base import VlmClient, VlmError

PERMISSION_PACKAGES = {
    "com.android.permissioncontroller",
    "com.google.android.permissioncontroller",
    "com.android.packageinstaller",
    "com.google.android.packageinstaller",
}

PERMISSION_ALLOW_TOKENS = (
    "while using the app",
    "only this time",
    "allow",
    "cho phép",
    "trong khi dùng",
    "khi dùng ứng dụng",
    "chỉ lần này",
)

STRATEGY_INSTRUCTIONS: dict[str, str] = {
    "breadth": (
        "Chiến lược BREADTH (Quét rộng): Ưu tiên bấm qua tất cả các tab chính, menu và màn hình top-level "
        "trước để thu được độ phủ giao diện rộng nhất."
    ),
    "deep": (
        "Chiến lược DEEP (Đi sâu): Ưu tiên mở biểu mẫu, chi tiết mục, bộ lọc, hộp thoại (modal/bottom sheet), "
        "thử cuộn xuống hết màn và nhập text thử vào ô tìm kiếm (sau đó ẩn bàn phím) để soi lỗi layout sâu."
    ),
    "chaos": (
        "Chiến lược CHAOS (Kiểm tra chịu lỗi): Thử các thao tác dễ gây crash hoặc lỗi bố cục như "
        "cuộn nhanh, bấm back giữa chừng, mở/đóng sheet liên tiếp, double_tap, long_press hoặc nhập chuỗi dài."
    ),
    "guided": (
        "Chiến lược GUIDED (Theo kịch bản): Hoàn thành từng kịch bản được giao theo thứ tự và "
        "báo cáo tiến độ qua trường `scenario_updates`."
    ),
}

EXPLORE_SYSTEM_PROMPT = """Bạn là AI điều hướng kiểm thử ứng dụng Android (Visual UI Explorer).
Nhiệm vụ của bạn là đi qua các màn hình khác nhau của ứng dụng để thu thập ảnh chụp màn hình phục vụ kiểm tra lỗi giao diện (Visual QA).

Quy tắc an toàn & chống lặp:
1. Chỉ tương tác trong phạm vi ứng dụng mục tiêu. Nếu gặp màn đăng nhập Google / OTP / Captcha / thanh toán, hãy tìm nút 'Dùng thử', 'Xem mẫu', 'Bỏ qua' hoặc quay lại.
2. KHÔNG bấm các nút nguy hiểm như Xoá tài khoản, Xoá dữ liệu, Đăng xuất, Gọi SOS, Thanh toán, Gửi tin nhắn thật.
3. Ưu tiên khám phá các màn hình CHƯA TỪNG ĐI (xem lịch sử bước và chữ ký màn hình).
4. Nếu có danh sách phần tử UI kèm ảnh đã đánh số (Set-of-Mark), ưu tiên chọn bằng `element_id`. Nếu màn hình Flutter không có phần tử phù hợp, dùng `x_norm` và `y_norm` (0..1000).
5. Khi đã khám phá đủ các tab/màn chính hoặc bị kẹt không thể đi tiếp, trả về action `done`.

CHỈ trả về đúng một JSON object hợp lệ (không thêm chữ ngoài JSON):
{
  "screen_name": "Tên ngắn gọn của màn hiện tại (tiếng Việt)",
  "action": "tap | long_press | double_tap | input_text | scroll_down | scroll_up | scroll_left | scroll_right | hide_keyboard | enter | back | wait | done",
  "element_id": 3,
  "x_norm": 500,
  "y_norm": 500,
  "text": "",
  "reason": "Lý do ngắn gọn chọn hành động này",
  "scenario_updates": []
}
- `element_id` là số nguyên (tuỳ chọn, ưu tiên khi tap/long_press/double_tap/input_text).
- `x_norm`, `y_norm` là tọa độ chuẩn hoá 0..1000 (chỉ cần khi không dùng `element_id`).
- `scenario_updates` (chỉ cần khi chạy chiến lược `guided`): danh sách `{"scenario": "...", "status": "pass|fail|in_progress|blocked", "note": "..."}`.
"""


@dataclass
class FlowStep:
    action_type: str
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    text: str = ""
    direction: str = ""
    wait_sec: float = 1.2
    theme: str = "light"
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_type": self.action_type,
            "x": self.x,
            "y": self.y,
            "x2": self.x2,
            "y2": self.y2,
            "text": self.text,
            "direction": self.direction,
            "wait_sec": self.wait_sec,
            "theme": self.theme,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FlowStep:
        return cls(
            action_type=str(data.get("action_type", "wait")),
            x=int(data["x"]) if data.get("x") is not None else None,
            y=int(data["y"]) if data.get("y") is not None else None,
            x2=int(data["x2"]) if data.get("x2") is not None else None,
            y2=int(data["y2"]) if data.get("y2") is not None else None,
            text=str(data.get("text", "")),
            direction=str(data.get("direction", "")),
            wait_sec=float(data.get("wait_sec", 1.2)),
            theme=str(data.get("theme", "light")),
            note=str(data.get("note", "")),
        )


@dataclass
class StepRecord:
    step_index: int
    theme: str
    screen_name: str
    screen_signature: str
    current_package: str
    screenshot_path: Path
    som_path: Path | None
    elements_count: int
    action: str
    reason: str
    status: str = "ok"
    latency_ms: int = 0
    logcat_delta_findings: list[LogcatFinding] = field(default_factory=list)
    profile_name: str = "light"
    raw_xml: str = ""
    elements: list[UIElement] = field(default_factory=list)
    screen_size: tuple[int, int] = (0, 0)

    def to_dict(self, base_dir: Path | None = None) -> dict[str, Any]:
        def rel(p: Path | None) -> str | None:
            if p is None:
                return None
            if base_dir is not None:
                try:
                    return p.resolve().relative_to(base_dir.resolve()).as_posix()
                except ValueError:
                    pass
            return str(p)

        return {
            "step_index": self.step_index,
            "profile_name": self.profile_name,
            "theme": self.theme,
            "screen_name": self.screen_name,
            "screen_signature": self.screen_signature,
            "current_package": self.current_package,
            "screen_size": list(self.screen_size) if self.screen_size != (0, 0) else None,
            "screenshot_path": rel(self.screenshot_path),
            "som_path": rel(self.som_path),
            "elements_count": self.elements_count,
            "action": self.action,
            "reason": self.reason,
            "status": self.status,
            "latency_ms": self.latency_ms,
            "logcat_delta_findings": [f.to_dict() for f in self.logcat_delta_findings],
        }


@dataclass
class ExplorationResult:
    mode: str  # "explore" | "replay" | "matrix"
    package: str
    screen_size: tuple[int, int]
    steps: list[StepRecord] = field(default_factory=list)
    flow_steps: list[FlowStep] = field(default_factory=list)
    logcat_path: Path | None = None
    logcat_findings: list[LogcatFinding] = field(default_factory=list)
    unique_screens: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    stop_reason: str = ""
    device_info: DeviceInfo | None = None
    perf: PerfSnapshot | None = None
    scenario_results: list[dict[str, str]] = field(default_factory=list)
    video_path: Path | None = None
    profiles_run: list[str] = field(default_factory=list)


def _find_permission_allow_element(elements: list[UIElement]) -> UIElement | None:
    for el in elements:
        if not el.clickable:
            continue
        haystack = f"{el.label} {el.text} {el.content_desc} {el.resource_id}".lower()
        if "permission_allow" in haystack:
            return el
        if any(tok in haystack for tok in PERMISSION_ALLOW_TOKENS):
            return el
    return None


def _matches_forbidden_label(label: str, forbidden_labels: list[str]) -> str | None:
    if not label or not forbidden_labels:
        return None
    low = label.lower()
    for term in forbidden_labels:
        t = term.strip().lower()
        if t and t in low:
            return term
    return None


def _norm_to_px(x_norm: Any, y_norm: Any, width: int, height: int) -> tuple[int, int]:
    try:
        xn = max(0.0, min(1000.0, float(x_norm)))
        yn = max(0.0, min(1000.0, float(y_norm)))
    except (TypeError, ValueError):
        return (width // 2, height // 2)
    return (int(round(xn * width / 1000.0)), int(round(yn * height / 1000.0)))


def _build_explore_prompt(
    mission: str,
    target_package: str,
    screen_size: tuple[int, int],
    step_index: int,
    max_steps: int,
    current_package: str,
    screen_sig: str,
    elements: list[UIElement],
    history: list[StepRecord],
    visited_sigs: dict[str, int],
    stuck_count: int,
    *,
    strategy: str = "breadth",
    scenarios: list[str] | None = None,
    forbidden_labels: list[str] | None = None,
) -> str:
    hist_lines = []
    for rec in history[-8:]:
        hist_lines.append(
            f"- Bước {rec.step_index} [{rec.screen_signature[:6]}] {rec.screen_name}: "
            f"{rec.action} ({rec.reason})"
        )
    history_text = "\n".join(hist_lines) if hist_lines else "(Chưa có bước nào)"
    seen_hint = ""
    if visited_sigs.get(screen_sig, 0) > 1:
        seen_hint = (
            f"\nCẢNH BÁO LẶP: Màn hình này (sig={screen_sig[:6]}) đã xuất hiện "
            f"{visited_sigs[screen_sig]} lần. Hãy chọn phần tử KHÁC, cuộn màn hình hoặc bấm back!"
        )
    if stuck_count >= 2:
        seen_hint += (
            f"\nCẢNH BÁO KẸT: Hành động trước không đổi được màn hình ({stuck_count} lần liên tiếp)."
        )
    out_of_app = ""
    if current_package and current_package != target_package:
        out_of_app = (
            f"\nCHÚ Ý: Hiện đang ở ngoài app mục tiêu ({current_package} != {target_package}). "
            "Hãy bấm `back` để quay lại app."
        )

    strategy_text = STRATEGY_INSTRUCTIONS.get(strategy, STRATEGY_INSTRUCTIONS["breadth"])
    scenario_block = ""
    if scenarios:
        items = "\n".join(f"  {idx}. {s}" for idx, s in enumerate(scenarios, start=1))
        scenario_block = f"\nKịch bản cần kiểm tra:\n{items}\n"
    forbid_block = ""
    if forbidden_labels:
        forbid_block = f"\nNhãn bị CẤM bấm (guardrail): {', '.join(forbidden_labels[:12])}\n"

    return (
        f"Mục tiêu: {mission}\n"
        f"{strategy_text}\n"
        f"App mục tiêu: {target_package} | Kích thước màn: {screen_size[0]}x{screen_size[1]}\n"
        f"Bước: {step_index}/{max_steps} | Chữ ký màn: {screen_sig[:6]} | "
        f"Số màn khác nhau đã thấy: {len(visited_sigs)}{seen_hint}{out_of_app}"
        f"{scenario_block}{forbid_block}\n"
        f"Lịch sử gần đây:\n{history_text}\n\n"
        f"Danh sách phần tử UI (tương ứng số đánh dấu trên ảnh):\n"
        f"{format_elements_for_prompt(elements)}"
    )


class ExplorationAgent:
    """Drives an Android app via ADB, optionally guided by a VLM."""

    def __init__(
        self,
        adb: AdbClient,
        vlm: VlmClient | None,
        config: RunConfig,
        *,
        sleep_fn: Any = time.sleep,
        stop_event: threading.Event | None = None,
        log_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.adb = adb
        self.vlm = vlm
        self.config = config
        self._sleep = sleep_fn
        self._stop_event = stop_event
        self._log_fn = log_fn
        self._video_proc: Any = None
        self._video_remote = "/sdcard/vqa_session.mp4"

    def _log(self, msg: str) -> None:
        if self._log_fn is not None:
            try:
                self._log_fn(msg)
            except Exception:
                pass

    def _is_stopped(self) -> bool:
        return bool(self._stop_event is not None and self._stop_event.is_set())

    def _safe_call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        fn = getattr(self.adb, name, None)
        if fn is None:
            return None
        try:
            return fn(*args, **kwargs)
        except Exception:
            return None

    def _apply_profile(self, profile: TestProfile) -> None:
        self.adb.set_wm_size(profile.wm_size)
        if profile.density is not None:
            self._safe_call("set_density", profile.density)
        else:
            self._safe_call("set_density", None)
        self.adb.set_font_scale(profile.font_scale)
        self.adb.set_dark_mode(profile.dark_mode)
        self._safe_call("set_orientation", profile.orientation)
        if profile.offline:
            self._safe_call("set_offline", True)
        else:
            self._safe_call("set_offline", False)

    def _prepare_device(
        self,
        *,
        profile: TestProfile | None = None,
        install_apk: bool = True,
        start_video: bool = True,
    ) -> tuple[int, int]:
        self._safe_call("ensure_screen_awake")
        if self.config.keep_awake:
            self._safe_call("set_stay_awake", True)
        if self.config.disable_animations:
            self._safe_call("set_animations_enabled", False)

        if profile is not None:
            self._apply_profile(profile)
        else:
            if self.config.wm_size:
                self.adb.set_wm_size(self.config.wm_size)
            if self.config.density is not None:
                self._safe_call("set_density", self.config.density)
            if self.config.font_scale is not None:
                self.adb.set_font_scale(self.config.font_scale)
            self.adb.set_dark_mode(False)

        if install_apk and self.config.apk_path is not None:
            self.adb.install_apk(
                self.config.apk_path,
                grant_permissions=self.config.grant_permissions,
            )

        if self.config.clear_data_before_run:
            self._safe_call("clear_app_data", self.config.package)

        self.adb.clear_logcat()
        self.adb.force_stop(self.config.package)
        if start_video and self.config.record_video:
            self._video_proc = self._safe_call("start_screenrecord", self._video_remote, 180)
        self.adb.launch_app(self.config.package, self.config.activity)
        self._sleep(max(0.5, self.config.step_delay_sec * 1.5))
        return self.adb.get_screen_size()

    def _restore_device(self, *, used_offline: bool = False, used_orientation: bool = False) -> None:
        try:
            self.adb.set_dark_mode(False)
        except Exception:
            pass
        if self.config.wm_size or self.config.matrix_profiles:
            try:
                self.adb.set_wm_size(None)
            except Exception:
                pass
        if self.config.density is not None or self.config.matrix_profiles:
            self._safe_call("set_density", None)
        if self.config.font_scale is not None or self.config.matrix_profiles:
            try:
                self.adb.set_font_scale(None)
            except Exception:
                pass
        if used_orientation or self.config.matrix_profiles:
            self._safe_call("set_orientation", "auto")
        if used_offline or any(p.offline for p in self.config.matrix_profiles):
            self._safe_call("set_offline", False)
        if self.config.disable_animations:
            self._safe_call("set_animations_enabled", True)
        if self.config.keep_awake:
            self._safe_call("set_stay_awake", False)

    def _stop_video_if_running(self, output_dir: Path) -> Path | None:
        if self._video_proc is None:
            return None
        proc = self._video_proc
        self._video_proc = None
        return self._safe_call("stop_screenrecord", proc, self._video_remote, output_dir / "session.mp4")

    def _collect_logcat(self, output_dir: Path) -> tuple[Path, list[LogcatFinding]]:
        logcat_text = self.adb.dump_logcat(max_lines=2500)
        logcat_path = output_dir / "logcat.txt"
        logcat_path.write_text(logcat_text, encoding="utf-8", errors="replace")
        findings = parse_logcat_issues(logcat_text, package=self.config.package)
        return (logcat_path, findings)

    def _capture_step_snapshot(
        self,
        screenshots_dir: Path,
        som_dir: Path,
        step_index: int,
        theme: str,
        screen_size: tuple[int, int],
        *,
        profile_name: str = "light",
        make_som: bool = True,
    ) -> tuple[Path, Path | None, list[UIElement], str, str, str, tuple[int, int]]:
        safe_profile = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in profile_name)
        prefix = f"{safe_profile}_" if safe_profile and safe_profile != theme else ""
        shot_path = screenshots_dir / f"step_{step_index:02d}_{prefix}{theme}.png"
        self.adb.screencap(shot_path)
        actual_size = get_image_size(shot_path) or screen_size
        xml_text = self.adb.dump_ui_xml()
        current_pkg = self.adb.get_current_package() or self.config.package
        elements = parse_uiautomator_xml(xml_text, actual_size[0], actual_size[1])
        dhash = compute_image_dhash(shot_path)
        sig = compute_screen_signature(elements, current_pkg, dhash)

        som_path: Path | None = None
        if make_som:
            som_target = som_dir / f"step_{step_index:02d}_{prefix}{theme}.png"
            try:
                som_path = draw_set_of_mark(shot_path, elements, som_target)
            except Exception:
                som_path = shot_path
        return (shot_path, som_path, elements, current_pkg, sig, xml_text, actual_size)

    def _execute_vlm_action(
        self,
        decision: dict[str, Any],
        elements: list[UIElement],
        screen_size: tuple[int, int],
        theme: str,
    ) -> tuple[str, FlowStep | None, bool, str]:
        """Execute a VLM decision via ADB.

        Returns (action_summary, flow_step, should_stop, status).
        """
        action = str(decision.get("action", "done")).strip().lower()
        reason = str(decision.get("reason", "")).strip()
        by_id = {e.element_id: e for e in elements}

        if action == "done":
            return ("done", None, True, "ok")

        if action == "wait":
            wait_sec = max(0.5, self.config.step_delay_sec)
            self._sleep(wait_sec)
            return ("wait", FlowStep(action_type="wait", wait_sec=wait_sec, theme=theme, note=reason), False, "ok")

        if action == "back":
            self.adb.keyevent("back")
            self._sleep(self.config.step_delay_sec)
            return ("back", FlowStep(action_type="back", wait_sec=self.config.step_delay_sec, theme=theme, note=reason), False, "ok")

        if action == "enter":
            self.adb.keyevent("enter")
            self._sleep(self.config.step_delay_sec)
            return ("enter", FlowStep(action_type="enter", wait_sec=self.config.step_delay_sec, theme=theme, note=reason), False, "ok")

        if action == "hide_keyboard":
            self._safe_call("hide_keyboard")
            self._sleep(max(0.3, self.config.step_delay_sec * 0.5))
            return ("hide_keyboard", FlowStep(action_type="hide_keyboard", wait_sec=0.5, theme=theme, note=reason), False, "ok")

        if action in ("scroll_down", "scroll_up", "scroll_left", "scroll_right"):
            x1, y1, x2, y2 = self.adb.scroll(action, screen_size[0], screen_size[1])
            self._sleep(self.config.step_delay_sec)
            return (
                action,
                FlowStep(
                    action_type="scroll",
                    x=x1,
                    y=y1,
                    x2=x2,
                    y2=y2,
                    direction=action,
                    wait_sec=self.config.step_delay_sec,
                    theme=theme,
                    note=reason,
                ),
                False,
                "ok",
            )

        if action in ("tap", "long_press", "double_tap"):
            el_id = decision.get("element_id")
            target: UIElement | None = by_id.get(el_id) if isinstance(el_id, int) else None
            if target is not None:
                blocked = _matches_forbidden_label(target.label, self.config.forbidden_labels)
                if blocked:
                    return (
                        f'blocked_guardrail "{target.label[:40]}" (matched {blocked!r})',
                        None,
                        False,
                        "blocked_guardrail",
                    )
                tx, ty = target.center
                label = target.label or f"#{el_id}"
                desc = f'{action} #{el_id} "{label[:40]}" @({tx},{ty})'
            else:
                tx, ty = _norm_to_px(
                    decision.get("x_norm", 500),
                    decision.get("y_norm", 500),
                    screen_size[0],
                    screen_size[1],
                )
                desc = f"{action} @({tx},{ty})"

            if action == "long_press":
                if hasattr(self.adb, "long_press"):
                    self.adb.long_press(tx, ty)
                else:
                    self.adb.swipe(tx, ty, tx, ty, duration_ms=800)
            elif action == "double_tap":
                if hasattr(self.adb, "double_tap"):
                    self.adb.double_tap(tx, ty)
                else:
                    self.adb.tap(tx, ty)
                    self.adb.tap(tx, ty)
            else:
                self.adb.tap(tx, ty)

            self._sleep(self.config.step_delay_sec)
            return (
                desc,
                FlowStep(
                    action_type=action,
                    x=tx,
                    y=ty,
                    wait_sec=self.config.step_delay_sec,
                    theme=theme,
                    note=desc,
                ),
                False,
                "ok",
            )

        if action == "input_text":
            text = str(decision.get("text", ""))
            el_id = decision.get("element_id")
            if isinstance(el_id, int) and el_id in by_id:
                tx, ty = by_id[el_id].center
                self.adb.tap(tx, ty)
                self._sleep(0.3)
            elif decision.get("x_norm") is not None and decision.get("y_norm") is not None:
                tx, ty = _norm_to_px(
                    decision.get("x_norm"), decision.get("y_norm"), screen_size[0], screen_size[1]
                )
                self.adb.tap(tx, ty)
                self._sleep(0.3)
            else:
                tx, ty = (None, None)
            if text:
                self.adb.input_text(text)
            self._sleep(self.config.step_delay_sec)
            desc = f'input_text "{text[:30]}"'
            return (
                desc,
                FlowStep(
                    action_type="input_text",
                    x=tx,
                    y=ty,
                    text=text,
                    wait_sec=self.config.step_delay_sec,
                    theme=theme,
                    note=desc,
                ),
                False,
                "ok",
            )

        self._sleep(self.config.step_delay_sec)
        return (f"unknown({action})", None, False, "ok")

    def _update_scenarios(
        self,
        scenario_map: dict[str, dict[str, str]],
        updates: Any,
    ) -> None:
        if not isinstance(updates, list):
            return
        for item in updates:
            if not isinstance(item, dict):
                continue
            name = str(item.get("scenario", "")).strip()
            status = str(item.get("status", "in_progress")).strip().lower()
            note = str(item.get("note", "")).strip()
            if name:
                scenario_map[name] = {
                    "scenario": name,
                    "status": status if status in ("pass", "fail", "in_progress", "blocked") else "in_progress",
                    "note": note,
                }

    def run_explore(
        self,
        *,
        profile: TestProfile | None = None,
        install_apk: bool = True,
        restore_after: bool = True,
        capture_legacy_dark: bool = True,
    ) -> ExplorationResult:
        """Explore the app with a VLM agent loop and record a replayable flow."""
        if self.vlm is None:
            raise ValueError("Chế độ explore cần VLM client.")

        active_profile = profile or TestProfile(
            name="light",
            dark_mode=False,
            wm_size=self.config.wm_size,
            density=self.config.density,
            font_scale=self.config.font_scale,
            orientation="auto" if self.config.platform == "web" else "portrait",
        )
        output_dir = Path(self.config.output_dir)
        screenshots_dir = output_dir / "screenshots"
        som_dir = output_dir / "som"
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        som_dir.mkdir(parents=True, exist_ok=True)

        result = ExplorationResult(
            mode="explore",
            package=self.config.package,
            screen_size=(1080, 2400),
            profiles_run=[active_profile.name],
        )
        scenario_map: dict[str, dict[str, str]] = {
            s: {"scenario": s, "status": "pending", "note": ""} for s in self.config.scenarios
        }
        visited_sigs: dict[str, int] = {}
        seen_log_keys: set[tuple[str, str]] = set()
        last_sig = ""
        stuck_count = 0
        stale_steps = 0

        try:
            screen_size = self._prepare_device(
                profile=active_profile,
                install_apk=install_apk,
                start_video=True,
            )
            result.screen_size = screen_size
            result.device_info = self._safe_call("get_device_info")

            # Optional deep-link captures before normal exploration.
            for dl_idx, uri in enumerate(self.config.deep_links, start=1):
                if self._is_stopped():
                    result.stop_reason = "user_stopped"
                    break
                self._log(f"Mở deep link {dl_idx}: {uri}")
                self._safe_call("open_deep_link", uri, self.config.package)
                self._sleep(max(0.8, self.config.step_delay_sec))
                step_num = len(result.steps) + 1
                shot_path, som_path, elements, current_pkg, sig, raw_xml, actual_size = self._capture_step_snapshot(
                    screenshots_dir,
                    som_dir,
                    step_num,
                    active_profile.theme,
                    screen_size,
                    profile_name=active_profile.name,
                    make_som=False,
                )
                result.steps.append(
                    StepRecord(
                        step_index=step_num,
                        profile_name=active_profile.name,
                        theme=active_profile.theme,
                        screen_name=f"Deep link {dl_idx}",
                        screen_signature=sig,
                        current_package=current_pkg,
                        screenshot_path=shot_path,
                        som_path=som_path,
                        elements_count=len(elements),
                        action=f"open_deep_link {uri}",
                        reason="Mở deep link được cấu hình để kiểm tra giao diện đích.",
                        status="ok",
                        raw_xml=raw_xml,
                        elements=elements,
                        screen_size=actual_size,
                    )
                )

            start_idx = len(result.steps) + 1
            for offset in range(self.config.max_steps):
                if self._is_stopped():
                    self._log("Đã nhận yêu cầu dừng từ người dùng.")
                    result.stop_reason = "user_stopped"
                    break
                step_index = start_idx + offset
                shot_path, som_path, elements, current_pkg, sig, raw_xml, actual_size = self._capture_step_snapshot(
                    screenshots_dir,
                    som_dir,
                    step_index,
                    active_profile.theme,
                    screen_size,
                    profile_name=active_profile.name,
                    make_som=True,
                )
                result.screen_size = actual_size

                recent_log = self.adb.dump_logcat(max_lines=400)
                all_recent = parse_logcat_issues(recent_log, package=self.config.package)
                delta_findings: list[LogcatFinding] = []
                for finding in all_recent:
                    key = (finding.kind, finding.summary[:100])
                    if key not in seen_log_keys:
                        seen_log_keys.add(key)
                        delta_findings.append(finding)

                is_new_screen = sig not in visited_sigs
                visited_sigs[sig] = visited_sigs.get(sig, 0) + 1
                stale_steps = 0 if is_new_screen else stale_steps + 1
                stuck_count = stuck_count + 1 if sig == last_sig else 0
                last_sig = sig

                if current_pkg in PERMISSION_PACKAGES:
                    allow_el = _find_permission_allow_element(elements)
                    if allow_el is not None:
                        tx, ty = allow_el.center
                        self.adb.tap(tx, ty)
                        self._sleep(self.config.step_delay_sec)
                        self._log(f"[Bước {step_index}] Tự chấp nhận quyền: {allow_el.label}")
                        result.steps.append(
                            StepRecord(
                                step_index=step_index,
                                profile_name=active_profile.name,
                                theme=active_profile.theme,
                                screen_name="Hộp thoại cấp quyền Android",
                                screen_signature=sig,
                                current_package=current_pkg,
                                screenshot_path=shot_path,
                                som_path=som_path,
                                elements_count=len(elements),
                                action=f'auto_allow_permission "{allow_el.label}" @({tx},{ty})',
                                reason="Tự động chấp nhận hộp thoại quyền hệ thống.",
                                status="auto",
                                logcat_delta_findings=delta_findings,
                                raw_xml=raw_xml,
                                elements=elements,
                                screen_size=actual_size,
                            )
                        )
                        continue

                if stale_steps >= self.config.max_stale_steps:
                    self._log(f"[Bước {step_index}] Dừng do lặp {stale_steps} bước không thấy màn mới.")
                    result.steps.append(
                        StepRecord(
                            step_index=step_index,
                            profile_name=active_profile.name,
                            theme=active_profile.theme,
                            screen_name=f"Màn lặp ({sig[:6]})",
                            screen_signature=sig,
                            current_package=current_pkg,
                            screenshot_path=shot_path,
                            som_path=som_path,
                            elements_count=len(elements),
                            action="stop_stale",
                            reason=f"Đã qua {stale_steps} bước liên tiếp không thấy màn mới.",
                            status="stopped",
                            logcat_delta_findings=delta_findings,
                            raw_xml=raw_xml,
                            elements=elements,
                            screen_size=actual_size,
                        )
                    )
                    result.stop_reason = f"stale_limit ({self.config.max_stale_steps})"
                    break

                if stuck_count >= self.config.max_stuck_steps:
                    recovery = "scroll_down" if stuck_count == self.config.max_stuck_steps else "back"
                    if recovery == "scroll_down":
                        x1, y1, x2, y2 = self.adb.scroll("scroll_down", actual_size[0], actual_size[1])
                        flow_step = FlowStep(
                            action_type="scroll",
                            x=x1,
                            y=y1,
                            x2=x2,
                            y2=y2,
                            direction="scroll_down",
                            wait_sec=self.config.step_delay_sec,
                            theme=active_profile.theme,
                            note="auto_recovery_scroll",
                        )
                    else:
                        self.adb.keyevent("back")
                        flow_step = FlowStep(
                            action_type="back",
                            wait_sec=self.config.step_delay_sec,
                            theme=active_profile.theme,
                            note="auto_recovery_back",
                        )
                    self._sleep(self.config.step_delay_sec)
                    self._log(f"[Bước {step_index}] Tự gỡ kẹt: {recovery}")
                    result.flow_steps.append(flow_step)
                    result.steps.append(
                        StepRecord(
                            step_index=step_index,
                            profile_name=active_profile.name,
                            theme=active_profile.theme,
                            screen_name=f"Màn kẹt ({sig[:6]})",
                            screen_signature=sig,
                            current_package=current_pkg,
                            screenshot_path=shot_path,
                            som_path=som_path,
                            elements_count=len(elements),
                            action=f"auto_recovery_{recovery}",
                            reason=f"Màn hình không đổi sau {stuck_count} bước.",
                            status="recovered",
                            logcat_delta_findings=delta_findings,
                            raw_xml=raw_xml,
                            elements=elements,
                            screen_size=actual_size,
                        )
                    )
                    continue

                prompt = _build_explore_prompt(
                    mission=self.config.mission,
                    target_package=self.config.package,
                    screen_size=actual_size,
                    step_index=step_index,
                    max_steps=start_idx + self.config.max_steps - 1,
                    current_package=current_pkg,
                    screen_sig=sig,
                    elements=elements,
                    history=result.steps,
                    visited_sigs=visited_sigs,
                    stuck_count=stuck_count,
                    strategy=self.config.strategy,
                    scenarios=self.config.scenarios,
                    forbidden_labels=self.config.forbidden_labels,
                )
                image_for_vlm = som_path or shot_path
                try:
                    vlm_resp = self.vlm.complete_vision_json(
                        EXPLORE_SYSTEM_PROMPT,
                        prompt,
                        [image_for_vlm],
                    )
                    result.total_input_tokens += vlm_resp.input_tokens
                    result.total_output_tokens += vlm_resp.output_tokens
                    decision = vlm_resp.parsed_json
                    latency_ms = vlm_resp.latency_ms
                except VlmError as exc:
                    self._log(f"[Bước {step_index}] Lỗi VLM: {exc}")
                    result.steps.append(
                        StepRecord(
                            step_index=step_index,
                            profile_name=active_profile.name,
                            theme=active_profile.theme,
                            screen_name=f"Lỗi VLM ({sig[:6]})",
                            screen_signature=sig,
                            current_package=current_pkg,
                            screenshot_path=shot_path,
                            som_path=som_path,
                            elements_count=len(elements),
                            action="vlm_error",
                            reason=str(exc),
                            status="error",
                            logcat_delta_findings=delta_findings,
                            raw_xml=raw_xml,
                            elements=elements,
                            screen_size=actual_size,
                        )
                    )
                    result.stop_reason = f"vlm_error: {exc}"
                    break

                self._update_scenarios(scenario_map, decision.get("scenario_updates"))
                screen_name = str(decision.get("screen_name") or f"Màn {sig[:6]}").strip()
                reason = str(decision.get("reason") or "").strip()
                action_desc, flow_step, should_stop, act_status = self._execute_vlm_action(
                    decision, elements, actual_size, active_profile.theme
                )
                self._log(f"[Bước {step_index}/{start_idx + self.config.max_steps - 1}] {screen_name} ({actual_size[0]}x{actual_size[1]}) → {action_desc}")
                if flow_step is not None:
                    result.flow_steps.append(flow_step)

                result.steps.append(
                    StepRecord(
                        step_index=step_index,
                        profile_name=active_profile.name,
                        theme=active_profile.theme,
                        screen_name=screen_name,
                        screen_signature=sig,
                        current_package=current_pkg,
                        screenshot_path=shot_path,
                        som_path=som_path,
                        elements_count=len(elements),
                        action=action_desc,
                        reason=reason,
                        status=act_status,
                        latency_ms=latency_ms,
                        logcat_delta_findings=delta_findings,
                        raw_xml=raw_xml,
                        elements=elements,
                        screen_size=actual_size,
                    )
                )

                if should_stop:
                    result.stop_reason = "vlm_done"
                    break
            else:
                result.stop_reason = f"max_steps ({self.config.max_steps})"

            if (
                not self._is_stopped()
                and capture_legacy_dark
                and self.config.test_dark_mode
                and not active_profile.dark_mode
            ):
                self._log("Bật Dark mode để chụp kiểm tra tương phản...")
                self.adb.set_dark_mode(True)
                self._sleep(max(0.8, self.config.step_delay_sec))
                dark_idx = len(result.steps) + 1
                shot_path, som_path, elements, current_pkg, sig, raw_xml, actual_size = self._capture_step_snapshot(
                    screenshots_dir,
                    som_dir,
                    dark_idx,
                    "dark",
                    screen_size,
                    profile_name="dark",
                    make_som=False,
                )
                result.steps.append(
                    StepRecord(
                        step_index=dark_idx,
                        profile_name="dark",
                        theme="dark",
                        screen_name="Kiểm tra Dark mode",
                        screen_signature=sig,
                        current_package=current_pkg,
                        screenshot_path=shot_path,
                        som_path=som_path,
                        elements_count=len(elements),
                        action="capture_dark_mode",
                        reason="Bật chế độ tối (cmd uimode night yes) để soi tương phản và màu hardcode.",
                        status="ok",
                        raw_xml=raw_xml,
                        elements=elements,
                        screen_size=actual_size,
                    )
                )

            if self.config.collect_perf:
                result.perf = self._safe_call("get_perf_snapshot", self.config.package)
            result.scenario_results = list(scenario_map.values())
            logcat_path, findings = self._collect_logcat(output_dir)
            result.logcat_path = logcat_path
            result.logcat_findings = findings
            result.video_path = self._stop_video_if_running(output_dir)
            result.unique_screens = len({(s.screen_signature, s.profile_name, s.theme) for s in result.steps})
            return result
        finally:
            self._stop_video_if_running(output_dir)
            if restore_after:
                self._restore_device(
                    used_offline=active_profile.offline,
                    used_orientation=active_profile.orientation != "portrait",
                )

    def _replay_flow_steps(
        self,
        flow_steps: list[FlowStep],
        *,
        profile: TestProfile,
        screenshots_dir: Path,
        som_dir: Path,
        step_offset: int = 0,
        flow_label: str = "replay",
    ) -> list[StepRecord]:
        self._log(f"Đang replay profile '{profile.name}' ({len(flow_steps)} thao tác)...")
        screen_size = self._prepare_device(
            profile=profile,
            install_apk=False,
            start_video=False,
        )
        steps: list[StepRecord] = []
        step_num = step_offset + 1
        shot_path, _, elements, current_pkg, sig, raw_xml, actual_size = self._capture_step_snapshot(
            screenshots_dir,
            som_dir,
            step_num,
            profile.theme,
            screen_size,
            profile_name=profile.name,
            make_som=False,
        )
        steps.append(
            StepRecord(
                step_index=step_num,
                profile_name=profile.name,
                theme=profile.theme,
                screen_name=f"Màn khởi đầu ({profile.name})",
                screen_signature=sig,
                current_package=current_pkg,
                screenshot_path=shot_path,
                som_path=None,
                elements_count=len(elements),
                action="launch",
                reason=f"{flow_label} profile={profile.name}",
                status="ok",
                raw_xml=raw_xml,
                elements=elements,
                screen_size=actual_size,
            )
        )

        for fs in flow_steps:
            if self._is_stopped():
                self._log("Đã dừng replay theo yêu cầu.")
                break
            step_num += 1
            if fs.action_type == "tap" and fs.x is not None and fs.y is not None:
                self.adb.tap(fs.x, fs.y)
            elif fs.action_type == "long_press" and fs.x is not None and fs.y is not None:
                if hasattr(self.adb, "long_press"):
                    self.adb.long_press(fs.x, fs.y)
                else:
                    self.adb.swipe(fs.x, fs.y, fs.x, fs.y, duration_ms=800)
            elif fs.action_type == "double_tap" and fs.x is not None and fs.y is not None:
                if hasattr(self.adb, "double_tap"):
                    self.adb.double_tap(fs.x, fs.y)
                else:
                    self.adb.tap(fs.x, fs.y)
                    self.adb.tap(fs.x, fs.y)
            elif (
                fs.action_type == "scroll"
                and fs.x is not None
                and fs.y is not None
                and fs.x2 is not None
                and fs.y2 is not None
            ):
                self.adb.swipe(fs.x, fs.y, fs.x2, fs.y2, duration_ms=350)
            elif fs.action_type == "input_text":
                if fs.x is not None and fs.y is not None:
                    self.adb.tap(fs.x, fs.y)
                    self._sleep(0.3)
                if fs.text:
                    self.adb.input_text(fs.text)
            elif fs.action_type == "back":
                self.adb.keyevent("back")
            elif fs.action_type == "enter":
                self.adb.keyevent("enter")
            elif fs.action_type == "hide_keyboard":
                self._safe_call("hide_keyboard")
            self._sleep(max(0.4, fs.wait_sec))

            shot_path, _, elements, current_pkg, sig, raw_xml, actual_size = self._capture_step_snapshot(
                screenshots_dir,
                som_dir,
                step_num,
                profile.theme,
                screen_size,
                profile_name=profile.name,
                make_som=False,
            )
            steps.append(
                StepRecord(
                    step_index=step_num,
                    profile_name=profile.name,
                    theme=profile.theme,
                    screen_name=fs.note or f"Bước {step_num} ({profile.name})",
                    screen_signature=sig,
                    current_package=current_pkg,
                    screenshot_path=shot_path,
                    som_path=None,
                    elements_count=len(elements),
                    action=fs.action_type,
                    reason=fs.note or flow_label,
                    status="ok",
                    raw_xml=raw_xml,
                    elements=elements,
                    screen_size=actual_size,
                )
            )
        return steps

    def run_matrix(self) -> ExplorationResult:
        """Explore once on profile #1, then replay zero-VLM across all remaining profiles."""
        profiles = self.config.matrix_profiles
        if not profiles:
            return self.run_explore()
        if len(profiles) == 1:
            return self.run_explore(profile=profiles[0], capture_legacy_dark=False)

        output_dir = Path(self.config.output_dir)
        screenshots_dir = output_dir / "screenshots"
        som_dir = output_dir / "som"
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        som_dir.mkdir(parents=True, exist_ok=True)

        first = profiles[0]
        try:
            self._log(f"Khám phá AI trên profile đầu tiên: {first.name}")
            result = self.run_explore(
                profile=first,
                install_apk=True,
                restore_after=False,
                capture_legacy_dark=False,
            )
            result.mode = "matrix"
            result.profiles_run = [first.name]
            seen_findings = {(f.kind, f.summary[:100]) for f in result.logcat_findings}

            for extra in profiles[1:]:
                if self._is_stopped():
                    result.stop_reason = "user_stopped"
                    break
                result.profiles_run.append(extra.name)
                extra_steps = self._replay_flow_steps(
                    result.flow_steps,
                    profile=extra,
                    screenshots_dir=screenshots_dir,
                    som_dir=som_dir,
                    step_offset=len(result.steps),
                    flow_label="matrix_replay",
                )
                result.steps.extend(extra_steps)
                logcat_text = self.adb.dump_logcat(max_lines=1500)
                for f in parse_logcat_issues(logcat_text, package=self.config.package):
                    key = (f.kind, f.summary[:100])
                    if key not in seen_findings:
                        seen_findings.add(key)
                        result.logcat_findings.append(f)

            if self.config.collect_perf:
                result.perf = self._safe_call("get_perf_snapshot", self.config.package)
            result.unique_screens = len({(s.screen_signature, s.profile_name, s.theme) for s in result.steps})
            return result
        finally:
            self._restore_device(
                used_offline=any(p.offline for p in profiles),
                used_orientation=any(p.orientation != "portrait" for p in profiles),
            )

    def run_replay(self, flow_path: Path) -> ExplorationResult:
        """Replay a recorded_flow.json via ADB with zero VLM calls during navigation."""
        flow_data = json.loads(Path(flow_path).read_text(encoding="utf-8"))
        raw_steps = flow_data.get("steps") or []
        flow_steps = [FlowStep.from_dict(s) for s in raw_steps]

        output_dir = Path(self.config.output_dir)
        screenshots_dir = output_dir / "screenshots"
        som_dir = output_dir / "som"
        screenshots_dir.mkdir(parents=True, exist_ok=True)

        profiles = self.config.matrix_profiles or [
            TestProfile(
                name="light",
                dark_mode=False,
                wm_size=self.config.wm_size,
                density=self.config.density,
                font_scale=self.config.font_scale,
                orientation="auto" if self.config.platform == "web" else "portrait",
            )
        ]

        result = ExplorationResult(
            mode="replay",
            package=self.config.package,
            screen_size=(1080, 2400),
            flow_steps=flow_steps,
            profiles_run=[p.name for p in profiles],
        )

        try:
            if self.config.apk_path is not None:
                self._log(f"Đang cài APK: {self.config.apk_path.name}")
                self.adb.install_apk(
                    self.config.apk_path,
                    grant_permissions=self.config.grant_permissions,
                )
            for idx, profile in enumerate(profiles):
                if self._is_stopped():
                    result.stop_reason = "user_stopped"
                    break
                new_steps = self._replay_flow_steps(
                    flow_steps,
                    profile=profile,
                    screenshots_dir=screenshots_dir,
                    som_dir=som_dir,
                    step_offset=len(result.steps),
                    flow_label=f"replay({Path(flow_path).name})",
                )
                result.steps.extend(new_steps)
                if idx == 0:
                    result.screen_size = self.adb.get_screen_size()
                    result.device_info = self._safe_call("get_device_info")

            if (
                not self._is_stopped()
                and self.config.test_dark_mode
                and not any(s.theme == "dark" for s in result.steps)
            ):
                self.adb.set_dark_mode(True)
                self._sleep(max(0.8, self.config.step_delay_sec))
                step_num = len(result.steps) + 1
                shot_path, _, elements, current_pkg, sig, raw_xml, actual_size = self._capture_step_snapshot(
                    screenshots_dir,
                    som_dir,
                    step_num,
                    "dark",
                    result.screen_size,
                    profile_name="dark",
                    make_som=False,
                )
                result.steps.append(
                    StepRecord(
                        step_index=step_num,
                        profile_name="dark",
                        theme="dark",
                        screen_name="Kiểm tra Dark mode (replay)",
                        screen_signature=sig,
                        current_package=current_pkg,
                        screenshot_path=shot_path,
                        som_path=None,
                        elements_count=len(elements),
                        action="capture_dark_mode",
                        reason="Bật chế độ tối để kiểm tra tương phản.",
                        status="ok",
                        raw_xml=raw_xml,
                        elements=elements,
                        screen_size=actual_size,
                    )
                )

            if self.config.collect_perf:
                result.perf = self._safe_call("get_perf_snapshot", self.config.package)
            logcat_path, findings = self._collect_logcat(output_dir)
            result.logcat_path = logcat_path
            result.logcat_findings = findings
            result.unique_screens = len({(s.screen_signature, s.profile_name, s.theme) for s in result.steps})
            if not result.stop_reason:
                result.stop_reason = "replay_completed"
            return result
        finally:
            self._restore_device(
                used_offline=any(p.offline for p in profiles),
                used_orientation=any(p.orientation != "portrait" for p in profiles),
            )
