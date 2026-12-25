"""CLI entrypoint for ui-visual-qa (run, replay, audit, compare, figma-compare, web-login, profiles, init-config, ui, doctor)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import urllib.parse
from pathlib import Path
from typing import Any

from .adb import AdbClient, AdbError
from .agent import ExplorationAgent
from .config import (
    BUILTIN_PROFILES,
    CHECKLISTS_DIR,
    DEFAULT_ACTIVITY,
    DEFAULT_CHECKLIST_PATH,
    DEFAULT_FORBIDDEN_LABELS,
    DEFAULT_MISSION,
    DEFAULT_PACKAGE,
    DEFAULT_WDA_URL,
    FAIL_ON_CHOICES,
    PLATFORM_CHOICES,
    PROVIDER_ENV_VARS,
    STRATEGY_CHOICES,
    SUPPORTED_PROVIDERS,
    TOOL_ROOT,
    WEB_BROWSER_CHOICES,
    EmulatorConfig,
    RunConfig,
    TestProfile,
    VlmConfig,
    default_mission_for_platform,
    detect_provider,
    load_config_file,
    parse_profile_spec,
    resolve_custom_checklists_dir,
)
from .detectors import DetectorConfig, parse_ignore_regions
from .emulator import EmulatorManager, check_kvm_status, find_emulator_binary
from .figma import FigmaError, resolve_figma_token
from .ios import IosClient, check_wda_status, list_ios_devices
from .reporter import write_reports
from .visual_qa import VisualQaAnalyzer, evaluate_quality_gate, resolve_figma_pairs
from .vlm import VlmError, create_vlm_client
from .web import WebClient, capture_web_storage_state, check_web_env, normalize_web_url


def configure_utf8_stdio() -> None:
    """Force UTF-8 stdout/stderr on Windows cp1252 consoles (handles None streams)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _add_vlm_args(parser: argparse.ArgumentParser, *, include_baseline: bool = True) -> None:
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="File cấu hình JSON (các cờ CLI tường minh sẽ ghi đè giá trị trong file).",
    )
    parser.add_argument(
        "--provider",
        choices=SUPPORTED_PROVIDERS,
        default=None,
        help="VLM provider (mặc định tự nhận theo biến môi trường).",
    )
    parser.add_argument("--model", default=None, help="Model cho vòng lặp điều hướng.")
    parser.add_argument("--qa-model", default=None, help="Model riêng cho chấm Visual QA.")
    parser.add_argument(
        "--checklist",
        action="append",
        type=Path,
        default=None,
        help="File Markdown checklist (có thể truyền nhiều lần để gộp checklist).",
    )
    parser.add_argument(
        "--extra-rule",
        action="append",
        default=None,
        help="Thêm nhanh 1 quy tắc kiểm tra UI bổ sung (lặp lại nhiều lần nếu muốn).",
    )
    if include_baseline:
        parser.add_argument(
            "--baseline-dir",
            type=Path,
            default=None,
            help="Thư mục ảnh baseline để so sánh hồi quy (visual diff).",
        )
    parser.add_argument(
        "--fail-on",
        choices=FAIL_ON_CHOICES,
        default=None,
        help="Ngưỡng thoát mã lỗi 3 (quality gate cho CI): none|critical|high|medium|low.",
    )
    parser.add_argument(
        "--no-static-checks",
        action="store_true",
        help="Tắt bộ dò lỗi tất định static/pixel (touch target, clip, overlap, sọc overflow Flutter).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Thư mục xuất ảnh và báo cáo HTML/Markdown/JUnit.",
    )


