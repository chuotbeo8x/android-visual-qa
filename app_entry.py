"""Cross-platform standalone entrypoint for PyInstaller packaging (macOS & Windows)."""

from __future__ import annotations

import multiprocessing
import os
import sys
from pathlib import Path

from ui_visual_qa.cli import configure_utf8_stdio, main


def _attach_local_tool_paths() -> None:
    """Ensure local platform-tools and common macOS Homebrew paths are on PATH."""
    if getattr(sys, "frozen", False):
        base_dir = Path(sys.executable).resolve().parent
    else:
        base_dir = Path(__file__).resolve().parent

    extras: list[str] = []
    pt_dir = base_dir / "platform-tools"
    if pt_dir.is_dir():
        extras.append(str(pt_dir))

    if sys.platform == "darwin":
        for p in ("/opt/homebrew/bin", "/usr/local/bin"):
            if Path(p).is_dir():
                extras.append(p)

    if extras:
        current = os.environ.get("PATH", "")
        parts = extras + ([current] if current else [])
        os.environ["PATH"] = os.pathsep.join(parts)


def _pause_if_double_clicked(interactive_launch: bool, exit_code: int) -> None:
    """Keep the terminal window open on error when launched with no CLI args."""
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
    _attach_local_tool_paths()
    # Double-clicking the packaged app with no args launches the Web Control Panel.
    double_clicked = len(sys.argv) <= 1
    argv = sys.argv[1:] if not double_clicked else ["ui"]
    code = 1
    try:
        code = main(argv)
    except Exception as exc:
        print(f"\n[LOI] Không thể khởi chạy UI Visual QA: {exc}", file=sys.stderr)
        print(
            "Gợi ý: Hãy chắc chắn bạn đã giải nén toàn bộ file .zip ra thư mục có quyền ghi "
            "trước khi chạy ứng dụng.",
            file=sys.stderr,
        )
        code = 1
    _pause_if_double_clicked(double_clicked, code)
    raise SystemExit(code)
