"""ADB client wrapper, input escaping, device toggles, and logcat issue parsing."""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

KEYCODES: dict[str, int] = {
    "home": 3,
    "back": 4,
    "enter": 66,
    "delete": 67,
    "tab": 61,
    "escape": 111,
    "app_switch": 187,
    "wakeup": 224,
}

_SIZE_RE = re.compile(r"(\d+)\s*x\s*(\d+)")
_DENSITY_RE = re.compile(r"(\d+)")
_FOCUS_PKG_RE = re.compile(
    r"(?:mCurrentFocus|mFocusedApp|topResumedActivity|mResumedActivity)[^\n]*?\s"
    r"([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+)/"
)
_AAPT_PKG_RE = re.compile(r"package:\s+name='([^']+)'")
_TOTAL_PSS_RE = re.compile(r"TOTAL(?:\s+PSS)?:\s*(\d+)")
_JANKY_RE = re.compile(r"Janky frames:\s*(\d+)\s*\(([0-9.]+)%\)")
_TOTAL_FRAMES_RE = re.compile(r"Total frames rendered:\s*(\d+)")


class AdbError(RuntimeError):
    """Raised when an ADB operation fails."""


@dataclass
class DeviceInfo:
    serial: str = ""
    model: str = ""
    manufacturer: str = ""
    android_version: str = ""
    sdk_int: int = 0
    abi: str = ""
    screen_size: tuple[int, int] = (1080, 2400)
    density_dpi: int = 420
    platform: str = "android"

    @property
    def os_label(self) -> str:
        if self.platform == "web":
            return "Web"
        return "iOS" if self.platform == "ios" else "Android"

    def to_dict(self) -> dict[str, object]:
        return {
            "platform": self.platform,
            "serial": self.serial,
            "model": self.model,
            "manufacturer": self.manufacturer,
            "android_version": self.android_version,
            "sdk_int": self.sdk_int,
            "abi": self.abi,
            "screen_size": list(self.screen_size),
            "density_dpi": self.density_dpi,
        }


@dataclass
class PerfSnapshot:
    pss_total_mb: float | None = None
    janky_frames_pct: float | None = None
    total_frames: int | None = None
    lcp_ms: float | None = None
    cls_score: float | None = None
    fcp_ms: float | None = None
    ttfb_ms: float | None = None
    js_heap_mb: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "pss_total_mb": self.pss_total_mb,
            "janky_frames_pct": self.janky_frames_pct,
            "total_frames": self.total_frames,
            "lcp_ms": self.lcp_ms,
            "cls_score": self.cls_score,
            "fcp_ms": self.fcp_ms,
            "ttfb_ms": self.ttfb_ms,
            "js_heap_mb": self.js_heap_mb,
        }


@dataclass
class LogcatFinding:
    kind: str  # "crash" | "native_crash" | "anr" | "oom" | "flutter_overflow" | "flutter_exception" | "unhandled_exception" | "strict_mode"
    summary: str
    snippet: str

    def to_dict(self) -> dict[str, str]:
        return {
            "kind": self.kind,
            "summary": self.summary,
            "snippet": self.snippet,
        }


