"""Cross-platform standalone entrypoint for PyInstaller packaging (macOS & Windows)."""

from __future__ import annotations

import multiprocessing
import os
import sys
from pathlib import Path

from android_visual_qa.cli import configure_utf8_stdio, main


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


if __name__ == "__main__":
    configure_utf8_stdio()
    multiprocessing.freeze_support()
    _attach_local_tool_paths()
    # Double-clicking the packaged app with no args launches the Web Control Panel.
    argv = sys.argv[1:] if len(sys.argv) > 1 else ["ui"]
    raise SystemExit(main(argv))
