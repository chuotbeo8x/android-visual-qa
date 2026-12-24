"""Unit tests for iOS WebDriverAgent driver, simctl helpers, bundle ID parsing, reports, and Web UI."""

from __future__ import annotations

import base64
import io
import json
import plistlib
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from PIL import Image

from android_visual_qa.adb import CommandResult
from android_visual_qa.agent import ExplorationAgent
from android_visual_qa.config import RunConfig, VlmConfig
from android_visual_qa.detectors import DetectorConfig, detect_static_ui_issues
from android_visual_qa.ios import (
    IosClient,
    convert_wda_xml_to_android_xml,
    detect_bundle_id_from_app,
    list_ios_simulators,
)
from android_visual_qa.reporter import write_reports
from android_visual_qa.ui_tree import parse_uiautomator_xml
from android_visual_qa.visual_qa import VisualQaAnalyzer
from android_visual_qa.vlm.mock import MockVlmClient
from android_visual_qa.web_ui import WebUiServer


SAMPLE_WDA_XML = """<?xml version="1.0" encoding="UTF-8"?>
<XCUIElementTypeApplication type="XCUIElementTypeApplication" name="Demo" x="0" y="0" width="393" height="852" visible="true" enabled="true">
  <XCUIElementTypeWindow type="XCUIElementTypeWindow" x="0" y="0" width="393" height="852" visible="true" enabled="true">
    <XCUIElementTypeStaticText type="XCUIElementTypeStaticText" label="Xin chào" name="greeting" x="20" y="80" width="200" height="30" visible="true" enabled="true" accessible="true" />
    <XCUIElementTypeButton type="XCUIElementTypeButton" label="Tiếp tục" name="next_btn" x="20" y="700" width="353" height="50" visible="true" enabled="true" accessible="true" />
    <XCUIElementTypeButton type="XCUIElementTypeButton" label="X" name="tiny_btn" x="340" y="60" width="28" height="28" visible="true" enabled="true" accessible="true" />
    <XCUIElementTypeTextField type="XCUIElementTypeTextField" label="Tìm kiếm" name="search" x="20" y="130" width="353" height="44" visible="true" enabled="true" accessible="true" />
    <XCUIElementTypeStaticText type="XCUIElementTypeStaticText" label="Ẩn" name="hidden_lbl" x="10" y="10" width="50" height="20" visible="false" enabled="true" accessible="true" />
  </XCUIElementTypeWindow>
</XCUIElementTypeApplication>
"""


def _make_png_b64(width: int = 1179, height: int = 2556) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (242, 246, 255)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _make_ipa_bytes(bundle_id: str) -> bytes:
    buf = io.BytesIO()
    plist_bytes = plistlib.dumps({"CFBundleIdentifier": bundle_id})
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Payload/DemoApp.app/Info.plist", plist_bytes)
    return buf.getvalue()


