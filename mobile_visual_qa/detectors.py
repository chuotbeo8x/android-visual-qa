"""Deterministic static UI tree, pixel anomaly, and baseline visual diff detectors."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .ui_tree import UIElement

_BOUNDS_RE = re.compile(r"^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$")

_SUSPICIOUS_TEXT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("NaN", re.compile(r"\bNaN\b")),
    ("undefined", re.compile(r"\bundefined\b")),
    ("Instance of '...'", re.compile(r"Instance of '[^']*'")),
    ("TODO / FIXME", re.compile(r"\b(?:TODO|FIXME)\s*:")),
    ("Lorem ipsum", re.compile(r"\blorem ipsum\b", re.IGNORECASE)),
    ("Raw format token", re.compile(r"(?:^|\s)(?:%s|%d|\{\d+\})(?:\s|$)")),
    ("Raw null literal", re.compile(r"^\s*null\s*$", re.IGNORECASE)),
)


@dataclass
class DetectedIssue:
    severity: str  # "critical" | "high" | "medium" | "low"
    category: str
    title: str
    description: str
    suggestion: str = ""
    bbox: tuple[int, int, int, int] | None = None  # [ymin, xmin, ymax, xmax] in 0..1000
    source: str = "static"  # "static" | "pixel" | "diff"

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "category": self.category,
            "title": self.title,
            "description": self.description,
            "suggestion": self.suggestion,
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "source": self.source,
        }


@dataclass
class DetectorConfig:
    enabled: bool = True
    check_touch_targets: bool = True
    min_touch_dp: float = 44.0
    check_clipping: bool = True
    check_overlaps: bool = True
    overlap_ratio_threshold: float = 0.35
    check_missing_labels: bool = True
    check_suspicious_text: bool = True
    check_blank_screen: bool = True
    check_flutter_overflow_stripes: bool = True
    check_contrast: bool = True
    min_contrast_ratio: float = 3.0
    ignore_regions: list[tuple[int, int, int, int]] = field(default_factory=list)
    baseline_diff_threshold: float = 0.02

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "check_touch_targets": self.check_touch_targets,
            "min_touch_dp": self.min_touch_dp,
            "check_clipping": self.check_clipping,
            "check_overlaps": self.check_overlaps,
            "overlap_ratio_threshold": self.overlap_ratio_threshold,
            "check_missing_labels": self.check_missing_labels,
            "check_suspicious_text": self.check_suspicious_text,
            "check_blank_screen": self.check_blank_screen,
            "check_flutter_overflow_stripes": self.check_flutter_overflow_stripes,
            "check_contrast": self.check_contrast,
            "min_contrast_ratio": self.min_contrast_ratio,
            "ignore_regions": [list(r) for r in self.ignore_regions],
            "baseline_diff_threshold": self.baseline_diff_threshold,
        }


def parse_ignore_regions(raw: Any) -> list[tuple[int, int, int, int]]:
    """Parse normalized [ymin, xmin, ymax, xmax] (0..1000) ignore regions."""
    if not raw:
        return []
    items: list[Any]
    if isinstance(raw, str):
        items = [ln.strip() for ln in raw.replace(";", "\n").splitlines() if ln.strip()]
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return []

    regions: list[tuple[int, int, int, int]] = []
    for item in items:
        nums: list[int] = []
        if isinstance(item, str):
            parts = [p.strip() for p in item.replace(" ", ",").split(",") if p.strip()]
            if len(parts) != 4:
                continue
            try:
                nums = [int(float(p)) for p in parts]
            except ValueError:
                continue
        elif isinstance(item, (list, tuple)) and len(item) == 4:
            try:
                nums = [int(float(p)) for p in item]
            except (TypeError, ValueError):
                continue
        else:
            continue
        y1, x1, y2, x2 = [max(0, min(1000, n)) for n in nums]
        if y2 > y1 and x2 > x1:
            regions.append((y1, x1, y2, x2))
    return regions


def _srgb_channel_to_linear(c: int) -> float:
    s = max(0.0, min(1.0, c / 255.0))
    return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4


def wcag_contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    """Compute exact W3C WCAG 2.2 contrast ratio between two RGB colors (1.0..21.0)."""
    l1 = (
        0.2126 * _srgb_channel_to_linear(rgb1[0])
        + 0.7152 * _srgb_channel_to_linear(rgb1[1])
        + 0.0722 * _srgb_channel_to_linear(rgb1[2])
    )
    l2 = (
        0.2126 * _srgb_channel_to_linear(rgb2[0])
        + 0.7152 * _srgb_channel_to_linear(rgb2[1])
        + 0.0722 * _srgb_channel_to_linear(rgb2[2])
    )
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _to_norm_bbox(
    bounds: tuple[int, int, int, int], screen_size: tuple[int, int]
) -> tuple[int, int, int, int] | None:
    sw, sh = max(1, screen_size[0]), max(1, screen_size[1])
    x1, y1, x2, y2 = bounds
    ymin = max(0, min(1000, int(round(y1 * 1000 / sh))))
    xmin = max(0, min(1000, int(round(x1 * 1000 / sw))))
    ymax = max(0, min(1000, int(round(y2 * 1000 / sh))))
    xmax = max(0, min(1000, int(round(x2 * 1000 / sw))))
    if ymin >= ymax or xmin >= xmax:
        return None
    return (ymin, xmin, ymax, xmax)


def _contains(outer: tuple[int, int, int, int], inner: tuple[int, int, int, int], tol: int = 4) -> bool:
    return (
        outer[0] <= inner[0] + tol
        and outer[1] <= inner[1] + tol
        and outer[2] >= inner[2] - tol
        and outer[3] >= inner[3] - tol
    )


def _intersection_area(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> int:
    ix1 = max(a[0], b[0])
    iy1 = max(a[1], b[1])
    ix2 = min(a[2], b[2])
    iy2 = min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0
    return (ix2 - ix1) * (iy2 - iy1)


def _detect_clipped_raw_xml(
    raw_xml: str,
    screen_size: tuple[int, int],
    tolerance_px: int = 8,
) -> list[DetectedIssue]:
    if not raw_xml or "<" not in raw_xml:
        return []
    try:
        root = ET.fromstring(raw_xml[raw_xml.find("<") :])
    except ET.ParseError:
        return []

    sw, sh = screen_size
    issues: list[DetectedIssue] = []
    seen: set[tuple[str, tuple[int, int, int, int]]] = set()

    for node in root.iter("node"):
        raw_bounds = (node.attrib.get("bounds") or "").strip()
        match = _BOUNDS_RE.match(raw_bounds)
        if not match:
            continue
        x1, y1, x2, y2 = (int(g) for g in match.groups())
        if x2 <= x1 or y2 <= y1:
            continue

        text = " ".join((node.attrib.get("text") or "").split()).strip()
        desc = " ".join((node.attrib.get("content-desc") or "").split()).strip()
        label = text or desc
        clickable = (node.attrib.get("clickable") or "").lower() == "true"
        if not (label or clickable):
            continue

        # Ignore full-screen/scrollable offscreen list containers.
        if (x2 - x1) >= sw * 0.98 and (y2 - y1) >= sh * 0.92:
            continue

        clipped_sides: list[str] = []
        if x1 < -tolerance_px:
            clipped_sides.append("trái")
        if y1 < -tolerance_px:
            clipped_sides.append("trên")
        if x2 > sw + tolerance_px:
            clipped_sides.append("phải")
        if y2 > sh + tolerance_px:
            clipped_sides.append("dưới")

        # Only flag if at least partially on-screen (otherwise it's just off-screen recycled item).
        partially_visible = x2 > 0 and x1 < sw and y2 > 0 and y1 < sh
        if clipped_sides and partially_visible:
            clamped = (max(0, x1), max(0, y1), min(sw, x2), min(sh, y2))
            key = (label[:40], clamped)
            if key in seen:
                continue
            seen.add(key)
            issues.append(
                DetectedIssue(
                    severity="high",
                    category="overflow",
                    title=f"Phần tử tràn/bị cắt cạnh {', '.join(clipped_sides)}",
                    description=(
                        f"Phần tử {label[:50]!r} có bounds [{x1},{y1}][{x2},{y2}] vượt ngoài màn {sw}x{sh}."
                    ),
                    suggestion="Kiểm tra ràng buộc chiều rộng/cao (Expanded, Flexible, Wrap hoặc SafeArea).",
                    bbox=_to_norm_bbox(clamped, screen_size),
                    source="static",
                )
            )
            if len(issues) >= 5:
                break
    return issues


def detect_static_ui_issues(
    elements: list[UIElement],
    raw_xml: str,
    screen_size: tuple[int, int],
    density_dpi: int = 420,
    cfg: DetectorConfig | None = None,
) -> list[DetectedIssue]:
    """Detect deterministic UI bugs from uiautomator XML and parsed UIElements."""
    cfg = cfg or DetectorConfig()
    if not cfg.enabled:
        return []

    issues: list[DetectedIssue] = []
    dpi = max(120, int(density_dpi or 420))
    px_per_dp = dpi / 160.0
    status_bar_px = int(round(24 * px_per_dp))

    # 1. Small touch targets
    if cfg.check_touch_targets:
        small_count = 0
        for el in elements:
            if not el.clickable or el.scrollable:
                continue
            # Ignore tiny top status-bar chrome.
            if el.bounds[3] <= status_bar_px:
                continue
            w_dp = el.width / px_per_dp
            h_dp = el.height / px_per_dp
            if w_dp < cfg.min_touch_dp or h_dp < cfg.min_touch_dp:
                issues.append(
                    DetectedIssue(
                        severity="medium",
                        category="design_rule",
                        title=f"Vùng chạm nhỏ ({w_dp:.0f}x{h_dp:.0f}dp)",
                        description=(
                            f"Nút {el.label[:40]!r} chỉ có kích thước {w_dp:.1f}x{h_dp:.1f}dp "
                            f"(chuẩn tối thiểu {cfg.min_touch_dp:.0f}dp)."
                        ),
                        suggestion="Tăng kích thước tối thiểu vùng chạm lên >= 48x48dp (padding hoặc SizedBox).",
                        bbox=_to_norm_bbox(el.bounds, screen_size),
                        source="static",
                    )
                )
                small_count += 1
                if small_count >= 5:
                    break

    # 2. Clipped / out-of-bounds nodes from raw XML
    if cfg.check_clipping and raw_xml:
        issues.extend(_detect_clipped_raw_xml(raw_xml, screen_size))

    # 3. Overlapping clickable targets (non-nested)
    if cfg.check_overlaps:
        clickables = [el for el in elements if el.clickable and not el.scrollable and el.area > 0]
        overlap_count = 0
        for i in range(len(clickables)):
            a = clickables[i]
            for j in range(i + 1, len(clickables)):
                b = clickables[j]
                if _contains(a.bounds, b.bounds) or _contains(b.bounds, a.bounds):
                    continue
                inter = _intersection_area(a.bounds, b.bounds)
                if inter <= 0:
                    continue
                ratio = inter / float(min(a.area, b.area))
                if ratio >= cfg.overlap_ratio_threshold:
                    union_bounds = (
                        min(a.bounds[0], b.bounds[0]),
                        min(a.bounds[1], b.bounds[1]),
                        max(a.bounds[2], b.bounds[2]),
                        max(a.bounds[3], b.bounds[3]),
                    )
                    issues.append(
                        DetectedIssue(
                            severity="high",
                            category="overlap",
                            title="Hai nút bấm chồng lấp lên nhau",
                            description=(
                                f"{a.label[:30]!r} và {b.label[:30]!r} đè nhau khoảng {ratio * 100:.0f}% diện tích."
                            ),
                            suggestion="Tách khoảng cách giữa hai phần tử tương tác bằng Stack/Row/Column hợp lý.",
                            bbox=_to_norm_bbox(union_bounds, screen_size),
                            source="static",
                        )
                    )
                    overlap_count += 1
                    break
            if overlap_count >= 5:
                break

    # 4. Missing accessibility labels on clickable icon-only controls
    if cfg.check_missing_labels:
        missing_count = 0
        for el in elements:
            if not el.clickable or el.scrollable or el.editable:
                continue
            if not el.text and not el.content_desc and not el.label:
                issues.append(
                    DetectedIssue(
                        severity="low",
                        category="design_rule",
                        title="Nút bấm thiếu nhãn trợ năng (TalkBack)",
                        description=(
                            f"Phần tử {el.class_name.rsplit('.', 1)[-1]} tại {list(el.bounds)} "
                            "không có text hoặc content-desc."
                        ),
                        suggestion="Thêm tooltip hoặc Semantics(label: ...) cho nút chỉ có icon.",
                        bbox=_to_norm_bbox(el.bounds, screen_size),
                        source="static",
                    )
                )
                missing_count += 1
                if missing_count >= 4:
                    break

    # 5. Suspicious leaked runtime/placeholder text
    if cfg.check_suspicious_text:
        seen_text: set[tuple[str, str]] = set()
        for el in elements:
            for raw_val in (el.text, el.content_desc):
                if not raw_val:
                    continue
                for label_kind, pattern in _SUSPICIOUS_TEXT_PATTERNS:
                    if pattern.search(raw_val):
                        key = (label_kind, raw_val[:60])
                        if key in seen_text:
                            continue
                        seen_text.add(key)
                        issues.append(
                            DetectedIssue(
                                severity="high" if label_kind in ("NaN", "undefined", "Instance of '...'", "Raw null literal") else "medium",
                                category="copy",
                                title=f"Lộ chuỗi lỗi/giữ chỗ: {label_kind}",
                                description=f"Tìm thấy chuỗi đáng ngờ: {raw_val[:100]!r}",
                                suggestion="Kiểm tra format dữ liệu null/fallback và bỏ chữ giữ chỗ trước khi phát hành.",
                                bbox=_to_norm_bbox(el.bounds, screen_size),
                                source="static",
                            )
                        )
                        break

    return issues


def _is_flutter_yellow(r: int, g: int, b: int) -> bool:
    return r >= 215 and g >= 195 and b <= 65 and (r - b) >= 150


def _is_flutter_black(r: int, g: int, b: int) -> bool:
    return r <= 40 and g <= 40 and b <= 40


def _detect_flutter_overflow_stripes(image_path: Path) -> DetectedIssue | None:
    """Detect Flutter RenderFlex yellow-black diagonal hazard overflow stripes."""
    from PIL import Image  # type: ignore[import-not-found]

    with Image.open(image_path) as raw:
        rgb = raw.convert("RGB")
        w, h = rgb.size
        # Downscale very large screenshots for fast scanning while keeping stripes crisp.
        max_dim = 720
        if max(w, h) > max_dim:
            scale = max_dim / float(max(w, h))
            sw, sh = max(1, int(w * scale)), max(1, int(h * scale))
            scan = rgb.resize((sw, sh), Image.Resampling.NEAREST)
        else:
            scan = rgb
            sw, sh = w, h

        px = scan.load()
        assert px is not None

        # A real Flutter overflow bar has MANY rapid alternating yellow <-> black transitions
        # within a single row or column, unlike a plain solid yellow button.
        hit_rows: list[tuple[int, int, int]] = []  # (y, min_x, max_x)
        for y in range(sh):
            transitions = 0
            yellow_count = 0
            black_count = 0
            last_state = 0  # 0=other, 1=yellow, 2=black
            min_x = sw
            max_x = 0
            for x in range(sw):
                r, g, b = px[x, y]
                if _is_flutter_yellow(r, g, b):
                    state = 1
                    yellow_count += 1
                    min_x = min(min_x, x)
                    max_x = max(max_x, x)
                elif _is_flutter_black(r, g, b):
                    state = 2
                    black_count += 1
                    min_x = min(min_x, x)
                    max_x = max(max_x, x)
                else:
                    state = 0
                if state in (1, 2) and last_state in (1, 2) and state != last_state:
                    transitions += 1
                if state in (1, 2):
                    last_state = state
                else:
                    last_state = 0
            if transitions >= 6 and yellow_count >= 12 and black_count >= 12:
                hit_rows.append((y, min_x, max_x))

        # Also check vertical overflow bars (right/left edge).
        hit_cols: list[tuple[int, int, int]] = []  # (x, min_y, max_y)
        if len(hit_rows) < 4:
            for x in range(sw):
                transitions = 0
                yellow_count = 0
                black_count = 0
                last_state = 0
                min_y = sh
                max_y = 0
                for y in range(sh):
                    r, g, b = px[x, y]
                    if _is_flutter_yellow(r, g, b):
                        state = 1
                        yellow_count += 1
                        min_y = min(min_y, y)
                        max_y = max(max_y, y)
                    elif _is_flutter_black(r, g, b):
                        state = 2
                        black_count += 1
                        min_y = min(min_y, y)
                        max_y = max(max_y, y)
                    else:
                        state = 0
                    if state in (1, 2) and last_state in (1, 2) and state != last_state:
                        transitions += 1
                    if state in (1, 2):
                        last_state = state
                    else:
                        last_state = 0
                if transitions >= 6 and yellow_count >= 12 and black_count >= 12:
                    hit_cols.append((x, min_y, max_y))

        if len(hit_rows) >= 4:
            ys = [r[0] for r in hit_rows]
            x1 = min(r[1] for r in hit_rows)
            x2 = max(r[2] for r in hit_rows)
            y1, y2 = min(ys), max(ys)
            bbox = (
                max(0, int(y1 * 1000 / sh)),
                max(0, int(x1 * 1000 / sw)),
                min(1000, max(int(y1 * 1000 / sh) + 10, int((y2 + 1) * 1000 / sh))),
                min(1000, max(int(x1 * 1000 / sw) + 10, int((x2 + 1) * 1000 / sw))),
            )
            return DetectedIssue(
                severity="critical",
                category="overflow",
                title="Phát hiện dải sọc vàng-đen Flutter RenderFlex overflow",
                description=(
                    f"Bộ dò pixel tìm thấy {len(hit_rows)} hàng có sọc cảnh báo vàng-đen xen kẽ "
                    "(đặc trưng của lỗi tràn bố cục Flutter)."
                ),
                suggestion="Bọc nội dung bằng Expanded/Flexible hoặc cho phép cuộn (SingleChildScrollView / ListView).",
                bbox=bbox,
                source="pixel",
            )

        if len(hit_cols) >= 4:
            xs = [c[0] for c in hit_cols]
            y1 = min(c[1] for c in hit_cols)
            y2 = max(c[2] for c in hit_cols)
            x1, x2 = min(xs), max(xs)
            bbox = (
                max(0, int(y1 * 1000 / sh)),
                max(0, int(x1 * 1000 / sw)),
                min(1000, max(int(y1 * 1000 / sh) + 10, int((y2 + 1) * 1000 / sh))),
                min(1000, max(int(x1 * 1000 / sw) + 10, int((x2 + 1) * 1000 / sw))),
            )
            return DetectedIssue(
                severity="critical",
                category="overflow",
                title="Phát hiện dải sọc vàng-đen Flutter RenderFlex overflow (cạnh dọc)",
                description=(
                    f"Bộ dò pixel tìm thấy {len(hit_cols)} cột có sọc cảnh báo vàng-đen xen kẽ."
                ),
                suggestion="Kiểm tra Row bị tràn ngang; dùng Expanded/Flexible hoặc rút gọn nhãn.",
                bbox=bbox,
                source="pixel",
            )
    return None


def detect_pixel_issues(
    image_path: Path,
    cfg: DetectorConfig | None = None,
) -> list[DetectedIssue]:
    """Detect blank/frozen screens and Flutter yellow-black overflow stripes."""
    cfg = cfg or DetectorConfig()
    if not cfg.enabled or not Path(image_path).exists():
        return []

    try:
        from PIL import Image, ImageStat  # type: ignore[import-not-found]
    except ImportError:
        return []

    issues: list[DetectedIssue] = []

    if cfg.check_blank_screen:
        try:
            with Image.open(image_path) as raw:
                gray = raw.convert("L")
                stddev = float(ImageStat.Stat(gray).stddev[0])
                mean = float(ImageStat.Stat(gray).mean[0])
            if stddev < 3.0:
                tone = "trắng" if mean > 200 else ("đen" if mean < 55 else "đơn sắc")
                issues.append(
                    DetectedIssue(
                        severity="critical",
                        category="blank_screen",
                        title=f"Màn hình {tone} / trống bất thường",
                        description=(
                            f"Độ lệch chuẩn độ sáng toàn màn chỉ {stddev:.2f} (mean={mean:.1f}) — "
                            "có dấu hiệu crash hiển thị, kẹt loading hoặc màn đen."
                        ),
                        suggestion="Kiểm tra logcat tại bước này và luồng khởi tạo màn hình.",
                        bbox=(0, 0, 1000, 1000),
                        source="pixel",
                    )
                )
        except Exception:
            pass

    if cfg.check_flutter_overflow_stripes:
        try:
            stripe_issue = _detect_flutter_overflow_stripes(image_path)
            if stripe_issue is not None:
                issues.append(stripe_issue)
        except Exception:
            pass

    return issues


def detect_contrast_issues(
    image_path: Path,
    elements: list[UIElement],
    screen_size: tuple[int, int],
    cfg: DetectorConfig | None = None,
) -> list[DetectedIssue]:
    """Estimate foreground/background WCAG 2.2 contrast on visible text/button elements."""
    cfg = cfg or DetectorConfig()
    if not cfg.enabled or not cfg.check_contrast or not elements or not Path(image_path).exists():
        return []
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError:
        return []

    issues: list[DetectedIssue] = []
    min_ratio = max(1.5, float(cfg.min_contrast_ratio))
    try:
        with Image.open(image_path) as raw:
            img = raw.convert("RGB")
            iw, ih = img.size
            checked = 0
            for el in elements:
                if checked >= 30 or len(issues) >= 8:
                    break
                label = (el.text or el.label or "").strip()
                if not label:
                    continue
                short = (el.short_type or "").lower()
                if not (el.clickable or "text" in short or "button" in short or "switch" in short):
                    continue
                x1, y1, x2, y2 = el.bounds
                x1 = max(0, min(iw - 1, x1))
                y1 = max(0, min(ih - 1, y1))
                x2 = max(x1 + 1, min(iw, x2))
                y2 = max(y1 + 1, min(ih, y2))
                w = x2 - x1
                h = y2 - y1
                if w < 16 or h < 12 or w > iw * 0.95 or h > ih * 0.35:
                    continue
                checked += 1
                crop = img.crop((x1, y1, x2, y2))
                if crop.width > 80 or crop.height > 40:
                    crop = crop.resize((min(80, crop.width), min(40, crop.height)), Image.Resampling.BILINEAR)
                cw, ch = crop.size
                px = crop.load()
                assert px is not None
                border_pixels: list[tuple[int, int, int]] = []
                for bx in range(cw):
                    border_pixels.append(px[bx, 0])
                    border_pixels.append(px[bx, ch - 1])
                for by in range(1, ch - 1):
                    border_pixels.append(px[0, by])
                    border_pixels.append(px[cw - 1, by])
                if not border_pixels:
                    continue
                br = sorted(p[0] for p in border_pixels)[len(border_pixels) // 2]
                bg = sorted(p[1] for p in border_pixels)[len(border_pixels) // 2]
                bb = sorted(p[2] for p in border_pixels)[len(border_pixels) // 2]
                bg_rgb = (br, bg, bb)

                # Pick the pixel farthest in RGB distance from background as foreground text sample.
                best_fg = bg_rgb
                best_dist = 0
                step_x = max(1, cw // 16)
                step_y = max(1, ch // 10)
                for sy in range(1, ch - 1, step_y):
                    for sx in range(1, cw - 1, step_x):
                        p = px[sx, sy]
                        dist = abs(p[0] - br) + abs(p[1] - bg) + abs(p[2] - bb)
                        if dist > best_dist:
                            best_dist = dist
                            best_fg = p

                # Skip uniform/blank swatches where no distinct glyph pixels exist.
                if best_dist < 18:
                    continue

                ratio = wcag_contrast_ratio(best_fg, bg_rgb)
                if ratio < min_ratio:
                    sev = "high" if ratio < 2.2 else "medium"
                    issues.append(
                        DetectedIssue(
                            severity=sev,
                            category="contrast",
                            title=f"Độ tương phản thấp ({ratio:.2f}:1) ở '{label[:32]}'",
                            description=(
                                f"Chữ/icon màu rgb{best_fg} trên nền rgb{bg_rgb} chỉ đạt tỷ lệ tương phản "
                                f"{ratio:.2f}:1 (ngưỡng WCAG tối thiểu {min_ratio:.1f}:1)."
                            ),
                            suggestion="Tăng độ đậm/sáng của chữ hoặc đổi màu nền để đạt chuẩn WCAG 2.2 AA (>= 4.5:1 chữ thường, >= 3.0:1 chữ lớn).",
                            bbox=_to_norm_bbox(el.bounds, screen_size),
                            source="static",
                        )
                    )
    except Exception:
        return []
    return issues


def compute_perceptual_ssim(
    cur_rgb: Any,
    base_rgb: Any,
    mask_boxes_px: list[tuple[int, int, int, int]] | None = None,
) -> float:
    """Compute pure-Pillow 8x8 block grayscale SSIM (0.0..1.0), skipping masked regions."""
    from PIL import Image  # type: ignore[import-not-found]

    ow, oh = cur_rgb.size
    max_dim = 256
    scale = min(1.0, max_dim / max(1, ow, oh))
    tw = max(8, int(round(ow * scale)))
    th = max(8, int(round(oh * scale)))

    g1 = cur_rgb.convert("L").resize((tw, th), Image.Resampling.BILINEAR)
    g2 = base_rgb.convert("L").resize((tw, th), Image.Resampling.BILINEAR)
    p1 = g1.load()
    p2 = g2.load()
    assert p1 is not None and p2 is not None

    scaled_masks: list[tuple[int, int, int, int]] = []
    for mx1, my1, mx2, my2 in mask_boxes_px or []:
        scaled_masks.append(
            (
                int(mx1 * scale),
                int(my1 * scale),
                int(mx2 * scale),
                int(my2 * scale),
            )
        )

    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    block = 8
    total = 0.0
    count = 0

    for by in range(0, th - block + 1, block):
        for bx in range(0, tw - block + 1, block):
            cx = bx + block // 2
            cy = by + block // 2
            if any(mx1 <= cx <= mx2 and my1 <= cy <= my2 for mx1, my1, mx2, my2 in scaled_masks):
                continue
            vals1: list[int] = []
            vals2: list[int] = []
            for dy in range(block):
                for dx in range(block):
                    vals1.append(p1[bx + dx, by + dy])
                    vals2.append(p2[bx + dx, by + dy])
            n = float(len(vals1))
            mu1 = sum(vals1) / n
            mu2 = sum(vals2) / n
            var1 = sum((a - mu1) ** 2 for a in vals1) / n
            var2 = sum((b - mu2) ** 2 for b in vals2) / n
            cov = sum((a - mu1) * (b - mu2) for a, b in zip(vals1, vals2)) / n
            num = (2.0 * mu1 * mu2 + c1) * (2.0 * cov + c2)
            den = (mu1 * mu1 + mu2 * mu2 + c1) * (var1 + var2 + c2)
            total += num / den if den > 0 else 1.0
            count += 1

    if count == 0:
        return 1.0
    return max(0.0, min(1.0, total / count))


def compare_with_baseline(
    current_path: Path,
    baseline_path: Path,
    diff_dest: Path,
    threshold: float = 0.02,
    ignore_regions: list[tuple[int, int, int, int]] | None = None,
) -> tuple[float, Path | None, DetectedIssue | None]:
    """Compare current screenshot against baseline PNG with optional dynamic masking and SSIM.

    Returns (diff_ratio, diff_image_path_or_none, detected_issue_or_none).
    """
    from PIL import Image, ImageChops, ImageDraw  # type: ignore[import-not-found]

    current_path = Path(current_path)
    baseline_path = Path(baseline_path)
    if not current_path.exists() or not baseline_path.exists():
        return (0.0, None, None)

    with Image.open(current_path) as cur_raw, Image.open(baseline_path) as base_raw:
        cur = cur_raw.convert("RGB")
        base = base_raw.convert("RGB")
        size_mismatch = cur.size != base.size
        if size_mismatch:
            base = base.resize(cur.size, Image.Resampling.BILINEAR)

        w, h = cur.size
        mask_boxes_px: list[tuple[int, int, int, int]] = []
        for ry1, rx1, ry2, rx2 in ignore_regions or []:
            px1 = max(0, min(w, int(round(rx1 * w / 1000.0))))
            py1 = max(0, min(h, int(round(ry1 * h / 1000.0))))
            px2 = max(px1, min(w, int(round(rx2 * w / 1000.0))))
            py2 = max(py1, min(h, int(round(ry2 * h / 1000.0))))
            if px2 > px1 and py2 > py1:
                mask_boxes_px.append((px1, py1, px2, py2))

        diff = ImageChops.difference(cur, base)
        if mask_boxes_px:
            diff_draw = ImageDraw.Draw(diff)
            for box in mask_boxes_px:
                diff_draw.rectangle(box, fill=(0, 0, 0))

        total_pixels = max(1, w * h)
        diff_data = (
            diff.get_flattened_data() if hasattr(diff, "get_flattened_data") else diff.getdata()
        )
        changed_count = 0
        mask_vals = bytearray(total_pixels)
        min_x, min_y = w, h
        max_x, max_y = -1, -1

        for idx, (r, g, b) in enumerate(diff_data):
            if r > 18 or g > 18 or b > 18:
                changed_count += 1
                mask_vals[idx] = 255
                y, x = divmod(idx, w)
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y

        diff_ratio = changed_count / float(total_pixels)
        ssim = compute_perceptual_ssim(cur, base, mask_boxes_px=mask_boxes_px)
        diff_out: Path | None = None
        issue: DetectedIssue | None = None

        if diff_ratio > 0.001 or size_mismatch:
            diff_dest = Path(diff_dest)
            diff_dest.parent.mkdir(parents=True, exist_ok=True)
            # Dim current screenshot and overlay magenta highlight on changed regions.
            dimmed = cur.point(lambda c: int(c * 0.45))
            magenta = Image.new("RGB", cur.size, (255, 0, 170))
            mask = Image.frombytes("L", cur.size, bytes(mask_vals))
            blended = Image.composite(magenta, dimmed, mask)
            draw = ImageDraw.Draw(blended)
            for box in mask_boxes_px:
                draw.rectangle(box, outline=(148, 163, 184), width=max(2, min(w, h) // 300))
            if max_x >= min_x and max_y >= min_y:
                draw.rectangle([min_x, min_y, max_x, max_y], outline=(255, 220, 0), width=max(2, min(w, h) // 250))
            blended.save(diff_dest, format="PNG")
            diff_out = diff_dest

        # Suppress minor subpixel/antialiasing false positives when perceptual SSIM is nearly identical.
        suppressed_aa = (not size_mismatch) and (ssim >= 0.995)
        if (diff_ratio >= threshold and not suppressed_aa) or size_mismatch:
            bbox = None
            if max_x >= min_x and max_y >= min_y:
                bbox = (
                    max(0, int(min_y * 1000 / h)),
                    max(0, int(min_x * 1000 / w)),
                    min(1000, max(int(min_y * 1000 / h) + 5, int((max_y + 1) * 1000 / h))),
                    min(1000, max(int(min_x * 1000 / w) + 5, int((max_x + 1) * 1000 / w))),
                )
            sev = "high" if diff_ratio >= max(0.15, threshold * 3) else "medium"
            note = " (khác kích thước ảnh baseline)" if size_mismatch else ""
            mask_note = f", đã che {len(mask_boxes_px)} vùng động" if mask_boxes_px else ""
            issue = DetectedIssue(
                severity=sev,
                category="regression",
                title=f"Khác biệt {diff_ratio * 100:.1f}% so với ảnh baseline",
                description=(
                    f"Phát hiện {changed_count}/{total_pixels} pixel thay đổi vượt ngưỡng "
                    f"({threshold * 100:.1f}%), SSIM={ssim:.3f}{mask_note}{note}."
                ),
                suggestion="Kiểm tra xem thay đổi giao diện này là chủ ý hay lỗi hồi quy (regression).",
                bbox=bbox,
                source="diff",
            )

        return (diff_ratio, diff_out, issue)
