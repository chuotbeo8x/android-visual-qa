"""Unit tests for ExplorationAgent, replay mode, recovery, and VisualQaAnalyzer."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from android_visual_qa.agent import ExplorationAgent
from android_visual_qa.config import RunConfig, VlmConfig
from android_visual_qa.visual_qa import VisualQaAnalyzer
from android_visual_qa.vlm.mock import MockVlmClient


def _write_png(path: Path, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (360, 640), color)
    img.save(path, format="PNG")


class _FakeAdb:
    def __init__(self, screens: list[tuple[str, str, tuple[int, int, int]]]) -> None:
        self.screens = screens
        self.idx = 0
        self.dark_mode_history: list[bool] = []
        self.wm_size_history: list[str | None] = []
        self.font_scale_history: list[float | None] = []
        self.taps: list[tuple[int, int]] = []
        self.scrolls: list[str] = []
        self.keys: list[str] = []
        self.logcat_text = "I flutter : A RenderFlex overflowed by 12 pixels on the right.\n"

    def set_wm_size(self, size: str | None) -> None:
        self.wm_size_history.append(size)

    def set_font_scale(self, scale: float | None) -> None:
        self.font_scale_history.append(scale)

    def set_dark_mode(self, enabled: bool) -> None:
        self.dark_mode_history.append(enabled)

    def install_apk(self, apk_path: Path, grant_permissions: bool = True) -> None:
        pass

    def clear_logcat(self) -> None:
        pass

    def force_stop(self, package: str) -> None:
        pass

    def launch_app(self, package: str, activity: str | None = None) -> None:
        pass

    def get_screen_size(self) -> tuple[int, int]:
        return (360, 640)

    def _current(self) -> tuple[str, str, tuple[int, int, int]]:
        return self.screens[min(self.idx, len(self.screens) - 1)]

    def screencap(self, dest_path: Path) -> Path:
        _, _, color = self._current()
        _write_png(dest_path, color)
        return dest_path

    def dump_ui_xml(self) -> str:
        return self._current()[1]

    def get_current_package(self) -> str:
        return self._current()[0]

    def dump_logcat(self, max_lines: int = 2000) -> str:
        return self.logcat_text

    def tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))
        self.idx += 1

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self.idx += 1

    def scroll(self, direction: str, width: int, height: int) -> tuple[int, int, int, int]:
        self.scrolls.append(direction)
        self.idx += 1
        return (180, 500, 180, 160)

    def input_text(self, text: str) -> None:
        pass

    def keyevent(self, key: str) -> None:
        self.keys.append(key)
        self.idx += 1


class TestAgentAndQa(unittest.TestCase):
    def test_explore_permission_auto_accept_dark_mode_and_restore(self) -> None:
        perm_xml = """<hierarchy><node class="android.widget.Button" text="Cho phép" resource-id="com.android.permissioncontroller:id/permission_allow_button" bounds="[40,300][320,380]" clickable="true" /></hierarchy>"""
        welcome_xml = """<hierarchy><node class="android.view.View" content-desc="Dùng thử" bounds="[40,420][320,500]" clickable="true" /></hierarchy>"""
        home_xml = """<hierarchy><node class="android.view.View" content-desc="Hôm nay" bounds="[20,80][200,140]" clickable="true" /></hierarchy>"""

        adb = _FakeAdb(
            [
                ("com.android.permissioncontroller", perm_xml, (240, 240, 240)),
                ("com.giaky.familyhub", welcome_xml, (255, 255, 255)),
                ("com.giaky.familyhub", home_xml, (230, 245, 255)),
            ]
        )
        vlm = MockVlmClient()
        with tempfile.TemporaryDirectory() as tmp:
            cfg = RunConfig(
                output_dir=Path(tmp) / "out",
                max_steps=6,
                step_delay_sec=0.0,
                test_dark_mode=True,
                wm_size="720x1280",
                font_scale=1.2,
                vlm=VlmConfig(provider="mock"),
            )
            agent = ExplorationAgent(adb, vlm, cfg, sleep_fn=lambda _: None)  # type: ignore[arg-type]
            result = agent.run_explore()

            # Permission dialog auto-accepted without wasting a VLM explore call.
            self.assertEqual(result.steps[0].status, "auto")
            self.assertIn("auto_allow_permission", result.steps[0].action)
            self.assertTrue(any(s.theme == "dark" for s in result.steps))
            self.assertEqual(result.stop_reason, "vlm_done")
            self.assertTrue(result.flow_steps)
            self.assertTrue(any(f.kind == "flutter_overflow" for f in result.logcat_findings))

            # Device state ALWAYS restored in finally:
            self.assertEqual(adb.dark_mode_history[-1], False)
            self.assertEqual(adb.wm_size_history[-1], None)
            self.assertEqual(adb.font_scale_history[-1], None)

            # Replay mode performs ZERO VLM calls during navigation.
            flow_file = Path(tmp) / "flow.json"
            flow_file.write_text(
                json.dumps({"steps": [s.to_dict() for s in result.flow_steps]}),
                encoding="utf-8",
            )
            calls_before = vlm.explore_calls
            replay_result = agent.run_replay(flow_file)
            self.assertEqual(vlm.explore_calls, calls_before)
            self.assertEqual(replay_result.mode, "replay")

            # Visual QA deduplicates screens cleanly and writes annotated images.
            analyzer = VisualQaAnalyzer(vlm, cfg)
            audits = analyzer.audit_steps(result.steps, result.screen_size)
            self.assertGreaterEqual(len(audits), 2)
            self.assertTrue(any(a.annotated_path and a.annotated_path.exists() for a in audits))

    def test_stuck_recovery_and_stale_stop(self) -> None:
        same_xml = """<hierarchy><node class="android.view.View" content-desc="Static" bounds="[20,80][200,140]" clickable="true" /></hierarchy>"""
        # Never advances screen even when tapped.
        adb = _FakeAdb([("com.giaky.familyhub", same_xml, (250, 250, 250))])
        adb.tap = lambda x, y: None  # type: ignore[method-assign]
        adb.scroll = lambda d, w, h: (180, 500, 180, 160)  # type: ignore[method-assign]
        adb.keyevent = lambda k: None  # type: ignore[method-assign]

        class _AlwaysTapVlm(MockVlmClient):
            def complete_vision_json(self, system_prompt, user_prompt, image_paths, model_override=None):
                resp = super().complete_vision_json(system_prompt, user_prompt, image_paths, model_override)
                resp.parsed_json = {"screen_name": "Kẹt", "action": "tap", "element_id": 1, "reason": "loop"}
                return resp

        with tempfile.TemporaryDirectory() as tmp:
            cfg = RunConfig(
                output_dir=Path(tmp) / "out",
                max_steps=8,
                step_delay_sec=0.0,
                test_dark_mode=False,
                max_stuck_steps=2,
                max_stale_steps=4,
                vlm=VlmConfig(provider="mock"),
            )
            agent = ExplorationAgent(adb, _AlwaysTapVlm(), cfg, sleep_fn=lambda _: None)  # type: ignore[arg-type]
            result = agent.run_explore()
            self.assertTrue(any(s.status == "recovered" for s in result.steps))
            self.assertIn("stale_limit", result.stop_reason)


    def test_forbidden_label_guardrail_and_matrix_replay(self) -> None:
        danger_xml = """<hierarchy>
          <node class="android.widget.Button" text="Xoá tài khoản" bounds="[20,100][300,180]" clickable="true" />
        </hierarchy>"""
        adb = _FakeAdb([("com.giaky.familyhub", danger_xml, (255, 255, 255))])
        tapped: list[tuple[int, int]] = []
        adb.tap = lambda x, y: tapped.append((x, y))  # type: ignore[method-assign]
        adb.set_orientation = lambda o: None  # type: ignore[attr-defined]
        adb.set_density = lambda d: None  # type: ignore[attr-defined]
        adb.set_offline = lambda off: None  # type: ignore[attr-defined]
        adb.set_animations_enabled = lambda e: None  # type: ignore[attr-defined]
        adb.set_stay_awake = lambda e: None  # type: ignore[attr-defined]

        class _DangerTapVlm(MockVlmClient):
            def complete_vision_json(self, system_prompt, user_prompt, image_paths, model_override=None):
                resp = super().complete_vision_json(system_prompt, user_prompt, image_paths, model_override)
                if self.explore_calls == 1:
                    resp.parsed_json = {
                        "screen_name": "Cài đặt",
                        "action": "tap",
                        "element_id": 1,
                        "reason": "test guardrail",
                        "scenario_updates": [{"scenario": "Mở cài đặt", "status": "pass", "note": "OK"}],
                    }
                else:
                    resp.parsed_json = {"screen_name": "Cài đặt", "action": "done", "reason": "done"}
                return resp

        from android_visual_qa.config import TestProfile

        with tempfile.TemporaryDirectory() as tmp:
            vlm = _DangerTapVlm()
            cfg = RunConfig(
                output_dir=Path(tmp) / "out",
                max_steps=4,
                step_delay_sec=0.0,
                strategy="guided",
                scenarios=["Mở cài đặt"],
                forbidden_labels=["xoá tài khoản"],
                matrix_profiles=[
                    TestProfile(name="light"),
                    TestProfile(name="dark", dark_mode=True),
                    TestProfile(name="large-font", font_scale=1.35),
                ],
                vlm=VlmConfig(provider="mock"),
            )
            agent = ExplorationAgent(adb, vlm, cfg, sleep_fn=lambda _: None)  # type: ignore[arg-type]
            result = agent.run_matrix()

            # Guardrail blocked tapping "Xoá tài khoản".
            self.assertEqual(tapped, [])
            self.assertTrue(any(s.status == "blocked_guardrail" for s in result.steps))
            self.assertEqual(result.mode, "matrix")
            self.assertEqual(result.profiles_run, ["light", "dark", "large-font"])
            # Explore VLM only ran during profile #1 (light), 0 extra calls for dark/large-font.
            self.assertEqual(vlm.explore_calls, 2)
            self.assertEqual(result.scenario_results[0]["status"], "pass")
            self.assertEqual(adb.dark_mode_history[-1], False)
            self.assertEqual(adb.font_scale_history[-1], None)


if __name__ == "__main__":
    unittest.main()
