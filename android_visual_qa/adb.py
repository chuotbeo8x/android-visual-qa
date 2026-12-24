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
    "app_switch": 187,
}

_SIZE_RE = re.compile(r"(\d+)\s*x\s*(\d+)")
_FOCUS_PKG_RE = re.compile(
    r"(?:mCurrentFocus|mFocusedApp|topResumedActivity|mResumedActivity)[^\n]*?\s"
    r"([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+)/"
)
_AAPT_PKG_RE = re.compile(r"package:\s+name='([^']+)'")


class AdbError(RuntimeError):
    """Raised when an ADB operation fails."""


@dataclass
class LogcatFinding:
    kind: str  # "crash" | "anr" | "flutter_overflow" | "flutter_exception"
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
    """Extract crashes, ANRs, Flutter RenderFlex overflows, and widget exceptions."""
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
        # Prefer Override size when wm size override is active.
        for label in ("Override size:", "Physical size:"):
            for line in text.splitlines():
                if label in line:
                    match = _SIZE_RE.search(line)
                    if match:
                        return (int(match.group(1)), int(match.group(2)))
        match = _SIZE_RE.search(text)
        if match:
            return (int(match.group(1)), int(match.group(2)))
        return (1080, 2400)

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

    def clear_logcat(self) -> None:
        self.run(["logcat", "-c"], timeout=10.0, check=False)

    def dump_logcat(self, max_lines: int = 2000) -> str:
        res = self.run(
            ["logcat", "-d", "-v", "threadtime", "-t", str(max_lines)],
            timeout=20.0,
            check=False,
        )
        return res.stdout_text
