"""Layer 4 Reporting: standalone HTML, Markdown, JUnit XML, session.json, and recorded_flow.json."""

from __future__ import annotations

import html
import json
import shutil
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adb import LogcatFinding
from .agent import ExplorationResult
from .config import RunConfig
from .visual_qa import FATAL_LOGCAT_KINDS, ScreenAuditResult

_SEVERITY_LABELS = {
    "critical": "Nghiêm trọng",
    "high": "Cao",
    "medium": "Trung bình",
    "low": "Thấp",
}

_SOURCE_LABELS = {
    "vlm": "AI",
    "figma": "FIGMA",
    "static": "STATIC",
    "pixel": "PIXEL",
    "diff": "DIFF",
    "logcat": "LOGCAT",
}


def _relative_or_copy(src: Path | None, output_dir: Path, subdir: str = "screenshots") -> str | None:
    """Ensure images live under output_dir so report.html works when zipped/moved."""
    if src is None or not src.exists():
        return None
    out_resolved = output_dir.resolve()
    src_resolved = src.resolve()
    try:
        return src_resolved.relative_to(out_resolved).as_posix()
    except ValueError:
        dest_dir = output_dir / subdir
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        if not dest.exists() or dest.resolve() != src_resolved:
            shutil.copy2(src, dest)
        return dest.resolve().relative_to(out_resolved).as_posix()


def _compute_stats(
    audits: list[ScreenAuditResult],
    logcat_findings: list[LogcatFinding],
) -> dict[str, int | float | None]:
    counts: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()
    scores: list[int] = []
    for audit in audits:
        if audit.fidelity_score is not None:
            scores.append(audit.fidelity_score)
        for issue in audit.issues:
            counts[issue.severity] += 1
            source_counts[issue.source] += 1
    avg_fidelity = round(sum(scores) / len(scores), 1) if scores else None
    ignored_total = sum(int(getattr(a, "ignored_issues_count", 0) or 0) for a in audits)
    return {
        "screens": len(audits),
        "screens_pass": sum(1 for a in audits if a.overall_status == "pass"),
        "screens_warning": sum(1 for a in audits if a.overall_status == "warning"),
        "screens_fail": sum(1 for a in audits if a.overall_status == "fail"),
        "total_issues": sum(counts.values()),
        "ignored_issues": ignored_total,
        "critical": counts["critical"],
        "high": counts["high"],
        "medium": counts["medium"],
        "low": counts["low"],
        "source_vlm": source_counts["vlm"],
        "source_figma": source_counts["figma"],
        "source_static": source_counts["static"],
        "source_pixel": source_counts["pixel"],
        "source_diff": source_counts["diff"],
        "logcat_findings": len(logcat_findings),
        "avg_fidelity_score": avg_fidelity,
    }


