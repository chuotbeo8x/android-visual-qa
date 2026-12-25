"""Tests for the 6 enterprise QA capabilities across mobile and web."""

from __future__ import annotations

import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from mobile_visual_qa.adb import LogcatFinding, PerfSnapshot, parse_logcat_issues
from mobile_visual_qa.agent import (
    ExplorationAgent,
    ExplorationResult,
    FlowStep,
    build_explore_system_prompt,
    resolve_self_healing_target,
)
from mobile_visual_qa.cli import _build_config_from_args, build_parser
from mobile_visual_qa.config import RunConfig, VlmConfig, default_mission_for_platform
from mobile_visual_qa.detectors import (
    DetectorConfig,
    compare_with_baseline,
    compute_perceptual_ssim,
    detect_contrast_issues,
    parse_ignore_regions,
    wcag_contrast_ratio,
)
from mobile_visual_qa.reporter import write_reports
from mobile_visual_qa.ui_tree import UIElement
from mobile_visual_qa.visual_qa import (
    ScreenAuditResult,
    VisualIssue,
    VisualQaAnalyzer,
    build_figma_qa_system_prompt,
    build_qa_system_prompt,
    evaluate_quality_gate,
    filter_ignored_issues,
    load_ignore_rules,
)
from mobile_visual_qa.vlm import MockVlmClient
from mobile_visual_qa.web import WebClient, WebLoginManager
from mobile_visual_qa.web_ui import WebUiServer, _build_run_config_from_payload


class _FakePage:
    def __init__(self, vitals: dict[str, Any] | None = None) -> None:
        self.url = "http://localhost:8080/"
        self._vitals = vitals or {
            "lcpMs": 1240.5,
            "clsScore": 0.22,
            "fcpMs": 420.0,
            "ttfbMs": 35.2,
            "jsHeapMb": 14.55,
        }
        self.saved_state: Path | None = None

    def goto(self, url: str, **kwargs: Any) -> None:
        self.url = url

    def evaluate(self, script: str, arg: Any = None) -> Any:
        if "lcpMs" in script or "__mvqaVitals" in script:
            return dict(self._vitals)
        return None

    def close(self) -> None:
        pass


class _FakeTracing:
    def __init__(self) -> None:
        self.started = False
        self.saved_to: Path | None = None

    def start(self, **kwargs: Any) -> None:
        self.started = True

    def stop(self, path: str | None = None) -> None:
        if path:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"PK\x03\x04fake-trace-zip")
            self.saved_to = p
        self.started = False


class _FakeContext:
    def __init__(self, page: _FakePage) -> None:
        self._page = page
        self.tracing = _FakeTracing()
        self.init_scripts: list[str] = []

    def add_init_script(self, script: str) -> None:
        self.init_scripts.append(script)

    def new_page(self) -> _FakePage:
        return self._page

    def storage_state(self, path: str | None = None) -> dict[str, Any]:
        if path:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"cookies": [{"name": "sid", "value": "abc"}], "origins": []}), encoding="utf-8")
            self._page.saved_state = p
        return {"cookies": [], "origins": []}

    def close(self) -> None:
        pass


class _FakeBrowser:
    def __init__(self, ctx: _FakeContext) -> None:
        self._ctx = ctx
        self.version = "131.0.0.0"

    def new_context(self, **kwargs: Any) -> _FakeContext:
        return self._ctx

    def close(self) -> None:
        pass


class _FakeChromium:
    def __init__(self, browser: _FakeBrowser) -> None:
        self._browser = browser

    def launch(self, **kwargs: Any) -> _FakeBrowser:
        return self._browser


class _FakePwCm:
    def __init__(self, ctx: _FakeContext) -> None:
        self.chromium = _FakeChromium(_FakeBrowser(ctx))

    def __enter__(self) -> _FakePwCm:
        return self

    def __exit__(self, *args: Any) -> None:
        pass