@dataclass
class CommandResult:
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def stdout_text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")

    @property
    def stderr_text(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")


CommandRunner = Callable[[list[str], float], CommandResult]


def _default_runner(cmd: list[str], timeout: float) -> CommandResult:
    proc = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    return CommandResult(proc.returncode, proc.stdout, proc.stderr)


def escape_adb_input_text(text: str) -> str:
    """Escape text safely for `adb shell input text`.

    Replaces spaces with `%s` (ADB convention) and shell-quotes the resulting token
    so characters like &, ;, (, ), ', ", $ do not break the remote shell.
    """
    adb_encoded = text.replace("%", "%%").replace(" ", "%s")
    return shlex.quote(adb_encoded)


def parse_logcat_issues(logcat_text: str, package: str = "") -> list[LogcatFinding]:
    """Extract crashes, native crashes, ANRs, OOM, StrictMode, and Flutter exceptions."""
    if not logcat_text:
        return []

    lines = logcat_text.splitlines()
    findings: list[LogcatFinding] = []
    seen_keys: set[tuple[str, str]] = set()
    i = 0

    def add_finding(kind: str, summary: str, start: int, end: int) -> None:
        summary_clean = " ".join(summary.split())[:200]
        key = (kind, summary_clean[:100])
        if key in seen_keys:
            return
        seen_keys.add(key)
        snippet = "\n".join(lines[max(0, start) : min(len(lines), end)])
        findings.append(LogcatFinding(kind=kind, summary=summary_clean, snippet=snippet[:2500]))

    while i < len(lines):
        line = lines[i]
        if "FATAL EXCEPTION" in line:
            block_end = min(len(lines), i + 25)
            block_text = "\n".join(lines[i:block_end])
            if not package or package in block_text or "AndroidRuntime" in block_text:
                reason = line
                for j in range(i + 1, min(len(lines), i + 6)):
                    if "Exception" in lines[j] or "Error:" in lines[j]:
                        reason = lines[j]
                        break
                add_finding("crash", reason, i, block_end)
                i += 1
                continue

        if "Fatal signal " in line or "SIGSEGV" in line or "SIGABRT" in line:
            block_end = min(len(lines), i + 20)
            block_text = "\n".join(lines[i:block_end])
            if not package or package in block_text or "DEBUG" in line or "libc" in line:
                add_finding("native_crash", line, i, block_end)
                i += 1
                continue

        if "OutOfMemoryError" in line:
            add_finding("oom", line, i, min(len(lines), i + 15))
            i += 1
            continue

        if "ANR in " in line:
            if not package or package in line:
                add_finding("anr", line, i, min(len(lines), i + 20))
                i += 1
                continue

        if "A RenderFlex overflowed by" in line:
            add_finding("flutter_overflow", line, max(0, i - 2), min(len(lines), i + 12))
            i += 1
            continue

        if "EXCEPTION CAUGHT BY" in line:
            reason = line
            for j in range(i + 1, min(len(lines), i + 8)):
                if lines[j].strip() and "══" not in lines[j]:
                    reason = f"{line.strip()} — {lines[j].strip()}"
                    break
            add_finding("flutter_exception", reason, i, min(len(lines), i + 18))
            i += 1
            continue

        if "Unhandled Exception:" in line:
            add_finding("unhandled_exception", line, i, min(len(lines), i + 15))
            i += 1
            continue

        if "StrictMode policy violation" in line:
            if not package or package in line or (i + 1 < len(lines) and package in "\n".join(lines[i : i + 10])):
                add_finding("strict_mode", line, i, min(len(lines), i + 12))
                i += 1
                continue

        if "[WEB_JS_ERROR]" in line:
            add_finding("web_js_error", line.replace("[WEB_JS_ERROR]", "").strip() or line, i, min(len(lines), i + 5))
            i += 1
            continue

        if "[WEB_CONSOLE_ERROR]" in line:
            add_finding("web_console_error", line.replace("[WEB_CONSOLE_ERROR]", "").strip() or line, i, min(len(lines), i + 3))
            i += 1
            continue

        if "[WEB_HTTP_ERROR]" in line:
            add_finding("web_http_error", line.replace("[WEB_HTTP_ERROR]", "").strip() or line, i, min(len(lines), i + 2))
            i += 1
            continue

        if "[WEB_BROKEN_IMAGE]" in line:
            add_finding("web_broken_image", line.replace("[WEB_BROKEN_IMAGE]", "").strip() or line, i, min(len(lines), i + 2))
            i += 1
            continue

        if "[WEB_HORIZONTAL_OVERFLOW]" in line:
            add_finding("web_horizontal_overflow", line.replace("[WEB_HORIZONTAL_OVERFLOW]", "").strip() or line, i, min(len(lines), i + 2))
            i += 1
            continue

        if "[WEB_A11Y_CONTRAST]" in line:
            add_finding("web_a11y_contrast", line.replace("[WEB_A11Y_CONTRAST]", "").strip() or line, i, min(len(lines), i + 2))
            i += 1
            continue

        if "[WEB_A11Y_VIOLATION]" in line:
            add_finding("web_a11y_violation", line.replace("[WEB_A11Y_VIOLATION]", "").strip() or line, i, min(len(lines), i + 2))
            i += 1
            continue

        if "[WEB_CLS_SHIFT]" in line:
            add_finding("web_cls_shift", line.replace("[WEB_CLS_SHIFT]", "").strip() or line, i, min(len(lines), i + 2))
            i += 1
            continue

        i += 1

    return findings


class AdbClient:
    """Thin, testable wrapper over the `adb` CLI."""

    def __init__(
        self,
        serial: str | None = None,
        adb_path: str | None = None,
        runner: CommandRunner | None = None,
    ) -> None:
        self.serial = serial
        self.adb_path = adb_path or shutil.which("adb") or "adb"
        self._runner = runner or _default_runner

    def _base_cmd(self, include_serial: bool = True) -> list[str]:
        cmd = [self.adb_path]
        if include_serial and self.serial:
            cmd.extend(["-s", self.serial])
        return cmd

    def run(
        self,
        args: list[str],
        *,
        timeout: float = 30.0,
        include_serial: bool = True,
        check: bool = True,
    ) -> CommandResult:
        cmd = self._base_cmd(include_serial=include_serial) + args
        try:
            result = self._runner(cmd, timeout)
        except FileNotFoundError as exc:
            raise AdbError(
                f"Không tìm thấy lệnh adb ({self.adb_path}). Hãy cài Android platform-tools và thêm vào PATH."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"Lệnh adb quá thời gian ({timeout}s): {' '.join(args)}") from exc

        if check and result.returncode != 0:
            err = (result.stderr_text or result.stdout_text).strip()
            raise AdbError(f"adb {' '.join(args)} thất bại (exit {result.returncode}): {err}")
        return result

    def list_devices(self) -> list[tuple[str, str]]:
        """Return list of (serial, state) pairs from `adb devices`."""
        res = self.run(["devices"], include_serial=False, timeout=10.0)
        devices: list[tuple[str, str]] = []
        for line in res.stdout_text.splitlines()[1:]:
            parts = line.strip().split()
            if len(parts) >= 2:
                devices.append((parts[0], parts[1]))
        return devices

    def wait_for_device(self, timeout_sec: float = 120.0) -> None:
        self.run(["wait-for-device"], timeout=timeout_sec)
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            res = self.run(
                ["shell", "getprop", "sys.boot_completed"],
                timeout=10.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout_text.strip() == "1":
                return
            time.sleep(1.5)
        raise AdbError(f"Thiết bị/emulator chưa hoàn tất khởi động sau {timeout_sec:.0f}s.")

    def detect_package_from_apk(self, apk_path: Path) -> str | None:
        """Attempt to inspect package name via aapt2 or aapt if installed."""
        for tool in ("aapt2", "aapt"):
            exe = shutil.which(tool)
            if not exe:
                continue
            try:
                res = self._runner([exe, "dump", "badging", str(apk_path)], 15.0)
            except Exception:
                continue
            if res.returncode == 0:
                match = _AAPT_PKG_RE.search(res.stdout_text)
                if match:
                    return match.group(1)
        return None

    def install_apk(self, apk_path: Path, grant_permissions: bool = True) -> None:
        apk_path = Path(apk_path)
        if not apk_path.exists():
            raise AdbError(f"Không tìm thấy file APK: {apk_path}")

        args = ["install", "-r"]
        if grant_permissions:
            args.append("-g")
        args.append(str(apk_path))

        res = self.run(args, timeout=180.0, check=False)
        combined = f"{res.stdout_text}\n{res.stderr_text}".strip()
        if res.returncode != 0 or "Failure [" in combined:
            if "INSTALL_FAILED_NO_MATCHING_ABIS" in combined:
                raise AdbError(
                    "Cài APK thất bại do lệch kiến trúc CPU (INSTALL_FAILED_NO_MATCHING_ABIS). "
                    "APK chỉ chứa thư viện `arm64-v8a`, trong khi Android Emulator "
                    "trên máy Linux/VPS/CI KVM thường chạy `x86_64`. "
                    "Với app Flutter, hãy build bản hỗ trợ x86_64 bằng:\n"
                    "  flutter build apk --debug --target-platform android-x64"
                )
            raise AdbError(f"Cài APK thất bại ({apk_path.name}): {combined}")

    def launch_app(self, package: str, activity: str | None = None) -> None:
        if activity:
            component = activity if "/" in activity else f"{package}/{activity}"
            res = self.run(
                ["shell", "am", "start", "-n", component],
                timeout=20.0,
                check=False,
            )
            if res.returncode == 0 and "Error" not in res.stdout_text:
                return
        # Fallback to monkey launcher if explicit activity fails or is unset.
        self.run(
            ["shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1"],
            timeout=20.0,
        )

    def force_stop(self, package: str) -> None:
        self.run(["shell", "am", "force-stop", package], timeout=15.0, check=False)

    def clear_app_data(self, package: str) -> None:
        self.run(["shell", "pm", "clear", package], timeout=15.0, check=False)

    def get_screen_size(self) -> tuple[int, int]:
        res = self.run(["shell", "wm", "size"], timeout=10.0, check=False)
        text = res.stdout_text
        base_size: tuple[int, int] | None = None
        # Prefer Override size when wm size override is active.
        for label in ("Override size:", "Physical size:"):
            for line in text.splitlines():
                if label in line:
                    match = _SIZE_RE.search(line)
                    if match:
                        base_size = (int(match.group(1)), int(match.group(2)))
                        break
            if base_size is not None:
                break
        if base_size is None:
            match = _SIZE_RE.search(text)
            base_size = (int(match.group(1)), int(match.group(2))) if match else (1080, 2400)

        # Check current rotated/unfolded display size when device supports dumpsys output.
        disp = self.run(["shell", "dumpsys", "window", "displays"], timeout=10.0, check=False)
        if disp.returncode == 0 and disp.stdout_text:
            cur_match = re.search(r"\bcur=(\d+)x(\d+)", disp.stdout_text)
            if cur_match:
                cw, ch = int(cur_match.group(1)), int(cur_match.group(2))
                if cw > 0 and ch > 0:
                    return (cw, ch)
            rot_match = re.search(r"mCurrentRotation=(?:ROTATION_)?(90|270)\b", disp.stdout_text)
            if rot_match and base_size[0] < base_size[1]:
                return (base_size[1], base_size[0])
        return base_size

    def get_current_package(self) -> str:
        res = self.run(
            ["shell", "dumpsys", "window", "displays"],
            timeout=10.0,
            check=False,
        )
        text = res.stdout_text
        match = _FOCUS_PKG_RE.search(text)
        if match:
            return match.group(1)
        res2 = self.run(
            ["shell", "dumpsys", "activity", "activities"],
            timeout=10.0,
            check=False,
        )
        match2 = _FOCUS_PKG_RE.search(res2.stdout_text)
        return match2.group(1) if match2 else ""

    def list_installed_packages(self, *, third_party_only: bool = True) -> list[str]:
        args = ["shell", "pm", "list", "packages"]
        if third_party_only:
            args.append("-3")
        res = self.run(args, timeout=15.0, check=False)
        if res.returncode != 0:
            err = (res.stderr_text or res.stdout_text).strip()
            raise AdbError(f"Không lấy được danh sách app đã cài: {err}")
        pkgs: set[str] = set()
        for raw_line in res.stdout_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("package:"):
                line = line[len("package:"):].strip()
            if line and " " not in line:
                pkgs.add(line)
        return sorted(pkgs)

    def screencap(self, dest_path: Path) -> Path:
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        res = self.run(["exec-out", "screencap", "-p"], timeout=25.0, check=False)
        data = res.stdout
        if res.returncode != 0 or not data.startswith(PNG_MAGIC):
            err = res.stderr_text.strip()
            raise AdbError(
                f"Chụp ảnh màn hình thất bại hoặc dữ liệu PNG không hợp lệ "
                f"(exit={res.returncode}, bytes={len(data)}): {err}"
            )
        dest_path.write_bytes(data)
        return dest_path

    def dump_ui_xml(self, retries: int = 2) -> str:
        remote_path = "/sdcard/window_dump.xml"
        last_err = ""
        for attempt in range(retries):
            dump_res = self.run(
                ["shell", "uiautomator", "dump", remote_path],
                timeout=20.0,
                check=False,
            )
            cat_res = self.run(
                ["exec-out", "cat", remote_path],
                timeout=15.0,
                check=False,
            )
            if cat_res.returncode == 0 and "<hierarchy" in cat_res.stdout_text:
                return cat_res.stdout_text
            last_err = (dump_res.stderr_text or dump_res.stdout_text or cat_res.stderr_text).strip()
            if attempt + 1 < retries:
                time.sleep(0.8)
        # Return empty string so callers can fall back to vision coordinates gracefully.
        _ = last_err
        return ""

    def tap(self, x: int, y: int) -> None:
        self.run(["shell", "input", "tap", str(int(x)), str(int(y))], timeout=10.0)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self.run(
            [
                "shell",
                "input",
                "swipe",
                str(int(x1)),
                str(int(y1)),
                str(int(x2)),
                str(int(y2)),
                str(int(duration_ms)),
            ],
            timeout=15.0,
        )

    def scroll(self, direction: str, width: int, height: int) -> tuple[int, int, int, int]:
        """Scroll in natural direction ('down' reveals lower content) and return coords."""
        cx = width // 2
        cy = height // 2
        d = direction.strip().lower()
        if d in ("down", "scroll_down"):
            coords = (cx, int(height * 0.78), cx, int(height * 0.25))
        elif d in ("up", "scroll_up"):
            coords = (cx, int(height * 0.28), cx, int(height * 0.78))
        elif d in ("right", "scroll_right"):
            coords = (int(width * 0.85), cy, int(width * 0.15), cy)
        elif d in ("left", "scroll_left"):
            coords = (int(width * 0.15), cy, int(width * 0.85), cy)
        else:
            raise AdbError(f"Hướng cuộn không hợp lệ: {direction}")
        self.swipe(*coords, duration_ms=350)
        return coords

    def input_text(self, text: str) -> None:
        escaped = escape_adb_input_text(text)
        self.run(["shell", f"input text {escaped}"], timeout=15.0)

    def keyevent(self, key: str | int) -> None:
        if isinstance(key, str):
            code = KEYCODES.get(key.strip().lower())
            if code is None:
                if key.isdigit():
                    code = int(key)
                else:
                    raise AdbError(f"Phím không hỗ trợ: {key}")
        else:
            code = key
        self.run(["shell", "input", "keyevent", str(code)], timeout=10.0)

    def set_dark_mode(self, enabled: bool) -> None:
        mode = "yes" if enabled else "no"
        self.run(["shell", "cmd", "uimode", "night", mode], timeout=10.0, check=False)

    def set_wm_size(self, size: str | None) -> None:
        if size:
            self.run(["shell", "wm", "size", size], timeout=10.0, check=False)
        else:
            self.run(["shell", "wm", "size", "reset"], timeout=10.0, check=False)

    def set_font_scale(self, scale: float | None) -> None:
        value = "1.0" if scale is None else f"{scale:.2f}"
        self.run(
            ["shell", "settings", "put", "system", "font_scale", value],
            timeout=10.0,
            check=False,
        )

    def get_prop(self, name: str) -> str:
        res = self.run(["shell", "getprop", name], timeout=10.0, check=False)
        return res.stdout_text.strip() if res.returncode == 0 else ""

    def get_density(self) -> int:
        res = self.run(["shell", "wm", "density"], timeout=10.0, check=False)
        text = res.stdout_text
        for label in ("Override density:", "Physical density:"):
            for line in text.splitlines():
                if label in line:
                    match = _DENSITY_RE.search(line)
                    if match:
                        return int(match.group(1))
        match = _DENSITY_RE.search(text)
        return int(match.group(1)) if match else 420

    def get_device_info(self) -> DeviceInfo:
        sdk_raw = self.get_prop("ro.build.version.sdk")
        sdk_int = int(sdk_raw) if sdk_raw.isdigit() else 0
        return DeviceInfo(
            serial=self.serial or "",
            model=self.get_prop("ro.product.model"),
            manufacturer=self.get_prop("ro.product.manufacturer"),
            android_version=self.get_prop("ro.build.version.release"),
            sdk_int=sdk_int,
            abi=self.get_prop("ro.product.cpu.abi"),
            screen_size=self.get_screen_size(),
            density_dpi=self.get_density(),
        )

    def ensure_screen_awake(self) -> None:
        res = self.run(["shell", "dumpsys", "power"], timeout=10.0, check=False)
        text = res.stdout_text
        asleep = "mWakefulness=Asleep" in text or "Display Power: state=OFF" in text
        if asleep:
            self.keyevent("wakeup")
            time.sleep(0.4)
        self.run(["shell", "wm", "dismiss-keyguard"], timeout=10.0, check=False)

    def set_stay_awake(self, enabled: bool) -> None:
        mode = "usb" if enabled else "false"
        self.run(["shell", "svc", "power", "stayon", mode], timeout=10.0, check=False)

    def set_density(self, density: int | None) -> None:
        if density:
            self.run(["shell", "wm", "density", str(int(density))], timeout=10.0, check=False)
        else:
            self.run(["shell", "wm", "density", "reset"], timeout=10.0, check=False)

    def set_orientation(self, orientation: str) -> None:
        mode = orientation.strip().lower()
        if mode == "auto":
            self.run(
                ["shell", "settings", "put", "system", "accelerometer_rotation", "1"],
                timeout=10.0,
                check=False,
            )
            return
        rot = "1" if mode == "landscape" else "0"
        self.run(
            ["shell", "settings", "put", "system", "accelerometer_rotation", "0"],
            timeout=10.0,
            check=False,
        )
        self.run(
            ["shell", "settings", "put", "system", "user_rotation", rot],
            timeout=10.0,
            check=False,
        )

    def set_animations_enabled(self, enabled: bool) -> None:
        val = "1" if enabled else "0"
        for key in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
            self.run(["shell", "settings", "put", "global", key, val], timeout=10.0, check=False)

    def set_offline(self, offline: bool) -> None:
        action = "disable" if offline else "enable"
        self.run(["shell", "svc", "wifi", action], timeout=10.0, check=False)
        self.run(["shell", "svc", "data", action], timeout=10.0, check=False)

    def long_press(self, x: int, y: int, duration_ms: int = 800) -> None:
        self.swipe(x, y, x, y, duration_ms=duration_ms)

    def double_tap(self, x: int, y: int) -> None:
        self.tap(x, y)
        time.sleep(0.08)
        self.tap(x, y)

    def is_keyboard_shown(self) -> bool:
        res = self.run(["shell", "dumpsys", "input_method"], timeout=10.0, check=False)
        return "mInputShown=true" in res.stdout_text

    def hide_keyboard(self) -> bool:
        if self.is_keyboard_shown():
            self.keyevent("back")
            return True
        return False

    def open_deep_link(self, uri: str, package: str = "") -> None:
        args = ["shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", uri]
        if package:
            args.append(package)
        self.run(args, timeout=20.0, check=False)

    def get_perf_snapshot(self, package: str) -> PerfSnapshot:
        pss_mb: float | None = None
        janky_pct: float | None = None
        total_frames: int | None = None

        mem_res = self.run(["shell", "dumpsys", "meminfo", package], timeout=15.0, check=False)
        if mem_res.returncode == 0:
            match = _TOTAL_PSS_RE.search(mem_res.stdout_text)
            if match:
                pss_mb = round(int(match.group(1)) / 1024.0, 1)

        gfx_res = self.run(["shell", "dumpsys", "gfxinfo", package], timeout=15.0, check=False)
        if gfx_res.returncode == 0:
            tf_match = _TOTAL_FRAMES_RE.search(gfx_res.stdout_text)
            if tf_match:
                total_frames = int(tf_match.group(1))
            jk_match = _JANKY_RE.search(gfx_res.stdout_text)
            if jk_match:
                janky_pct = float(jk_match.group(2))

        return PerfSnapshot(
            pss_total_mb=pss_mb,
            janky_frames_pct=janky_pct,
            total_frames=total_frames,
        )

    def start_screenrecord(
        self, remote_path: str = "/sdcard/vqa_session.mp4", time_limit_sec: int = 180
    ) -> subprocess.Popen[bytes] | None:
        cmd = self._base_cmd(include_serial=True) + [
            "shell",
            "screenrecord",
            "--time-limit",
            str(min(180, max(10, int(time_limit_sec)))),
            remote_path,
        ]
        try:
            return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            return None

    def stop_screenrecord(
        self,
        proc: subprocess.Popen[bytes] | None,
        remote_path: str,
        local_dest: Path,
    ) -> Path | None:
        if proc is None:
            return None
        try:
            proc.terminate()
            proc.wait(timeout=8.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        # Allow MP4 moov atom flush on device.
        time.sleep(1.0)
        local_dest = Path(local_dest)
        local_dest.parent.mkdir(parents=True, exist_ok=True)
        pull_res = self.run(["pull", remote_path, str(local_dest)], timeout=60.0, check=False)
        self.run(["shell", "rm", "-f", remote_path], timeout=10.0, check=False)
        if pull_res.returncode == 0 and local_dest.exists() and local_dest.stat().st_size > 0:
            return local_dest
        return None

    def clear_logcat(self) -> None:
        self.run(["logcat", "-c"], timeout=10.0, check=False)

    def dump_logcat(self, max_lines: int = 2000) -> str:
        res = self.run(
            ["logcat", "-d", "-v", "threadtime", "-t", str(max_lines)],
            timeout=20.0,
            check=False,
        )
        return res.stdout_text
