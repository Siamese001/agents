"""A growth range binds to the verified sentence that states it, whichever side names what was counted.

Run 47 refused a correct bullet: the verified text says "scaled the engineering organization from 8 to 28"
and the bullet said "from 8 to 28 engineers", which the exact-figure check read as an unverified "28 engineers".
"""
from __future__ import annotations

import pytest

from apps_rg.runtime.c0.resume_graph_claim_binding import validate_claim_rows_against_resume_graph_allocation

SECTION = "unify_bullets"


def _plan() -> dict:
    return {
        "allocation_plan_digest": "d" * 64,
        "facts": [],
        "allocation_assignments": [
            {
                "section_id": SECTION,
                "claim_unit_id": f"{SECTION}:bul_unify_005",
                "root_id": "reb_x",
                "fact_id": "fact_x",
                "skill_id": "skill_x",
                "metric_outcome_id": "metric_x",
                "metric_text": "20% gross margin expansion",
                "metric_value": "20",
                "metric_unit": "PERCENT",
                "normalized_metric_signature": "20 pct",
                "graph_path_ids": ["p"],
                "edge_ids": ["e"],
                "citation_refs": ["fact_x"],
                "root_claim_text": "Productized platform capabilities and scaled the engineering organization from 8 to 28",
                "root_claim_outcome": "Generated $22M in IP-led revenue and expanded gross margins by 20%.",
            }
        ],
    }


def _failures(text: str) -> list[str]:
    row = {"claim_text": text, "source_fact_ids": ["bul_unify_005", "fact_x"]}
    return validate_claim_rows_against_resume_graph_allocation(
        section_id=SECTION, claim_rows=[row], selected_fact_plan=_plan()
    )


@pytest.mark.parametrize(
    "text",
    [
        "Grew the team from 8 to 28 engineers, which produced $22M in IP-led revenue and 20% gross margin expansion.",
        "Grew the team from 8 engineers to 28 engineers with 20% gross margin expansion.",
        "Scaled the engineering organization from 8 to 28 with 20% gross margin expansion.",
    ],
)
def test_the_verified_range_binds(text: str) -> None:
    assert _failures(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "Grew the team from 8 to 38 engineers with 20% gross margin expansion.",
        "Grew the team from 5 to 28 engineers with 20% gross margin expansion.",
        "Grew the book from 8 to 28 clients with 20% gross margin expansion.",
        "Hired 28 engineers with 20% gross margin expansion.",
        "Grew the team from 28 to 8 engineers with 20% gross margin expansion.",
        "Grew the team from 8 to 28 engineers, which produced $25M in IP-led revenue.",
    ],
)
def test_any_other_figure_is_still_refused(text: str) -> None:
    assert any("rendered_metric_exact_value_unit_binding_failed" in f for f in _failures(text))
