"""Unit tests for profiles, JSON config loading, CLI override precedence, multi-checklist, and quality gate."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from android_visual_qa.adb import LogcatFinding
from android_visual_qa.cli import _build_config_from_args, build_parser
from android_visual_qa.config import BUILTIN_PROFILES, parse_profile_spec
from android_visual_qa.visual_qa import (
    ScreenAuditResult,
    VisualIssue,
    evaluate_quality_gate,
    load_checklists,
)


class TestConfigAndProfiles(unittest.TestCase):
    def test_builtin_profiles_and_inline_parser(self) -> None:
        self.assertIn("dark", BUILTIN_PROFILES)
        self.assertIn("large-font", BUILTIN_PROFILES)
        self.assertIn("compact", BUILTIN_PROFILES)
        self.assertIn("landscape", BUILTIN_PROFILES)
        self.assertIn("offline", BUILTIN_PROFILES)

        p = parse_profile_spec("custom:dark=1,font=1.4,size=720x1280,dpi=320,orient=landscape,offline=1")
        self.assertEqual(p.name, "custom")
        self.assertTrue(p.dark_mode)
        self.assertEqual(p.font_scale, 1.4)
        self.assertEqual(p.wm_size, "720x1280")
        self.assertEqual(p.density, 320)
        self.assertEqual(p.orientation, "landscape")
        self.assertTrue(p.offline)

        with self.assertRaises(ValueError):
            parse_profile_spec("nonexistent-preset")

    def test_json_config_with_cli_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "qa.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "package": "com.test.fromjson",
                        "strategy": "deep",
                        "max_steps": 25,
                        "matrix": ["light", "dark", "large-font"],
                        "fail_on": "high",
                        "checklists": ["checklists/default.md", "checklists/accessibility.md"],
                    }
                ),
                encoding="utf-8",
            )
            parser = build_parser()
            args = parser.parse_args(
                [
                    "run",
                    "--config",
                    str(cfg_file),
                    "--max-steps",
                    "7",
                    "--checklist",
                    "checklists/strict_release.md",
                    "--provider",
                    "mock",
                ]
            )
            cfg = _build_config_from_args(args)
            self.assertEqual(cfg.package, "com.test.fromjson")
            self.assertEqual(cfg.strategy, "deep")
            self.assertEqual(cfg.max_steps, 7)  # CLI overrides JSON
            self.assertEqual([p.name for p in cfg.matrix_profiles], ["light", "dark", "large-font"])
            self.assertEqual(cfg.fail_on, "high")
            self.assertEqual(cfg.resolved_checklists(), [Path("checklists/strict_release.md")])

    def test_load_multiple_checklists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            c1 = Path(tmp) / "a.md"
            c2 = Path(tmp) / "b.md"
            c1.write_text("# Checklist A\nRule A", encoding="utf-8")
            c2.write_text("# Checklist B\nRule B", encoding="utf-8")
            merged = load_checklists([c1, c2])
            self.assertIn("Rule A", merged)
            self.assertIn("Rule B", merged)
            self.assertIn("a.md", merged)
            self.assertIn("b.md", merged)

    def test_quality_gate_thresholds_and_fatal_logcat(self) -> None:
        audit_med = ScreenAuditResult(
            screen_id="s1",
            screen_name="Home",
            theme="light",
            step_index=1,
            screenshot_path=Path("x.png"),
            issues=[VisualIssue(severity="medium", category="spacing", title="gap", description="")],
        )
        ok_none, _ = evaluate_quality_gate([audit_med], [], "none")
        self.assertTrue(ok_none)

        ok_high, _ = evaluate_quality_gate([audit_med], [], "high")
        self.assertTrue(ok_high)

        fail_med, msg_med = evaluate_quality_gate([audit_med], [], "medium")
        self.assertFalse(fail_med)
        self.assertIn("MEDIUM", msg_med)

        crash = LogcatFinding(kind="native_crash", summary="SIGSEGV", snippet="...")
        fail_crash, msg_crash = evaluate_quality_gate([], [crash], "critical")
        self.assertFalse(fail_crash)
        self.assertIn("native_crash", msg_crash)


if __name__ == "__main__":
    unittest.main()
