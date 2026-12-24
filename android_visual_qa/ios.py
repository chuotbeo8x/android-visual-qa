"""iOS device driver via WebDriverAgent (WDA) HTTP API and Xcode simctl/devicectl."""

from __future__ import annotations

import base64
import json
import os
import plistlib
import re
import shutil
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from .adb import PNG_MAGIC, AdbError, CommandRunner, DeviceInfo, PerfSnapshot, _default_runner
from .annotator import get_image_size
from .config import DEFAULT_WDA_URL


class IosError(AdbError):
    """Raised when an iOS WDA, simctl, or devicectl operation fails."""


def resolve_wda_url(explicit: str | None = None) -> str:
    """Resolve WebDriverAgent base URL from explicit value, WDA_URL env var, or default."""
    raw = (explicit or "").strip() or os.environ.get("WDA_URL", "").strip() or DEFAULT_WDA_URL
    return raw.rstrip("/")


def detect_bundle_id_from_app(app_path: Path) -> str | None:
    """Extract CFBundleIdentifier from an iOS .app bundle directory or .ipa archive."""
    path = Path(app_path)
    if not path.exists():
        return None
    try:
        if path.is_dir():
            plist_file = path / "Info.plist"
            if not plist_file.is_file():
                return None
            data = plistlib.loads(plist_file.read_bytes())
            bid = str(data.get("CFBundleIdentifier") or "").strip()
            return bid or None
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path, "r") as zf:
                for info in zf.infolist():
                    norm = info.filename.replace("\\", "/")
                    parts = norm.split("/")
                    if (
                        len(parts) == 3
                        and parts[0] == "Payload"
                        and parts[1].endswith(".app")
                        and parts[2] == "Info.plist"
                    ):
                        data = plistlib.loads(zf.read(info.filename))
                        bid = str(data.get("CFBundleIdentifier") or "").strip()
                        return bid or None
    except Exception:
        return None
    return None


def _short_ios_type(raw_type: str) -> str:
    t = (raw_type or "").strip()
    if t.startswith("XCUIElementType"):
        return t[len("XCUIElementType") :]
    return t


_IOS_EDITABLE_TYPES = {"TextField", "SecureTextField", "SearchField", "TextView"}
_IOS_CHECKABLE_TYPES = {"Switch", "CheckBox", "RadioButton"}
_IOS_SCROLLABLE_TYPES = {"ScrollView", "Table", "CollectionView", "WebView"}
_IOS_CLICKABLE_TYPES = {
    "Button",
    "Link",
    "Cell",
    "MenuItem",
    "Tab",
    "SegmentedControl",
}
_IOS_SKIP_CONTAINER_TYPES = {"Application", "Window"}


