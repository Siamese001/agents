"""A usable research brief for tests that run Phase 1.

Phase 1 stops before the plan when the research brief is empty, blocked or has too little substance
(``apps_rg.prerequisites.research_brief_usability``). Tests that drive Phase 1 past that point pass
this brief; tests of the stop itself pass their own unusable text.
"""

from __future__ import annotations

USABLE_RESEARCH_BRIEF = (
    "# Company briefing\n"
    "The company sells workflow software to regional insurers and banks and is building an agent "
    "platform. Leadership wants governed AI in production this year, measured against cost and revenue "
    "outcomes, and expects the new leader to grow the platform team and coach business sponsors on adoption."
)

__all__ = ["USABLE_RESEARCH_BRIEF"]
