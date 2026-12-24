"""Built-in loopback Web Control Panel for Android Visual QA (zero extra dependencies)."""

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
    detect_provider,
    parse_profile_spec,
    resolve_checklist_path,
    resolve_custom_checklists_dir,
    resolve_writable_root,
)
from .detectors import DetectorConfig
from .emulator import EmulatorManager, check_kvm_status, find_emulator_binary
from .figma import resolve_figma_token
from .ios import IosClient, check_wda_status, detect_bundle_id_from_app, list_ios_devices
from .reporter import write_reports
from .visual_qa import VisualQaAnalyzer, evaluate_quality_gate, resolve_figma_pairs
from .vlm import create_vlm_client

_SAFE_APK_RE = re.compile(r"^[A-Za-z0-9._-]+\.apk$", re.IGNORECASE)
_SAFE_APP_RE = re.compile(r"^[A-Za-z0-9._-]+\.(?:apk|ipa)$", re.IGNORECASE)
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SAFE_CHECKLIST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.md$")
_MAX_UPLOAD_BYTES = 500 * 1024 * 1024  # 500 MB
_MAX_CHECKLIST_BYTES = 200 * 1024  # 200 KB
UI_PLATFORM_CHOICES = ("android", "ios", "all")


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
        items.append(
            {
                "name": Path(fname).stem,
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
    detectors = DetectorConfig(
        enabled=bool(det_payload.get("enabled", True)),
        min_touch_dp=float(det_payload.get("min_touch_dp", 44.0)),
        overlap_ratio_threshold=float(det_payload.get("overlap_ratio_threshold", 0.35)),
        baseline_diff_threshold=float(
            payload.get("threshold") or det_payload.get("baseline_diff_threshold", 0.02)
        ),
    )

    apk_str = str(payload.get("apk_path") or "").strip()
    baseline_str = str(payload.get("baseline_dir") or "").strip()
    density_val = payload.get("density")
    font_val = payload.get("font_scale")
    wm_size_val = str(payload.get("wm_size") or "").strip() or None

    cfg = RunConfig(
        apk_path=Path(apk_str) if apk_str else None,
        package=str(payload.get("package") or DEFAULT_PACKAGE).strip() or DEFAULT_PACKAGE,
        activity=str(payload.get("activity") or "").strip(),
        serial=str(payload.get("serial") or "").strip() or None,
        output_dir=run_output_dir,
        max_steps=max(1, min(100, int(payload.get("max_steps") or 15))),
        step_delay_sec=max(0.2, float(payload.get("step_delay_sec") or 1.2)),
        mission=str(payload.get("mission") or DEFAULT_MISSION).strip() or DEFAULT_MISSION,
        checklist_path=checklist_paths[0],
        checklist_paths=checklist_paths,
        extra_checklist_rules=str(payload.get("extra_checklist_rules") or "").strip(),
        test_dark_mode=bool(payload.get("test_dark_mode", False)),
        wm_size=wm_size_val,
        density=int(density_val) if str(density_val or "").strip() else None,
        font_scale=float(font_val) if str(font_val or "").strip() else None,
        grant_permissions=bool(payload.get("grant_permissions", True)),
        strategy=str(payload.get("strategy") or "breadth").strip().lower(),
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
                    if config.platform == "ios":
                        device_client: Any = IosClient(udid=serial, wda_url=config.wda_url)
                        self.append_log(f"Kết nối thiết bị iOS qua WebDriverAgent ({device_client.wda_url})...")
                    else:
                        device_client = AdbClient(serial=serial)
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

                if config.platform != "ios" and config.emulator.avd_name:
                    self.append_log(f"Đang khởi động Android Emulator AVD '{config.emulator.avd_name}'...")
                    with EmulatorManager(config.emulator) as serial:
                        exploration = execute_device(serial)
                else:
                    exploration = execute_device(config.serial)

                logcat_findings = exploration.logcat_findings
                self.append_log(
                    f"Hoàn tất thu thập {len(exploration.steps)} bước ({len(logcat_findings)} cảnh báo logcat). Đang chấm Visual QA..."
                )
                density_dpi = exploration.device_info.density_dpi if exploration.device_info else 420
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
    default_plat = "ios" if mode_plat == "ios" else "android"
    is_ios_init = default_plat == "ios"
    if mode_plat == "ios":
        page_title = "iOS Visual QA — Bảng điều khiển"
    elif mode_plat == "all":
        page_title = "Mobile Visual QA (Android &amp; iOS) — Bảng điều khiển"
    else:
        page_title = "Android Visual QA — Bảng điều khiển"

    plat_picker_cls = "" if mode_plat == "all" else " hidden"
    ios_only_cls = "" if is_ios_init else " hidden"
    android_only_cls = " hidden" if is_ios_init else ""
    dev_card_title = (
        "1. Thiết bị iOS (iPhone / Simulator — WDA)"
        if is_ios_init
        else "1. Thiết bị Android (tự nhận qua ADB)"
    )
    serial_label = "UDID iOS (nếu nhiều máy)" if is_ios_init else "Serial ADB (nếu nhiều máy)"
    drop_html = (
        "Kéo thả file <strong>.ipa</strong> vào đây hoặc bấm để chọn (bỏ qua nếu app đã cài sẵn)"
        if is_ios_init
        else "Kéo thả file <strong>.apk</strong> vào đây hoặc bấm để chọn (bỏ qua nếu app đã cài sẵn)"
    )
    file_accept = ".ipa" if is_ios_init else ".apk"
    app_path_label = (
        "Đường dẫn file .ipa / .app (để trống nếu dùng app đã cài sẵn)"
        if is_ios_init
        else "Đường dẫn file .apk (để trống nếu dùng app đã cài sẵn)"
    )
    clear_app_label = "Xoá file app" if is_ios_init else "Xoá APK"
    app_path_ph = "path/to/MyApp.ipa hoặc MyApp.app" if is_ios_init else "path/to/app.apk"
    pkg_filter_ph = (
        "Gõ để lọc nhanh Bundle ID..."
        if is_ios_init
        else "Gõ để lọc nhanh package (vd: shopee, bank, vn...)"
    )
    pkg_label = "Bundle ID" if is_ios_init else "Package name"
    crop_top_init = "0.058" if is_ios_init else "0.045"
    crop_bot_init = "0.030" if is_ios_init else "0.035"
    sel_android = "" if is_ios_init else " selected"
    sel_ios = " selected" if is_ios_init else ""

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{page_title}</title>
<style>
  :root {{
    --bg: #f1f5f9;
    --surface: #ffffff;
    --border: #dbe2ea;
    --text: #0f172a;
    --muted: #475569;
    --primary: #2563eb;
    --primary-dark: #1d4ed8;
    --danger: #dc2626;
    --ok: #059669;
    --warn: #d97706;
    --radius: 12px;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); font-size: 14px; line-height: 1.45; }}
  .topbar {{ background: #0f172a; color: #f8fafc; padding: 14px 22px; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }}
  .topbar h1 {{ margin: 0; font-size: 18px; display: flex; align-items: center; gap: 8px; }}
  .env-pills {{ display: flex; flex-wrap: wrap; gap: 6px; font-size: 12px; }}
  .pill {{ padding: 3px 10px; border-radius: 999px; background: #1e293b; color: #cbd5e1; }}
  .pill.ok {{ background: #064e3b; color: #a7f3d0; }}
  .pill.warn {{ background: #78350f; color: #fde68a; }}
  .layout {{ max-width: 1320px; margin: 18px auto; padding: 0 16px 40px; display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(360px, 0.9fr); gap: 16px; align-items: start; }}
  @media (max-width: 980px) {{ .layout {{ grid-template-columns: 1fr; }} }}
  .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); padding: 16px 18px; margin-bottom: 14px; }}
  .card h2 {{ margin: 0 0 12px; font-size: 15px; display: flex; justify-content: space-between; align-items: center; gap: 8px; }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 14px; }}
  .tab {{ border: 1px solid var(--border); background: var(--surface); padding: 8px 14px; border-radius: 10px; font-weight: 600; font-size: 13px; cursor: pointer; color: var(--muted); }}
  .tab.active {{ background: var(--primary); color: #fff; border-color: var(--primary); }}
  .grid-2 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }}
  .grid-3 {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }}
  @media (max-width: 640px) {{ .grid-2, .grid-3 {{ grid-template-columns: 1fr; }} }}
  label {{ display: block; font-size: 12px; font-weight: 600; color: var(--muted); margin-bottom: 4px; }}
  input[type=text], input[type=password], input[type=number], select, textarea {{
    width: 100%; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; font-size: 13px; background: #fff; color: var(--text); font-family: inherit;
  }}
  textarea {{ min-height: 70px; resize: vertical; }}
  .field {{ margin-bottom: 10px; }}
  .device-list {{ display: grid; gap: 8px; margin-bottom: 10px; }}
  .device-card {{ border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; display: flex; align-items: center; gap: 10px; cursor: pointer; background: #f8fafc; }}
  .device-card.selected {{ border-color: var(--primary); background: #eff6ff; }}
  .dropzone {{ border: 2px dashed #94a3b8; border-radius: 10px; padding: 14px; text-align: center; cursor: pointer; background: #f8fafc; color: var(--muted); font-size: 13px; margin-bottom: 10px; }}
  .dropzone.drag {{ border-color: var(--primary); background: #eff6ff; color: var(--primary); }}
  .chip-grid {{ display: flex; flex-wrap: wrap; gap: 8px; }}
  .chk-chip {{ display: inline-flex; align-items: center; gap: 6px; border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; cursor: pointer; font-size: 12px; background: #f8fafc; user-select: none; }}
  .chk-chip input {{ margin: 0; }}
  .chk-chip small {{ color: var(--muted); }}
  .chk-tag {{ font-size: 10px; padding: 1px 6px; border-radius: 999px; background: #dbeafe; color: #1e40af; font-weight: 600; }}
  .chk-tag.overridden {{ background: #fef3c7; color: #92400e; }}
  .chk-act {{ font-size: 11px; color: var(--primary); text-decoration: none; cursor: pointer; background: none; border: none; padding: 0; font-weight: 600; }}
  .chk-act.del {{ color: var(--danger); }}
  .modal-editor-textarea {{ min-height: 300px; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12px; line-height: 1.5; }}
  .btn {{ border: 1px solid var(--border); background: #fff; color: var(--text); padding: 8px 14px; border-radius: 8px; font-size: 13px; font-weight: 600; cursor: pointer; }}
  .btn:hover {{ background: #f8fafc; }}
  .btn-sm {{ padding: 4px 10px; font-size: 12px; }}
  .btn-primary {{ background: var(--primary); border-color: var(--primary); color: #fff; }}
  .btn-primary:hover {{ background: var(--primary-dark); }}
  .btn-danger {{ background: var(--danger); border-color: var(--danger); color: #fff; }}
  .btn-row {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  .log-box {{ background: #0f172a; color: #e2e8f0; border-radius: 10px; padding: 12px; height: 240px; overflow-y: auto; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12px; white-space: pre-wrap; }}
  .cmd-box {{ background: #f1f5f9; border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; font-family: ui-monospace, Consolas, monospace; font-size: 12px; word-break: break-all; margin-bottom: 8px; }}
  .status-badge {{ padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; color: #fff; background: #64748b; }}
  .st-running {{ background: var(--primary); }}
  .st-completed {{ background: var(--ok); }}
  .st-gate_failed, .st-failed {{ background: var(--danger); }}
  .st-stopped {{ background: var(--warn); }}
  .hidden {{ display: none !important; }}
  .history-item {{ border-bottom: 1px solid var(--border); padding: 8px 0; display: flex; justify-content: space-between; align-items: center; gap: 8px; font-size: 12px; }}
  .history-item:last-child {{ border-bottom: none; }}
  iframe#report-frame {{ width: 100%; height: 460px; border: 1px solid var(--border); border-radius: 10px; background: #fff; }}
  .modal {{ position: fixed; inset: 0; background: rgba(15,23,42,0.65); display: flex; align-items: center; justify-content: center; padding: 20px; z-index: 100; }}
  .modal-box {{ background: #fff; border-radius: 12px; max-width: 760px; width: 100%; max-height: 82vh; overflow: auto; padding: 18px; }}
  .modal-box pre {{ white-space: pre-wrap; font-size: 12px; background: #f8fafc; padding: 12px; border-radius: 8px; }}
</style>
</head>
<body>
<div class="topbar">
  <h1>{page_title}</h1>
  <div class="env-pills" id="env-pills"><span class="pill">Đang kiểm tra môi trường...</span></div>
</div>

<div class="layout">
  <div>
    <div class="tabs" id="mode-tabs">
      <button class="tab active" data-mode="run">Khám phá AI (run)</button>
      <button class="tab" data-mode="replay">Chạy lại Flow (replay)</button>
      <button class="tab" data-mode="audit">Soi ảnh PNG (audit)</button>
      <button class="tab" data-mode="compare">So sánh 2 bản (compare)</button>
      <button class="tab" data-mode="figma-compare">So sánh Figma</button>
    </div>

    <div class="card" id="device-card">
      <h2>
        <span id="device-card-title">{dev_card_title}</span>
        <button class="btn btn-sm" onclick="refreshDevices()">↻ Quét lại thiết bị</button>
      </h2>
      <div class="grid-2" style="margin-bottom:8px;">
        <div class="field{plat_picker_cls}" id="platform-picker-wrap" style="margin-bottom:0;">
          <label>Nền tảng</label>
          <select id="platform" onchange="onPlatformChange()">
            <option value="android"{sel_android}>Android (Điện thoại USB / Emulator — ADB)</option>
            <option value="ios"{sel_ios}>iOS (iPhone thật / Simulator — WebDriverAgent)</option>
          </select>
        </div>
        <div class="field{ios_only_cls}" id="wda-url-wrap" style="margin-bottom:0;">
          <label>WebDriverAgent URL (mặc định máy Mac: http://127.0.0.1:8100)</label>
          <input type="text" id="wda_url" value="http://127.0.0.1:8100" placeholder="http://127.0.0.1:8100">
        </div>
      </div>
      <div id="ios-hint" class="{ios_only_cls.strip()}" style="font-size:12px;color:#1e40af;background:#eff6ff;border:1px solid #bfdbfe;border-radius:8px;padding:8px 10px;margin-bottom:10px;">
        <strong>Lưu ý iOS:</strong> Cần máy Mac có Xcode &amp; <strong>WebDriverAgent (WDA)</strong> đang chạy trên iPhone / iOS Simulator (cổng <code>8100</code>).
      </div>
      <div class="device-list" id="device-list"><div style="color:var(--muted);font-size:13px;">Chưa quét thiết bị...</div></div>
      <div class="grid-2">
        <div class="field"><label id="serial-label">{serial_label}</label><input type="text" id="serial" placeholder="Tự chọn máy đầu tiên"></div>
        <div class="field{android_only_cls}" id="avd-wrap"><label>AVD Emulator (nếu không cắm máy thật)</label><input type="text" id="avd" placeholder="Để trống nếu dùng điện thoại USB"></div>
      </div>
    </div>

    <div class="card">
      <h2>2. Nguồn ứng dụng / ảnh kiểm tra</h2>
      <div id="apk-section">
        <div class="dropzone" id="apk-drop">
          {drop_html}
          <input type="file" id="apk-file" accept="{file_accept}" style="display:none">
        </div>
        <div class="field">
          <label style="display:flex;justify-content:space-between;align-items:center;">
            <span id="app-path-label">{app_path_label}</span>
            <button type="button" class="chk-act" id="btn-clear-app" onclick="clearApkPath()">{clear_app_label}</button>
          </label>
          <input type="text" id="apk_path" placeholder="{app_path_ph}">
        </div>
        <div class="btn-row" style="margin-bottom:8px;">
          <button type="button" class="btn btn-sm" onclick="detectCurrentApp()">📱 Lấy app đang mở</button>
          <button type="button" class="btn btn-sm" onclick="loadInstalledPackages()">📋 Quét app đã cài trên máy</button>
          <label style="display:inline-flex;align-items:center;gap:4px;margin:0;font-weight:500;">
            <input type="checkbox" id="include-sys-pkgs"> Gồm app hệ thống
          </label>
          <span id="pkg-detect-status" style="font-size:12px;color:var(--muted);"></span>
        </div>
        <div class="field hidden" id="installed-pkg-wrap">
          <input type="text" id="pkg-filter" placeholder="{pkg_filter_ph}" oninput="renderInstalledPackageOptions()" style="margin-bottom:6px;">
          <select id="pkg-picker" onchange="pickInstalledPackage()"></select>
        </div>
        <div class="grid-2">
          <div class="field"><label id="pkg-label">{pkg_label}</label><input type="text" id="package" value="com.example.app"></div>
          <div class="field{android_only_cls}" id="activity-wrap"><label>Activity (tuỳ chọn)</label><input type="text" id="activity" placeholder="Tự mở bằng launcher"></div>
        </div>
      </div>
      <div class="field hidden" id="flow-section"><label>File recorded_flow.json</label><input type="text" id="flow_path" placeholder="output/.../recorded_flow.json"></div>
      <div class="field hidden" id="audit-section"><label>Thư mục ảnh PNG cần soi</label><input type="text" id="screenshots_dir" placeholder="path/to/screenshots"></div>
      <div class="grid-2 hidden" id="compare-section">
        <div class="field"><label>Thư mục Baseline (bản cũ)</label><input type="text" id="baseline_dir_cmp" placeholder="path/to/v1_shots"></div>
        <div class="field"><label>Thư mục Current (bản mới)</label><input type="text" id="current_dir" placeholder="path/to/v2_shots"></div>
      </div>
      <div class="hidden" id="figma-section">
        <div class="grid-2">
          <div class="field"><label>Thư mục ảnh chụp App (hoặc 1 file .png)</label><input type="text" id="app_dir" placeholder="output/.../screenshots"></div>
          <div class="field"><label>Thư mục ảnh Export từ Figma (nếu không dùng link)</label><input type="text" id="figma_dir" placeholder="path/to/figma_pngs"></div>
        </div>
        <div class="field"><label>Hoặc dán Link Frame Figma (mỗi dòng 1 link có node-id)</label><textarea id="figma_urls" placeholder="https://www.figma.com/design/<file_key>/...?node-id=12-34"></textarea></div>
        <div class="grid-2">
          <div class="field"><label>File figma_map.json (tuỳ chọn)</label><input type="text" id="figma_map" placeholder="path/to/figma_map.json"></div>
          <div class="field"><label>FIGMA_TOKEN (giữ trong RAM) <span id="figma-env-badge" style="color:var(--ok);font-weight:700;"></span></label><input type="password" id="figma_token" placeholder="Bỏ trống nếu dùng thư mục PNG hoặc env"></div>
        </div>
        <div class="grid-2">
          <div class="field"><label>Tỷ lệ cắt status bar trên</label><input type="number" id="crop_top" step="0.005" value="{crop_top_init}" min="0" max="0.25"></div>
          <div class="field"><label>Tỷ lệ cắt thanh điều hướng dưới</label><input type="number" id="crop_bottom" step="0.005" value="{crop_bot_init}" min="0" max="0.25"></div>
        </div>
        <div class="btn-row" style="margin-bottom:8px;">
          <button type="button" class="btn btn-sm" onclick="setFigmaCrop(0.045, 0.035)">Mẫu Android (4.5% / 3.5%)</button>
          <button type="button" class="btn btn-sm" onclick="setFigmaCrop(0.058, 0.030)">Mẫu iOS / iPhone (5.8% / 3.0%)</button>
        </div>
      </div>
      <div class="field" id="baseline-opt-section"><label>Baseline Dir so sánh hồi quy (tuỳ chọn)</label><input type="text" id="baseline_dir" placeholder="Để trống nếu không so sánh bản cũ"></div>
    </div>

    <div class="card">
      <h2>3. Vision LLM (giữ key trong RAM, không lưu ra file)</h2>
      <div class="grid-3">
        <div class="field">
          <label>Provider</label>
          <select id="provider" onchange="onProviderChange()">
            <option value="gemini">Gemini</option>
            <option value="claude">Claude</option>
            <option value="openai">OpenAI / Proxy</option>
            <option value="mock">Mock (offline)</option>
          </select>
        </div>
        <div class="field"><label>Model điều hướng</label><input type="text" id="model" placeholder="mặc định theo provider"></div>
        <div class="field"><label>QA Model (tuỳ chọn)</label><input type="text" id="qa_model" placeholder="dùng chung model trên"></div>
      </div>
      <div class="grid-2">
        <div class="field">
          <label>API Key <span id="env-key-badge" style="color:var(--ok);font-weight:700;"></span></label>
          <input type="password" id="api_key" placeholder="Bỏ trống nếu đã đặt biến môi trường">
        </div>
        <div class="field"><label>Base URL (tuỳ chọn, OpenRouter/vLLM)</label><input type="text" id="base_url" placeholder="https://api.openai.com/v1"></div>
      </div>
      <label class="chk-chip hidden" id="no-vlm-wrap"><input type="checkbox" id="no_vlm"> Chỉ chạy bộ dò static/pixel/diff (không gọi VLM, 0 token)</label>
    </div>

    <div class="card" id="matrix-card">
      <h2>4. Ma trận kiểm thử (Matrix Profiles — khám phá 1 lần, replay 0 token)</h2>
      <div class="chip-grid" id="profile-grid"></div>
      <div class="field" style="margin-top:10px;">
        <label>Profile tuỳ chỉnh inline (tuỳ chọn)</label>
        <input type="text" id="custom_profile" placeholder="vd: mini_dark:dark=1,font=1.3,size=720x1280,orient=landscape">
      </div>
    </div>

    <div class="card">
      <h2>
        <span>5. Checklist kiểm tra giao diện</span>
        <button class="btn btn-sm" onclick="openChecklistEditor(null)">+ Thêm checklist mới</button>
      </h2>
      <div class="chip-grid" id="checklist-grid"></div>
      <div class="field" style="margin-top:10px;margin-bottom:0;">
        <label>Quy tắc bổ sung nhanh (tuỳ chọn — áp dụng riêng cho lần chạy này, không cần tạo file)</label>
        <textarea id="extra_checklist_rules" placeholder="VD: Kiểm tra nút Thanh toán luôn hiển thị rõ trên mọi màn hình&#10;Đảm bảo không có chữ tiếng Anh sót lại ở trang chủ"></textarea>
      </div>
    </div>

    <div class="card" id="strategy-card">
      <h2>6. Chiến lược AI, Guardrail & Tuỳ chọn thiết bị</h2>
      <div class="grid-3">
        <div class="field">
          <label>Chiến lược</label>
          <select id="strategy">
            <option value="breadth">breadth (Quét rộng)</option>
            <option value="deep">deep (Đi sâu form/sheet)</option>
            <option value="chaos">chaos (Stress lỗi)</option>
            <option value="guided">guided (Theo kịch bản)</option>
          </select>
        </div>
        <div class="field"><label>Số bước tối đa</label><input type="number" id="max_steps" value="15" min="1" max="100"></div>
        <div class="field">
          <label>Quality Gate (--fail-on)</label>
          <select id="fail_on">
            <option value="none">none (Không chặn)</option>
            <option value="critical">critical</option>
            <option value="high">high</option>
            <option value="medium">medium</option>
            <option value="low">low</option>
          </select>
        </div>
      </div>
      <div class="field"><label>Nhiệm vụ AI (Mission)</label><textarea id="mission"></textarea></div>
      <div class="grid-2">
        <div class="field"><label>Kịch bản (mỗi dòng 1 mục, dùng cho guided)</label><textarea id="scenarios" placeholder="Mở màn cài đặt&#10;Chuyển tab lịch"></textarea></div>
        <div class="field"><label>Deep Links (mỗi dòng 1 URI)</label><textarea id="deep_links" placeholder="myapp://settings"></textarea></div>
      </div>
      <div class="field"><label>Nhãn CẤM bấm (Guardrail, cách nhau dấu phẩy)</label><input type="text" id="forbidden_labels" placeholder="xoá tài khoản, đăng xuất, sos, thanh toán"></div>
      <div class="chip-grid">
        <label class="chk-chip"><input type="checkbox" id="keep_awake" checked> Giữ sáng màn hình USB</label>
        <label class="chk-chip"><input type="checkbox" id="disable_animations" checked> Tắt animation</label>
        <label class="chk-chip"><input type="checkbox" id="record_video"> Quay video MP4</label>
        <label class="chk-chip"><input type="checkbox" id="clear_data_before_run"> Xoá data app trước khi chạy</label>
        <label class="chk-chip"><input type="checkbox" id="detectors_enabled" checked> Dò static/pixel/overflow tự động</label>
      </div>
    </div>
  </div>

  <div>
    <div class="card">
      <h2>
        <span>Điều khiển chạy</span>
        <span class="status-badge" id="job-status">IDLE</span>
      </h2>
      <div class="btn-row" style="margin-bottom:10px;">
        <button class="btn btn-sm" onclick="loadPreset('standard')">Nạp mẫu Cơ bản</button>
        <button class="btn btn-sm" onclick="loadPreset('full_matrix')">Nạp mẫu Full Matrix</button>
        <button class="btn btn-sm" onclick="saveConfig()">Lưu JSON</button>
      </div>
      <div class="btn-row" style="margin-bottom:10px;">
        <button class="btn btn-primary" id="btn-run" onclick="startRun()">▶ Chạy kiểm thử</button>
        <button class="btn btn-danger hidden" id="btn-stop" onclick="stopRun()">■ Dừng</button>
        <a class="btn hidden" id="btn-open-report" href="#" target="_blank" style="text-decoration:none;">Mở báo cáo HTML ↗</a>
      </div>
      <label>Lệnh CLI tương đương <button class="btn btn-sm" onclick="copyCli()" style="margin-left:6px;">Copy</button></label>
      <div class="cmd-box" id="cli-preview">python3 -m android_visual_qa run</div>
      <label>Log trực tiếp</label>
      <div class="log-box" id="log-box">Sẵn sàng. Cắm điện thoại USB hoặc chọn ảnh để bắt đầu.</div>
    </div>

    <div class="card hidden" id="report-preview-card">
      <h2><span>Xem nhanh báo cáo</span></h2>
      <iframe id="report-frame" src="about:blank"></iframe>
    </div>

    <div class="card">
      <h2>
        <span>Lịch sử các lần chạy</span>
        <button class="btn btn-sm" onclick="loadHistory()">↻</button>
      </h2>
      <div id="history-list"><div style="color:var(--muted);font-size:12px;">Chưa có báo cáo nào.</div></div>
    </div>
  </div>
</div>

<div class="modal hidden" id="chk-modal" onclick="if(event.target===this)this.classList.add('hidden')">
  <div class="modal-box">
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
      <strong id="chk-modal-title">Checklist</strong>
      <button class="btn btn-sm" onclick="document.getElementById('chk-modal').classList.add('hidden')">Đóng</button>
    </div>
    <div class="field">
      <label>Tên file checklist (chữ không dấu, số, _, -, kết thúc .md)</label>
      <input type="text" id="chk-edit-name" placeholder="vd: my_app_rules.md">
      <div id="chk-edit-hint" style="font-size:11px;color:var(--muted);margin-top:4px;"></div>
    </div>
    <div class="field">
      <label>Nội dung Markdown</label>
      <textarea id="chk-edit-body" class="modal-editor-textarea" placeholder="# Checklist kiểm tra giao diện&#10;&#10;- Quy tắc 1..."></textarea>
    </div>
    <div class="btn-row" style="justify-content:space-between;">
      <button class="btn btn-danger btn-sm hidden" id="chk-btn-delete" onclick="deleteEditingChecklist()">Xoá checklist</button>
      <div class="btn-row" style="margin-left:auto;">
        <button class="btn btn-sm" onclick="document.getElementById('chk-modal').classList.add('hidden')">Huỷ</button>
        <button class="btn btn-primary btn-sm" onclick="saveChecklistEditor()">Lưu checklist</button>
      </div>
    </div>
  </div>
</div>

<script>
const CSRF = {json.dumps(csrf_token)};
const UI_PLATFORM = {json.dumps(mode_plat)};
let APP_STATE = null;
let CURRENT_MODE = 'run';
let LOG_IDX = 0;
let POLL_TIMER = null;

async function api(url, opts = {{}}) {{
  const headers = Object.assign({{ 'X-VQA-Token': CSRF }}, opts.headers || {{}});
  const res = await fetch(url, Object.assign({{}}, opts, {{ headers }}));
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}}

function setMode(mode) {{
  CURRENT_MODE = mode;
  document.querySelectorAll('#mode-tabs .tab').forEach(b => b.classList.toggle('active', b.dataset.mode === mode));
  const needDev = (mode === 'run' || mode === 'replay');
  document.getElementById('device-card').classList.toggle('hidden', !needDev);
  document.getElementById('apk-section').classList.toggle('hidden', !needDev);
  document.getElementById('flow-section').classList.toggle('hidden', mode !== 'replay');
  document.getElementById('audit-section').classList.toggle('hidden', mode !== 'audit');
  document.getElementById('compare-section').classList.toggle('hidden', mode !== 'compare');
  document.getElementById('figma-section').classList.toggle('hidden', mode !== 'figma-compare');
  document.getElementById('baseline-opt-section').classList.toggle('hidden', mode === 'compare' || mode === 'figma-compare');
  document.getElementById('matrix-card').classList.toggle('hidden', !needDev);
  document.getElementById('strategy-card').classList.toggle('hidden', mode !== 'run');
  document.getElementById('no-vlm-wrap').classList.toggle('hidden', needDev);
  updateCliPreview();
}}

document.querySelectorAll('#mode-tabs .tab').forEach(btn => btn.addEventListener('click', () => setMode(btn.dataset.mode)));

function renderEnv(env) {{
  const pills = [];
  pills.push(`<span class="pill ok">Python ${{env.python}}</span>`);
  pills.push(`<span class="pill ${{env.pillow ? 'ok' : 'warn'}}">Pillow ${{env.pillow || 'MISS'}}</span>`);
  if (UI_PLATFORM === 'android' || UI_PLATFORM === 'all') {{
    pills.push(`<span class="pill ${{env.adb_path ? 'ok' : 'warn'}}">ADB ${{env.adb_path ? 'OK' : 'MISS'}}</span>`);
    pills.push(`<span class="pill ${{env.kvm_ok ? 'ok' : 'warn'}}">KVM ${{env.kvm_ok ? 'OK' : 'OFF'}}</span>`);
  }}
  if (UI_PLATFORM === 'ios' || UI_PLATFORM === 'all') {{
    if (env.xcrun_path) pills.push(`<span class="pill ok">Xcode OK</span>`);
    pills.push(`<span class="pill ${{env.wda_ok ? 'ok' : 'warn'}}">iOS WDA ${{env.wda_ok ? 'OK' : 'OFF'}}</span>`);
  }}
  ['gemini', 'claude', 'openai'].forEach(p => {{
    if (env.api_keys[p]) pills.push(`<span class="pill ok">${{p.toUpperCase()}} KEY</span>`);
  }});
  if (env.figma_token_env) {{
    pills.push(`<span class="pill ok">FIGMA TOKEN</span>`);
    const fb = document.getElementById('figma-env-badge');
    if (fb) fb.textContent = '(đã có trong env)';
  }}
  document.getElementById('env-pills').innerHTML = pills.join('');
}}

function activePlatform() {{
  return UI_PLATFORM === 'all' ? document.getElementById('platform').value : UI_PLATFORM;
}}

function dropzonePlaceholderHtml(isIos) {{
  return isIos
    ? 'Kéo thả file <strong>.ipa</strong> vào đây hoặc bấm để chọn (bỏ qua nếu app đã cài sẵn)'
    : 'Kéo thả file <strong>.apk</strong> vào đây hoặc bấm để chọn (bỏ qua nếu app đã cài sẵn)';
}}

function onPlatformChange() {{
  const plat = activePlatform();
  const isIos = plat === 'ios';
  document.getElementById('platform').value = plat;
  document.getElementById('device-card-title').textContent = isIos
    ? '1. Thiết bị iOS (iPhone / Simulator — WDA)'
    : '1. Thiết bị Android (tự nhận qua ADB)';
  document.getElementById('serial-label').textContent = isIos
    ? 'UDID iOS (nếu nhiều máy)'
    : 'Serial ADB (nếu nhiều máy)';
  document.getElementById('wda-url-wrap').classList.toggle('hidden', !isIos);
  document.getElementById('ios-hint').classList.toggle('hidden', !isIos);
  document.getElementById('avd-wrap').classList.toggle('hidden', isIos);
  document.getElementById('activity-wrap').classList.toggle('hidden', isIos);
  document.getElementById('apk-file').setAttribute('accept', isIos ? '.ipa' : '.apk');
  document.getElementById('app-path-label').textContent = isIos
    ? 'Đường dẫn file .ipa / .app (để trống nếu dùng app đã cài sẵn)'
    : 'Đường dẫn file .apk (để trống nếu dùng app đã cài sẵn)';
  document.getElementById('btn-clear-app').textContent = isIos ? 'Xoá file app' : 'Xoá APK';
  document.getElementById('apk_path').placeholder = isIos
    ? 'path/to/MyApp.ipa hoặc MyApp.app'
    : 'path/to/app.apk';
  document.getElementById('pkg-label').textContent = isIos ? 'Bundle ID' : 'Package name';
  document.getElementById('pkg-filter').placeholder = isIos
    ? 'Gõ để lọc nhanh Bundle ID...'
    : 'Gõ để lọc nhanh package (vd: shopee, bank, vn...)';
  if (!document.getElementById('apk_path').value.trim()) {{
    document.getElementById('apk-drop').innerHTML = dropzonePlaceholderHtml(isIos);
  }}
  updateCliPreview();
}}

function setFigmaCrop(top, bottom) {{
  document.getElementById('crop_top').value = top;
  document.getElementById('crop_bottom').value = bottom;
  updateCliPreview();
}}

function renderDevices(devices) {{
  const wrap = document.getElementById('device-list');
  if (!devices.length) {{
    if (UI_PLATFORM === 'ios') {{
      wrap.innerHTML = '<div style="color:var(--muted);font-size:13px;">Chưa phát hiện iPhone hoặc iOS Simulator (Booted) nào. Mở Simulator hoặc cắm iPhone và bật WebDriverAgent rồi bấm Quét lại.</div>';
    }} else if (UI_PLATFORM === 'android') {{
      wrap.innerHTML = '<div style="color:var(--muted);font-size:13px;">Chưa phát hiện thiết bị ADB nào. Cắm điện thoại Android USB (bật USB Debugging) rồi bấm Quét lại.</div>';
    }} else {{
      wrap.innerHTML = '<div style="color:var(--muted);font-size:13px;">Chưa phát hiện thiết bị Android (ADB) hoặc iOS (Simulator / WDA) nào.</div>';
    }}
    return;
  }}
  const currentSerial = document.getElementById('serial').value;
  wrap.innerHTML = devices.map((d, idx) => {{
    const active = currentSerial ? currentSerial === d.serial : idx === 0;
    const plat = d.platform === 'ios' ? 'ios' : 'android';
    const badge = plat === 'ios'
      ? (d.is_simulator ? 'iOS Simulator' : 'iPhone USB')
      : (d.is_emulator ? 'Android Emulator' : 'Android');
    const osLabel = plat === 'ios' ? 'iOS' : 'Android';
    const label = d.model ? `${{d.manufacturer}} ${{d.model}}` : badge;
    const size = d.screen_size ? `${{d.screen_size[0]}}×${{d.screen_size[1]}} @${{d.density_dpi || '?'}}dpi` : '';
    return `<div class="device-card ${{active ? 'selected' : ''}}" onclick="selectDevice('${{d.serial}}', '${{plat}}')">
      <input type="radio" name="dev_pick" ${{active ? 'checked' : ''}}>
      <div>
        <strong>${{label}}</strong> <span class="chk-tag" style="margin-left:4px;">${{badge}}</span>
        <span style="color:var(--muted)">(${{d.serial}} · ${{d.state}})</span>
        <div style="font-size:12px;color:var(--muted)">${{osLabel}} ${{d.android_version || '?'}} · ${{d.abi || '?'}} ${{size ? '· ' + size : ''}}</div>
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
  }} catch (e) {{
    alert('Lỗi quét thiết bị: ' + e.message);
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
    statusEl.textContent = `Đã lấy app đang mở: ${{data.package}} (${{data.serial}})`;
    updateCliPreview();
  }} catch (e) {{
    statusEl.textContent = '';
    alert('Không lấy được app đang mở: ' + e.message);
  }}
}}

async function loadInstalledPackages() {{
  const statusEl = document.getElementById('pkg-detect-status');
  const serial = document.getElementById('serial').value.trim();
  const platform = document.getElementById('platform').value;
  const wdaUrl = document.getElementById('wda_url').value.trim();
  const incSys = document.getElementById('include-sys-pkgs').checked;
  statusEl.textContent = 'Đang quét danh sách app...';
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
    statusEl.textContent = `Tìm thấy ${{INSTALLED_PACKAGES.length}} ứng dụng trên ${{data.serial}}.`;
  }} catch (e) {{
    statusEl.textContent = '';
    alert('Không quét được app đã cài: ' + e.message);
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
    badge.textContent = '(đã có trong biến môi trường)';
  }} else {{
    badge.textContent = '';
  }}
  updateCliPreview();
}}

function renderProfiles(profiles) {{
  const grid = document.getElementById('profile-grid');
  const defaults = new Set(['light', 'dark', 'large-font']);
  grid.innerHTML = Object.values(profiles).map(p => `
    <label class="chk-chip" title="${{p.description}}">
      <input type="checkbox" class="prof-chk" value="${{p.name}}" ${{defaults.has(p.name) ? 'checked' : ''}} onchange="updateCliPreview()">
      <span><strong>${{p.name}}</strong></span>
    </label>`).join('');
}}

let EDITING_CHK_SOURCE = '';

function renderChecklists(checklists, preserveSelected = false) {{
  const grid = document.getElementById('checklist-grid');
  const prev = new Set();
  if (preserveSelected) {{
    document.querySelectorAll('.chk-chk:checked').forEach(el => prev.add(el.dataset.filename));
  }}
  grid.innerHTML = checklists.map(c => {{
    const checked = preserveSelected ? prev.has(c.filename) : (c.name === 'default');
    const tag = c.source === 'custom'
      ? '<span class="chk-tag">tuỳ chỉnh</span>'
      : (c.source === 'overridden' ? '<span class="chk-tag overridden">đã sửa</span>' : '');
    const rmBtn = c.source === 'custom'
      ? `<button type="button" class="chk-act del" onclick="deleteChecklist('${{c.filename}}', false)">xoá</button>`
      : (c.source === 'overridden'
        ? `<button type="button" class="chk-act del" onclick="deleteChecklist('${{c.filename}}', true)">khôi phục</button>`
        : '');
    return `<span class="chk-chip">
      <input type="checkbox" class="chk-chk" data-filename="${{c.filename}}" value="${{c.path}}" ${{checked ? 'checked' : ''}} onchange="updateCliPreview()">
      <span>${{c.filename}}</span>${{tag}}
      <button type="button" class="chk-act" onclick="openChecklistEditor('${{c.filename}}')">sửa</button>
      ${{rmBtn}}
    </span>`;
  }}).join('');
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
    bodyEl.value = '# Checklist kiểm tra giao diện\\n\\n- Kiểm tra tràn chữ, cắt chữ (...), đè chữ.\\n- Kiểm tra nút bấm rõ ràng, không bị thanh điều hướng che.\\n';
    hintEl.textContent = 'File mới sẽ được lưu vào thư mục custom_checklists/ (an toàn cả trên bản Windows .exe).';
    delBtn.classList.add('hidden');
    document.getElementById('chk-modal').classList.remove('hidden');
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
      hintEl.textContent = 'Đây là checklist mặc định. Khi lưu, bản tuỳ chỉnh sẽ được ghi riêng vào custom_checklists/ (có thể khôi phục gốc bất cứ lúc nào).';
      delBtn.classList.add('hidden');
    }} else if (data.source === 'overridden') {{
      hintEl.textContent = 'Bạn đang sửa bản ghi đè của checklist mặc định trong custom_checklists/.';
      delBtn.textContent = 'Khôi phục bản gốc';
      delBtn.classList.remove('hidden');
    }} else {{
      hintEl.textContent = 'Checklist tuỳ chỉnh lưu trong custom_checklists/.';
      delBtn.textContent = 'Xoá checklist';
      delBtn.classList.remove('hidden');
    }}
    document.getElementById('chk-modal').classList.remove('hidden');
  }} catch (e) {{
    alert('Không mở được checklist: ' + e.message);
  }}
}}

async function saveChecklistEditor() {{
  const filename = document.getElementById('chk-edit-name').value.trim();
  const content = document.getElementById('chk-edit-body').value;
  if (!filename) {{ alert('Vui lòng nhập tên file checklist.'); return; }}
  if (!content.trim()) {{ alert('Nội dung checklist không được để trống.'); return; }}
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
    updateCliPreview();
  }} catch (e) {{
    alert('Không lưu được checklist: ' + e.message);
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
    return true;
  }} catch (e) {{
    alert('Không xoá được checklist: ' + e.message);
    return false;
  }}
}}

function gatherPayload() {{
  const matrix = [...document.querySelectorAll('.prof-chk:checked')].map(el => el.value);
  const checklists = [...document.querySelectorAll('.chk-chk:checked')].map(el => el.value);
  return {{
    mode: CURRENT_MODE,
    platform: document.getElementById('platform').value,
    wda_url: document.getElementById('wda_url').value.trim(),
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

function updateCliPreview() {{
  const p = gatherPayload();
  const parts = ['python -m android_visual_qa', p.mode];
  if (p.mode === 'run' || p.mode === 'replay') {{
    if (p.platform === 'ios') {{
      parts.push('--platform', 'ios');
      if (p.wda_url) parts.push('--wda-url', p.wda_url);
      if (p.apk_path) parts.push('--app', `"${{p.apk_path}}"`);
      if (p.package) parts.push('--bundle-id', p.package);
    }} else {{
      if (p.apk_path) parts.push('--apk', `"${{p.apk_path}}"`);
      if (p.package) parts.push('--package', p.package);
      if (p.avd) parts.push('--avd', p.avd);
    }}
    if (p.serial) parts.push('--serial', p.serial);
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
  }}
  p.checklists.forEach(c => parts.push('--checklist', c));
  if (p.extra_checklist_rules) {{
    p.extra_checklist_rules.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean).forEach(r => parts.push('--extra-rule', `"${{r}}"`));
  }}
  if (p.fail_on && p.fail_on !== 'none') parts.push('--fail-on', p.fail_on);
  if (!p.detectors.enabled) parts.push('--no-static-checks');
  document.getElementById('cli-preview').textContent = parts.join(' ');
}}

function copyCli() {{
  navigator.clipboard.writeText(document.getElementById('cli-preview').textContent);
}}

async function loadPreset(name) {{
  try {{
    const data = await api('/api/preset?name=' + encodeURIComponent(name));
    if (data.package) document.getElementById('package').value = data.package;
    if (data.activity !== undefined) document.getElementById('activity').value = data.activity;
    if (data.strategy) document.getElementById('strategy').value = data.strategy;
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
    updateCliPreview();
  }} catch (e) {{
    alert('Lỗi nạp mẫu: ' + e.message);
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
    alert('Đã lưu: ' + res.path);
  }} catch (e) {{
    alert('Lỗi lưu cấu hình: ' + e.message);
  }}
}}

async function startRun() {{
  const payload = gatherPayload();
  try {{
    LOG_IDX = 0;
    document.getElementById('log-box').textContent = '';
    document.getElementById('btn-open-report').classList.add('hidden');
    document.getElementById('report-preview-card').classList.add('hidden');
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
    alert('Không thể chạy: ' + e.message);
  }}
}}

async function stopRun() {{
  try {{
    await api('/api/stop', {{ method: 'POST' }});
  }} catch (e) {{
    alert('Lỗi dừng: ' + e.message);
  }}
}}

function setJobUi(status) {{
  const badge = document.getElementById('job-status');
  badge.textContent = status.toUpperCase();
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
        document.getElementById('report-frame').src = job.report_url;
        document.getElementById('report-preview-card').classList.remove('hidden');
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
        <div>
          <strong>${{it.folder}}</strong> · ${{it.package || '-'}}
          <div style="color:var(--muted)">${{it.generated_at}} · ${{it.screens}} màn · ${{it.total_issues}} lỗi · ${{it.gate_passed ? 'PASS' : 'FAIL'}}</div>
        </div>
        <a class="btn btn-sm" href="${{it.report_url}}" target="_blank" style="text-decoration:none;">Mở</a>
      </div>`).join('');
  }} catch (e) {{}}
}}

// APK drag-and-drop upload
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
  drop.textContent = 'Đang tải lên ' + file.name + '...';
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
    drop.textContent = `Đã chọn: ${{data.filename}} (${{(data.size_bytes / 1048576).toFixed(1)}} MB)`;
    updateCliPreview();
  }} catch (e) {{
    drop.textContent = 'Lỗi upload: ' + e.message;
  }}
}}

document.querySelectorAll('input,select,textarea').forEach(el => el.addEventListener('input', updateCliPreview));

async function init() {{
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
                            "default_mission": DEFAULT_MISSION,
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
                except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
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
        "iOS Visual QA"
        if server.ui_platform == "ios"
        else ("Mobile Visual QA (Android & iOS)" if server.ui_platform == "all" else "Android Visual QA")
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
