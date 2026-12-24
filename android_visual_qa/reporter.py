"""Layer 4 Reporting: standalone HTML, Markdown, session.json, and recorded_flow.json."""

from __future__ import annotations

import html
import json
import shutil
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adb import LogcatFinding
from .agent import ExplorationResult
from .config import RunConfig
from .visual_qa import ScreenAuditResult

_SEVERITY_LABELS = {
    "critical": "Nghiêm trọng",
    "high": "Cao",
    "medium": "Trung bình",
    "low": "Thấp",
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
) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for audit in audits:
        for issue in audit.issues:
            counts[issue.severity] += 1
    return {
        "screens": len(audits),
        "screens_pass": sum(1 for a in audits if a.overall_status == "pass"),
        "screens_warning": sum(1 for a in audits if a.overall_status == "warning"),
        "screens_fail": sum(1 for a in audits if a.overall_status == "fail"),
        "total_issues": sum(counts.values()),
        "critical": counts["critical"],
        "high": counts["high"],
        "medium": counts["medium"],
        "low": counts["low"],
        "logcat_findings": len(logcat_findings),
    }


def _build_markdown(
    generated_at: str,
    config: RunConfig,
    exploration: ExplorationResult | None,
    audits: list[ScreenAuditResult],
    logcat_findings: list[LogcatFinding],
    stats: dict[str, int],
    image_map: dict[str, tuple[str | None, str | None]],
) -> str:
    lines: list[str] = [
        "# Báo cáo Visual QA — Android AI Tester",
        "",
        f"- **Thời gian**: {generated_at}",
        f"- **Ứng dụng**: `{config.package}`",
        f"- **Provider / Model**: `{config.vlm.provider}` / `{config.vlm.model}` (QA: `{config.vlm.qa_model}`)",
    ]
    if exploration is not None:
        lines.append(
            f"- **Chế độ chạy**: `{exploration.mode}` | **Kích thước màn**: `{exploration.screen_size[0]}x{exploration.screen_size[1]}` | **Dừng vì**: `{exploration.stop_reason}`"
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
            f"| Cảnh báo Logcat (Crash/ANR/Overflow) | {stats['logcat_findings']} |",
            "",
        ]
    )

    if audits:
        lines.append("## Chi tiết theo màn hình")
        lines.append("")
        for audit in audits:
            orig_rel, ann_rel = image_map.get(audit.screen_id, (None, None))
            lines.append(
                f"### {audit.screen_name} (`{audit.theme}`, bước {audit.step_index}) — **{audit.overall_status.upper()}**"
            )
            if audit.screen_summary:
                lines.append(audit.screen_summary)
            if audit.error:
                lines.append(f"> ⚠️ Lỗi VLM: {audit.error}")
            if ann_rel:
                lines.append(f"- Ảnh khoanh lỗi: `{ann_rel}` (gốc: `{orig_rel}`)")
            elif orig_rel:
                lines.append(f"- Ảnh gốc: `{orig_rel}`")
            lines.append("")

            if not audit.issues:
                lines.append("- Không phát hiện lỗi giao diện.")
            else:
                for idx, issue in enumerate(audit.issues, start=1):
                    bbox_txt = f" `bbox={list(issue.bbox)}`" if issue.bbox else ""
                    lines.append(
                        f"{idx}. **[{issue.severity.upper()}]** ({issue.category}) {issue.title}{bbox_txt}"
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
                "| Bước | Theme | Màn hình | Hành động | Trạng thái |",
                "|---:|---|---|---|---|",
            ]
        )
        for s in exploration.steps:
            safe_name = s.screen_name.replace("|", "\\|")
            safe_act = s.action.replace("|", "\\|")
            lines.append(f"| {s.step_index} | {s.theme} | {safe_name} | `{safe_act}` | {s.status} |")
        lines.append("")

    if logcat_findings:
        lines.extend(["## Lỗi Logcat (Crash / ANR / Flutter Overflow)", ""])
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
    stats: dict[str, int],
    image_map: dict[str, tuple[str | None, str | None]],
) -> str:
    esc = html.escape

    cards_html: list[str] = []
    for audit in audits:
        orig_rel, ann_rel = image_map.get(audit.screen_id, (None, None))
        severities = sorted({i.severity for i in audit.issues})
        data_sev = " ".join(severities) if severities else "pass"
        badge_cls = f"badge-{esc(audit.overall_status)}"
        default_img = ann_rel or orig_rel or ""
        toggle_html = ""
        if orig_rel and ann_rel:
            toggle_html = (
                f'<div class="img-toggle">'
                f'<button type="button" class="toggle-btn active" data-src="{esc(ann_rel)}" onclick="swapImg(this)">Có khoanh lỗi</button>'
                f'<button type="button" class="toggle-btn" data-src="{esc(orig_rel)}" onclick="swapImg(this)">Ảnh gốc</button>'
                f"</div>"
            )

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
                f'<span class="meta-chip">{esc(issue.category)}</span>'
                f"{bbox_html}"
                f"</div>"
                f'<div class="issue-title">{esc(issue.title)}</div>'
                f'<div class="issue-desc">{esc(issue.description)}</div>'
                f"{sug_html}"
                f"</div>"
            )

        cards_html.append(
            f'<section class="screen-card" data-severities="{esc(data_sev)}">'
            f'<div class="card-header">'
            f'<div><h2>{esc(audit.screen_name)}</h2>'
            f'<div class="card-meta">Bước {audit.step_index} · Theme: <strong>{esc(audit.theme)}</strong> · {len(audit.issues)} lỗi</div>'
            f"</div>"
            f'<span class="status-badge {badge_cls}">{esc(audit.overall_status.upper())}</span>'
            f"</div>"
            f'<div class="card-body">'
            f"{img_html}"
            f'<div class="details-wrap">'
            f'<p class="summary-text">{esc(audit.screen_summary)}</p>'
            f'{"".join(issues_html_parts)}'
            f"</div></div></section>"
        )

    steps_rows = ""
    if exploration is not None and exploration.steps:
        rows: list[str] = []
        for s in exploration.steps:
            rows.append(
                f"<tr>"
                f"<td>{s.step_index}</td>"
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
            "<th>#</th><th>Theme</th><th>Màn hình</th><th>Hành động</th><th>Lý do</th><th>TT</th>"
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
        logcat_html = (
            f'<section class="panel"><h2>Cảnh báo Logcat ({len(logcat_findings)})</h2>'
            f'{"".join(blocks)}</section>'
        )

    mode_info = ""
    if exploration is not None:
        mode_info = (
            f"Chế độ: <strong>{esc(exploration.mode)}</strong> · "
            f"Kích thước: <strong>{exploration.screen_size[0]}×{exploration.screen_size[1]}</strong> · "
            f"Dừng: <strong>{esc(exploration.stop_reason)}</strong> · "
        )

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
  .container {{ max-width: 1180px; margin: 0 auto; padding: 24px 16px 48px; }}
  header {{ background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 20px 24px; margin-bottom: 18px; }}
  h1 {{ margin: 0 0 6px; font-size: 22px; }}
  h2 {{ margin: 0; font-size: 17px; }}
  .sub {{ color: var(--muted); font-size: 13px; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; margin-bottom: 18px; }}
  .kpi {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px; }}
  .kpi .val {{ font-size: 26px; font-weight: 700; line-height: 1.1; }}
  .kpi .lbl {{ font-size: 12px; color: var(--muted); margin-top: 4px; }}
  .kpi.crit .val {{ color: var(--crit); }}
  .kpi.high .val {{ color: var(--high); }}
  .kpi.med .val {{ color: var(--med); }}
  .kpi.low .val {{ color: var(--low); }}
  .kpi.pass .val {{ color: var(--pass); }}
  .filters {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 18px; }}
  .filter-btn {{ border: 1px solid var(--border); background: var(--surface); color: var(--text); padding: 6px 14px; border-radius: 999px; font-size: 13px; cursor: pointer; }}
  .filter-btn.active {{ background: var(--primary); color: #fff; border-color: var(--primary); }}
  .screen-card, .panel {{ background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 18px 20px; margin-bottom: 18px; }}
  .card-header {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; border-bottom: 1px solid var(--border); padding-bottom: 12px; margin-bottom: 14px; }}
  .card-meta {{ font-size: 13px; color: var(--muted); margin-top: 3px; }}
  .status-badge {{ padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; color: #fff; }}
  .badge-pass {{ background: var(--pass); }}
  .badge-warning {{ background: var(--med); }}
  .badge-fail {{ background: var(--crit); }}
  .card-body {{ display: grid; grid-template-columns: minmax(240px, 340px) 1fr; gap: 20px; align-items: start; }}
  @media (max-width: 780px) {{ .card-body {{ grid-template-columns: 1fr; }} }}
  .shot-wrap img {{ width: 100%; border-radius: 10px; border: 1px solid var(--border); cursor: zoom-in; background: #111; display: block; }}
  .shot-wrap.empty {{ padding: 40px 16px; text-align: center; color: var(--muted); background: var(--bg); border-radius: 10px; }}
  .img-toggle {{ display: flex; gap: 6px; margin-bottom: 8px; }}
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
    <h1>Báo cáo Visual QA — {esc(config.package)}</h1>
    <div class="sub">
      {mode_info}
      VLM: <strong>{esc(config.vlm.provider)} / {esc(config.vlm.qa_model)}</strong> ·
      Thời gian: <strong>{esc(generated_at)}</strong>
    </div>
  </header>

  <div class="kpi-grid">
    <div class="kpi"><div class="val">{stats['screens']}</div><div class="lbl">Màn hình</div></div>
    <div class="kpi pass"><div class="val">{stats['screens_pass']}</div><div class="lbl">Đạt (Pass)</div></div>
    <div class="kpi crit"><div class="val">{stats['critical']}</div><div class="lbl">Critical</div></div>
    <div class="kpi high"><div class="val">{stats['high']}</div><div class="lbl">High</div></div>
    <div class="kpi med"><div class="val">{stats['medium']}</div><div class="lbl">Medium</div></div>
    <div class="kpi low"><div class="val">{stats['low']}</div><div class="lbl">Low</div></div>
    <div class="kpi crit"><div class="val">{stats['logcat_findings']}</div><div class="lbl">Logcat lỗi</div></div>
  </div>

  <div class="filters" role="group" aria-label="Lọc mức độ lỗi">
    <button class="filter-btn active" onclick="filterCards('all', this)">Tất cả ({stats['screens']})</button>
    <button class="filter-btn" onclick="filterCards('critical', this)">Critical ({stats['critical']})</button>
    <button class="filter-btn" onclick="filterCards('high', this)">High ({stats['high']})</button>
    <button class="filter-btn" onclick="filterCards('medium', this)">Medium ({stats['medium']})</button>
    <button class="filter-btn" onclick="filterCards('low', this)">Low ({stats['low']})</button>
    <button class="filter-btn" onclick="filterCards('pass', this)">Sạch ({stats['screens_pass']})</button>
  </div>

  {"".join(cards_html)}
  {steps_rows}
  {logcat_html}
</div>

<div id="img-modal" onclick="this.style.display='none'"><img id="img-modal-target" src="" alt="Preview"></div>
<script>
function swapImg(btn) {{
  const wrap = btn.closest('.shot-wrap');
  wrap.querySelector('img').src = btn.dataset.src;
  wrap.querySelectorAll('.toggle-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
}}
function filterCards(level, btn) {{
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  document.querySelectorAll('.screen-card').forEach(card => {{
    const sevs = (card.dataset.severities || '').split(/\\s+/);
    if (level === 'all' || sevs.includes(level)) {{
      card.classList.remove('hidden');
    }} else {{
      card.classList.add('hidden');
    }}
  }});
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
) -> dict[str, Path]:
    """Write session.json, recorded_flow.json (if any), report.md, and report.html."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    image_map: dict[str, tuple[str | None, str | None]] = {}
    for audit in audits:
        orig_rel = _relative_or_copy(audit.screenshot_path, output_dir, "screenshots")
        ann_rel = _relative_or_copy(audit.annotated_path, output_dir, "annotated")
        image_map[audit.screen_id] = (orig_rel, ann_rel)

    stats = _compute_stats(audits, logcat_findings)

    # Save session.json (API keys strictly excluded).
    session_payload: dict[str, Any] = {
        "generated_at": generated_at,
        "config": config.to_safe_dict(),
        "stats": stats,
        "exploration": (
            {
                "mode": exploration.mode,
                "package": exploration.package,
                "screen_size": list(exploration.screen_size),
                "unique_screens": exploration.unique_screens,
                "stop_reason": exploration.stop_reason,
                "total_input_tokens": exploration.total_input_tokens,
                "total_output_tokens": exploration.total_output_tokens,
                "steps": [s.to_dict(output_dir) for s in exploration.steps],
            }
            if exploration is not None
            else None
        ),
        "audits": [
            {
                **a.to_dict(output_dir),
                "screenshot_path": image_map[a.screen_id][0],
                "annotated_path": image_map[a.screen_id][1],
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

    md_text = _build_markdown(
        generated_at, config, exploration, audits, logcat_findings, stats, image_map
    )
    md_path = output_dir / "report.md"
    md_path.write_text(md_text, encoding="utf-8")
    written["markdown"] = md_path

    html_text = _build_html(
        generated_at, config, exploration, audits, logcat_findings, stats, image_map
    )
    html_path = output_dir / "report.html"
    html_path.write_text(html_text, encoding="utf-8")
    written["html"] = html_path

    return written
