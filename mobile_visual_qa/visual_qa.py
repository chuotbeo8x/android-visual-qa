"""Layer 3 Visual QA Analyzer: multi-checklist VLM audit, deterministic detectors, baseline diff, and quality gate."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adb import LogcatFinding
from .agent import StepRecord
from .annotator import draw_issue_annotations, get_image_size, normalize_bbox
from .config import DEFAULT_CHECKLIST_PATH, RunConfig, resolve_checklist_path, resolve_writable_root
from .detectors import (
    compare_with_baseline,
    detect_contrast_issues,
    detect_pixel_issues,
    detect_static_ui_issues,
)
from .figma import (
    FigmaClient,
    FigmaError,
    build_side_by_side,
    crop_system_bars,
    format_tokens_for_prompt,
    load_figma_map,
)
from .vlm.base import VlmClient, VlmError

VALID_SEVERITIES = ("critical", "high", "medium", "low")
SEVERITY_RANK: dict[str, int] = {"critical": 4, "high": 3, "medium": 2, "low": 1}
FATAL_LOGCAT_KINDS = {"crash", "native_crash", "anr", "oom"}


def build_qa_system_prompt(platform: str = "android") -> str:
    plat = (platform or "android").strip().lower()
    if plat == "web":
        target_label = "ứng dụng Web / Responsive"
    elif plat == "ios":
        target_label = "ứng dụng di động iOS"
    else:
        target_label = "ứng dụng di động Android/Flutter"
    return f"""Bạn là chuyên gia Visual QA cho {target_label}.
Hãy xem kỹ ảnh chụp màn hình và đối chiếu với checklist đính kèm để tìm các lỗi giao diện thực sự.
Nếu được cung cấp 2 ảnh (ảnh 1 = baseline, ảnh 2 = bản hiện tại), hãy so sánh để phát hiện lỗi hồi quy giao diện (regression).

Nguyên tắc:
1. Chỉ báo lỗi rõ ràng nhìn thấy được trên ảnh (hoặc do log/detector ghi nhận). Tránh false positive với chủ ý thiết kế hợp lý.
2. Trả về `bbox` theo định dạng `[ymin, xmin, ymax, xmax]` với giá trị nguyên trong khoảng `0..1000` (gốc (0,0) ở góc trên-trái, (1000,1000) ở góc dưới-phải).
3. Nếu màn hình sạch không có lỗi đáng kể, trả về `"issues": []` và `"overall_status": "pass"`.

CHỈ trả về đúng một JSON object hợp lệ (không thêm chữ ngoài JSON):
{{
  "screen_name": "Tên màn hình (tiếng Việt)",
  "overall_status": "pass | warning | fail",
  "screen_summary": "Nhận xét ngắn gọn 1-2 câu về bố cục và độ dễ đọc",
  "issues": [
    {{
      "severity": "critical | high | medium | low",
      "category": "overflow | truncation | overlap | alignment | spacing | contrast | dark_mode | icon_image | system_bar | design_rule | copy | crash | regression | blank_screen | accessibility",
      "title": "Tiêu đề ngắn gọn lỗi",
      "description": "Mô tả cụ thể lỗi ở vị trí nào trên màn",
      "suggestion": "Gợi ý sửa ngắn gọn",
      "bbox": [100, 50, 200, 950]
    }}
  ]
}}
"""


def build_figma_qa_system_prompt(platform: str = "android") -> str:
    plat = (platform or "android").strip().lower()
    if plat == "web":
        target_label = "giao diện Web / Responsive"
    elif plat == "ios":
        target_label = "ứng dụng iOS"
    else:
        target_label = "ứng dụng Android/Flutter"
    return f"""Bạn là chuyên gia Visual QA / Design QA Lead đối chiếu {target_label} với thiết kế gốc trên Figma.
Ảnh 1 = Thiết kế gốc từ Figma.
Ảnh 2 = Ảnh chụp thực tế (đã cắt status bar / navigation bar nếu có).

Nguyên tắc:
1. BỎ QUA dữ liệu động (giờ, ngày, badge count, tên mẫu, avatar), chênh lệch render 1–2px và tỷ lệ khung máy.
2. BẮT CHẶT sai màu sắc/bề mặt so với Figma & Design Tokens, thiếu/thừa thành phần UI, sai kiểu nút (filled/tonal/outlined), sai độ đậm/cỡ chữ, bo góc, khoảng cách/căn lề rõ rệt, cắt chữ `...` hoặc tràn/đè chữ.
3. Mọi tọa độ `bbox` `[ymin, xmin, ymax, xmax]` (0..1000) PHẢI trỏ tới vị trí trên **Ảnh 2 (App/Web thực tế)**.
4. Chấm điểm `fidelity_score` là số nguyên 0–100 (90–100 rất sát Figma, 75–89 lệch nhỏ, 50–74 lệch đáng kể, <50 vỡ/khác hẳn).

