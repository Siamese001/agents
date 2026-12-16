"""apps-test-model: LAW. A role narrative is told who the role led when only an approved metric of its
own role episode says so, and a hyphenated group size ("20-member ... team") reads as role scope.

Run 519a2dfdd69d: the IBM narrative wrote "Steered architecture and delivery at IBM for regulated
insurers and banks, ..." and the role judge answered remit_and_mandate_framing NO (OMITTED_CONSTRAINT).
None of its five role episodes stated a team in its scope prose. The one statement of who the role
led was an approved, selected, unallocated metric outcome on its own customer-success episode:
"... across a 20-member distributed global team spanning EMEA, APAC, and North America". The scope
reader skipped "20-member" (the count reader needs a space after the number), and the narrative pool
never looked at metric outcomes, so the IBM narrative got no ROLE_SCOPE block and no role-scope gate.

Scope comes only from verified, approved text bound to the narrative's own role episode; a metric
that is not approved, not selected, already allocated, not eligible for the narrative, or that
names no one lends no scope.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.detail_ownership import decide_detail_ownership
from apps_rg.runtime.c0.c0_fact_anchor import select_disjoint_narrative_candidates
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    ROLE_SCOPE_GATE_ID,
    reserved_detail_gates,
    reserved_details_prompt_block,
)
from apps_rg.runtime.quality.resume_details import extract_counts, role_scope_statements

_TEAM_METRIC_ID = "metric_cs_workshop_cadence"
_TEAM_METRIC = (
    "executive partner architecture workshops and adoption-readiness governance across a 20-member "
    "distributed global team spanning EMEA, APAC, and North America"
)
_TEAM = "20-member distributed global team"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (_TEAM_METRIC, [(_TEAM, "distributed global team")]),
        ("guiding a 20-member distributed sales team", [("20-member distributed sales team", "distributed sales team")]),
        ("Built a 12-person engineering organization.", [("12-person engineering organization", "engineering organization")]),
        ("Ran a 40-engineer platform team", [("40-engineer platform team", "platform team")]),
        ("a 20-member team", [("20-member team", "team")]),
        # A size that is no group of people, a one-person team, or a clause between size and group is not scope.
        ("Ran a 3-week sprint for the team", []),
        ("a 1-person team", []),
        ("a 5-person and the team", []),
        ("A 50-user executive portal over 3,500+ governed entities", []),
    ],
)
def test_a_hyphenated_group_size_is_role_scope(text: str, expected: list[tuple[str, str]]) -> None:
    assert role_scope_statements(text) == expected


def test_a_hyphenated_group_size_is_not_a_counted_detail() -> None:
    """Detail ownership's count reader is unchanged: no new reserved figures appear anywhere."""
    assert extract_counts(_TEAM_METRIC) == []


def _metric(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "candidate_type": "metric_outcome",
        "candidate_id": _TEAM_METRIC_ID,
        "root_id": "reb_cs",
        "decision": "selected",
        "authority_pass": True,
        "approved": True,
        "ranking_score": 2.8,
        "authority": {
            "authority_pass": True,
            "approved": True,
            "approval_status": "APPROVED_GRAPH_SSOT",
            "section_allowed": True,
            "claim_eligible": True,
        },
        "section_eligibility": ["acme_bullets", "acme_narrative"],
        "metric": _TEAM_METRIC,
    }
    row.update(overrides)
    return row


def _root(root_id: str, *, text: str, score: float) -> list[dict[str, Any]]:
    return [
        {"candidate_type": "role_episode_root", "root_id": root_id, "candidate_id": root_id, "authority_pass": True, "ranking_score": score, "employer_lane": "acme", "claim_text": text},
        {"candidate_type": "source_fact", "root_id": root_id, "candidate_id": f"fact_{root_id}", "authority_pass": True},
        {"candidate_type": "leaf_skill", "root_id": root_id, "candidate_id": f"skill_{root_id}", "skill_label": "label", "authority_pass": True},
    ]


_BULLETS = [
    {"section_id": "acme_bullets", "candidate_id": "c1", "claim_unit_id": "acme_bullets:01", "root_id": "reb_build", "employer_lane": "acme"},
    {"section_id": "acme_bullets", "candidate_id": "c2", "claim_unit_id": "acme_bullets:02", "root_id": "reb_build_2", "employer_lane": "acme"},
]


