"""Built-in loopback Web Control Panel for UI Visual QA (Android, iOS & Web; zero extra mandatory dependencies)."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import threading
import time
import urllib.parse
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .adb import AdbClient, AdbError
from .agent import ExplorationAgent
from .config import (
    BUILTIN_PROFILES,
    CHECKLISTS_DIR,
    DEFAULT_CHECKLIST_PATH,
    DEFAULT_FORBIDDEN_LABELS,
    DEFAULT_MISSION,
    DEFAULT_MODELS,
    DEFAULT_PACKAGE,
    DEFAULT_WDA_URL,
    FAIL_ON_CHOICES,
    PROVIDER_ENV_VARS,
    STRATEGY_CHOICES,
    TOOL_ROOT,
    EmulatorConfig,
    RunConfig,
    TestProfile,
    VlmConfig,
    default_mission_for_platform,
    detect_provider,
    mission_presets_for_platform,
    parse_profile_spec,
    resolve_checklist_path,
    resolve_custom_checklists_dir,
    resolve_writable_root,
)
from .detectors import DetectorConfig, parse_ignore_regions
from .emulator import EmulatorManager, check_kvm_status, find_emulator_binary
from .figma import resolve_figma_token
from .ios import IosClient, check_wda_status, detect_bundle_id_from_app, list_ios_devices
from .reporter import write_reports
from .visual_qa import VisualQaAnalyzer, evaluate_quality_gate, resolve_figma_pairs
from .vlm import create_vlm_client
from .web import WebClient, WebLoginManager, check_web_env, normalize_web_url

_SAFE_APK_RE = re.compile(r"^[A-Za-z0-9._-]+\.apk$", re.IGNORECASE)
_SAFE_APP_RE = re.compile(r"^[A-Za-z0-9._-]+\.(?:apk|ipa)$", re.IGNORECASE)
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SAFE_CHECKLIST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.md$")
_MAX_UPLOAD_BYTES = 500 * 1024 * 1024  # 500 MB
_MAX_CHECKLIST_BYTES = 200 * 1024  # 200 KB
UI_PLATFORM_CHOICES = ("android", "ios", "web", "all")


def detect_default_ui_platform() -> str:
    """Default Web UI mode matches the host OS: macOS -> ios, Windows/Linux -> android."""
    return "ios" if sys.platform == "darwin" else "android"


def _normalize_ui_platform(ui_platform: str | None) -> str:
    val = (ui_platform or detect_default_ui_platform()).strip().lower()
    if val not in UI_PLATFORM_CHOICES:
        raise ValueError(
            f"ui_platform không hợp lệ: {ui_platform!r}. Chọn: {', '.join(UI_PLATFORM_CHOICES)}"
        )
    return val


def _collect_env_state(ui_platform: str = "android") -> dict[str, Any]:
    plat = _normalize_ui_platform(ui_platform)
    pillow_ver = ""
    try:
        import PIL  # type: ignore[import-not-found]

        pillow_ver = str(getattr(PIL, "__version__", "installed"))
    except ImportError:
        pillow_ver = ""

    adb_path = shutil.which("adb") if plat in ("android", "all") else ""
    emu_path = find_emulator_binary() if plat in ("android", "all") else None
    kvm_ok, kvm_msg = check_kvm_status() if plat in ("android", "all") else (False, "")

    api_keys: dict[str, bool] = {}
    for provider in ("gemini", "claude", "openai"):
        api_keys[provider] = any(
            bool(os.environ.get(var, "").strip()) for var in PROVIDER_ENV_VARS[provider]
        )

    xcrun_path = shutil.which("xcrun") if plat in ("ios", "all") else ""
    wda_url = os.environ.get("WDA_URL", "").strip() or DEFAULT_WDA_URL
    wda_ok, _ = check_wda_status(wda_url, timeout=0.5) if plat in ("ios", "all") else (False, {})

    return {
        "ui_platform": plat,
        "python": sys.version.split()[0],
        "pillow": pillow_ver,
        "adb_path": adb_path or "",
        "emulator_path": emu_path or "",
        "kvm_ok": kvm_ok,
        "kvm_msg": kvm_msg,
        "xcrun_path": xcrun_path or "",
        "wda_url": wda_url,
        "wda_ok": wda_ok,
        "web_env": check_web_env(),
        "api_keys": api_keys,
        "figma_token_env": bool(resolve_figma_token()),
        "detected_provider": detect_provider(),
        "default_models": DEFAULT_MODELS,
        "writable_root": str(resolve_writable_root()),
    }


def _collect_devices(
    wda_url: str | None = None,
    *,
    ui_platform: str = "android",
) -> list[dict[str, Any]]:
    plat = _normalize_ui_platform(ui_platform)
    devices: list[dict[str, Any]] = []
    if plat in ("android", "all"):
        adb_path = shutil.which("adb")
        if adb_path:
            try:
                raw = AdbClient(adb_path=adb_path).list_devices()
            except AdbError:
                raw = []
            for serial, state in raw:
                item: dict[str, Any] = {
                    "serial": serial,
                    "state": state,
                    "platform": "android",
                    "is_emulator": serial.startswith("emulator-"),
                    "is_simulator": False,
                    "model": "",
                    "manufacturer": "",
                    "android_version": "",
                    "abi": "",
                    "screen_size": None,
                    "density_dpi": None,
                }
                if state == "device":
                    try:
                        info = AdbClient(serial=serial, adb_path=adb_path).get_device_info()
                        item.update(
                            {
                                "model": info.model,
                                "manufacturer": info.manufacturer,
                                "android_version": info.android_version,
                                "abi": info.abi,
                                "screen_size": list(info.screen_size),
                                "density_dpi": info.density_dpi,
                            }
                        )
                    except Exception:
                        pass
                devices.append(item)

    if plat in ("ios", "all"):
        devices.extend(list_ios_devices(wda_url=wda_url))
    return devices


def _resolve_online_serial(adb_path: str, explicit_serial: str | None) -> str:
    if explicit_serial and explicit_serial.strip():
        return explicit_serial.strip()
    devices = AdbClient(adb_path=adb_path).list_devices()
    for serial, state in devices:
        if state == "device":
            return serial
    raise AdbError("Chưa có thiết bị Android nào đang kết nối ở trạng thái device.")


def _detect_current_app(
    serial: str | None = None,
    *,
    platform: str = "android",
    wda_url: str = "",
) -> tuple[str, str]:
    if (platform or "android").strip().lower() == "ios":
        client = IosClient(udid=serial, wda_url=wda_url or None)
        pkg = client.get_current_package()
        target = client.serial or f"wda@{client.wda_url}"
        return (target, pkg)
    adb_path = shutil.which("adb")
    if not adb_path:
        raise AdbError("Không tìm thấy lệnh adb trong PATH.")
    target_serial = _resolve_online_serial(adb_path, serial)
    pkg = AdbClient(serial=target_serial, adb_path=adb_path).get_current_package()
    return (target_serial, pkg)


def _list_device_packages(
    serial: str | None = None,
    *,
    include_system: bool = False,
    platform: str = "android",
    wda_url: str = "",
) -> tuple[str, list[str], str]:
    if (platform or "android").strip().lower() == "ios":
        client = IosClient(udid=serial, wda_url=wda_url or None)
        packages = client.list_installed_packages(third_party_only=not include_system)
        current_pkg = client.get_current_package()
        target = client.serial or f"wda@{client.wda_url}"
        return (target, packages, current_pkg)
    adb_path = shutil.which("adb")
    if not adb_path:
        raise AdbError("Không tìm thấy lệnh adb trong PATH.")
    target_serial = _resolve_online_serial(adb_path, serial)
    client_adb = AdbClient(serial=target_serial, adb_path=adb_path)
    packages = client_adb.list_installed_packages(third_party_only=not include_system)
    current_pkg = ""
    try:
        current_pkg = client_adb.get_current_package()
    except AdbError:
        pass
    return (target_serial, packages, current_pkg)


def _sanitize_checklist_filename(raw_name: str) -> str:
    raw = (raw_name or "").strip()
    if not raw:
        raise ValueError("Tên file checklist không được để trống.")
    if "/" in raw or "\\" in raw or "\x00" in raw or ".." in raw:
        raise ValueError(f"Tên file checklist không hợp lệ (không được chứa đường dẫn): {raw_name!r}")
    if not raw.lower().endswith(".md"):
        raw = f"{raw}.md"
    if not _SAFE_CHECKLIST_RE.match(raw):
        raise ValueError(
            "Tên file checklist chỉ được dùng chữ cái không dấu, số, '.', '_', '-' và kết thúc bằng .md."
        )
    return raw


def _extract_checklist_title(path: Path) -> str:
    """Extract the first Markdown heading as a concise human-readable title."""
    try:
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("#"):
                heading = line.lstrip("#").strip()
                if heading:
                    return heading[:120]
            break
    except OSError:
        pass
    return path.stem


def _list_checklists(custom_dir: Path | None = None) -> list[dict[str, Any]]:
    cdir = Path(custom_dir) if custom_dir is not None else resolve_custom_checklists_dir()
    builtin_names: set[str] = set()
    custom_names: set[str] = set()
    if CHECKLISTS_DIR.exists():
        builtin_names = {p.name for p in CHECKLISTS_DIR.glob("*.md")}
    if cdir.exists():
        custom_names = {p.name for p in cdir.glob("*.md")}

    all_names = sorted(builtin_names | custom_names, key=lambda n: (0 if n == "default.md" else 1, n.lower()))
    items: list[dict[str, Any]] = []
    for fname in all_names:
        is_builtin = fname in builtin_names
        is_custom = fname in custom_names
        overridden = is_builtin and is_custom
        source = "overridden" if overridden else ("custom" if is_custom else "builtin")
        rel_path = f"custom_checklists/{fname}" if is_custom else f"checklists/{fname}"
        file_path = (cdir / fname) if is_custom else (CHECKLISTS_DIR / fname)
        items.append(
            {
                "name": Path(fname).stem,
                "title": _extract_checklist_title(file_path),
                "path": rel_path,
                "filename": fname,
                "builtin": is_builtin,
                "overridden": overridden,
                "source": source,
            }
        )
    return items


def _list_presets() -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    cfg_dir = TOOL_ROOT / "configs"
    if cfg_dir.exists():
        for p in sorted(cfg_dir.glob("*.json")):
            items.append({"name": p.stem, "filename": p.name})
    return items


def _sanitize_app_filename(raw_name: str, *, allowed_platform: str = "all") -> str:
    # Strictly drop any directory components or unsafe characters.
    base = Path(raw_name.replace("\\", "/")).name.strip()
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    plat = _normalize_ui_platform(allowed_platform)
    if plat == "android":
        if not base.lower().endswith(".apk"):
            raise ValueError("Bản Android chỉ chấp nhận file có đuôi .apk.")
        if not _SAFE_APK_RE.match(base) or base.startswith("."):
            raise ValueError(f"Tên file APK không hợp lệ: {raw_name!r}")
    elif plat == "ios":
        if not base.lower().endswith(".ipa"):
            raise ValueError("Bản iOS chỉ chấp nhận file có đuôi .ipa.")
        if not re.match(r"^[A-Za-z0-9._-]+\.ipa$", base, re.IGNORECASE) or base.startswith("."):
            raise ValueError(f"Tên file IPA không hợp lệ: {raw_name!r}")
    else:
        if not base.lower().endswith((".apk", ".ipa")):
            raise ValueError("Chỉ chấp nhận file có đuôi .apk (Android) hoặc .ipa (iOS).")
        if not _SAFE_APP_RE.match(base) or base.startswith("."):
            raise ValueError(f"Tên file ứng dụng không hợp lệ: {raw_name!r}")
    return base


def _sanitize_apk_filename(raw_name: str) -> str:
    return _sanitize_app_filename(raw_name, allowed_platform="android")


def _parse_matrix_from_payload(raw_matrix: Any) -> list[TestProfile]:
    if not raw_matrix:
        return []
    if isinstance(raw_matrix, str):
        tokens = [t.strip() for t in raw_matrix.split(",") if t.strip()]
    elif isinstance(raw_matrix, list):
        tokens = [str(t).strip() for t in raw_matrix if str(t).strip()]
    else:
        return []
    # Recombine inline specs if comma-separated string contained key=val parts.
    merged: list[str] = []
    buf = ""
    for tok in tokens:
        if ":" in tok or "=" not in tok:
            if buf:
                merged.append(buf)
            buf = tok
        else:
            buf = f"{buf},{tok}" if buf else tok
    if buf:
        merged.append(buf)
    return [parse_profile_spec(spec) for spec in merged]


def _resolve_checklist_path(raw: str, custom_dir: Path | None = None) -> Path:
    return resolve_checklist_path(raw, custom_dir=custom_dir)


def _build_run_config_from_payload(
    payload: dict[str, Any],
    run_output_dir: Path,
    custom_checklists_dir: Path | None = None,
) -> tuple[RunConfig, str, bool]:
    mode = str(payload.get("mode") or "run").strip().lower()
    if mode not in ("run", "replay", "audit", "compare", "figma-compare"):
        raise ValueError(f"Chế độ không hợp lệ: {mode!r}")

    no_vlm = bool(payload.get("no_vlm", False)) and mode in ("audit", "compare", "figma-compare")
    provider = str(payload.get("provider") or "").strip().lower() or "gemini"
    api_key = str(payload.get("api_key") or "").strip()
    base_url = str(payload.get("base_url") or "").strip()

    vlm_cfg = VlmConfig(
        provider="mock" if no_vlm else provider,
        model=str(payload.get("model") or "").strip(),
        qa_model=str(payload.get("qa_model") or "").strip(),
        api_key="" if no_vlm else api_key,
        base_url="" if no_vlm else base_url,
    )

    raw_checklists = payload.get("checklists") or []
    default_chk = (
        resolve_checklist_path("checklists/figma_fidelity.md", custom_dir=custom_checklists_dir)
        if mode == "figma-compare" and (CHECKLISTS_DIR / "figma_fidelity.md").exists()
        else resolve_checklist_path("checklists/default.md", custom_dir=custom_checklists_dir)
    )
    checklist_paths = [
        _resolve_checklist_path(str(c), custom_dir=custom_checklists_dir)
        for c in raw_checklists
        if str(c).strip()
    ] or [default_chk]

    matrix_profiles = _parse_matrix_from_payload(payload.get("matrix"))
    if payload.get("custom_profile"):
        custom_str = str(payload["custom_profile"]).strip()
        if custom_str:
            matrix_profiles.append(parse_profile_spec(custom_str))

    scenarios_raw = payload.get("scenarios") or []
    if isinstance(scenarios_raw, str):
        scenarios = [line.strip() for line in scenarios_raw.splitlines() if line.strip()]
    else:
        scenarios = [str(s).strip() for s in scenarios_raw if str(s).strip()]

    forbid_raw = payload.get("forbidden_labels")
    if forbid_raw is None:
        forbidden = list(DEFAULT_FORBIDDEN_LABELS)
    elif isinstance(forbid_raw, str):
        forbidden = [t.strip() for t in forbid_raw.replace("\n", ",").split(",") if t.strip()]
    else:
        forbidden = [str(t).strip() for t in forbid_raw if str(t).strip()]

    dl_raw = payload.get("deep_links") or []
    if isinstance(dl_raw, str):
        deep_links = [line.strip() for line in dl_raw.splitlines() if line.strip()]
    else:
        deep_links = [str(s).strip() for s in dl_raw if str(s).strip()]

    det_payload = payload.get("detectors") or {}
    raw_ignore_regions = payload.get("ignore_regions")
    if raw_ignore_regions is None:
        raw_ignore_regions = det_payload.get("ignore_regions") or []
    detectors = DetectorConfig(
        enabled=bool(det_payload.get("enabled", True)),
        min_touch_dp=float(det_payload.get("min_touch_dp", 44.0)),
        overlap_ratio_threshold=float(det_payload.get("overlap_ratio_threshold", 0.35)),
        check_contrast=bool(det_payload.get("check_contrast", True)),
        min_contrast_ratio=float(det_payload.get("min_contrast_ratio", 3.0)),
        ignore_regions=parse_ignore_regions(raw_ignore_regions),
        baseline_diff_threshold=float(
            payload.get("threshold") or det_payload.get("baseline_diff_threshold", 0.02)
        ),
    )

    apk_str = str(payload.get("apk_path") or "").strip()
    baseline_str = str(payload.get("baseline_dir") or "").strip()
    density_val = payload.get("density")
    font_val = payload.get("font_scale")
    wm_size_val = str(payload.get("wm_size") or "").strip() or None

    platform = str(payload.get("platform") or "android").strip().lower()
    if platform not in ("android", "ios", "web"):
        platform = "android"
    wda_url = str(payload.get("wda_url") or "").strip()
    raw_web_url = str(payload.get("web_url") or "").strip()
    norm_web_url = ""
    if platform == "web" and mode in ("run", "replay"):
        norm_web_url = normalize_web_url(raw_web_url)
    elif raw_web_url:
        norm_web_url = normalize_web_url(raw_web_url)
    pkg_str = str(payload.get("package") or DEFAULT_PACKAGE).strip() or DEFAULT_PACKAGE
    if platform == "web" and norm_web_url and pkg_str == DEFAULT_PACKAGE:
        pkg_str = urllib.parse.urlparse(norm_web_url).netloc or norm_web_url
    storage_state_raw = str(payload.get("web_storage_state") or "").strip()
    ignore_file_raw = str(payload.get("ignore_file") or "").strip()

    def _split_list(val: Any) -> list[str]:
        if not val:
            return []
        if isinstance(val, str):
            return [t.strip() for t in val.replace("\n", ",").split(",") if t.strip()]
        return [str(t).strip() for t in val if str(t).strip()]

    strategy_val = str(payload.get("strategy") or "breadth").strip().lower()
    mask_selectors = _split_list(payload.get("mask_selectors"))
    expect_texts = _split_list(payload.get("expect_texts"))
    forbid_texts = _split_list(payload.get("forbid_texts"))
    mission_val = str(payload.get("mission") or "").strip() or default_mission_for_platform(
        platform, strategy=strategy_val
    )

    cfg = RunConfig(
        apk_path=Path(apk_str) if apk_str else None,
        package=pkg_str,
        activity=str(payload.get("activity") or "").strip(),
        serial=str(payload.get("serial") or "").strip() or None,
        platform=platform,
        wda_url=wda_url,
        web_url=norm_web_url,
        web_browser=str(payload.get("web_browser") or "auto").strip().lower() or "auto",
        web_headless=bool(payload.get("web_headless", True)),
        web_storage_state=Path(storage_state_raw) if storage_state_raw else None,
        web_full_page=bool(payload.get("web_full_page", False)),
        web_trace=bool(payload.get("web_trace", False)),
        mask_selectors=mask_selectors,
        ignore_file=Path(ignore_file_raw) if ignore_file_raw else None,
        expect_texts=expect_texts,
        forbid_texts=forbid_texts,
        output_dir=run_output_dir,
        max_steps=max(1, min(100, int(payload.get("max_steps") or 15))),
        step_delay_sec=max(0.2, float(payload.get("step_delay_sec") or 1.2)),
        mission=mission_val,
        checklist_path=checklist_paths[0],
        checklist_paths=checklist_paths,
        extra_checklist_rules=str(payload.get("extra_checklist_rules") or "").strip(),
        test_dark_mode=bool(payload.get("test_dark_mode", False)),
        wm_size=wm_size_val,
        density=int(density_val) if str(density_val or "").strip() else None,
        font_scale=float(font_val) if str(font_val or "").strip() else None,
        grant_permissions=bool(payload.get("grant_permissions", True)),
        strategy=strategy_val,
        scenarios=scenarios,
        forbidden_labels=forbidden,
        deep_links=deep_links,
        matrix_profiles=matrix_profiles,
        baseline_dir=Path(baseline_str) if baseline_str else None,
        fail_on=str(payload.get("fail_on") or "none").strip().lower(),
        keep_awake=bool(payload.get("keep_awake", True)),
        disable_animations=bool(payload.get("disable_animations", True)),
        record_video=bool(payload.get("record_video", False)),
        collect_perf=bool(payload.get("collect_perf", True)),
        clear_data_before_run=bool(payload.get("clear_data_before_run", False)),
        detectors=detectors,
        vlm=vlm_cfg,
        emulator=EmulatorConfig(
            avd_name=str(payload.get("avd") or "").strip() or None,
            headless=not bool(payload.get("show_emulator", False)),
        ),
    )
    return (cfg, mode, no_vlm)


class JobManager:
    """Manages a single active background Visual QA run with live log streaming."""

    def __init__(self, base_output_dir: Path, custom_checklists_dir: Path | None = None) -> None:
        self.base_output_dir = Path(base_output_dir)
        self.base_output_dir.mkdir(parents=True, exist_ok=True)
        self.custom_checklists_dir = (
            Path(custom_checklists_dir).resolve()
            if custom_checklists_dir is not None
            else resolve_custom_checklists_dir().resolve()
        )
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._state: dict[str, Any] = {
            "job_id": "",
            "status": "idle",  # idle | running | completed | gate_failed | failed | stopped
            "mode": "",
            "started_at": None,
            "finished_at": None,
            "logs": [],
            "exit_code": None,
            "gate_passed": None,
            "gate_message": "",
            "report_url": "",
            "output_dir": "",
            "run_folder": "",
            "error": "",
        }

    def is_running(self) -> bool:
        with self._lock:
            return self._state["status"] == "running"

    def append_log(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        with self._lock:
            self._state["logs"].append(line)
            if len(self._state["logs"]) > 2000:
                self._state["logs"] = self._state["logs"][-2000:]

    def snapshot(self, since: int = 0) -> dict[str, Any]:
        with self._lock:
            logs = self._state["logs"]
            start = max(0, min(since, len(logs)))
            return {
                "job_id": self._state["job_id"],
                "status": self._state["status"],
                "mode": self._state["mode"],
                "started_at": self._state["started_at"],
                "finished_at": self._state["finished_at"],
                "new_logs": logs[start:],
                "next_index": len(logs),
                "exit_code": self._state["exit_code"],
                "gate_passed": self._state["gate_passed"],
                "gate_message": self._state["gate_message"],
                "report_url": self._state["report_url"],
                "output_dir": self._state["output_dir"],
                "run_folder": self._state["run_folder"],
                "error": self._state["error"],
            }

    def request_stop(self) -> bool:
        with self._lock:
            if self._state["status"] != "running":
                return False
            self._stop_event.set()
        self.append_log("Đang gửi tín hiệu dừng an toàn (chờ hoàn tất bước hiện tại & khôi phục thiết bị)...")
        return True

    def start_job(self, payload: dict[str, Any]) -> tuple[str, str]:
        with self._lock:
            if self._state["status"] == "running":
                raise RuntimeError("Đang có một phiên kiểm thử khác đang chạy. Hãy đợi xong hoặc bấm Dừng.")
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            mode = str(payload.get("mode") or "run").strip().lower()
            run_folder = f"{mode}_{stamp}"
            run_dir = self.base_output_dir / run_folder
            run_dir.mkdir(parents=True, exist_ok=True)
            cfg, mode, no_vlm = _build_run_config_from_payload(
                payload,
                run_dir,
                custom_checklists_dir=self.custom_checklists_dir,
            )

            job_id = secrets.token_hex(6)
            self._stop_event = threading.Event()
            self._state = {
                "job_id": job_id,
                "status": "running",
                "mode": mode,
                "started_at": time.time(),
                "finished_at": None,
                "logs": [],
                "exit_code": None,
                "gate_passed": None,
                "gate_message": "",
                "report_url": "",
                "output_dir": str(run_dir),
                "run_folder": run_folder,
                "error": "",
            }

        self.append_log(
            f"Bắt đầu phiên '{mode}' (app={cfg.package}, VLM={'OFF' if no_vlm else f'{cfg.vlm.provider}/{cfg.vlm.qa_model}'})"
        )
        t = threading.Thread(
            target=self._worker,
            args=(cfg, mode, no_vlm, payload, run_folder, self._stop_event),
            daemon=True,
        )
        self._thread = t
        t.start()
        return (job_id, str(run_dir))

    def _worker(
        self,
        config: RunConfig,
        mode: str,
        no_vlm: bool,
        payload: dict[str, Any],
        run_folder: str,
        stop_event: threading.Event,
    ) -> None:
        try:
            vlm = None if no_vlm else create_vlm_client(config.vlm)
            exploration = None
            logcat_findings = []

            if mode == "audit":
                shots_raw = str(payload.get("screenshots_dir") or "").strip()
                shots_dir = Path(shots_raw)
                if not shots_raw or not shots_dir.is_dir():
                    raise ValueError(f"Không tìm thấy thư mục ảnh: {shots_raw}")
                self.append_log(f"Đang soi thư mục ảnh: {shots_dir}")
                analyzer = VisualQaAnalyzer(vlm, config)
                audits = analyzer.audit_directory(shots_dir)
                if not audits:
                    raise ValueError(f"Không tìm thấy file .png nào trong: {shots_dir}")
            elif mode == "compare":
                base_raw = str(payload.get("baseline_dir") or "").strip()
                curr_raw = str(payload.get("current_dir") or "").strip()
                if not base_raw or not Path(base_raw).is_dir():
                    raise ValueError(f"Không tìm thấy thư mục baseline: {base_raw}")
                if not curr_raw or not Path(curr_raw).is_dir():
                    raise ValueError(f"Không tìm thấy thư mục current: {curr_raw}")
                self.append_log(f"Đang so sánh hồi quy: {base_raw} ↔ {curr_raw}")
                analyzer = VisualQaAnalyzer(vlm, config)
                audits = analyzer.compare_directories(Path(base_raw), Path(curr_raw))
                if not audits:
                    raise ValueError(f"Không tìm thấy file .png nào trong: {curr_raw}")
            elif mode == "figma-compare":
                app_raw = str(payload.get("app_dir") or "").strip()
                if not app_raw:
                    raise ValueError("Chưa nhập đường dẫn thư mục hoặc file ảnh app.")
                fig_dir_raw = str(payload.get("figma_dir") or "").strip()
                fig_map_raw = str(payload.get("figma_map") or "").strip()
                fig_urls_raw = payload.get("figma_urls") or []
                if isinstance(fig_urls_raw, str):
                    fig_urls = [u.strip() for u in fig_urls_raw.splitlines() if u.strip()]
                else:
                    fig_urls = [str(u).strip() for u in fig_urls_raw if str(u).strip()]
                fig_token = str(payload.get("figma_token") or "").strip()
                crop_top = float(payload.get("crop_top", 0.045) or 0.0)
                crop_bottom = float(payload.get("crop_bottom", 0.035) or 0.0)
                self.append_log("Đang ghép cặp ảnh Figma ↔ App (và tải Design Tokens nếu dùng link Figma)...")
                pairs = resolve_figma_pairs(
                    Path(app_raw),
                    figma_dir=Path(fig_dir_raw) if fig_dir_raw else None,
                    figma_urls=fig_urls or None,
                    figma_map=Path(fig_map_raw) if fig_map_raw else None,
                    figma_token=fig_token,
                    cache_dir=Path(config.output_dir) / "figma_cache",
                )
                self.append_log(f"Đang đối chiếu ngữ nghĩa thiết kế {len(pairs)} màn hình...")
                analyzer = VisualQaAnalyzer(vlm, config)
                audits = analyzer.compare_with_figma(pairs, crop_top=crop_top, crop_bottom=crop_bottom)
            else:
                def execute_device(serial: str | None):
                    if config.platform == "web":
                        if not config.web_url:
                            raise ValueError("Chưa nhập URL trang web cần kiểm tra.")
                        device_client: Any = WebClient(
                            config.web_url,
                            browser=config.web_browser,
                            headless=config.web_headless,
                            storage_state=config.web_storage_state,
                            full_page=config.web_full_page,
                            mask_selectors=config.mask_selectors,
                            trace_enabled=bool(config.web_trace or config.record_video),
                        )
                        self.append_log(f"Mở trình duyệt Playwright ({config.web_browser}) tại {config.web_url}...")
                    elif config.platform == "ios":
                        device_client = IosClient(udid=serial, wda_url=config.wda_url)
                        self.append_log(f"Kết nối thiết bị iOS qua WebDriverAgent ({device_client.wda_url})...")
                    else:
                        device_client = AdbClient(serial=serial)
                    try:
                        if config.apk_path and (not config.package or config.package == DEFAULT_PACKAGE):
                            detected = device_client.detect_package_from_apk(config.apk_path)
                            if detected:
                                config.package = detected
                                self.append_log(f"Tự nhận package/Bundle ID từ file app: {detected}")
                        agent = ExplorationAgent(
                            device_client,
                            vlm,
                            config,
                            stop_event=stop_event,
                            log_fn=self.append_log,
                        )
                        if mode == "replay":
                            flow_raw = str(payload.get("flow_path") or "").strip()
                            flow_path = Path(flow_raw)
                            if not flow_raw or not flow_path.is_file():
                                raise ValueError(f"Không tìm thấy file flow: {flow_raw}")
                            exp = agent.run_replay(flow_path)
                        elif config.matrix_profiles:
                            names = ", ".join(p.name for p in config.matrix_profiles)
                            self.append_log(f"Chạy matrix profiles: {names}")
                            exp = agent.run_matrix()
                        else:
                            exp = agent.run_explore()
                        return exp
                    finally:
                        if hasattr(device_client, "close"):
                            device_client.close()

                if config.platform not in ("ios", "web") and config.emulator.avd_name:
                    self.append_log(f"Đang khởi động Android Emulator AVD '{config.emulator.avd_name}'...")
                    with EmulatorManager(config.emulator) as serial:
                        exploration = execute_device(serial)
                else:
                    exploration = execute_device(config.serial)

                logcat_findings = exploration.logcat_findings
                self.append_log(
                    f"Hoàn tất thu thập {len(exploration.steps)} bước ({len(logcat_findings)} cảnh báo kỹ thuật). Đang chấm Visual QA..."
                )
                default_dpi = 160 if config.platform == "web" else (480 if config.platform == "ios" else 420)
                density_dpi = exploration.device_info.density_dpi if exploration.device_info else default_dpi
                analyzer = VisualQaAnalyzer(vlm, config)
                audits = analyzer.audit_steps(
                    exploration.steps, exploration.screen_size, density_dpi=density_dpi
                )
                exploration.total_input_tokens += analyzer.total_input_tokens
                exploration.total_output_tokens += analyzer.total_output_tokens

            gate_passed, gate_msg = evaluate_quality_gate(audits, logcat_findings, config.fail_on)
            write_reports(
                config.output_dir,
                config,
                exploration,
                audits,
                logcat_findings,
                gate_passed=gate_passed,
                gate_message=gate_msg,
            )
            stopped = stop_event.is_set() or (
                exploration is not None and exploration.stop_reason == "user_stopped"
            )
            status = "stopped" if stopped else ("completed" if gate_passed else "gate_failed")
            exit_code = 0 if gate_passed else 3
            report_url = f"/reports/{urllib.parse.quote(run_folder)}/report.html"
            self.append_log(
                f"Xong! Đã chấm {len(audits)} màn hình | Gate: {'PASS' if gate_passed else 'FAIL'} — {gate_msg}"
            )
            with self._lock:
                self._state.update(
                    {
                        "status": status,
                        "finished_at": time.time(),
                        "exit_code": exit_code,
                        "gate_passed": gate_passed,
                        "gate_message": gate_msg,
                        "report_url": report_url,
                    }
                )
        except Exception as exc:
            self.append_log(f"LỖI: {exc}")
            with self._lock:
                self._state.update(
                    {
                        "status": "failed",
                        "finished_at": time.time(),
                        "exit_code": 1,
                        "error": str(exc),
                    }
                )


def _list_history(base_output_dir: Path) -> list[dict[str, Any]]:
    base = Path(base_output_dir)
    if not base.exists():
        return []
    entries: list[dict[str, Any]] = []
    for child in base.iterdir():
        if not child.is_dir() or child.name.startswith("_"):
            continue
        report_file = child / "report.html"
        if not report_file.exists():
            continue
        meta: dict[str, Any] = {
            "folder": child.name,
            "report_url": f"/reports/{urllib.parse.quote(child.name)}/report.html",
            "mtime": report_file.stat().st_mtime,
            "generated_at": datetime.fromtimestamp(report_file.stat().st_mtime).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
            "package": "",
            "screens": 0,
            "total_issues": 0,
            "gate_passed": True,
        }
        sess_file = child / "session.json"
        if sess_file.exists():
            try:
                sess = json.loads(sess_file.read_text(encoding="utf-8"))
                meta["package"] = str((sess.get("config") or {}).get("package") or "")
                stats = sess.get("stats") or {}
                meta["screens"] = int(stats.get("screens") or 0)
                meta["total_issues"] = int(stats.get("total_issues") or 0)
                meta["gate_passed"] = bool((sess.get("quality_gate") or {}).get("passed", True))
            except Exception:
                pass
        entries.append(meta)
    entries.sort(key=lambda e: e["mtime"], reverse=True)
    return entries[:30]


def _render_ui_html(csrf_token: str, ui_platform: str = "android") -> str:
    mode_plat = _normalize_ui_platform(ui_platform)
    default_plat = mode_plat if mode_plat in ("ios", "web") else "android"
    is_ios_init = default_plat == "ios"
    is_web_init = default_plat == "web"
    if mode_plat == "ios":
        page_title = "iOS &amp; Web Visual QA — Bảng điều khiển"
        brand_title = "iOS &amp; Web Visual QA"
        brand_sub = "Kiểm thử giao diện iPhone, Simulator &amp; Web"
    elif mode_plat == "web":
        page_title = "Web Visual QA — Bảng điều khiển"
        brand_title = "Web Visual QA"
        brand_sub = "Kiểm thử giao diện Website &amp; Responsive (Playwright)"
    elif mode_plat == "all":
        page_title = "UI Visual QA — Bảng điều khiển"
        brand_title = "UI Visual QA"
        brand_sub = "Kiểm thử giao diện Android, iOS &amp; Web"
    else:
        page_title = "Android &amp; Web Visual QA — Bảng điều khiển"
        brand_title = "Android &amp; Web Visual QA"
        brand_sub = "Kiểm thử giao diện Android &amp; Web"

    plat_picker_cls = " hidden" if mode_plat == "web" else ""
    ios_only_cls = "" if is_ios_init else " hidden"
    android_only_cls = " hidden" if (is_ios_init or is_web_init) else ""
    web_only_cls = "" if is_web_init else " hidden"
    dev_section_cls = " hidden" if is_web_init else ""
    if is_web_init:
        dev_card_title = "Trang web cần kiểm tra (Playwright)"
    elif is_ios_init:
        dev_card_title = "Thiết bị iOS &amp; Ứng dụng"
    else:
        dev_card_title = "Thiết bị Android &amp; Ứng dụng"
    serial_label = "UDID iOS (nếu nhiều máy)" if is_ios_init else "Serial ADB (nếu nhiều máy)"
    dev_adv_hint = "(UDID thủ công)" if is_ios_init else "(Serial thủ công / Emulator)"
    drop_html = (
        "<span><strong>Thả file .ipa</strong> hoặc bấm để chọn</span>"
        if is_ios_init
        else "<span><strong>Thả file .apk</strong> hoặc bấm để chọn</span>"
    )
    drop_sub = "Tự động đọc Bundle ID" if is_ios_init else "Tự động đọc Package"
    file_panel_title = "Cài từ file .ipa" if is_ios_init else "Cài từ file .apk"
    file_accept = ".ipa" if is_ios_init else ".apk"
    app_path_label = (
        "Hoặc đường dẫn file .ipa / .app"
        if is_ios_init
        else "Hoặc đường dẫn file .apk"
    )
    clear_app_label = "Xoá"
    app_path_ph = "path/to/MyApp.ipa hoặc MyApp.app" if is_ios_init else "path/to/app.apk"
    pkg_filter_ph = (
        "Gõ để lọc nhanh Bundle ID..."
        if is_ios_init
        else "Gõ để lọc nhanh package (vd: shopee, bank...)"
    )
    pkg_label = "Bundle ID" if is_ios_init else "Package name"
    crop_top_init = "0.058" if is_ios_init else "0.045"
    crop_bot_init = "0.030" if is_ios_init else "0.035"
    if mode_plat == "android":
        platform_options_html = (
            '<option value="android" selected>Android (USB / Emulator — ADB)</option>'
            '<option value="web">Web (Trình duyệt — Playwright)</option>'
        )
    elif mode_plat == "ios":
        platform_options_html = (
            '<option value="ios" selected>iOS (iPhone / Simulator — WDA)</option>'
            '<option value="web">Web (Trình duyệt — Playwright)</option>'
        )
    elif mode_plat == "web":
        platform_options_html = '<option value="web" selected>Web (Trình duyệt — Playwright)</option>'
    else:
        platform_options_html = (
            '<option value="android" selected>Android (USB / Emulator — ADB)</option>'
            '<option value="ios">iOS (iPhone / Simulator — WDA)</option>'
            '<option value="web">Web (Trình duyệt — Playwright)</option>'
        )
    refresh_btn_cls = " hidden" if is_web_init else ""

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{page_title}</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%232563eb'/%3E%3Crect x='10' y='5' width='12' height='22' rx='2.5' fill='none' stroke='%23fff' stroke-width='2.2'/%3E%3Cpath d='M13.5 15.5l1.8 1.8 3.4-3.6' fill='none' stroke='%23fff' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<style>
  :root {{
    --bg: #f3f5f8;
    --surface: #ffffff;
    --surface-subtle: #f8fafc;
    --border: #e2e8f0;
    --border-strong: #cbd5e1;
    --text: #0f172a;
    --text-secondary: #334155;
    --muted: #64748b;
    --primary: #2563eb;
    --primary-hover: #1d4ed8;
    --primary-soft: #eff6ff;
    --primary-border: #bfdbfe;
    --danger: #dc2626;
    --danger-hover: #b91c1c;
    --danger-soft: #fef2f2;
    --ok: #059669;
    --ok-soft: #ecfdf5;
    --ok-border: #a7f3d0;
    --warn: #d97706;
    --warn-soft: #fffbeb;
    --warn-border: #fde68a;
    --radius: 14px;
    --radius-sm: 9px;
    --shadow: 0 1px 2px rgba(15,23,42,.04), 0 4px 12px rgba(15,23,42,.03);
    --shadow-lg: 0 10px 30px rgba(15,23,42,.12);
    --focus-ring: 0 0 0 3px rgba(37,99,235,.15);
  }}
  * {{ box-sizing: border-box; }}
  html {{ scroll-behavior: smooth; }}
  body {{
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    background: var(--bg);
    color: var(--text);
    font-size: 13.5px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }}

  /* Topbar */
  .topbar {{
    position: sticky;
    top: 0;
    z-index: 40;
    background: rgba(255,255,255,0.92);
    backdrop-filter: blur(10px);
    -webkit-backdrop-filter: blur(10px);
    border-bottom: 1px solid var(--border);
    padding: 10px 24px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
    flex-wrap: wrap;
  }}
  .brand {{ display: flex; align-items: center; gap: 11px; min-width: 0; }}
  .brand-logo {{
    width: 34px;
    height: 34px;
    border-radius: 10px;
    background: linear-gradient(135deg, #2563eb 0%, #4f46e5 100%);
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    box-shadow: 0 2px 8px rgba(37,99,235,.28);
  }}
  .brand h1 {{ margin: 0; font-size: 15.5px; font-weight: 700; letter-spacing: -0.01em; line-height: 1.2; }}
  .brand-sub {{ font-size: 11.5px; color: var(--muted); line-height: 1.2; margin-top: 1px; }}
  .env-pills {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
  .pill {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 11.5px;
    font-weight: 600;
    background: var(--surface-subtle);
    color: var(--text-secondary);
    border: 1px solid var(--border);
    white-space: nowrap;
  }}
  .pill::before {{
    content: "";
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: #94a3b8;
  }}
  .pill.ok {{ background: var(--ok-soft); color: #065f46; border-color: var(--ok-border); }}
  .pill.ok::before {{ background: var(--ok); }}
  .pill.warn {{ background: var(--warn-soft); color: #92400e; border-color: var(--warn-border); }}
  .pill.warn::before {{ background: var(--warn); }}

  /* Main Container */
  .container {{ max-width: 1280px; margin: 0 auto; padding: 18px 20px 44px; }}
  .layout {{
    display: grid;
    grid-template-columns: minmax(0, 1fr) 368px;
    gap: 18px;
    align-items: start;
  }}
  @media (max-width: 1024px) {{
    .layout {{ grid-template-columns: 1fr; }}
    .sidebar {{ position: static !important; }}
  }}
  .sidebar {{ position: sticky; top: 72px; display: flex; flex-direction: column; gap: 14px; }}

  /* Mode Switcher */
  .mode-bar {{ margin-bottom: 16px; }}
  .tabs {{
    display: inline-flex;
    flex-wrap: wrap;
    gap: 4px;
    padding: 4px;
    background: #e9edf3;
    border-radius: 12px;
    border: 1px solid var(--border);
  }}
  .tab {{
    border: 1px solid transparent;
    background: transparent;
    padding: 7px 13px;
    border-radius: 9px;
    font-weight: 600;
    font-size: 12.5px;
    cursor: pointer;
    color: var(--text-secondary);
    transition: all .15s ease;
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }}
  .tab:hover {{ color: var(--text); background: rgba(255,255,255,.55); }}
  .tab.active {{
    background: var(--surface);
    color: var(--primary);
    border-color: rgba(15,23,42,.06);
    box-shadow: 0 1px 3px rgba(15,23,42,.08);
  }}
  .mode-desc {{
    margin-top: 8px;
    padding: 8px 12px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-left: 3px solid var(--primary);
    border-radius: 0 9px 9px 0;
    font-size: 12.5px;
    color: var(--text-secondary);
    display: flex;
    align-items: center;
    gap: 8px;
  }}

  /* Step Cards */
  .card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 18px 20px;
    margin-bottom: 14px;
    box-shadow: var(--shadow);
  }}
  .sidebar .card {{ margin-bottom: 0; padding: 16px 18px; }}
  .card-head {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    margin-bottom: 14px;
  }}
  .card-title {{
    margin: 0;
    font-size: 14.5px;
    font-weight: 700;
    display: flex;
    align-items: center;
    gap: 9px;
    letter-spacing: -0.01em;
  }}
  .step-num {{
    width: 24px;
    height: 24px;
    border-radius: 8px;
    background: var(--primary-soft);
    color: var(--primary);
    border: 1px solid var(--primary-border);
    font-size: 12px;
    font-weight: 800;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
  }}
  .card-meta {{ font-size: 11.5px; color: var(--muted); font-weight: 500; }}
  .section-divider {{
    border: none;
    border-top: 1px solid var(--border);
    margin: 16px 0;
  }}
  .sub-label {{
    font-size: 12px;
    font-weight: 700;
    color: var(--text-secondary);
    margin: 0 0 8px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }}

  /* Grids & Fields */
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }}
  .grid-2:has(> .hidden) {{ grid-template-columns: 1fr; }}
  .grid-3 {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }}
  @media (max-width: 680px) {{ .grid-2, .grid-3 {{ grid-template-columns: 1fr; }} }}
  .field {{ margin-bottom: 11px; }}
  .field:last-child {{ margin-bottom: 0; }}
  label {{
    display: block;
    font-size: 12px;
    font-weight: 600;
    color: var(--text-secondary);
    margin-bottom: 5px;
  }}
  .hint-inline {{ font-weight: 500; color: var(--muted); font-size: 11.5px; }}
  .env-badge {{ color: var(--ok); font-weight: 700; font-size: 11.5px; }}
  input[type=text], input[type=password], input[type=number], select, textarea {{
    width: 100%;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-sm);
    padding: 8px 11px;
    font-size: 13px;
    background: #fff;
    color: var(--text);
    font-family: inherit;
    transition: border-color .15s, box-shadow .15s;
  }}
  input:focus, select:focus, textarea:focus {{
    outline: none;
    border-color: var(--primary);
    box-shadow: var(--focus-ring);
  }}
  input::placeholder, textarea::placeholder {{ color: #94a3b8; }}
  textarea {{ min-height: 68px; resize: vertical; line-height: 1.45; }}
  .input-with-btn {{ display: flex; gap: 6px; align-items: center; }}
  .input-with-btn input {{ flex: 1; min-width: 0; }}

  /* Source Dual Panel */
  .source-grid {{ display: grid; grid-template-columns: 1.15fr 1fr; gap: 12px; margin-bottom: 12px; }}
  @media (max-width: 720px) {{ .source-grid {{ grid-template-columns: 1fr; }} }}
  .source-box {{
    background: var(--surface-subtle);
    border: 1px solid var(--border);
    border-radius: 11px;
    padding: 12px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }}
  .source-box-title {{
    font-size: 11.5px;
    font-weight: 700;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    display: flex;
    align-items: center;
    gap: 6px;
  }}
  .source-tip {{
    margin-top: auto;
    font-size: 11.5px;
    color: var(--muted);
    line-height: 1.4;
    padding-top: 4px;
  }}

  /* Device Cards */
  .device-list {{ display: grid; gap: 8px; }}
  .device-card {{
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 10px 12px;
    display: flex;
    align-items: center;
    gap: 11px;
    cursor: pointer;
    background: var(--surface-subtle);
    transition: border-color .15s, background .15s;
  }}
  .device-card:hover {{ border-color: var(--border-strong); background: #fff; }}
  .device-card.selected {{ border-color: var(--primary); background: var(--primary-soft); }}
  .device-card input[type=radio] {{ accent-color: var(--primary); margin: 0; width: 15px; height: 15px; flex-shrink: 0; }}
  .device-empty {{
    border: 1px dashed var(--border-strong);
    border-radius: 10px;
    padding: 12px 14px;
    background: var(--surface-subtle);
    color: var(--muted);
    font-size: 12.5px;
    display: flex;
    align-items: center;
    gap: 9px;
  }}

  /* Dropzone */
  .dropzone {{
    border: 1.5px dashed #94a3b8;
    border-radius: 9px;
    padding: 12px 10px;
    text-align: center;
    cursor: pointer;
    background: #fff;
    color: var(--text-secondary);
    font-size: 12.5px;
    transition: all .15s ease;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 3px;
    min-height: 68px;
  }}
  .dropzone:hover, .dropzone.drag {{
    border-color: var(--primary);
    background: var(--primary-soft);
    color: var(--primary);
  }}
  .dropzone small {{ color: var(--muted); font-size: 11px; }}

  /* Info Banner */
  .info-banner {{
    font-size: 12px;
    color: #1e40af;
    background: var(--primary-soft);
    border: 1px solid var(--primary-border);
    border-radius: 9px;
    padding: 8px 11px;
    margin-bottom: 10px;
  }}

  /* Chips */
  .chip-grid {{ display: flex; flex-wrap: wrap; gap: 7px; }}
  .chk-chip {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    border: 1px solid var(--border);
    border-radius: 9px;
    padding: 6px 10px;
    cursor: pointer;
    font-size: 12.5px;
    background: var(--surface-subtle);
    user-select: none;
    transition: all .14s ease;
    color: var(--text-secondary);
  }}
  .chk-chip:hover {{ border-color: var(--border-strong); background: #fff; }}
  .chk-chip:has(input:checked) {{
    background: var(--primary-soft);
    border-color: var(--primary-border);
    color: #1e3a8a;
  }}
  .chk-chip input {{ margin: 0; accent-color: var(--primary); }}
  .chk-tag {{
    font-size: 10px;
    padding: 1px 6px;
    border-radius: 999px;
    background: #dbeafe;
    color: #1e40af;
    font-weight: 700;
  }}
  .chk-tag.overridden {{ background: #fef3c7; color: #92400e; }}
  .chk-tag.pass {{ background: var(--ok-soft); color: #065f46; border: 1px solid var(--ok-border); }}
  .chk-tag.fail {{ background: var(--danger-soft); color: #991b1b; border: 1px solid #fecaca; }}
  .chk-act {{
    font-size: 11px;
    color: var(--primary);
    cursor: pointer;
    background: none;
    border: none;
    padding: 1px 3px;
    border-radius: 4px;
    font-weight: 600;
  }}
  .chk-act:hover {{ background: rgba(37,99,235,.1); }}
  .chk-act.del {{ color: var(--danger); }}
  .chk-act.del:hover {{ background: rgba(220,38,38,.08); }}

  /* Collapsible Advanced Sections */
  details.adv {{
    margin-top: 12px;
    border: 1px solid var(--border);
    border-radius: 10px;
    background: var(--surface-subtle);
    overflow: hidden;
  }}
  details.adv > summary {{
    list-style: none;
    cursor: pointer;
    padding: 9px 12px;
    font-size: 12.5px;
    font-weight: 600;
    color: var(--text-secondary);
    display: flex;
    align-items: center;
    gap: 6px;
    user-select: none;
    transition: background .15s;
  }}
  details.adv > summary::-webkit-details-marker {{ display: none; }}
  details.adv > summary:hover {{ background: #f1f5f9; color: var(--text); }}
  details.adv > summary::after {{
    content: "";
    margin-left: auto;
    width: 7px;
    height: 7px;
    border-right: 1.8px solid var(--muted);
    border-bottom: 1.8px solid var(--muted);
    transform: rotate(45deg);
    transition: transform .18s ease;
    margin-right: 4px;
    flex-shrink: 0;
  }}
  details.adv[open] > summary {{ border-bottom: 1px solid var(--border); color: var(--text); }}
  details.adv[open] > summary::after {{ transform: rotate(-135deg); margin-top: 3px; }}
  .adv-body {{ padding: 13px 13px 12px; background: #fff; }}
  .adv-group-title {{
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--muted);
    margin: 12px 0 8px;
  }}
  .adv-group-title:first-child {{ margin-top: 0; }}

  /* Buttons */
  .btn {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    border: 1px solid var(--border-strong);
    background: #fff;
    color: var(--text-secondary);
    padding: 7px 12px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    font-weight: 600;
    cursor: pointer;
    text-decoration: none;
    transition: all .14s ease;
    white-space: nowrap;
  }}
  .btn:hover {{ background: var(--surface-subtle); color: var(--text); border-color: #94a3b8; }}
  .btn:disabled {{ opacity: 0.55; cursor: not-allowed; }}
  .btn-sm {{ padding: 5px 10px; font-size: 12px; border-radius: 7px; }}
  .btn-xs {{ padding: 3px 8px; font-size: 11.5px; border-radius: 6px; }}
  .btn-primary {{
    background: var(--primary);
    border-color: var(--primary);
    color: #fff;
    box-shadow: 0 1px 2px rgba(37,99,235,.2);
  }}
  .btn-primary:hover {{ background: var(--primary-hover); border-color: var(--primary-hover); color: #fff; }}
  .btn-lg {{ width: 100%; padding: 11px 16px; font-size: 14px; font-weight: 700; border-radius: 10px; }}
  .btn-danger {{ background: var(--danger); border-color: var(--danger); color: #fff; }}
  .btn-danger:hover {{ background: var(--danger-hover); border-color: var(--danger-hover); color: #fff; }}
  .btn-ghost {{ border-color: transparent; background: transparent; color: var(--muted); }}
  .btn-ghost:hover {{ background: var(--surface-subtle); color: var(--text); border-color: transparent; }}
  .btn-row {{ display: flex; flex-wrap: wrap; gap: 7px; align-items: center; }}

  /* Status Badge */
  .status-badge {{
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.02em;
    color: var(--text-secondary);
    background: #e2e8f0;
  }}
  .status-badge::before {{ content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }}
  .st-idle {{ background: #f1f5f9; color: #475569; }}
  .st-running {{ background: var(--primary-soft); color: var(--primary); border: 1px solid var(--primary-border); }}
  .st-running::before {{ animation: pulseDot 1.1s ease-in-out infinite; }}
  .st-completed {{ background: var(--ok-soft); color: #065f46; border: 1px solid var(--ok-border); }}
  .st-gate_failed, .st-failed {{ background: var(--danger-soft); color: #991b1b; border: 1px solid #fecaca; }}
  .st-stopped {{ background: var(--warn-soft); color: #92400e; border: 1px solid var(--warn-border); }}
  @keyframes pulseDot {{ 0%, 100% {{ opacity: 1; transform: scale(1); }} 50% {{ opacity: .4; transform: scale(.8); }} }}

  /* Preset Strip */
  .preset-bar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
    padding: 9px 0;
    margin-top: 10px;
    border-top: 1px solid var(--border);
    border-bottom: 1px solid var(--border);
    margin-bottom: 12px;
  }}
  .preset-label {{ font-size: 11.5px; font-weight: 600; color: var(--muted); white-space: nowrap; }}

  /* Console & CLI */
  .console-head {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 6px;
  }}
  .log-box {{
    background: #0f172a;
    color: #e2e8f0;
    border: 1px solid #1e293b;
    border-radius: 10px;
    padding: 11px 12px;
    height: 220px;
    overflow-y: auto;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11.5px;
    line-height: 1.5;
    white-space: pre-wrap;
    word-break: break-word;
  }}
  .cmd-box {{
    background: #0f172a;
    color: #bae6fd;
    border-radius: 8px;
    padding: 9px 10px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 11.5px;
    word-break: break-all;
    line-height: 1.45;
  }}

  /* History */
  .history-list {{ max-height: 260px; overflow-y: auto; }}
  .history-item {{
    border-bottom: 1px solid var(--border);
    padding: 9px 0;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    font-size: 12px;
  }}
  .history-item:first-child {{ padding-top: 2px; }}
  .history-item:last-child {{ border-bottom: none; padding-bottom: 2px; }}
  .history-info {{ min-width: 0; flex: 1; }}
  .history-title {{ font-weight: 600; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
  .history-meta {{ color: var(--muted); font-size: 11.5px; display: flex; flex-wrap: wrap; align-items: center; gap: 5px; margin-top: 2px; font-variant-numeric: tabular-nums; }}

  /* Modal */
  .modal {{
    position: fixed;
    inset: 0;
    background: rgba(15,23,42,.55);
    backdrop-filter: blur(3px);
    -webkit-backdrop-filter: blur(3px);
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 20px;
    z-index: 100;
  }}
  .modal-box {{
    background: #fff;
    border: 1px solid var(--border);
    border-radius: 14px;
    max-width: 720px;
    width: 100%;
    max-height: 85vh;
    overflow: auto;
    padding: 20px;
    box-shadow: var(--shadow-lg);
  }}
  .modal-editor-textarea {{
    min-height: 290px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
    line-height: 1.5;
  }}

  /* Toast */
  .toast {{
    position: fixed;
    bottom: 20px;
    right: 20px;
    z-index: 120;
    background: #0f172a;
    color: #f8fafc;
    padding: 10px 14px;
    border-radius: 10px;
    font-size: 12.5px;
    font-weight: 500;
    box-shadow: var(--shadow-lg);
    max-width: 360px;
    border: 1px solid #334155;
    animation: fadeUp .18s ease;
  }}
  .toast.error {{ background: #991b1b; border-color: #ef4444; }}
  .toast.ok {{ background: #065f46; border-color: #10b981; }}
  @keyframes fadeUp {{ from {{ opacity: 0; transform: translateY(8px); }} to {{ opacity: 1; transform: translateY(0); }} }}

  .hidden {{ display: none !important; }}
  .sr-only {{ position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); border: 0; }}
  code {{ background: rgba(15,23,42,.06); padding: 1px 5px; border-radius: 4px; font-size: 0.92em; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }}
</style>
</head>
<body>

<header class="topbar">
  <div class="brand">
    <div class="brand-logo" aria-hidden="true">
      <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
        <rect x="6" y="2" width="12" height="20" rx="3"></rect>
        <path d="M12 18h.01"></path>
        <path d="m9.5 10 1.8 1.8L15 8"></path>
      </svg>
    </div>
    <div>
      <h1>{brand_title}</h1>
      <div class="brand-sub">{brand_sub}</div>
    </div>
  </div>
  <div class="env-pills" id="env-pills"><span class="pill">Đang kiểm tra môi trường...</span></div>
</header>

<main class="container">
  <div class="mode-bar">
    <div class="tabs" id="mode-tabs" role="tablist" aria-label="Chế độ kiểm thử">
      <button type="button" class="tab active" data-mode="run" role="tab">Khám phá AI</button>
      <button type="button" class="tab" data-mode="replay" role="tab">Chạy lại Flow</button>
      <button type="button" class="tab" data-mode="audit" role="tab">Soi ảnh PNG</button>
      <button type="button" class="tab" data-mode="compare" role="tab">So sánh 2 bản</button>
      <button type="button" class="tab" data-mode="figma-compare" role="tab">So sánh Figma</button>
    </div>
    <div class="mode-desc" id="mode-desc">
      AI tự mở ứng dụng, điều hướng qua các màn hình, chụp ảnh và chấm lỗi giao diện theo checklist.
    </div>
  </div>

  <div class="layout">
    <!-- Left Column: 3-Step Configuration -->
    <div class="config-col">

      <!-- Step 1: Device & App/Input Source -->
      <section class="card">
        <div class="card-head">
          <h2 class="card-title">
            <span class="step-num">1</span>
            <span id="device-card-title">{dev_card_title}</span>
          </h2>
          <button type="button" class="btn btn-sm{refresh_btn_cls}" id="btn-refresh-devices" onclick="refreshDevices()">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36"/><polyline points="21 3 21 9 15 9"/></svg>
            Quét lại
          </button>
        </div>

        <div class="field{plat_picker_cls}" id="platform-picker-wrap" style="margin-bottom:12px;">
          <label for="platform">Mục tiêu kiểm thử</label>
          <select id="platform" onchange="onPlatformChange()">
            {platform_options_html}
          </select>
        </div>

        <div id="device-card" class="{dev_section_cls.strip()}">
          <div class="field{ios_only_cls}" id="wda-url-wrap">
            <label for="wda_url">WebDriverAgent URL</label>
            <input type="text" id="wda_url" value="http://127.0.0.1:8100" placeholder="http://127.0.0.1:8100">
          </div>

          <div id="ios-hint" class="info-banner{ios_only_cls}">
            <strong>Lưu ý iOS:</strong> Cần máy Mac có Xcode &amp; <strong>WebDriverAgent (WDA)</strong> đang chạy trên iPhone / iOS Simulator (cổng <code>8100</code>).
          </div>

          <div class="device-list" id="device-list">
            <div class="device-empty">Đang chờ quét thiết bị...</div>
          </div>

          <details class="adv">
            <summary>Tuỳ chọn thiết bị nâng cao <span class="hint-inline" id="dev-adv-hint">{dev_adv_hint}</span></summary>
            <div class="adv-body">
              <div class="grid-2">
                <div class="field" style="margin-bottom:0;">
                  <label id="serial-label" for="serial">{serial_label}</label>
                  <input type="text" id="serial" placeholder="Tự chọn máy đầu tiên">
                </div>
                <div class="field{android_only_cls}" id="avd-wrap" style="margin-bottom:0;">
                  <label for="avd">AVD Emulator (nếu không cắm máy thật)</label>
                  <input type="text" id="avd" placeholder="Để trống nếu dùng điện thoại USB">
                </div>
              </div>
            </div>
          </details>

          <hr class="section-divider">
        </div>

        <div id="web-section" class="{web_only_cls.strip()}">
          <div class="info-banner" id="web-env-hint">
            Dùng <strong>Playwright</strong> điều khiển <strong>Google Chrome / Edge</strong> sẵn có trên máy — tự bắt lỗi JS console, HTTP 4xx/5xx, ảnh vỡ và tràn ngang responsive.
          </div>
          <div class="field">
            <label for="web_url">URL trang web cần kiểm tra</label>
            <input type="text" id="web_url" placeholder="https://example.com hoặc http://localhost:3000">
          </div>
          <div class="grid-2">
            <div class="field" style="margin-bottom:0;">
              <label for="web_browser">Trình duyệt</label>
              <select id="web_browser">
                <option value="auto" selected>Tự chọn (ưu tiên Chrome / Edge sẵn có)</option>
                <option value="chrome">Google Chrome</option>
                <option value="msedge">Microsoft Edge</option>
                <option value="chromium">Chromium (Playwright)</option>
                <option value="firefox">Firefox</option>
                <option value="webkit">WebKit (Safari engine)</option>
              </select>
            </div>
            <div class="field" style="margin-bottom:0;">
              <label for="web_viewport">Khung hình mặc định</label>
              <select id="web_viewport">
                <option value="1440x900" selected>Desktop (1440×900)</option>
                <option value="1280x800">Laptop (1280×800)</option>
                <option value="768x1024">Tablet (768×1024)</option>
                <option value="390x844">Mobile (390×844)</option>
              </select>
            </div>
          </div>
          <details class="adv">
            <summary>Tuỳ chọn trình duyệt nâng cao <span class="hint-inline">(Đăng nhập / Mask / Trace / Full page)</span></summary>
            <div class="adv-body">
              <div class="field">
                <label for="web_storage_state">File <code>storage_state.json</code> <span class="hint-inline">(cookie/session đăng nhập, tuỳ chọn)</span></label>
                <input type="text" id="web_storage_state" placeholder="path/to/storage_state.json" oninput="updateCliPreview()">
                <div class="btn-row" style="margin-top:8px;">
                  <button type="button" class="btn btn-sm" id="btn-web-login-start" onclick="startWebLogin()">Mở trình duyệt đăng nhập</button>
                  <button type="button" class="btn btn-sm btn-primary hidden" id="btn-web-login-save" onclick="saveWebLogin()">Lưu phiên (storage_state.json)</button>
                  <button type="button" class="btn btn-sm hidden" id="btn-web-login-cancel" onclick="cancelWebLogin()">Huỷ</button>
                  <span id="web-login-status" class="hint-inline"></span>
                </div>
              </div>
              <div class="field">
                <label for="mask_selectors">Che vùng động khi chụp <span class="hint-inline">(CSS selectors cách nhau dấu phẩy)</span></label>
                <input type="text" id="mask_selectors" placeholder=".ad-banner, .live-clock, [data-dynamic]" oninput="updateCliPreview()">
              </div>
              <div class="chip-grid">
                <label class="chk-chip"><input type="checkbox" id="web_show_browser" onchange="updateCliPreview()"> Hiển thị cửa sổ trình duyệt</label>
                <label class="chk-chip"><input type="checkbox" id="web_full_page" onchange="updateCliPreview()"> Chụp ảnh toàn trang (full page)</label>
                <label class="chk-chip"><input type="checkbox" id="web_trace" onchange="updateCliPreview()"> Ghi Playwright Trace (trace.zip)</label>
              </div>
            </div>
          </details>
        </div>

        <div id="apk-section" class="{dev_section_cls.strip()}">
          <div class="sub-label"><span>Chọn ứng dụng cần kiểm tra</span><span id="pkg-detect-status" class="hint-inline"></span></div>
          <div class="source-grid">
            <div class="source-box">
              <div class="source-box-title">Dùng app đã cài sẵn</div>
              <div class="btn-row">
                <button type="button" class="btn btn-sm" onclick="detectCurrentApp()">Lấy app đang mở</button>
                <button type="button" class="btn btn-sm" onclick="loadInstalledPackages()">Quét danh sách app</button>
              </div>
              <label style="display:inline-flex;align-items:center;gap:5px;margin:0;font-weight:500;font-size:11.5px;color:var(--muted);cursor:pointer;">
                <input type="checkbox" id="include-sys-pkgs" style="margin:0;accent-color:var(--primary);"> Bao gồm app hệ thống
              </label>
              <div class="field hidden" id="installed-pkg-wrap" style="margin-bottom:0;">
                <input type="text" id="pkg-filter" placeholder="{pkg_filter_ph}" oninput="renderInstalledPackageOptions()" style="margin-bottom:6px;">
                <select id="pkg-picker" onchange="pickInstalledPackage()"></select>
              </div>
              <div class="source-tip">Mở sẵn app trên máy rồi bấm <strong>Lấy app đang mở</strong>, hoặc quét danh sách để chọn nhanh.</div>
            </div>

            <div class="source-box">
              <div class="source-box-title" id="file-panel-title">{file_panel_title}</div>
              <div class="dropzone" id="apk-drop">
                {drop_html}
                <small>{drop_sub}</small>
              </div>
              <input type="file" id="apk-file" accept="{file_accept}" style="display:none">
              <div class="field" style="margin-bottom:0;">
                <label id="app-path-label" for="apk_path" class="sr-only">{app_path_label}</label>
                <div class="input-with-btn">
                  <input type="text" id="apk_path" placeholder="{app_path_ph}">
                  <button type="button" class="btn btn-sm btn-ghost" id="btn-clear-app" onclick="clearApkPath()" title="Xoá đường dẫn file">{clear_app_label}</button>
                </div>
              </div>
            </div>
          </div>

          <div class="grid-2" style="align-items:end;">
            <div class="field" style="margin-bottom:0;">
              <label id="pkg-label" for="package">{pkg_label}</label>
              <input type="text" id="package" value="com.example.app">
            </div>
            <div class="field{android_only_cls}" id="activity-wrap" style="margin-bottom:0;">
              <label for="activity">Activity khởi chạy <span class="hint-inline">(tuỳ chọn)</span></label>
              <input type="text" id="activity" placeholder="Tự mở bằng launcher">
            </div>
          </div>
        </div>

        <div class="field hidden" id="flow-section" style="margin-top:12px;">
          <label for="flow_path">File kịch bản <code>recorded_flow.json</code></label>
          <input type="text" id="flow_path" placeholder="output/.../recorded_flow.json">
        </div>

        <div class="field hidden" id="audit-section">
          <label for="screenshots_dir">Thư mục ảnh PNG cần soi lỗi</label>
          <input type="text" id="screenshots_dir" placeholder="path/to/screenshots">
        </div>

        <div class="grid-2 hidden" id="compare-section">
          <div class="field"><label for="baseline_dir_cmp">Thư mục Baseline (bản cũ)</label><input type="text" id="baseline_dir_cmp" placeholder="path/to/v1_shots"></div>
          <div class="field"><label for="current_dir">Thư mục Current (bản mới)</label><input type="text" id="current_dir" placeholder="path/to/v2_shots"></div>
        </div>

        <div class="hidden" id="figma-section">
          <div class="grid-2">
            <div class="field"><label for="app_dir">Thư mục ảnh App (hoặc 1 file .png)</label><input type="text" id="app_dir" placeholder="output/.../screenshots"></div>
            <div class="field"><label for="figma_dir">Thư mục ảnh Export từ Figma <span class="hint-inline">(nếu không dùng link)</span></label><input type="text" id="figma_dir" placeholder="path/to/figma_pngs"></div>
          </div>
          <div class="field">
            <label for="figma_urls">Hoặc dán Link Frame Figma <span class="hint-inline">(mỗi dòng 1 link có node-id)</span></label>
            <textarea id="figma_urls" placeholder="https://www.figma.com/design/<file_key>/...?node-id=12-34"></textarea>
          </div>
          <div class="grid-2">
            <div class="field"><label for="figma_map">File <code>figma_map.json</code> <span class="hint-inline">(tuỳ chọn)</span></label><input type="text" id="figma_map" placeholder="path/to/figma_map.json"></div>
            <div class="field"><label for="figma_token">FIGMA_TOKEN <span class="hint-inline">(chỉ giữ trong RAM)</span> <span id="figma-env-badge" class="env-badge"></span></label><input type="password" id="figma_token" placeholder="Bỏ trống nếu dùng PNG hoặc env"></div>
          </div>
          <details class="adv">
            <summary>Cắt thanh hệ thống khi so sánh Figma <span class="hint-inline">(Status bar / Home indicator)</span></summary>
            <div class="adv-body">
              <div class="grid-2" style="margin-bottom:8px;">
                <div class="field" style="margin-bottom:0;"><label for="crop_top">Tỷ lệ cắt cạnh trên</label><input type="number" id="crop_top" step="0.005" value="{crop_top_init}" min="0" max="0.25"></div>
                <div class="field" style="margin-bottom:0;"><label for="crop_bottom">Tỷ lệ cắt cạnh dưới</label><input type="number" id="crop_bottom" step="0.005" value="{crop_bot_init}" min="0" max="0.25"></div>
              </div>
              <div class="btn-row">
                <button type="button" class="btn btn-xs" onclick="setFigmaCrop(0.045, 0.035)">Mẫu Android (4.5% / 3.5%)</button>
                <button type="button" class="btn btn-xs" onclick="setFigmaCrop(0.058, 0.030)">Mẫu iOS / iPhone (5.8% / 3.0%)</button>
              </div>
            </div>
          </details>
        </div>

        <details class="adv" id="baseline-opt-section">
          <summary>So sánh hồi quy với bản cũ <span class="hint-inline">(tuỳ chọn)</span></summary>
          <div class="adv-body">
            <div class="field" style="margin-bottom:0;">
              <label for="baseline_dir">Thư mục ảnh Baseline</label>
              <input type="text" id="baseline_dir" placeholder="Để trống nếu không so sánh với bản cũ">
            </div>
          </div>
        </details>
      </section>

      <!-- Step 2: Vision LLM -->
      <section class="card">
        <div class="card-head">
          <h2 class="card-title"><span class="step-num">2</span>Trí tuệ nhân tạo (Vision LLM)</h2>
          <span class="card-meta">API key chỉ giữ trong RAM</span>
        </div>

        <div class="grid-2">
          <div class="field" style="margin-bottom:0;">
            <label for="provider">Nhà cung cấp</label>
            <select id="provider" onchange="onProviderChange()">
              <option value="gemini">Google Gemini</option>
              <option value="claude">Anthropic Claude</option>
              <option value="openai">OpenAI / Compatible Proxy</option>
              <option value="mock">Mock (thử nhanh offline)</option>
            </select>
          </div>
          <div class="field" style="margin-bottom:0;">
            <label for="api_key">API Key <span id="env-key-badge" class="env-badge"></span></label>
            <input type="password" id="api_key" placeholder="Bỏ trống nếu đã đặt biến môi trường">
          </div>
        </div>

        <label class="chk-chip hidden" id="no-vlm-wrap" style="margin-top:10px;">
          <input type="checkbox" id="no_vlm"> Chỉ chạy bộ dò static / pixel / diff (không gọi AI, 0 token)
        </label>

        <details class="adv">
          <summary>Tuỳ chọn Model &amp; Proxy nâng cao</summary>
          <div class="adv-body">
            <div class="grid-3">
              <div class="field" style="margin-bottom:0;"><label for="model">Model điều hướng</label><input type="text" id="model" placeholder="mặc định theo provider"></div>
              <div class="field" style="margin-bottom:0;"><label for="qa_model">QA Model (tuỳ chọn)</label><input type="text" id="qa_model" placeholder="dùng chung model trên"></div>
              <div class="field" style="margin-bottom:0;"><label for="base_url">Base URL (OpenRouter / vLLM)</label><input type="text" id="base_url" placeholder="https://api.openai.com/v1"></div>
            </div>
          </div>
        </details>
      </section>

      <!-- Step 3: Scope, Matrix, Checklists & Advanced Strategy -->
      <section class="card">
        <div class="card-head">
          <h2 class="card-title"><span class="step-num">3</span>Phạm vi &amp; Quy tắc kiểm tra</h2>
          <span class="card-meta" id="scope-summary"></span>
        </div>

        <div id="matrix-card">
          <div class="sub-label">
            <span>Chế độ màn hình (Matrix)</span>
            <span class="hint-inline">Khám phá 1 lần, tự replay lại các chế độ</span>
          </div>
          <div class="chip-grid" id="profile-grid"></div>
          <hr class="section-divider">
        </div>

        <div class="sub-label">
          <span>Checklist kiểm tra giao diện</span>
          <button type="button" class="btn btn-xs" onclick="openChecklistEditor(null)">+ Thêm checklist</button>
        </div>
        <div class="chip-grid" id="checklist-grid"></div>

        <details class="adv" id="adv-scope-details">
          <summary id="adv-scope-summary">Thiết lập nâng cao <span class="hint-inline">(Chiến lược &amp; Nhiệm vụ AI, Quality Gate, Assertions, Chống báo nhầm)</span></summary>
          <div class="adv-body">
            <!-- Group A: AI Exploration Strategy, Mission & Guardrail (run only — top priority in run mode) -->
            <div id="strategy-card">
              <div class="adv-group-title" style="margin-top:0;">Chiến lược khám phá AI &amp; Guardrail</div>
              <div class="grid-2">
                <div class="field">
                  <label for="strategy">Chiến lược AI</label>
                  <select id="strategy" onchange="onStrategyChange();updateCliPreview()">
                    <option value="breadth">Quét rộng (breadth)</option>
                    <option value="deep">Đi sâu form (deep)</option>
                    <option value="chaos">Stress lỗi (chaos)</option>
                    <option value="guided">Theo kịch bản (guided)</option>
                  </select>
                </div>
                <div class="field"><label for="max_steps">Số bước tối đa</label><input type="number" id="max_steps" value="15" min="1" max="100"></div>
              </div>

              <div class="field">
                <div class="sub-label" style="margin-bottom:5px;">
                  <label for="mission" style="margin:0;">Nhiệm vụ AI (Mission) <span class="hint-inline">(lộ trình AI điều hướng; tiêu chí chấm lỗi nằm ở Checklist)</span></label>
                  <div class="btn-row" style="gap:4px;">
                    <button type="button" class="btn btn-xs" onclick="applyMissionPreset('breadth')" title="Duyệt tổng quan các màn/trang chính">Tổng quan</button>
                    <button type="button" class="btn btn-xs" onclick="applyMissionPreset('deep')" title="Đi sâu vào biểu mẫu, bộ lọc, nhập liệu">Form</button>
                    <button type="button" class="btn btn-xs" onclick="applyMissionPreset('overlays')" title="Kiểm tra modal, menu, dropdown, trạng thái rỗng">Popup/Biên</button>
                    <button type="button" class="btn btn-xs" onclick="applyMissionPreset('chaos')" title="Cuộn nhanh, đổi tab, nhập chuỗi dài để stress layout">Stress</button>
                    <button type="button" class="btn btn-xs btn-ghost" onclick="resetMissionDefault()" title="Khôi phục nhiệm vụ mặc định theo nền tảng &amp; chiến lược">Mặc định</button>
                  </div>
                </div>
                <textarea id="mission" style="min-height:92px;"></textarea>
              </div>
              <div class="field hidden" id="scenarios-wrap">
                <label for="scenarios">Kịch bản guided <span class="hint-inline">(mỗi dòng 1 bước AI cần đi theo thứ tự)</span></label>
                <textarea id="scenarios" placeholder="Mở màn cài đặt&#10;Chuyển tab lịch"></textarea>
              </div>
              <div class="grid-2">
                <div class="field" id="deep-links-wrap">
                  <label for="deep_links" id="deep-links-label">Deep Links <span class="hint-inline">(mỗi dòng 1 URI)</span></label>
                  <textarea id="deep_links" placeholder="myapp://settings"></textarea>
                </div>
                <div class="field">
                  <label for="forbidden_labels">Nhãn cấm bấm (Guardrail) <span class="hint-inline">(cách nhau dấu phẩy)</span></label>
                  <textarea id="forbidden_labels" placeholder="xoá tài khoản, đăng xuất, sos, thanh toán"></textarea>
                </div>
              </div>
            </div>

            <!-- Group B: Quality Gate & False-Positive Controls (ALL modes) -->
            <div id="quality-gate-card">
              <div class="adv-group-title" id="quality-gate-title">Tiêu chí Đạt/Trượt (Quality Gate) &amp; Chống báo nhầm</div>
              <div class="grid-2">
                <div class="field">
                  <label for="fail_on">Ngưỡng chặn lỗi (Quality Gate)</label>
                  <select id="fail_on">
                    <option value="none">Không chặn (none)</option>
                    <option value="critical">Critical</option>
                    <option value="high">High</option>
                    <option value="medium">Medium</option>
                    <option value="low">Low</option>
                  </select>
                </div>
                <div class="field">
                  <label for="ignore_file">File lỗi đã biết <span class="hint-inline">(JSON ignore rules)</span></label>
                  <input type="text" id="ignore_file" placeholder=".vqa-ignore.json" oninput="updateCliPreview()">
                </div>
              </div>
              <div id="ignore-regions-wrap" class="field">
                <label for="ignore_regions">Vùng bỏ qua khi diff <span class="hint-inline">(ymin,xmin,ymax,xmax; thang 0..1000)</span></label>
                <input type="text" id="ignore_regions" placeholder="0,0,60,1000; 940,0,1000,1000" oninput="updateCliPreview()">
              </div>
              <div class="field">
                <label for="extra_checklist_rules">Quy tắc bổ sung nhanh <span class="hint-inline">(áp dụng riêng cho lần chạy này, không cần tạo file)</span></label>
                <textarea id="extra_checklist_rules" placeholder="VD: Nút Thanh toán phải luôn hiển thị rõ&#10;Không để sót chữ tiếng Anh ở trang chủ"></textarea>
              </div>
              <div class="chip-grid" style="margin-bottom:4px;">
                <label class="chk-chip"><input type="checkbox" id="detectors_enabled" checked> Dò lỗi static/pixel tự động</label>
              </div>
            </div>

            <!-- Group C: Smoke Assertions (run & replay) -->
            <div id="assertions-card">
              <div class="adv-group-title">Khẳng định tự động (Smoke Assertions)</div>
              <div class="grid-2">
                <div class="field">
                  <label for="expect_texts">Chuỗi bắt buộc xuất hiện <span class="hint-inline">(cách nhau dấu phẩy)</span></label>
                  <input type="text" id="expect_texts" placeholder="Trang chủ, Đăng nhập" oninput="updateCliPreview()">
                </div>
                <div class="field">
                  <label for="forbid_texts">Chuỗi cấm xuất hiện <span class="hint-inline">(cách nhau dấu phẩy)</span></label>
                  <input type="text" id="forbid_texts" placeholder="500 Internal Error, undefined" oninput="updateCliPreview()">
                </div>
              </div>
            </div>

            <!-- Group D: Custom Matrix Profile (run & replay) -->
            <div id="matrix-custom-wrap">
              <div class="adv-group-title">Mở rộng chế độ màn hình (Custom Profile)</div>
              <div class="field">
                <label for="custom_profile">Profile màn hình tuỳ chỉnh <span class="hint-inline">(tuỳ chọn)</span></label>
                <input type="text" id="custom_profile" placeholder="vd: mini_dark:dark=1,font=1.3,size=720x1280,orient=landscape">
              </div>
            </div>

            <!-- Group E: Mobile Device Runtime Options (run & replay, Mobile only) -->
            <div id="device-opts-card">
              <div class="adv-group-title">Tuỳ chọn thiết bị di động</div>
              <div class="chip-grid">
                <label class="chk-chip" id="opt-keep-awake-wrap"><input type="checkbox" id="keep_awake" checked> Giữ sáng màn hình</label>
                <label class="chk-chip" id="opt-disable-anim-wrap"><input type="checkbox" id="disable_animations" checked> Tắt animation</label>
                <label class="chk-chip" id="opt-record-video-wrap"><input type="checkbox" id="record_video"> Quay video MP4</label>
                <label class="chk-chip" id="opt-clear-data-wrap"><input type="checkbox" id="clear_data_before_run"> Xoá data trước khi chạy</label>
              </div>
            </div>
          </div>
        </details>
      </section>
    </div>

    <!-- Right Sticky Sidebar: Action, Logs & History -->
    <aside class="sidebar">
      <section class="card">
        <div class="card-head" style="margin-bottom:12px;">
          <h2 class="card-title">Điều khiển chạy</h2>
          <span class="status-badge st-idle" id="job-status">SẴN SÀNG</span>
        </div>

        <div style="display:flex;flex-direction:column;gap:8px;">
          <button type="button" class="btn btn-primary btn-lg" id="btn-run" onclick="startRun()">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg>
            Bắt đầu kiểm thử
          </button>
          <button type="button" class="btn btn-danger btn-lg hidden" id="btn-stop" onclick="stopRun()">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="5" y="5" width="14" height="14" rx="2"/></svg>
            Dừng kiểm thử
          </button>
          <a class="btn btn-lg hidden" id="btn-open-report" href="#" target="_blank">
            Mở báo cáo HTML ↗
          </a>
        </div>

        <div class="preset-bar">
          <span class="preset-label">Mẫu cấu hình</span>
          <div class="btn-row" style="gap:5px;">
            <button type="button" class="btn btn-xs" onclick="loadPreset('standard')">Cơ bản</button>
            <button type="button" class="btn btn-xs" onclick="loadPreset('full_matrix')">Full Matrix</button>
            <button type="button" class="btn btn-xs" onclick="saveConfig()">Lưu JSON</button>
          </div>
        </div>

        <div class="console-head">
          <label style="margin:0;">Log trực tiếp</label>
          <button type="button" class="btn btn-xs btn-ghost" onclick="clearLogs()">Xoá log</button>
        </div>
        <div class="log-box" id="log-box">Sẵn sàng. Chọn thiết bị hoặc nguồn ảnh ở bên trái để bắt đầu.</div>

        <details class="adv" style="margin-top:11px;">
          <summary>Lệnh CLI tương đương</summary>
          <div class="adv-body" style="padding:10px;">
            <div class="cmd-box" id="cli-preview">python3 -m ui_visual_qa run</div>
            <div style="margin-top:7px;display:flex;justify-content:flex-end;">
              <button type="button" class="btn btn-xs" onclick="copyCli()">Copy lệnh</button>
            </div>
          </div>
        </details>
      </section>

      <section class="card">
        <div class="card-head" style="margin-bottom:10px;">
          <h2 class="card-title">Lịch sử các lần chạy</h2>
          <button type="button" class="btn btn-xs btn-ghost" onclick="loadHistory()" title="Tải lại lịch sử">↻ Làm mới</button>
        </div>
        <div class="history-list" id="history-list">
          <div style="color:var(--muted);font-size:12px;">Chưa có báo cáo nào.</div>
        </div>
      </section>
    </aside>
  </div>
</main>

<!-- Checklist Editor Modal -->
<div class="modal hidden" id="chk-modal" onclick="if(event.target===this)this.classList.add('hidden')">
  <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="chk-modal-title">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;">
      <strong id="chk-modal-title" style="font-size:15px;">Checklist</strong>
      <button type="button" class="btn btn-xs btn-ghost" onclick="document.getElementById('chk-modal').classList.add('hidden')">✕ Đóng</button>
    </div>
    <div class="field">
      <label for="chk-edit-name">Tên file checklist <span class="hint-inline">(không dấu, số, _, -, kết thúc .md)</span></label>
      <input type="text" id="chk-edit-name" placeholder="vd: my_app_rules.md">
      <div id="chk-edit-hint" style="font-size:11.5px;color:var(--muted);margin-top:4px;"></div>
    </div>
    <div class="field">
      <label for="chk-edit-body">Nội dung Markdown</label>
      <textarea id="chk-edit-body" class="modal-editor-textarea" placeholder="# Checklist kiểm tra giao diện&#10;&#10;- Quy tắc 1..."></textarea>
    </div>
    <div class="btn-row" style="justify-content:space-between;margin-top:14px;">
      <button type="button" class="btn btn-danger btn-sm hidden" id="chk-btn-delete" onclick="deleteEditingChecklist()">Xoá checklist</button>
      <div class="btn-row" style="margin-left:auto;">
        <button type="button" class="btn btn-sm" onclick="document.getElementById('chk-modal').classList.add('hidden')">Huỷ</button>
        <button type="button" class="btn btn-primary btn-sm" onclick="saveChecklistEditor()">Lưu checklist</button>
      </div>
    </div>
  </div>
</div>

<div class="toast hidden" id="toast" role="status" aria-live="polite"></div>

<script>
const CSRF = {json.dumps(csrf_token)};
const UI_PLATFORM = {json.dumps(mode_plat)};
let APP_STATE = null;
let CURRENT_MODE = 'run';
let LOG_IDX = 0;
let POLL_TIMER = null;
let TOAST_TIMER = null;

const MODE_DESCRIPTIONS = {{
  'run': 'AI tự mở ứng dụng, điều hướng qua các màn hình, chụp ảnh và chấm lỗi giao diện theo checklist.',
  'replay': 'Chạy lại kịch bản recorded_flow.json trên nhiều chế độ màn hình (Light/Dark/Chữ lớn) để bắt lỗi hồi quy nhanh.',
  'audit': 'Phân tích trực tiếp thư mục ảnh PNG có sẵn — không cần cắm điện thoại.',
  'compare': 'So sánh song song 2 thư mục ảnh (bản cũ vs bản mới) để phát hiện khác biệt giao diện.',
  'figma-compare': 'So sánh ảnh chụp app thực tế với thiết kế gốc trên Figma (link frame hoặc thư mục PNG).'
}};

const STATUS_LABELS = {{
  'idle': 'SẴN SÀNG',
  'running': 'ĐANG CHẠY',
  'completed': 'HOÀN TẤT',
  'gate_failed': 'FAIL GATE',
  'failed': 'LỖI',
  'stopped': 'ĐÃ DỪNG'
}};

function showToast(msg, kind = 'info') {{
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast' + (kind === 'error' ? ' error' : (kind === 'ok' ? ' ok' : ''));
  if (TOAST_TIMER) clearTimeout(TOAST_TIMER);
  TOAST_TIMER = setTimeout(() => el.classList.add('hidden'), 3200);
}}

function clearLogs() {{
  document.getElementById('log-box').textContent = 'Log đã xoá.';
}}

async function api(url, opts = {{}}) {{
  const headers = Object.assign({{ 'X-VQA-Token': CSRF }}, opts.headers || {{}});
  const res = await fetch(url, Object.assign({{}}, opts, {{ headers }}));
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}}

function updateScopeSummary() {{
  const el = document.getElementById('scope-summary');
  if (!el) return;
  const needDev = (CURRENT_MODE === 'run' || CURRENT_MODE === 'replay');
  const mCount = document.querySelectorAll('.prof-chk:checked').length;
  const cCount = document.querySelectorAll('.chk-chk:checked').length;
  el.textContent = needDev
    ? `${{mCount}} chế độ · ${{cCount}} checklist`
    : `${{cCount}} checklist`;
}}

function updateStep1Title() {{
  const t = document.getElementById('device-card-title');
  const btn = document.getElementById('btn-refresh-devices');
  const plat = activePlatform();
  const isIos = plat === 'ios';
  const isWeb = plat === 'web';
  const needDev = (CURRENT_MODE === 'run' || CURRENT_MODE === 'replay');
  if (!needDev) {{
    const map = {{
      'audit': 'Nguồn ảnh PNG cần kiểm tra',
      'compare': 'Chọn 2 thư mục ảnh để so sánh',
      'figma-compare': 'Ảnh App / Web & Thiết kế Figma'
    }};
    t.textContent = map[CURRENT_MODE] || 'Nguồn dữ liệu kiểm tra';
    if (btn) btn.classList.add('hidden');
  }} else if (isWeb) {{
    t.textContent = 'Trang web cần kiểm tra (Playwright)';
    if (btn) btn.classList.add('hidden');
  }} else {{
    t.textContent = isIos ? 'Thiết bị iOS & Ứng dụng' : 'Thiết bị Android & Ứng dụng';
    if (btn) btn.classList.remove('hidden');
  }}
}}

function escAttr(str) {{
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}}

function onStrategyChange() {{
  const strat = document.getElementById('strategy')?.value || 'breadth';
  const wrap = document.getElementById('scenarios-wrap');
  if (wrap) wrap.classList.toggle('hidden', strat !== 'guided');
  syncDefaultMission(activePlatform(), strat);
}}

function syncScopeVisibility() {{
  const needDev = (CURRENT_MODE === 'run' || CURRENT_MODE === 'replay');
  const plat = activePlatform();
  const isWeb = plat === 'web';
  const isIos = plat === 'ios';

  document.getElementById('matrix-card')?.classList.toggle('hidden', !needDev);
  document.getElementById('matrix-custom-wrap')?.classList.toggle('hidden', !needDev);
  document.getElementById('strategy-card')?.classList.toggle('hidden', CURRENT_MODE !== 'run');
  document.getElementById('assertions-card')?.classList.toggle('hidden', !needDev);
  document.getElementById('device-opts-card')?.classList.toggle('hidden', !needDev || isWeb);
  document.getElementById('ignore-regions-wrap')?.classList.toggle('hidden', CURRENT_MODE === 'figma-compare');

  // Platform-specific mobile device flags (keep_awake & record_video are Android ADB only)
  document.getElementById('opt-keep-awake-wrap')?.classList.toggle('hidden', isIos || isWeb);
  document.getElementById('opt-record-video-wrap')?.classList.toggle('hidden', isIos || isWeb);

  // Platform-specific placeholders/labels in Card 3
  const customProf = document.getElementById('custom_profile');
  if (customProf) {{
    customProf.placeholder = isWeb
      ? 'vd: laptop_dark:dark=1,size=1280x800'
      : 'vd: mini_dark:dark=1,font=1.3,size=720x1280,orient=landscape';
  }}
  const dlLabel = document.getElementById('deep-links-label');
  const dlInput = document.getElementById('deep_links');
  if (dlLabel && dlInput) {{
    if (isWeb) {{
      dlLabel.innerHTML = 'URL phụ cần mở thêm <span class="hint-inline">(mỗi dòng 1 URL)</span>';
      dlInput.placeholder = 'https://example.com/pricing\\nhttps://example.com/contact';
    }} else {{
      dlLabel.innerHTML = 'Deep Links <span class="hint-inline">(mỗi dòng 1 URI)</span>';
      dlInput.placeholder = 'myapp://settings';
    }}
  }}

  const qgTitle = document.getElementById('quality-gate-title');
  if (qgTitle) qgTitle.style.marginTop = (CURRENT_MODE === 'run') ? '' : '0';

  const advSum = document.getElementById('adv-scope-summary');
  if (advSum) {{
    if (CURRENT_MODE === 'run') {{
      advSum.innerHTML = 'Thiết lập nâng cao <span class="hint-inline">(Chiến lược &amp; Nhiệm vụ AI, Quality Gate, Assertions, Chống báo nhầm)</span>';
    }} else if (CURRENT_MODE === 'replay') {{
      advSum.innerHTML = 'Thiết lập nâng cao <span class="hint-inline">(Quality Gate, Assertions, Chống báo nhầm, Quy tắc nhanh)</span>';
    }} else {{
      advSum.innerHTML = 'Thiết lập nâng cao <span class="hint-inline">(Quality Gate, Chống báo nhầm, Quy tắc nhanh)</span>';
    }}
  }}
  onStrategyChange();
}}

function preferredDefaultChecklistName() {{
  if (CURRENT_MODE === 'figma-compare') return 'figma_fidelity';
  if ((CURRENT_MODE === 'run' || CURRENT_MODE === 'replay') && activePlatform() === 'web') return 'web_responsive';
  return 'default';
}}

function syncDefaultChecklistIfUnmodified() {{
  const checks = [...document.querySelectorAll('.chk-chk')];
  if (!checks.length) return;
  const selected = checks.filter(el => el.checked).map(el => (el.dataset.filename || '').replace(/\\.md$/i, ''));
  const autoDefaults = new Set(['default', 'web_responsive', 'figma_fidelity']);
  // Only auto-switch when user hasn't customized beyond a single built-in default checklist.
  if (selected.length === 0 || (selected.length === 1 && autoDefaults.has(selected[0]))) {{
    const want = preferredDefaultChecklistName();
    const hasWant = checks.some(el => (el.dataset.filename || '').replace(/\\.md$/i, '') === want);
    const target = hasWant ? want : 'default';
    checks.forEach(el => {{
      el.checked = ((el.dataset.filename || '').replace(/\\.md$/i, '') === target);
    }});
  }}
}}

function setMode(mode) {{
  CURRENT_MODE = mode;
  document.querySelectorAll('#mode-tabs .tab').forEach(b => {{
    const active = b.dataset.mode === mode;
    b.classList.toggle('active', active);
    b.setAttribute('aria-selected', active ? 'true' : 'false');
  }});
  const desc = document.getElementById('mode-desc');
  if (desc) desc.textContent = MODE_DESCRIPTIONS[mode] || '';
  const needDev = (mode === 'run' || mode === 'replay');
  const isWeb = activePlatform() === 'web';
  const platWrap = document.getElementById('platform-picker-wrap');
  if (platWrap) platWrap.classList.toggle('hidden', !needDev || UI_PLATFORM === 'web');
  document.getElementById('device-card').classList.toggle('hidden', !needDev || isWeb);
  document.getElementById('apk-section').classList.toggle('hidden', !needDev || isWeb);
  document.getElementById('web-section').classList.toggle('hidden', !needDev || !isWeb);
  document.getElementById('flow-section').classList.toggle('hidden', mode !== 'replay');
  document.getElementById('audit-section').classList.toggle('hidden', mode !== 'audit');
  document.getElementById('compare-section').classList.toggle('hidden', mode !== 'compare');
  document.getElementById('figma-section').classList.toggle('hidden', mode !== 'figma-compare');
  document.getElementById('baseline-opt-section').classList.toggle('hidden', mode === 'compare' || mode === 'figma-compare');
  document.getElementById('no-vlm-wrap').classList.toggle('hidden', needDev);
  syncScopeVisibility();
  syncDefaultChecklistIfUnmodified();
  updateStep1Title();
  updateScopeSummary();
  updateCliPreview();
}}

document.querySelectorAll('#mode-tabs .tab').forEach(btn => btn.addEventListener('click', () => setMode(btn.dataset.mode)));
document.addEventListener('keydown', e => {{
  if (e.key === 'Escape') document.getElementById('chk-modal').classList.add('hidden');
}});

function renderEnv(env) {{
  const pills = [];
  pills.push(`<span class="pill ok" title="Phiên bản Python">Python ${{env.python}}</span>`);
  pills.push(`<span class="pill ${{env.pillow ? 'ok' : 'warn'}}" title="Thư viện xử lý ảnh Pillow">Pillow ${{env.pillow || 'thiếu'}}</span>`);
  if (UI_PLATFORM === 'android' || UI_PLATFORM === 'all') {{
    pills.push(`<span class="pill ${{env.adb_path ? 'ok' : 'warn'}}" title="Android Debug Bridge">ADB ${{env.adb_path ? 'OK' : 'thiếu'}}</span>`);
    pills.push(`<span class="pill ${{env.kvm_ok ? 'ok' : 'warn'}}" title="Tăng tốc ảo hoá KVM cho Emulator">KVM ${{env.kvm_ok ? 'OK' : 'Tắt'}}</span>`);
  }}
  if (UI_PLATFORM === 'ios' || UI_PLATFORM === 'all') {{
    if (env.xcrun_path) pills.push(`<span class="pill ok" title="Xcode CLI tools">Xcode OK</span>`);
    pills.push(`<span class="pill ${{env.wda_ok ? 'ok' : 'warn'}}" title="Trạng thái WebDriverAgent">WDA ${{env.wda_ok ? 'OK' : 'Tắt'}}</span>`);
  }}
  const webEnv = env.web_env || {{}};
  const browsers = webEnv.browsers || [];
  const browserNames = browsers.map(b => b.name).join(', ');
  if (webEnv.playwright_installed) {{
    pills.push(`<span class="pill ok" title="Playwright sẵn sàng${{browserNames ? ' (' + browserNames + ')' : ''}}">Web OK</span>`);
  }} else {{
    pills.push(`<span class="pill warn" title="Cài thêm bằng: python -m pip install playwright">Web thiếu Playwright</span>`);
  }}
  const webHint = document.getElementById('web-env-hint');
  if (webHint) {{
    if (webEnv.playwright_installed) {{
      const bText = browserNames ? `Phát hiện trình duyệt: <strong>${{browserNames}}</strong>.` : 'Dùng Chromium của Playwright.';
      webHint.innerHTML = `<strong>Web (Playwright) sẵn sàng.</strong> ${{bText}} Tự bắt lỗi JS console, HTTP 4xx/5xx, ảnh vỡ và tràn ngang responsive.`;
    }} else if (webEnv.is_frozen) {{
      webHint.innerHTML = `<strong>Bản đóng gói này chưa tích hợp Playwright.</strong> Hãy tải bản phát hành mới nhất (đã kèm sẵn Playwright) hoặc chạy từ mã nguồn Python (<code>python -m pip install -r requirements.txt playwright</code>).`;
    }} else {{
      webHint.innerHTML = `<strong>Chưa cài Playwright.</strong> Chạy <code>python -m pip install playwright</code> (hoặc <code>python -m pip install -e ".[web]"</code> trong thư mục mã nguồn) rồi mở lại app để bật kiểm thử Web (tự dùng Chrome/Edge sẵn có trên máy).`;
    }}
  }}
  ['gemini', 'claude', 'openai'].forEach(p => {{
    if (env.api_keys[p]) pills.push(`<span class="pill ok" title="Đã cấu hình biến môi trường API key">${{p.toUpperCase()}}</span>`);
  }});
  if (env.figma_token_env) {{
    pills.push(`<span class="pill ok" title="Đã cấu hình FIGMA_TOKEN">FIGMA</span>`);
    const fb = document.getElementById('figma-env-badge');
    if (fb) fb.textContent = '(có trong env)';
  }}
  document.getElementById('env-pills').innerHTML = pills.join('');
}}

function activePlatform() {{
  const sel = document.getElementById('platform');
  if (sel && sel.value) return sel.value;
  return UI_PLATFORM === 'all' ? 'android' : UI_PLATFORM;
}}

function dropzonePlaceholderHtml(isIos) {{
  return isIos
    ? '<span><strong>Thả file .ipa</strong> hoặc bấm để chọn</span><small>Tự động đọc Bundle ID</small>'
    : '<span><strong>Thả file .apk</strong> hoặc bấm để chọn</span><small>Tự động đọc Package</small>';
}}

function allKnownMissionDefaults() {{
  const set = new Set();
  const add = v => {{ const s = String(v || '').trim(); if (s) set.add(s); }};
  add(APP_STATE?.default_mission);
  Object.values(APP_STATE?.default_missions || {{}}).forEach(add);
  Object.values(APP_STATE?.mission_presets || {{}}).forEach(platMap => {{
    Object.values(platMap || {{}}).forEach(add);
  }});
  return set;
}}

function missionFor(plat, key = 'breadth') {{
  const platPresets = (APP_STATE && APP_STATE.mission_presets && APP_STATE.mission_presets[plat]) || {{}};
  if (platPresets[key]) return platPresets[key];
  const map = (APP_STATE && APP_STATE.default_missions) || {{}};
  return map[plat] || APP_STATE?.default_mission || '';
}}

function syncDefaultMission(plat, strat) {{
  const el = document.getElementById('mission');
  if (!el) return;
  const s = strat || document.getElementById('strategy')?.value || 'breadth';
  const defaults = allKnownMissionDefaults();
  const cur = el.value.trim();
  if (!cur || defaults.has(cur)) {{
    el.value = missionFor(plat, s);
  }}
}}

function applyMissionPreset(key) {{
  const el = document.getElementById('mission');
  if (!el) return;
  el.value = missionFor(activePlatform(), key);
  updateCliPreview();
}}

function resetMissionDefault() {{
  const el = document.getElementById('mission');
  if (!el) return;
  const strat = document.getElementById('strategy')?.value || 'breadth';
  el.value = missionFor(activePlatform(), strat);
  updateCliPreview();
  showToast('Đã khôi phục Nhiệm vụ AI mặc định.', 'ok');
}}

function onPlatformChange() {{
  const plat = activePlatform();
  const isIos = plat === 'ios';
  const isWeb = plat === 'web';
  const needDev = (CURRENT_MODE === 'run' || CURRENT_MODE === 'replay');
  document.getElementById('device-card').classList.toggle('hidden', !needDev || isWeb);
  document.getElementById('apk-section').classList.toggle('hidden', !needDev || isWeb);
  document.getElementById('web-section').classList.toggle('hidden', !needDev || !isWeb);

  if (!isWeb) {{
    document.getElementById('serial-label').textContent = isIos
      ? 'UDID iOS (nếu nhiều máy)'
      : 'Serial ADB (nếu nhiều máy)';
    const advHint = document.getElementById('dev-adv-hint');
    if (advHint) advHint.textContent = isIos ? '(UDID thủ công)' : '(Serial thủ công / Emulator)';
    document.getElementById('wda-url-wrap').classList.toggle('hidden', !isIos);
    document.getElementById('ios-hint').classList.toggle('hidden', !isIos);
    document.getElementById('avd-wrap').classList.toggle('hidden', isIos);
    document.getElementById('activity-wrap').classList.toggle('hidden', isIos);
    document.getElementById('apk-file').setAttribute('accept', isIos ? '.ipa' : '.apk');
    document.getElementById('file-panel-title').textContent = isIos ? 'Cài từ file .ipa' : 'Cài từ file .apk';
    document.getElementById('app-path-label').textContent = isIos
      ? 'Hoặc đường dẫn file .ipa / .app'
      : 'Hoặc đường dẫn file .apk';
    document.getElementById('apk_path').placeholder = isIos
      ? 'path/to/MyApp.ipa hoặc MyApp.app'
      : 'path/to/app.apk';
    document.getElementById('pkg-label').textContent = isIos ? 'Bundle ID' : 'Package name';
    document.getElementById('pkg-filter').placeholder = isIos
      ? 'Gõ để lọc nhanh Bundle ID...'
      : 'Gõ để lọc nhanh package (vd: shopee, bank...)';
    if (!document.getElementById('apk_path').value.trim()) {{
      document.getElementById('apk-drop').innerHTML = dropzonePlaceholderHtml(isIos);
    }}
  }}
  if (APP_STATE && APP_STATE.profiles) renderProfiles(APP_STATE.profiles);
  syncScopeVisibility();
  syncDefaultChecklistIfUnmodified();
  syncDefaultMission(plat);
  updateStep1Title();
  updateScopeSummary();
  updateCliPreview();
}}

function setFigmaCrop(top, bottom) {{
  document.getElementById('crop_top').value = top;
  document.getElementById('crop_bottom').value = bottom;
  updateCliPreview();
  showToast(`Đã áp dụng tỷ lệ cắt ${{Math.round(top * 1000) / 10}}% / ${{Math.round(bottom * 1000) / 10}}%`, 'ok');
}}

function renderDevices(devices) {{
  const wrap = document.getElementById('device-list');
  if (!devices.length) {{
    let msg = '';
    if (UI_PLATFORM === 'ios') {{
      msg = 'Chưa thấy iPhone hoặc iOS Simulator (Booted). Mở Simulator hoặc bật WebDriverAgent rồi bấm Quét lại.';
    }} else if (UI_PLATFORM === 'android') {{
      msg = 'Chưa thấy thiết bị ADB nào. Cắm điện thoại Android (bật USB Debugging) hoặc mở Emulator rồi bấm Quét lại.';
    }} else {{
      msg = 'Chưa thấy thiết bị Android (ADB) hoặc iOS (Simulator / WDA) nào.';
    }}
    wrap.innerHTML = `<div class="device-empty">${{msg}}</div>`;
    return;
  }}
  const currentSerial = document.getElementById('serial').value;
  wrap.innerHTML = devices.map((d, idx) => {{
    const active = currentSerial ? currentSerial === d.serial : idx === 0;
    const plat = d.platform === 'ios' ? 'ios' : 'android';
    const badge = plat === 'ios'
      ? (d.is_simulator ? 'iOS Simulator' : 'iPhone USB')
      : (d.is_emulator ? 'Emulator' : 'Android USB');
    const osLabel = plat === 'ios' ? 'iOS' : 'Android';
    const label = d.model ? `${{d.manufacturer}} ${{d.model}}` : badge;
    const size = d.screen_size ? `${{d.screen_size[0]}}×${{d.screen_size[1]}}` : '';
    const dpi = d.density_dpi ? `@${{d.density_dpi}}dpi` : '';
    return `<div class="device-card ${{active ? 'selected' : ''}}" onclick="selectDevice('${{d.serial}}', '${{plat}}')">
      <input type="radio" name="dev_pick" ${{active ? 'checked' : ''}} aria-label="${{label}}">
      <div style="min-width:0;flex:1;">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <strong style="font-size:13px;">${{label}}</strong>
          <span class="chk-tag">${{badge}}</span>
          <span style="color:var(--muted);font-size:11.5px;">${{d.state}}</span>
        </div>
        <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${{osLabel}} ${{d.android_version || '?'}} · ${{d.serial}}${{size ? ' · ' + size : ''}} ${{dpi}}</div>
      </div>
    </div>`;
  }}).join('');
  if (!currentSerial && devices[0] && (devices[0].state === 'device' || devices[0].state === 'Booted')) {{
    document.getElementById('serial').value = devices[0].serial;
    if (UI_PLATFORM === 'all') {{
      document.getElementById('platform').value = devices[0].platform === 'ios' ? 'ios' : 'android';
      onPlatformChange();
    }}
  }}
}}

function selectDevice(serial, platform) {{
  document.getElementById('serial').value = serial;
  if (UI_PLATFORM === 'all' && (platform === 'ios' || platform === 'android')) {{
    document.getElementById('platform').value = platform;
    onPlatformChange();
  }}
  if (APP_STATE) renderDevices(APP_STATE.devices);
  updateCliPreview();
}}

async function refreshDevices() {{
  try {{
    const wda = document.getElementById('wda_url').value.trim();
    const qs = (UI_PLATFORM !== 'android' && wda) ? ('?wda_url=' + encodeURIComponent(wda)) : '';
    const data = await api('/api/devices' + qs);
    if (APP_STATE) APP_STATE.devices = data.devices;
    renderDevices(data.devices);
    showToast(`Tìm thấy ${{data.devices.length}} thiết bị.`, 'ok');
  }} catch (e) {{
    showToast('Lỗi quét thiết bị: ' + e.message, 'error');
  }}
}}

let INSTALLED_PACKAGES = [];
let CURRENT_DEVICE_PKG = '';

function clearApkPath() {{
  document.getElementById('apk_path').value = '';
  const fi = document.getElementById('apk-file');
  if (fi) fi.value = '';
  document.getElementById('apk-drop').innerHTML = dropzonePlaceholderHtml(activePlatform() === 'ios');
  updateCliPreview();
}}

async function detectCurrentApp() {{
  const statusEl = document.getElementById('pkg-detect-status');
  const serial = document.getElementById('serial').value.trim();
  const platform = document.getElementById('platform').value;
  const wdaUrl = document.getElementById('wda_url').value.trim();
  statusEl.textContent = 'Đang đọc app đang mở...';
  try {{
    const params = new URLSearchParams();
    if (serial) params.set('serial', serial);
    params.set('platform', platform);
    if (platform === 'ios' && wdaUrl) params.set('wda_url', wdaUrl);
    const data = await api('/api/device/current-app?' + params.toString());
    document.getElementById('package').value = data.package;
    document.getElementById('activity').value = '';
    clearApkPath();
    CURRENT_DEVICE_PKG = data.package;
    statusEl.textContent = `Đang mở: ${{data.package}}`;
    showToast(`Đã lấy app đang mở: ${{data.package}}`, 'ok');
    updateCliPreview();
  }} catch (e) {{
    statusEl.textContent = '';
    showToast('Không lấy được app đang mở: ' + e.message, 'error');
  }}
}}

async function loadInstalledPackages() {{
  const statusEl = document.getElementById('pkg-detect-status');
  const serial = document.getElementById('serial').value.trim();
  const platform = document.getElementById('platform').value;
  const wdaUrl = document.getElementById('wda_url').value.trim();
  const incSys = document.getElementById('include-sys-pkgs').checked;
  statusEl.textContent = 'Đang quét danh sách...';
  try {{
    const params = new URLSearchParams();
    if (serial) params.set('serial', serial);
    if (incSys) params.set('all', '1');
    params.set('platform', platform);
    if (platform === 'ios' && wdaUrl) params.set('wda_url', wdaUrl);
    const data = await api('/api/device/packages?' + params.toString());
    INSTALLED_PACKAGES = data.packages || [];
    CURRENT_DEVICE_PKG = data.current_package || '';
    document.getElementById('installed-pkg-wrap').classList.remove('hidden');
    document.getElementById('pkg-filter').value = '';
    renderInstalledPackageOptions(CURRENT_DEVICE_PKG);
    statusEl.textContent = `Tìm thấy ${{INSTALLED_PACKAGES.length}} ứng dụng`;
  }} catch (e) {{
    statusEl.textContent = '';
    showToast('Không quét được app đã cài: ' + e.message, 'error');
  }}
}}

function renderInstalledPackageOptions(highlightPkg) {{
  if (highlightPkg !== undefined) CURRENT_DEVICE_PKG = highlightPkg || '';
  const kw = (document.getElementById('pkg-filter').value || '').trim().toLowerCase();
  const filtered = kw
    ? INSTALLED_PACKAGES.filter(p => p.toLowerCase().includes(kw))
    : INSTALLED_PACKAGES;
  const sel = document.getElementById('pkg-picker');
  const opts = [`<option value="">-- Chọn ứng dụng đã cài (${{filtered.length}}) --</option>`];
  filtered.forEach(pkg => {{
    const mark = (CURRENT_DEVICE_PKG && pkg === CURRENT_DEVICE_PKG) ? ' (đang mở)' : '';
    opts.push(`<option value="${{pkg}}">${{pkg}}${{mark}}</option>`);
  }});
  sel.innerHTML = opts.join('');
}}

function pickInstalledPackage() {{
  const pkg = document.getElementById('pkg-picker').value;
  if (!pkg) return;
  document.getElementById('package').value = pkg;
  document.getElementById('activity').value = '';
  clearApkPath();
  document.getElementById('pkg-detect-status').textContent = `Đã chọn: ${{pkg}}`;
  updateCliPreview();
}}

function onProviderChange() {{
  const p = document.getElementById('provider').value;
  const badge = document.getElementById('env-key-badge');
  if (APP_STATE && APP_STATE.env.api_keys[p]) {{
    badge.textContent = '(đã có trong env)';
  }} else {{
    badge.textContent = '';
  }}
  updateCliPreview();
}}

function renderProfiles(profiles) {{
  const grid = document.getElementById('profile-grid');
  const isWeb = activePlatform() === 'web';
  const webOrder = ['web-desktop', 'web-desktop-dark', 'web-tablet', 'web-mobile', 'web-mobile-dark', 'offline'];
  const webDefaults = new Set(['web-desktop', 'web-mobile', 'web-desktop-dark']);
  const mobileDefaults = new Set(['light', 'dark', 'large-font']);
  const items = isWeb
    ? webOrder.map(name => profiles[name]).filter(Boolean)
    : Object.values(profiles).filter(p => !p.name.startsWith('web-'));
  const defaults = isWeb ? webDefaults : mobileDefaults;
  grid.innerHTML = items.map(p => `
    <label class="chk-chip" title="${{p.description}}">
      <input type="checkbox" class="prof-chk" value="${{p.name}}" ${{defaults.has(p.name) ? 'checked' : ''}} onchange="updateScopeSummary();updateCliPreview()">
      <span><strong>${{p.name}}</strong></span>
    </label>`).join('');
  updateScopeSummary();
}}

let EDITING_CHK_SOURCE = '';

function renderChecklists(checklists, preserveSelected = false) {{
  const grid = document.getElementById('checklist-grid');
  const prev = new Set();
  if (preserveSelected) {{
    document.querySelectorAll('.chk-chk:checked').forEach(el => prev.add(el.dataset.filename));
  }}
  const want = preferredDefaultChecklistName();
  const hasWant = checklists.some(c => c.name === want);
  const targetDefault = hasWant ? want : 'default';
  grid.innerHTML = checklists.map(c => {{
    const defaultPick = (c.name === targetDefault);
    const checked = preserveSelected ? prev.has(c.filename) : defaultPick;
    const tip = escAttr(c.title || c.filename);
    const tag = c.source === 'custom'
      ? '<span class="chk-tag">tuỳ chỉnh</span>'
      : (c.source === 'overridden' ? '<span class="chk-tag overridden">đã sửa</span>' : '');
    const rmBtn = c.source === 'custom'
      ? `<button type="button" class="chk-act del" onclick="deleteChecklist('${{c.filename}}', false)">xoá</button>`
      : (c.source === 'overridden'
        ? `<button type="button" class="chk-act del" onclick="deleteChecklist('${{c.filename}}', true)">khôi phục</button>`
        : '');
    return `<span class="chk-chip" title="${{tip}}">
      <input type="checkbox" class="chk-chk" data-filename="${{c.filename}}" value="${{c.path}}" ${{checked ? 'checked' : ''}} onchange="updateScopeSummary();updateCliPreview()">
      <span>${{c.filename}}</span>${{tag}}
      <button type="button" class="chk-act" onclick="openChecklistEditor('${{c.filename}}')">sửa</button>
      ${{rmBtn}}
    </span>`;
  }}).join('');
  updateScopeSummary();
}}

async function openChecklistEditor(filename) {{
  const titleEl = document.getElementById('chk-modal-title');
  const nameEl = document.getElementById('chk-edit-name');
  const bodyEl = document.getElementById('chk-edit-body');
  const hintEl = document.getElementById('chk-edit-hint');
  const delBtn = document.getElementById('chk-btn-delete');
  if (!filename) {{
    EDITING_CHK_SOURCE = 'new';
    titleEl.textContent = 'Thêm checklist mới';
    nameEl.value = '';
    nameEl.readOnly = false;
    bodyEl.value = [
      '# Checklist kiểm tra giao diện — Tuỳ chỉnh',
      '',
      'Mô tả ngắn bối cảnh / màn hình áp dụng.',
      '',
      '## 1. BẮT CHẶT — Tiêu chí phát hiện lỗi (FAIL)',
      '- **Lỗi bố cục / tràn chữ** (`overflow` / `truncation`): Mô tả dấu hiệu lỗi cụ thể cần bắt.',
      '- **Lỗi nghiệp vụ riêng** (`design_rule` / `copy`): Mô tả quy tắc riêng của sản phẩm.',
      '',
      '## 2. BỎ QUA — Chống báo lỗi giả',
      '- **KHÔNG báo lỗi** dữ liệu động hoặc thành phần cố ý rút gọn.',
      '',
      '## 3. Phân loại mức độ nghiêm trọng (`severity`)',
      '- `critical`: Chặn luồng chính hoặc mất nút thao tác.',
      '- `high`: Sai thông tin quan trọng, đè chữ rõ rệt.',
      '- `medium`: Lệch căn lề, khoảng cách hoặc nhãn phụ.',
      '- `low`: Tinh chỉnh thẩm mỹ nhỏ.',
      ''
    ].join('\\n');
    hintEl.textContent = 'Lưu tại thư mục custom_checklists/ (dùng được cả trên bản đóng gói).';
    delBtn.classList.add('hidden');
    document.getElementById('chk-modal').classList.remove('hidden');
    nameEl.focus();
    return;
  }}
  try {{
    const data = await api('/api/checklist?name=' + encodeURIComponent(filename));
    EDITING_CHK_SOURCE = data.source || 'builtin';
    titleEl.textContent = 'Sửa checklist: ' + data.filename;
    nameEl.value = data.filename;
    nameEl.readOnly = true;
    bodyEl.value = data.content;
    if (data.source === 'builtin') {{
      hintEl.textContent = 'Đây là checklist mặc định. Khi lưu, bản tuỳ chỉnh sẽ ghi riêng vào custom_checklists/ (có thể khôi phục gốc).';
      delBtn.classList.add('hidden');
    }} else if (data.source === 'overridden') {{
      hintEl.textContent = 'Bạn đang sửa bản ghi đè trong custom_checklists/.';
      delBtn.textContent = 'Khôi phục bản gốc';
      delBtn.classList.remove('hidden');
    }} else {{
      hintEl.textContent = 'Checklist tuỳ chỉnh lưu trong custom_checklists/.';
      delBtn.textContent = 'Xoá checklist';
      delBtn.classList.remove('hidden');
    }}
    document.getElementById('chk-modal').classList.remove('hidden');
  }} catch (e) {{
    showToast('Không mở được checklist: ' + e.message, 'error');
  }}
}}

async function saveChecklistEditor() {{
  const filename = document.getElementById('chk-edit-name').value.trim();
  const content = document.getElementById('chk-edit-body').value;
  if (!filename) {{ showToast('Vui lòng nhập tên file checklist.', 'error'); return; }}
  if (!content.trim()) {{ showToast('Nội dung checklist không được để trống.', 'error'); return; }}
  try {{
    const res = await api('/api/checklists', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ filename, content }})
    }});
    if (APP_STATE) APP_STATE.checklists = res.items;
    renderChecklists(res.items, true);
    const savedChk = document.querySelector(`.chk-chk[data-filename="${{res.filename}}"]`);
    if (savedChk && EDITING_CHK_SOURCE === 'new') savedChk.checked = true;
    document.getElementById('chk-modal').classList.add('hidden');
    updateScopeSummary();
    updateCliPreview();
    showToast(`Đã lưu checklist: ${{res.filename}}`, 'ok');
  }} catch (e) {{
    showToast('Không lưu được checklist: ' + e.message, 'error');
  }}
}}

async function deleteEditingChecklist() {{
  const filename = document.getElementById('chk-edit-name').value.trim();
  const ok = await deleteChecklist(filename, EDITING_CHK_SOURCE === 'overridden');
  if (ok) document.getElementById('chk-modal').classList.add('hidden');
}}

async function deleteChecklist(filename, isRevert) {{
  const msg = isRevert
    ? `Khôi phục checklist "${{filename}}" về nội dung mặc định?`
    : `Xoá hẳn checklist tuỳ chỉnh "${{filename}}"?`;
  if (!confirm(msg)) return false;
  try {{
    const res = await api('/api/checklists/delete', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ filename }})
    }});
    if (APP_STATE) APP_STATE.checklists = res.items;
    renderChecklists(res.items, true);
    updateCliPreview();
    showToast(isRevert ? `Đã khôi phục ${{filename}}` : `Đã xoá ${{filename}}`, 'ok');
    return true;
  }} catch (e) {{
    showToast('Không xoá được checklist: ' + e.message, 'error');
    return false;
  }}
}}

function gatherPayload() {{
  const plat = activePlatform();
  const matrix = [...document.querySelectorAll('.prof-chk:checked')].map(el => el.value);
  const checklists = [...document.querySelectorAll('.chk-chk:checked')].map(el => el.value);
  const webUrl = (document.getElementById('web_url')?.value || '').trim();
  const webBrowser = document.getElementById('web_browser')?.value || 'auto';
  const webViewport = document.getElementById('web_viewport')?.value || '1440x900';
  const webStorageState = (document.getElementById('web_storage_state')?.value || '').trim();
  const webShowBrowser = Boolean(document.getElementById('web_show_browser')?.checked);
  const webFullPage = Boolean(document.getElementById('web_full_page')?.checked);
  const webTrace = Boolean(document.getElementById('web_trace')?.checked);
  const maskSelectors = (document.getElementById('mask_selectors')?.value || '').trim();
  const ignoreRegions = (document.getElementById('ignore_regions')?.value || '').trim();
  const ignoreFile = (document.getElementById('ignore_file')?.value || '').trim();
  const expectTexts = (document.getElementById('expect_texts')?.value || '').trim();
  const forbidTexts = (document.getElementById('forbid_texts')?.value || '').trim();
  return {{
    mode: CURRENT_MODE,
    platform: plat,
    wda_url: document.getElementById('wda_url').value.trim(),
    web_url: webUrl,
    web_browser: webBrowser,
    web_headless: !webShowBrowser,
    web_storage_state: webStorageState,
    web_full_page: webFullPage,
    web_trace: webTrace,
    mask_selectors: maskSelectors,
    ignore_regions: ignoreRegions,
    ignore_file: ignoreFile,
    expect_texts: expectTexts,
    forbid_texts: forbidTexts,
    wm_size: plat === 'web' ? webViewport : '',
    serial: document.getElementById('serial').value.trim(),
    avd: document.getElementById('avd').value.trim(),
    apk_path: document.getElementById('apk_path').value.trim(),
    package: document.getElementById('package').value.trim(),
    activity: document.getElementById('activity').value.trim(),
    flow_path: document.getElementById('flow_path').value.trim(),
    screenshots_dir: document.getElementById('screenshots_dir').value.trim(),
    baseline_dir: (CURRENT_MODE === 'compare' ? document.getElementById('baseline_dir_cmp').value : document.getElementById('baseline_dir').value).trim(),
    current_dir: document.getElementById('current_dir').value.trim(),
    app_dir: document.getElementById('app_dir').value.trim(),
    figma_dir: document.getElementById('figma_dir').value.trim(),
    figma_urls: document.getElementById('figma_urls').value.trim(),
    figma_map: document.getElementById('figma_map').value.trim(),
    figma_token: document.getElementById('figma_token').value.trim(),
    crop_top: Number(document.getElementById('crop_top').value || 0),
    crop_bottom: Number(document.getElementById('crop_bottom').value || 0),
    provider: document.getElementById('provider').value,
    model: document.getElementById('model').value.trim(),
    qa_model: document.getElementById('qa_model').value.trim(),
    api_key: document.getElementById('api_key').value.trim(),
    base_url: document.getElementById('base_url').value.trim(),
    no_vlm: document.getElementById('no_vlm').checked,
    matrix: matrix,
    custom_profile: document.getElementById('custom_profile').value.trim(),
    checklists: checklists,
    extra_checklist_rules: document.getElementById('extra_checklist_rules').value.trim(),
    strategy: document.getElementById('strategy').value,
    max_steps: Number(document.getElementById('max_steps').value || 15),
    fail_on: document.getElementById('fail_on').value,
    mission: document.getElementById('mission').value,
    scenarios: document.getElementById('scenarios').value,
    deep_links: document.getElementById('deep_links').value,
    forbidden_labels: document.getElementById('forbidden_labels').value,
    keep_awake: document.getElementById('keep_awake').checked,
    disable_animations: document.getElementById('disable_animations').checked,
    record_video: document.getElementById('record_video').checked,
    clear_data_before_run: document.getElementById('clear_data_before_run').checked,
    detectors: {{ enabled: document.getElementById('detectors_enabled').checked }},
  }};
}}

function setWebLoginUi(active, text = '') {{
  const startBtn = document.getElementById('btn-web-login-start');
  const saveBtn = document.getElementById('btn-web-login-save');
  const cancelBtn = document.getElementById('btn-web-login-cancel');
  const statusEl = document.getElementById('web-login-status');
  if (startBtn) startBtn.classList.toggle('hidden', active);
  if (saveBtn) saveBtn.classList.toggle('hidden', !active);
  if (cancelBtn) cancelBtn.classList.toggle('hidden', !active);
  if (statusEl) statusEl.textContent = text;
}}

async function startWebLogin() {{
  const url = (document.getElementById('web_url')?.value || '').trim();
  const browser = document.getElementById('web_browser')?.value || 'auto';
  if (!url) {{ showToast('Vui lòng nhập URL trang web trước khi mở trình duyệt đăng nhập.', 'error'); return; }}
  setWebLoginUi(false, 'Đang mở trình duyệt...');
  try {{
    const res = await api('/api/web/login-start', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ url, browser }})
    }});
    setWebLoginUi(true, `Đã mở ${{res.browser || 'trình duyệt'}} — đăng nhập xong rồi bấm Lưu phiên.`);
    showToast('Đã mở cửa sổ trình duyệt để đăng nhập.', 'ok');
  }} catch (e) {{
    setWebLoginUi(false, '');
    showToast('Không mở được trình duyệt đăng nhập: ' + e.message, 'error');
  }}
}}

async function saveWebLogin() {{
  try {{
    const res = await api('/api/web/login-save', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{}})
    }});
    const el = document.getElementById('web_storage_state');
    if (el && res.path) el.value = res.path;
    setWebLoginUi(false, 'Đã lưu phiên đăng nhập.');
    updateCliPreview();
    showToast('Đã lưu storage_state.json: ' + (res.path || ''), 'ok');
  }} catch (e) {{
    showToast('Không lưu được phiên đăng nhập: ' + e.message, 'error');
  }}
}}

async function cancelWebLogin() {{
  try {{
    await api('/api/web/login-cancel', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{}})
    }});
    setWebLoginUi(false, 'Đã huỷ phiên đăng nhập.');
  }} catch (e) {{
    setWebLoginUi(false, '');
    showToast('Lỗi huỷ phiên: ' + e.message, 'error');
  }}
}}

function updateCliPreview() {{
  const p = gatherPayload();
  const parts = ['python -m ui_visual_qa', p.mode];
  if (p.mode === 'run' || p.mode === 'replay') {{
    if (p.platform === 'web') {{
      parts.push('--platform', 'web');
      if (p.web_url) parts.push('--url', `"${{p.web_url}}"`);
      if (p.web_browser && p.web_browser !== 'auto') parts.push('--browser', p.web_browser);
      if (!p.web_headless) parts.push('--show-browser');
      if (p.web_full_page) parts.push('--full-page');
      if (p.web_trace) parts.push('--web-trace');
      if (p.web_storage_state) parts.push('--storage-state', `"${{p.web_storage_state}}"`);
      if (p.mask_selectors) p.mask_selectors.split(',').map(s => s.trim()).filter(Boolean).forEach(s => parts.push('--mask-selector', `"${{s}}"`));
    }} else if (p.platform === 'ios') {{
      parts.push('--platform', 'ios');
      if (p.wda_url) parts.push('--wda-url', p.wda_url);
      if (p.apk_path) parts.push('--app', `"${{p.apk_path}}"`);
      if (p.package) parts.push('--bundle-id', p.package);
      if (p.serial) parts.push('--serial', p.serial);
    }} else {{
      if (p.apk_path) parts.push('--apk', `"${{p.apk_path}}"`);
      if (p.package) parts.push('--package', p.package);
      if (p.avd) parts.push('--avd', p.avd);
      if (p.serial) parts.push('--serial', p.serial);
    }}
    const m = [...p.matrix, ...(p.custom_profile ? [p.custom_profile] : [])];
    if (m.length) parts.push('--matrix', m.join(','));
  }}
  if (p.mode === 'replay' && p.flow_path) parts.push('--flow', `"${{p.flow_path}}"`);
  if (p.mode === 'audit' && p.screenshots_dir) parts.push('--screenshots-dir', `"${{p.screenshots_dir}}"`);
  if (p.mode === 'compare') {{
    if (p.baseline_dir) parts.push('--baseline-dir', `"${{p.baseline_dir}}"`);
    if (p.current_dir) parts.push('--current-dir', `"${{p.current_dir}}"`);
  }}
  if (p.mode === 'figma-compare') {{
    if (p.app_dir) parts.push('--app-dir', `"${{p.app_dir}}"`);
    if (p.figma_dir) parts.push('--figma-dir', `"${{p.figma_dir}}"`);
    if (p.figma_map) parts.push('--figma-map', `"${{p.figma_map}}"`);
    if (p.figma_urls) p.figma_urls.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean).forEach(u => parts.push('--figma-url', `"${{u}}"`));
  }}
  if (p.no_vlm && (p.mode === 'audit' || p.mode === 'compare' || p.mode === 'figma-compare')) parts.push('--no-vlm');
  else if (p.provider) parts.push('--provider', p.provider);
  if (p.mode === 'run') {{
    parts.push('--strategy', p.strategy, '--max-steps', String(p.max_steps));
    const curMission = (p.mission || '').trim();
    const baseMission = missionFor(p.platform, 'breadth').trim();
    if (curMission && curMission !== baseMission) {{
      parts.push('--mission', `"${{curMission.replace(/"/g, '\\\\"')}}"`);
    }}
    if (p.scenarios) {{
      p.scenarios.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean).forEach(s => parts.push('--scenario', `"${{s.replace(/"/g, '\\\\"')}}"`));
    }}
    if (p.deep_links) {{
      p.deep_links.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean).forEach(u => parts.push('--deep-link', `"${{u}}"`));
    }}
    const curForbid = (p.forbidden_labels || '').split(/[,\\n]/).map(s => s.trim()).filter(Boolean);
    const defForbid = (APP_STATE?.default_forbidden || []).map(s => String(s).trim()).filter(Boolean);
    if (curForbid.length && curForbid.join('|') !== defForbid.join('|')) {{
      curForbid.forEach(lbl => parts.push('--forbid-label', `"${{lbl}}"`));
    }}
  }}
  if ((p.mode === 'run' || p.mode === 'replay') && p.platform !== 'web') {{
    if (p.platform !== 'ios' && p.keep_awake) parts.push('--keep-awake');
    if (p.disable_animations) parts.push('--disable-animations');
    if (p.platform !== 'ios' && p.record_video) parts.push('--record-video');
    if (p.clear_data_before_run) parts.push('--clear-data');
  }}
  p.checklists.forEach(c => parts.push('--checklist', c));
  if (p.extra_checklist_rules) {{
    p.extra_checklist_rules.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean).forEach(r => parts.push('--extra-rule', `"${{r}}"`));
  }}
  if (p.mode !== 'figma-compare' && p.ignore_regions) p.ignore_regions.split(/[;\\n]/).map(s => s.trim()).filter(Boolean).forEach(r => parts.push('--ignore-region', `"${{r}}"`));
  if (p.ignore_file) parts.push('--ignore-file', `"${{p.ignore_file}}"`);
  if (p.mode === 'run' || p.mode === 'replay') {{
    if (p.expect_texts) p.expect_texts.split(',').map(s => s.trim()).filter(Boolean).forEach(t => parts.push('--expect-text', `"${{t}}"`));
    if (p.forbid_texts) p.forbid_texts.split(',').map(s => s.trim()).filter(Boolean).forEach(t => parts.push('--forbid-text', `"${{t}}"`));
  }}
  if (p.fail_on && p.fail_on !== 'none') parts.push('--fail-on', p.fail_on);
  if (!p.detectors.enabled) parts.push('--no-static-checks');
  document.getElementById('cli-preview').textContent = parts.join(' ');
}}

function copyCli() {{
  navigator.clipboard.writeText(document.getElementById('cli-preview').textContent)
    .then(() => showToast('Đã copy lệnh CLI.', 'ok'))
    .catch(() => showToast('Không thể copy tự động.', 'error'));
}}

async function loadPreset(name) {{
  try {{
    const data = await api('/api/preset?name=' + encodeURIComponent(name));
    if (data.package) document.getElementById('package').value = data.package;
    if (data.activity !== undefined) document.getElementById('activity').value = data.activity;
    if (data.strategy) {{
      document.getElementById('strategy').value = data.strategy;
      onStrategyChange();
    }}
    if (data.max_steps) document.getElementById('max_steps').value = data.max_steps;
    if (data.mission) document.getElementById('mission').value = data.mission;
    if (data.fail_on) document.getElementById('fail_on').value = data.fail_on;
    if (Array.isArray(data.forbidden_labels)) document.getElementById('forbidden_labels').value = data.forbidden_labels.join(', ');
    if (Array.isArray(data.matrix)) {{
      const set = new Set(data.matrix);
      document.querySelectorAll('.prof-chk').forEach(el => el.checked = set.has(el.value));
    }}
    if (Array.isArray(data.checklists)) {{
      const set = new Set(data.checklists);
      document.querySelectorAll('.chk-chk').forEach(el => {{
        const fn = el.dataset.filename || '';
        el.checked = set.has(el.value) || set.has('checklists/' + fn) || set.has('custom_checklists/' + fn);
      }});
    }}
    updateScopeSummary();
    updateCliPreview();
    showToast(`Đã nạp mẫu "${{name === 'full_matrix' ? 'Full Matrix' : 'Cơ bản'}}".`, 'ok');
  }} catch (e) {{
    showToast('Lỗi nạp mẫu: ' + e.message, 'error');
  }}
}}

async function saveConfig() {{
  const payload = gatherPayload();
  delete payload.api_key;
  delete payload.figma_token;
  const filename = prompt('Tên file JSON lưu cấu hình:', 'qa_config.json');
  if (!filename) return;
  try {{
    const res = await api('/api/save-config', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ filename, config: payload }})
    }});
    showToast('Đã lưu cấu hình: ' + res.path, 'ok');
  }} catch (e) {{
    showToast('Lỗi lưu cấu hình: ' + e.message, 'error');
  }}
}}

async function startRun() {{
  const payload = gatherPayload();
  try {{
    LOG_IDX = 0;
    document.getElementById('log-box').textContent = 'Đang khởi chạy phiên kiểm thử...\\n';
    document.getElementById('btn-open-report').classList.add('hidden');
    await api('/api/run', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify(payload)
    }});
    setJobUi('running');
    if (POLL_TIMER) clearInterval(POLL_TIMER);
    POLL_TIMER = setInterval(pollJob, 1000);
    pollJob();
  }} catch (e) {{
    showToast('Không thể chạy: ' + e.message, 'error');
  }}
}}

async function stopRun() {{
  try {{
    await api('/api/stop', {{ method: 'POST' }});
    showToast('Đang gửi yêu cầu dừng...', 'info');
  }} catch (e) {{
    showToast('Lỗi dừng: ' + e.message, 'error');
  }}
}}

function setJobUi(status) {{
  const badge = document.getElementById('job-status');
  badge.textContent = STATUS_LABELS[status] || status.toUpperCase();
  badge.className = 'status-badge st-' + status;
  const running = status === 'running';
  document.getElementById('btn-run').disabled = running;
  document.getElementById('btn-stop').classList.toggle('hidden', !running);
}}

async function pollJob() {{
  try {{
    const job = await api('/api/job?since=' + LOG_IDX);
    if (job.new_logs && job.new_logs.length) {{
      const box = document.getElementById('log-box');
      box.textContent += job.new_logs.join('\\n') + '\\n';
      box.scrollTop = box.scrollHeight;
      LOG_IDX = job.next_index;
    }}
    setJobUi(job.status);
    if (job.status !== 'running') {{
      clearInterval(POLL_TIMER);
      POLL_TIMER = null;
      if (job.report_url) {{
        const a = document.getElementById('btn-open-report');
        a.href = job.report_url;
        a.classList.remove('hidden');
      }}
      loadHistory();
    }}
  }} catch (e) {{
    console.error(e);
  }}
}}

async function loadHistory() {{
  try {{
    const data = await api('/api/history');
    const wrap = document.getElementById('history-list');
    if (!data.items.length) {{
      wrap.innerHTML = '<div style="color:var(--muted);font-size:12px;">Chưa có báo cáo nào.</div>';
      return;
    }}
    wrap.innerHTML = data.items.map(it => `
      <div class="history-item">
        <div class="history-info">
          <div class="history-title" title="${{it.folder}} · ${{it.package || '-'}}">${{it.package || it.folder}}</div>
          <div class="history-meta">
            <span class="chk-tag ${{it.gate_passed ? 'pass' : 'fail'}}">${{it.gate_passed ? 'PASS' : 'FAIL'}}</span>
            <span>${{it.screens}} màn</span>
            <span>· ${{it.total_issues}} lỗi</span>
            <span>· ${{it.generated_at}}</span>
          </div>
        </div>
        <a class="btn btn-xs" href="${{it.report_url}}" target="_blank">Mở</a>
      </div>`).join('');
  }} catch (e) {{}}
}}

// App package drag-and-drop upload
const drop = document.getElementById('apk-drop');
const fileInput = document.getElementById('apk-file');
drop.addEventListener('click', () => fileInput.click());
drop.addEventListener('dragover', e => {{ e.preventDefault(); drop.classList.add('drag'); }});
drop.addEventListener('dragleave', () => drop.classList.remove('drag'));
drop.addEventListener('drop', e => {{
  e.preventDefault(); drop.classList.remove('drag');
  if (e.dataTransfer.files[0]) uploadApk(e.dataTransfer.files[0]);
}});
fileInput.addEventListener('change', () => {{ if (fileInput.files[0]) uploadApk(fileInput.files[0]); }});

async function uploadApk(file) {{
  drop.innerHTML = '<strong>Đang tải lên...</strong><small>' + file.name + '</small>';
  try {{
    const res = await fetch('/api/upload-apk', {{
      method: 'POST',
      headers: {{ 'X-VQA-Token': CSRF, 'X-Filename': file.name, 'Content-Type': 'application/octet-stream' }},
      body: file
    }});
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Upload lỗi');
    document.getElementById('apk_path').value = data.path;
    if (data.platform === 'ios' || data.platform === 'android') {{
      document.getElementById('platform').value = data.platform;
      onPlatformChange();
    }}
    if (data.detected_package) document.getElementById('package').value = data.detected_package;
    drop.innerHTML = `<strong>${{data.filename}}</strong><small>${{(data.size_bytes / 1048576).toFixed(1)}} MB · Đã tải lên</small>`;
    showToast(`Đã nhận file ${{data.filename}}`, 'ok');
    updateCliPreview();
  }} catch (e) {{
    drop.innerHTML = '<strong>Lỗi upload</strong><small>' + e.message + '</small>';
    showToast('Lỗi upload: ' + e.message, 'error');
  }}
}}

document.querySelectorAll('input,select,textarea').forEach(el => el.addEventListener('input', updateCliPreview));

async function init() {{
  try {{
    const data = await api('/api/state');
    APP_STATE = data;
    if (data.env && data.env.wda_url) document.getElementById('wda_url').value = data.env.wda_url;
    renderEnv(data.env);
    renderDevices(data.devices);
    renderProfiles(data.profiles);
    renderChecklists(data.checklists);
    document.getElementById('provider').value = data.env.detected_provider || 'gemini';
    document.getElementById('mission').value = data.default_mission || '';
    document.getElementById('forbidden_labels').value = (data.default_forbidden || []).join(', ');
    onProviderChange();
    onPlatformChange();
    loadHistory();
    if (data.job && data.job.status === 'running') {{
      setJobUi('running');
      POLL_TIMER = setInterval(pollJob, 1000);
    }}
    updateCliPreview();
  }} catch (e) {{
    showToast('Không tải được trạng thái: ' + e.message, 'error');
  }}
}}
init();
</script>
</body>
</html>
"""


