"""Headless Android Emulator lifecycle manager."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import TracebackType

from .adb import AdbClient, AdbError
from .config import EmulatorConfig


def find_emulator_binary() -> str | None:
    """Locate the Android `emulator` binary via PATH or ANDROID_HOME/ANDROID_SDK_ROOT."""
    on_path = shutil.which("emulator")
    if on_path:
        return on_path
    for env_var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(env_var, "").strip()
        if root:
            candidate = Path(root) / "emulator" / "emulator"
            if candidate.exists() and os.access(candidate, os.X_OK):
                return str(candidate)
    return None


def check_kvm_status() -> tuple[bool, str]:
    """Return (available, human-readable message) for KVM hardware acceleration."""
    if not sys.platform.startswith("linux"):
        return (True, f"Hệ điều hành {sys.platform} (dùng acceleration mặc định của emulator).")
    kvm = Path("/dev/kvm")
    if not kvm.exists():
        return (
            False,
            "Không tìm thấy /dev/kvm. Máy/VM này chưa bật ảo hóa phần cứng (KVM/VT-x/nested virtualization).",
        )
    if not (os.access(kvm, os.R_OK) and os.access(kvm, os.W_OK)):
        return (
            False,
            "Có /dev/kvm nhưng user hiện tại thiếu quyền đọc/ghi. Thử: sudo usermod -aG kvm $USER",
        )
    return (True, "KVM sẵn sàng (/dev/kvm có quyền đọc/ghi).")


class EmulatorManager:
    """Context manager to start a headless Android Emulator and stop it cleanly."""

    def __init__(self, config: EmulatorConfig, adb_path: str | None = None) -> None:
        self.config = config
        self.adb_path = adb_path
        self.proc: subprocess.Popen[bytes] | None = None
        self.serial: str | None = None

    def start(self) -> str:
        if not self.config.avd_name:
            raise AdbError("Chưa khai báo tên AVD (--avd) để khởi động Android Emulator.")

        emulator_bin = find_emulator_binary()
        if not emulator_bin:
            raise AdbError(
                "Không tìm thấy lệnh `emulator`. Hãy cài Android Emulator và đặt ANDROID_HOME/PATH."
            )

        kvm_ok, kvm_msg = check_kvm_status()
        if not kvm_ok and not self.config.no_accel:
            raise AdbError(
                f"{kvm_msg}\n"
                "Gợi ý: chạy trên máy local/VPS có KVM, GitHub Actions runner hỗ trợ KVM, "
                "hoặc thêm --no-accel (rất chậm)."
            )

        port = self.config.port or 5554
        self.serial = f"emulator-{port}"

        cmd = [
            emulator_bin,
            "-avd",
            self.config.avd_name,
            "-port",
            str(port),
            "-no-boot-anim",
            "-no-snapshot-save",
            "-gpu",
            self.config.gpu,
        ]
        if self.config.headless:
            cmd.append("-no-window")
        if self.config.no_audio:
            cmd.append("-no-audio")
        if self.config.wipe_data:
            cmd.append("-wipe-data")
        if self.config.no_accel:
            cmd.append("-no-accel")

        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

        adb = AdbClient(serial=self.serial, adb_path=self.adb_path)
        try:
            adb.wait_for_device(timeout_sec=float(self.config.boot_timeout_sec))
        except Exception:
            self.stop()
            raise
        return self.serial

    def stop(self) -> None:
        if self.serial:
            try:
                adb = AdbClient(serial=self.serial, adb_path=self.adb_path)
                adb.run(["emu", "kill"], timeout=10.0, check=False)
            except Exception:
                pass
        if self.proc is not None:
            try:
                self.proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            finally:
                self.proc = None

    def __enter__(self) -> str:
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.stop()


def wait_for_idle(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)