def _build_junit_xml(
    config: RunConfig,
    exploration: ExplorationResult | None,
    audits: list[ScreenAuditResult],
    logcat_findings: list[LogcatFinding],
) -> str:
    suite = ET.Element("testsuite")
    suite.set("name", f"mobile-visual-qa.{config.package}")
    total_tests = len(audits) + (1 if logcat_findings else 0) + (
        len(exploration.scenario_results) if exploration and exploration.scenario_results else 0
    )
    failures = 0

    for audit in audits:
        tc = ET.SubElement(suite, "testcase")
        tc.set("classname", f"{config.package}.{audit.profile_name}")
        tc.set("name", f"{audit.screen_id}: {audit.screen_name}")
        tc.set("time", f"{audit.latency_ms / 1000.0:.3f}")
        if audit.overall_status == "fail":
            failures += 1
            fail = ET.SubElement(tc, "failure")
            fail.set("message", f"{len(audit.issues)} issues on {audit.screen_name}")
            details = [
                f"[{i.source.upper()}/{i.severity.upper()}] {i.title}: {i.description}"
                for i in audit.issues
            ]
            fail.text = "\n".join(details) if details else audit.error

    if exploration and exploration.scenario_results:
        for sc in exploration.scenario_results:
            tc = ET.SubElement(suite, "testcase")
            tc.set("classname", f"{config.package}.scenarios")
            tc.set("name", sc.get("scenario", "scenario"))
            if sc.get("status") in ("fail", "blocked"):
                failures += 1
                fail = ET.SubElement(tc, "failure")
                fail.set("message", f"Scenario {sc.get('status')}")
                fail.text = sc.get("note", "")

    if logcat_findings:
        fatal = [f for f in logcat_findings if f.kind in FATAL_LOGCAT_KINDS]
        tc = ET.SubElement(suite, "testcase")
        tc.set("classname", f"{config.package}.logcat")
        tc.set("name", "Runtime stability (crash/ANR/OOM)")
        if fatal:
            failures += 1
            fail = ET.SubElement(tc, "failure")
            fail.set("message", f"{len(fatal)} fatal logcat findings")
            fail.text = "\n\n".join(f"[{f.kind.upper()}] {f.summary}\n{f.snippet}" for f in fatal)

    suite.set("tests", str(total_tests))
    suite.set("failures", str(failures))
    suite.set("errors", "0")
    ET.indent(suite, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(suite, encoding="unicode") + "\n"


def _build_markdown(
    generated_at: str,
    config: RunConfig,
    exploration: ExplorationResult | None,
    audits: list[ScreenAuditResult],
    logcat_findings: list[LogcatFinding],
    stats: dict[str, int],
    image_map: dict[str, tuple[str | None, str | None, str | None]],
    gate_passed: bool,
    gate_message: str,
) -> str:
    gate_badge = "PASS" if gate_passed else "FAIL"
    is_web = getattr(config, "platform", "android") == "web"
    title_label = "Web AI Tester" if is_web else ("iOS AI Tester" if getattr(config, "platform", "android") == "ios" else "Mobile AI Tester")
    diag_label = "Lỗi kỹ thuật Web (JS/Console/HTTP/WCAG/CLS)" if is_web else "Cảnh báo Logcat"
    lines: list[str] = [
        f"# Báo cáo Visual QA — {title_label}",
        "",
        f"- **Thời gian**: {generated_at}",
        f"- **Ứng dụng**: `{config.package}`",
        f"- **Provider / Model**: `{config.vlm.provider}` / `{config.vlm.model}` (QA: `{config.vlm.qa_model}`)",
        f"- **Quality Gate**: **{gate_badge}** — {gate_message}",
    ]
    if exploration is not None:
        lines.append(
            f"- **Chế độ chạy**: `{exploration.mode}` | **Chiến lược**: `{config.strategy}` | "
            f"**Kích thước màn**: `{exploration.screen_size[0]}x{exploration.screen_size[1]}` | **Dừng vì**: `{exploration.stop_reason}`"
        )
        if exploration.profiles_run:
            lines.append(f"- **Profiles**: `{', '.join(exploration.profiles_run)}`")
        if exploration.device_info and (exploration.device_info.model or exploration.device_info.android_version):
            di = exploration.device_info
            sdk_part = f" (SDK {di.sdk_int})" if di.sdk_int else ""
            lines.append(
                f"- **Thiết bị**: {di.manufacturer} {di.model} · {di.os_label} {di.android_version}{sdk_part} · `{di.abi}` · `{di.density_dpi}dpi`"
            )
        if exploration.perf:
            pf = exploration.perf
            parts = []
            if pf.pss_total_mb is not None:
                parts.append(f"RAM PSS: `{pf.pss_total_mb} MB`")
            if pf.janky_frames_pct is not None:
                parts.append(f"Janky frames: `{pf.janky_frames_pct}%`")
            if getattr(pf, "lcp_ms", None) is not None:
                parts.append(f"LCP: `{pf.lcp_ms} ms`")
            if getattr(pf, "cls_score", None) is not None:
                parts.append(f"CLS: `{pf.cls_score}`")
            if getattr(pf, "fcp_ms", None) is not None:
                parts.append(f"FCP: `{pf.fcp_ms} ms`")
            if getattr(pf, "ttfb_ms", None) is not None:
                parts.append(f"TTFB: `{pf.ttfb_ms} ms`")
            if getattr(pf, "js_heap_mb", None) is not None:
                parts.append(f"JS Heap: `{pf.js_heap_mb} MB`")
            if parts:
                lines.append(f"- **Hiệu năng**: {' | '.join(parts)}")
        trace_path = getattr(exploration, "trace_path", None)
        if trace_path and Path(trace_path).exists():
            lines.append(
                f"- **Playwright Trace**: `{Path(trace_path).name}` (mở bằng `playwright show-trace {Path(trace_path).name}`)"
            )
        lines.append(
            f"- **Số bước**: {len(exploration.steps)} | **Số màn duy nhất**: {exploration.unique_screens}"
        )

    lines.extend(
        [
            "",
            "## Tổng quan",
            "",
            "| Chỉ số | Giá trị |",
            "|---|---:|",
            f"| Màn hình đã chấm | {stats['screens']} |",
            f"| Đạt / Cảnh báo / Lỗi | {stats['screens_pass']} / {stats['screens_warning']} / {stats['screens_fail']} |",
            f"| Tổng lỗi UI | {stats['total_issues']} |",
            f"| Critical / High / Medium / Low | {stats['critical']} / {stats['high']} / {stats['medium']} / {stats['low']} |",
            f"| Nguồn lỗi (AI / Static / Pixel / Diff) | {stats['source_vlm']} / {stats['source_static']} / {stats['source_pixel']} / {stats['source_diff']} |",
            f"| {diag_label} | {stats['logcat_findings']} |",
            "",
        ]
    )

    if stats.get("ignored_issues"):
        lines.insert(-1, f"| Lỗi đã bỏ qua (known issues) | {stats['ignored_issues']} |")
    if stats.get("avg_fidelity_score") is not None:
        lines.insert(-1, f"| Điểm khớp Figma trung bình | {stats['avg_fidelity_score']} / 100 |")

    if exploration is not None and exploration.scenario_results:
        lines.extend(
            [
                "## Kịch bản kiểm thử (Guided)",
                "",
                "| Kịch bản | Trạng thái | Ghi chú |",
                "|---|---|---|",
            ]
        )
        for sc in exploration.scenario_results:
            safe_s = sc.get("scenario", "").replace("|", "\\|")
            safe_n = sc.get("note", "").replace("|", "\\|")
            lines.append(f"| {safe_s} | **{sc.get('status', 'pending').upper()}** | {safe_n} |")
        lines.append("")

    if audits:
        lines.append("## Chi tiết theo màn hình")
        lines.append("")
        for audit in audits:
            imgs = image_map.get(audit.screen_id, {})
            orig_rel, ann_rel, diff_rel = imgs.get("orig"), imgs.get("ann"), imgs.get("diff")
            fig_rel, sbs_rel = imgs.get("figma"), imgs.get("sbs")
            lines.append(
                f"### {audit.screen_name} (`{audit.profile_name}` / `{audit.theme}`, bước {audit.step_index}) — **{audit.overall_status.upper()}**"
            )
            if audit.fidelity_score is not None:
                lines.append(f"- Điểm khớp Figma: **{audit.fidelity_score}/100**")
            if audit.screen_summary:
                lines.append(audit.screen_summary)
            if audit.baseline_diff_ratio is not None:
                lines.append(f"- Khác biệt so với baseline: **{audit.baseline_diff_ratio * 100:.2f}%**")
            if getattr(audit, "ignored_issues_count", 0):
                lines.append(f"- Đã bỏ qua (known issues): **{audit.ignored_issues_count}** lỗi")
            if audit.error:
                lines.append(f"> ⚠️ Lỗi VLM: {audit.error}")
            if sbs_rel:
                lines.append(f"- Ảnh Side-by-Side: `{sbs_rel}`")
            if fig_rel:
                lines.append(f"- Ảnh Figma gốc: `{fig_rel}`")
            if ann_rel:
                lines.append(f"- Ảnh khoanh lỗi: `{ann_rel}` (gốc: `{orig_rel}`)")
            elif orig_rel:
                lines.append(f"- Ảnh gốc: `{orig_rel}`")
            if diff_rel:
                lines.append(f"- Ảnh diff baseline: `{diff_rel}`")
            lines.append("")

            if not audit.issues:
                lines.append("- Không phát hiện lỗi giao diện.")
            else:
                for idx, issue in enumerate(audit.issues, start=1):
                    src_tag = _SOURCE_LABELS.get(issue.source, issue.source.upper())
                    bbox_txt = f" `bbox={list(issue.bbox)}`" if issue.bbox else ""
                    lines.append(
                        f"{idx}. **[{src_tag} | {issue.severity.upper()}]** ({issue.category}) {issue.title}{bbox_txt}"
                    )
                    if issue.description:
                        lines.append(f"   - {issue.description}")
                    if issue.suggestion:
                        lines.append(f"   - *Gợi ý*: {issue.suggestion}")
            lines.append("")

    if exploration is not None and exploration.steps:
        lines.extend(
            [
                "## Luồng thao tác (step-by-step)",
                "",
                "| Bước | Profile | Theme | Màn hình | Hành động | Trạng thái |",
                "|---:|---|---|---|---|---|",
            ]
        )
        for s in exploration.steps:
            safe_name = s.screen_name.replace("|", "\\|")
            safe_act = s.action.replace("|", "\\|")
            lines.append(
                f"| {s.step_index} | {s.profile_name} | {s.theme} | {safe_name} | `{safe_act}` | {s.status} |"
            )
        lines.append("")

    if logcat_findings:
        section_title = (
            "## Lỗi kỹ thuật Web (JS / Console / HTTP / WCAG / CLS)"
            if is_web
            else "## Lỗi Logcat (Crash / ANR / OOM / Flutter Overflow)"
        )
        lines.extend([section_title, ""])
        for idx, finding in enumerate(logcat_findings, start=1):
            lines.append(f"### {idx}. [{finding.kind.upper()}] {finding.summary}")
            lines.append("```text")
            lines.append(finding.snippet)
            lines.append("```")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _build_html(
    generated_at: str,
    config: RunConfig,
    exploration: ExplorationResult | None,
    audits: list[ScreenAuditResult],
    logcat_findings: list[LogcatFinding],
    stats: dict[str, int | float | None],
    image_map: dict[str, dict[str, str | None]],
    gate_passed: bool,
    gate_message: str,
) -> str:
    esc = html.escape
    profiles = sorted({a.profile_name for a in audits})

    cards_html: list[str] = []
    for audit in audits:
        imgs = image_map.get(audit.screen_id, {})
        orig_rel, ann_rel, diff_rel = imgs.get("orig"), imgs.get("ann"), imgs.get("diff")
        fig_rel, sbs_rel = imgs.get("figma"), imgs.get("sbs")
        severities = sorted({i.severity for i in audit.issues})
        data_sev = " ".join(severities) if severities else "pass"
        badge_cls = f"badge-{esc(audit.overall_status)}"
        default_img = sbs_rel or ann_rel or orig_rel or diff_rel or fig_rel or ""

        toggle_btns: list[str] = []
        if sbs_rel:
            toggle_btns.append(
                f'<button type="button" class="toggle-btn{" active" if default_img == sbs_rel else ""}" data-src="{esc(sbs_rel)}" onclick="swapImg(this)">Side-by-Side</button>'
            )
        if ann_rel:
            label_ann = "App (Khoanh lỗi)" if fig_rel else "Khoanh lỗi"
            toggle_btns.append(
                f'<button type="button" class="toggle-btn{" active" if default_img == ann_rel else ""}" data-src="{esc(ann_rel)}" onclick="swapImg(this)">{label_ann}</button>'
            )
        if fig_rel:
            toggle_btns.append(
                f'<button type="button" class="toggle-btn{" active" if default_img == fig_rel else ""}" data-src="{esc(fig_rel)}" onclick="swapImg(this)">Figma</button>'
            )
        if orig_rel:
            label_orig = "App (Gốc)" if fig_rel else "Ảnh gốc"
            toggle_btns.append(
                f'<button type="button" class="toggle-btn{" active" if default_img == orig_rel else ""}" data-src="{esc(orig_rel)}" onclick="swapImg(this)">{label_orig}</button>'
            )
        if diff_rel:
            toggle_btns.append(
                f'<button type="button" class="toggle-btn{" active" if default_img == diff_rel else ""}" data-src="{esc(diff_rel)}" onclick="swapImg(this)">Diff vs Baseline</button>'
            )
        toggle_html = f'<div class="img-toggle">{"".join(toggle_btns)}</div>' if len(toggle_btns) > 1 else ""

        img_html = (
            f'<div class="shot-wrap">{toggle_html}'
            f'<img src="{esc(default_img)}" alt="{esc(audit.screen_name)}" loading="lazy" onclick="openModal(this.src)">'
            f"</div>"
            if default_img
            else '<div class="shot-wrap empty">Không có ảnh</div>'
        )

        issues_html_parts: list[str] = []
        if audit.error:
            issues_html_parts.append(
                f'<div class="issue-item sev-high"><strong>Lỗi chấm VLM:</strong> {esc(audit.error)}</div>'
            )
        if not audit.issues and not audit.error:
            issues_html_parts.append('<p class="clean-note">Không phát hiện lỗi giao diện rõ ràng.</p>')
        for idx, issue in enumerate(audit.issues, start=1):
            sev = esc(issue.severity)
            sev_label = esc(_SEVERITY_LABELS.get(issue.severity, issue.severity))
            src_label = esc(_SOURCE_LABELS.get(issue.source, issue.source.upper()))
            bbox_html = (
                f'<span class="meta-chip">bbox {esc(str(list(issue.bbox)))}</span>'
                if issue.bbox
                else ""
            )
            sug_html = (
                f'<div class="issue-sug"><strong>Gợi ý:</strong> {esc(issue.suggestion)}</div>'
                if issue.suggestion
                else ""
            )
            issues_html_parts.append(
                f'<div class="issue-item sev-{sev}" data-issue-sev="{sev}">'
                f'<div class="issue-head">'
                f'<span class="sev-pill pill-{sev}">#{idx} {sev_label}</span>'
                f'<span class="src-pill src-{esc(issue.source)}">{src_label}</span>'
                f'<span class="meta-chip">{esc(issue.category)}</span>'
                f"{bbox_html}"
                f"</div>"
                f'<div class="issue-title">{esc(issue.title)}</div>'
                f'<div class="issue-desc">{esc(issue.description)}</div>'
                f"{sug_html}"
                f"</div>"
            )

        diff_badge = (
            f' · Diff: <strong>{audit.baseline_diff_ratio * 100:.2f}%</strong>'
            if audit.baseline_diff_ratio is not None
            else ""
        )
        fidelity_badge = (
            f' · Khớp Figma: <strong>{audit.fidelity_score}/100</strong>'
            if audit.fidelity_score is not None
            else ""
        )
        ignored_n = int(getattr(audit, "ignored_issues_count", 0) or 0)
        ignored_badge = (
            f' · Bỏ qua: <strong>{ignored_n}</strong>'
            if ignored_n > 0
            else ""
        )
        body_cls = "card-body sbs-layout" if sbs_rel else "card-body"
        cards_html.append(
            f'<section class="screen-card" data-severities="{esc(data_sev)}" data-profile="{esc(audit.profile_name)}">'
            f'<div class="card-header">'
            f'<div><h2>{esc(audit.screen_name)}</h2>'
            f'<div class="card-meta">Bước {audit.step_index} · Profile: <strong>{esc(audit.profile_name)}</strong> · Theme: <strong>{esc(audit.theme)}</strong> · {len(audit.issues)} lỗi{diff_badge}{fidelity_badge}{ignored_badge}</div>'
            f"</div>"
            f'<span class="status-badge {badge_cls}">{esc(audit.overall_status.upper())}</span>'
            f"</div>"
            f'<div class="{body_cls}">'
            f"{img_html}"
            f'<div class="details-wrap">'
            f'<p class="summary-text">{esc(audit.screen_summary)}</p>'
            f'{"".join(issues_html_parts)}'
            f"</div></div></section>"
        )

    is_web = getattr(config, "platform", "android") == "web"
    device_strip = ""
    if exploration is not None:
        strip_items: list[str] = []
        if exploration.device_info and (exploration.device_info.model or exploration.device_info.android_version):
            di = exploration.device_info
            strip_items.append(
                f"<span>Thiết bị: <strong>{esc(di.manufacturer)} {esc(di.model)}</strong> ({esc(di.os_label)} {esc(di.android_version)} · {esc(di.abi)} · {di.density_dpi}dpi)</span>"
            )
        if exploration.perf:
            pf = exploration.perf
            if pf.pss_total_mb is not None:
                strip_items.append(f"<span>RAM PSS: <strong>{pf.pss_total_mb} MB</strong></span>")
            if pf.janky_frames_pct is not None:
                strip_items.append(f"<span>Janky frames: <strong>{pf.janky_frames_pct}%</strong></span>")
            if getattr(pf, "lcp_ms", None) is not None:
                strip_items.append(f"<span>LCP: <strong>{pf.lcp_ms} ms</strong></span>")
            if getattr(pf, "cls_score", None) is not None:
                cls_warn = " style='color:#dc2626'" if float(pf.cls_score) > 0.1 else ""
                strip_items.append(f"<span>CLS: <strong{cls_warn}>{pf.cls_score}</strong></span>")
            if getattr(pf, "fcp_ms", None) is not None:
                strip_items.append(f"<span>FCP: <strong>{pf.fcp_ms} ms</strong></span>")
            if getattr(pf, "ttfb_ms", None) is not None:
                strip_items.append(f"<span>TTFB: <strong>{pf.ttfb_ms} ms</strong></span>")
            if getattr(pf, "js_heap_mb", None) is not None:
                strip_items.append(f"<span>JS Heap: <strong>{pf.js_heap_mb} MB</strong></span>")
        trace_path = getattr(exploration, "trace_path", None)
        if trace_path and Path(trace_path).exists():
            tname = esc(Path(trace_path).name)
            strip_items.append(
                f'<span>Trace: <a href="{tname}" download title="Mở bằng: playwright show-trace {tname}"><strong>{tname}</strong></a></span>'
            )
        if exploration.total_input_tokens or exploration.total_output_tokens:
            strip_items.append(
                f"<span>Tokens: <strong>{exploration.total_input_tokens:,} in / {exploration.total_output_tokens:,} out</strong></span>"
            )
        if strip_items:
            device_strip = f'<div class="telemetry-strip">{"".join(strip_items)}</div>'

    profile_filters = ""
    if len(profiles) > 1:
        pbtns = [
            f'<button class="filter-btn active" data-p="all" onclick="filterProfile(\'all\', this)">Mọi profile</button>'
        ]
        for prof in profiles:
            pbtns.append(
                f'<button class="filter-btn" data-p="{esc(prof)}" onclick="filterProfile(\'{esc(prof)}\', this)">{esc(prof)}</button>'
            )
        profile_filters = f'<div class="filters" role="group" aria-label="Lọc theo profile">{"".join(pbtns)}</div>'

    scenarios_html = ""
    if exploration is not None and exploration.scenario_results:
        srows = [
            f"<tr><td>{esc(sc.get('scenario', ''))}</td>"
            f"<td><span class='status-badge badge-{esc('pass' if sc.get('status') == 'pass' else ('fail' if sc.get('status') in ('fail', 'blocked') else 'warning'))}'>{esc(sc.get('status', 'pending').upper())}</span></td>"
            f"<td>{esc(sc.get('note', ''))}</td></tr>"
            for sc in exploration.scenario_results
        ]
        scenarios_html = (
            '<section class="panel"><h2>Kịch bản kiểm thử (Guided)</h2>'
            '<div class="table-wrap"><table><thead><tr><th>Kịch bản</th><th>Trạng thái</th><th>Ghi chú</th></tr></thead>'
            f'<tbody>{"".join(srows)}</tbody></table></div></section>'
        )

    steps_rows = ""
    if exploration is not None and exploration.steps:
        rows: list[str] = []
        for s in exploration.steps:
            rows.append(
                f"<tr>"
                f"<td>{s.step_index}</td>"
                f"<td><span class='meta-chip'>{esc(s.profile_name)}</span></td>"
                f"<td><span class='meta-chip'>{esc(s.theme)}</span></td>"
                f"<td>{esc(s.screen_name)}</td>"
                f"<td><code>{esc(s.action)}</code></td>"
                f"<td>{esc(s.reason)}</td>"
                f"<td>{esc(s.status)}</td>"
                f"</tr>"
            )
        steps_rows = (
            '<section class="panel"><h2>Luồng thao tác (Step-by-step)</h2>'
            '<div class="table-wrap"><table><thead><tr>'
            "<th>#</th><th>Profile</th><th>Theme</th><th>Màn hình</th><th>Hành động</th><th>Lý do</th><th>TT</th>"
            f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div></section>'
        )

    logcat_html = ""
    if logcat_findings:
        blocks: list[str] = []
        for idx, lf in enumerate(logcat_findings, start=1):
            blocks.append(
                f'<details class="log-item" open>'
                f'<summary><span class="sev-pill pill-critical">{esc(lf.kind.upper())}</span> '
                f"#{idx} {esc(lf.summary)}</summary>"
                f"<pre>{esc(lf.snippet)}</pre></details>"
            )
        diag_heading = f"Lỗi kỹ thuật Web ({len(logcat_findings)})" if is_web else f"Cảnh báo Logcat ({len(logcat_findings)})"
        logcat_html = (
            f'<section class="panel"><h2>{diag_heading}</h2>'
            f'{"".join(blocks)}</section>'
        )

    mode_info = ""
    if exploration is not None:
        mode_info = (
            f"Chế độ: <strong>{esc(exploration.mode)}</strong> · "
            f"Chiến lược: <strong>{esc(config.strategy)}</strong> · "
            f"Kích thước: <strong>{exploration.screen_size[0]}×{exploration.screen_size[1]}</strong> · "
            f"Dừng: <strong>{esc(exploration.stop_reason)}</strong> · "
        )

    gate_cls = "badge-pass" if gate_passed else "badge-fail"
    gate_label = "GATE PASS" if gate_passed else "GATE FAIL"

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Báo cáo Visual QA — {esc(config.package)}</title>
<style>
  :root {{
    --bg: #f4f6f9;
    --surface: #ffffff;
    --text: #18202c;
    --muted: #5a6678;
    --border: #e1e6ee;
    --primary: #1d4ed8;
    --crit: #dc2626;
    --high: #ea580c;
    --med: #d97706;
    --low: #2563eb;
    --pass: #059669;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }}
  .container {{ max-width: 1200px; margin: 0 auto; padding: 24px 16px 48px; }}
  header {{ background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 20px 24px; margin-bottom: 14px; }}
  .header-row {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }}
  h1 {{ margin: 0 0 6px; font-size: 22px; }}
  h2 {{ margin: 0; font-size: 17px; }}
  .sub {{ color: var(--muted); font-size: 13px; }}
  .telemetry-strip {{ display: flex; flex-wrap: wrap; gap: 14px; background: #eef2ff; border: 1px solid #c7d2fe; border-radius: 10px; padding: 10px 14px; margin-bottom: 14px; font-size: 13px; color: #1e3a8a; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px; margin-bottom: 14px; }}
  .kpi {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; }}
  .kpi .val {{ font-size: 24px; font-weight: 700; line-height: 1.1; }}
  .kpi .lbl {{ font-size: 12px; color: var(--muted); margin-top: 4px; }}
  .kpi.crit .val {{ color: var(--crit); }}
  .kpi.high .val {{ color: var(--high); }}
  .kpi.med .val {{ color: var(--med); }}
  .kpi.low .val {{ color: var(--low); }}
  .kpi.pass .val {{ color: var(--pass); }}
  .filters {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }}
  .filter-btn {{ border: 1px solid var(--border); background: var(--surface); color: var(--text); padding: 6px 14px; border-radius: 999px; font-size: 13px; cursor: pointer; }}
  .filter-btn.active {{ background: var(--primary); color: #fff; border-color: var(--primary); }}
  .screen-card, .panel {{ background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 18px 20px; margin-bottom: 18px; }}
  .card-header {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; border-bottom: 1px solid var(--border); padding-bottom: 12px; margin-bottom: 14px; }}
  .card-meta {{ font-size: 13px; color: var(--muted); margin-top: 3px; }}
  .status-badge {{ padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; color: #fff; white-space: nowrap; }}
  .badge-pass {{ background: var(--pass); }}
  .badge-warning {{ background: var(--med); }}
  .badge-fail {{ background: var(--crit); }}
  .card-body {{ display: grid; grid-template-columns: minmax(240px, 350px) 1fr; gap: 20px; align-items: start; }}
  .card-body.sbs-layout {{ grid-template-columns: minmax(320px, 1.2fr) minmax(260px, 0.8fr); }}
  @media (max-width: 780px) {{ .card-body, .card-body.sbs-layout {{ grid-template-columns: 1fr; }} }}
  .shot-wrap img {{ width: 100%; border-radius: 10px; border: 1px solid var(--border); cursor: zoom-in; background: #111; display: block; }}
  .shot-wrap.empty {{ padding: 40px 16px; text-align: center; color: var(--muted); background: var(--bg); border-radius: 10px; }}
  .img-toggle {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }}
  .toggle-btn {{ border: 1px solid var(--border); background: var(--bg); color: var(--text); padding: 4px 10px; border-radius: 8px; font-size: 12px; cursor: pointer; }}
  .toggle-btn.active {{ background: #111827; color: #fff; border-color: #111827; }}
  .summary-text {{ margin-top: 0; color: var(--muted); font-size: 14px; }}
  .issue-item {{ border-left: 4px solid var(--med); background: #f9fafb; border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; }}
  .issue-item.sev-critical {{ border-left-color: var(--crit); background: #fef2f2; }}
  .issue-item.sev-high {{ border-left-color: var(--high); background: #fff7ed; }}
  .issue-item.sev-medium {{ border-left-color: var(--med); background: #fffbeb; }}
  .issue-item.sev-low {{ border-left-color: var(--low); background: #eff6ff; }}
  .issue-head {{ display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 4px; }}
  .sev-pill {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 700; color: #fff; }}
  .pill-critical {{ background: var(--crit); }}
  .pill-high {{ background: var(--high); }}
  .pill-medium {{ background: var(--med); }}
  .pill-low {{ background: var(--low); }}
  .src-pill {{ display: inline-block; padding: 2px 7px; border-radius: 6px; font-size: 11px; font-weight: 700; background: #1e293b; color: #f8fafc; }}
  .src-static {{ background: #7c3aed; }}
  .src-pixel {{ background: #be123c; }}
  .src-diff {{ background: #a21caf; }}
  .src-figma {{ background: #4f46e5; }}
  .src-vlm {{ background: #0f766e; }}
  .meta-chip {{ font-size: 11px; background: #e5e7eb; color: #374151; padding: 2px 7px; border-radius: 6px; }}
  .issue-title {{ font-weight: 600; font-size: 14px; }}
  .issue-desc {{ font-size: 13px; color: #334155; margin-top: 2px; }}
  .issue-sug {{ font-size: 12px; color: #0f766e; margin-top: 4px; }}
  .clean-note {{ color: var(--pass); font-weight: 600; }}
  .table-wrap {{ overflow-x: auto; margin-top: 10px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ border-bottom: 1px solid var(--border); padding: 8px 10px; text-align: left; vertical-align: top; }}
  th {{ background: var(--bg); font-weight: 600; }}
  code {{ background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-size: 12px; }}
  .log-item {{ border: 1px solid var(--border); border-radius: 10px; margin-top: 10px; overflow: hidden; }}
  .log-item summary {{ padding: 10px 14px; cursor: pointer; background: #fef2f2; font-size: 13px; font-weight: 600; }}
  .log-item pre {{ margin: 0; padding: 12px 14px; background: #0f172a; color: #e2e8f0; overflow-x: auto; font-size: 12px; }}
  #img-modal {{ display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.82); z-index: 999; align-items: center; justify-content: center; padding: 24px; cursor: zoom-out; }}
  #img-modal img {{ max-width: 96vw; max-height: 92vh; border-radius: 8px; }}
  .hidden {{ display: none !important; }}
</style>
</head>
<body>
<div class="container">
  <header>
    <div class="header-row">
      <div>
        <h1>Báo cáo Visual QA — {esc(config.package)}</h1>
        <div class="sub">
          {mode_info}
          VLM: <strong>{esc(config.vlm.provider)} / {esc(config.vlm.qa_model)}</strong> ·
          Thời gian: <strong>{esc(generated_at)}</strong>
        </div>
      </div>
      <span class="status-badge {gate_cls}" title="{esc(gate_message)}">{gate_label}</span>
    </div>
    <div class="sub" style="margin-top:6px;">{esc(gate_message)}</div>
  </header>

  {device_strip}

  <div class="kpi-grid">
    <div class="kpi"><div class="val">{stats['screens']}</div><div class="lbl">Màn hình</div></div>
    <div class="kpi pass"><div class="val">{stats['screens_pass']}</div><div class="lbl">Đạt (Pass)</div></div>
    {f'<div class="kpi" style="border-color:#c7d2fe;background:#eef2ff;"><div class="val" style="color:#4f46e5;">{stats["avg_fidelity_score"]}</div><div class="lbl">Khớp Figma /100</div></div>' if stats.get("avg_fidelity_score") is not None else ""}
    <div class="kpi crit"><div class="val">{stats['critical']}</div><div class="lbl">Critical</div></div>
    <div class="kpi high"><div class="val">{stats['high']}</div><div class="lbl">High</div></div>
    <div class="kpi med"><div class="val">{stats['medium']}</div><div class="lbl">Medium</div></div>
    <div class="kpi low"><div class="val">{stats['low']}</div><div class="lbl">Low</div></div>
    <div class="kpi"><div class="val">{int(stats['source_static'] or 0) + int(stats['source_pixel'] or 0) + int(stats['source_diff'] or 0)}</div><div class="lbl">Static/Pixel/Diff</div></div>
    <div class="kpi crit"><div class="val">{stats['logcat_findings']}</div><div class="lbl">Logcat lỗi</div></div>
  </div>

  <div class="filters" role="group" aria-label="Lọc mức độ lỗi">
    <button class="filter-btn active" onclick="filterSev('all', this)">Tất cả ({stats['screens']})</button>
    <button class="filter-btn" onclick="filterSev('critical', this)">Critical ({stats['critical']})</button>
    <button class="filter-btn" onclick="filterSev('high', this)">High ({stats['high']})</button>
    <button class="filter-btn" onclick="filterSev('medium', this)">Medium ({stats['medium']})</button>
    <button class="filter-btn" onclick="filterSev('low', this)">Low ({stats['low']})</button>
    <button class="filter-btn" onclick="filterSev('pass', this)">Sạch ({stats['screens_pass']})</button>
  </div>
  {profile_filters}

  {scenarios_html}
  {"".join(cards_html)}
  {steps_rows}
  {logcat_html}
</div>

<div id="img-modal" onclick="this.style.display='none'"><img id="img-modal-target" src="" alt="Preview"></div>
<script>
let activeSev = 'all';
let activeProfile = 'all';
function applyFilters() {{
  document.querySelectorAll('.screen-card').forEach(card => {{
    const sevs = (card.dataset.severities || '').split(/\\s+/);
    const prof = card.dataset.profile || '';
    const matchSev = activeSev === 'all' || sevs.includes(activeSev);
    const matchProf = activeProfile === 'all' || prof === activeProfile;
    card.classList.toggle('hidden', !(matchSev && matchProf));
  }});
}}
function filterSev(level, btn) {{
  activeSev = level;
  btn.parentElement.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  applyFilters();
}}
function filterProfile(prof, btn) {{
  activeProfile = prof;
  btn.parentElement.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  applyFilters();
}}
function swapImg(btn) {{
  const wrap = btn.closest('.shot-wrap');
  wrap.querySelector('img').src = btn.dataset.src;
  wrap.querySelectorAll('.toggle-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
}}
function openModal(src) {{
  document.getElementById('img-modal-target').src = src;
  document.getElementById('img-modal').style.display = 'flex';
}}
</script>
</body>
</html>
"""


def write_reports(
    output_dir: Path,
    config: RunConfig,
    exploration: ExplorationResult | None,
    audits: list[ScreenAuditResult],
    logcat_findings: list[LogcatFinding],
    *,
    gate_passed: bool = True,
    gate_message: str = "Quality gate tắt (--fail-on none).",
) -> dict[str, Path]:
    """Write session.json, recorded_flow.json (if any), junit.xml, report.md, and report.html."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    image_map: dict[str, dict[str, str | None]] = {}
    for audit in audits:
        image_map[audit.screen_id] = {
            "orig": _relative_or_copy(audit.screenshot_path, output_dir, "screenshots"),
            "ann": _relative_or_copy(audit.annotated_path, output_dir, "annotated"),
            "diff": _relative_or_copy(audit.diff_path, output_dir, "diffs"),
            "figma": _relative_or_copy(audit.figma_path, output_dir, "figma"),
            "sbs": _relative_or_copy(audit.side_by_side_path, output_dir, "side_by_side"),
        }

    stats = _compute_stats(audits, logcat_findings)

    session_payload: dict[str, Any] = {
        "generated_at": generated_at,
        "config": config.to_safe_dict(),
        "quality_gate": {"passed": gate_passed, "message": gate_message},
        "stats": stats,
        "exploration": (
            {
                "mode": exploration.mode,
                "package": exploration.package,
                "screen_size": list(exploration.screen_size),
                "profiles_run": exploration.profiles_run,
                "unique_screens": exploration.unique_screens,
                "stop_reason": exploration.stop_reason,
                "total_input_tokens": exploration.total_input_tokens,
                "total_output_tokens": exploration.total_output_tokens,
                "device_info": exploration.device_info.to_dict() if exploration.device_info else None,
                "perf": exploration.perf.to_dict() if exploration.perf else None,
                "trace_path": (
                    Path(exploration.trace_path).name
                    if getattr(exploration, "trace_path", None) and Path(exploration.trace_path).exists()
                    else None
                ),
                "scenario_results": exploration.scenario_results,
                "steps": [s.to_dict(output_dir) for s in exploration.steps],
            }
            if exploration is not None
            else None
        ),
        "audits": [
            {
                **a.to_dict(output_dir),
                "screenshot_path": image_map[a.screen_id]["orig"],
                "annotated_path": image_map[a.screen_id]["ann"],
                "diff_path": image_map[a.screen_id]["diff"],
                "figma_path": image_map[a.screen_id]["figma"],
                "side_by_side_path": image_map[a.screen_id]["sbs"],
            }
            for a in audits
        ],
        "logcat_findings": [f.to_dict() for f in logcat_findings],
    }

    written: dict[str, Path] = {}
    session_path = output_dir / "session.json"
    session_path.write_text(
        json.dumps(session_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    written["session"] = session_path
    if exploration is not None and getattr(exploration, "trace_path", None) and Path(exploration.trace_path).exists():
        written["trace"] = Path(exploration.trace_path)

    if exploration is not None and exploration.flow_steps:
        flow_payload = {
            "version": 1,
            "generated_at": generated_at,
            "package": config.package,
            "activity": config.activity,
            "screen_size": list(exploration.screen_size),
            "steps": [s.to_dict() for s in exploration.flow_steps],
        }
        flow_path = output_dir / "recorded_flow.json"
        flow_path.write_text(
            json.dumps(flow_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        written["flow"] = flow_path

    junit_path = output_dir / "junit.xml"
    junit_path.write_text(_build_junit_xml(config, exploration, audits, logcat_findings), encoding="utf-8")
    written["junit"] = junit_path

    md_text = _build_markdown(
        generated_at, config, exploration, audits, logcat_findings, stats, image_map, gate_passed, gate_message
    )
    md_path = output_dir / "report.md"
    md_path.write_text(md_text, encoding="utf-8")
    written["markdown"] = md_path

    html_text = _build_html(
        generated_at, config, exploration, audits, logcat_findings, stats, image_map, gate_passed, gate_message
    )
    html_path = output_dir / "report.html"
    html_path.write_text(html_text, encoding="utf-8")
    written["html"] = html_path

    return written
