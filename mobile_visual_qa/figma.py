"""Figma REST API client, Design Tokens extractor, system-bar cropping, and Side-by-Side builder."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_FIGMA_URL_RE = re.compile(
    r"https?://(?:www\.)?figma\.com/(?:design|file|proto)/([A-Za-z0-9]+)"
)
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class FigmaError(RuntimeError):
    """Raised when Figma URL parsing or REST API access fails."""


@dataclass
class FigmaFrameSpec:
    name: str
    image_path: Path
    file_key: str = ""
    node_id: str = ""
    tokens: dict[str, Any] = field(default_factory=dict)
    app_match: str = ""


def resolve_figma_token(explicit: str | None = None) -> str:
    """Resolve Figma Personal Access Token from explicit arg or env vars."""
    if explicit and explicit.strip():
        return explicit.strip()
    for var in ("FIGMA_TOKEN", "FIGMA_ACCESS_TOKEN"):
        val = os.environ.get(var, "").strip()
        if val:
            return val
    return ""


def parse_figma_url(url: str) -> tuple[str, str | None]:
    """Parse a Figma URL into `(file_key, node_id)`.

    Supports `/design/`, `/file/`, and `/proto/` links, converting URL-encoded or
    hyphenated `node-id` values (e.g. `12-34` or `12%3A34`) to `12:34`.
    """
    raw = (url or "").strip()
    match = _FIGMA_URL_RE.search(raw)
    if not match:
        raise FigmaError(
            f"Link Figma không hợp lệ: {raw!r}. "
            "Cần dạng https://www.figma.com/design/<file_key>/...?node-id=12-34"
        )
    file_key = match.group(1)
    parsed = urllib.parse.urlparse(raw)
    qs = urllib.parse.parse_qs(parsed.query)
    node_id: str | None = None
    raw_ids = qs.get("node-id")
    if raw_ids and raw_ids[0].strip():
        unquoted = urllib.parse.unquote(raw_ids[0].strip())
        # Figma URLs use `12-34` for node IDs; REST API expects `12:34`.
        node_id = unquoted.replace("-", ":")
    return (file_key, node_id)


def _rgba_to_hex(color: dict[str, Any]) -> str | None:
    try:
        r = max(0, min(255, int(round(float(color.get("r", 0)) * 255))))
        g = max(0, min(255, int(round(float(color.get("g", 0)) * 255))))
        b = max(0, min(255, int(round(float(color.get("b", 0)) * 255))))
        return f"#{r:02X}{g:02X}{b:02X}"
    except (TypeError, ValueError):
        return None


def extract_design_tokens(node_doc: dict[str, Any], max_nodes: int = 300) -> dict[str, Any]:
    """Extract concise visual design tokens from a Figma node JSON document."""
    root = node_doc.get("document") if isinstance(node_doc.get("document"), dict) else node_doc
    if not isinstance(root, dict):
        return {}

    colors: Counter[str] = Counter()
    fonts: Counter[str] = Counter()
    radii: set[int] = set()
    paddings: Counter[str] = Counter()

    visited = 0
    stack: list[dict[str, Any]] = [root]
    while stack and visited < max_nodes:
        node = stack.pop(0)
        if not isinstance(node, dict):
            continue
        if node.get("visible") is False:
            continue
        visited += 1

        # Solid fill colors
        for fill in node.get("fills") or []:
            if not isinstance(fill, dict) or fill.get("visible") is False:
                continue
            if fill.get("type") == "SOLID" and isinstance(fill.get("color"), dict):
                hx = _rgba_to_hex(fill["color"])
                if hx:
                    colors[hx] += 1

        # Text style tokens
        style = node.get("style")
        if isinstance(style, dict) and style.get("fontFamily"):
            fam = str(style.get("fontFamily", "")).strip()
            wt = style.get("fontWeight")
            sz = style.get("fontSize")
            if sz is not None:
                sz_str = f"{float(sz):g}px"
            else:
                sz_str = ""
            parts = [p for p in (fam, str(int(wt)) if isinstance(wt, (int, float)) else "", sz_str) if p]
            if parts:
                fonts[" ".join(parts)] += 1

        # Corner radius
        cr = node.get("cornerRadius")
        if isinstance(cr, (int, float)) and cr > 0:
            radii.add(int(round(cr)))

        # Auto Layout padding / spacing
        if node.get("layoutMode") in ("HORIZONTAL", "VERTICAL"):
            pt = int(round(float(node.get("paddingTop") or 0)))
            pr = int(round(float(node.get("paddingRight") or 0)))
            pb = int(round(float(node.get("paddingBottom") or 0)))
            pl = int(round(float(node.get("paddingLeft") or 0)))
            gap = int(round(float(node.get("itemSpacing") or 0)))
            if any((pt, pr, pb, pl, gap)):
                paddings[f"pad={pt}/{pr}/{pb}/{pl} gap={gap}"] += 1

        for child in node.get("children") or []:
            if isinstance(child, dict):
                stack.append(child)

    bbox = root.get("absoluteBoundingBox") or {}
    frame_size = None
    if isinstance(bbox, dict) and bbox.get("width") and bbox.get("height"):
        frame_size = [int(round(float(bbox["width"]))), int(round(float(bbox["height"])))]

    return {
        "frame_name": str(root.get("name") or "").strip(),
        "frame_size": frame_size,
        "colors": [c for c, _ in colors.most_common(12)],
        "fonts": [f for f, _ in fonts.most_common(10)],
        "radii": sorted(radii)[:12],
        "paddings": [p for p, _ in paddings.most_common(8)],
    }


def format_tokens_for_prompt(tokens: dict[str, Any]) -> str:
    """Format extracted Figma design tokens into a compact Vietnamese prompt block."""
    if not tokens:
        return ""
    lines = ["Design Tokens trích từ Figma frame:"]
    if tokens.get("frame_name"):
        lines.append(f"- Tên frame: {tokens['frame_name']}")
    if tokens.get("frame_size"):
        w, h = tokens["frame_size"]
        lines.append(f"- Kích thước thiết kế: {w}×{h}px")
    if tokens.get("colors"):
        lines.append(f"- Bảng màu chủ đạo (hex): {', '.join(tokens['colors'])}")
    if tokens.get("fonts"):
        lines.append(f"- Typography: {', '.join(tokens['fonts'])}")
    if tokens.get("radii"):
        lines.append(f"- Bo góc (cornerRadius): {', '.join(f'{r}px' for r in tokens['radii'])}")
    if tokens.get("paddings"):
        lines.append(f"- Auto Layout (padding/gap): {', '.join(tokens['paddings'])}")
    return "\n".join(lines)


class FigmaClient:
    """Minimal Figma REST API client using stdlib urllib (key sent in header only)."""

    BASE_URL = "https://api.figma.com/v1"

    def __init__(self, token: str | None = None, timeout_sec: float = 45.0, max_retries: int = 3) -> None:
        self.token = resolve_figma_token(token)
        if not self.token:
            raise FigmaError(
                "Thiếu FIGMA_TOKEN (hoặc FIGMA_ACCESS_TOKEN) để tải ảnh & design tokens từ Figma API."
            )
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries

    def _get_json(self, url: str) -> dict[str, Any]:
        headers = {"X-Figma-Token": self.token}
        attempts = max(1, self.max_retries)
        last_err: Exception | None = None

        for attempt in range(attempts):
            req = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    data = json.loads(raw)
                    if not isinstance(data, dict):
                        raise FigmaError("Figma API trả về JSON không hợp lệ.")
                    return data
            except urllib.error.HTTPError as exc:
                err_body = ""
                try:
                    err_body = exc.read().decode("utf-8", errors="replace")[:300]
                except Exception:
                    pass
                if self.token and self.token in err_body:
                    err_body = err_body.replace(self.token, "***")
                last_err = FigmaError(f"Figma API lỗi HTTP {exc.code}: {err_body}")
                if exc.code in _RETRYABLE_STATUS and attempt + 1 < attempts:
                    time.sleep(min(6.0, 1.2 * (2**attempt)))
                    continue
                raise last_err from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last_err = FigmaError(f"Lỗi mạng khi gọi Figma API: {exc}")
                if attempt + 1 < attempts:
                    time.sleep(min(6.0, 1.2 * (2**attempt)))
                    continue
                raise last_err from exc
            except json.JSONDecodeError as exc:
                raise FigmaError("Phản hồi Figma API không phải JSON.") from exc

        raise last_err or FigmaError("Không gọi được Figma API.")

    def _download_binary(self, url: str, dest_path: Path) -> Path:
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                data = resp.read()
        except Exception as exc:
            raise FigmaError(f"Không tải được ảnh Figma về {dest_path.name}: {exc}") from exc
        if not data:
            raise FigmaError(f"Ảnh tải về từ Figma bị rỗng: {dest_path.name}")
        dest_path.write_bytes(data)
        return dest_path

    def fetch_node_documents(
        self, file_key: str, node_ids: list[str]
    ) -> dict[str, dict[str, Any]]:
        if not node_ids:
            return {}
        ids_param = urllib.parse.quote(",".join(node_ids), safe="")
        url = f"{self.BASE_URL}/files/{urllib.parse.quote(file_key, safe='')}/nodes?ids={ids_param}"
        data = self._get_json(url)
        nodes = data.get("nodes") or {}
        return {k: v for k, v in nodes.items() if isinstance(v, dict)}

    def export_frame_images(
        self,
        file_key: str,
        node_ids: list[str],
        dest_dir: Path,
        scale: float = 2.0,
    ) -> dict[str, Path]:
        if not node_ids:
            return {}
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        ids_param = urllib.parse.quote(",".join(node_ids), safe="")
        url = (
            f"{self.BASE_URL}/images/{urllib.parse.quote(file_key, safe='')}"
            f"?ids={ids_param}&format=png&scale={scale:g}"
        )
        data = self._get_json(url)
        images_map = data.get("images") or {}
        downloaded: dict[str, Path] = {}
        for nid in node_ids:
            img_url = images_map.get(nid)
            if not img_url:
                continue
            safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", f"{file_key}_{nid}")
            out_file = dest_dir / f"{safe_id}.png"
            downloaded[nid] = self._download_binary(str(img_url), out_file)
        return downloaded

    def fetch_from_urls(
        self,
        urls: list[str],
        dest_dir: Path,
        scale: float = 2.0,
    ) -> list[FigmaFrameSpec]:
        grouped: dict[str, list[str]] = {}
        order: list[tuple[str, str]] = []

        for raw_url in urls:
            fk, nid = parse_figma_url(raw_url)
            if not nid:
                raise FigmaError(
                    f"Link Figma thiếu tham số `node-id=...` để xác định frame cụ thể: {raw_url}"
                )
            grouped.setdefault(fk, [])
            if nid not in grouped[fk]:
                grouped[fk].append(nid)
            order.append((fk, nid))

        node_docs_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        img_paths_by_key: dict[tuple[str, str], Path] = {}

        for fk, nids in grouped.items():
            docs = self.fetch_node_documents(fk, nids)
            for nid, doc in docs.items():
                node_docs_by_key[(fk, nid)] = doc
            imgs = self.export_frame_images(fk, nids, dest_dir, scale=scale)
            for nid, p in imgs.items():
                img_paths_by_key[(fk, nid)] = p

        specs: list[FigmaFrameSpec] = []
        for idx, (fk, nid) in enumerate(order, start=1):
            img_path = img_paths_by_key.get((fk, nid))
            if img_path is None:
                raise FigmaError(f"Figma không xuất được ảnh cho node {nid} trong file {fk}.")
            doc = node_docs_by_key.get((fk, nid)) or {}
            tokens = extract_design_tokens(doc) if doc else {}
            frame_name = tokens.get("frame_name") or f"Figma Frame {idx} ({nid})"
            specs.append(
                FigmaFrameSpec(
                    name=frame_name,
                    image_path=img_path,
                    file_key=fk,
                    node_id=nid,
                    tokens=tokens,
                )
            )
        return specs


def load_figma_map(map_path: Path) -> list[dict[str, Any]]:
    """Load figma_map.json mapping app screenshot names to Figma URLs or local PNGs."""
    path = Path(map_path)
    if not path.exists():
        raise FigmaError(f"Không tìm thấy file figma map: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise FigmaError(f"File figma map JSON không hợp lệ ({path}): {exc}") from exc
    if isinstance(data, dict):
        items = data.get("mappings")
    elif isinstance(data, list):
        items = data
    else:
        items = None
    if not isinstance(items, list):
        raise FigmaError("File figma map phải chứa mảng `mappings` (hoặc là JSON array).")
    return [item for item in items if isinstance(item, dict)]


def crop_system_bars(
    image_path: Path,
    dest_path: Path,
    top_ratio: float = 0.045,
    bottom_ratio: float = 0.035,
) -> Path:
    """Crop Android status bar (top) and gesture/nav bar (bottom) for cleaner Figma comparison."""
    src = Path(image_path)
    dst = Path(dest_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    top_ratio = max(0.0, min(0.25, float(top_ratio)))
    bottom_ratio = max(0.0, min(0.25, float(bottom_ratio)))

    if top_ratio <= 0.0 and bottom_ratio <= 0.0:
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
        return dst

    from PIL import Image  # type: ignore[import-not-found]

    with Image.open(src) as raw:
        rgb = raw.convert("RGB")
        w, h = rgb.size
        top_px = int(round(h * top_ratio))
        bot_px = int(round(h * bottom_ratio))
        if h - top_px - bot_px < 50:
            top_px = 0
            bot_px = 0
        cropped = rgb.crop((0, top_px, w, h - bot_px))
        cropped.save(dst, format="PNG")
    return dst


def build_side_by_side(
    figma_path: Path,
    app_path: Path,
    dest_path: Path,
    left_label: str = "FIGMA DESIGN",
    right_label: str = "APP THỰC TẾ",
) -> Path:
    """Create a labeled side-by-side comparison PNG (Figma left, App right)."""
    from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-not-found]

    dst = Path(dest_path)
    dst.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(figma_path) as left_raw, Image.open(app_path) as right_raw:
        left = left_raw.convert("RGB")
        right = right_raw.convert("RGB")

        target_h = min(1400, max(left.height, right.height))
        if target_h < 200:
            target_h = max(left.height, right.height)

        def fit_height(img: Image.Image, height: int) -> Image.Image:
            if img.height == height:
                return img
            ratio = height / float(max(1, img.height))
            new_w = max(1, int(round(img.width * ratio)))
            return img.resize((new_w, height), Image.Resampling.LANCZOS)

        left_r = fit_height(left, target_h)
        right_r = fit_height(right, target_h)

        header_h = max(36, min(64, int(target_h * 0.045)))
        gap = max(6, min(16, int(target_h * 0.01)))
        total_w = left_r.width + gap + right_r.width
        total_h = header_h + target_h

        canvas = Image.new("RGB", (total_w, total_h), (226, 232, 240))
        draw = ImageDraw.Draw(canvas)

        font_size = max(14, min(26, int(header_h * 0.45)))
        font: Any = None
        for cand in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ):
            if Path(cand).exists():
                try:
                    font = ImageFont.truetype(cand, size=font_size)
                    break
                except Exception:
                    continue
        if font is None:
            font = ImageFont.load_default()

        draw.rectangle([0, 0, left_r.width, header_h], fill=(30, 41, 59))
        draw.rectangle([left_r.width + gap, 0, total_w, header_h], fill=(15, 118, 110))
        draw.text((16, max(4, (header_h - font_size) // 2)), left_label, fill=(255, 255, 255), font=font)
        draw.text(
            (left_r.width + gap + 16, max(4, (header_h - font_size) // 2)),
            right_label,
            fill=(255, 255, 255),
            font=font,
        )

        canvas.paste(left_r, (0, header_h))
        canvas.paste(right_r, (left_r.width + gap, header_h))
        canvas.save(dst, format="PNG")
    return dst
