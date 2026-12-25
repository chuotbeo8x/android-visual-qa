"""Unit tests for Playwright Web driver, DOM conversion, web diagnostics, CLI, and Web UI."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

from ui_visual_qa.adb import parse_logcat_issues
from ui_visual_qa.agent import ExplorationAgent
from ui_visual_qa.cli import _build_config_from_args, build_parser
from ui_visual_qa.config import BUILTIN_PROFILES, RunConfig, VlmConfig
from ui_visual_qa.reporter import write_reports
from ui_visual_qa.ui_tree import parse_uiautomator_xml
from ui_visual_qa.visual_qa import VisualQaAnalyzer
from ui_visual_qa.vlm.mock import MockVlmClient
from ui_visual_qa.web import (
    WebClient,
    convert_dom_elements_to_android_xml,
    normalize_web_url,
)
from ui_visual_qa.web_ui import WebUiServer


class _FakeMouse:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def click(self, x: float, y: float) -> None:
        self.events.append(("click", x, y))

    def dblclick(self, x: float, y: float) -> None:
        self.events.append(("dblclick", x, y))

    def move(self, x: float, y: float) -> None:
        self.events.append(("move", x, y))

    def down(self) -> None:
        self.events.append(("down",))

    def up(self) -> None:
        self.events.append(("up",))

    def wheel(self, dx: float, dy: float) -> None:
        self.events.append(("wheel", dx, dy))


class _FakeKeyboard:
    def __init__(self) -> None:
        self.typed: list[str] = []
        self.pressed: list[str] = []

    def type(self, text: str, delay: int = 0) -> None:
        self.typed.append(text)

    def press(self, key: str) -> None:
        self.pressed.append(key)


class _FakePage:
    def __init__(self) -> None:
        self.url = "https://example.com/"
        self.viewport = {"width": 1440, "height": 900}
        self.color_scheme = "light"
        self.mouse = _FakeMouse()
        self.keyboard = _FakeKeyboard()
        self.listeners: dict[str, list] = {}
        self.closed = False
        self.goto_urls: list[str] = []

    def on(self, event: str, handler) -> None:
        self.listeners.setdefault(event, []).append(handler)

    def emit(self, event: str, payload) -> None:
        for fn in self.listeners.get(event, []):
            fn(payload)

    def set_viewport_size(self, vp: dict[str, int]) -> None:
        self.viewport = dict(vp)

    def emulate_media(self, color_scheme: str = "light") -> None:
        self.color_scheme = color_scheme

    def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 30000) -> None:
        self.url = url
        self.goto_urls.append(url)

    def go_back(self, wait_until: str = "domcontentloaded", timeout: int = 10000) -> None:
        self.goto_urls.append("<back>")

    def wait_for_load_state(self, state: str = "networkidle", timeout: int = 3000) -> None:
        return None

    def screenshot(self, path: str, full_page: bool = False) -> None:
        Image.new("RGB", (self.viewport["width"], self.viewport["height"]), (248, 250, 252)).save(
            path, format="PNG"
        )

    def evaluate(self, script: str, arg=None):
        if "overflowPx" in script:
            return {
                "innerWidth": self.viewport["width"],
                "scrollWidth": self.viewport["width"] + 48,
                "overflowPx": 48,
                "brokenImages": ["https://example.com/missing.png"],
                "url": self.url,
            }
        if "getBoundingClientRect" in script:
            return [
                {
                    "tag": "button",
                    "role": "button",
                    "text": "Đăng nhập",
                    "ariaLabel": "",
                    "placeholder": "",
                    "id": "login-btn",
                    "name": "",
                    "inputType": "",
                    "x": 20,
                    "y": 40,
                    "width": 120,
                    "height": 44,
                    "clickable": True,
                    "editable": False,
                    "checkable": False,
                    "scrollable": False,
                },
                {
                    "tag": "input",
                    "role": "",
                    "text": "Tìm kiếm",
                    "ariaLabel": "Tìm kiếm",
                    "placeholder": "Tìm kiếm",
                    "id": "q",
                    "name": "q",
                    "inputType": "text",
                    "x": 160,
                    "y": 40,
                    "width": 240,
                    "height": 40,
                    "clickable": True,
                    "editable": True,
                    "checkable": False,
                    "scrollable": False,
                },
            ]
        return None

    def close(self) -> None:
        self.closed = True


class _FakeContext:
    def __init__(self, page: _FakePage) -> None:
        self.page = page
        self.offline = False
        self.cookies_cleared = False
        self.closed = False

    def new_page(self) -> _FakePage:
        return self.page

    def set_offline(self, value: bool) -> None:
        self.offline = bool(value)

    def clear_cookies(self) -> None:
        self.cookies_cleared = True

    def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    version = "131.0"

    def __init__(self, page: _FakePage) -> None:
        self.page = page
        self.ctx = _FakeContext(page)
        self.closed = False
        self.channels: list[str | None] = []

    def new_context(self, **kwargs) -> _FakeContext:
        return self.ctx

    def close(self) -> None:
        self.closed = True


class _FakePlaywrightCM:
    def __init__(self, browser: _FakeBrowser) -> None:
        self.browser = browser
        self.exited = False
        outer = self

        class _Launcher:
            def launch(self, **kwargs):
                outer.browser.channels.append(kwargs.get("channel"))
                return outer.browser

        self.chromium = _Launcher()
        self.firefox = _Launcher()
        self.webkit = _Launcher()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.exited = True


class TestWebSupport(unittest.TestCase):
    def test_normalize_web_url(self) -> None:
        self.assertEqual(normalize_web_url("https://example.com/app"), "https://example.com/app")
        self.assertEqual(normalize_web_url("localhost:3000"), "http://localhost:3000")
        self.assertEqual(normalize_web_url("127.0.0.1:8080/test"), "http://127.0.0.1:8080/test")
        self.assertEqual(normalize_web_url("staging.example.com"), "https://staging.example.com")
        for bad in ("", "file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi"):
            with self.assertRaises(ValueError):
                normalize_web_url(bad)

    def test_convert_dom_elements_and_parse_xml(self) -> None:
        xml_text = convert_dom_elements_to_android_xml(
            [
                {
                    "tag": "button",
                    "text": "Mua ngay",
                    "x": 10,
                    "y": 20,
                    "width": 100,
                    "height": 48,
                    "clickable": True,
                },
                {
                    "tag": "input",
                    "placeholder": "Email",
                    "inputType": "password",
                    "x": 10,
                    "y": 80,
                    "width": 200,
                    "height": 44,
                    "clickable": True,
                    "editable": True,
                },
            ],
            scale=2.0,
        )
        elements = parse_uiautomator_xml(xml_text, 1440, 900)
        labels = [el.label for el in elements]
        self.assertIn("Mua ngay", labels)
        self.assertIn("Email", labels)
        self.assertEqual(elements[0].bounds, (20, 40, 220, 136))

    def test_parse_web_log_diagnostics(self) -> None:
        raw = "\n".join(
            [
                "[WEB_JS_ERROR] TypeError: Cannot read properties of undefined",
                "[WEB_CONSOLE_ERROR] Failed to hydrate",
                "[WEB_HTTP_ERROR] HTTP 500 https://example.com/api/orders",
                "[WEB_BROKEN_IMAGE] Ảnh không tải được: https://example.com/logo.png",
                "[WEB_HORIZONTAL_OVERFLOW] Tràn ngang 48px tại https://example.com/",
            ]
        )
        findings = parse_logcat_issues(raw)
        kinds = {f.kind for f in findings}
        self.assertEqual(
            kinds,
            {
                "web_js_error",
                "web_console_error",
                "web_http_error",
                "web_broken_image",
                "web_horizontal_overflow",
            },
        )

    def test_web_client_interactions_and_diagnostics(self) -> None:
        page = _FakePage()
        browser = _FakeBrowser(page)
        pw_cm = _FakePlaywrightCM(browser)

        with tempfile.TemporaryDirectory() as tmp:
            shot = Path(tmp) / "web.png"
            with WebClient("localhost:3000", playwright_factory=lambda: pw_cm) as client:
                client.launch_app()
                self.assertEqual(browser.channels[0], "chrome")
                page.emit("pageerror", RuntimeError("Boom JS"))

                class _FakeResp:
                    status = 404
                    url = "https://example.com/missing.js"

                page.emit("response", _FakeResp())
                client.screencap(shot)
                self.assertTrue(shot.exists())
                self.assertEqual(client.get_screen_size(), (1440, 900))
                xml = client.dump_ui_xml()
                self.assertIn("Đăng nhập", xml)

                client.tap(100, 200)
                client.input_text("hello")
                client.scroll("scroll_down", 1440, 900)
                client.set_dark_mode(True)
                client.set_wm_size("390x844")
                client.set_offline(True)
                client.keyevent("back")

                self.assertEqual(page.color_scheme, "dark")
                self.assertEqual(page.viewport, {"width": 390, "height": 844})
                self.assertTrue(browser.ctx.offline)
                self.assertEqual(page.mouse.events[0], ("click", 100.0, 200.0))
                self.assertEqual(page.keyboard.typed, ["hello"])
                self.assertIn("<back>", page.goto_urls)

                info = client.get_device_info()
                self.assertEqual(info.platform, "web")
                self.assertEqual(info.os_label, "Web")

                logs = client.dump_logcat()
                self.assertIn("[WEB_JS_ERROR]", logs)
                self.assertIn("[WEB_HTTP_ERROR]", logs)
                self.assertIn("[WEB_HORIZONTAL_OVERFLOW]", logs)
                self.assertIn("[WEB_BROKEN_IMAGE]", logs)

            self.assertTrue(page.closed)
            self.assertTrue(browser.closed)
            self.assertTrue(pw_cm.exited)

    def test_web_explore_and_report_render_web_label(self) -> None:
        page = _FakePage()
        browser = _FakeBrowser(page)
        pw_cm = _FakePlaywrightCM(browser)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "out"
            client = WebClient("https://example.com", playwright_factory=lambda: pw_cm)
            try:
                cfg = RunConfig(
                    platform="web",
                    web_url="https://example.com",
                    package="example.com",
                    output_dir=out_dir,
                    max_steps=2,
                    step_delay_sec=0.0,
                    test_dark_mode=False,
                    vlm=VlmConfig(provider="mock"),
                )
                vlm = MockVlmClient()
                exp = ExplorationAgent(client, vlm, cfg, sleep_fn=lambda _: None).run_explore()
                audits = VisualQaAnalyzer(vlm, cfg).audit_steps(
                    exp.steps, exp.screen_size, density_dpi=160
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
                self.assertIn("Web ", html)
                self.assertIn("web-desktop", BUILTIN_PROFILES)
                self.assertIn("web-mobile", BUILTIN_PROFILES)
                self.assertIn("web_horizontal_overflow", {f.kind for f in exp.logcat_findings})
            finally:
                client.close()

    def test_cli_url_autodetects_web_platform(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["run", "--url", "localhost:5173", "--provider", "mock", "--full-page", "--show-browser"])
        cfg = _build_config_from_args(args)
        self.assertEqual(cfg.platform, "web")
        self.assertEqual(cfg.web_url, "http://localhost:5173")
        self.assertEqual(cfg.package, "localhost:5173")
        self.assertTrue(cfg.web_full_page)
        self.assertFalse(cfg.web_headless)

    def test_web_ui_platform_options_preserve_os_separation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Android UI offers Android + Web, never iOS
            srv_a = WebUiServer(host="127.0.0.1", port=0, base_output_dir=Path(tmp) / "a", ui_platform="android")
            url_a = srv_a.start_in_background()
            try:
                with urllib.request.urlopen(f"{url_a}/") as resp:
                    html_a = resp.read().decode("utf-8")
                self.assertIn('id="web-section"', html_a)
                self.assertIn('value="web"', html_a)
                self.assertNotIn('<option value="ios"', html_a)
                card2_a = html_a.split('id="apk-section"', 1)[1].split('id="flow-section"', 1)[0]
                self.assertIn(".apk", card2_a)
                self.assertNotIn(".ipa", card2_a)
                self.assertNotIn("Bundle ID", card2_a)
                with urllib.request.urlopen(f"{url_a}/api/state") as resp:
                    st = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("web_env", st["env"])
            finally:
                srv_a.shutdown()

            # iOS UI offers iOS + Web, never Android
            srv_i = WebUiServer(host="127.0.0.1", port=0, base_output_dir=Path(tmp) / "i", ui_platform="ios")
            url_i = srv_i.start_in_background()
            try:
                with urllib.request.urlopen(f"{url_i}/") as resp:
                    html_i = resp.read().decode("utf-8")
                self.assertIn('id="web-section"', html_i)
                self.assertIn('value="web"', html_i)
                self.assertNotIn('<option value="android"', html_i)
                card2_i = html_i.split('id="apk-section"', 1)[1].split('id="flow-section"', 1)[0]
                self.assertIn(".ipa", card2_i)
                self.assertNotIn(".apk", card2_i)
                self.assertNotIn("Package name", card2_i)
            finally:
                srv_i.shutdown()

            # Android upload still rejects .ipa
            srv_a2 = WebUiServer(host="127.0.0.1", port=0, base_output_dir=Path(tmp) / "a2", ui_platform="android")
            url_a2 = srv_a2.start_in_background()
            try:
                req = urllib.request.Request(
                    f"{url_a2}/api/upload-apk",
                    data=b"PK\x03\x04",
                    headers={"X-VQA-Token": srv_a2.csrf_token, "X-Filename": "Bad.ipa"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req)
                self.assertEqual(ctx.exception.code, 400)
            finally:
                srv_a2.shutdown()

    def test_web_ui_scope_card_groups_and_checklist_titles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = WebUiServer(host="127.0.0.1", port=0, base_output_dir=Path(tmp), ui_platform="android")
            url = srv.start_in_background()
            try:
                with urllib.request.urlopen(f"{url}/") as resp:
                    html = resp.read().decode("utf-8")
                # Strategy & Mission comes first in run mode; Quality Gate, Assertions, and Mobile Device Options are independent
                self.assertIn('id="quality-gate-card"', html)
                self.assertIn('id="strategy-card"', html)
                self.assertIn('id="assertions-card"', html)
                self.assertIn('id="device-opts-card"', html)
                self.assertIn('id="scenarios-wrap"', html)
                self.assertLess(html.index('id="strategy-card"'), html.index('id="quality-gate-card"'))
                self.assertLess(html.index('id="quality-gate-card"'), html.index('id="assertions-card"'))

                with urllib.request.urlopen(f"{url}/api/state") as resp:
                    st = json.loads(resp.read().decode("utf-8"))
                self.assertIn("mission_presets", st)
                for plat in ("android", "ios", "web"):
                    self.assertIn("deep", st["mission_presets"][plat])
                    self.assertIn("overlays", st["mission_presets"][plat])
                chks = st["checklists"]
                names = {c["filename"] for c in chks}
                self.assertTrue(
                    {"default.md", "web_responsive.md", "figma_fidelity.md", "forms_and_data.md", "webview_mobile.md"}.issubset(names)
                )
                for c in chks:
                    self.assertTrue(c.get("title"), f"Missing title for {c['filename']}")
            finally:
                srv.shutdown()


if __name__ == "__main__":
    unittest.main()
