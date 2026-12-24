"""Unit tests for Pillow image annotations and HTML/Markdown/JSON reporter."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from android_visual_qa.adb import LogcatFinding
from android_visual_qa.agent import ExplorationResult, FlowStep, StepRecord
from android_visual_qa.annotator import (
    compute_image_dhash,
    draw_issue_annotations,
    draw_set_of_mark,
    normalize_bbox,
)
from android_visual_qa.config import RunConfig, VlmConfig
from android_visual_qa.reporter import write_reports
from android_visual_qa.ui_tree import UIElement
from android_visual_qa.visual_qa import ScreenAuditResult, VisualIssue


class TestReporterAndAnnotator(unittest.TestCase):
    def test_normalize_bbox_clamps_and_rejects_invalid(self) -> None:
        self.assertEqual(normalize_bbox([-10, 50, 1200, 900]), (0, 50, 1000, 900))
        self.assertIsNone(normalize_bbox([500, 100, 200, 900]))
        self.assertIsNone(normalize_bbox([1, 2]))

    def test_draw_som_and_issue_annotations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base.png"
            Image.new("RGB", (400, 800), (245, 245, 245)).save(base, format="PNG")
            dhash = compute_image_dhash(base)
            self.assertTrue(dhash)

            el = UIElement(
                element_id=1,
                label="Bắt đầu",
                text="Bắt đầu",
                content_desc="",
                resource_id="",
                class_name="android.widget.Button",
                bounds=(40, 600, 360, 700),
                clickable=True,
            )
            som_path = draw_set_of_mark(base, [el], Path(tmp) / "som.png")
            self.assertTrue(som_path.exists())
            self.assertGreater(som_path.stat().st_size, 0)

            ann_path = draw_issue_annotations(
                base,
                [{"severity": "high", "bbox": [100, 50, 250, 950]}],
                Path(tmp) / "ann.png",
            )
            self.assertTrue(ann_path.exists())
            self.assertNotEqual(base.read_bytes(), ann_path.read_bytes())

    def test_write_reports_outputs_and_html_escaping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "report_out"
            shot = out_dir / "screenshots" / "step_01_light.png"
            ann = out_dir / "annotated" / "screen_01_light_annotated.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            ann.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (300, 600), (255, 255, 255)).save(shot, format="PNG")
            Image.new("RGB", (300, 600), (255, 240, 240)).save(ann, format="PNG")

            cfg = RunConfig(
                output_dir=out_dir,
                vlm=VlmConfig(provider="gemini", model="gemini-2.5-flash", api_key="SUPER_SECRET_KEY"),
            )
            step = StepRecord(
                step_index=1,
                theme="light",
                screen_name="Hôm nay",
                screen_signature="abc123",
                current_package="com.giaky.familyhub",
                screenshot_path=shot,
                som_path=None,
                elements_count=3,
                action="tap #1",
                reason="test",
            )
            exploration = ExplorationResult(
                mode="explore",
                package="com.giaky.familyhub",
                screen_size=(1080, 2400),
                steps=[step],
                flow_steps=[FlowStep(action_type="tap", x=100, y=200)],
                unique_screens=1,
                stop_reason="vlm_done",
            )
            audit = ScreenAuditResult(
                screen_id="screen_01_light",
                screen_name="<script>alert(1)</script>",
                theme="light",
                step_index=1,
                screenshot_path=shot,
                annotated_path=ann,
                overall_status="fail",
                screen_summary="Có lỗi đè chữ.",
                issues=[
                    VisualIssue(
                        severity="high",
                        category="overlap",
                        title="Đè chữ <tag>",
                        description="Chữ đè lên nút.",
                        bbox=(100, 50, 200, 900),
                    )
                ],
            )
            logcat_findings = [
                LogcatFinding(
                    kind="crash",
                    summary="NullPointerException <bad>",
                    snippet="FATAL EXCEPTION: main\n<bad>",
                )
            ]

            written = write_reports(
                out_dir,
                cfg,
                exploration,
                [audit],
                logcat_findings,
                gate_passed=False,
                gate_message="Có 1 lỗi HIGH.",
            )
            self.assertEqual(set(written.keys()), {"session", "flow", "junit", "markdown", "html"})

            import xml.etree.ElementTree as ET

            junit_root = ET.fromstring(written["junit"].read_text(encoding="utf-8"))
            self.assertEqual(junit_root.tag, "testsuite")
            self.assertEqual(junit_root.attrib["failures"], "2")  # 1 failed screen + 1 fatal crash

            html_text = written["html"].read_text(encoding="utf-8")
            self.assertNotIn("<script>alert(1)</script>", html_text)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_text)
            self.assertNotIn("SUPER_SECRET_KEY", html_text)
            self.assertIn("screenshots/step_01_light.png", html_text)
            self.assertIn("annotated/screen_01_light_annotated.png", html_text)
            self.assertIn("GATE FAIL", html_text)
            self.assertIn("src-vlm", html_text)

            session_data = json.loads(written["session"].read_text(encoding="utf-8"))
            self.assertNotIn("SUPER_SECRET_KEY", json.dumps(session_data))
            self.assertEqual(session_data["stats"]["high"], 1)
            self.assertEqual(session_data["stats"]["logcat_findings"], 1)
            self.assertFalse(session_data["quality_gate"]["passed"])


if __name__ == "__main__":
    unittest.main()