class _ReplayDevice:
    """Fake device whose button shifts position on smaller mobile viewport."""

    def __init__(self, screen_size: tuple[int, int]) -> None:
        self.screen_size = screen_size
        self.taps: list[tuple[int, int]] = []
        self.logs = ""

    def clear_logcat(self) -> None:
        self.logs = ""

    def dump_logcat(self, max_lines: int = 2000) -> str:
        return self.logs

    def launch_app(self, package: str = "", activity: str = "") -> None:
        pass

    def force_stop(self, package: str = "") -> None:
        pass

    def clear_app_data(self, package: str = "") -> None:
        pass

    def get_current_package(self) -> str:
        return "example.test"

    def get_screen_size(self) -> tuple[int, int]:
        return self.screen_size

    def get_device_info(self) -> Any:
        return None

    def get_perf_snapshot(self, package: str = "") -> PerfSnapshot:
        return PerfSnapshot()

    def set_dark_mode(self, enabled: bool) -> None:
        pass

    def set_wm_size(self, size: str | None) -> None:
        pass

    def set_density(self, density: int | None) -> None:
        pass

    def set_font_scale(self, scale: float | None) -> None:
        pass

    def set_orientation(self, orientation: str) -> None:
        pass

    def set_offline(self, offline: bool) -> None:
        pass

    def set_animations_enabled(self, enabled: bool) -> None:
        pass

    def set_stay_awake(self, enabled: bool) -> None:
        pass

    def ensure_screen_awake(self) -> None:
        pass

    def screencap(self, dest_path: Path) -> Path:
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", self.screen_size, (255, 255, 255)).save(dest)
        return dest

    def dump_ui_xml(self, retries: int = 2) -> str:
        # On 390x844 the button moved to bottom center (195, 760) instead of desktop (1200, 120).
        return (
            '<hierarchy rotation="0">'
            '<node class="android.widget.Button" text="Tiếp tục" content-desc="Tiếp tục" '
            'resource-id="go-next" bounds="[120,730][270,790]" clickable="true" />'
            "</hierarchy>"
        )

    def tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))

    def keyevent(self, key: str | int) -> None:
        pass

    def scroll(self, direction: str, w: int, h: int) -> tuple[int, int, int, int]:
        return (w // 2, int(h * 0.7), w // 2, int(h * 0.3))


class TestEnterpriseQa(unittest.TestCase):
    # 1. Self-healing semantic replay
    def test_flow_step_roundtrip_and_self_healing_resolution(self) -> None:
        fs = FlowStep(
            action_type="tap",
            x=1200,
            y=120,
            target_label="Tiếp tục",
            target_resource_id="go-next",
            target_class="android.widget.Button",
            x_norm=833,
            y_norm=133,
        )
        restored = FlowStep.from_dict(fs.to_dict())
        self.assertEqual(restored.target_resource_id, "go-next")
        self.assertEqual(restored.target_label, "Tiếp tục")
        self.assertEqual(restored.x_norm, 833)

        # Match by resource_id even when label differs
        el_id = UIElement(
            element_id=1,
            label="Continue",
            class_name="android.widget.Button",
            text="Continue",
            content_desc="",
            resource_id="go-next",
            bounds=(120, 730, 270, 790),
            clickable=True,
        )
        x, y, mode = resolve_self_healing_target(restored, [el_id], (390, 844))
        self.assertEqual((x, y, mode), (195, 760, "healed_id"))

        # Exact label fallback when no resource_id matches
        fs_label = FlowStep(action_type="tap", x=100, y=100, target_label="Lưu cài đặt")
        el_lbl = UIElement(
            element_id=2,
            label="Lưu cài đặt",
            class_name="android.widget.Button",
            text="Lưu cài đặt",
            content_desc="",
            resource_id="btn-other",
            bounds=(50, 500, 250, 560),
            clickable=True,
        )
        self.assertEqual(resolve_self_healing_target(fs_label, [el_lbl], (390, 844)), (150, 530, "healed_label"))

        # Fuzzy label fallback
        fs_fuzzy = FlowStep(action_type="tap", x=100, y=100, target_label="Thanh toán nhanh")
        el_fuz = UIElement(
            element_id=3,
            label="Thanh toán",
            class_name="android.widget.Button",
            text="Thanh toán",
            content_desc="",
            resource_id="",
            bounds=(40, 600, 200, 660),
            clickable=True,
        )
        self.assertEqual(resolve_self_healing_target(fs_fuzzy, [el_fuz], (390, 844)), (120, 630, "healed_fuzzy"))

        # Normalized coordinate fallback when no elements match
        fs_norm = FlowStep(action_type="tap", x=1440, y=900, x_norm=500, y_norm=500)
        self.assertEqual(resolve_self_healing_target(fs_norm, [], (390, 844)), (195, 422, "scaled_norm"))

    def test_agent_replay_heals_target_across_viewports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            flow_file = tmp_path / "recorded_flow.json"
            flow_file.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "package": "example.test",
                        "screen_size": [1440, 900],
                        "steps": [
                            {
                                "action_type": "tap",
                                "x": 1200,
                                "y": 120,
                                "target_label": "Tiếp tục",
                                "target_resource_id": "go-next",
                                "x_norm": 833,
                                "y_norm": 133,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            dev = _ReplayDevice((390, 844))
            cfg = RunConfig(
                platform="web",
                web_url="http://localhost:8080",
                package="example.test",
                output_dir=tmp_path / "out",
                step_delay_sec=0.0,
                test_dark_mode=False,
                vlm=VlmConfig(provider="mock"),
            )
            agent = ExplorationAgent(dev, MockVlmClient(), cfg)
            res = agent.run_replay(flow_file)
            self.assertEqual(dev.taps, [(195, 760)])
            self.assertTrue(any("healed_id" in s.reason for s in res.steps))

    # 2. False-positive reduction: ignore_regions, SSIM, .vqa-ignore.json
    def test_ignore_regions_and_perceptual_ssim(self) -> None:
        regions = parse_ignore_regions("0,0,100,1000; 900,0,1000,1000")
        self.assertEqual(regions, [(0, 0, 100, 1000), (900, 0, 1000, 1000)])

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            base_img = Image.new("RGB", (200, 200), (240, 240, 240))
            cur_masked = base_img.copy()
            # Draw a loud red banner strictly inside the top ignore region (0..20px = 0..100/1000)
            ImageDraw.Draw(cur_masked).rectangle([0, 0, 199, 18], fill=(220, 30, 30))

            self.assertAlmostEqual(compute_perceptual_ssim(base_img, base_img), 1.0, places=4)
            self.assertLess(compute_perceptual_ssim(cur_masked, base_img), 0.98)
            self.assertAlmostEqual(
                compute_perceptual_ssim(cur_masked, base_img, mask_boxes_px=[(0, 0, 200, 20)]),
                1.0,
                places=4,
            )

            base_p = t / "base.png"
            cur_p = t / "cur.png"
            diff_p = t / "diff.png"
            base_img.save(base_p)
            cur_masked.save(cur_p)

            ratio_masked, _, issue_masked = compare_with_baseline(
                cur_p, base_p, diff_p, threshold=0.01, ignore_regions=[(0, 0, 100, 1000)]
            )
            self.assertEqual(ratio_masked, 0.0)
            self.assertIsNone(issue_masked)

            # Without masking, the banner should trigger a diff issue with SSIM reported.
            ratio_raw, out_diff, issue_raw = compare_with_baseline(cur_p, base_p, diff_p, threshold=0.01)
            self.assertGreater(ratio_raw, 0.05)
            self.assertIsNotNone(out_diff)
            self.assertIsNotNone(issue_raw)
            assert issue_raw is not None
            self.assertIn("SSIM=", issue_raw.description)

            # Subtle sub-pixel antialiasing shift should be suppressed when SSIM >= 0.995
            cur_aa = base_img.copy()
            px = cur_aa.load()
            assert px is not None
            for x in range(0, 80, 4):
                px[x, 100] = (224, 224, 224)
            cur_aa_p = t / "cur_aa.png"
            cur_aa.save(cur_aa_p)
            _, _, issue_aa = compare_with_baseline(cur_aa_p, base_p, diff_p, threshold=0.0001)
            self.assertIsNone(issue_aa)

    def test_ignore_rules_filter_and_quality_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ignore_path = Path(tmp) / ".vqa-ignore.json"
            ignore_path.write_text(
                json.dumps(
                    {
                        "rules": [
                            {"title_contains": "known banner", "category": "layout"},
                            {"source": "pixel", "profile": "offline"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            rules = load_ignore_rules(ignore_path)
            self.assertEqual(len(rules), 2)
            issues = [
                VisualIssue("critical", "layout", "Known banner shift", "desc", "fix", source="diff"),
                VisualIssue("low", "spacing", "Minor padding", "desc", "fix", source="vlm"),
            ]
            kept, ignored = filter_ignored_issues(
                issues, screen_name="Home", profile_name="light", rules=rules
            )
            self.assertEqual(len(kept), 1)
            self.assertEqual(len(ignored), 1)
            audit = ScreenAuditResult(
                screen_id="s1",
                profile_name="light",
                screen_name="Home",
                theme="light",
                step_index=1,
                screenshot_path=Path(tmp) / "a.png",
                annotated_path=None,
                overall_status="pass",
                issues=kept,
                ignored_issues_count=len(ignored),
            )
            passed, _ = evaluate_quality_gate([audit], [], "critical")
            self.assertTrue(passed)

    # 3. Deterministic WCAG 2.2 AA contrast & Web a11y log parsing
    def test_wcag_contrast_and_web_a11y_logs(self) -> None:
        self.assertAlmostEqual(wcag_contrast_ratio((0, 0, 0), (255, 255, 255)), 21.0, places=2)
        self.assertLess(wcag_contrast_ratio((180, 180, 180), (255, 255, 255)), 2.2)

        with tempfile.TemporaryDirectory() as tmp:
            img_p = Path(tmp) / "low_contrast.png"
            img = Image.new("RGB", (300, 300), (255, 255, 255))
            # Draw low-contrast light gray text bar inside element bounds.
            ImageDraw.Draw(img).rectangle([40, 40, 180, 70], fill=(195, 195, 195))
            img.save(img_p)
            el = UIElement(
                element_id=1,
                label="Gửi ngay",
                class_name="android.widget.TextView",
                text="Gửi ngay",
                content_desc="",
                resource_id="lbl",
                bounds=(20, 20, 220, 90),
            )
            found = detect_contrast_issues(
                img_p, [el], (300, 300), DetectorConfig(enabled=True, check_contrast=True, min_contrast_ratio=3.0)
            )
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].category, "contrast")

        logs = "\n".join(
            [
                '[WEB_A11Y_CONTRAST] Tương phản thấp: "Nhãn mờ" ratio=1.90:1',
                "[WEB_A11Y_VIOLATION] Thiếu thuộc tính lang trên thẻ <html>",
                "[WEB_CLS_SHIFT] Cumulative Layout Shift cao: CLS=0.250",
            ]
        )
        findings = parse_logcat_issues(logs)
        kinds = {f.kind for f in findings}
        self.assertIn("web_a11y_contrast", kinds)
        self.assertIn("web_a11y_violation", kinds)
        self.assertIn("web_cls_shift", kinds)

    # 4. Core Web Vitals, Playwright Trace, and report rendering
    def test_web_vitals_trace_and_report_rendering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fake_page = _FakePage()
            fake_ctx = _FakeContext(fake_page)
            client = WebClient(
                "http://localhost:8080",
                trace_enabled=True,
                mask_selectors=[".clock"],
                playwright_factory=lambda: _FakePwCm(fake_ctx),
            )
            client._ensure_started()
            self.assertTrue(fake_ctx.tracing.started)
            self.assertEqual(len(fake_ctx.init_scripts), 1)

            perf = client.get_perf_snapshot()
            self.assertEqual(perf.lcp_ms, 1240.5)
            self.assertEqual(perf.cls_score, 0.22)
            self.assertEqual(perf.fcp_ms, 420.0)
            self.assertEqual(perf.ttfb_ms, 35.2)
            self.assertEqual(perf.js_heap_mb, 14.55)
            self.assertIn("[WEB_CLS_SHIFT]", client.dump_logcat())

            trace_p = client.save_trace(t / "trace.zip")
            self.assertIsNotNone(trace_p)
            assert trace_p is not None
            self.assertTrue(trace_p.exists())
            client.close()

            cfg = RunConfig(
                platform="web",
                web_url="http://localhost:8080",
                package="localhost:8080",
                output_dir=t,
                vlm=VlmConfig(provider="mock"),
            )
            exp = ExplorationResult(
                mode="explore",
                package="localhost:8080",
                screen_size=(1440, 900),
                steps=[],
                flow_steps=[],
                logcat_findings=[LogcatFinding("web_cls_shift", "CLS cao", "CLS=0.22")],
                unique_screens=1,
                stop_reason="done",
                perf=perf,
                trace_path=trace_p,
            )
            audit = ScreenAuditResult(
                screen_id="w1",
                profile_name="web-desktop",
                screen_name="Home",
                theme="light",
                step_index=1,
                screenshot_path=t / "missing.png",
                annotated_path=None,
                overall_status="warning",
                issues=[],
                ignored_issues_count=2,
            )
            written = write_reports(t, cfg, exp, [audit], exp.logcat_findings)
            html_txt = written["html"].read_text(encoding="utf-8")
            md_txt = written["markdown"].read_text(encoding="utf-8")
            sess = json.loads(written["session"].read_text(encoding="utf-8"))

            self.assertIn("LCP:", html_txt)
            self.assertIn("CLS:", html_txt)
            self.assertIn("trace.zip", html_txt)
            self.assertIn("Bỏ qua: <strong>2</strong>", html_txt)
            self.assertIn("Lỗi kỹ thuật Web", html_txt)
            self.assertIn("playwright show-trace trace.zip", md_txt)
            self.assertEqual(sess["stats"]["ignored_issues"], 2)
            self.assertEqual(sess["exploration"]["trace_path"], "trace.zip")

    # 5. Interactive Web Login Manager & CSRF-protected endpoints
    def test_web_login_manager_and_server_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            fake_page = _FakePage()
            fake_ctx = _FakeContext(fake_page)
            mgr = WebLoginManager(playwright_factory=lambda: _FakePwCm(fake_ctx))
            info = mgr.start("http://localhost:8080/login", save_path=t / "session.json")
            self.assertTrue(info["active"])
            saved = mgr.save()
            self.assertTrue(saved.exists())
            self.assertFalse(mgr.status()["active"])
            mgr.cancel()

            server = WebUiServer(host="127.0.0.1", port=0, base_output_dir=t / "out", ui_platform="android")
            server.web_login = mgr
            url = server.start_in_background()
            try:
                # /api/state should expose platform-specific default_missions
                with urllib.request.urlopen(f"{url}/api/state", timeout=5) as resp:
                    state = json.loads(resp.read().decode("utf-8"))
                dm = state.get("default_missions") or {}
                self.assertEqual(set(dm.keys()), {"android", "ios", "web"})
                self.assertIn("website", dm["web"].lower())
                self.assertIn("iOS", dm["ios"])
                self.assertNotEqual(dm["android"], dm["web"])

                # CSRF check must block unauthenticated POST.
                req_no_csrf = urllib.request.Request(
                    f"{url}/api/web/login-start",
                    data=json.dumps({"url": "http://localhost:8080"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_err:
                    urllib.request.urlopen(req_no_csrf, timeout=5)
                self.assertEqual(ctx_err.exception.code, 403)

                def _post(path: str, body: dict[str, Any]) -> dict[str, Any]:
                    req = urllib.request.Request(
                        f"{url}{path}",
                        data=json.dumps(body).encode("utf-8"),
                        headers={"Content-Type": "application/json", "X-VQA-Token": server.csrf_token},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                started = _post("/api/web/login-start", {"url": "http://localhost:8080", "filename": "auth.json"})
                self.assertTrue(started["active"])
                saved_resp = _post("/api/web/login-save", {})
                self.assertTrue(Path(saved_resp["path"]).exists())
                cancelled = _post("/api/web/login-cancel", {})
                self.assertFalse(cancelled["active"])
            finally:
                server.shutdown()

    # 6. Platform-aware prompts, smoke assertions, CLI flags & Web UI payload
    def test_platform_prompts_assertions_and_cli_flags(self) -> None:
        self.assertIn("web / responsive", build_explore_system_prompt("web").lower())
        self.assertIn("chuyên gia Visual QA", build_qa_system_prompt("web"))
        self.assertIn("chuyên gia Visual QA", build_figma_qa_system_prompt("ios"))
        self.assertIn("website", default_mission_for_platform("web").lower())
        self.assertIn("iOS", default_mission_for_platform("ios"))

        parser = build_parser()
        args = parser.parse_args(
            [
                "run",
                "--url",
                "https://example.com",
                "--web-trace",
                "--mask-selector",
                ".ad",
                "--ignore-region",
                "0,0,50,1000",
                "--ignore-file",
                ".vqa-ignore.json",
                "--expect-text",
                "Chào mừng",
                "--forbid-text",
                "500 Internal Error",
            ]
        )
        cfg = _build_config_from_args(args)
        self.assertTrue(cfg.web_trace)
        self.assertEqual(cfg.mask_selectors, [".ad"])
        self.assertEqual(cfg.detectors.ignore_regions, [(0, 0, 50, 1000)])
        self.assertEqual(cfg.ignore_file, Path(".vqa-ignore.json"))
        self.assertEqual(cfg.expect_texts, ["Chào mừng"])
        self.assertEqual(cfg.forbid_texts, ["500 Internal Error"])

        login_args = parser.parse_args(["web-login", "--url", "https://example.com", "--output", "s.json"])
        self.assertEqual(login_args.command, "web-login")
        self.assertEqual(login_args.output, Path("s.json"))

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            shot = t / "s1.png"
            Image.new("RGB", (300, 300), (255, 255, 255)).save(shot)
            qa_cfg = RunConfig(
                platform="web",
                web_url="https://example.com",
                output_dir=t,
                expect_texts=["Nội dung bắt buộc"],
                forbid_texts=["undefined"],
                vlm=VlmConfig(provider="mock"),
            )
            analyzer = VisualQaAnalyzer(MockVlmClient(), qa_cfg)
            from mobile_visual_qa.agent import StepRecord

            step = StepRecord(
                step_index=1,
                profile_name="web-desktop",
                theme="light",
                screen_name="Home",
                screen_signature="sig1",
                current_package="example.com",
                action="open",
                reason="init",
                status="ok",
                screenshot_path=shot,
                som_path=None,
                elements_count=0,
                raw_xml='<node text="Oops undefined error" />',
                elements=[],
            )
            audits = analyzer.audit_steps([step], (300, 300))
            titles = " | ".join(i.title for i in audits[0].issues)
            self.assertIn("Xuất hiện chữ bị cấm", titles)
            self.assertIn("Thiếu nội dung bắt buộc", titles)

            ui_cfg, _, _ = _build_run_config_from_payload(
                {
                    "mode": "run",
                    "platform": "web",
                    "web_url": "https://example.com",
                    "web_trace": True,
                    "mask_selectors": ".banner, .clock",
                    "ignore_regions": "0,0,60,1000; 940,0,1000,1000",
                    "ignore_file": ".vqa-ignore.json",
                    "expect_texts": "Trang chủ",
                    "forbid_texts": "500 Error",
                },
                t,
            )
            self.assertTrue(ui_cfg.web_trace)
            self.assertEqual(ui_cfg.mask_selectors, [".banner", ".clock"])
            self.assertEqual(ui_cfg.detectors.ignore_regions, [(0, 0, 60, 1000), (940, 0, 1000, 1000)])
            self.assertEqual(ui_cfg.expect_texts, ["Trang chủ"])
            self.assertEqual(ui_cfg.forbid_texts, ["500 Error"])


if __name__ == "__main__":
    unittest.main()
