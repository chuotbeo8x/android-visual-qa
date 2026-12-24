"""Unit tests for ADB client wrapper, escaping, toggles, and logcat parser."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from android_visual_qa.adb import (
    PNG_MAGIC,
    AdbClient,
    AdbError,
    CommandResult,
    escape_adb_input_text,
    parse_logcat_issues,
)


class TestAdbClient(unittest.TestCase):
    def test_escape_adb_input_text(self) -> None:
        escaped = escape_adb_input_text("hello world & test's $1")
        self.assertIn("hello%sworld", escaped)
        self.assertNotIn("hello world", escaped)

    def test_install_apk_flags_and_abi_mismatch_guidance(self) -> None:
        recorded: list[list[str]] = []

        def fake_runner(cmd: list[str], timeout: float) -> CommandResult:
            recorded.append(cmd)
            return CommandResult(
                1,
                b"Failure [INSTALL_FAILED_NO_MATCHING_ABIS: Failed to extract native libraries]",
                b"",
            )

        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "app-release.apk"
            apk.write_bytes(b"fake-apk")
            adb = AdbClient(serial="emulator-5554", adb_path="adb", runner=fake_runner)
            with self.assertRaises(AdbError) as ctx:
                adb.install_apk(apk, grant_permissions=True)
            self.assertIn("arm64-v8a", str(ctx.exception))
            self.assertIn("android-x64", str(ctx.exception))
            self.assertEqual(recorded[0][:5], ["adb", "-s", "emulator-5554", "install", "-r"])
            self.assertIn("-g", recorded[0])

    def test_screencap_validates_png_header(self) -> None:
        def bad_runner(cmd: list[str], timeout: float) -> CommandResult:
            return CommandResult(0, b"not-a-png", b"")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "shot.png"
            adb = AdbClient(adb_path="adb", runner=bad_runner)
            with self.assertRaises(AdbError):
                adb.screencap(dest)

        def ok_runner(cmd: list[str], timeout: float) -> CommandResult:
            return CommandResult(0, PNG_MAGIC + b"1234", b"")

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "shot.png"
            adb = AdbClient(adb_path="adb", runner=ok_runner)
            out = adb.screencap(dest)
            self.assertTrue(out.exists())
            self.assertTrue(out.read_bytes().startswith(PNG_MAGIC))

    def test_toggles_and_input_commands(self) -> None:
        recorded: list[list[str]] = []

        def ok_runner(cmd: list[str], timeout: float) -> CommandResult:
            recorded.append(cmd)
            if "wm" in cmd and "size" in cmd and len(cmd) == 4:
                return CommandResult(0, b"Physical size: 1080x2400\nOverride size: 720x1280\n", b"")
            return CommandResult(0, b"", b"")

        adb = AdbClient(adb_path="adb", runner=ok_runner)
        self.assertEqual(adb.get_screen_size(), (720, 1280))
        adb.set_dark_mode(True)
        adb.set_wm_size("720x1280")
        adb.set_wm_size(None)
        adb.set_font_scale(1.3)
        adb.tap(100, 200)
        adb.scroll("down", 720, 1280)
        adb.keyevent("back")

        joined = [" ".join(c) for c in recorded]
        self.assertTrue(any("cmd uimode night yes" in c for c in joined))
        self.assertTrue(any("wm size 720x1280" in c for c in joined))
        self.assertTrue(any("wm size reset" in c for c in joined))
        self.assertTrue(any("settings put system font_scale 1.30" in c for c in joined))
        self.assertTrue(any("input tap 100 200" in c for c in joined))
        self.assertTrue(any("input swipe" in c for c in joined))
        self.assertTrue(any("input keyevent 4" in c for c in joined))

    def test_parse_logcat_issues(self) -> None:
        sample = """
12-23 10:00:01.000  1234  1234 E AndroidRuntime: FATAL EXCEPTION: main
12-23 10:00:01.001  1234  1234 E AndroidRuntime: Process: com.example.app, PID: 1234
12-23 10:00:01.002  1234  1234 E AndroidRuntime: java.lang.NullPointerException: boom
12-23 10:00:05.000   555   555 E ActivityManager: ANR in com.example.app (.MainActivity)
12-23 10:00:06.000  1234  1234 I flutter : A RenderFlex overflowed by 42 pixels on the right.
12-23 10:00:07.000  1234  1234 I flutter : ══╡ EXCEPTION CAUGHT BY WIDGETS LIBRARY ╞══
12-23 10:00:07.001  1234  1234 I flutter : Null check operator used on a null value
"""
        findings = parse_logcat_issues(sample, package="com.example.app")
        kinds = [f.kind for f in findings]
        self.assertIn("crash", kinds)
        self.assertIn("anr", kinds)
        self.assertIn("flutter_overflow", kinds)
        self.assertIn("flutter_exception", kinds)


    def test_parse_logcat_extended_patterns(self) -> None:
        sample = """
