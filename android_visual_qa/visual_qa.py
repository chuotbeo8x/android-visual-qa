"""Layer 3 Visual QA Analyzer: audits deduplicated screenshots against a checklist."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .adb import LogcatFinding
from .agent import StepRecord
from .annotator import draw_issue_annotations, normalize_bbox
from .config import DEFAULT_CHECKLIST_PATH, RunConfig
from .vlm.base import VlmClient, VlmError

VALID_SEVERITIES = ("critical", "high", "medium", "low")

QA_SYSTEM_PROMPT = """Bạn là chuyên gia Visual QA cho ứng dụng di động Android/Flutter.
Hãy xem kỹ ảnh chụp màn hình và đối chiếu với checklist đính kèm để tìm các lỗi giao diện thực sự.

Nguyên tắc:
1. Chỉ báo lỗi rõ ràng nhìn thấy được trên ảnh (hoặc do logcat overflow ghi nhận). Tránh false positive với chủ ý thiết kế hợp lý.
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
      "category": "overflow | truncation | overlap | alignment | spacing | contrast | dark_mode | icon_image | system_bar | design_rule | copy | crash",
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "category": self.category,
            "title": self.title,
            "description": self.description,
            "suggestion": self.suggestion,
            "bbox": list(self.bbox) if self.bbox is not None else None,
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
            "screen_name": self.screen_name,
            "theme": self.theme,
            "step_index": self.step_index,
            "screenshot_path": rel(self.screenshot_path),
            "annotated_path": rel(self.annotated_path),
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


def _parse_issues(raw_issues: Any) -> list[VisualIssue]:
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
            )
        )
    return parsed


def _derive_status(explicit: str, issues: list[VisualIssue], logcat_findings: list[LogcatFinding]) -> str:
    if any(f.kind in ("crash", "anr") for f in logcat_findings):
        return "fail"
    if any(i.severity in ("critical", "high") for i in issues):
        return "fail"
    if issues or any(f.kind in ("flutter_overflow", "flutter_exception") for f in logcat_findings):
        return "warning"
    val = explicit.strip().lower()
    return val if val in ("pass", "warning", "fail") else "pass"


class VisualQaAnalyzer:
    """Audits unique captured screenshots against a UI checklist using a VLM."""

    def __init__(self, vlm: VlmClient, config: RunConfig) -> None:
        self.vlm = vlm
        self.config = config
        self.checklist_text = load_checklist(config.checklist_path)
        self.total_input_tokens = 0
        self.total_output_tokens = 0

    def _audit_single(
        self,
        *,
        screen_id: str,
        initial_name: str,
        theme: str,
        step_index: int,
        screenshot_path: Path,
        screen_size: tuple[int, int] | None,
        logcat_findings: list[LogcatFinding],
        annotated_dir: Path,
    ) -> ScreenAuditResult:
        meta_lines = [
            f"- Chế độ màu (theme): {theme}",
            f"- Bước chụp: {step_index}",
            f"- Tên dự đoán: {initial_name}",
        ]
        if screen_size:
            meta_lines.append(f"- Độ phân giải: {screen_size[0]}x{screen_size[1]}")
        if self.config.font_scale is not None:
            meta_lines.append(f"- Cỡ chữ hệ thống (font_scale): {self.config.font_scale}")
        if logcat_findings:
            meta_lines.append("- Cảnh báo logcat tại bước này:")
            for lf in logcat_findings[:5]:
                meta_lines.append(f"  * [{lf.kind}] {lf.summary}")

        user_prompt = (
            f"Thông tin ảnh chụp:\n"
            + "\n".join(meta_lines)
            + f"\n\nChecklist kiểm tra giao diện:\n{self.checklist_text}"
        )

        qa_model = self.config.vlm.qa_model or self.config.vlm.model
        try:
            resp = self.vlm.complete_vision_json(
                QA_SYSTEM_PROMPT,
                user_prompt,
                [screenshot_path],
                model_override=qa_model,
            )
            self.total_input_tokens += resp.input_tokens
            self.total_output_tokens += resp.output_tokens
            data = resp.parsed_json
        except VlmError as exc:
            return ScreenAuditResult(
                screen_id=screen_id,
                screen_name=initial_name,
                theme=theme,
                step_index=step_index,
                screenshot_path=screenshot_path,
                overall_status="fail" if logcat_findings else "warning",
                screen_summary="Không gọi được VLM để chấm ảnh này.",
                logcat_findings=list(logcat_findings),
                error=str(exc),
            )

        issues = _parse_issues(data.get("issues"))
        screen_name = str(data.get("screen_name") or initial_name).strip()
        summary = str(data.get("screen_summary") or "").strip()
        status = _derive_status(str(data.get("overall_status", "")), issues, logcat_findings)

        annotated_path: Path | None = None
        if any(i.bbox is not None for i in issues):
            target = annotated_dir / f"{screen_id}_annotated.png"
            try:
                annotated_path = draw_issue_annotations(
                    screenshot_path,
                    [i.to_dict() for i in issues],
                    target,
                )
            except Exception:
                annotated_path = None

        return ScreenAuditResult(
            screen_id=screen_id,
            screen_name=screen_name,
            theme=theme,
            step_index=step_index,
            screenshot_path=screenshot_path,
            annotated_path=annotated_path,
            overall_status=status,
            screen_summary=summary,
            issues=issues,
            logcat_findings=list(logcat_findings),
            latency_ms=resp.latency_ms,
        )

    def audit_steps(
        self,
        steps: list[StepRecord],
        screen_size: tuple[int, int] | None = None,
    ) -> list[ScreenAuditResult]:
        """Deduplicate steps by (screen_signature, theme) and audit each unique screen."""
        annotated_dir = Path(self.config.output_dir) / "annotated"
        annotated_dir.mkdir(parents=True, exist_ok=True)

        unique_steps: list[StepRecord] = []
        seen: set[tuple[str, str]] = set()
        for step in steps:
            if not step.screenshot_path.exists():
                continue
            key = (step.screen_signature, step.theme)
            if key in seen and not step.logcat_delta_findings:
                continue
            seen.add(key)
            unique_steps.append(step)

        results: list[ScreenAuditResult] = []
        for idx, step in enumerate(unique_steps, start=1):
            screen_id = f"screen_{idx:02d}_{step.theme}"
            results.append(
                self._audit_single(
                    screen_id=screen_id,
                    initial_name=step.screen_name,
                    theme=step.theme,
                    step_index=step.step_index,
                    screenshot_path=step.screenshot_path,
                    screen_size=screen_size,
                    logcat_findings=step.logcat_delta_findings,
                    annotated_dir=annotated_dir,
                )
            )
        return results

    def audit_directory(self, screenshots_dir: Path) -> list[ScreenAuditResult]:
        """Audit all PNG screenshots inside a directory (no emulator needed)."""
        screenshots_dir = Path(screenshots_dir)
        annotated_dir = Path(self.config.output_dir) / "annotated"
        annotated_dir.mkdir(parents=True, exist_ok=True)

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
                    initial_name=stem.replace("_", " "),
                    theme=theme,
                    step_index=idx,
                    screenshot_path=img_path,
                    screen_size=None,
                    logcat_findings=[],
                    annotated_dir=annotated_dir,
                )
            )
        return results
