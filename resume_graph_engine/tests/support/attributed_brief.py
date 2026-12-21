"""Stub drafts attribute their sources the way the targeting brief contract asks of a real author."""

from __future__ import annotations

import re

_URL_RE = re.compile(r"https?://[^\s)>\]\"']+")


def attribute_stub_brief(draft: str, prompt: str) -> str:
    """Mark the first bullet and list the first retrieved URL; JSON payloads and sourced drafts pass through."""
    match = _URL_RE.search(prompt)
    if not match or draft.lstrip().startswith(("{", "[")) or "## Sources" in draft:
        return draft
    marked, count = re.subn(r"(?m)^(- .+)$", r"\1 [1]", draft, count=1)
    if not count:
        return draft
    return f"{marked}\n\n## Sources\n- [1] Fixture publisher, 2026: Retrieved record. {match.group(0)}"
