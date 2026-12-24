"""Layer 3 Visual QA Analyzer: multi-checklist VLM audit, deterministic detectors, baseline diff, and quality gate."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adb import LogcatFinding
from .agent import StepRecord
from .annotator import draw_issue_annotations, get_image_size, normalize_bbox
from .config import DEFAULT_CHECKLIST_PATH, RunConfig
from .detectors import compare_with_baseline, detect_pixel_issues, detect_static_ui_issues
from .vlm.base import VlmClient, VlmError

VALID_SEVERITIES = ("critical", "high", "medium", "low")
SEVERITY_RANK: dict[str, int] = {"critical": 4, "high": 3, "medium": 2, "low": 1}
FATAL_LOGCAT_KINDS = {"crash", "native_crash", "anr", "oom"}

QA_SYSTEM_PROMPT = """Bạn là chuyên gia Visual QA cho ứng dụng di động Android/Flutter.
Hãy xem kỹ ảnh chụp màn hình và đối chiếu với checklist đính kèm để tìm các lỗi giao diện thực sự.
Nếu được cung cấp 2 ảnh (ảnh 1 = baseline, ảnh 2 = bản hiện tại), hãy so sánh để phát hiện lỗi hồi quy giao diện (regression).

Nguyên tắc:
1. Chỉ báo lỗi rõ ràng nhìn thấy được trên ảnh (hoặc do logcat/detector ghi nhận). Tránh false positive với chủ ý thiết kế hợp lý.
2. Trả về `bbox` theo định dạng `[ymin, xmin, ymax, xmax]` với giá trị nguyên trong khoảng `0..1000` (gốc (0,0) ở góc trên-trái, (1000,1000) ở góc dưới-phải).
3. Nếu màn hình sạch không có lỗi đáng kể, trả về `"issues": []` và `"overall_status": "pass"`.

CHỈ trả về đúng một JSON object hợp lệ (không thêm chữ ngoài JSON):
{
  "screen_name": "Tên màn hình (tiếng Việt)",
  "overall_status": "pass | warning | fail",
  "screen_summary": "Nhận xét ngắn gọn 1-2 câu về bố cục và độ dễ đọc",
  "issues": [
    {
      "severity": "critical | high | medium | low",
      "category": "overflow | truncation | overlap | alignment | spacing | contrast | dark_mode | icon_image | system_bar | design_rule | copy | crash | regression | blank_screen",
      "title": "Tiêu đề ngắn gọn lỗi",
      "description": "Mô tả cụ thể lỗi ở vị trí nào trên màn",
      "suggestion": "Gợi ý sửa ngắn gọn",
      "bbox": [100, 50, 200, 950]
    }
  ]
}
"""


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
            "baseline_diff_ratio": self.baseline_diff_ratio,
            "overall_status": self.overall_status,
            "screen_summary": self.screen_summary,
            "issues": [i.to_dict() for i in self.issues],
            "logcat_findings": [f.to_dict() for f in self.logcat_findings],
            "latency_ms": self.latency_ms,
            "error": self.error,
        }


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
    if any(f.kind in FATAL_LOGCAT_KINDS for f in logcat_findings):
        return "fail"
    if any(i.severity in ("critical", "high") for i in issues):
        return "fail"
    if issues or any(f.kind in ("flutter_overflow", "flutter_exception", "unhandled_exception") for f in logcat_findings):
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
        self.checklist_text = load_checklists(config.resolved_checklists())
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

        # 3. Optional baseline visual regression diff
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
                meta_lines.append("- Cảnh báo logcat tại bước này:")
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
                resp = self.vlm.complete_vision_json(
                    QA_SYSTEM_PROMPT,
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
