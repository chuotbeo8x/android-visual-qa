"""Unit tests for deterministic static XML, pixel anomaly, and baseline diff detectors."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from android_visual_qa.detectors import (
    DetectorConfig,
    compare_with_baseline,
    detect_pixel_issues,
    detect_static_ui_issues,
)
from android_visual_qa.ui_tree import UIElement


class TestDetectors(unittest.TestCase):
    def test_static_ui_detectors_catch_all_categories(self) -> None:
        raw_xml = """<hierarchy>
          <node class="android.widget.TextView" text="Cut edge" bounds="[950,300][1150,380]" clickable="false" />
        </hierarchy>"""
        elements = [
            # Small touch target (30x30px at 160dpi -> 30dp < 44dp)
            UIElement(1, "Icon", "", "", "", "android.widget.ImageButton", (20, 100, 50, 130), clickable=True),
            # Overlapping pair of clickable buttons
            UIElement(2, "Btn A", "Btn A", "", "", "android.widget.Button", (40, 400, 220, 480), clickable=True),
            UIElement(3, "Btn B", "Btn B", "", "", "android.widget.Button", (100, 410, 280, 490), clickable=True),
            # Suspicious leaked text
            UIElement(4, "Total: NaN", "Total: NaN", "", "", "android.widget.TextView", (40, 550, 300, 620), clickable=False),
            UIElement(5, "Instance of 'User'", "Instance of 'User'", "", "", "android.widget.TextView", (40, 640, 300, 700), clickable=False),
            UIElement(6, "TODO: fix label", "TODO: fix label", "", "", "android.widget.TextView", (40, 720, 300, 780), clickable=False),
        ]
        issues = detect_static_ui_issues(
            elements,
            raw_xml,
            screen_size=(1080, 2400),
            density_dpi=160,
            cfg=DetectorConfig(min_touch_dp=44.0),
        )
        categories = {i.category for i in issues}
        self.assertIn("design_rule", categories)  # small touch target & missing label
        self.assertIn("overflow", categories)     # clipped raw XML node
        self.assertIn("overlap", categories)      # Btn A & Btn B overlap
        self.assertIn("copy", categories)         # NaN, Instance of, TODO
        self.assertTrue(all(i.source == "static" for i in issues))

    def test_pixel_detects_blank_screen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            blank = Path(tmp) / "blank.png"
            Image.new("RGB", (300, 600), (255, 255, 255)).save(blank)
            issues = detect_pixel_issues(blank)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0].category, "blank_screen")
            self.assertEqual(issues[0].severity, "critical")

    def test_pixel_detects_flutter_overflow_stripes_without_yellow_button_fp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Plain solid yellow button MUST NOT trigger overflow detector.
            normal = Path(tmp) / "yellow_btn.png"
            img_ok = Image.new("RGB", (400, 700), (245, 246, 250))
            draw_ok = ImageDraw.Draw(img_ok)
            draw_ok.rectangle([40, 300, 360, 380], fill=(255, 215, 0))
            draw_ok.rectangle([40, 80, 360, 200], fill=(25, 118, 210))
            img_ok.save(normal)
            self.assertEqual(detect_pixel_issues(normal), [])

            # 2. Alternating yellow-black diagonal hazard stripe bar MUST trigger critical overflow.
            overflow = Path(tmp) / "overflow.png"
            img_bad = Image.new("RGB", (400, 700), (245, 246, 250))
            draw_bad = ImageDraw.Draw(img_bad)
            draw_bad.rectangle([40, 80, 360, 200], fill=(25, 118, 210))
            for stripe_x in range(0, 400, 20):
                draw_bad.polygon(
                    [(stripe_x, 520), (stripe_x + 10, 520), (stripe_x + 22, 548), (stripe_x + 12, 548)],
                    fill=(255, 230, 0),
                )
                draw_bad.polygon(
                    [(stripe_x + 10, 520), (stripe_x + 20, 520), (stripe_x + 32, 548), (stripe_x + 22, 548)],
                    fill=(10, 10, 10),
                )
            img_bad.save(overflow)
            issues = detect_pixel_issues(overflow)
            self.assertTrue(any(i.category == "overflow" and i.severity == "critical" for i in issues))
            stripe = next(i for i in issues if i.category == "overflow")
            self.assertIsNotNone(stripe.bbox)
            assert stripe.bbox is not None
            self.assertGreater(stripe.bbox[0], 650)
            self.assertLess(stripe.bbox[2], 850)

    def test_compare_with_baseline_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base.png"
            same = Path(tmp) / "same.png"
            changed = Path(tmp) / "changed.png"
            diff_out = Path(tmp) / "diff.png"

            img = Image.new("RGB", (200, 400), (240, 240, 240))
            img.save(base)
            img.save(same)

            img_mod = img.copy()
            ImageDraw.Draw(img_mod).rectangle([20, 100, 180, 220], fill=(220, 40, 40))
            img_mod.save(changed)

            ratio_same, out_same, issue_same = compare_with_baseline(same, base, diff_out, threshold=0.02)
            self.assertEqual(ratio_same, 0.0)
            self.assertIsNone(out_same)
            self.assertIsNone(issue_same)

            ratio_diff, out_diff, issue_diff = compare_with_baseline(changed, base, diff_out, threshold=0.02)
            self.assertGreater(ratio_diff, 0.2)
            self.assertIsNotNone(out_diff)
            assert out_diff is not None and out_diff.exists()
            self.assertIsNotNone(issue_diff)
            assert issue_diff is not None
            self.assertEqual(issue_diff.source, "diff")


if __name__ == "__main__":
    unittest.main()
