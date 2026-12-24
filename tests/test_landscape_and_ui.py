"""Unit tests for landscape real-time screen size, cooperative stop, frozen root, and Web Control Panel."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from PIL import Image

from android_visual_qa.agent import ExplorationAgent
from android_visual_qa.config import RunConfig, VlmConfig, resolve_tool_root
from android_visual_qa.vlm.mock import MockVlmClient
from android_visual_qa.web_ui import WebUiServer


class _LandscapeFakeAdb:
    """Reports portrait wm size (1080x2400) while screencap writes landscape (2400x1080)."""

    def __init__(self) -> None:
        self.taps: list[tuple[int, int]] = []
        self.dark_mode_history: list[bool] = []
        self.font_scale_history: list[float | None] = []
        self.wm_size_history: list[str | None] = []

    def set_wm_size(self, size: str | None) -> None:
        self.wm_size_history.append(size)

    def set_font_scale(self, scale: float | None) -> None:
        self.font_scale_history.append(scale)

    def set_dark_mode(self, enabled: bool) -> None:
        self.dark_mode_history.append(enabled)

    def clear_logcat(self) -> None:
        pass

    def force_stop(self, package: str) -> None:
        pass

    def launch_app(self, package: str, activity: str | None = None) -> None:
        pass

    def get_screen_size(self) -> tuple[int, int]:
        # Intentionally return portrait size like `wm size` on rotated Android devices.
        return (1080, 2400)

    def screencap(self, dest_path: Path) -> Path:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (2400, 1080), (240, 246, 255)).save(dest_path, format="PNG")
        return dest_path

    def dump_ui_xml(self) -> str:
        return (
            '<hierarchy><node class="android.widget.Button" text="Right Edge" '
            'bounds="[2000,400][2300,520]" clickable="true" /></hierarchy>'
        )

    def get_current_package(self) -> str:
        return "com.example.landscape"

    def dump_logcat(self, max_lines: int = 2000) -> str:
        return ""

    def tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        pass

    def scroll(self, direction: str, width: int, height: int) -> tuple[int, int, int, int]:
        return (width // 2, int(height * 0.78), width // 2, int(height * 0.25))

    def keyevent(self, key: str) -> None:
        pass


class TestLandscapeAndWebUi(unittest.TestCase):
    def test_landscape_uses_actual_png_dimensions(self) -> None:
        adb = _LandscapeFakeAdb()
        tc = self

        class _NormTapVlm(MockVlmClient):
            def complete_vision_json(self, system_prompt, user_prompt, image_paths, model_override=None):
                resp = super().complete_vision_json(system_prompt, user_prompt, image_paths, model_override)
                if self.explore_calls == 1:
                    tc.assertIn("2400x1080", user_prompt)
                    tc.assertIn("Right Edge", user_prompt)
                    resp.parsed_json = {
                        "screen_name": "Landscape",
                        "action": "tap",
                        "x_norm": 900,
                        "y_norm": 500,
                        "reason": "tap normalized on rotated screen",
                    }
                else:
                    resp.parsed_json = {"screen_name": "Landscape", "action": "done", "reason": "done"}
                return resp

        with tempfile.TemporaryDirectory() as tmp:
            cfg = RunConfig(
                package="com.example.landscape",
                output_dir=Path(tmp) / "out",
                max_steps=4,
                step_delay_sec=0.0,
                test_dark_mode=False,
                vlm=VlmConfig(provider="mock"),
            )
            agent = ExplorationAgent(adb, _NormTapVlm(), cfg, sleep_fn=lambda _: None)  # type: ignore[arg-type]
            result = agent.run_explore()

            self.assertEqual(result.screen_size, (2400, 1080))
            self.assertEqual(result.steps[0].screen_size, (2400, 1080))
            self.assertEqual(result.steps[0].elements_count, 1)
            # x_norm=900 on 2400px -> 2160; y_norm=500 on 1080px -> 540
            self.assertEqual(adb.taps[0], (2160, 540))

    def test_cooperative_stop_event_restores_device(self) -> None:
        adb = _LandscapeFakeAdb()
        stop_ev = threading.Event()
        stop_ev.set()

        with tempfile.TemporaryDirectory() as tmp:
            cfg = RunConfig(
                package="com.example.landscape",
                output_dir=Path(tmp) / "out",
                max_steps=5,
                step_delay_sec=0.0,
                wm_size="720x1280",
                font_scale=1.3,
                test_dark_mode=True,
                vlm=VlmConfig(provider="mock"),
            )
            agent = ExplorationAgent(
                adb,  # type: ignore[arg-type]
                MockVlmClient(),
                cfg,
                sleep_fn=lambda _: None,
                stop_event=stop_ev,
            )
            result = agent.run_explore()
            self.assertEqual(result.stop_reason, "user_stopped")
            self.assertEqual(adb.dark_mode_history[-1], False)
            self.assertEqual(adb.wm_size_history[-1], None)
            self.assertEqual(adb.font_scale_history[-1], None)

    def test_resolve_tool_root_supports_pyinstaller_meipass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(sys, "_MEIPASS", tmp, create=True):
                self.assertEqual(resolve_tool_root(), Path(tmp))

    def test_web_ui_server_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            shots = tmp_path / "shots"
            shots.mkdir()
            Image.new("RGB", (360, 640), (245, 245, 245)).save(shots / "01_home.png")

            server = WebUiServer(
                host="127.0.0.1",
                port=0,
                base_output_dir=tmp_path / "out",
                ui_platform="android",
            )
            url = server.start_in_background()
            try:
                # 1. GET / serves HTML containing CSRF token
                with urllib.request.urlopen(f"{url}/") as resp:
                    self.assertEqual(resp.status, 200)
                    html = resp.read().decode("utf-8")
                    self.assertIn(server.csrf_token, html)

                # 2. GET /api/state exposes booleans only (no secret keys)
                with urllib.request.urlopen(f"{url}/api/state") as resp:
                    state = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("profiles", state)
                    self.assertIn("checklists", state)
                    self.assertTrue(
                        all(isinstance(v, bool) for v in state["env"]["api_keys"].values())
                    )

                # 3. POST without CSRF token returns 403
                req_bad = urllib.request.Request(
                    f"{url}/api/run",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req_bad)
                self.assertEqual(ctx.exception.code, 403)

                # 4. Upload APK rejects traversal/non-apk and accepts valid demo.apk
                req_bad_apk = urllib.request.Request(
                    f"{url}/api/upload-apk",
                    data=b"evil",
                    headers={"X-VQA-Token": server.csrf_token, "X-Filename": "../evil.exe"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx2:
                    urllib.request.urlopen(req_bad_apk)
                self.assertEqual(ctx2.exception.code, 400)

                req_ok_apk = urllib.request.Request(
                    f"{url}/api/upload-apk",
                    data=b"PK\x03\x04fakeapk",
                    headers={"X-VQA-Token": server.csrf_token, "X-Filename": "../sub/demo.apk"},
                    method="POST",
                )
                with urllib.request.urlopen(req_ok_apk) as resp:
                    uploaded = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(uploaded["filename"], "demo.apk")
                    self.assertTrue(Path(uploaded["path"]).exists())

                # 5. Start audit job using mock VLM and verify report serving
                run_payload = json.dumps(
                    {
                        "mode": "audit",
                        "screenshots_dir": str(shots),
                        "provider": "mock",
                        "checklists": ["checklists/default.md"],
                        "fail_on": "none",
                    }
                ).encode("utf-8")
                req_run = urllib.request.Request(
                    f"{url}/api/run",
                    data=run_payload,
                    headers={"X-VQA-Token": server.csrf_token, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_run) as resp:
                    started = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("job_id", started)

                job = {}
                for _ in range(40):
                    with urllib.request.urlopen(f"{url}/api/job?since=0") as resp:
                        job = json.loads(resp.read().decode("utf-8"))
                    if job["status"] != "running":
                        break
                    time.sleep(0.1)

                self.assertEqual(job["status"], "completed")
                self.assertTrue(job["report_url"].endswith("/report.html"))

                with urllib.request.urlopen(f"{url}{job['report_url']}") as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("Báo cáo Visual QA", resp.read().decode("utf-8"))

                # 6. Directory traversal under /reports/ is blocked
                with self.assertRaises(urllib.error.HTTPError) as ctx3:
                    urllib.request.urlopen(f"{url}/reports/%2e%2e/%2e%2e/etc/passwd")
                self.assertIn(ctx3.exception.code, (403, 404))
            finally:
                server.shutdown()

    def test_web_ui_checklist_crud_and_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            shots = tmp_path / "shots"
            shots.mkdir()
            Image.new("RGB", (360, 640), (245, 245, 245)).save(shots / "01_home.png")
            custom_dir = tmp_path / "custom_checklists"

            server = WebUiServer(
                host="127.0.0.1",
                port=0,
                base_output_dir=tmp_path / "out",
                custom_checklists_dir=custom_dir,
            )
            url = server.start_in_background()
            try:
                def post_json(endpoint: str, body: dict) -> tuple[int, dict]:
                    req = urllib.request.Request(
                        f"{url}{endpoint}",
                        data=json.dumps(body).encode("utf-8"),
                        headers={
                            "X-VQA-Token": server.csrf_token,
                            "Content-Type": "application/json",
                        },
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(req) as resp:
                            return (resp.status, json.loads(resp.read().decode("utf-8")))
                    except urllib.error.HTTPError as err:
                        return (err.code, json.loads(err.read().decode("utf-8")))

                # 1. Create custom checklist
                status, created = post_json(
                    "/api/checklists",
                    {"filename": "shop_rules", "content": "# Shop\n- Giá tiền rõ ràng.\n"},
                )
                self.assertEqual(status, 200)
                self.assertEqual(created["filename"], "shop_rules.md")
                self.assertEqual(created["source"], "custom")
                self.assertTrue((custom_dir / "shop_rules.md").exists())

                # 2. Fetch custom checklist via API
                with urllib.request.urlopen(f"{url}/api/checklist?name=shop_rules.md") as resp:
                    fetched = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(fetched["source"], "custom")
                    self.assertIn("Giá tiền rõ ràng", fetched["content"])

                # 3. Verify GET /api/checklists lists it
                with urllib.request.urlopen(f"{url}/api/checklists") as resp:
                    listing = json.loads(resp.read().decode("utf-8"))["items"]
                    by_name = {it["filename"]: it for it in listing}
                    self.assertEqual(by_name["shop_rules.md"]["source"], "custom")

                # 4. Path traversal rejected
                for bad_name in ("../evil.md", "sub/a.md", "..\\evil.md"):
                    st_bad, _ = post_json(
                        "/api/checklists",
                        {"filename": bad_name, "content": "# Bad"},
                    )
                    self.assertEqual(st_bad, 400)

                # 5. Built-in cannot be permanently deleted when not overridden
                st_del_builtin, _ = post_json("/api/checklists/delete", {"filename": "default.md"})
                self.assertEqual(st_del_builtin, 400)

                # 6. Edit (override) built-in default.md, then revert it
                st_ovr, ovr = post_json(
                    "/api/checklists",
                    {"filename": "default.md", "content": "# Override default\n- Custom rule"},
                )
                self.assertEqual(st_ovr, 200)
                self.assertEqual(ovr["source"], "overridden")

                st_rev, rev = post_json("/api/checklists/delete", {"filename": "default.md"})
                self.assertEqual(st_rev, 200)
                self.assertTrue(rev["deleted"])
                self.assertTrue(rev["reverted_to_builtin"])
                by_name_after = {it["filename"]: it for it in rev["items"]}
                self.assertEqual(by_name_after["default.md"]["source"], "builtin")

                # 7. Run mock audit using the custom checklist and extra_checklist_rules
                st_run, _ = post_json(
                    "/api/run",
                    {
                        "mode": "audit",
                        "screenshots_dir": str(shots),
                        "provider": "mock",
                        "checklists": ["custom_checklists/shop_rules.md"],
                        "extra_checklist_rules": "- Check button contrast",
                        "fail_on": "none",
                    },
                )
                self.assertEqual(st_run, 200)
                job = {}
                for _ in range(40):
                    with urllib.request.urlopen(f"{url}/api/job?since=0") as resp:
                        job = json.loads(resp.read().decode("utf-8"))
                    if job["status"] != "running":
                        break
                    time.sleep(0.1)
                self.assertEqual(job["status"], "completed")

                # 8. Delete custom checklist
                st_del, deleted = post_json("/api/checklists/delete", {"filename": "shop_rules.md"})
                self.assertEqual(st_del, 200)
                self.assertTrue(deleted["deleted"])
                self.assertFalse(deleted["reverted_to_builtin"])
                self.assertNotIn("shop_rules.md", [it["filename"] for it in deleted["items"]])
            finally:
                server.shutdown()

    def test_web_ui_installed_app_pickers(self) -> None:
        from android_visual_qa import web_ui as web_ui_mod

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            server = WebUiServer(
                host="127.0.0.1",
                port=0,
                base_output_dir=tmp_path / "out",
                ui_platform="android",
            )
            url = server.start_in_background()
            try:
                # 1. Success: current foreground app + installed packages list
                with (
                    mock.patch.object(web_ui_mod.shutil, "which", return_value="/usr/bin/adb"),
                    mock.patch.object(
                        web_ui_mod.AdbClient,
                        "list_devices",
                        return_value=[("PIXEL1", "device")],
                    ),
                    mock.patch.object(
                        web_ui_mod.AdbClient,
                        "get_current_package",
                        return_value="com.demo.shop",
                    ),
                    mock.patch.object(
                        web_ui_mod.AdbClient,
                        "list_installed_packages",
                        return_value=["com.demo.bank", "com.demo.shop"],
                    ) as list_pkgs_mock,
                ):
                    with urllib.request.urlopen(f"{url}/api/device/current-app") as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(data["serial"], "PIXEL1")
                        self.assertEqual(data["package"], "com.demo.shop")

                    with urllib.request.urlopen(f"{url}/api/device/packages?serial=PIXEL1") as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(data["current_package"], "com.demo.shop")
                        self.assertEqual(data["packages"], ["com.demo.bank", "com.demo.shop"])
                        list_pkgs_mock.assert_called_with(third_party_only=True)

                    with urllib.request.urlopen(f"{url}/api/device/packages?all=1") as resp:
                        self.assertEqual(resp.status, 200)
                        list_pkgs_mock.assert_called_with(third_party_only=False)

                # 2. Empty foreground app returns 404
                with (
                    mock.patch.object(web_ui_mod.shutil, "which", return_value="/usr/bin/adb"),
                    mock.patch.object(
                        web_ui_mod.AdbClient,
                        "list_devices",
                        return_value=[("PIXEL1", "device")],
                    ),
                    mock.patch.object(web_ui_mod.AdbClient, "get_current_package", return_value=""),
                ):
                    with self.assertRaises(urllib.error.HTTPError) as ctx_404:
                        urllib.request.urlopen(f"{url}/api/device/current-app")
                    self.assertEqual(ctx_404.exception.code, 404)

                # 3. No connected device returns 400
                with (
                    mock.patch.object(web_ui_mod.shutil, "which", return_value="/usr/bin/adb"),
                    mock.patch.object(web_ui_mod.AdbClient, "list_devices", return_value=[]),
                ):
                    with self.assertRaises(urllib.error.HTTPError) as ctx_400:
                        urllib.request.urlopen(f"{url}/api/device/packages")
                    self.assertEqual(ctx_400.exception.code, 400)
            finally:
                server.shutdown()


if __name__ == "__main__":
    unittest.main()