def _add_device_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--platform",
        choices=PLATFORM_CHOICES,
        default=None,
        help="Nền tảng mục tiêu: android (mặc định), ios (WebDriverAgent), hoặc web (Playwright).",
    )
    parser.add_argument(
        "--url",
        dest="web_url",
        default=None,
        help="URL trang web cần kiểm tra (dùng cho --platform web; tự bật web nếu truyền --url).",
    )
    parser.add_argument(
        "--browser",
        dest="web_browser",
        choices=WEB_BROWSER_CHOICES,
        default=None,
        help="Trình duyệt cho Playwright (mặc định auto: ưu tiên Chrome/Edge có sẵn trên máy).",
    )
    parser.add_argument(
        "--show-browser",
        action="store_true",
        help="Hiển thị cửa sổ trình duyệt khi test Web (mặc định chạy ẩn headless).",
    )
    parser.add_argument(
        "--storage-state",
        dest="web_storage_state",
        type=Path,
        default=None,
        help="File storage_state.json của Playwright chứa cookie/session đăng nhập.",
    )
    parser.add_argument(
        "--full-page",
        dest="web_full_page",
        action="store_true",
        help="Chụp ảnh toàn trang (full page) khi test Web.",
    )
    parser.add_argument(
        "--web-trace",
        dest="web_trace",
        action="store_true",
        help="Ghi Playwright trace (trace.zip) để debug từng bước trên Trace Viewer.",
    )
    parser.add_argument(
        "--mask-selector",
        dest="mask_selectors",
        action="append",
        default=None,
        help="CSS selector vùng động cần che khi chụp ảnh Web (lặp lại nhiều lần nếu muốn).",
    )
    parser.add_argument(
        "--ignore-region",
        dest="ignore_regions",
        action="append",
        default=None,
        help="Vùng bỏ qua khi so sánh diff (dạng ymin,xmin,ymax,xmax trên thang 0..1000, vd 0,0,60,1000).",
    )
    parser.add_argument(
        "--ignore-file",
        dest="ignore_file",
        type=Path,
        default=None,
        help="File JSON danh sách lỗi đã biết cần bỏ qua (mặc định .vqa-ignore.json nếu tồn tại).",
    )
    parser.add_argument(
        "--expect-text",
        dest="expect_texts",
        action="append",
        default=None,
        help="Chuỗi bắt buộc phải xuất hiện ít nhất 1 lần trong phiên test (smoke assertion).",
    )
    parser.add_argument(
        "--forbid-text",
        dest="forbid_texts",
        action="append",
        default=None,
        help="Chuỗi cấm xuất hiện trên bất kỳ màn hình nào (vd: 500 Internal Error, undefined).",
    )
    parser.add_argument(
        "--wda-url",
        default=None,
        help=f"URL WebDriverAgent cho iOS (mặc định {DEFAULT_WDA_URL}).",
    )
    parser.add_argument(
        "--apk",
        "--app",
        dest="apk",
        type=Path,
        default=None,
        help="Đường dẫn file .apk (Android) hoặc .ipa/.app (iOS) cần cài.",
    )
    parser.add_argument(
        "--package",
        "--bundle-id",
        dest="package",
        default=None,
        help="Android package name hoặc iOS Bundle ID.",
    )
    parser.add_argument("--activity", default=None, help="Launcher activity (Android).")
    parser.add_argument("--serial", default=None, help="Serial ADB (Android) hoặc UDID (iOS).")
    parser.add_argument("--avd", default=None, help="Tên AVD để tự bật headless emulator.")
    parser.add_argument("--no-headless", action="store_true", help="Hiển thị cửa sổ emulator.")
    parser.add_argument("--no-accel", action="store_true", help="Chạy emulator không dùng KVM.")
    parser.add_argument("--test-dark-mode", action="store_true", help="Chụp thêm bước Dark mode.")
    parser.add_argument(
        "--matrix",
        default=None,
        help="Danh sách profile cách nhau bằng dấu phẩy (vd: light,dark,large-font hoặc web-desktop,web-mobile).",
    )
    parser.add_argument("--wm-size", default=None, help="Giả lập kích thước màn hình (vd: 720x1280 hoặc 1440x900).")
    parser.add_argument("--density", type=int, default=None, help="Giả lập DPI màn hình (vd: 320).")
    parser.add_argument("--font-scale", type=float, default=None, help="Giả lập cỡ chữ (vd: 1.35).")
    parser.add_argument("--step-delay", type=float, default=None, help="Thời gian chờ giữa thao tác (giây).")
    parser.add_argument("--keep-awake", action="store_true", help="Giữ màn hình luôn sáng khi cắm USB.")
    parser.add_argument("--disable-animations", action="store_true", help="Tắt animation Android cho ảnh ổn định.")
    parser.add_argument("--record-video", action="store_true", help="Quay video MP4 phiên test (session.mp4).")
    parser.add_argument("--clear-data", action="store_true", help="Xoá dữ liệu app trước khi chạy.")
    parser.add_argument("--no-grant-permissions", action="store_true", help="Không truyền cờ -g khi cài APK.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ui-visual-qa",
        description="Hệ thống AI tự điều khiển Android/iOS/Web và soi lỗi giao diện (Visual QA).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # run
    p_run = sub.add_parser("run", help="Cài app / mở URL -> AI tự khám phá (hoặc matrix) -> Chấm Visual QA -> Báo cáo.")
    _add_device_args(p_run)
    _add_vlm_args(p_run)
    p_run.add_argument("--max-steps", type=int, default=None, help="Số bước tối đa AI khám phá.")
    p_run.add_argument("--mission", default=None, help="Nhiệm vụ khám phá cho AI.")
    p_run.add_argument("--strategy", choices=STRATEGY_CHOICES, default=None, help="Chiến lược khám phá.")
    p_run.add_argument("--scenario", action="append", default=None, help="Kịch bản kiểm tra (dùng với --strategy guided).")
    p_run.add_argument("--forbid-label", action="append", default=None, help="Từ khoá nhãn cấm bấm (guardrail).")
    p_run.add_argument("--deep-link", action="append", default=None, help="URI deep link hoặc path cần mở và chụp trước khi khám phá.")

    # replay
    p_replay = sub.add_parser("replay", help="Chạy lại recorded_flow.json (0 token điều hướng) -> Chấm Visual QA.")
    p_replay.add_argument("--flow", type=Path, required=True, help="File recorded_flow.json.")
    _add_device_args(p_replay)
    _add_vlm_args(p_replay)

    # audit
    p_audit = sub.add_parser("audit", help="Chấm Visual QA trực tiếp trên thư mục ảnh PNG có sẵn.")
    p_audit.add_argument("--screenshots-dir", type=Path, required=True, help="Thư mục chứa ảnh .png.")
    p_audit.add_argument("--package", default=None, help="Tên app hiển thị trên báo cáo.")
    p_audit.add_argument("--font-scale", type=float, default=None, help="Ghi chú font_scale nếu có.")
    p_audit.add_argument("--no-vlm", action="store_true", help="Chỉ chạy bộ dò static/pixel/diff, không gọi VLM.")
    p_audit.add_argument("--ignore-file", dest="ignore_file", type=Path, default=None, help="File JSON danh sách lỗi bỏ qua.")
    p_audit.add_argument("--ignore-region", dest="ignore_regions", action="append", default=None, help="Vùng bỏ qua khi diff.")
    _add_vlm_args(p_audit)

    # compare
    p_cmp = sub.add_parser("compare", help="So sánh hồi quy giao diện giữa 2 thư mục ảnh baseline và current.")
    p_cmp.add_argument("--baseline-dir", type=Path, required=True, dest="cmp_baseline_dir", help="Thư mục ảnh gốc.")
    p_cmp.add_argument("--current-dir", type=Path, required=True, help="Thư mục ảnh mới.")
    p_cmp.add_argument("--package", default=None, help="Tên app hiển thị trên báo cáo.")
    p_cmp.add_argument("--threshold", type=float, default=None, help="Ngưỡng khác biệt pixel (vd: 0.02 = 2%%).")
    p_cmp.add_argument("--no-vlm", action="store_true", help="Chỉ chạy pixel diff + bộ dò lỗi, không gọi VLM.")
    p_cmp.add_argument("--ignore-file", dest="ignore_file", type=Path, default=None, help="File JSON danh sách lỗi bỏ qua.")
    p_cmp.add_argument("--ignore-region", dest="ignore_regions", action="append", default=None, help="Vùng bỏ qua khi diff.")
    _add_vlm_args(p_cmp, include_baseline=False)

    # figma-compare
    p_fig = sub.add_parser(
        "figma-compare",
        help="Đối chiếu ngữ nghĩa thiết kế giữa App/Web thực tế và Figma (PNG folder hoặc Figma API + Design Tokens).",
    )
    p_fig.add_argument("--app-dir", type=Path, required=True, help="Thư mục ảnh chụp app (.png) hoặc 1 file ảnh .png.")
    p_fig.add_argument("--figma-dir", type=Path, default=None, help="Thư mục ảnh export từ Figma.")
    p_fig.add_argument("--figma-url", action="append", default=None, help="Link frame Figma có node-id (dùng với FIGMA_TOKEN).")
    p_fig.add_argument("--figma-map", type=Path, default=None, help="File JSON ánh xạ ảnh app -> Figma URL/PNG.")
    p_fig.add_argument("--crop-top", type=float, default=0.045, help="Tỷ lệ cắt status bar phía trên (mặc định 0.045).")
    p_fig.add_argument("--crop-bottom", type=float, default=0.035, help="Tỷ lệ cắt thanh điều hướng phía dưới (mặc định 0.035).")
    p_fig.add_argument("--package", default=None, help="Tên app hiển thị trên báo cáo.")
    p_fig.add_argument("--no-vlm", action="store_true", help="Chỉ tạo ảnh Side-by-Side & dò pixel, không gọi VLM.")
    _add_vlm_args(p_fig, include_baseline=False)

    # web-login
    p_wlogin = sub.add_parser(
        "web-login",
        help="Mở trình duyệt có cửa sổ để đăng nhập thủ công (OTP/SSO/Captcha) và lưu storage_state.json.",
    )
    p_wlogin.add_argument("--url", required=True, help="URL trang đăng nhập.")
    p_wlogin.add_argument("--output", type=Path, default=Path("storage_state.json"), help="File JSON lưu phiên đăng nhập.")
    p_wlogin.add_argument("--browser", choices=WEB_BROWSER_CHOICES, default="auto", help="Trình duyệt mở đăng nhập.")

    # profiles
    sub.add_parser("profiles", help="Liệt kê các matrix profile và checklist có sẵn.")

    # init-config
    p_init = sub.add_parser("init-config", help="Tạo nhanh file cấu hình JSON mẫu.")
    p_init.add_argument("--output", type=Path, default=Path("qa_config.json"), help="Đường dẫn file JSON cần tạo.")
    p_init.add_argument(
        "--preset",
        choices=("standard", "full_matrix"),
        default="standard",
        help="Mẫu cấu hình đa ứng dụng (standard hoặc full_matrix).",
    )

    # ui
    p_ui = sub.add_parser("ui", help="Mở bảng điều khiển cấu hình trực quan trên trình duyệt (127.0.0.1).")
    p_ui.add_argument("--host", default="127.0.0.1", help="Địa chỉ bind (mặc định 127.0.0.1).")
    p_ui.add_argument("--port", type=int, default=8765, help="Cổng HTTP (mặc định 8765).")
    p_ui.add_argument("--no-browser", action="store_true", help="Không tự mở trình duyệt.")
    p_ui.add_argument(
        "--platform",
        choices=("auto", "android", "ios", "web", "all"),
        default="auto",
        help="Chế độ giao diện: auto (Windows/Linux=android+web, macOS=ios+web), android, ios, web, hoặc all.",
    )
    p_ui.add_argument("--output-root", type=Path, default=None, help="Thư mục gốc lưu kết quả chạy & upload APK.")

    # doctor
    sub.add_parser("doctor", help="Kiểm tra Python, Pillow, ADB, thiết bị cắm USB, Emulator, KVM và API keys.")

    return parser


def _parse_matrix(raw: str | list[str] | None) -> list[TestProfile]:
    if not raw:
        return []
    tokens: list[str] = []
    if isinstance(raw, list):
        tokens = [str(x).strip() for x in raw if str(x).strip()]
    else:
        # Split on comma only at top level (inline specs use key=val commas after `:`).
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        buf = ""
        for p in parts:
            if ":" in p or "=" not in p:
                if buf:
                    tokens.append(buf)
                buf = p
            else:
                buf = f"{buf},{p}" if buf else p
        if buf:
            tokens.append(buf)
    return [parse_profile_spec(t) for t in tokens]


def _build_config_from_args(args: argparse.Namespace) -> RunConfig:
    file_cfg: dict[str, Any] = load_config_file(args.config) if getattr(args, "config", None) else {}

    def pick(attr: str, key: str, default: Any) -> Any:
        val = getattr(args, attr, None)
        if val is not None:
            return val
        return file_cfg.get(key, default)

    raw_checklists = getattr(args, "checklist", None)
    if raw_checklists:
        checklist_paths = [Path(p) for p in raw_checklists]
    elif file_cfg.get("checklists"):
        checklist_paths = [Path(p) for p in file_cfg["checklists"]]
    elif file_cfg.get("checklist"):
        checklist_paths = [Path(file_cfg["checklist"])]
    else:
        checklist_paths = [DEFAULT_CHECKLIST_PATH]

    raw_matrix = getattr(args, "matrix", None)
    matrix_profiles = _parse_matrix(raw_matrix if raw_matrix is not None else file_cfg.get("matrix"))

    det_file = file_cfg.get("detectors") or {}
    raw_ignore_regions = getattr(args, "ignore_regions", None) or det_file.get("ignore_regions") or []
    detectors = DetectorConfig(
        enabled=not getattr(args, "no_static_checks", False) and bool(det_file.get("enabled", True)),
        check_touch_targets=bool(det_file.get("check_touch_targets", True)),
        min_touch_dp=float(det_file.get("min_touch_dp", 44.0)),
        check_clipping=bool(det_file.get("check_clipping", True)),
        check_overlaps=bool(det_file.get("check_overlaps", True)),
        overlap_ratio_threshold=float(det_file.get("overlap_ratio_threshold", 0.35)),
        check_missing_labels=bool(det_file.get("check_missing_labels", True)),
        check_suspicious_text=bool(det_file.get("check_suspicious_text", True)),
        check_blank_screen=bool(det_file.get("check_blank_screen", True)),
        check_flutter_overflow_stripes=bool(det_file.get("check_flutter_overflow_stripes", True)),
        check_contrast=bool(det_file.get("check_contrast", True)),
        min_contrast_ratio=float(det_file.get("min_contrast_ratio", 3.0)),
        ignore_regions=parse_ignore_regions(raw_ignore_regions),
        baseline_diff_threshold=float(
            getattr(args, "threshold", None)
            if getattr(args, "threshold", None) is not None
            else det_file.get("baseline_diff_threshold", 0.02)
        ),
    )

    vlm_cfg = VlmConfig(
        provider=str(pick("provider", "provider", "") or ""),
        model=str(pick("model", "model", "") or ""),
        qa_model=str(pick("qa_model", "qa_model", "") or ""),
    )
    emu_cfg = EmulatorConfig(
        avd_name=getattr(args, "avd", None) or file_cfg.get("avd"),
        headless=not getattr(args, "no_headless", False),
        no_accel=getattr(args, "no_accel", False),
    )

    forbid_cli = getattr(args, "forbid_label", None)
    if forbid_cli:
        forbidden = list(forbid_cli)
    elif isinstance(file_cfg.get("forbidden_labels"), list):
        forbidden = [str(x) for x in file_cfg["forbidden_labels"]]
    else:
        forbidden = list(DEFAULT_FORBIDDEN_LABELS)

    extra_rules_cli = getattr(args, "extra_rule", None)
    if extra_rules_cli:
        extra_rules = "\n".join(f"- {str(r).strip()}" for r in extra_rules_cli if str(r).strip())
    else:
        extra_rules = str(file_cfg.get("extra_checklist_rules") or "").strip()

    baseline_val = getattr(args, "cmp_baseline_dir", None) or pick("baseline_dir", "baseline_dir", None)
    apk_val = pick("apk", "apk_path", None)
    raw_web_url = str(pick("web_url", "web_url", "") or "").strip()
    explicit_platform = getattr(args, "platform", None) or file_cfg.get("platform")
    platform = str(explicit_platform or ("web" if raw_web_url else "android")).strip().lower()
    norm_web_url = normalize_web_url(raw_web_url) if (platform == "web" and raw_web_url) else raw_web_url
    pkg_val = str(pick("package", "package", DEFAULT_PACKAGE))
    if platform == "web" and norm_web_url and (not pkg_val or pkg_val == DEFAULT_PACKAGE):
        pkg_val = urllib.parse.urlparse(norm_web_url).netloc or norm_web_url
    web_storage = pick("web_storage_state", "web_storage_state", None)
    ignore_file_val = pick("ignore_file", "ignore_file", None)
    mask_selectors_val = [
        str(s).strip()
        for s in (getattr(args, "mask_selectors", None) or file_cfg.get("mask_selectors") or [])
        if str(s).strip()
    ]
    expect_texts_val = [
        str(s).strip()
        for s in (getattr(args, "expect_texts", None) or file_cfg.get("expect_texts") or [])
        if str(s).strip()
    ]
    forbid_texts_val = [
        str(s).strip()
        for s in (getattr(args, "forbid_texts", None) or file_cfg.get("forbid_texts") or [])
        if str(s).strip()
    ]

    return RunConfig(
        apk_path=Path(apk_val) if apk_val else None,
        package=pkg_val,
        activity=str(pick("activity", "activity", DEFAULT_ACTIVITY)),
        serial=pick("serial", "serial", None),
        platform=platform,
        wda_url=str(pick("wda_url", "wda_url", "") or "").strip(),
        web_url=norm_web_url,
        web_browser=str(pick("web_browser", "web_browser", "auto") or "auto").strip().lower(),
        web_headless=not bool(getattr(args, "show_browser", False)) and bool(file_cfg.get("web_headless", True)),
        web_storage_state=Path(web_storage) if web_storage else None,
        web_full_page=bool(getattr(args, "web_full_page", False) or file_cfg.get("web_full_page", False)),
        web_trace=bool(getattr(args, "web_trace", False) or file_cfg.get("web_trace", False)),
        mask_selectors=mask_selectors_val,
        ignore_file=Path(ignore_file_val) if ignore_file_val else None,
        expect_texts=expect_texts_val,
        forbid_texts=forbid_texts_val,
        output_dir=Path(pick("output", "output_dir", "output/latest")),
        max_steps=int(pick("max_steps", "max_steps", 15)),
        step_delay_sec=float(pick("step_delay", "step_delay_sec", 1.2)),
        mission=str(pick("mission", "mission", default_mission_for_platform(platform))),
        checklist_path=checklist_paths[0],
        checklist_paths=checklist_paths,
        extra_checklist_rules=extra_rules,
        test_dark_mode=bool(getattr(args, "test_dark_mode", False) or file_cfg.get("test_dark_mode", False)),
        wm_size=pick("wm_size", "wm_size", None),
        density=pick("density", "density", None),
        font_scale=pick("font_scale", "font_scale", None),
        grant_permissions=not getattr(args, "no_grant_permissions", False),
        strategy=str(pick("strategy", "strategy", "breadth")),
        scenarios=list(getattr(args, "scenario", None) or file_cfg.get("scenarios") or []),
        forbidden_labels=forbidden,
        deep_links=list(getattr(args, "deep_link", None) or file_cfg.get("deep_links") or []),
        matrix_profiles=matrix_profiles,
        baseline_dir=Path(baseline_val) if baseline_val else None,
        fail_on=str(pick("fail_on", "fail_on", "none")),
        keep_awake=bool(getattr(args, "keep_awake", False) or file_cfg.get("keep_awake", False)),
        disable_animations=bool(
            getattr(args, "disable_animations", False) or file_cfg.get("disable_animations", False)
        ),
        record_video=bool(getattr(args, "record_video", False) or file_cfg.get("record_video", False)),
        collect_perf=bool(file_cfg.get("collect_perf", True)),
        clear_data_before_run=bool(
            getattr(args, "clear_data", False) or file_cfg.get("clear_data_before_run", False)
        ),
        detectors=detectors,
        vlm=vlm_cfg,
        emulator=emu_cfg,
    )


def _cmd_doctor() -> int:
    print("=== UI Visual QA — Kiểm tra môi trường ===")
    print(f"[OK] Python: {sys.version.split()[0]}")
    try:
        import PIL  # type: ignore[import-not-found]

        print(f"[OK] Pillow: {getattr(PIL, '__version__', 'installed')}")
    except ImportError:
        py_cmd = "python" if sys.platform == "win32" else "python3"
        print(f"[MISS] Pillow chưa cài. Chạy: {py_cmd} -m pip install -r requirements.txt")

    adb_path = shutil.which("adb")
    if adb_path:
        print(f"[OK] adb: {adb_path}")
        try:
            devices = AdbClient(adb_path=adb_path).list_devices()
            if devices:
                for serial, state in devices:
                    extra = ""
                    if state == "device":
                        try:
                            info = AdbClient(serial=serial, adb_path=adb_path).get_device_info()
                            if info.model or info.android_version:
                                extra = f" — {info.manufacturer} {info.model}, Android {info.android_version}, {info.abi}, {info.screen_size[0]}x{info.screen_size[1]} @{info.density_dpi}dpi"
                        except Exception:
                            pass
                    print(f"[OK] Thiết bị ADB: {serial} ({state}){extra}")
            else:
                print("[INFO] Chưa có thiết bị/emulator nào kết nối qua ADB.")
        except AdbError as exc:
            print(f"[WARN] Không gọi được adb devices: {exc}")
    else:
        print("[MISS] Không tìm thấy `adb` trong PATH (cần Android platform-tools).")

    emu_bin = find_emulator_binary()
    if emu_bin:
        print(f"[OK] emulator: {emu_bin}")
    else:
        print("[INFO] Không tìm thấy `emulator` (chỉ cần nếu muốn tự bật AVD trên máy này).")

    kvm_ok, kvm_msg = check_kvm_status()
    print(f"[{'OK' if kvm_ok else 'WARN'}] KVM: {kvm_msg}")

    print("--- Cấu hình Vision LLM (không in giá trị key) ---")
    for provider in ("gemini", "claude", "openai"):
        env_names = PROVIDER_ENV_VARS[provider]
        present = [v for v in env_names if os.environ.get(v, "").strip()]
        status = f"đã đặt ({', '.join(present)})" if present else f"chưa đặt ({' / '.join(env_names)})"
        print(f"  - {provider}: {status}")
    try:
        print(f"[INFO] Provider tự nhận hiện tại: {detect_provider()}")
    except ValueError as exc:
        print(f"[WARN] {exc}")
    if os.environ.get("OPENAI_BASE_URL", "").strip():
        print(f"[INFO] OPENAI_BASE_URL: {os.environ['OPENAI_BASE_URL'].strip()}")
    figma_ok = bool(resolve_figma_token())
    print(f"[INFO] Figma API (FIGMA_TOKEN): {'đã đặt' if figma_ok else 'chưa đặt (tùy chọn cho figma-compare từ link)'}")

    print("--- Hỗ trợ iOS (macOS / WebDriverAgent) ---")
    xcrun_path = shutil.which("xcrun")
    print(f"[{'OK' if xcrun_path else 'INFO'}] xcrun (Xcode): {xcrun_path or 'chưa có (cần macOS + Xcode cho Simulator/cài IPA)'}")
    wda_ok, _ = check_wda_status()
    print(f"[{'OK' if wda_ok else 'INFO'}] WebDriverAgent ({DEFAULT_WDA_URL}): {'đang chạy' if wda_ok else 'chưa chạy (bật WDA khi test iOS)'}")
    ios_devs = list_ios_devices()
    if ios_devs:
        for d in ios_devs:
            kind = "Simulator" if d.get("is_simulator") else "iPhone"
            print(f"[OK] Thiết bị iOS ({kind}): {d['model']} ({d['serial']}) — iOS {d.get('android_version') or '?'}")
    else:
        print("[INFO] Chưa phát hiện iOS Simulator (Booted) hoặc iPhone kết nối qua WDA.")

    print("--- Hỗ trợ Web (Playwright / Trình duyệt) ---")
    web_env = check_web_env()
    pw_ok = bool(web_env.get("playwright_installed"))
    install_hint = str(web_env.get("install_hint") or "python -m pip install playwright")
    print(
        f"[{'OK' if pw_ok else 'INFO'}] Playwright: "
        f"{'đã cài' if pw_ok else f'chưa cài ({install_hint})'}"
    )
    browsers = web_env.get("browsers") or []
    if browsers:
        for b in browsers:
            print(f"[OK] Trình duyệt hệ thống: {b['name']} ({b['path']})")
    else:
        print("[INFO] Chưa thấy Chrome/Edge/Chromium hệ thống (có thể cài: python -m playwright install chromium).")
    return 0


def _cmd_profiles() -> int:
    print("=== Built-in Matrix Profiles ===")
    for name, p in BUILTIN_PROFILES.items():
        flags = []
        if p.dark_mode:
            flags.append("dark")
        if p.font_scale and p.font_scale != 1.0:
            flags.append(f"font={p.font_scale}")
        if p.wm_size:
            flags.append(f"size={p.wm_size}")
        if p.density:
            flags.append(f"dpi={p.density}")
        if p.orientation != "portrait":
            flags.append(f"orient={p.orientation}")
        if p.offline:
            flags.append("offline")
        spec = ", ".join(flags) if flags else "default"
        print(f"  - {name:16s} [{spec}] — {p.description}")
    print("\nCú pháp profile tuỳ chỉnh: ten:dark=1,font=1.3,size=720x1280,dpi=320,orient=landscape,offline=1")
    print("\n=== Checklists có sẵn ===")
    custom_dir = resolve_custom_checklists_dir()
    custom_names: set[str] = set()
    if custom_dir.exists():
        custom_names = {p.name for p in custom_dir.glob("*.md")}
    if CHECKLISTS_DIR.exists():
        for p in sorted(CHECKLISTS_DIR.glob("*.md")):
            note = " (đã sửa bản mặc định)" if p.name in custom_names else ""
            print(f"  - checklists/{p.name}{note}")
    if custom_dir.exists():
        builtin_names = {p.name for p in CHECKLISTS_DIR.glob("*.md")} if CHECKLISTS_DIR.exists() else set()
        for p in sorted(custom_dir.glob("*.md")):
            if p.name not in builtin_names:
                print(f"  - custom_checklists/{p.name} (tuỳ chỉnh)")
    print("\n=== Chiến lược điều hướng (--strategy) ===")
    for s in STRATEGY_CHOICES:
        print(f"  - {s}")
    return 0


def _cmd_init_config(output: Path, preset: str) -> int:
    src = TOOL_ROOT / "configs" / ("full_matrix.json" if preset == "full_matrix" else "standard.json")
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if src.exists():
        data = json.loads(src.read_text(encoding="utf-8"))
        output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        output.write_text(json.dumps(RunConfig().to_safe_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Đã tạo file cấu hình mẫu tại: {output}")
    return 0


def _print_summary(
    written: dict[str, Path],
    audits_count: int,
    logcat_count: int,
    gate_passed: bool,
    gate_message: str,
) -> None:
    print(f"\nHoàn tất! Đã chấm {audits_count} màn hình ({logcat_count} cảnh báo logcat).")
    print(f"Quality Gate: {'PASS' if gate_passed else 'FAIL'} — {gate_message}")
    for key, path in written.items():
        print(f"  - {key}: {path}")


def _run_with_optional_emulator(config: RunConfig, mode: str, flow_path: Path | None = None) -> int:
    vlm = create_vlm_client(config.vlm)

    def execute(serial: str | None) -> int:
        if config.platform == "web":
            if not config.web_url:
                raise ValueError("Chế độ web cần truyền --url (ví dụ: --url https://example.com).")
            device_client: Any = WebClient(
                config.web_url,
                browser=config.web_browser,
                headless=config.web_headless,
                storage_state=config.web_storage_state,
                full_page=config.web_full_page,
                mask_selectors=config.mask_selectors,
                trace_enabled=bool(config.web_trace or config.record_video),
            )
        elif config.platform == "ios":
            device_client = IosClient(udid=serial, wda_url=config.wda_url)
        else:
            device_client = AdbClient(serial=serial)
        try:
            if config.apk_path and (not config.package or config.package == DEFAULT_PACKAGE):
                detected_pkg = device_client.detect_package_from_apk(config.apk_path)
                if detected_pkg:
                    config.package = detected_pkg

            agent = ExplorationAgent(device_client, vlm, config)
            if mode == "replay" and flow_path is not None:
                print(f"[1/2] Đang replay luồng từ {flow_path} (0 token điều hướng)...")
                exploration = agent.run_replay(flow_path)
            elif config.matrix_profiles:
                names = ", ".join(p.name for p in config.matrix_profiles)
                print(f"[1/2] AI khám phá {config.package} & replay matrix [{names}]...")
                exploration = agent.run_matrix()
            else:
                print(f"[1/2] AI đang khám phá {config.package} (tối đa {config.max_steps} bước, chiến lược={config.strategy})...")
                exploration = agent.run_explore()

            print(f"[2/2] Đang chấm Visual QA bằng {config.vlm.provider}/{config.vlm.qa_model} (+ static/pixel checks)...")
            default_dpi = 160 if config.platform == "web" else (480 if config.platform == "ios" else 420)
            density_dpi = exploration.device_info.density_dpi if exploration.device_info else default_dpi
            analyzer = VisualQaAnalyzer(vlm, config)
            audits = analyzer.audit_steps(exploration.steps, exploration.screen_size, density_dpi=density_dpi)
            exploration.total_input_tokens += analyzer.total_input_tokens
            exploration.total_output_tokens += analyzer.total_output_tokens

            gate_passed, gate_msg = evaluate_quality_gate(audits, exploration.logcat_findings, config.fail_on)
            written = write_reports(
                config.output_dir,
                config,
                exploration,
                audits,
                exploration.logcat_findings,
                gate_passed=gate_passed,
                gate_message=gate_msg,
            )
            _print_summary(written, len(audits), len(exploration.logcat_findings), gate_passed, gate_msg)
            return 0 if gate_passed else 3
        finally:
            if hasattr(device_client, "close"):
                device_client.close()

    if config.platform not in ("ios", "web") and config.emulator.avd_name:
        print(f"Đang khởi động Android Emulator AVD '{config.emulator.avd_name}'...")
        with EmulatorManager(config.emulator) as serial:
            return execute(serial)
    return execute(config.serial)


def _cmd_audit(config: RunConfig, screenshots_dir: Path, no_vlm: bool = False) -> int:
    if not screenshots_dir.exists() or not screenshots_dir.is_dir():
        print(f"Lỗi: không tìm thấy thư mục ảnh: {screenshots_dir}", file=sys.stderr)
        return 2
    vlm = None if no_vlm else create_vlm_client(config.vlm)
    analyzer = VisualQaAnalyzer(vlm, config)
    audits = analyzer.audit_directory(screenshots_dir)
    if not audits:
        print(f"Lỗi: không có file .png nào trong {screenshots_dir}", file=sys.stderr)
        return 2
    gate_passed, gate_msg = evaluate_quality_gate(audits, [], config.fail_on)
    written = write_reports(
        config.output_dir, config, None, audits, [], gate_passed=gate_passed, gate_message=gate_msg
    )
    _print_summary(written, len(audits), 0, gate_passed, gate_msg)
    return 0 if gate_passed else 3


def _cmd_compare(config: RunConfig, baseline_dir: Path, current_dir: Path, no_vlm: bool = False) -> int:
    if not baseline_dir.exists() or not current_dir.exists():
        print("Lỗi: không tìm thấy thư mục baseline hoặc current.", file=sys.stderr)
        return 2
    vlm = None if no_vlm else create_vlm_client(config.vlm)
    analyzer = VisualQaAnalyzer(vlm, config)
    audits = analyzer.compare_directories(baseline_dir, current_dir)
    if not audits:
        print(f"Lỗi: không có file .png nào trong {current_dir}", file=sys.stderr)
        return 2
    gate_passed, gate_msg = evaluate_quality_gate(audits, [], config.fail_on)
    written = write_reports(
        config.output_dir, config, None, audits, [], gate_passed=gate_passed, gate_message=gate_msg
    )
    _print_summary(written, len(audits), 0, gate_passed, gate_msg)
    return 0 if gate_passed else 3


def _cmd_figma_compare(
    config: RunConfig,
    *,
    app_dir: Path,
    figma_dir: Path | None,
    figma_urls: list[str] | None,
    figma_map: Path | None,
    crop_top: float,
    crop_bottom: float,
    no_vlm: bool,
    has_explicit_checklist: bool,
) -> int:
    if not has_explicit_checklist:
        figma_checklist = TOOL_ROOT / "checklists" / "figma_fidelity.md"
        if figma_checklist.exists():
            config.checklist_path = figma_checklist
            config.checklist_paths = [figma_checklist]
    pairs = resolve_figma_pairs(
        app_dir,
        figma_dir=figma_dir,
        figma_urls=figma_urls,
        figma_map=figma_map,
        cache_dir=Path(config.output_dir) / "figma_cache",
    )
    vlm = None if no_vlm else create_vlm_client(config.vlm)
    analyzer = VisualQaAnalyzer(vlm, config)
    audits = analyzer.compare_with_figma(pairs, crop_top=crop_top, crop_bottom=crop_bottom)
    gate_passed, gate_msg = evaluate_quality_gate(audits, [], config.fail_on)
    written = write_reports(
        config.output_dir, config, None, audits, [], gate_passed=gate_passed, gate_message=gate_msg
    )
    _print_summary(written, len(audits), 0, gate_passed, gate_msg)
    return 0 if gate_passed else 3


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "doctor":
            return _cmd_doctor()
        if args.command == "profiles":
            return _cmd_profiles()
        if args.command == "init-config":
            return _cmd_init_config(args.output, args.preset)
        if args.command == "web-login":
            capture_web_storage_state(
                args.url,
                args.output,
                browser=args.browser,
            )
            return 0
        if args.command == "ui":
            from .web_ui import serve_web_ui

            return serve_web_ui(
                host=args.host,
                port=args.port,
                open_browser=not args.no_browser,
                base_output_dir=args.output_root,
                ui_platform=None if args.platform == "auto" else args.platform,
            )

        config = _build_config_from_args(args)
        if args.command == "run":
            return _run_with_optional_emulator(config, mode="explore")
        if args.command == "replay":
            if not args.flow.exists():
                print(f"Lỗi: không tìm thấy file flow: {args.flow}", file=sys.stderr)
                return 2
            return _run_with_optional_emulator(config, mode="replay", flow_path=args.flow)
        if args.command == "audit":
            return _cmd_audit(config, args.screenshots_dir, no_vlm=args.no_vlm)
        if args.command == "compare":
            return _cmd_compare(
                config, args.cmp_baseline_dir, args.current_dir, no_vlm=args.no_vlm
            )
        if args.command == "figma-compare":
            return _cmd_figma_compare(
                config,
                app_dir=args.app_dir,
                figma_dir=args.figma_dir,
                figma_urls=args.figma_url,
                figma_map=args.figma_map,
                crop_top=args.crop_top,
                crop_bottom=args.crop_bottom,
                no_vlm=args.no_vlm,
                has_explicit_checklist=bool(args.checklist),
            )
        parser.error(f"Lệnh không hỗ trợ: {args.command}")
        return 2
    except (AdbError, VlmError, FigmaError, ValueError, RuntimeError) as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
