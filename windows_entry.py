"""Standalone entrypoint for Windows executable packaging (PyInstaller)."""

from __future__ import annotations

import multiprocessing
import os
import sys
from pathlib import Path

from android_visual_qa.cli import configure_utf8_stdio, main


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


if __name__ == "__main__":
    configure_utf8_stdio()
    multiprocessing.freeze_support()
    _attach_local_platform_tools()
    # Double-clicking AndroidVisualQA.exe with no args launches the Visual Control Panel.
    argv = sys.argv[1:] if len(sys.argv) > 1 else ["ui"]
    raise SystemExit(main(argv))