class _FakeWdaServer:
    def __init__(self, bundle_id: str = "com.example.iosdemo") -> None:
        self.bundle_id = bundle_id
        self.calls: list[tuple[str, str, dict | None]] = []
        self.png_b64 = _make_png_b64(1179, 2556)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:
                pass

            def _send(self, payload: dict, status: int = 200) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                outer.calls.append(("GET", self.path, None))
                if self.path == "/status":
                    self._send({"sessionId": "sid-1", "value": {"ready": True, "os": {"name": "iOS", "version": "17.5"}}})
                elif self.path == "/screenshot":
                    self._send({"value": outer.png_b64})
                elif self.path.startswith("/source"):
                    self._send({"value": SAMPLE_WDA_XML})
                elif self.path == "/wda/activeAppInfo":
                    self._send({"value": {"bundleId": outer.bundle_id}})
                elif self.path == "/wda/device/info":
                    self._send({"value": {"name": "iPhone 15 Pro", "osVersion": "17.5"}})
                elif self.path.endswith("/window/size"):
                    self._send({"value": {"width": 393, "height": 852}})
                else:
                    self._send({"value": {}}, status=404)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                outer.calls.append(("POST", self.path, body))
                self._send({"sessionId": "sid-1", "value": {}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_FakeWdaServer":
        self._thread.start()
        return self

    def __exit__(self, *args) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class TestIosDriver(unittest.TestCase):
    def test_convert_wda_xml_scales_and_detects_small_touch_target(self) -> None:
        android_xml = convert_wda_xml_to_android_xml(SAMPLE_WDA_XML, scale=3.0)
        self.assertNotIn("hidden_lbl", android_xml)
        elements = parse_uiautomator_xml(android_xml, 1179, 2556)
        labels = [el.label for el in elements]
        self.assertIn("Xin chào", labels)
        self.assertIn("Tiếp tục", labels)
        self.assertIn("Tìm kiếm", labels)

        # Tiny button 28x28pt -> 84x84px @480dpi (28dp < 44dp)
        issues = detect_static_ui_issues(
            elements,
            android_xml,
            (1179, 2556),
            density_dpi=480,
            cfg=DetectorConfig(min_touch_dp=44.0),
        )
        self.assertTrue(
            any(
                i.category == "design_rule" and "Vùng chạm nhỏ" in i.title and "X" in i.description
                for i in issues
            )
        )

    def test_detect_bundle_id_from_app_and_ipa(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            app_dir = tmp_path / "Sample.app"
            app_dir.mkdir()
            (app_dir / "Info.plist").write_bytes(
                plistlib.dumps({"CFBundleIdentifier": "com.example.fromapp"})
            )
            self.assertEqual(detect_bundle_id_from_app(app_dir), "com.example.fromapp")

            ipa_file = tmp_path / "Sample.ipa"
            ipa_file.write_bytes(_make_ipa_bytes("com.example.fromipa"))
            self.assertEqual(detect_bundle_id_from_app(ipa_file), "com.example.fromipa")

    def test_ios_client_wda_scaling_and_gestures(self) -> None:
        with _FakeWdaServer() as wda, tempfile.TemporaryDirectory() as tmp:
            client = IosClient(wda_url=wda.url, is_simulator=False)
            shot = Path(tmp) / "ios.png"
            client.screencap(shot)
            self.assertTrue(shot.exists())
            self.assertEqual(client.get_screen_size(), (1179, 2556))
            self.assertEqual(client._scale, 3.0)
            self.assertEqual(client.get_current_package(), "com.example.iosdemo")

            # Pixel coordinates (590, 2175) should map back to logical points (~197, 725)
            client.tap(590, 2175)
            tap_call = next(c for c in wda.calls if c[1].endswith("/actions"))
            move = tap_call[2]["actions"][0]["actions"][0]
            self.assertEqual((move["x"], move["y"]), (197, 725))

            client.long_press(300, 600, 900)
            lp = next(c for c in wda.calls if c[1].endswith("/wda/touchAndHold"))
            self.assertEqual((lp[2]["x"], lp[2]["y"]), (100, 200))

            client.double_tap(300, 900)
            dt = next(c for c in wda.calls if c[1].endswith("/wda/doubleTap"))
            self.assertEqual((dt[2]["x"], dt[2]["y"]), (100, 300))

            client.keyevent("back")
            back_drag = next(c for c in wda.calls if c[1].endswith("/wda/dragfromtoforduration"))
            self.assertLess(back_drag[2]["fromX"], 30)
            self.assertGreater(back_drag[2]["toX"], 200)

            client.input_text("abc")
            keys = next(c for c in wda.calls if c[1].endswith("/wda/keys"))
            self.assertEqual(keys[2]["value"], ["a", "b", "c"])

            client.set_orientation("landscape")
            ori = next(c for c in wda.calls if c[1].endswith("/orientation"))
            self.assertEqual(ori[2]["orientation"], "LANDSCAPE")

            info = client.get_device_info()
            self.assertEqual(info.platform, "ios")
            self.assertEqual(info.os_label, "iOS")
            self.assertEqual(info.model, "iPhone 15 Pro")
            self.assertEqual(info.density_dpi, 480)

    def test_ios_simulator_commands(self) -> None:
        cmds: list[list[str]] = []

        def fake_runner(cmd: list[str], timeout: float) -> CommandResult:
            cmds.append(cmd)
            if cmd[:4] == ["xcrun", "simctl", "list", "devices"]:
                payload = {
                    "devices": {
                        "com.apple.CoreSimulator.SimRuntime.iOS-18-0": [
                            {"udid": "SIM-1", "name": "iPhone 16", "state": "Booted", "isAvailable": True},
                            {"udid": "SIM-2", "name": "iPhone SE", "state": "Shutdown", "isAvailable": True},
                        ]
                    }
                }
                return CommandResult(0, json.dumps(payload).encode("utf-8"), b"")
            if cmd[:3] == ["xcrun", "simctl", "listapps"]:
                plist_xml = plistlib.dumps(
                    {
                        "com.apple.mobilesafari": {"CFBundleIdentifier": "com.apple.mobilesafari", "ApplicationType": "System"},
                        "com.demo.iosapp": {"CFBundleIdentifier": "com.demo.iosapp", "ApplicationType": "User"},
                    }
                )
                return CommandResult(0, plist_xml, b"")
            return CommandResult(0, b"", b"")

        sims = list_ios_simulators(runner=fake_runner, booted_only=True)
        self.assertEqual(len(sims), 1)
        self.assertEqual(sims[0]["serial"], "SIM-1")
        self.assertEqual(sims[0]["android_version"], "18.0")

        client = IosClient(udid="SIM-1", is_simulator=True, runner=fake_runner)
        self.assertEqual(client.list_installed_packages(third_party_only=True), ["com.demo.iosapp"])
        self.assertEqual(
            client.list_installed_packages(third_party_only=False),
            ["com.apple.mobilesafari", "com.demo.iosapp"],
        )
        client.set_dark_mode(True)
        client.set_font_scale(1.35)
        joined = [" ".join(c) for c in cmds]
        self.assertTrue(any("ui SIM-1 appearance dark" in s for s in joined))
        self.assertTrue(any("ui SIM-1 content_size extra-extra-large" in s for s in joined))

    def test_ios_exploration_and_report_render_ios_label(self) -> None:
        with _FakeWdaServer() as wda, tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            client = IosClient(wda_url=wda.url, is_simulator=False)
            cfg = RunConfig(
                platform="ios",
                wda_url=wda.url,
                package="com.example.iosdemo",
                output_dir=out_dir,
                max_steps=2,
                step_delay_sec=0.0,
                test_dark_mode=False,
                vlm=VlmConfig(provider="mock"),
            )
            vlm = MockVlmClient()
            exp = ExplorationAgent(client, vlm, cfg, sleep_fn=lambda _: None).run_explore()
            audits = VisualQaAnalyzer(vlm, cfg).audit_steps(
                exp.steps, exp.screen_size, density_dpi=exp.device_info.density_dpi if exp.device_info else 480
            )
            written = write_reports(
                out_dir,
                cfg,
                exp,
                audits,
                exp.logcat_findings,
                gate_passed=True,
                gate_message="OK",
            )
            html = written["html"].read_text(encoding="utf-8")
            md = (out_dir / "report.md").read_text(encoding="utf-8")
            self.assertIn("iOS 17.5", html)
            self.assertIn("iOS 17.5", md)
            self.assertNotIn("Android 17.5", html)

    def test_web_ui_ios_upload_ipa_and_device_endpoints(self) -> None:
        with _FakeWdaServer(bundle_id="com.example.ipaapp") as wda, tempfile.TemporaryDirectory() as tmp:
            server = WebUiServer(
                host="127.0.0.1",
                port=0,
                base_output_dir=Path(tmp) / "out",
                ui_platform="ios",
            )
            url = server.start_in_background()
            try:
                # 1. Upload .ipa returns platform=ios and extracted Bundle ID
                ipa_bytes = _make_ipa_bytes("com.example.ipaapp")
                req_ipa = urllib.request.Request(
                    f"{url}/api/upload-apk",
                    data=ipa_bytes,
                    headers={
                        "X-VQA-Token": server.csrf_token,
                        "X-Filename": "DemoApp.ipa",
                        "Content-Type": "application/octet-stream",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req_ipa) as resp:
                    up = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(up["filename"], "DemoApp.ipa")
                    self.assertEqual(up["platform"], "ios")
                    self.assertEqual(up["detected_package"], "com.example.ipaapp")

                # 2. Query foreground app on iOS via WDA URL
                q_url = f"{url}/api/device/current-app?platform=ios&wda_url={urllib.parse.quote(wda.url)}"
                with urllib.request.urlopen(q_url) as resp:
                    cur = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(cur["package"], "com.example.ipaapp")

                # 3. Query installed apps on iOS Simulator
                from android_visual_qa import web_ui as web_ui_mod

                with mock.patch.object(
                    web_ui_mod.IosClient,
                    "list_installed_packages",
                    return_value=["com.example.ipaapp", "com.example.other"],
                ):
                    p_url = f"{url}/api/device/packages?platform=ios&wda_url={urllib.parse.quote(wda.url)}"
                    with urllib.request.urlopen(p_url) as resp:
                        pkgs = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(pkgs["current_package"], "com.example.ipaapp")
                        self.assertEqual(pkgs["packages"], ["com.example.ipaapp", "com.example.other"])
            finally:
                server.shutdown()

    def test_web_ui_strictly_separates_android_and_ios(self) -> None:
        import urllib.error

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Android UI must show .apk / Package name only and reject .ipa uploads
            srv_android = WebUiServer(
                host="127.0.0.1",
                port=0,
                base_output_dir=Path(tmp) / "out_android",
                ui_platform="android",
            )
            url_a = srv_android.start_in_background()
            try:
                with urllib.request.urlopen(f"{url_a}/") as resp:
                    html_a = resp.read().decode("utf-8")
                card2_a = html_a.split('id="apk-section"', 1)[1].split('id="flow-section"', 1)[0]
                self.assertIn(".apk", card2_a)
                self.assertIn("Package name", card2_a)
                self.assertNotIn(".ipa", card2_a)
                self.assertNotIn("Bundle ID", card2_a)

                req_bad_ipa = urllib.request.Request(
                    f"{url_a}/api/upload-apk",
                    data=b"PK\x03\x04",
                    headers={
                        "X-VQA-Token": srv_android.csrf_token,
                        "X-Filename": "Wrong.ipa",
                        "Content-Type": "application/octet-stream",
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_a:
                    urllib.request.urlopen(req_bad_ipa)
                self.assertEqual(ctx_a.exception.code, 400)
            finally:
                srv_android.shutdown()

            # 2. iOS UI must show .ipa / Bundle ID only and reject .apk uploads
            srv_ios = WebUiServer(
                host="127.0.0.1",
                port=0,
                base_output_dir=Path(tmp) / "out_ios",
                ui_platform="ios",
            )
            url_i = srv_ios.start_in_background()
            try:
                with urllib.request.urlopen(f"{url_i}/") as resp:
                    html_i = resp.read().decode("utf-8")
                card2_i = html_i.split('id="apk-section"', 1)[1].split('id="flow-section"', 1)[0]
                self.assertIn(".ipa", card2_i)
                self.assertIn("Bundle ID", card2_i)
                self.assertNotIn(".apk", card2_i)
                self.assertNotIn("Package name", card2_i)

                req_bad_apk = urllib.request.Request(
                    f"{url_i}/api/upload-apk",
                    data=b"PK\x03\x04",
                    headers={
                        "X-VQA-Token": srv_ios.csrf_token,
                        "X-Filename": "Wrong.apk",
                        "Content-Type": "application/octet-stream",
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_i:
                    urllib.request.urlopen(req_bad_apk)
                self.assertEqual(ctx_i.exception.code, 400)
            finally:
                srv_ios.shutdown()


if __name__ == "__main__":
    unittest.main()
