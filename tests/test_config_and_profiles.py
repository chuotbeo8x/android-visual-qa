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

    def test_init_config_presets_and_extra_rules(self) -> None:
        import contextlib
        import io

        from android_visual_qa.cli import _cmd_init_config
        from android_visual_qa.config import RunConfig, VlmConfig
        from android_visual_qa.visual_qa import VisualQaAnalyzer
        from android_visual_qa.vlm.mock import MockVlmClient

        with tempfile.TemporaryDirectory() as tmp:
            std_out = Path(tmp) / "std.json"
            full_out = Path(tmp) / "full.json"
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(_cmd_init_config(std_out, "standard"), 0)
                self.assertEqual(_cmd_init_config(full_out, "full_matrix"), 0)
            std_data = json.loads(std_out.read_text(encoding="utf-8"))
            full_data = json.loads(full_out.read_text(encoding="utf-8"))
            self.assertEqual(std_data["package"], "com.example.app")
            self.assertIn("checklists/default.md", std_data["checklists"])
            self.assertIn("compact", full_data["matrix"])

            cfg = RunConfig(
                vlm=VlmConfig(provider="mock"),
                extra_checklist_rules="- Kiểm tra nút Thanh toán luôn rõ ràng.",
            )
            analyzer = VisualQaAnalyzer(MockVlmClient(), cfg)
            self.assertIn("Quy tắc bổ sung riêng", analyzer.checklist_text)
            self.assertIn("Kiểm tra nút Thanh toán", analyzer.checklist_text)

    def test_no_legacy_app_specific_references_in_repo_sources(self) -> None:
        import re

        root = Path(__file__).resolve().parent.parent
        # Assemble patterns dynamically so this test file itself stays clean.
        banned = re.compile(
            "|".join(
                [
                    "family" + ".?hub",
                    "gia" + "ky",
                    "gia" + r"\s+" + "ký",
                    "hub" + "spacing",
                    "hub" + "buttonlabel",
                ]
            ),
            re.IGNORECASE,
        )
        for folder in ("android_visual_qa", "checklists", "configs"):
            base = root / folder
            for path in base.rglob("*"):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if path.suffix not in (".py", ".md", ".json"):
                    continue
                content = path.read_text(encoding="utf-8")
                self.assertIsNone(
                    banned.search(content),
                    f"Unexpected app-specific reference found in {path.relative_to(root)}",
                )


if __name__ == "__main__":
    unittest.main()