def convert_wda_xml_to_android_xml(wda_xml: str, scale: float = 3.0) -> str:
    """Convert WDA /source?format=xml output into Android uiautomator XML.

    Logical point bounds from WDA are multiplied by `scale` so coordinates match
    the pixel dimensions of WDA /screenshot PNGs and work directly with
    `ui_tree.py` and `detectors.py`.
    """
    if not wda_xml or "<" not in wda_xml:
        return ""
    try:
        root = ET.fromstring(wda_xml[wda_xml.find("<") :])
    except ET.ParseError:
        return ""

    eff_scale = scale if scale and scale > 0 else 1.0
    hierarchy = ET.Element("hierarchy", {"rotation": "0"})

    for elem in root.iter():
        raw_type = elem.attrib.get("type") or elem.tag
        short_type = _short_ios_type(raw_type)
        if short_type in _IOS_SKIP_CONTAINER_TYPES:
            continue

        visible = (elem.attrib.get("visible") or "true").strip().lower()
        if visible == "false":
            continue

        try:
            x = float(elem.attrib["x"])
            y = float(elem.attrib["y"])
            w = float(elem.attrib["width"])
            h = float(elem.attrib["height"])
        except (KeyError, TypeError, ValueError):
            continue

        if w <= 0 or h <= 0:
            continue

        x1 = int(round(x * eff_scale))
        y1 = int(round(y * eff_scale))
        x2 = int(round((x + w) * eff_scale))
        y2 = int(round((y + h) * eff_scale))
        if x2 <= x1 or y2 <= y1:
            continue

        enabled = (elem.attrib.get("enabled") or "true").strip().lower() != "false"
        accessible = (elem.attrib.get("accessible") or "false").strip().lower() == "true"
        label = (elem.attrib.get("label") or "").strip()
        value = (elem.attrib.get("value") or "").strip()
        name = (elem.attrib.get("name") or "").strip()

        editable = short_type in _IOS_EDITABLE_TYPES
        checkable = short_type in _IOS_CHECKABLE_TYPES
        scrollable = short_type in _IOS_SCROLLABLE_TYPES
        clickable = enabled and (
            short_type in _IOS_CLICKABLE_TYPES
            or editable
            or checkable
            or (short_type == "Image" and accessible)
            or (short_type == "Other" and accessible and bool(label or name))
        )

        # Map semantic class name to Android-compatible suffix so short_type & detectors work cleanly.
        if editable:
            cls_name = "android.widget.EditText"
        elif checkable:
            cls_name = "android.widget.Switch"
        elif short_type == "Button":
            cls_name = "android.widget.Button"
        elif short_type == "StaticText":
            cls_name = "android.widget.TextView"
        elif short_type == "Image":
            cls_name = "android.widget.ImageView"
        else:
            cls_name = f"ios.{short_type or 'View'}"

        if short_type in ("StaticText", "Button", "TextField", "SearchField", "Link"):
            text = label or value
        else:
            text = label
        content_desc = name or label
        password = "true" if short_type == "SecureTextField" else "false"

        ET.SubElement(
            hierarchy,
            "node",
            {
                "class": cls_name,
                "text": text,
                "content-desc": content_desc,
                "resource-id": name,
                "bounds": f"[{x1},{y1}][{x2},{y2}]",
                "clickable": "true" if clickable else "false",
                "scrollable": "true" if scrollable else "false",
                "editable": "true" if editable else "false",
                "checkable": "true" if checkable else "false",
                "long-clickable": "true" if clickable else "false",
                "password": password,
                "focused": "false",
            },
        )

    return ET.tostring(hierarchy, encoding="unicode")


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    data = None
    headers: dict[str, str] = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        if not raw.strip():
            return {}
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}


def check_wda_status(wda_url: str | None = None, timeout: float = 0.8) -> tuple[bool, dict[str, Any]]:
    """Probe WebDriverAgent /status endpoint without raising."""
    url = resolve_wda_url(wda_url)
    try:
        data = _http_json(f"{url}/status", method="GET", timeout=timeout)
        return (True, data)
    except Exception:
        return (False, {})


def _parse_simctl_runtime_version(runtime_key: str) -> str:
    # e.g. "com.apple.CoreSimulator.SimRuntime.iOS-17-5" -> "17.5"
    match = re.search(r"iOS-(\d+)-(\d+)(?:-(\d+))?", runtime_key)
    if not match:
        return runtime_key.rsplit(".", 1)[-1]
    parts = [g for g in match.groups() if g is not None]
    return ".".join(parts)


def list_ios_simulators(
    runner: CommandRunner | None = None,
    *,
    booted_only: bool = True,
) -> list[dict[str, Any]]:
    """List iOS Simulators available via `xcrun simctl list devices -j`."""
    run_cmd = runner or _default_runner
    if runner is None and not shutil.which("xcrun"):
        return []
    try:
        res = run_cmd(["xcrun", "simctl", "list", "devices", "-j"], 8.0)
    except Exception:
        return []
    if res.returncode != 0:
        return []
    try:
        data = json.loads(res.stdout_text)
    except json.JSONDecodeError:
        return []

    devices: list[dict[str, Any]] = []
    for runtime_key, entries in (data.get("devices") or {}).items():
        if "iOS" not in runtime_key or not isinstance(entries, list):
            continue
        ios_ver = _parse_simctl_runtime_version(runtime_key)
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            state = str(entry.get("state") or "")
            if booted_only and state != "Booted":
                continue
            if not entry.get("isAvailable", True):
                continue
            udid = str(entry.get("udid") or "").strip()
            if not udid:
                continue
            devices.append(
                {
                    "serial": udid,
                    "state": state,
                    "platform": "ios",
                    "is_emulator": True,
                    "is_simulator": True,
                    "model": str(entry.get("name") or "iOS Simulator"),
                    "manufacturer": "Apple",
                    "android_version": ios_ver,
                    "abi": "arm64",
                    "screen_size": None,
                    "density_dpi": 480,
                }
            )
    return devices