12-23 10:00:01.000  999  999 F libc    : Fatal signal 11 (SIGSEGV), code 1 (SEGV_MAPERR)
12-23 10:00:02.000  999  999 E AndroidRuntime: java.lang.OutOfMemoryError: Failed to allocate
12-23 10:00:03.000  999  999 E flutter : [ERROR] Unhandled Exception: StateError: Bad state
12-23 10:00:04.000  999  999 D StrictMode: StrictMode policy violation for com.example.app
"""
        findings = parse_logcat_issues(sample, package="com.example.app")
        kinds = {f.kind for f in findings}
        self.assertIn("native_crash", kinds)
        self.assertIn("oom", kinds)
        self.assertIn("unhandled_exception", kinds)
        self.assertIn("strict_mode", kinds)

    def test_device_info_perf_and_real_phone_helpers(self) -> None:
        recorded: list[list[str]] = []

        def fake_runner(cmd: list[str], timeout: float) -> CommandResult:
            recorded.append(cmd)
            joined = " ".join(cmd)
            if "ro.product.model" in joined:
                return CommandResult(0, b"Pixel 7\n", b"")
            if "ro.product.manufacturer" in joined:
                return CommandResult(0, b"Google\n", b"")
            if "ro.build.version.release" in joined:
                return CommandResult(0, b"14\n", b"")
            if "ro.build.version.sdk" in joined:
                return CommandResult(0, b"34\n", b"")
            if "ro.product.cpu.abi" in joined:
                return CommandResult(0, b"arm64-v8a\n", b"")
            if "wm density" in joined:
                return CommandResult(0, b"Physical density: 420\n", b"")
            if "wm size" in joined:
                return CommandResult(0, b"Physical size: 1080x2400\n", b"")
            if "dumpsys power" in joined:
                return CommandResult(0, b"mWakefulness=Asleep\n", b"")
            if "dumpsys meminfo" in joined:
                return CommandResult(0, b"        TOTAL PSS:   102400\n", b"")
            if "dumpsys gfxinfo" in joined:
                return CommandResult(0, b"Total frames rendered: 120\nJanky frames: 6 (5.00%)\n", b"")
            return CommandResult(0, b"", b"")

        adb = AdbClient(serial="R5CT123", adb_path="adb", runner=fake_runner)
        info = adb.get_device_info()
        self.assertEqual(info.model, "Pixel 7")
        self.assertEqual(info.abi, "arm64-v8a")
        self.assertEqual(info.density_dpi, 420)

        perf = adb.get_perf_snapshot("com.example.app")
        self.assertEqual(perf.pss_total_mb, 100.0)
        self.assertEqual(perf.janky_frames_pct, 5.0)
        self.assertEqual(perf.total_frames, 120)

        adb.ensure_screen_awake()
        adb.set_orientation("landscape")
        adb.set_animations_enabled(False)
        adb.open_deep_link("myapp://settings", "com.example.app")
        adb.long_press(50, 60, 750)
        adb.double_tap(50, 60)

        all_cmds = [" ".join(c) for c in recorded]
        self.assertTrue(any("input keyevent 224" in c for c in all_cmds))
        self.assertTrue(any("user_rotation 1" in c for c in all_cmds))
        self.assertTrue(any("window_animation_scale 0" in c for c in all_cmds))
        self.assertTrue(any("android.intent.action.VIEW -d myapp://settings" in c for c in all_cmds))
        self.assertTrue(any("input swipe 50 60 50 60 750" in c for c in all_cmds))

    def test_list_installed_packages(self) -> None:
        recorded: list[list[str]] = []

        def fake_runner(cmd: list[str], timeout: float) -> CommandResult:
            recorded.append(cmd)
            if "-3" in cmd:
                return CommandResult(
                    0,
                    b"package:com.zeta.app\npackage:com.alpha.app\npackage:com.alpha.app\n",
                    b"",
                )
            return CommandResult(
                0,
                b"package:com.android.settings\npackage:com.alpha.app\npackage:bad line\n",
                b"",
            )

        adb = AdbClient(serial="USB123", adb_path="adb", runner=fake_runner)
        self.assertEqual(adb.list_installed_packages(third_party_only=True), ["com.alpha.app", "com.zeta.app"])
        self.assertEqual(
            adb.list_installed_packages(third_party_only=False),
            ["com.alpha.app", "com.android.settings"],
        )
        self.assertIn("-3", recorded[0])
        self.assertNotIn("-3", recorded[1])


if __name__ == "__main__":
    unittest.main()
