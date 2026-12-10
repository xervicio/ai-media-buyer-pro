"""Markdown reports from cycle output. Only data present in the cycle output
is reported; nothing is estimated or invented."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ai_media_buyer.storage.db import runtime_dir
from ai_media_buyer.util import redact


def _fmt(v):
    return "n/a" if v is None else (f"{v:,.2f}" if isinstance(v, float) else str(v))


def render(cycle: dict, display_name: str, now: datetime) -> str:
    s = cycle["summary"]
    lines = [
        f"# AI Media Buyer Pro - {cycle['kind']} report",
        "",
        f"- Account: {display_name} (`{cycle['account_key']}`)",
        f"- Generated: {now.isoformat()}",
        f"- Mode: **{cycle['mode']}**  |  Cycle: `{cycle['cycle_id']}`  |  Run: `{cycle['run_id']}`",
        f"- Writes enabled this run: {s['writes_enabled']}",
        "",
        "## Classification summary",
        "",
        "| Classification | Ads |", "|---|---|",
    ]
    for k, n in sorted(s["classifications"].items()):
        lines.append(f"| {k} | {n} |")
    lines += ["", "## Ads", "", "| Ad | Class | Spend | Results | Cost/result | ROAS | Eligible at | Reason |",
              "|---|---|---|---|---|---|---|---|"]
    for v in cycle["verdicts"]:
        m = v.get("metrics") or {}
        lines.append(f"| {v['ad_id']} | {v['classification']} | {_fmt(m.get('spend'))} | {_fmt(m.get('results'))} | "
                     f"{_fmt(m.get('cost_per_result'))} | {_fmt(m.get('roas'))} | "
                     f"{(v.get('eligibility') or {}).get('minimum_eligible_at') or 'n/a'} | {'; '.join(v['reasons'])[:120]} |")
    lines += ["", "## Actions (planned/approved are NOT executed until verified on the platform)", ""]
    if not cycle["actions"]:
        lines.append("No actions planned.")
    else:
        lines += ["| Action | Type | Target | Status | Notes |", "|---|---|---|---|---|"]
        for a in cycle["actions"]:
            lines.append(f"| {a['action_id']} | {a['action_type']} | {a['target_id']} | {a['status']} | "
                         f"{(a.get('block_reasons') or '')[:140]} |")
    if cycle.get("skipped"):
        lines += ["", "## Recommendations not executed this run", ""]
        for k in cycle["skipped"]:
            lines.append(f"- {k['action_type']} on {k['target_id']}: {k['reason']}")
    if cycle.get("incidents"):
        lines += ["", "## URGENT incidents", ""]
        for i in cycle["incidents"]:
            lines.append(f"- **{i['severity'].upper()} {i['kind']}**: {i['detail']}")
    if cycle.get("migrations"):
        lines += ["", "## Migration checks", ""]
        for m in cycle["migrations"]:
            conds = ", ".join(f"{k}={val}" for k, val in m["conditions"].items())
            lines.append(f"- Ad {m['ad_id']} stage {m['stage']}: **{m['result']}** ({conds})")
    flagged = [v for v in cycle["verdicts"] if v.get("flags")]
    if flagged or cycle.get("notes"):
        lines += ["", "## Alerts and notes", ""]
        for v in flagged:
            lines.append(f"- Ad {v['ad_id']}: {'; '.join(v['flags'])}")
        for n in cycle.get("notes", []):
            lines.append(f"- {n}")
    if cycle["mode"] == "dry_run":
        lines += ["", "> DRY RUN: nothing was changed on any ad platform. Simulated actions show what would be proposed."]
    return redact("\n".join(lines)) + "\n"


def save(text: str, account_key: str, kind: str, now: datetime) -> Path:
    d = runtime_dir() / "reports" / account_key.replace(":", "_")
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{now:%Y%m%dT%H%M%SZ}-{kind}.md"
    p.write_text(text)
    return p
