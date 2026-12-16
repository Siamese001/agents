"""A role narrative's spare-root pool follows the same partner co-sell mandate as the rest of C0.

Runs a894a5ae7cbc, 519a2dfdd69d, and ea8f794a4f80 (a Chief AI Officer mandate routed to
``svp_agentic_engineering`` with commercial pairing) filled all six Unify narrative rows with the
two partner co-sell role episodes, while the C0.3 selector demotes those episodes for that profile
and the bullet allocation skips them. Run d5c760b2a68d, same JD, flipped the narrative gate only
because a model-written research brief said "client delivery" (read as forward-deployed context),
so the same mandate gave a different narrative. The narrative gate now reads one shared policy.
"""

from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0 import mandate_routing_engine as routing
from apps_rg.runtime.c0.allocation import slot_candidates
from apps_rg.runtime.c0.c0_fact_anchor import select_disjoint_narrative_candidates
from apps_rg.runtime.c0.jd_requirement_ids import PARTNER_ONLY_REQUIREMENT_IDS
from apps_rg.runtime.sections import graph_role_episode_selector as selector

_COSELL_ROOT = "reb_unify_partner_channel_cosell"
_KIND = {"leaf_skill": "skill", "source_fact": "fact"}


def _row(candidate_type: str, root_id: str, candidate_id: str = "", *, rank: float = 1.0) -> dict[str, Any]:
    candidate_id = candidate_id or root_id
    path = f"root:{root_id}" if candidate_type == "role_episode_root" else f"root:{root_id}/{_KIND[candidate_type]}:{candidate_id}"
    return {
        "candidate_type": candidate_type,
        "candidate_id": candidate_id,
        "root_id": root_id,
        "candidate_path_id": path,
        "employer_lane": "acme",
        "decision": "selected",
        "ranking_score": rank,
        "authority_pass": True,
        "authority": {"authority_pass": True, "targeting_consulted": False, "reason_codes": []},
    }


_LEDGER = [
    _row("role_episode_root", "reb_acme_bullet"),
    _row("leaf_skill", "reb_acme_bullet", "skill_bullet"),
    _row("source_fact", "reb_acme_bullet", "fact_bullet"),
    _row("role_episode_root", _COSELL_ROOT, rank=6.0),
    _row("leaf_skill", _COSELL_ROOT, "skill_partner_cloud_vendor_joint_gtm"),
    _row("source_fact", _COSELL_ROOT, "fact_partner"),
]

_BULLET = {
    "candidate_id": "alloc-cand:1",
    "claim_unit_id": "acme_bullets:bul_acme_001",
    "section_id": "acme_bullets",
    "root_id": "reb_acme_bullet",
    "skill_id": "skill_bullet",
    "fact_id": "fact_bullet",
    "metric_outcome_id": "",
    "employer_lane": "acme",
    "graph_path_ids": ["root:reb_acme_bullet", "root:reb_acme_bullet/skill:skill_bullet", "root:reb_acme_bullet/fact:fact_bullet"],
    "edge_ids": ["edge:a", "edge:b"],
    "citation_refs": ["fact_bullet"],
}


def _derived_root(profile: str, *, reqs: list[str], fde: bool = False, commercial: bool = True) -> str:
    plan = {
        "section_id": "acme_narrative",
        "plan_digest": "sealed-plan",
        "target_role_profile": profile,
        "canonical_jd_requirement_ids": reqs,
        "mandate_route": {"fde_context": fde, "requires_commercial_pairing": commercial},
        "graph_candidate_decision_ledger": _LEDGER,
    }
    (row,) = select_disjoint_narrative_candidates(
        narrative_section="acme_narrative",
        bullet_section="acme_bullets",
        upstream_bullet_assignments=[_BULLET],
        all_assignments=[_BULLET],
        section_plans={"acme_narrative": plan},
    )
    return row["root_id"]


@pytest.mark.parametrize("reqs", [
    ["engineering_org_leadership", "regulated_ai_governance", "commercial_pnl_value"],  # run a894a5ae7cbc
    ["forward_deployed_execution", "regulated_ai_governance"],  # run d5c760b2a68d
])
def test_an_engineering_mandate_narrative_does_not_lead_with_partner_cosell(reqs: list[str]) -> None:
    """Commercial pairing does not license co-sell evidence for an engineering mandate."""
    assert _derived_root("svp_agentic_engineering", reqs=reqs) == "reb_acme_bullet"


def test_the_brief_wording_no_longer_changes_the_narrative_for_one_mandate() -> None:
    with_fde_wording = _derived_root("svp_agentic_engineering", reqs=["forward_deployed_execution"])
    without = _derived_root("svp_agentic_engineering", reqs=["engineering_org_leadership", "commercial_pnl_value"])
    assert with_fde_wording == without


@pytest.mark.parametrize(
    ("profile", "reqs", "fde", "commercial"),
    [
        ("ai_partnerships_gtm", [], False, False),  # a partnerships mandate
        ("svp_agentic_engineering", ["partner_cosell"], False, True),  # the JD asks for co-selling
        ("executive_agentic_transformation", [], False, True),  # a commercial executive mandate
    ],
)
def test_partner_cosell_evidence_stays_available_where_the_mandate_asks_for_it(
    profile: str, reqs: list[str], fde: bool, commercial: bool
) -> None:
    assert _derived_root(profile, reqs=reqs, fde=fde, commercial=commercial) == _COSELL_ROOT


@pytest.mark.parametrize(
    ("profile", "reqs", "fde", "commercial"),
    [
        ("executive_agentic_transformation", [], True, True),  # forward-deployed context
        ("executive_agentic_transformation", [], False, False),  # no commercial pairing
    ],
)
def test_partner_cosell_evidence_stays_off_where_it_was_off(
    profile: str, reqs: list[str], fde: bool, commercial: bool
) -> None:
    assert _derived_root(profile, reqs=reqs, fde=fde, commercial=commercial) == "reb_acme_bullet"


def test_one_cosell_policy_serves_the_selector_the_bullets_and_the_narrative() -> None:
    assert selector._COSELL_HEAVY_ROOT_IDS is routing.COSELL_HEAVY_ROOT_IDS
    assert selector._PARTNER_ONLY_REQUIREMENT_IDS is PARTNER_ONLY_REQUIREMENT_IDS
    assert slot_candidates.COSELL_HEAVY_ROOT_IDS is routing.COSELL_HEAVY_ROOT_IDS
    assert slot_candidates.COSELL_OFF_MANDATE_PROFILES is routing.COSELL_OFF_MANDATE_PROFILES
    assert "reb_ibm_offering_accelerator_management" in routing.COSELL_HEAVY_ROOT_IDS
    assert "svp_agentic_engineering" in routing.COSELL_OFF_MANDATE_PROFILES
