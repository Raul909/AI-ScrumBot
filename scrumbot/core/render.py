"""Plain-Markdown renderers for analytics.

Used wherever a fast, deterministic answer beats an LLM round-trip: the
``health`` command, scheduled digests, the CLI and the REST API's text format.
The output is conservative Markdown (bold + bullets) that reads well on Slack,
Discord, Teams, Telegram and in a terminal.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from scrumbot.core.analytics import Risk, Severity, SprintReport

_STATUS_TEXT = {
    "on_track": "on track",
    "at_risk": "at risk",
    "off_track": "off track",
    "done": "complete",
    "unknown": "no schedule to compare against",
}
_SEVERITY_ICON = {Severity.HIGH: "[HIGH]", Severity.MEDIUM: "[MED]", Severity.LOW: "[LOW]"}


def _progress_line(report: SprintReport) -> str:
    snap = report.snapshot
    if snap.uses_points:
        done = f"{snap.completed_points:g}/{snap.committed_points:g} pts"
    else:
        done = f"{snap.counts.get('done', 0)}/{snap.total} items"
    line = f"{snap.pct_complete:.0f}% done ({done})"
    if snap.pct_time_elapsed is not None:
        line += f" with {snap.pct_time_elapsed:.0f}% of the time used"
    if snap.days_left is not None:
        line += f", {snap.days_left} day(s) left"
    return line + f" -> **{_STATUS_TEXT.get(snap.status, snap.status)}**"


def render_risk(risk: Risk) -> str:
    text = f"{_SEVERITY_ICON[risk.severity]} **{risk.title}** - {risk.detail}"
    if risk.suggestion:
        text += f"\n  -> {risk.suggestion}"
    return text


def render_report(report: SprintReport, team_name: str = "", max_risks: int = 6) -> str:
    snap = report.snapshot
    header = f"**{team_name + ' - ' if team_name else ''}{snap.scope}**"
    lines: List[str] = [header]
    if snap.sprint and snap.sprint.goal:
        lines.append(f"Goal: _{snap.sprint.goal}_")
    lines.append(f"Health: **{report.health_score}/100 ({report.health_label})**")
    lines.append(f"Progress: {_progress_line(report)}")
    c = snap.counts
    lines.append(
        f"Board: {c.get('todo', 0)} to do | {c.get('in_progress', 0)} in progress | "
        f"{c.get('in_review', 0)} in review | {c.get('blocked', 0)} blocked | {c.get('done', 0)} done"
    )
    if report.recently_done:
        lines.append(f"Finished in the last 24h: {', '.join(report.recently_done[:10])}")

    if report.risks:
        lines.append("")
        lines.append("**What needs attention**")
        for risk in report.risks[:max_risks]:
            lines.append(f"- {render_risk(risk)}")
        if len(report.risks) > max_risks:
            lines.append(f"- ...and {len(report.risks) - max_risks} lower-priority note(s).")
    else:
        lines.append("")
        lines.append("No risks detected. Keep the flow going.")

    busy = [m for m in report.workload if m.active or m.open_items]
    if busy:
        lines.append("")
        lines.append("**Workload** (active / open)")
        for m in busy[:10]:
            flag = " - over WIP limit" if m.over_limit else ""
            lines.append(f"- {m.name}: {m.active} / {m.open_items}{flag}")
    return "\n".join(lines)


def render_digest(report: SprintReport, risks: Sequence[Risk], team_name: str = "") -> str:
    """Short proactive message for scheduled health checks."""
    lines = [
        f"**Sprint health check{' - ' + team_name if team_name else ''}: "
        f"{report.health_score}/100 ({report.health_label})**",
        _progress_line(report),
        "",
    ]
    lines.extend(f"- {render_risk(r)}" for r in risks)
    return "\n".join(lines)


def render_standups(updates: Sequence[Dict[str, Any]], missing: Sequence[str], day: str) -> str:
    """Deterministic standup digest (used when no LLM is configured)."""
    lines = [f"**Standup - {day}**"]
    if not updates:
        lines.append("No updates have been posted yet.")
    for u in updates:
        lines.append(f"**{u['person']}**")
        if u.get("yesterday"):
            lines.append(f"- Done: {u['yesterday']}")
        if u.get("today"):
            lines.append(f"- Today: {u['today']}")
        if u.get("blockers"):
            lines.append(f"- Blockers: {u['blockers']}")
    blockers = [u for u in updates if (u.get("blockers") or "").strip().lower() not in ("", "none", "no", "n/a", "-")]
    if blockers:
        lines.append("")
        lines.append("**Needs help:** " + ", ".join(u["person"] for u in blockers))
    if missing:
        lines.append("")
        lines.append("**Not checked in yet:** " + ", ".join(missing))
    return "\n".join(lines)


def render_items(items: Sequence[Dict[str, Any]], empty: str = "Nothing found.") -> str:
    if not items:
        return empty
    rows = []
    for it in items:
        extra: List[str] = [it.get("status", "")]
        if it.get("assignee"):
            extra.append(str(it["assignee"]))
        if it.get("points") is not None:
            extra.append(f"{it['points']:g} pts")
        rows.append(f"- **{it['key']}** {it['title']} ({', '.join(e for e in extra if e)})")
    return "\n".join(rows)


def plain_summary(report: Optional[SprintReport]) -> str:
    """One-line situation summary for the agent's briefing."""
    if report is None:
        return "Board data unavailable."
    snap = report.snapshot
    risks = "; ".join(f"{r.title} ({r.severity.value})" for r in report.risks[:5]) or "none"
    goal = f' (goal: "{snap.sprint.goal}")' if snap.sprint and snap.sprint.goal else ""
    return (
        f"{snap.scope}{goal}: {_progress_line(report).replace('**', '')}. "
        f"Health {report.health_score}/100 ({report.health_label}). Top risks: {risks}."
    )
