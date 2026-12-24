"""CLI entrypoint for android-visual-qa (run, replay, audit, doctor)."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from .adb import AdbClient, AdbError
from .agent import ExplorationAgent
from .config import (
    DEFAULT_ACTIVITY,
    DEFAULT_CHECKLIST_PATH,
    DEFAULT_MISSION,
    DEFAULT_PACKAGE,
    PROVIDER_ENV_VARS,
    SUPPORTED_PROVIDERS,
    EmulatorConfig,
    RunConfig,
    VlmConfig,
    detect_provider,
)
from .emulator import EmulatorManager, check_kvm_status, find_emulator_binary
from .reporter import write_reports
from .visual_qa import VisualQaAnalyzer
from .vlm import VlmError, create_vlm_client


def _add_vlm_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--provider",
        choices=SUPPORTED_PROVIDERS,
        default=None,
        help="VLM provider (mặc định tự nhận theo biến môi trường).",
    )
    parser.add_argument("--model", default="", help="Model cho vòng lặp điều hướng.")
    parser.add_argument("--qa-model", default="", help="Model riêng cho chấm Visual QA.")
    parser.add_argument(
        "--checklist",
        type=Path,
        default=DEFAULT_CHECKLIST_PATH,
        help="File Markdown checklist kiểm tra giao diện.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("output/latest"),
        help="Thư mục xuất ảnh và báo cáo HTML/Markdown.",
    )


def _add_device_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--apk", type=Path, default=None, help="Đường dẫn file .apk cần cài.")
    parser.add_argument("--package", default=DEFAULT_PACKAGE, help="Android package name.")
    parser.add_argument("--activity", default=DEFAULT_ACTIVITY, help="Launcher activity.")
    parser.add_argument("--serial", default=None, help="Serial thiết bị ADB (nếu có nhiều máy).")
    parser.add_argument("--avd", default=None, help="Tên AVD để tự bật headless emulator.")
    parser.add_argument(
        "--no-headless",
        action="store_true",
        help="Hiển thị cửa sổ emulator thay vì chạy headless.",
    )
    parser.add_argument(
        "--no-accel",
        action="store_true",
        help="Chạy emulator không dùng KVM (chỉ dùng khi bất đắc dĩ, rất chậm).",
    )
    parser.add_argument(
        "--test-dark-mode",
        action="store_true",
        help="Bật thêm bước chụp ảnh Dark mode để soi tương phản và màu hardcode.",
    )
    parser.add_argument(
        "--wm-size",
        default=None,
        help="Giả lập kích thước màn hình (ví dụ: 720x1280). Tự reset sau khi chạy.",
    )
    parser.add_argument(
        "--font-scale",
        type=float,
        default=None,
        help="Giả lập cỡ chữ hệ thống (ví dụ: 1.3). Tự reset sau khi chạy.",
    )
    parser.add_argument(
        "--step-delay",
        type=float,
        default=1.2,
        help="Thời gian chờ giữa các thao tác (giây).",
    )
    parser.add_argument(
        "--no-grant-permissions",
        action="store_true",
        help="Không tự truyền cờ -g khi cài APK.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="android-visual-qa",
        description="Hệ thống AI tự điều khiển Android APK và soi lỗi giao diện (Visual QA).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # run
    p_run = sub.add_parser("run", help="Cài APK -> AI tự khám phá -> Chấm Visual QA -> Báo cáo.")
    _add_device_args(p_run)
    _add_vlm_args(p_run)
    p_run.add_argument("--max-steps", type=int, default=15, help="Số bước tối đa AI khám phá.")
    p_run.add_argument("--mission", default=DEFAULT_MISSION, help="Nhiệm vụ khám phá cho AI.")

    # replay
    p_replay = sub.add_parser(
        "replay", help="Chạy lại recorded_flow.json không tốn token điều hướng, sau đó chấm Visual QA."
    )
    p_replay.add_argument("--flow", type=Path, required=True, help="File recorded_flow.json.")
    _add_device_args(p_replay)
    _add_vlm_args(p_replay)

    # audit
    p_audit = sub.add_parser("audit", help="Chấm Visual QA trực tiếp trên thư mục ảnh PNG có sẵn.")
    p_audit.add_argument(
        "--screenshots-dir",
        type=Path,
        required=True,
        help="Thư mục chứa ảnh .png cần soi lỗi.",
    )
    p_audit.add_argument("--package", default=DEFAULT_PACKAGE, help="Tên app hiển thị trên báo cáo.")
    p_audit.add_argument("--font-scale", type=float, default=None, help="Ghi chú font_scale nếu có.")
    _add_vlm_args(p_audit)

    # doctor
    sub.add_parser("doctor", help="Kiểm tra môi trường Python, Pillow, ADB, Emulator, KVM và API keys.")

    return parser


def _cmd_doctor() -> int:
    print("=== Android Visual QA — Kiểm tra môi trường ===")
    print(f"[OK] Python: {sys.version.split()[0]}")

    try:
        import PIL  # type: ignore[import-not-found]

        print(f"[OK] Pillow: {getattr(PIL, '__version__', 'installed')}")
    except ImportError:
        print("[MISS] Pillow chưa cài. Chạy: pip install -r requirements.txt")

    adb_path = shutil.which("adb")
    if adb_path:
        print(f"[OK] adb: {adb_path}")
        try:
            devices = AdbClient(adb_path=adb_path).list_devices()
            if devices:
                formatted = ", ".join(f"{s} ({st})" for s, st in devices)
                print(f"[OK] Thiết bị ADB kết nối: {formatted}")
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
        detected = detect_provider()
        print(f"[INFO] Provider tự nhận hiện tại: {detected}")
    except ValueError as exc:
        print(f"[WARN] {exc}")
    if os.environ.get("OPENAI_BASE_URL", "").strip():
        print(f"[INFO] OPENAI_BASE_URL: {os.environ['OPENAI_BASE_URL'].strip()}")
    return 0


def _build_config_from_args(args: argparse.Namespace) -> RunConfig:
    vlm_cfg = VlmConfig(
        provider=args.provider or "",
        model=args.model,
        qa_model=args.qa_model,
    )
    emu_cfg = EmulatorConfig(
        avd_name=getattr(args, "avd", None),
        headless=not getattr(args, "no_headless", False),
        no_accel=getattr(args, "no_accel", False),
    )
    return RunConfig(
        apk_path=getattr(args, "apk", None),
        package=args.package,
        activity=getattr(args, "activity", DEFAULT_ACTIVITY),
        serial=getattr(args, "serial", None),
        output_dir=args.output,
        max_steps=getattr(args, "max_steps", 15),
        step_delay_sec=getattr(args, "step_delay", 1.2),
        mission=getattr(args, "mission", DEFAULT_MISSION),
        checklist_path=args.checklist,
        test_dark_mode=getattr(args, "test_dark_mode", False),
        wm_size=getattr(args, "wm_size", None),
        font_scale=getattr(args, "font_scale", None),
        grant_permissions=not getattr(args, "no_grant_permissions", False),
        vlm=vlm_cfg,
        emulator=emu_cfg,
    )


def _print_summary(written: dict[str, Path], audits_count: int, logcat_count: int) -> None:
    print(f"\nHoàn tất! Đã chấm {audits_count} màn hình ({logcat_count} cảnh báo logcat).")
    for key, path in written.items():
        print(f"  - {key}: {path}")


def _run_with_optional_emulator(config: RunConfig, mode: str, flow_path: Path | None = None) -> int:
    vlm = create_vlm_client(config.vlm)

    def execute(serial: str | None) -> int:
        adb = AdbClient(serial=serial)
        if config.apk_path and config.package == DEFAULT_PACKAGE:
            detected_pkg = adb.detect_package_from_apk(config.apk_path)
            if detected_pkg:
                config.package = detected_pkg

        agent = ExplorationAgent(adb, vlm, config)
        if mode == "replay" and flow_path is not None:
            print(f"[1/2] Đang replay luồng từ {flow_path} (0 token điều hướng)...")
            exploration = agent.run_replay(flow_path)
        else:
            print(f"[1/2] AI đang khám phá {config.package} (tối đa {config.max_steps} bước)...")
            exploration = agent.run_explore()

        print(f"[2/2] Đang chấm Visual QA bằng {config.vlm.provider}/{config.vlm.qa_model}...")
        analyzer = VisualQaAnalyzer(vlm, config)
        audits = analyzer.audit_steps(exploration.steps, exploration.screen_size)
        written = write_reports(
            config.output_dir,
            config,
            exploration,
            audits,
            exploration.logcat_findings,
        )
        _print_summary(written, len(audits), len(exploration.logcat_findings))
        return 0

    if config.emulator.avd_name:
        print(f"Đang khởi động Android Emulator AVD '{config.emulator.avd_name}'...")
        with EmulatorManager(config.emulator) as serial:
            return execute(serial)
    return execute(config.serial)


def _cmd_audit(config: RunConfig, screenshots_dir: Path) -> int:
    if not screenshots_dir.exists() or not screenshots_dir.is_dir():
        print(f"Lỗi: không tìm thấy thư mục ảnh: {screenshots_dir}", file=sys.stderr)
        return 2
    vlm = create_vlm_client(config.vlm)
    analyzer = VisualQaAnalyzer(vlm, config)
    audits = analyzer.audit_directory(screenshots_dir)
    if not audits:
        print(f"Lỗi: không có file .png nào trong {screenshots_dir}", file=sys.stderr)
        return 2
    written = write_reports(config.output_dir, config, None, audits, [])
    _print_summary(written, len(audits), 0)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "doctor":
            return _cmd_doctor()

        config = _build_config_from_args(args)
        if args.command == "run":
            return _run_with_optional_emulator(config, mode="explore")
        if args.command == "replay":
            if not args.flow.exists():
                print(f"Lỗi: không tìm thấy file flow: {args.flow}", file=sys.stderr)
                return 2
            return _run_with_optional_emulator(config, mode="replay", flow_path=args.flow)
        if args.command == "audit":
            return _cmd_audit(config, args.screenshots_dir)
        parser.error(f"Lệnh không hỗ trợ: {args.command}")
        return 2
    except (AdbError, VlmError, ValueError, RuntimeError) as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