def list_ios_physical_devices(runner: CommandRunner | None = None) -> list[dict[str, Any]]:
    """List USB-connected iPhones via `xcrun devicectl` or fallback `idevice_id`."""
    run_cmd = runner or _default_runner
    devices: list[dict[str, Any]] = []

    if runner is not None or shutil.which("xcrun"):
        try:
            res = run_cmd(
                ["xcrun", "devicectl", "list", "devices", "--json-output", "-"],
                5.0,
            )
            if res.returncode == 0 and res.stdout_text.strip():
                data = json.loads(res.stdout_text)
                for entry in (data.get("result") or {}).get("devices") or []:
                    if not isinstance(entry, dict):
                        continue
                    hw = entry.get("hardwareProperties") or {}
                    dev = entry.get("deviceProperties") or {}
                    conn = entry.get("connectionProperties") or {}
                    plat = str(hw.get("platform") or "").lower()
                    if plat and "ios" not in plat:
                        continue
                    tunnel = str(conn.get("tunnelState") or "").lower()
                    if tunnel in ("unavailable", "disconnected"):
                        continue
                    udid = str(hw.get("udid") or entry.get("identifier") or "").strip()
                    if not udid:
                        continue
                    devices.append(
                        {
                            "serial": udid,
                            "state": "device",
                            "platform": "ios",
                            "is_emulator": False,
                            "is_simulator": False,
                            "model": str(dev.get("name") or hw.get("marketingName") or "iPhone"),
                            "manufacturer": "Apple",
                            "android_version": str(dev.get("osVersionNumber") or ""),
                            "abi": str(hw.get("cpuType") or "arm64"),
                            "screen_size": None,
                            "density_dpi": 480,
                        }
                    )
                if devices:
                    return devices
        except Exception:
            pass

    if runner is None and shutil.which("idevice_id"):
        try:
            res = run_cmd(["idevice_id", "-l"], 5.0)
            if res.returncode == 0:
                for line in res.stdout_text.splitlines():
                    udid = line.strip()
                    if udid:
                        devices.append(
                            {
                                "serial": udid,
                                "state": "device",
                                "platform": "ios",
                                "is_emulator": False,
                                "is_simulator": False,
                                "model": "iPhone (USB)",
                                "manufacturer": "Apple",
                                "android_version": "",
                                "abi": "arm64",
                                "screen_size": None,
                                "density_dpi": 480,
                            }
                        )
        except Exception:
            pass
    return devices


def list_ios_devices(
    wda_url: str | None = None,
    runner: CommandRunner | None = None,
) -> list[dict[str, Any]]:
    """Return booted iOS Simulators, USB iPhones, or an active WDA-only device."""
    devices = list_ios_simulators(runner=runner, booted_only=True)
    seen = {d["serial"] for d in devices}
    for d in list_ios_physical_devices(runner=runner):
        if d["serial"] not in seen:
            devices.append(d)
            seen.add(d["serial"])

    if not devices:
        ok, status_data = check_wda_status(wda_url, timeout=0.6)
        if ok:
            val = status_data.get("value") if isinstance(status_data.get("value"), dict) else {}
            os_info = val.get("os") if isinstance(val.get("os"), dict) else {}
            devices.append(
                {
                    "serial": f"wda@{resolve_wda_url(wda_url)}",
                    "state": "device",
                    "platform": "ios",
                    "is_emulator": False,
                    "is_simulator": False,
                    "model": str(os_info.get("name") or "iOS Device (WDA)"),
                    "manufacturer": "Apple",
                    "android_version": str(os_info.get("version") or ""),
                    "abi": "arm64",
                    "screen_size": None,
                    "density_dpi": 480,
                }
            )
    return devices


