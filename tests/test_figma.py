"""Unit tests for Figma URL parsing, Design Tokens extraction, cropping, side-by-side, and Web UI."""

from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from PIL import Image

from android_visual_qa.config import RunConfig, VlmConfig
from android_visual_qa.figma import (
    FigmaClient,
    FigmaError,
    build_side_by_side,
    crop_system_bars,
    extract_design_tokens,
    format_tokens_for_prompt,
    parse_figma_url,
)
from android_visual_qa.reporter import write_reports
from android_visual_qa.visual_qa import VisualQaAnalyzer, resolve_figma_pairs
from android_visual_qa.vlm.mock import MockVlmClient
from android_visual_qa.web_ui import WebUiServer


class _FakeUrlResp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeUrlResp:
        return self

    def __exit__(self, *args: object) -> None:
        pass


def _png_bytes(size: tuple[int, int] = (300, 600), color: tuple[int, int, int] = (240, 240, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class TestFigmaComparison(unittest.TestCase):
    def test_parse_figma_url_variants(self) -> None:
        self.assertEqual(
            parse_figma_url("https://www.figma.com/design/AbC123xyz/MyApp?node-id=12-34&t=abc"),
            ("AbC123xyz", "12:34"),
        )
        self.assertEqual(
            parse_figma_url("https://www.figma.com/file/KEY999/App?node-id=5%3A10"),
            ("KEY999", "5:10"),
        )
        self.assertEqual(
            parse_figma_url("https://figma.com/proto/PROTO1/Demo"),
            ("PROTO1", None),
        )
        with self.assertRaises(FigmaError):
            parse_figma_url("https://example.com/not-figma")

    def test_extract_design_tokens_and_prompt_format(self) -> None:
        doc = {
            "document": {
                "name": "Home Screen",
                "absoluteBoundingBox": {"width": 390.0, "height": 844.0},
                "layoutMode": "VERTICAL",
                "paddingTop": 16,
                "paddingRight": 16,
                "paddingBottom": 16,
                "paddingLeft": 16,
                "itemSpacing": 12,
                "fills": [{"type": "SOLID", "color": {"r": 1.0, "g": 1.0, "b": 1.0}}],
                "children": [
                    {
                        "name": "Primary Button",
                        "cornerRadius": 12.0,
                        "fills": [{"type": "SOLID", "color": {"r": 0.0, "g": 0.4, "b": 0.8}}],
                    },
                    {
                        "name": "Title",
                        "style": {"fontFamily": "Google Sans Flex", "fontWeight": 600, "fontSize": 20},
                        "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.1, "b": 0.1}}],
                    },
                ],
            }
        }
        tokens = extract_design_tokens(doc)
        self.assertEqual(tokens["frame_name"], "Home Screen")
        self.assertEqual(tokens["frame_size"], [390, 844])
        self.assertIn("#0066CC", tokens["colors"])
        self.assertIn("Google Sans Flex 600 20px", tokens["fonts"])
        self.assertIn(12, tokens["radii"])
        self.assertIn("pad=16/16/16/16 gap=12", tokens["paddings"])

        prompt = format_tokens_for_prompt(tokens)
        self.assertIn("#0066CC", prompt)
        self.assertIn("390×844px", prompt)

    def test_figma_client_uses_header_token_and_downloads_images(self) -> None:
        client = FigmaClient(token="figd_secret_token")
        seen_urls: list[str] = []
        seen_headers: list[dict[str, str]] = []
        png_data = _png_bytes((390, 844), (255, 255, 255))

        def fake_urlopen(req, timeout=45):
            seen_urls.append(req.full_url)
            seen_headers.append(dict(req.header_items()))
            if "/files/" in req.full_url:
                return _FakeUrlResp(
                    json.dumps(
                        {
                            "nodes": {
                                "12:34": {
                                    "document": {
                                        "name": "Login",
                                        "absoluteBoundingBox": {"width": 390, "height": 844},
                                        "fills": [{"type": "SOLID", "color": {"r": 0.1, "g": 0.2, "b": 0.9}}],
                                    }
                                }
                            }
                        }
                    ).encode("utf-8")
                )
            if "/images/" in req.full_url:
                return _FakeUrlResp(
                    json.dumps({"images": {"12:34": "https://cdn.figma.com/render.png"}}).encode("utf-8")
                )
            return _FakeUrlResp(png_data)

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
                specs = client.fetch_from_urls(
                    ["https://www.figma.com/design/FILEKEY1/App?node-id=12-34"],
                    Path(tmp),
                )
            self.assertEqual(len(specs), 1)
            self.assertEqual(specs[0].name, "Login")
            self.assertTrue(specs[0].image_path.exists())
            self.assertIn("#1A33E6", specs[0].tokens["colors"])
            self.assertTrue(all("figd_secret_token" not in u for u in seen_urls))
            self.assertEqual(seen_headers[0].get("X-figma-token"), "figd_secret_token")

    def test_crop_system_bars_and_side_by_side(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_p = Path(tmp) / "app.png"
            fig_p = Path(tmp) / "fig.png"
            crop_p = Path(tmp) / "crop.png"
            sbs_p = Path(tmp) / "sbs.png"
            Image.new("RGB", (400, 1000), (255, 255, 255)).save(app_p)
            Image.new("RGB", (390, 844), (240, 245, 255)).save(fig_p)

            crop_system_bars(app_p, crop_p, top_ratio=0.05, bottom_ratio=0.05)
            with Image.open(crop_p) as im:
                self.assertEqual(im.size, (400, 900))

            build_side_by_side(fig_p, crop_p, sbs_p)
            self.assertTrue(sbs_p.exists())
            with Image.open(sbs_p) as im:
                self.assertGreater(im.width, 700)
                self.assertGreater(im.height, 900)

    def test_compare_with_figma_and_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            app_dir = tmp_path / "app"
            fig_dir = tmp_path / "fig"
            out_dir = tmp_path / "out"
            app_dir.mkdir()
            fig_dir.mkdir()
            Image.new("RGB", (400, 800), (255, 250, 245)).save(app_dir / "01_home.png")
            Image.new("RGB", (390, 844), (255, 255, 255)).save(fig_dir / "01_home.png")
            # Put a small colored strip so blank_screen detector does not trigger
            im = Image.open(app_dir / "01_home.png")
            im.paste((30, 100, 200), (20, 100, 380, 220))
            im.save(app_dir / "01_home.png")

            pairs = resolve_figma_pairs(app_dir, figma_dir=fig_dir, cache_dir=out_dir / "cache")
            cfg = RunConfig(
                package="com.example.figma",
                output_dir=out_dir,
                vlm=VlmConfig(provider="mock"),
            )
            analyzer = VisualQaAnalyzer(MockVlmClient(), cfg)
            audits = analyzer.compare_with_figma(pairs)
            self.assertEqual(len(audits), 1)
            self.assertEqual(audits[0].fidelity_score, 88)
            self.assertIsNotNone(audits[0].side_by_side_path)
            self.assertTrue(audits[0].side_by_side_path.exists())  # type: ignore[union-attr]

            written = write_reports(out_dir, cfg, None, audits, [])
            html_text = written["html"].read_text(encoding="utf-8")
            self.assertIn("Side-by-Side", html_text)
            self.assertIn("Khớp Figma", html_text)
            self.assertIn("src-figma", html_text)
            self.assertIn("88/100", html_text)
            ET.fromstring(written["junit"].read_text(encoding="utf-8"))

    def test_web_ui_figma_compare_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            app_dir = tmp_path / "app"
            fig_dir = tmp_path / "fig"
            app_dir.mkdir()
            fig_dir.mkdir()
            im = Image.new("RGB", (400, 800), (250, 250, 250))
            im.paste((25, 120, 210), (20, 100, 380, 240))
            im.save(app_dir / "home.png")
            im.save(fig_dir / "home.png")

            server = WebUiServer(host="127.0.0.1", port=0, base_output_dir=tmp_path / "out")
            url = server.start_in_background()
            try:
                payload = json.dumps(
                    {
                        "mode": "figma-compare",
                        "app_dir": str(app_dir),
                        "figma_dir": str(fig_dir),
                        "provider": "mock",
                        "crop_top": 0.04,
                        "crop_bottom": 0.03,
                    }
                ).encode("utf-8")
                req = urllib.request.Request(
                    f"{url}/api/run",
                    data=payload,
                    headers={"X-VQA-Token": server.csrf_token, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as resp:
                    self.assertEqual(resp.status, 200)

                job = {}
                for _ in range(50):
                    with urllib.request.urlopen(f"{url}/api/job?since=0") as resp:
                        job = json.loads(resp.read().decode("utf-8"))
                    if job["status"] != "running":
                        break
                    time.sleep(0.1)

                self.assertEqual(job["status"], "completed")
                with urllib.request.urlopen(f"{url}{job['report_url']}") as resp:
                    html = resp.read().decode("utf-8")
                    self.assertIn("Side-by-Side", html)
                    self.assertIn("88/100", html)
            finally:
                server.shutdown()


if __name__ == "__main__":
    unittest.main()