class WebUiServer:
    """Thread-safe loopback HTTP server exposing the Visual QA Control Panel."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        base_output_dir: Path | None = None,
        custom_checklists_dir: Path | None = None,
        ui_platform: str | None = None,
    ) -> None:
        self.host = host
        self.ui_platform = _normalize_ui_platform(ui_platform)
        self.base_output_dir = Path(base_output_dir or (resolve_writable_root() / "output")).resolve()
        self.base_output_dir.mkdir(parents=True, exist_ok=True)
        self.custom_checklists_dir = Path(
            custom_checklists_dir or resolve_custom_checklists_dir()
        ).resolve()
        self.csrf_token = secrets.token_hex(16)
        self.jobs = JobManager(
            self.base_output_dir,
            custom_checklists_dir=self.custom_checklists_dir,
        )
        self.web_login = WebLoginManager()

        handler_cls = self._make_handler()
        try:
            self.httpd = ThreadingHTTPServer((host, port), handler_cls)
        except OSError:
            if port == 0:
                raise
            # Automatically fall back to an available port if 8765 is occupied.
            self.httpd = ThreadingHTTPServer((host, 0), handler_cls)
        self.port = self.httpd.server_address[1]
        self.url = f"http://{self.host}:{self.port}"
        self._thread: threading.Thread | None = None

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                # Keep terminal clean instead of spamming every poll request.
                pass

            def _send_json(self, payload: Any, status: int = 200) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _send_html(self, html_text: str, status: int = 200) -> None:
                body = html_text.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _check_csrf(self) -> bool:
                token = self.headers.get("X-VQA-Token", "")
                if not secrets.compare_digest(token, outer.csrf_token):
                    self._send_json({"error": "Thiếu hoặc sai X-VQA-Token."}, status=403)
                    return False
                return True

            def _read_json_body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}

            def _serve_report_file(self, raw_path: str) -> None:
                rel = urllib.parse.unquote(raw_path.removeprefix("/reports/")).lstrip("/")
                if not rel or "\x00" in rel:
                    self._send_json({"error": "Đường dẫn không hợp lệ."}, status=403)
                    return
                candidate = (outer.base_output_dir / rel).resolve()
                try:
                    candidate.relative_to(outer.base_output_dir)
                except ValueError:
                    self._send_json({"error": "Truy cập ngoài thư mục báo cáo bị từ chối."}, status=403)
                    return
                if not candidate.exists() or not candidate.is_file():
                    self._send_json({"error": "Không tìm thấy file báo cáo."}, status=404)
                    return
                mime, _ = mimetypes.guess_type(str(candidate))
                data = candidate.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", mime or "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)

                if path == "/":
                    self._send_html(_render_ui_html(outer.csrf_token, ui_platform=outer.ui_platform))
                    return
                if path == "/api/state":
                    self._send_json(
                        {
                            "env": _collect_env_state(ui_platform=outer.ui_platform),
                            "devices": _collect_devices(ui_platform=outer.ui_platform),
                            "profiles": {k: v.to_dict() for k, v in BUILTIN_PROFILES.items()},
                            "checklists": _list_checklists(outer.custom_checklists_dir),
                            "presets": _list_presets(),
                            "strategies": list(STRATEGY_CHOICES),
                            "fail_on_choices": list(FAIL_ON_CHOICES),
                            "default_mission": default_mission_for_platform(
                                outer.ui_platform if outer.ui_platform in ("android", "ios", "web") else "android"
                            ),
                            "default_missions": {
                                "android": default_mission_for_platform("android"),
                                "ios": default_mission_for_platform("ios"),
                                "web": default_mission_for_platform("web"),
                            },
                            "mission_presets": {
                                "android": mission_presets_for_platform("android"),
                                "ios": mission_presets_for_platform("ios"),
                                "web": mission_presets_for_platform("web"),
                            },
                            "default_forbidden": list(DEFAULT_FORBIDDEN_LABELS),
                            "job": outer.jobs.snapshot(0),
                        }
                    )
                    return
                if path == "/api/devices":
                    wda_url = (qs.get("wda_url") or [""])[0].strip()
                    self._send_json(
                        {
                            "devices": _collect_devices(
                                wda_url=wda_url or None,
                                ui_platform=outer.ui_platform,
                            )
                        }
                    )
                    return
                if path == "/api/device/current-app":
                    serial = (qs.get("serial") or [""])[0].strip()
                    platform = (qs.get("platform") or ["android"])[0].strip().lower()
                    wda_url = (qs.get("wda_url") or [""])[0].strip()
                    try:
                        target_serial, pkg = _detect_current_app(
                            serial or None,
                            platform=platform,
                            wda_url=wda_url,
                        )
                    except AdbError as exc:
                        self._send_json({"error": str(exc)}, status=400)
                        return
                    if not pkg:
                        self._send_json(
                            {
                                "error": (
                                    "Không đọc được app đang mở. Hãy mở sáng màn hình và "
                                    "vào ứng dụng cần test trước."
                                )
                            },
                            status=404,
                        )
                        return
                    self._send_json({"serial": target_serial, "package": pkg})
                    return
                if path == "/api/device/packages":
                    serial = (qs.get("serial") or [""])[0].strip()
                    platform = (qs.get("platform") or ["android"])[0].strip().lower()
                    wda_url = (qs.get("wda_url") or [""])[0].strip()
                    include_sys = (qs.get("all") or ["0"])[0].strip().lower() in ("1", "true", "yes")
                    try:
                        target_serial, packages, current_pkg = _list_device_packages(
                            serial or None,
                            include_system=include_sys,
                            platform=platform,
                            wda_url=wda_url,
                        )
                    except AdbError as exc:
                        self._send_json({"error": str(exc)}, status=400)
                        return
                    self._send_json(
                        {
                            "serial": target_serial,
                            "current_package": current_pkg,
                            "packages": packages,
                        }
                    )
                    return
                if path == "/api/checklists":
                    self._send_json({"items": _list_checklists(outer.custom_checklists_dir)})
                    return
                if path == "/api/job":
                    since = int((qs.get("since") or ["0"])[0] or 0)
                    self._send_json(outer.jobs.snapshot(since))
                    return
                if path == "/api/history":
                    self._send_json({"items": _list_history(outer.base_output_dir)})
                    return
                if path == "/api/preset":
                    name = (qs.get("name") or [""])[0].strip()
                    if not _SAFE_NAME_RE.match(name):
                        self._send_json({"error": "Tên preset không hợp lệ."}, status=400)
                        return
                    target = (TOOL_ROOT / "configs" / f"{name}.json").resolve()
                    if not target.exists():
                        self._send_json({"error": "Không tìm thấy preset."}, status=404)
                        return
                    self._send_json(json.loads(target.read_text(encoding="utf-8")))
                    return
                if path == "/api/checklist":
                    raw_name = (qs.get("name") or [""])[0].strip()
                    if not raw_name:
                        rel = (qs.get("path") or [""])[0].strip().replace("\\", "/")
                        if rel.startswith("checklists/"):
                            raw_name = rel.removeprefix("checklists/")
                        elif rel.startswith("custom_checklists/"):
                            raw_name = rel.removeprefix("custom_checklists/")
                        else:
                            raw_name = rel
                    try:
                        fname = _sanitize_checklist_filename(raw_name)
                    except ValueError as exc:
                        self._send_json({"error": str(exc)}, status=400)
                        return
                    builtin_target = (CHECKLISTS_DIR / fname).resolve()
                    custom_target = (outer.custom_checklists_dir / fname).resolve()
                    try:
                        custom_target.relative_to(outer.custom_checklists_dir)
                        builtin_target.relative_to(CHECKLISTS_DIR.resolve())
                    except ValueError:
                        self._send_json({"error": "Truy cập bị từ chối."}, status=403)
                        return
                    is_builtin = builtin_target.exists()
                    is_custom = custom_target.exists()
                    if not is_custom and not is_builtin:
                        self._send_json({"error": "Không tìm thấy checklist."}, status=404)
                        return
                    target = custom_target if is_custom else builtin_target
                    overridden = is_builtin and is_custom
                    source = "overridden" if overridden else ("custom" if is_custom else "builtin")
                    self._send_json(
                        {
                            "name": Path(fname).stem,
                            "filename": fname,
                            "content": target.read_text(encoding="utf-8"),
                            "builtin": is_builtin,
                            "overridden": overridden,
                            "source": source,
                        }
                    )
                    return
                if path.startswith("/reports/"):
                    self._serve_report_file(path)
                    return
                self._send_json({"error": "Not found"}, status=404)

            def do_POST(self) -> None:
                if not self._check_csrf():
                    return
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path

                try:
                    if path == "/api/upload-apk":
                        raw_name = self.headers.get("X-Filename", "")
                        safe_name = _sanitize_app_filename(
                            raw_name,
                            allowed_platform=outer.ui_platform,
                        )
                        length = int(self.headers.get("Content-Length") or 0)
                        if length <= 0 or length > _MAX_UPLOAD_BYTES:
                            self._send_json({"error": "Kích thước file ứng dụng không hợp lệ."}, status=400)
                            return
                        upload_dir = outer.base_output_dir / "_uploads"
                        upload_dir.mkdir(parents=True, exist_ok=True)
                        dest = (upload_dir / safe_name).resolve()
                        dest.relative_to(upload_dir.resolve())
                        remaining = length
                        with dest.open("wb") as fh:
                            while remaining > 0:
                                chunk = self.rfile.read(min(65536, remaining))
                                if not chunk:
                                    break
                                fh.write(chunk)
                                remaining -= len(chunk)
                        is_ios_app = safe_name.lower().endswith(".ipa")
                        detected = (
                            detect_bundle_id_from_app(dest)
                            if is_ios_app
                            else AdbClient().detect_package_from_apk(dest)
                        )
                        self._send_json(
                            {
                                "path": str(dest),
                                "filename": safe_name,
                                "size_bytes": dest.stat().st_size,
                                "detected_package": detected or "",
                                "platform": "ios" if is_ios_app else "android",
                            }
                        )
                        return

                    if path == "/api/save-config":
                        body = self._read_json_body()
                        raw_fn = Path(str(body.get("filename") or "qa_config.json")).name
                        if not raw_fn.endswith(".json"):
                            raw_fn += ".json"
                        if not _SAFE_NAME_RE.match(raw_fn):
                            self._send_json({"error": "Tên file cấu hình không hợp lệ."}, status=400)
                            return
                        cfg_obj = dict(body.get("config") or {})
                        cfg_obj.pop("api_key", None)
                        cfg_obj.pop("figma_token", None)
                        dest = resolve_writable_root() / raw_fn
                        dest.write_text(
                            json.dumps(cfg_obj, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8",
                        )
                        self._send_json({"path": str(dest)})
                        return

                    if path == "/api/checklists":
                        body = self._read_json_body()
                        fname = _sanitize_checklist_filename(str(body.get("filename") or ""))
                        content = body.get("content")
                        if not isinstance(content, str) or not content.strip():
                            self._send_json({"error": "Nội dung checklist không được để trống."}, status=400)
                            return
                        encoded = content.encode("utf-8")
                        if len(encoded) > _MAX_CHECKLIST_BYTES:
                            self._send_json({"error": "Checklist quá lớn (tối đa 200 KB)."}, status=400)
                            return
                        outer.custom_checklists_dir.mkdir(parents=True, exist_ok=True)
                        dest = (outer.custom_checklists_dir / fname).resolve()
                        try:
                            dest.relative_to(outer.custom_checklists_dir)
                        except ValueError:
                            self._send_json({"error": "Truy cập bị từ chối."}, status=403)
                            return
                        dest.write_text(content, encoding="utf-8")
                        source = "overridden" if (CHECKLISTS_DIR / fname).exists() else "custom"
                        self._send_json(
                            {
                                "filename": fname,
                                "path": f"custom_checklists/{fname}",
                                "source": source,
                                "items": _list_checklists(outer.custom_checklists_dir),
                            }
                        )
                        return

                    if path == "/api/checklists/delete":
                        body = self._read_json_body()
                        fname = _sanitize_checklist_filename(str(body.get("filename") or ""))
                        dest = (outer.custom_checklists_dir / fname).resolve()
                        try:
                            dest.relative_to(outer.custom_checklists_dir)
                        except ValueError:
                            self._send_json({"error": "Truy cập bị từ chối."}, status=403)
                            return
                        is_builtin = (CHECKLISTS_DIR / fname).exists()
                        if dest.exists():
                            dest.unlink()
                            self._send_json(
                                {
                                    "deleted": True,
                                    "reverted_to_builtin": is_builtin,
                                    "items": _list_checklists(outer.custom_checklists_dir),
                                }
                            )
                            return
                        if is_builtin:
                            self._send_json(
                                {
                                    "error": (
                                        "Checklist mặc định không thể xoá vĩnh viễn — "
                                        "hãy bỏ tick nếu không dùng, hoặc bấm Sửa để tuỳ chỉnh riêng."
                                    )
                                },
                                status=400,
                            )
                            return
                        self._send_json({"error": "Không tìm thấy checklist."}, status=404)
                        return

                    if path == "/api/web/login-start":
                        body = self._read_json_body()
                        url = str(body.get("url") or "").strip()
                        browser = str(body.get("browser") or "auto").strip().lower() or "auto"
                        raw_fn = str(body.get("filename") or "storage_state.json").strip() or "storage_state.json"
                        safe_fn = Path(raw_fn.replace("\\", "/")).name
                        if not safe_fn.lower().endswith(".json"):
                            safe_fn += ".json"
                        if not _SAFE_NAME_RE.match(safe_fn) or safe_fn.startswith("."):
                            self._send_json({"error": "Tên file phiên đăng nhập không hợp lệ."}, status=400)
                            return
                        sess_dir = (outer.base_output_dir / "_sessions").resolve()
                        sess_dir.mkdir(parents=True, exist_ok=True)
                        save_path = (sess_dir / safe_fn).resolve()
                        save_path.relative_to(sess_dir)
                        info = outer.web_login.start(url, browser=browser, save_path=save_path)
                        self._send_json(info)
                        return

                    if path == "/api/web/login-save":
                        saved = outer.web_login.save()
                        self._send_json({"path": str(saved), "active": False})
                        return

                    if path == "/api/web/login-cancel":
                        outer.web_login.cancel()
                        self._send_json({"active": False})
                        return

                    if path == "/api/run":
                        payload = self._read_json_body()
                        job_id, out_dir = outer.jobs.start_job(payload)
                        self._send_json({"job_id": job_id, "output_dir": out_dir})
                        return

                    if path == "/api/stop":
                        ok = outer.jobs.request_stop()
                        self._send_json({"stopping": ok})
                        return

                    self._send_json({"error": "Not found"}, status=404)
                except (ValueError, RuntimeError, json.JSONDecodeError, AdbError) as exc:
                    self._send_json({"error": str(exc)}, status=400)

        return Handler

    def start_in_background(self) -> str:
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def serve_forever(self) -> None:
        self.httpd.serve_forever()

    def shutdown(self) -> None:
        try:
            self.web_login.cancel()
        except Exception:
            pass
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()


def serve_web_ui(
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    base_output_dir: Path | None = None,
    ui_platform: str | None = None,
) -> int:
    """Start the local Visual QA Web Control Panel and block until Ctrl+C."""
    server = WebUiServer(
        host=host,
        port=port,
        base_output_dir=base_output_dir,
        ui_platform=ui_platform,
    )
    label = (
        "UI Visual QA (iOS & Web)"
        if server.ui_platform == "ios"
        else (
            "UI Visual QA (Web)"
            if server.ui_platform == "web"
            else (
                "UI Visual QA (Android, iOS & Web)"
                if server.ui_platform == "all"
                else "UI Visual QA (Android & Web)"
            )
        )
    )
    print(f"=== {label} — Bảng điều khiển trực quan ===")
    print(f"Mở tại: {server.url}")
    print("Nhấn Ctrl+C để tắt.")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(server.url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐang tắt bảng điều khiển...")
    finally:
        server.shutdown()
    return 0
