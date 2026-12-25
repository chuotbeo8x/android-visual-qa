"""Image utilities: perceptual dHash, Set-of-Mark overlays, and issue bounding boxes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .ui_tree import UIElement

SEVERITY_COLORS: dict[str, tuple[int, int, int]] = {
    "critical": (220, 38, 38),   # #DC2626
    "high": (234, 88, 12),       # #EA580C
    "medium": (217, 119, 6),     # #D97706
    "low": (37, 99, 235),        # #2563EB
}

SOM_PALETTE: tuple[tuple[int, int, int], ...] = (
    (220, 38, 38),
    (37, 99, 235),
    (5, 150, 105),
    (124, 58, 237),
    (217, 119, 6),
    (13, 148, 136),
)


def _require_pillow() -> tuple[Any, Any, Any]:
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Thiếu thư viện Pillow để vẽ khoanh vùng ảnh. Cài bằng: pip install Pillow>=10.0.0"
        ) from exc
    return (Image, ImageDraw, ImageFont)


def _load_font(image_font_mod: Any, size: int) -> Any:
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ):
        if Path(candidate).exists():
            try:
                return image_font_mod.truetype(candidate, size=size)
            except Exception:
                continue
    return image_font_mod.load_default()


def compute_image_dhash(image_path: Path, hash_size: int = 8) -> str:
    """Compute a difference hash (hex string) for perceptual screenshot comparison."""
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError:
        return ""

    try:
        with Image.open(image_path) as img:
            gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.BILINEAR)
            pixels = list(
                gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata()
            )
    except Exception:
        return ""

    bits = 0
    for row in range(hash_size):
        row_start = row * (hash_size + 1)
        for col in range(hash_size):
            bits = (bits << 1) | (1 if pixels[row_start + col] > pixels[row_start + col + 1] else 0)
    width_hex = (hash_size * hash_size + 3) // 4
    return f"{bits:0{width_hex}x}"


def get_image_size(image_path: Path) -> tuple[int, int] | None:
    """Return actual (width, height) of an image (fast PNG IHDR header fallback)."""
    path = Path(image_path)
    if not path.exists():
        return None
    try:
        from PIL import Image  # type: ignore[import-not-found]

        with Image.open(path) as img:
            w, h = img.size
            if w > 0 and h > 0:
                return (int(w), int(h))
    except Exception:
        pass
    try:
        import struct

        with path.open("rb") as fh:
            header = fh.read(24)
        if len(header) >= 24 and header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR":
            w, h = struct.unpack(">II", header[16:24])
            if w > 0 and h > 0:
                return (int(w), int(h))
    except Exception:
        pass
    return None


def normalize_bbox(bbox: Any) -> tuple[int, int, int, int] | None:
    """Validate and clamp a [ymin, xmin, ymax, xmax] bbox in 0..1000 space."""
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        ymin, xmin, ymax, xmax = (int(round(float(v))) for v in bbox)
    except (TypeError, ValueError):
        return None
    ymin = max(0, min(1000, ymin))
    xmin = max(0, min(1000, xmin))
    ymax = max(0, min(1000, ymax))
    xmax = max(0, min(1000, xmax))
    if ymin >= ymax or xmin >= xmax:
        return None
    return (ymin, xmin, ymax, xmax)


def draw_set_of_mark(
    image_path: Path,
    elements: list[UIElement],
    dest_path: Path,
) -> Path:
    """Render numbered bounding boxes over UI elements for accurate VLM targeting."""
    Image, ImageDraw, ImageFont = _require_pillow()
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(image_path) as base_img:
        img = base_img.convert("RGBA")
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        w, h = img.size
        font_size = max(14, min(28, int(min(w, h) * 0.022)))
        font = _load_font(ImageFont, font_size)
        line_width = max(2, int(min(w, h) * 0.003))

        for el in elements:
            x1, y1, x2, y2 = el.bounds
            x1 = max(0, min(w - 1, x1))
            y1 = max(0, min(h - 1, y1))
            x2 = max(x1 + 1, min(w, x2))
            y2 = max(y1 + 1, min(h, y2))
            color = SOM_PALETTE[(el.element_id - 1) % len(SOM_PALETTE)]

            draw.rectangle(
                [x1, y1, x2, y2],
                outline=(*color, 210),
                fill=(*color, 22),
                width=line_width,
            )

            tag = str(el.element_id)
            bbox_text = draw.textbbox((0, 0), tag, font=font)
            tw = bbox_text[2] - bbox_text[0]
            th = bbox_text[3] - bbox_text[1]
            pad_x = max(4, font_size // 4)
            pad_y = max(2, font_size // 6)
            tag_x1 = x1
            tag_y1 = max(0, y1 - th - pad_y * 2) if y1 > th + pad_y * 2 else y1
            tag_x2 = min(w, tag_x1 + tw + pad_x * 2)
            tag_y2 = min(h, tag_y1 + th + pad_y * 2)
            draw.rectangle([tag_x1, tag_y1, tag_x2, tag_y2], fill=(*color, 235))
            draw.text((tag_x1 + pad_x, tag_y1 + pad_y - bbox_text[1]), tag, fill=(255, 255, 255, 255), font=font)

        merged = Image.alpha_composite(img, overlay).convert("RGB")
        merged.save(dest_path, format="PNG")
    return dest_path


def draw_issue_annotations(
    image_path: Path,
    issues: list[dict[str, Any]],
    dest_path: Path,
) -> Path:
    """Draw severity-colored bounding boxes and `#N [SEVERITY]` badges onto screenshot."""
    Image, ImageDraw, ImageFont = _require_pillow()
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(image_path) as base_img:
        img = base_img.convert("RGBA")
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        w, h = img.size
        font_size = max(14, min(26, int(min(w, h) * 0.022)))
        font = _load_font(ImageFont, font_size)
        stroke = max(3, int(min(w, h) * 0.005))

        for idx, issue in enumerate(issues, start=1):
            norm = normalize_bbox(issue.get("bbox"))
            if norm is None:
                continue
            ymin, xmin, ymax, xmax = norm
            x1 = int(xmin * w / 1000)
            y1 = int(ymin * h / 1000)
            x2 = max(x1 + 2, int(xmax * w / 1000))
            y2 = max(y1 + 2, int(ymax * h / 1000))

            severity = str(issue.get("severity", "medium")).strip().lower()
            color = SEVERITY_COLORS.get(severity, SEVERITY_COLORS["medium"])

            draw.rectangle(
                [x1, y1, x2, y2],
                outline=(*color, 240),
                fill=(*color, 34),
                width=stroke,
            )

            badge = f"#{idx} [{severity.upper()}]"
            tb = draw.textbbox((0, 0), badge, font=font)
            tw = tb[2] - tb[0]
            th = tb[3] - tb[1]
            pad_x = max(6, font_size // 3)
            pad_y = max(3, font_size // 5)
            bx1 = min(max(0, x1), max(0, w - tw - pad_x * 2))
            by1 = y1 - th - pad_y * 2 if y1 >= th + pad_y * 2 + 2 else y1
            bx2 = min(w, bx1 + tw + pad_x * 2)
            by2 = min(h, by1 + th + pad_y * 2)
            draw.rectangle([bx1, by1, bx2, by2], fill=(*color, 245))
            draw.text((bx1 + pad_x, by1 + pad_y - tb[1]), badge, fill=(255, 255, 255, 255), font=font)

        merged = Image.alpha_composite(img, overlay).convert("RGB")
        merged.save(dest_path, format="PNG")
    return dest_path
