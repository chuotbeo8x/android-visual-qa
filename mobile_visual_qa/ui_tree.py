"""Parse Android uiautomator XML trees (native Views and Flutter Semantics)."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

_BOUNDS_RE = re.compile(r"^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$")


@dataclass
class UIElement:
    element_id: int
    label: str
    text: str
    content_desc: str
    resource_id: str
    class_name: str
    bounds: tuple[int, int, int, int]
    clickable: bool = False
    scrollable: bool = False
    editable: bool = False
    checkable: bool = False
    long_clickable: bool = False
    focused: bool = False

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    @property
    def width(self) -> int:
        return max(0, self.bounds[2] - self.bounds[0])

    @property
    def height(self) -> int:
        return max(0, self.bounds[3] - self.bounds[1])

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def short_type(self) -> str:
        if self.editable:
            return "input"
        if self.checkable:
            return "toggle"
        if self.scrollable:
            return "scroll"
        if self.clickable:
            return "btn"
        name = self.class_name.rsplit(".", 1)[-1].lower()
        if "text" in name:
            return "text"
        if "image" in name:
            return "img"
        return "view"


def _parse_bool(value: str | None) -> bool:
    return (value or "").strip().lower() == "true"


def _parse_bounds(raw: str | None) -> tuple[int, int, int, int] | None:
    if not raw:
        return None
    match = _BOUNDS_RE.match(raw.strip())
    if not match:
        return None
    x1, y1, x2, y2 = (int(g) for g in match.groups())
    return (x1, y1, x2, y2)


def _clean_label(value: str) -> str:
    return " ".join(value.split()).strip()


def _is_editable_class(class_name: str) -> bool:
    lower = class_name.lower()
    return any(token in lower for token in ("edittext", "textfield", "searchview"))


def _bounds_near_equal(
    a: tuple[int, int, int, int], b: tuple[int, int, int, int], tol: int = 8
) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _element_priority(el: UIElement) -> tuple[int, int, int]:
    """Higher score keeps the better node when deduplicating overlapping bounds."""
    has_label = 1 if el.label else 0
    action_score = (
        (4 if el.editable else 0)
        + (3 if el.clickable else 0)
        + (2 if el.checkable else 0)
        + (1 if el.scrollable else 0)
    )
    return (action_score, has_label, len(el.label))


def parse_uiautomator_xml(
    xml_text: str,
    screen_width: int = 1080,
    screen_height: int = 2400,
    max_elements: int = 60,
) -> list[UIElement]:
    """Parse uiautomator XML into a deduplicated, bounded list of UIElements.

    Handles both Android native Views (text/resource-id) and Flutter Semantics
    nodes (often content-desc only, with empty resource-id).
    """
    if not xml_text or not xml_text.strip():
        return []

    xml_start = xml_text.find("<")
    if xml_start < 0:
        return []
    xml_payload = xml_text[xml_start:]

    try:
        root = ET.fromstring(xml_payload)
    except ET.ParseError:
        return []

    candidates: list[UIElement] = []

    def walk(node: ET.Element) -> None:
        children = list(node)
        if node.tag == "node":
            bounds = _parse_bounds(node.attrib.get("bounds"))
            if bounds is not None:
                x1, y1, x2, y2 = bounds
                # Clamp partially visible nodes to screen dimensions.
                cx1 = max(0, min(screen_width, x1))
                cy1 = max(0, min(screen_height, y1))
                cx2 = max(0, min(screen_width, x2))
                cy2 = max(0, min(screen_height, y2))
                if cx2 > cx1 and cy2 > cy1:
                    clamped = (cx1, cy1, cx2, cy2)
                    text = _clean_label(node.attrib.get("text", ""))
                    content_desc = _clean_label(node.attrib.get("content-desc", ""))
                    resource_id = (node.attrib.get("resource-id") or "").strip()
                    class_name = (node.attrib.get("class") or "").strip()
                    clickable = _parse_bool(node.attrib.get("clickable"))
                    scrollable = _parse_bool(node.attrib.get("scrollable"))
                    checkable = _parse_bool(node.attrib.get("checkable"))
                    long_clickable = _parse_bool(node.attrib.get("long-clickable"))
                    focused = _parse_bool(node.attrib.get("focused"))
                    editable = _is_editable_class(class_name) or _parse_bool(
                        node.attrib.get("password")
                    )

                    label = text or content_desc
                    if not label and resource_id:
                        label = resource_id.rsplit("/", 1)[-1].replace("_", " ")

                    # Skip full-screen passive containers unless scrollable.
                    w = cx2 - cx1
                    h = cy2 - cy1
                    is_full_screen = w >= screen_width * 0.96 and h >= screen_height * 0.92
                    is_actionable = (
                        clickable
                        or scrollable
                        or checkable
                        or editable
                        or long_clickable
                    )
                    is_leaf = len(children) == 0

                    keep = False
                    if editable or checkable or clickable or long_clickable:
                        keep = not (is_full_screen and not label and not scrollable)
                    elif scrollable and not is_full_screen:
                        keep = True
                    elif scrollable and is_full_screen:
                        keep = True
                    elif is_leaf and label and not is_full_screen:
                        keep = True

                    if keep:
                        candidates.append(
                            UIElement(
                                element_id=0,
                                label=label[:120],
                                text=text[:120],
                                content_desc=content_desc[:120],
                                resource_id=resource_id,
                                class_name=class_name,
                                bounds=clamped,
                                clickable=clickable,
                                scrollable=scrollable,
                                editable=editable,
                                checkable=checkable,
                                long_clickable=long_clickable,
                                focused=focused,
                            )
                        )

        for child in children:
            walk(child)

    walk(root)

    # Deduplicate overlapping elements with near-identical bounds.
    deduped: list[UIElement] = []
    for el in candidates:
        matched_idx: int | None = None
        for idx, existing in enumerate(deduped):
            if _bounds_near_equal(existing.bounds, el.bounds):
                matched_idx = idx
                break
        if matched_idx is None:
            deduped.append(el)
        else:
            existing = deduped[matched_idx]
            if _element_priority(el) > _element_priority(existing):
                # Preserve label from existing if the higher-priority node lacks one.
                if not el.label and existing.label:
                    el.label = existing.label
                deduped[matched_idx] = el
            elif not existing.label and el.label:
                existing.label = el.label

    # Prioritize actionable & labelled elements, then sort top-to-bottom, left-to-right.
    def keep_rank(el: UIElement) -> tuple[int, int, int]:
        is_interactive = 1 if (el.clickable or el.editable or el.checkable) else 0
        has_label = 1 if el.label else 0
        is_scroll = 1 if el.scrollable else 0
        return (is_interactive, has_label, is_scroll)

    if len(deduped) > max_elements:
        deduped.sort(key=keep_rank, reverse=True)
        deduped = deduped[:max_elements]

    deduped.sort(key=lambda e: (e.bounds[1], e.bounds[0]))

    for idx, el in enumerate(deduped, start=1):
        el.element_id = idx

    return deduped


def compute_screen_signature(
    elements: list[UIElement],
    package_name: str,
    image_dhash: str = "",
) -> str:
    """Compute a deterministic screen signature combining UI tree and image hash."""
    tokens = [f"pkg:{package_name.strip().lower()}"]
    for el in elements[:40]:
        label_norm = re.sub(r"\d+", "#", el.label.lower()) if el.label else ""
        # Bucket coordinates to tolerate tiny animations/status bar shifts.
        bx = el.bounds[0] // 24
        by = el.bounds[1] // 24
        tokens.append(
            f"{el.short_type}|{label_norm[:40]}|{bx},{by}|{int(el.clickable)}|{int(el.scrollable)}"
        )
    if image_dhash:
        # When Flutter exposes very few semantics nodes, rely more strongly on image hash.
        tokens.append(f"dhash:{image_dhash}")
    payload = "\n".join(tokens).encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()[:16]


def format_elements_for_prompt(elements: list[UIElement]) -> str:
    """Format UI elements into a compact numbered list for the VLM."""
    if not elements:
        return "(Không đọc được phần tử UI từ uiautomator — có thể màn hình Flutter không xuất Semantics; hãy dùng tọa độ x_norm/y_norm từ ảnh.)"
    lines: list[str] = []
    for el in elements:
        cx, cy = el.center
        label = el.label.replace('"', "'") if el.label else ""
        flags: list[str] = []
        if el.clickable:
            flags.append("tap")
        if el.editable:
            flags.append("input")
        if el.scrollable:
            flags.append("scroll")
        if el.checkable:
            flags.append("check")
        flag_str = f" [{','.join(flags)}]" if flags else ""
        if label:
            lines.append(f'[{el.element_id}] {el.short_type} "{label}"{flag_str} @({cx},{cy})')
        else:
            lines.append(f"[{el.element_id}] {el.short_type}{flag_str} @({cx},{cy})")
    return "\n".join(lines)