def _font_scale_to_ios_content_size(scale: float | None) -> str:
    if scale is None or scale <= 1.05:
        return "large"
    if scale <= 1.15:
        return "extra-large"
    if scale <= 1.38:
        return "extra-extra-large"
    if scale <= 1.48:
        return "extra-extra-extra-large"
    return "accessibility-medium"


def _parse_simctl_listapps(raw_text: str, *, third_party_only: bool) -> list[str]:
    """Parse `xcrun simctl listapps <udid>` output (plist XML or OpenStep text)."""
    stripped = raw_text.strip()
    if not stripped:
        return []
    pkgs: set[str] = set()
    if stripped.startswith("<?xml") or stripped.startswith("<plist"):
        try:
            data = plistlib.loads(stripped.encode("utf-8"))
            if isinstance(data, dict):
                for bid, meta in data.items():
                    if not isinstance(meta, dict):
                        continue
                    app_type = str(meta.get("ApplicationType") or "").lower()
                    if third_party_only and app_type == "system":
                        continue
                    pkgs.add(str(meta.get("CFBundleIdentifier") or bid))
                return sorted(pkgs)
        except Exception:
            pass

    # Fallback regex parsing for OpenStep property list format printed by simctl.
    block_re = re.compile(r'"([^"]+)"\s*=\s*\{(.*?)\n\s*\};', re.DOTALL)
    for match in block_re.finditer(raw_text):
        key, body = match.group(1), match.group(2)
        if third_party_only and re.search(r'ApplicationType\s*=\s*"?System"?', body, re.IGNORECASE):
            continue
        bid_match = re.search(r'CFBundleIdentifier\s*=\s*"([^"]+)"', body)
        pkgs.add(bid_match.group(1) if bid_match else key)
    return sorted(pkgs)