CHỈ trả về đúng một JSON object hợp lệ (không thêm chữ ngoài JSON):
{{
  "screen_name": "Tên màn hình (tiếng Việt)",
  "overall_status": "pass | warning | fail",
  "fidelity_score": 88,
  "screen_summary": "Nhận xét ngắn gọn mức độ bám sát thiết kế Figma",
  "issues": [
    {{
      "severity": "critical | high | medium | low",
      "category": "color | typography | spacing | alignment | missing_element | extra_element | button_style | radius | overflow | truncation | contrast | design_rule",
      "title": "Tiêu đề ngắn gọn điểm lệch",
      "description": "So sánh cụ thể Figma vs thực tế",
      "suggestion": "Gợi ý chỉnh sửa để khớp Figma",
      "bbox": [100, 50, 200, 950]
    }}
  ]
}}
"""


QA_SYSTEM_PROMPT = build_qa_system_prompt("android")
FIGMA_QA_SYSTEM_PROMPT = build_figma_qa_system_prompt("android")


@dataclass
class VisualIssue:
    severity: str
    category: str
    title: str
    description: str
    suggestion: str = ""
    bbox: tuple[int, int, int, int] | None = None
    source: str = "vlm"  # "vlm" | "static" | "pixel" | "diff" | "logcat"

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
class ScreenAuditResult:
    screen_id: str
    screen_name: str
    theme: str
    step_index: int
    screenshot_path: Path
    annotated_path: Path | None = None
    overall_status: str = "pass"
    screen_summary: str = ""
    issues: list[VisualIssue] = field(default_factory=list)
    logcat_findings: list[LogcatFinding] = field(default_factory=list)
    latency_ms: int = 0
    error: str = ""
    profile_name: str = "light"
    diff_path: Path | None = None
    baseline_diff_ratio: float | None = None
    figma_path: Path | None = None
    side_by_side_path: Path | None = None
    fidelity_score: int | None = None
    ignored_issues_count: int = 0

    def to_dict(self, base_dir: Path | None = None) -> dict[str, Any]:
        def rel(p: Path | None) -> str | None:
            if p is None:
                return None
            if base_dir is not None:
                try:
                    return p.resolve().relative_to(base_dir.resolve()).as_posix()
                except ValueError:
                    pass
            return str(p)

        return {
            "screen_id": self.screen_id,
            "profile_name": self.profile_name,
            "screen_name": self.screen_name,
            "theme": self.theme,
            "step_index": self.step_index,
            "screenshot_path": rel(self.screenshot_path),
            "annotated_path": rel(self.annotated_path),
            "diff_path": rel(self.diff_path),
            "figma_path": rel(self.figma_path),
            "side_by_side_path": rel(self.side_by_side_path),
            "fidelity_score": self.fidelity_score,
            "baseline_diff_ratio": self.baseline_diff_ratio,
            "overall_status": self.overall_status,
            "screen_summary": self.screen_summary,
            "issues": [i.to_dict() for i in self.issues],
            "ignored_issues_count": self.ignored_issues_count,
            "logcat_findings": [f.to_dict() for f in self.logcat_findings],
            "latency_ms": self.latency_ms,
            "error": self.error,
        }


def load_ignore_rules(path: Path | None = None) -> list[dict[str, Any]]:
    """Load known-issue suppression rules from explicit path or .vqa-ignore.json."""
    target: Path | None = None
    if path is not None:
        cand = Path(path)
        if cand.is_file():
            target = cand
    else:
        auto = resolve_writable_root() / ".vqa-ignore.json"
        if auto.is_file():
            target = auto
    if target is None:
        return []
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict) and isinstance(data.get("rules"), list):
        return [r for r in data["rules"] if isinstance(r, dict)]
    return []


def filter_ignored_issues(
    issues: list[VisualIssue],
    *,
    screen_name: str,
    profile_name: str,
    rules: list[dict[str, Any]],
) -> tuple[list[VisualIssue], list[VisualIssue]]:
    """Partition issues into (kept, ignored) according to known-issue rules."""
    if not rules or not issues:
        return (list(issues), [])
    kept: list[VisualIssue] = []
    ignored: list[VisualIssue] = []
    s_low = (screen_name or "").lower()
    p_low = (profile_name or "").lower()

    for issue in issues:
        t_low = (issue.title or "").lower()
        c_low = (issue.category or "").lower()
        src_low = (issue.source or "").lower()
        sev_low = (issue.severity or "").lower()
        matched = False
        for rule in rules:
            keys_checked = 0
            ok = True
            if rule.get("title_contains"):
                keys_checked += 1
                if str(rule["title_contains"]).lower() not in t_low:
                    ok = False
            if rule.get("category"):
                keys_checked += 1
                if str(rule["category"]).lower() != c_low:
                    ok = False
            if rule.get("source"):
                keys_checked += 1
                if str(rule["source"]).lower() != src_low:
                    ok = False
            if rule.get("severity"):
                keys_checked += 1
                if str(rule["severity"]).lower() != sev_low:
                    ok = False
            if rule.get("screen_contains"):
                keys_checked += 1
                if str(rule["screen_contains"]).lower() not in s_low:
                    ok = False
            if rule.get("profile"):
                keys_checked += 1
                if str(rule["profile"]).lower() != p_low:
                    ok = False
            if keys_checked > 0 and ok:
                matched = True
                break
        if matched:
            ignored.append(issue)
        else:
            kept.append(issue)
    return (kept, ignored)


def load_checklist(checklist_path: Path | None) -> str:
    path = Path(checklist_path) if checklist_path else DEFAULT_CHECKLIST_PATH
    if path.exists():
        return path.read_text(encoding="utf-8", errors="replace").strip()
    return (
        "Kiểm tra tràn chữ, cắt chữ (...), đè chữ, lệch căn lề, khoảng cách không đều, "
        "bị thanh điều hướng che, độ tương phản kém và lỗi Dark/Light mode."
    )


def load_checklists(paths: list[Path]) -> str:
    """Merge one or more checklist markdown files into a single prompt section."""
    valid = [Path(p) for p in paths if Path(p).exists()]
    if not valid:
        return load_checklist(None)
    if len(valid) == 1:
        return valid[0].read_text(encoding="utf-8", errors="replace").strip()
    sections: list[str] = []
    for p in valid:
        sections.append(f"<!-- Checklist: {p.name} -->\n{p.read_text(encoding='utf-8', errors='replace').strip()}")
    return "\n\n---\n\n".join(sections)


def _parse_issues(raw_issues: Any, source: str = "vlm") -> list[VisualIssue]:
    if not isinstance(raw_issues, list):
        return []
    parsed: list[VisualIssue] = []
    for item in raw_issues:
        if not isinstance(item, dict):
            continue
        severity = str(item.get("severity", "medium")).strip().lower()
        if severity not in VALID_SEVERITIES:
            severity = "medium"
        bbox = normalize_bbox(item.get("bbox"))
        parsed.append(
            VisualIssue(
                severity=severity,
                category=str(item.get("category", "ui")).strip().lower(),
                title=str(item.get("title", "Lỗi giao diện")).strip(),
                description=str(item.get("description", "")).strip(),
                suggestion=str(item.get("suggestion", "")).strip(),
                bbox=bbox,
                source=str(item.get("source", source)),
            )
        )
    return parsed


def _derive_status(explicit: str, issues: list[VisualIssue], logcat_findings: list[LogcatFinding]) -> str:
    if any(f.kind in FATAL_LOGCAT_KINDS or f.kind == "web_js_error" for f in logcat_findings):
        return "fail"
    if any(i.severity in ("critical", "high") for i in issues):
        return "fail"
    if issues or any(
        f.kind
        in (
            "flutter_overflow",
            "flutter_exception",
            "unhandled_exception",
            "web_console_error",
            "web_http_error",
            "web_broken_image",
            "web_horizontal_overflow",
            "web_a11y_contrast",
            "web_a11y_violation",
            "web_cls_shift",
        )
        for f in logcat_findings
    ):
        return "warning"
    val = explicit.strip().lower()
    return val if val in ("pass", "warning", "fail") else "pass"


def _find_baseline_match(baseline_dir: Path | None, screenshot_path: Path, screen_id: str) -> Path | None:
    if baseline_dir is None or not Path(baseline_dir).exists():
        return None
    bdir = Path(baseline_dir)
    for candidate in (bdir / screenshot_path.name, bdir / f"{screen_id}.png"):
        if candidate.exists():
            return candidate
    return None


def evaluate_quality_gate(
    audits: list[ScreenAuditResult],
    logcat_findings: list[LogcatFinding],
    fail_on: str = "none",
) -> tuple[bool, str]:
    """Evaluate CI quality gate threshold. Returns (passed, explanation)."""
    threshold_name = (fail_on or "none").strip().lower()
    if threshold_name == "none":
        return (True, "Quality gate tắt (--fail-on none).")

    fatal_logs = [f for f in logcat_findings if f.kind in FATAL_LOGCAT_KINDS]
    if fatal_logs:
        kinds = ", ".join(sorted({f.kind for f in fatal_logs}))
        return (False, f"Phát hiện lỗi nghiêm trọng trong logcat ({len(fatal_logs)} lỗi: {kinds}).")

    min_rank = SEVERITY_RANK.get(threshold_name, 0)
    if min_rank <= 0:
        return (True, f"Ngưỡng fail_on={threshold_name!r} không áp dụng.")

    matching = [
        issue
        for audit in audits
        for issue in audit.issues
        if SEVERITY_RANK.get(issue.severity, 0) >= min_rank
    ]
    if matching:
        highest = max(matching, key=lambda i: SEVERITY_RANK.get(i.severity, 0)).severity
        return (
            False,
            f"Có {len(matching)} lỗi mức >= {threshold_name.upper()} (cao nhất: {highest.upper()}).",
        )
    return (True, f"Đạt quality gate (không có lỗi mức >= {threshold_name.upper()}).")


class VisualQaAnalyzer:
    """Audits unique captured screenshots with deterministic checks + baseline diff + VLM."""

    def __init__(self, vlm: VlmClient | None, config: RunConfig) -> None:
        self.vlm = vlm
        self.config = config
        resolved_paths = [resolve_checklist_path(p) for p in config.resolved_checklists()]
        text = load_checklists(resolved_paths)
        extra = (config.extra_checklist_rules or "").strip()
        if extra:
            text = f"{text}\n\n---\n\n## Quy tắc bổ sung riêng\n{extra}"
        self.checklist_text = text
        self.ignore_rules = load_ignore_rules(getattr(config, "ignore_file", None))
        self.total_input_tokens = 0
        self.total_output_tokens = 0

    def _audit_single(
        self,
        *,
        screen_id: str,
        profile_name: str,
        initial_name: str,
        theme: str,
        step_index: int,
        screenshot_path: Path,
        screen_size: tuple[int, int] | None,
        density_dpi: int,
        logcat_findings: list[LogcatFinding],
        annotated_dir: Path,
        diffs_dir: Path,
        raw_xml: str = "",
        elements: list[Any] | None = None,
        baseline_override: Path | None = None,
    ) -> ScreenAuditResult:
        det_issues: list[VisualIssue] = []

        # 1. Deterministic pixel checks (blank screen + Flutter overflow stripes)
        if self.config.detectors.enabled:
            for pi in detect_pixel_issues(screenshot_path, self.config.detectors):
                det_issues.append(
                    VisualIssue(
                        severity=pi.severity,
                        category=pi.category,
                        title=pi.title,
                        description=pi.description,
                        suggestion=pi.suggestion,
                        bbox=pi.bbox,
                        source=pi.source,
                    )
                )

            # 2. Deterministic static XML checks (touch targets, clipping, overlaps, a11y labels, leaked text)
            if elements is not None or raw_xml:
                size_for_static = screen_size or (1080, 2400)
                for si in detect_static_ui_issues(
                    elements or [],
                    raw_xml,
                    size_for_static,
                    density_dpi=density_dpi,
                    cfg=self.config.detectors,
                ):
                    det_issues.append(
                        VisualIssue(
                            severity=si.severity,
                            category=si.category,
                            title=si.title,
                            description=si.description,
                            suggestion=si.suggestion,
                            bbox=si.bbox,
                            source=si.source,
                        )
                    )

            # 2b. Deterministic WCAG 2.2 contrast estimation on visible text/button elements
            if elements and getattr(self.config.detectors, "check_contrast", True):
                size_for_static = screen_size or (1080, 2400)
                for ci in detect_contrast_issues(
                    screenshot_path,
                    elements,
                    size_for_static,
                    cfg=self.config.detectors,
                ):
                    det_issues.append(
                        VisualIssue(
                            severity=ci.severity,
                            category=ci.category,
                            title=ci.title,
                            description=ci.description,
                            suggestion=ci.suggestion,
                            bbox=ci.bbox,
                            source=ci.source,
                        )
                    )

        # 2c. Deterministic functional text assertions (forbid_texts)
        forbid_texts = list(getattr(self.config, "forbid_texts", None) or [])
        if forbid_texts and (elements or raw_xml):
            haystack = " ".join(
                [(getattr(el, "label", "") or "") + " " + (getattr(el, "text", "") or "") for el in (elements or [])]
            )
            if raw_xml:
                haystack = haystack + " " + raw_xml
            low_hay = haystack.lower()
            for term in forbid_texts:
                t = str(term).strip()
                if t and t.lower() in low_hay:
                    det_issues.append(
                        VisualIssue(
                            severity="high",
                            category="functional",
                            title=f"Xuất hiện chữ bị cấm: '{t[:40]}'",
                            description=f"Màn hình '{initial_name}' chứa chuỗi không được phép '{t}'.",
                            suggestion="Kiểm tra dữ liệu hiển thị hoặc điều kiện ẩn/hiện nội dung này.",
                            bbox=None,
                            source="static",
                        )
                    )

        # 3. Optional baseline visual regression diff (with dynamic masking + SSIM)
        baseline_path = baseline_override or _find_baseline_match(
            self.config.baseline_dir, screenshot_path, screen_id
        )
        diff_path: Path | None = None
        diff_ratio: float | None = None
        if baseline_path is not None:
            ratio, diff_out, diff_issue = compare_with_baseline(
                screenshot_path,
                baseline_path,
                diffs_dir / f"{screen_id}_diff.png",
                threshold=self.config.detectors.baseline_diff_threshold,
                ignore_regions=getattr(self.config.detectors, "ignore_regions", None),
            )
            diff_ratio = round(ratio, 4)
            diff_path = diff_out
            if diff_issue is not None:
                det_issues.append(
                    VisualIssue(
                        severity=diff_issue.severity,
                        category=diff_issue.category,
                        title=diff_issue.title,
                        description=diff_issue.description,
                        suggestion=diff_issue.suggestion,
                        bbox=diff_issue.bbox,
                        source=diff_issue.source,
                    )
                )

        # 4. Vision LLM audit (optional when running --no-vlm pixel compare mode)
        vlm_issues: list[VisualIssue] = []
        screen_name = initial_name
        summary = ""
        explicit_status = ""
        latency_ms = 0
        error_msg = ""

        if self.vlm is not None:
            meta_lines = [
                f"- Profile: {profile_name}",
                f"- Chế độ màu (theme): {theme}",
                f"- Bước chụp: {step_index}",
                f"- Tên dự đoán: {initial_name}",
            ]
            if screen_size:
                meta_lines.append(f"- Độ phân giải: {screen_size[0]}x{screen_size[1]}")
            if self.config.font_scale is not None:
                meta_lines.append(f"- Cỡ chữ hệ thống (font_scale): {self.config.font_scale}")
            if diff_ratio is not None:
                meta_lines.append(
                    f"- So sánh baseline: khác biệt {diff_ratio * 100:.2f}% (ảnh 1 là baseline, ảnh 2 là bản hiện tại)."
                )
            if det_issues:
                meta_lines.append(f"- Bộ dò tự động đã phát hiện {len(det_issues)} vấn đề (không cần lặp lại nguyên văn):")
                for di in det_issues[:5]:
                    meta_lines.append(f"  * [{di.source}/{di.severity}] {di.title}")
            if logcat_findings:
                meta_lines.append("- Cảnh báo kỹ thuật/log tại bước này:")
                for lf in logcat_findings[:5]:
                    meta_lines.append(f"  * [{lf.kind}] {lf.summary}")

            user_prompt = (
                "Thông tin ảnh chụp:\n"
                + "\n".join(meta_lines)
                + f"\n\nChecklist kiểm tra giao diện:\n{self.checklist_text}"
            )
            images = [baseline_path, screenshot_path] if baseline_path is not None else [screenshot_path]
            qa_model = self.config.vlm.qa_model or self.config.vlm.model
            try:
                sys_prompt = build_qa_system_prompt(self.config.platform)
                resp = self.vlm.complete_vision_json(
                    sys_prompt,
                    user_prompt,
                    images,
                    model_override=qa_model,
                )
                self.total_input_tokens += resp.input_tokens
                self.total_output_tokens += resp.output_tokens
                latency_ms = resp.latency_ms
                data = resp.parsed_json
                vlm_issues = _parse_issues(data.get("issues"), source="vlm")
                screen_name = str(data.get("screen_name") or initial_name).strip()
                summary = str(data.get("screen_summary") or "").strip()
                explicit_status = str(data.get("overall_status", ""))
            except VlmError as exc:
                error_msg = str(exc)
                summary = "Không gọi được VLM để chấm ảnh này (đã giữ kết quả dò tự động)."
        else:
            summary = "Chế độ kiểm tra nhanh offline (chỉ chạy bộ dò static/pixel/diff, không gọi VLM)."

        # Merge deterministic + VLM issues, deduplicating by lowercase title.
        merged_issues: list[VisualIssue] = []
        seen_titles: set[str] = set()
        for issue in det_issues + vlm_issues:
            key = issue.title.strip().lower()
            if key in seen_titles:
                continue
            seen_titles.add(key)
            merged_issues.append(issue)

        merged_issues, ignored_issues = filter_ignored_issues(
            merged_issues,
            screen_name=screen_name,
            profile_name=profile_name,
            rules=self.ignore_rules,
        )

        status = _derive_status(explicit_status, merged_issues, logcat_findings)

        annotated_path: Path | None = None
        if any(i.bbox is not None for i in merged_issues):
            target = annotated_dir / f"{screen_id}_annotated.png"
            try:
                annotated_path = draw_issue_annotations(
                    screenshot_path,
                    [i.to_dict() for i in merged_issues],
                    target,
                )
            except Exception:
                annotated_path = None

        return ScreenAuditResult(
            screen_id=screen_id,
            profile_name=profile_name,
            screen_name=screen_name,
            theme=theme,
            step_index=step_index,
            screenshot_path=screenshot_path,
            annotated_path=annotated_path,
            overall_status=status,
            screen_summary=summary,
            issues=merged_issues,
            ignored_issues_count=len(ignored_issues),
            logcat_findings=list(logcat_findings),
            latency_ms=latency_ms,
            error=error_msg,
            diff_path=diff_path,
            baseline_diff_ratio=diff_ratio,
        )

    def audit_steps(
        self,
        steps: list[StepRecord],
        screen_size: tuple[int, int] | None = None,
        density_dpi: int = 420,
    ) -> list[ScreenAuditResult]:
        """Deduplicate steps by (screen_signature, profile_name, theme) and audit each unique screen."""
        annotated_dir = Path(self.config.output_dir) / "annotated"
        diffs_dir = Path(self.config.output_dir) / "diffs"
        annotated_dir.mkdir(parents=True, exist_ok=True)
        diffs_dir.mkdir(parents=True, exist_ok=True)

        unique_steps: list[StepRecord] = []
        seen: set[tuple[str, str, str]] = set()
        for step in steps:
            if not step.screenshot_path.exists():
                continue
            key = (step.screen_signature, step.profile_name, step.theme)
            if key in seen and not step.logcat_delta_findings:
                continue
            seen.add(key)
            unique_steps.append(step)

        results: list[ScreenAuditResult] = []
        for idx, step in enumerate(unique_steps, start=1):
            safe_prof = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in step.profile_name)
            screen_id = f"screen_{idx:02d}_{safe_prof}"
            step_size = (
                step.screen_size
                if step.screen_size != (0, 0)
                else (get_image_size(step.screenshot_path) or screen_size)
            )
            results.append(
                self._audit_single(
                    screen_id=screen_id,
                    profile_name=step.profile_name,
                    initial_name=step.screen_name,
                    theme=step.theme,
                    step_index=step.step_index,
                    screenshot_path=step.screenshot_path,
                    screen_size=step_size,
                    density_dpi=density_dpi,
                    logcat_findings=step.logcat_delta_findings,
                    annotated_dir=annotated_dir,
                    diffs_dir=diffs_dir,
                    raw_xml=step.raw_xml,
                    elements=step.elements,
                )
            )

        # Functional smoke assertion: verify every expect_text appeared on at least one captured screen.
        expect_texts = list(getattr(self.config, "expect_texts", None) or [])
        if expect_texts and results:
            all_text = " ".join(
                (
                    " ".join(
                        [(getattr(el, "label", "") or "") + " " + (getattr(el, "text", "") or "") for el in (st.elements or [])]
                    )
                    + " "
                    + (st.raw_xml or "")
                )
                for st in unique_steps
            ).lower()
            added_missing = False
            for exp in expect_texts:
                term = str(exp).strip()
                if term and term.lower() not in all_text:
                    results[0].issues.append(
                        VisualIssue(
                            severity="high",
                            category="functional",
                            title=f"Thiếu nội dung bắt buộc: '{term[:40]}'",
                            description=f"Không tìm thấy chuỗi bắt buộc '{term}' trên bất kỳ màn hình nào đã quét.",
                            suggestion="Kiểm tra lại dữ liệu render hoặc luồng điều hướng tới màn chứa nội dung này.",
                            bbox=None,
                            source="static",
                        )
                    )
                    added_missing = True
            if added_missing:
                results[0].overall_status = _derive_status(
                    results[0].overall_status, results[0].issues, results[0].logcat_findings
                )
        return results

    def audit_directory(self, screenshots_dir: Path) -> list[ScreenAuditResult]:
        """Audit all PNG screenshots inside a directory (no emulator needed)."""
        screenshots_dir = Path(screenshots_dir)
        annotated_dir = Path(self.config.output_dir) / "annotated"
        diffs_dir = Path(self.config.output_dir) / "diffs"
        annotated_dir.mkdir(parents=True, exist_ok=True)
        diffs_dir.mkdir(parents=True, exist_ok=True)

        pngs = sorted(
            p for p in screenshots_dir.iterdir() if p.is_file() and p.suffix.lower() == ".png"
        )
        results: list[ScreenAuditResult] = []
        for idx, img_path in enumerate(pngs, start=1):
            stem = img_path.stem
            theme = "dark" if "dark" in stem.lower() else "light"
            screen_id = f"screen_{idx:02d}_{theme}"
            results.append(
                self._audit_single(
                    screen_id=screen_id,
                    profile_name=theme,
                    initial_name=stem.replace("_", " "),
                    theme=theme,
                    step_index=idx,
                    screenshot_path=img_path,
                    screen_size=get_image_size(img_path),
                    density_dpi=420,
                    logcat_findings=[],
                    annotated_dir=annotated_dir,
                    diffs_dir=diffs_dir,
                )
            )
        return results

    def compare_directories(
        self, baseline_dir: Path, current_dir: Path
    ) -> list[ScreenAuditResult]:
        """Compare matching PNGs between baseline_dir and current_dir."""
        baseline_dir = Path(baseline_dir)
        current_dir = Path(current_dir)
        annotated_dir = Path(self.config.output_dir) / "annotated"
        diffs_dir = Path(self.config.output_dir) / "diffs"
        annotated_dir.mkdir(parents=True, exist_ok=True)
        diffs_dir.mkdir(parents=True, exist_ok=True)

        pngs = sorted(
            p for p in current_dir.iterdir() if p.is_file() and p.suffix.lower() == ".png"
        )
        results: list[ScreenAuditResult] = []
        for idx, img_path in enumerate(pngs, start=1):
            stem = img_path.stem
            theme = "dark" if "dark" in stem.lower() else "light"
            screen_id = f"screen_{idx:02d}_{theme}"
            candidate = baseline_dir / img_path.name
            base_match = candidate if candidate.exists() else None
            results.append(
                self._audit_single(
                    screen_id=screen_id,
                    profile_name=theme,
                    initial_name=stem.replace("_", " "),
                    theme=theme,
                    step_index=idx,
                    screenshot_path=img_path,
                    screen_size=get_image_size(img_path),
                    density_dpi=420,
                    logcat_findings=[],
                    annotated_dir=annotated_dir,
                    diffs_dir=diffs_dir,
                    baseline_override=base_match,
                )
            )
        return results

    def compare_with_figma(
        self,
        pairs: list[dict[str, Any]],
        *,
        crop_top: float = 0.045,
        crop_bottom: float = 0.035,
    ) -> list[ScreenAuditResult]:
        """Compare App screenshots semantically against Figma frames + Design Tokens."""
        out_dir = Path(self.config.output_dir)
        annotated_dir = out_dir / "annotated"
        cropped_dir = out_dir / "cropped"
        sbs_dir = out_dir / "side_by_side"
        for d in (annotated_dir, cropped_dir, sbs_dir):
            d.mkdir(parents=True, exist_ok=True)

        results: list[ScreenAuditResult] = []
        for idx, pair in enumerate(pairs, start=1):
            figma_path = Path(pair["figma_path"])
            app_path = Path(pair["app_path"])
            screen_name = str(pair.get("screen_name") or app_path.stem.replace("_", " ")).strip()
            tokens = pair.get("tokens") if isinstance(pair.get("tokens"), dict) else {}
            theme = "dark" if "dark" in f"{screen_name} {app_path.stem}".lower() else "light"
            screen_id = f"figma_{idx:02d}_{theme}"

            # Run deterministic pixel anomalies on the actual app screenshot.
            det_issues: list[VisualIssue] = []
            if self.config.detectors.enabled:
                for pi in detect_pixel_issues(app_path, self.config.detectors):
                    det_issues.append(
                        VisualIssue(
                            severity=pi.severity,
                            category=pi.category,
                            title=pi.title,
                            description=pi.description,
                            suggestion=pi.suggestion,
                            bbox=pi.bbox,
                            source=pi.source,
                        )
                    )

            # Crop status bar & navigation bar before semantic comparison.
            app_for_compare = app_path
            if crop_top > 0.0 or crop_bottom > 0.0:
                try:
                    app_for_compare = crop_system_bars(
                        app_path,
                        cropped_dir / f"{screen_id}.png",
                        top_ratio=crop_top,
                        bottom_ratio=crop_bottom,
                    )
                except Exception:
                    app_for_compare = app_path

            vlm_issues: list[VisualIssue] = []
            fidelity_score: int | None = None
            summary = ""
            explicit_status = ""
            latency_ms = 0
            error_msg = ""

            if self.vlm is not None:
                tokens_block = format_tokens_for_prompt(tokens)
                app_label = "Web" if getattr(self.config, "platform", "android") == "web" else ("iOS" if getattr(self.config, "platform", "android") == "ios" else "Android")
                prompt_parts = [
                    f"Màn hình đối chiếu: {screen_name} (theme: {theme})",
                    "Ảnh 1 = Thiết kế Figma gốc.",
                    f"Ảnh 2 = Ảnh chụp thực tế từ {app_label} (đã cắt thanh hệ thống trên/dưới nếu bật).",
                ]
                if tokens_block:
                    prompt_parts.append("\n" + tokens_block)
                prompt_parts.append("\nChecklist đối chiếu Figma:\n" + self.checklist_text)
                user_prompt = "\n".join(prompt_parts)
                qa_model = self.config.vlm.qa_model or self.config.vlm.model
                try:
                    resp = self.vlm.complete_vision_json(
                        build_figma_qa_system_prompt(getattr(self.config, "platform", "android")),
                        user_prompt,
                        [figma_path, app_for_compare],
                        model_override=qa_model,
                    )
                    self.total_input_tokens += resp.input_tokens
                    self.total_output_tokens += resp.output_tokens
                    latency_ms = resp.latency_ms
                    data = resp.parsed_json
                    vlm_issues = _parse_issues(data.get("issues"), source="figma")
                    screen_name = str(data.get("screen_name") or screen_name).strip()
                    summary = str(data.get("screen_summary") or "").strip()
                    explicit_status = str(data.get("overall_status", ""))
                    raw_score = data.get("fidelity_score")
                    if raw_score is not None:
                        try:
                            fidelity_score = max(0, min(100, int(round(float(raw_score)))))
                        except (TypeError, ValueError):
                            fidelity_score = None
                except VlmError as exc:
                    error_msg = str(exc)
                    summary = "Không gọi được VLM để đối chiếu Figma."
            else:
                summary = "Chế độ offline (--no-vlm): đã tạo ảnh ghép Side-by-Side & chạy dò pixel."

            merged_issues: list[VisualIssue] = []
            seen_titles: set[str] = set()
            for issue in det_issues + vlm_issues:
                key = issue.title.strip().lower()
                if key in seen_titles:
                    continue
                seen_titles.add(key)
                merged_issues.append(issue)

            status = _derive_status(explicit_status, merged_issues, [])

            annotated_path: Path | None = None
            if any(i.bbox is not None for i in merged_issues):
                try:
                    annotated_path = draw_issue_annotations(
                        app_for_compare,
                        [i.to_dict() for i in merged_issues],
                        annotated_dir / f"{screen_id}_annotated.png",
                    )
                except Exception:
                    annotated_path = None

            sbs_path: Path | None = None
            try:
                sbs_path = build_side_by_side(
                    figma_path,
                    annotated_path or app_for_compare,
                    sbs_dir / f"{screen_id}_sbs.png",
                )
            except Exception:
                sbs_path = None

            results.append(
                ScreenAuditResult(
                    screen_id=screen_id,
                    profile_name="figma",
                    screen_name=screen_name,
                    theme=theme,
                    step_index=idx,
                    screenshot_path=app_for_compare,
                    annotated_path=annotated_path,
                    figma_path=figma_path,
                    side_by_side_path=sbs_path,
                    fidelity_score=fidelity_score,
                    overall_status=status,
                    screen_summary=summary,
                    issues=merged_issues,
                    latency_ms=latency_ms,
                    error=error_msg,
                )
            )
        return results


def resolve_figma_pairs(
    app_source: Path,
    *,
    figma_dir: Path | None = None,
    figma_urls: list[str] | None = None,
    figma_map: Path | None = None,
    figma_token: str = "",
    cache_dir: Path,
) -> list[dict[str, Any]]:
    """Resolve (Figma image + tokens, App screenshot) pairs from map, dir, or Figma URLs."""
    app_source = Path(app_source)
    if not app_source.exists():
        raise FigmaError(f"Không tìm thấy đường dẫn ảnh app: {app_source}")

    if app_source.is_file():
        app_pngs = [app_source]
        app_base = app_source.parent
    else:
        app_pngs = sorted(
            p for p in app_source.iterdir() if p.is_file() and p.suffix.lower() == ".png"
        )
        app_base = app_source

    if not app_pngs:
        raise FigmaError(f"Không có file .png nào trong: {app_source}")

    pairs: list[dict[str, Any]] = []

    if figma_map is not None:
        mappings = load_figma_map(figma_map)
        client: FigmaClient | None = None
        for entry in mappings:
            screen_ref = str(entry.get("screen") or "").strip()
            if not screen_ref:
                continue
            app_path = Path(screen_ref) if Path(screen_ref).is_absolute() else (app_base / screen_ref)
            if not app_path.exists():
                continue
            figma_img_ref = str(entry.get("figma_image") or "").strip()
            figma_url = str(entry.get("figma_url") or "").strip()
            if figma_url:
                if client is None:
                    client = FigmaClient(token=figma_token)
                specs = client.fetch_from_urls([figma_url], cache_dir)
                spec = specs[0]
                pairs.append(
                    {
                        "screen_name": str(entry.get("name") or spec.name),
                        "figma_path": spec.image_path,
                        "app_path": app_path,
                        "tokens": spec.tokens,
                    }
                )
            elif figma_img_ref:
                fp = Path(figma_img_ref)
                if not fp.is_absolute():
                    fp = figma_map.parent / fp
                if fp.exists():
                    pairs.append(
                        {
                            "screen_name": str(entry.get("name") or app_path.stem),
                            "figma_path": fp,
                            "app_path": app_path,
                            "tokens": {},
                        }
                    )
        if not pairs:
            raise FigmaError("Không ghép được cặp ảnh nào từ file figma_map.")
        return pairs

    if figma_urls:
        client = FigmaClient(token=figma_token)
        specs = client.fetch_from_urls(figma_urls, cache_dir)
        for idx, spec in enumerate(specs):
            if idx >= len(app_pngs):
                break
            pairs.append(
                {
                    "screen_name": spec.name,
                    "figma_path": spec.image_path,
                    "app_path": app_pngs[idx],
                    "tokens": spec.tokens,
                }
            )
        return pairs

    if figma_dir is not None:
        fdir = Path(figma_dir)
        if not fdir.exists() or not fdir.is_dir():
            raise FigmaError(f"Không tìm thấy thư mục ảnh Figma: {fdir}")
        fig_pngs = sorted(
            p for p in fdir.iterdir() if p.is_file() and p.suffix.lower() == ".png"
        )
        if not fig_pngs:
            raise FigmaError(f"Không có file .png nào trong thư mục Figma: {fdir}")
        by_name = {p.name.lower(): p for p in fig_pngs}
        by_stem = {p.stem.lower(): p for p in fig_pngs}
        for idx, app_p in enumerate(app_pngs):
            match = by_name.get(app_p.name.lower()) or by_stem.get(app_p.stem.lower())
            if match is None and len(fig_pngs) == len(app_pngs):
                match = fig_pngs[idx]
            if match is not None:
                pairs.append(
                    {
                        "screen_name": app_p.stem.replace("_", " "),
                        "figma_path": match,
                        "app_path": app_p,
                        "tokens": {},
                    }
                )
        if not pairs:
            raise FigmaError("Không tìm thấy ảnh Figma khớp tên (hoặc số lượng) với ảnh app.")
        return pairs

    raise FigmaError("Cần truyền ít nhất một trong: --figma-dir, --figma-url hoặc --figma-map.")