def _derive(metric: dict[str, Any] | None, *, allocated: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    ledger = [
        *_root("reb_other", text="Built an evaluation harness for claims models.", score=9.0),
        *_root("reb_cs", text="Drove customer-success value realization for regulated banks.", score=1.0),
    ]
    if metric is not None:
        ledger.append(metric)
    return select_disjoint_narrative_candidates(
        narrative_section="acme_narrative",
        bullet_section="acme_bullets",
        upstream_bullet_assignments=_BULLETS,
        all_assignments=[*_BULLETS, *(allocated or [])],
        section_plans={"acme_narrative": {"graph_candidate_decision_ledger": ledger}},
    )


def _narrative_ownership(derived: list[dict[str, Any]]) -> dict[str, Any]:
    plan = {"assignments": [{**row, "section_id": "acme_bullets"} for row in _BULLETS] + derived}
    return decide_detail_ownership(plan)


def test_the_narrative_takes_who_it_led_from_its_own_approved_unallocated_metric() -> None:
    derived = _derive(_metric())
    assert [row["root_id"] for row in derived] == ["reb_cs", "reb_other"]
    scope_row = derived[0]
    assert scope_row["root_scope_metric_outcome_id"] == _TEAM_METRIC_ID
    assert scope_row["root_scope_metric_text"] == _TEAM_METRIC
    # The writer may cite the metric: the claim binder accepts it through the row's citation refs.
    assert _TEAM_METRIC_ID in scope_row["citation_refs"]
    # Scope evidence only: the row's own figure fields stay empty, so nothing is allocated twice.
    assert not scope_row.get("metric_outcome_id") and not scope_row.get("metric_text")
    assert "root_scope_metric_text" not in derived[1]

    decided = _narrative_ownership(derived)
    narrative = decided["acme_narrative"]
    assert narrative["role_scope"]["led"] == [_TEAM]
    assert narrative["role_scope"]["statements"][0]["root_id"] == "reb_cs"
    assert narrative["role_scope"]["summary_fact_sentences"] == []
    assert narrative["reserved_details"] == []
    # Not a team size the summary shares, and no other section gets a scope block from it.
    assert "shared_role_scale" not in decided["executive_summary"]
    assert "role_scope" not in decided["acme_bullets"]

    plan = {"detail_ownership": narrative}
    block = reserved_details_prompt_block(plan)
    assert "<ROLE_SCOPE>" in block and _TEAM in block
    unscoped = "Steered architecture and delivery for regulated insurers and banks on cloud foundations."
    scoped = "Steered architecture and delivery for regulated insurers and banks with a 20-member distributed global team."
    gate = {row["gate_id"]: row for row in reserved_detail_gates(unscoped, plan)}[ROLE_SCOPE_GATE_ID]
    assert gate["pass"] is False and _TEAM in gate["failure_reason"]
    assert {row["gate_id"]: row["pass"] for row in reserved_detail_gates(scoped, plan)}[ROLE_SCOPE_GATE_ID] is True


@pytest.mark.parametrize(
    ("case", "metric", "allocated"),
    [
        ("no metric", None, None),
        ("not selected", _metric(decision="rejected"), None),
        ("not approved", _metric(authority={**_metric()["authority"], "approval_status": "PENDING_REVIEW"}), None),
        ("section not allowed", _metric(authority={**_metric()["authority"], "section_allowed": False}), None),
        ("not eligible for the narrative", _metric(section_eligibility=["acme_bullets"]), None),
        ("authority failed", _metric(authority_pass=False, authority={**_metric()["authority"], "authority_pass": False}), None),
        ("names no one", _metric(metric="cut onboarding time from 9 to 4 weeks across 12 regulated banks"), None),
        ("already allocated", _metric(), [{"section_id": "executive_summary", "root_id": "reb_s", "metric_outcome_id": _TEAM_METRIC_ID}]),
    ],
)
def test_a_metric_lends_no_scope_unless_approved_selected_eligible_unallocated_and_naming_people(
    case: str, metric: dict[str, Any] | None, allocated: list[dict[str, Any]] | None
) -> None:
    derived = _derive(metric, allocated=allocated)
    assert [row["root_id"] for row in derived] == ["reb_other", "reb_cs"], case
    assert not any("root_scope_metric_text" in row for row in derived), case
    assert all(row["citation_refs"] == [f"fact_{row['root_id']}"] for row in derived), case
    assert "role_scope" not in _narrative_ownership(derived)["acme_narrative"], case
