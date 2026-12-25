"""Standalone entrypoint for Windows executable packaging (PyInstaller)."""

from __future__ import annotations

import multiprocessing
import os
import sys
from pathlib import Path

from ui_visual_qa.cli import configure_utf8_stdio, main


def _attach_local_platform_tools() -> None:
    """If platform-tools/adb.exe sits next to the exe, prepend it to PATH automatically."""
    if getattr(sys, "frozen", False):
        base_dir = Path(sys.executable).resolve().parent
    else:
        base_dir = Path(__file__).resolve().parent

    pt_dir = base_dir / "platform-tools"
    if pt_dir.is_dir():
        current = os.environ.get("PATH", "")
        os.environ["PATH"] = f"{pt_dir}{os.pathsep}{current}" if current else str(pt_dir)


def _pause_if_double_clicked(interactive_launch: bool, exit_code: int) -> None:
    """Keep the console window open on error when launched via double-click."""
    if not interactive_launch or exit_code == 0 or not getattr(sys, "frozen", False):
        return
    try:
        if sys.stdin and sys.stdin.isatty():
            input("\nĐã xảy ra lỗi khi khởi chạy. Nhấn Enter để đóng cửa sổ...")
    except Exception:
        pass


if __name__ == "__main__":
    configure_utf8_stdio()
    multiprocessing.freeze_support()
    _attach_local_platform_tools()
    # Double-clicking UiVisualQA.exe with no args launches the Visual Control Panel.
    double_clicked = len(sys.argv) <= 1
    argv = sys.argv[1:] if not double_clicked else ["ui"]
    code = 1
    try:
        code = main(argv)
    except Exception as exc:
        print(f"\n[LOI] Không thể khởi chạy UI Visual QA: {exc}", file=sys.stderr)
        print(
            "Gợi ý: Hãy chắc chắn bạn đã GIẢI NÉN file .zip ra thư mục riêng "
            "(ví dụ D:\\UiVisualQA) trước khi nháy đúp UiVisualQA.exe.",
            file=sys.stderr,
        )
        code = 1
    _pause_if_double_clicked(double_clicked, code)
    raise SystemExit(code)