class IosClient:
    """iOS automation client speaking the same duck-typed interface as `AdbClient`."""

    def __init__(
        self,
        udid: str | None = None,
        wda_url: str | None = None,
        *,
        is_simulator: bool | None = None,
        runner: CommandRunner | None = None,
        timeout_sec: float = 30.0,
    ) -> None:
        raw_udid = (udid or "").strip()
        self.serial: str | None = None if raw_udid.startswith("wda@") else (raw_udid or None)
        self.wda_url = resolve_wda_url(wda_url)
        self._runner = runner or _default_runner
        self.timeout_sec = timeout_sec
        self._session_id: str | None = None
        self._scale: float = 3.0
        self._logical_size: tuple[int, int] | None = None
        self._pixel_size: tuple[int, int] | None = None
        self._is_simulator = is_simulator
        self._log_mark_ts: float = time.time()

    def _detect_is_simulator(self) -> bool:
        if self._is_simulator is not None:
            return self._is_simulator
        if not self.serial:
            self._is_simulator = False
            return False
        sims = list_ios_simulators(runner=self._runner, booted_only=False)
        self._is_simulator = any(s["serial"] == self.serial for s in sims)
        return self._is_simulator

    def _wda_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        full_url = f"{self.wda_url}{path}"
        try:
            return _http_json(
                full_url,
                method=method,
                payload=payload,
                timeout=timeout or self.timeout_sec,
            )
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:400]
            except Exception:
                pass
            raise IosError(f"WDA {method} {path} lỗi HTTP {exc.code}: {body}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise IosError(
                f"Không kết nối được WebDriverAgent tại {self.wda_url}. "
                "Hãy khởi động WebDriverAgent (Xcode / Appium) trên máy Mac "
                "và kiểm tra port 8100 (hoặc đặt biến môi trường WDA_URL)."
            ) from exc

    def _ensure_session(self) -> str:
        if self._session_id:
            return self._session_id
        status = self._wda_request("GET", "/status", timeout=8.0)
        sid = status.get("sessionId")
        if not sid and isinstance(status.get("value"), dict):
            sid = status["value"].get("sessionId")
        if sid:
            self._session_id = str(sid)
            return self._session_id
        created = self._wda_request(
            "POST",
            "/session",
            {"capabilities": {"alwaysMatch": {}}},
            timeout=20.0,
        )
        sid = created.get("sessionId") or (
            created.get("value", {}).get("sessionId") if isinstance(created.get("value"), dict) else None
        )
        if not sid:
            raise IosError(f"Không tạo được WDA session: {created}")
        self._session_id = str(sid)
        return self._session_id

    def _session_path(self, suffix: str) -> str:
        return f"/session/{self._ensure_session()}{suffix}"

    def _get_logical_size(self) -> tuple[int, int]:
        try:
            data = self._wda_request("GET", self._session_path("/window/size"), timeout=8.0)
            val = data.get("value") if isinstance(data.get("value"), dict) else {}
            w = int(round(float(val.get("width") or 0)))
            h = int(round(float(val.get("height") or 0)))
            if w > 0 and h > 0:
                self._logical_size = (w, h)
                return (w, h)
        except Exception:
            pass
        return self._logical_size or (393, 852)

    def _px_to_pt(self, x: int, y: int) -> tuple[int, int]:
        s = self._scale if self._scale > 0 else 1.0
        return (int(round(x / s)), int(round(y / s)))

    def _simctl_udid(self) -> str:
        return self.serial or "booted"

    def detect_package_from_app(self, app_path: Path) -> str | None:
        return detect_bundle_id_from_app(app_path)

    def detect_package_from_apk(self, apk_path: Path) -> str | None:
        """Alias kept for duck-typed compatibility with callers of AdbClient."""
        return detect_bundle_id_from_app(apk_path)

    def install_app(self, app_path: Path, grant_permissions: bool = True) -> None:
        path = Path(app_path)
        if not path.exists():
            raise IosError(f"Không tìm thấy file app iOS: {path}")
        if self._detect_is_simulator():
            res = self._runner(
                ["xcrun", "simctl", "install", self._simctl_udid(), str(path)],
                120.0,
            )
            if res.returncode != 0:
                raise IosError(f"xcrun simctl install thất bại: {res.stderr_text or res.stdout_text}")
            return
        if self.serial and (self._runner is not _default_runner or shutil.which("xcrun")):
            res = self._runner(
                [
                    "xcrun",
                    "devicectl",
                    "device",
                    "install",
                    "app",
                    "--device",
                    self.serial,
                    str(path),
                ],
                120.0,
            )
            if res.returncode == 0:
                return
            if shutil.which("pymobiledevice3"):
                res2 = self._runner(["pymobiledevice3", "apps", "install", str(path)], 120.0)
                if res2.returncode == 0:
                    return
            raise IosError(f"Không cài được app lên iPhone: {res.stderr_text or res.stdout_text}")
        raise IosError(
            "Không tìm thấy xcrun/devicectl để cài file .ipa/.app lên iPhone. "
            "Bạn có thể cài sẵn app trên iPhone rồi bỏ trống ô file cài."
        )

    def install_apk(self, apk_path: Path, grant_permissions: bool = True) -> None:
        self.install_app(apk_path, grant_permissions=grant_permissions)

    def launch_app(self, package: str, activity: str | None = None) -> None:
        try:
            self._wda_request(
                "POST",
                self._session_path("/wda/apps/launch"),
                {"bundleId": package},
                timeout=20.0,
            )
            return
        except IosError:
            if self._detect_is_simulator():
                res = self._runner(
                    ["xcrun", "simctl", "launch", self._simctl_udid(), package],
                    20.0,
                )
                if res.returncode == 0:
                    return
            raise

    def force_stop(self, package: str) -> None:
        try:
            self._wda_request(
                "POST",
                self._session_path("/wda/apps/terminate"),
                {"bundleId": package},
                timeout=10.0,
            )
            return
        except IosError:
            if self._detect_is_simulator():
                self._runner(
                    ["xcrun", "simctl", "terminate", self._simctl_udid(), package],
                    10.0,
                )

    def clear_app_data(self, package: str) -> None:
        # iOS does not expose a generic pm clear command; keep safe no-op.
        return None

    def screencap(self, dest_path: Path) -> Path:
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        wda_err: Exception | None = None
        try:
            data = self._wda_request("GET", "/screenshot", timeout=15.0)
            raw_b64 = data.get("value")
            if isinstance(raw_b64, str) and raw_b64.strip():
                img_bytes = base64.b64decode(raw_b64)
                if img_bytes.startswith(PNG_MAGIC):
                    dest_path.write_bytes(img_bytes)
                    self._update_scale_from_png(dest_path)
                    return dest_path
        except Exception as exc:
            wda_err = exc

        if self._detect_is_simulator():
            res = self._runner(
                ["xcrun", "simctl", "io", self._simctl_udid(), "screenshot", str(dest_path)],
                15.0,
            )
            if res.returncode == 0 and dest_path.exists():
                self._update_scale_from_png(dest_path)
                return dest_path

        raise IosError(f"Không chụp được màn hình iOS: {wda_err or 'WDA trả dữ liệu không hợp lệ'}")

    def _update_scale_from_png(self, png_path: Path) -> None:
        size = get_image_size(png_path)
        if not size:
            return
        self._pixel_size = size
        lw, lh = self._get_logical_size()
        if lw > 0 and size[0] > 0:
            ratio = size[0] / lw
            if 1.0 <= ratio <= 5.0:
                self._scale = round(ratio, 3)

    def get_screen_size(self) -> tuple[int, int]:
        if self._pixel_size:
            return self._pixel_size
        lw, lh = self._get_logical_size()
        s = self._scale if self._scale > 0 else 1.0
        return (int(round(lw * s)), int(round(lh * s)))

    def dump_ui_xml(self, retries: int = 2) -> str:
        last_xml = ""
        for attempt in range(max(1, retries)):
            try:
                data = self._wda_request("GET", "/source?format=xml", timeout=15.0)
                val = data.get("value")
                if isinstance(val, str) and "<" in val:
                    last_xml = val
                    return convert_wda_xml_to_android_xml(val, scale=self._scale)
            except IosError:
                if attempt + 1 >= retries:
                    return ""
                time.sleep(0.4)
        return convert_wda_xml_to_android_xml(last_xml, scale=self._scale) if last_xml else ""

    def get_current_package(self) -> str:
        try:
            data = self._wda_request("GET", "/wda/activeAppInfo", timeout=8.0)
            val = data.get("value") if isinstance(data.get("value"), dict) else {}
            return str(val.get("bundleId") or "").strip()
        except IosError:
            return ""

    def list_installed_packages(self, *, third_party_only: bool = True) -> list[str]:
        if self._detect_is_simulator():
            res = self._runner(
                ["xcrun", "simctl", "listapps", self._simctl_udid()],
                20.0,
            )
            if res.returncode != 0:
                raise IosError(f"Không lấy được danh sách app trên Simulator: {res.stderr_text or res.stdout_text}")
            return _parse_simctl_listapps(res.stdout_text, third_party_only=third_party_only)

        if self.serial and (self._runner is not _default_runner or shutil.which("xcrun")):
            res = self._runner(
                [
                    "xcrun",
                    "devicectl",
                    "device",
                    "info",
                    "apps",
                    "--device",
                    self.serial,
                    "--json-output",
                    "-",
                ],
                20.0,
            )
            if res.returncode == 0 and res.stdout_text.strip():
                try:
                    data = json.loads(res.stdout_text)
                    apps = (data.get("result") or {}).get("apps") or []
                    pkgs: set[str] = set()
                    for entry in apps:
                        if not isinstance(entry, dict):
                            continue
                        if third_party_only and str(entry.get("appType") or "").lower() == "system":
                            continue
                        bid = str(entry.get("bundleIdentifier") or "").strip()
                        if bid:
                            pkgs.add(bid)
                    return sorted(pkgs)
                except json.JSONDecodeError:
                    pass

        if self._runner is _default_runner and shutil.which("pymobiledevice3"):
            res = self._runner(["pymobiledevice3", "apps", "list"], 20.0)
            if res.returncode == 0 and res.stdout_text.strip():
                try:
                    data = json.loads(res.stdout_text)
                    if isinstance(data, dict):
                        pkgs = set()
                        for bid, meta in data.items():
                            if (
                                third_party_only
                                and isinstance(meta, dict)
                                and str(meta.get("ApplicationType") or "").lower() == "system"
                            ):
                                continue
                            pkgs.add(str(bid))
                        return sorted(pkgs)
                except json.JSONDecodeError:
                    pass

        raise IosError(
            "Không quét được danh sách app trên iPhone. Hãy cài sẵn app và dùng nút "
            "'Lấy app đang mở' (qua WebDriverAgent) hoặc nhập trực tiếp Bundle ID."
        )

    def tap(self, x: int, y: int) -> None:
        px, py = self._px_to_pt(x, y)
        payload = {
            "actions": [
                {
                    "type": "pointer",
                    "id": "finger1",
                    "parameters": {"pointerType": "touch"},
                    "actions": [
                        {"type": "pointerMove", "duration": 0, "x": px, "y": py},
                        {"type": "pointerDown", "button": 0},
                        {"type": "pause", "duration": 60},
                        {"type": "pointerUp", "button": 0},
                    ],
                }
            ]
        }
        self._wda_request("POST", self._session_path("/actions"), payload, timeout=15.0)

    def long_press(self, x: int, y: int, duration_ms: int = 800) -> None:
        px, py = self._px_to_pt(x, y)
        self._wda_request(
            "POST",
            self._session_path("/wda/touchAndHold"),
            {"x": px, "y": py, "duration": max(0.2, duration_ms / 1000.0)},
            timeout=15.0,
        )

    def double_tap(self, x: int, y: int) -> None:
        px, py = self._px_to_pt(x, y)
        self._wda_request(
            "POST",
            self._session_path("/wda/doubleTap"),
            {"x": px, "y": py},
            timeout=15.0,
        )

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        from_x, from_y = self._px_to_pt(x1, y1)
        to_x, to_y = self._px_to_pt(x2, y2)
        self._wda_request(
            "POST",
            self._session_path("/wda/dragfromtoforduration"),
            {
                "fromX": from_x,
                "fromY": from_y,
                "toX": to_x,
                "toY": to_y,
                "duration": max(0.1, duration_ms / 1000.0),
            },
            timeout=15.0,
        )

    def scroll(self, direction: str, width: int, height: int) -> tuple[int, int, int, int]:
        cx = width // 2
        cy = height // 2
        if direction == "scroll_down":
            coords = (cx, int(height * 0.78), cx, int(height * 0.25))
        elif direction == "scroll_up":
            coords = (cx, int(height * 0.25), cx, int(height * 0.78))
        elif direction == "scroll_left":
            coords = (int(width * 0.20), cy, int(width * 0.80), cy)
        elif direction == "scroll_right":
            coords = (int(width * 0.80), cy, int(width * 0.20), cy)
        else:
            coords = (cx, int(height * 0.75), cx, int(height * 0.30))
        self.swipe(*coords, duration_ms=350)
        return coords

    def input_text(self, text: str) -> None:
        self._wda_request(
            "POST",
            self._session_path("/wda/keys"),
            {"value": list(text)},
            timeout=15.0,
        )

    def keyevent(self, key: str | int) -> None:
        k = str(key).strip().lower()
        if k == "back":
            w, h = self.get_screen_size()
            self.swipe(max(4, int(w * 0.02)), h // 2, int(w * 0.75), h // 2, duration_ms=260)
        elif k == "enter":
            self._wda_request("POST", self._session_path("/wda/keys"), {"value": ["\n"]}, timeout=10.0)
        elif k == "home":
            self._wda_request("POST", "/wda/homescreen", {}, timeout=10.0)

    def hide_keyboard(self) -> bool:
        try:
            self._wda_request("POST", self._session_path("/wda/keyboard/dismiss"), {}, timeout=8.0)
            return True
        except IosError:
            return False

    def open_deep_link(self, uri: str, package: str = "") -> None:
        if self._detect_is_simulator():
            res = self._runner(["xcrun", "simctl", "openurl", self._simctl_udid(), uri], 15.0)
            if res.returncode == 0:
                return
        self._wda_request("POST", self._session_path("/url"), {"url": uri}, timeout=15.0)

    def set_dark_mode(self, enabled: bool) -> None:
        mode = "dark" if enabled else "light"
        if self._detect_is_simulator():
            self._runner(["xcrun", "simctl", "ui", self._simctl_udid(), "appearance", mode], 10.0)
            return
        try:
            self._wda_request(
                "POST",
                self._session_path("/wda/device/appearance"),
                {"name": mode},
                timeout=8.0,
            )
        except IosError:
            pass

    def set_font_scale(self, scale: float | None) -> None:
        if not self._detect_is_simulator():
            return
        cat = _font_scale_to_ios_content_size(scale)
        self._runner(["xcrun", "simctl", "ui", self._simctl_udid(), "content_size", cat], 10.0)

    def set_orientation(self, orientation: str) -> None:
        norm = orientation.strip().lower()
        wda_ori = "LANDSCAPE" if norm == "landscape" else "PORTRAIT"
        try:
            self._wda_request(
                "POST",
                self._session_path("/orientation"),
                {"orientation": wda_ori},
                timeout=10.0,
            )
        except IosError:
            pass

    def set_wm_size(self, size: str | None) -> None:
        return None

    def set_density(self, density: int | None) -> None:
        return None

    def set_animations_enabled(self, enabled: bool) -> None:
        return None

    def set_offline(self, offline: bool) -> None:
        return None

    def set_stay_awake(self, enabled: bool) -> None:
        return None

    def ensure_screen_awake(self) -> None:
        try:
            self._wda_request("POST", "/wda/unlock", {}, timeout=8.0)
        except IosError:
            pass

    def get_device_info(self) -> DeviceInfo:
        model = "iOS Simulator" if self._detect_is_simulator() else "iPhone"
        os_ver = ""
        try:
            data = self._wda_request("GET", "/wda/device/info", timeout=8.0)
            val = data.get("value") if isinstance(data.get("value"), dict) else {}
            model = str(val.get("name") or val.get("model") or model)
            os_ver = str(val.get("osVersion") or "")
        except IosError:
            pass
        size = self.get_screen_size()
        dpi = int(round((self._scale if self._scale > 0 else 3.0) * 160))
        return DeviceInfo(
            serial=self.serial or f"wda@{self.wda_url}",
            model=model,
            manufacturer="Apple",
            android_version=os_ver,
            sdk_int=0,
            abi="arm64",
            screen_size=size,
            density_dpi=dpi,
            platform="ios",
        )

    def get_perf_snapshot(self, package: str) -> PerfSnapshot:
        return PerfSnapshot()

    def clear_logcat(self) -> None:
        self._log_mark_ts = time.time()

    def dump_logcat(self, max_lines: int = 2000) -> str:
        diag_dir = Path.home() / "Library" / "Logs" / "DiagnosticReports"
        if not diag_dir.is_dir():
            return ""
        chunks: list[str] = []
        for entry in sorted(diag_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if entry.suffix.lower() not in (".ips", ".crash"):
                continue
            try:
                if entry.stat().st_mtime < self._log_mark_ts:
                    continue
                content = entry.read_text(encoding="utf-8", errors="replace")
                chunks.append(f"=== iOS Crash Report: {entry.name} ===\n{content[:4000]}")
            except OSError:
                continue
        if not chunks:
            return ""
        joined = "\n\n".join(chunks)
        lines = joined.splitlines()
        return "\n".join(lines[-max_lines:])
