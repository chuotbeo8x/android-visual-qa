"""Offline Mock VLM client for smoke tests and unit testing."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..config import VlmConfig
from .base import VlmClient, VlmResponse

_ELEM_RE = re.compile(r"^\[(\d+)\]\s+\S+", re.MULTILINE)


class MockVlmClient(VlmClient):
    """Deterministic offline VLM client requiring no API keys or network."""

    def __init__(self, config: VlmConfig | None = None) -> None:
        super().__init__(config or VlmConfig(provider="mock"))
        self.explore_calls = 0
        self.qa_calls = 0

    def complete_vision_json(
        self,
        system_prompt: str,
        user_prompt: str,
        image_paths: list[Path],
        model_override: str | None = None,
    ) -> VlmResponse:
        is_figma = "fidelity_score" in system_prompt or "Design QA Lead" in system_prompt
        is_qa = "chuyên gia Visual QA" in system_prompt or '"overall_status"' in system_prompt
        if is_figma:
            self.qa_calls += 1
            parsed: dict[str, Any] = {
                "screen_name": f"Đối chiếu Figma {self.qa_calls}",
                "overall_status": "warning",
                "fidelity_score": 88,
                "screen_summary": (
                    "Kết quả mô phỏng từ Mock VLM: bố cục chính khớp Figma, khác 1–2 chi tiết nhỏ."
                ),
                "issues": [
                    {
                        "severity": "medium",
                        "category": "design_rule",
                        "title": "Mẫu lệch màu nút phụ so với Figma",
                        "description": "Nút phụ trên app đậm hơn token Figma một chút (dữ liệu từ provider=mock).",
                        "suggestion": "Dùng đúng màu surface/tonal trong Design Tokens của Figma.",
                        "bbox": [620, 80, 740, 920],
                    },
                ],
            }
        elif is_qa:
            self.qa_calls += 1
            parsed = {
                "screen_name": f"Màn hình kiểm thử {self.qa_calls}",
                "overall_status": "warning",
                "screen_summary": (
                    "Kết quả mô phỏng từ Mock VLM để kiểm thử offline luồng sinh báo cáo & khoanh vùng lỗi."
                ),
                "issues": [
                    {
                        "severity": "medium",
                        "category": "truncation",
                        "title": "Mẫu lỗi cắt chữ mô phỏng",
                        "description": (
                            "Phần tử tiêu đề giả định hơi sát mép phải trên màn hình nhỏ (dữ liệu từ provider=mock)."
                        ),
                        "suggestion": "Cho phép xuống dòng hoặc rút gọn nhãn nút cho vừa màn hình nhỏ.",
                        "bbox": [120, 80, 230, 920],
                    },
                    {
                        "severity": "low",
                        "category": "spacing",
                        "title": "Mẫu góp ý khoảng cách mô phỏng",
                        "description": "Khoảng cách giữa hai thẻ dưới hơi khác nhau (dữ liệu kiểm thử).",
                        "suggestion": "Chuẩn hoá khoảng cách (spacing/padding) giữa các thẻ theo cùng hệ lưới.",
                        "bbox": [480, 60, 620, 940],
                    },
                ],
            }
        else:
            self.explore_calls += 1
            ids = [int(m.group(1)) for m in _ELEM_RE.finditer(user_prompt)]
            if self.explore_calls == 1 and ids:
                parsed = {
                    "screen_name": "Màn bắt đầu (mock)",
                    "action": "tap",
                    "element_id": ids[0],
                    "reason": "Bấm phần tử đầu tiên (mô phỏng).",
                }
            elif self.explore_calls == 2:
                parsed = {
                    "screen_name": "Màn chính (mock)",
                    "action": "scroll_down",
                    "reason": "Cuộn xuống để xem thêm nội dung (mô phỏng).",
                }
            else:
                parsed = {
                    "screen_name": "Màn chính (mock)",
                    "action": "done",
                    "reason": "Hoàn tất khám phá mô phỏng.",
                }

        return VlmResponse(
            text=json.dumps(parsed, ensure_ascii=False),
            parsed_json=parsed,
            provider="mock",
            model=model_override or self.config.model,
            input_tokens=0,
            output_tokens=0,
            latency_ms=5,
        )
