"""Unit tests for uiautomator XML parsing and screen signatures."""

from __future__ import annotations

import unittest

from android_visual_qa.ui_tree import (
    compute_screen_signature,
    format_elements_for_prompt,
    parse_uiautomator_xml,
)

SAMPLE_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" class="android.widget.FrameLayout" bounds="[0,0][1080,2400]" clickable="false">
    <node index="0" class="android.widget.TextView" text="Gia Ký" resource-id="com.giaky.familyhub:id/title" bounds="[48,120][300,200]" clickable="false" />
    <node index="1" class="android.view.View" text="" content-desc="Dùng thử không cần đăng nhập" resource-id="" bounds="[64,1800][1016,1940]" clickable="true" />
    <node index="2" class="android.view.View" text="" content-desc="Dùng thử không cần đăng nhập" resource-id="" bounds="[66,1802][1014,1938]" clickable="false" />
    <node index="3" class="android.widget.EditText" text="" content-desc="Tìm kiếm" resource-id="search_box" bounds="[48,260][1032,380]" clickable="true" />
    <node index="4" class="android.view.View" text="Invisible" bounds="[0,0][0,0]" clickable="true" />
    <node index="5" class="android.view.View" text="Offscreen" bounds="[1200,100][1500,200]" clickable="true" />
  </node>
</hierarchy>
"""


class TestUiTree(unittest.TestCase):
    def test_parses_native_and_flutter_semantics_with_dedup(self) -> None:
        elements = parse_uiautomator_xml(SAMPLE_XML, screen_width=1080, screen_height=2400)
        self.assertEqual(len(elements), 3)

        # Sorted top-to-bottom
        self.assertEqual(elements[0].label, "Gia Ký")
        self.assertEqual(elements[0].short_type, "text")

        self.assertEqual(elements[1].label, "Tìm kiếm")
        self.assertTrue(elements[1].editable)
        self.assertEqual(elements[1].short_type, "input")

        # Deduplication kept the clickable Flutter Semantics node
        self.assertEqual(elements[2].label, "Dùng thử không cần đăng nhập")
        self.assertTrue(elements[2].clickable)
        self.assertEqual(elements[2].element_id, 3)
        self.assertEqual(elements[2].center, (540, 1870))

    def test_handles_malformed_or_empty_xml(self) -> None:
        self.assertEqual(parse_uiautomator_xml(""), [])
        self.assertEqual(parse_uiautomator_xml("<broken"), [])

    def test_signature_includes_dhash_for_sparse_flutter_screens(self) -> None:
        sig_a = compute_screen_signature([], "com.giaky.familyhub", image_dhash="0000ffff")
        sig_b = compute_screen_signature([], "com.giaky.familyhub", image_dhash="ffff0000")
        sig_a_same = compute_screen_signature([], "com.giaky.familyhub", image_dhash="0000ffff")
        self.assertEqual(sig_a, sig_a_same)
        self.assertNotEqual(sig_a, sig_b)

    def test_format_elements_for_prompt(self) -> None:
        empty_msg = format_elements_for_prompt([])
        self.assertIn("x_norm", empty_msg)

        elements = parse_uiautomator_xml(SAMPLE_XML, 1080, 2400)
        prompt = format_elements_for_prompt(elements)
        self.assertIn("[1]", prompt)
        self.assertIn('Dùng thử không cần đăng nhập', prompt)
        self.assertIn("@(540,1870)", prompt)


if __name__ == "__main__":
    unittest.main()
