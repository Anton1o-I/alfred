"""Blocks of text that code builds for the tasks prompts in the registry."""

from __future__ import annotations

from collections.abc import Mapping


def name_mapping_block(name_map: Mapping[str, str]) -> str:
    """Render a 'primary = <name>, secondary = <name>' hint into the prompt.

    Returns an empty string when no names are configured — the model then
    falls back to literal household/primary/secondary classification.
    """
    if not name_map:
        return ""
    lines = ["  Name → user_id mapping:"]
    for uid in ("primary", "secondary"):
        if uid in name_map:
            lines.append(f"    • '{name_map[uid]}' → {uid}")
    lines.append(
        "  When the user names one of these people, set assignee to the "
        "matching user_id. Treat case-insensitive matches and common "
        "shortenings as a match."
    )
    return "\n".join(lines) + "\n"


def format_existing_block(chores: list[dict]) -> str:
    """Render the active chore list for inclusion in dedup/target prompts."""
    if not chores:
        return "  (none)"
    lines = []
    for c in chores:
        rule = c.get("recurrence_rule") or {}
        freq = rule.get("frequency") or "?"
        byday = rule.get("byday") or []
        when = f"{freq.lower()}"
        if byday:
            when += f" on {','.join(byday)}"
        lines.append(
            f"  - id={c['id']}  '{c['title']}'  ({when}, "
            f"{c.get('recurrence_type', '?')}-based, assignee={c.get('assignee', '?')})"
        )
    return "\n".join(lines)
