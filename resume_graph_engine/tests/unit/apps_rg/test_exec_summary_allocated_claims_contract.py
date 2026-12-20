"""The summary's writer prompt and judge packet follow the claims the C0.3 allocation really gave it.

Claim 4 of the executive summary is optional (filled only when it covers a JD requirement gap), so a
summary can carry three claims. Neither the writer nor the judge may then assume four claims or a
three-era span the allocation never provided.
"""
from __future__ import annotations

import json

from apps_rg.fact_inventory.skills_graph.topology_hierarchy import build_employment_hierarchy_edges
from apps_rg.runtime.judges.executive_summary_judge_packet import (
    build_executive_summary_judge_packet,
    render_judge_prompt_from_packet,
)
from apps_rg.runtime.sections.executive_summary_allocated_claims import (
    EMPLOYER_LANE_CAREER_TRACK,
    credential_claim,
    summary_spans_three_eras,
)
from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import build_v2_prompt_messages
from apps_rg.runtime.sections.ey_graph_role_episode_registry import EY_EMPLOYER_NODE_ID

_JD = "Chief AI Officer for a regulated insurer. Own enterprise AI strategy, model risk, and actuarial pricing."


def _row(cuid: str, lane: str, root: str, claim_text: str = "") -> dict:
    return {
        "section_id": "executive_summary",
        "claim_unit_id": f"executive_summary:claim:{cuid}",
        "employer_lane": lane,
        "root_id": root,
        "fact_id": root,
        "root_claim_text": claim_text,
        "counts_toward_global_uniqueness": True,
    }


def _three_claim_plan() -> dict:
    return {
        "allocation_assignments": [
            _row("01", "unify", "reb_unify_a", "Scaled a governed AI platform."),
            _row("02", "slalom", "reb_slalom_b", "Led a 105-person engineering practice."),
            _row("03", "ibm", "reb_ibm_c", "Grew NLP revenue."),
        ]
    }


def _four_claim_plan() -> dict:
    plan = _three_claim_plan()
    plan["allocation_assignments"].append(
        _row("04", "early_career", "reb_early_d", "Priced annuity reserves as a Fellow of the Society of Actuaries.")
    )
    return plan


def _packet(plan: dict | None) -> dict:
    text = "One. Two. Three. Four."
    return build_executive_summary_judge_packet(
        resume_display_text=text,
        claim_ledger=[{"claim_text": "One.", "source_fact_ids": ["reb_unify_a"]}],
        allowed_fact_packet=[{"fact_id": "reb_unify_a", "claim_text": "x"}],
        allowed_fact_ids={"reb_unify_a"},
        target_title="Chief AI Officer",
        jd_text=_JD,
        parsed_output={"resume_display_text": text},
        selected_fact_plan=plan,
    )


def _lane(employment_node_id: str) -> str:
    return employment_node_id.removeprefix("employment_exp_").removesuffix("_001")


def test_lane_eras_match_the_graph_employment_track_edges() -> None:
    graph_map = {
        _lane(edge["source_node_id"]): edge["target_node_id"]
        for edge in build_employment_hierarchy_edges()
        if edge.get("edge_type") == "employment_in_career_track"
    }
    # The ey lane's role episodes sit under the base resume's one combined Ernst & Young / Early
    # Career Roles entry (operator ruling 12/20/2026), so the lane takes that entry's era.
    graph_map["ey"] = graph_map[_lane(EY_EMPLOYER_NODE_ID)]
    assert graph_map == EMPLOYER_LANE_CAREER_TRACK


def test_judge_packet_three_era_flag_follows_the_allocated_claims() -> None:
    three = _packet(_three_claim_plan())["candidate_mandate_differentiators"]
    assert three["required_three_era_coverage"] is False
    assert len(three["allocated_claim_career_tracks"]) == 2

    four = _packet(_four_claim_plan())["candidate_mandate_differentiators"]
    assert four["required_three_era_coverage"] is True
    assert summary_spans_three_eras(_four_claim_plan()) is True

    assert _packet(None)["candidate_mandate_differentiators"]["required_three_era_coverage"] is False
    rendered = render_judge_prompt_from_packet(_packet(_three_claim_plan()))
    assert '"required_three_era_coverage": false' in rendered


def _user_prompt(plan: dict, credential_ids: tuple[str, ...]) -> str:
    return build_v2_prompt_messages(
        target_company="Insurer",
        target_title="Chief AI Officer",
        jd_text=_JD,
        briefing_text="",
        allowed_fact_ids_ordered=[r["fact_id"] for r in plan["allocation_assignments"]],
        compact_verified_facts=[],
        credential_elevation_ids=credential_ids,
        selected_fact_plan=plan,
    )[1]["content"]


def test_prompt_states_the_real_claim_count_never_claim_01_to_04() -> None:
    three = _user_prompt(_three_claim_plan(), ())
    assert "exactly 3 allocated claims" in three
    assert "claim:01..04" not in three
    assert "executive_summary:claim:04" not in three
    four = _user_prompt(_four_claim_plan(), ())
    assert "exactly 4 allocated claims" in four


def test_prompt_ties_the_credential_sentence_to_the_claim_that_carries_it() -> None:
    plan = _four_claim_plan()
    user = _user_prompt(plan, ("cert_fsa_001", "cert_aws_sa_pro_001"))
    expected = {
        "claim_unit_id": "executive_summary:claim:04",
        "fact_id": "reb_early_d",
        "credential_ids": ["cert_fsa_001"],
    }
    assert credential_claim(plan, ("cert_fsa_001",)) == expected
    assert json.dumps(expected, ensure_ascii=False) in user
    assert "CREDENTIAL_CLAIM" in user

    no_carrier = _user_prompt(_three_claim_plan(), ("cert_fsa_001",))
    assert "CREDENTIAL_CLAIM (" in no_carrier
    assert "\n  null\n" in no_carrier or "\nnull\n" in no_carrier
    assert credential_claim(_three_claim_plan(), ("cert_fsa_001",)) is None
    assert credential_claim(plan, ()) is None
