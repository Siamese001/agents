"""apps-test-model: LAW. A role section says who the role led, and each figure keeps one owner.

Run 8a744287d9b6: people leadership appeared once in the whole resume (the summary's "Led 100+
software engineers and data leaders"). The role section of that employer never said the role led
anyone, because the one role episode that states the team was allocated to the summary and the
narrative pool excluded every summary episode. No bullet under any employer showed leading people:
the one other episode that states a team's growth lost its bullet slot because the summary and the
headline had used up the three skills its pool kept.

Role scope (who a role led) is typed apart from achievement details. The narrative of the employer
says who the role led in its own words, with the team size it shares with the summary (since the
operator decision of 12/22/2026 the Unify team's; the 105 are told in the Slalom section only); and a JD
line that asks for leading people gets a role bullet where a verified episode shows it.

Run 89fb00004417: the Slalom writer was told the role led "105 software engineers" although the
fact says "105 software engineers and data leaders"; the count stopped at "and". The led group is
now the whole coordinated group the fact names.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.detail_ownership import decide_detail_ownership, row_role_scope
from apps_rg.runtime.c0.allocation.role_scope_coverage import cover_role_scope_requirements
from apps_rg.runtime.c0.c0_fact_anchor import select_disjoint_narrative_candidates
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    RESERVED_DETAIL_GATE_IDS,
    ROLE_SCOPE_GATE_ID,
    ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
    reserved_detail_gates,
    reserved_details_prompt_block,
)
from apps_rg.runtime.quality.resume_details import names_who_was_led, role_scope_statements, shared_word_runs

_LED_ROOT = "reb_led"
_TEAM = "105 software engineers and data leaders"
_LED_TEXT = "Led 105 software engineers and data leaders across 33 enterprise AI charters for a Fortune 200 utility."
_LED_OUTCOME = "Sustained 11 core workstreams with zero workstreams escalated as off track."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (_LED_TEXT, [("105 software engineers and data leaders", "software engineers and data leaders")]),
        (
            "Managed 12 engineers, analysts, and designers across three programs",
            [("12 engineers, analysts, and designers", "engineers, analysts, and designers")],
        ),
        ("Managed 12 engineers, analysts and designers", [("12 engineers, analysts and designers", "engineers, analysts and designers")]),
        # A conjunct that is not a group of people, or a list no "and" closes, ends the group.
        ("Led 30 engineers and shipped the platform", [("30 engineers", "engineers")]),
        ("Led 40 engineers, a platform group, and shipped the runtime", [("40 engineers", "engineers")]),
        ("Led 105 engineers and their data leaders", [("105 engineers", "engineers")]),
        ("Led 9 data scientists and 4 engineers", [("9 data scientists", "data scientists"), ("4 engineers", "engineers")]),
        (
            "Productized platform capabilities and scaled the engineering organization from 8 to 28",
            [("engineering organization from 8 to 28", "engineering organization")],
        ),
        ("grew the AI/ML engineering team from 8 to 28", [("engineering team from 8 to 28", "engineering team")]),
        ("team scaled 8 to 28", [("team from 8 to 28", "team")]),
        ("Cut the team's cycle from 6 to 3 weeks", []),
        ("The organization improved uptime from 95 to 99 percent", []),
        ("Coordinates 18 specialized reasoning roles across 8 telemetry surfaces", []),
        ("A 50-user executive portal over 3,500+ governed entities and 576 workstreams", []),
    ],
)
def test_role_scope_is_a_count_of_people_or_a_led_groups_growth(text: str, expected: list[tuple[str, str]]) -> None:
    assert role_scope_statements(text) == expected


def test_a_sentence_names_who_was_led_only_with_a_people_or_group_word() -> None:
    assert not names_who_was_led("Directed enterprise AI delivery across cloud partnerships and built the operating model.")
    assert names_who_was_led("Directed engineering and data teams delivering enterprise AI.")
    assert names_who_was_led("Steered roadmap direction and engineering organization growth.")


def test_shared_word_runs_reports_only_runs_longer_than_the_limit() -> None:
    reference = ["Led 105 software engineers and data leaders across 33 charters for a Fortune 200 utility"]
    assert shared_word_runs("Directed software engineers and data teams.", reference, longer_than=4) == []
    assert shared_word_runs("Directed software engineers and data leaders across programs.", reference, longer_than=4) == [
        "software engineers and data leaders across"
    ]
    # The team size the narrative is told to state as written is no reused wording; the words around it are.
    allowed = ["105 software engineers and data leaders"]
    assert shared_word_runs("Led 105 software engineers and data leaders in AI.", reference, longer_than=4, allowed=allowed) == []
    assert shared_word_runs(
        "Led 105 software engineers and data leaders across 33 charters for a Fortune unit.", reference, longer_than=4, allowed=allowed
    ) == ["across 33 charters for a fortune"]


def _plan(*, narrative_root: str = _LED_ROOT, with_summary: bool = True) -> dict[str, Any]:
    rows: list[dict[str, Any]] = [
        {
            "section_id": "acme_bullets",
            "root_id": "reb_build",
            "root_claim_text": "Built a governed agent runtime for underwriting.",
        },
        {
            "section_id": "acme_narrative",
            "root_id": narrative_root,
            "counts_toward_global_uniqueness": False,
            "root_claim_text": _LED_TEXT,
            "root_claim_outcome": _LED_OUTCOME,
        },
    ]
    if with_summary:
        rows.insert(0, {"section_id": "executive_summary", "root_id": _LED_ROOT, "root_claim_text": _LED_TEXT, "root_claim_outcome": _LED_OUTCOME})
    return {"assignments": rows}


def test_row_role_scope_reads_scope_prose_and_not_the_outcome() -> None:
    assert row_role_scope({"root_claim_scope": _LED_TEXT}) == [(_TEAM, "software engineers and data leaders")]
    assert row_role_scope({"root_claim_outcome": _LED_TEXT}) == []


def test_narrative_of_a_summary_allocated_leadership_fact_states_its_team_size_and_nothing_else_the_summary_owns() -> None:
    decided = decide_detail_ownership(_plan())
    narrative = decided["acme_narrative"]
    assert narrative["role_scope"]["led"] == [_TEAM]
    assert narrative["role_scope"]["statements"][0]["allocated_to_summary"] is True
    assert narrative["role_scope"]["statements"][0]["shared_with_summary"] is True
    assert narrative["role_scope"]["summary_fact_sentences"]
    shared = {row["label"] for row in narrative["shared_role_scale"]}
    assert shared == {_TEAM}
    reserved = {row["label"] for row in narrative["reserved_details"]}
    # The fact's charter count is the summary's, like its outcome details.
    assert {"33 enterprise AI charters", "11 core workstreams", "zero workstreams escalated", "Fortune"} <= reserved
    assert not shared & reserved
    # The lent row is not evidence against the summary: the summary keeps every detail it had.
    baseline = decide_detail_ownership({"assignments": [r for r in _plan()["assignments"] if r["section_id"] != "acme_narrative"]})
    assert decided["executive_summary"]["reserved_details"] == baseline["executive_summary"]["reserved_details"]
    assert "role_scope" not in decided["acme_bullets"] and "role_scope" not in decided["executive_summary"]


def test_a_teams_growth_the_summary_fact_states_is_shared_with_its_own_narrative() -> None:
    """"from 8 to 28" is no counted detail: the share row carries the statement itself."""
    grew = "Productized the platform and scaled the engineering organization from 8 to 28."
    plan = {
        "assignments": [
            {"section_id": "executive_summary", "root_id": "reb_grew", "root_claim_text": grew},
            {"section_id": "acme_bullets", "root_id": "reb_build", "root_claim_text": "Built a runtime."},
            {"section_id": "acme_narrative", "root_id": "reb_grew", "counts_toward_global_uniqueness": False, "root_claim_text": grew},
        ]
    }
    decided = decide_detail_ownership(plan)
    section = {"detail_ownership": decided["acme_narrative"]}
    assert section["detail_ownership"]["role_scope"]["led"] == ["engineering organization from 8 to 28"]
    assert [row["label"] for row in decided["executive_summary"]["shared_role_scale"]] == ["engineering organization from 8 to 28"]
    row, = [r for r in reserved_detail_gates("Grew the engineering team from 8 to 28 while shipping the platform.", section) if r["gate_id"] == ROLE_SCOPE_GATE_ID]
    assert row["pass"] is True
    assert row["observed_value"]["shared_scale_figures_stated"] == ["engineering team from 8 to 28"]
    row, = [r for r in reserved_detail_gates("Led the engineering organization through its growth.", section) if r["gate_id"] == ROLE_SCOPE_GATE_ID]
    assert row["pass"] is True and row["observed_value"]["shared_scale_figures_stated"] == []


def test_narrative_that_alone_holds_the_leadership_fact_may_state_the_figure() -> None:
    narrative = decide_detail_ownership(_plan(with_summary=False))["acme_narrative"]
    assert narrative["role_scope"]["led"] == [_TEAM]
    assert narrative["role_scope"]["summary_fact_sentences"] == []
    assert narrative["reserved_details"] == []


def test_prompt_and_gate_share_the_role_scope_rule() -> None:
    plan = {"detail_ownership": decide_detail_ownership(_plan())["acme_narrative"]}
    block = reserved_details_prompt_block(plan)
    assert "<ROLE_SCOPE>" in block and "software engineers" in block and "<DETAILS_OWNED_BY_EXECUTIVE_SUMMARY>" in block

    builder = "Directed enterprise AI delivery across cloud partnerships and built the delivery operating model."
    rows = reserved_detail_gates(builder, plan)
    assert [row["gate_id"] for row in rows] == [ROLE_SECTION_RESERVED_DETAIL_GATE_ID, ROLE_SCOPE_GATE_ID]
    assert rows[0]["pass"] is True and rows[1]["pass"] is False
    assert "does not say who the role led" in rows[1]["failure_reason"]

    leader = "Directed engineering and data teams for a regulated utility while building the delivery operating model."
    assert [row["pass"] for row in reserved_detail_gates(leader, plan)] == [True, True]

    # The shared team size is allowed as written; the summary fact's other wording and details are not.
    scaled = f"Directed {_TEAM} delivering enterprise AI programs in a regulated utility."
    assert [row["pass"] for row in reserved_detail_gates(scaled, plan)] == [True, True]
    charters = f"Directed {_TEAM} delivering 33 enterprise AI charters in a regulated utility."
    rows = reserved_detail_gates(charters, plan)
    assert rows[0]["pass"] is False and "33 enterprise AI charters" in rows[0]["failure_reason"]
    assert rows[1]["pass"] is True
    echo = "Led 105 software engineers and data leaders across 33 enterprise AI charters for a Fortune 200 utility."
    rows = reserved_detail_gates(echo, plan)
    assert rows[0]["pass"] is False
    assert rows[1]["pass"] is False and "reuses the wording" in rows[1]["failure_reason"]
    assert "105 software engineers and data leaders" not in str(rows[1]["observed_value"]["reused_word_runs"])
    owned = "Directed 105 software engineers for a Fortune 200 utility with zero workstreams escalated as off track."
    rows = reserved_detail_gates(owned, plan)
    assert rows[0]["pass"] is False and "zero workstreams escalated" in rows[0]["failure_reason"]
    assert ROLE_SCOPE_GATE_ID in RESERVED_DETAIL_GATE_IDS


def test_sections_without_role_scope_get_no_role_scope_gate_or_block() -> None:
    plan = {"detail_ownership": decide_detail_ownership(_plan())["acme_bullets"]}
    assert "<ROLE_SCOPE>" not in reserved_details_prompt_block(plan)
    assert ROLE_SCOPE_GATE_ID not in [row["gate_id"] for row in reserved_detail_gates("Built a runtime.", plan)]
    assert reserved_detail_gates("Built a runtime.", {}) == []


def _ledger(root_id: str, *, text: str, score: float) -> list[dict[str, Any]]:
    return [
        {"candidate_type": "role_episode_root", "root_id": root_id, "candidate_id": root_id, "authority_pass": True, "ranking_score": score, "employer_lane": "acme", "claim_text": text},
        {"candidate_type": "source_fact", "root_id": root_id, "candidate_id": f"fact_{root_id}", "authority_pass": True},
        {"candidate_type": "leaf_skill", "root_id": root_id, "candidate_id": f"skill_{root_id}", "skill_label": "label", "authority_pass": True},
    ]


def test_narrative_pool_admits_the_summary_allocated_episode_that_states_who_the_role_led() -> None:
    bullets = [
        {"section_id": "acme_bullets", "candidate_id": "c1", "claim_unit_id": "acme_bullets:01", "root_id": "reb_build", "employer_lane": "acme"},
        {"section_id": "acme_bullets", "candidate_id": "c2", "claim_unit_id": "acme_bullets:02", "root_id": "reb_build_2", "employer_lane": "acme"},
    ]
    summary = [
        {"section_id": "executive_summary", "candidate_id": "s1", "root_id": _LED_ROOT},
        {"section_id": "executive_summary", "candidate_id": "s2", "root_id": "reb_summary_only"},
    ]
    plans = {
        "acme_narrative": {
            "graph_candidate_decision_ledger": [
                *_ledger("reb_other", text="Built an evaluation harness.", score=9.0),
                *_ledger(_LED_ROOT, text=_LED_TEXT, score=1.0),
                *_ledger("reb_summary_only", text="Built a knowledge graph.", score=8.0),
            ]
        }
    }
    rows = select_disjoint_narrative_candidates(
        narrative_section="acme_narrative",
        bullet_section="acme_bullets",
        upstream_bullet_assignments=bullets,
        all_assignments=[*summary, *bullets],
        section_plans=plans,
    )
    assert [row["root_id"] for row in rows] == [_LED_ROOT, "reb_other"]
    assert all(row["counts_toward_global_uniqueness"] is False for row in rows)


def _coverage_inputs() -> dict[str, Any]:
    def row(slot: str, root: str, skill: str, score: float, *, scope: str = "", metric: str = "") -> dict[str, Any]:
        return {"slot_id": slot, "root_id": root, "skill_id": skill, "target_alignment_score": score, "root_claim_scope": scope, "metric_text": metric}

    slots = ["acme_bullets:01", "acme_bullets:02"]
    grew = "Scaled the engineering organization from 8 to 28."
    candidates = {
        slot: [row(slot, "reb_a", "skill_a", 5.0), row(slot, "reb_b", "skill_b", 2.0), row(slot, "reb_grew", "skill_other", 1.0, scope=grew)]
        for slot in slots
    }
    unranked = {slot: [*candidates[slot], row(slot, "reb_grew", "skill_lead", 1.0, scope=grew)] for slot in slots}
    return {
        "plan": {
            "assignments": [
                {"section_id": "executive_summary", "claim_unit_id": "executive_summary:claim:01", "root_id": "reb_s"},
                {"section_id": "acme_bullets", "claim_unit_id": "acme_bullets:01", "root_id": "reb_a", "target_alignment_score": 5.0},
                {"section_id": "acme_bullets", "claim_unit_id": "acme_bullets:02", "root_id": "reb_b", "target_alignment_score": 2.0},
            ]
        },
        "candidate_sets": candidates,
        "unranked_candidate_sets": unranked,
        "slot_specs": [{"slot_id": slot, "section_id": "acme_bullets"} for slot in slots],
        "section_plans": {
            "acme_bullets": {
                "graph_candidate_decision_ledger": [
                    {"candidate_type": "leaf_skill", "root_id": "reb_grew", "candidate_id": "skill_lead", "authority_pass": True},
                    {"candidate_type": "leaf_skill", "root_id": "reb_a", "candidate_id": "skill_a", "authority_pass": True},
                ]
            }
        },
        "coverage_receipt": {
            "status": "active",
            "requirement_lines": [
                {"requirement_id": "jdreq:lead", "matchable": True, "covering_skills": [{"skill_id": "skill_lead"}]},
                {"requirement_id": "jdreq:none", "matchable": False, "covering_skills": []},
            ],
        },
    }


def test_a_requirement_line_for_leading_people_puts_the_episode_in_the_weakest_bullet_slot() -> None:
    inputs = _coverage_inputs()
    calls: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []

    def solve(specs: Any, pools: Any) -> dict[str, Any]:
        calls.append(([dict(s) for s in specs], dict(pools)))
        return {"assignments": [], "solved": True}

    plan, receipt = cover_role_scope_requirements(solve=solve, **inputs)
    assert plan == {"assignments": [], "solved": True}
    (specs, pools), = calls
    assert [s.get("required_root_id") for s in specs] == [None, "reb_grew"]
    assert [(r["root_id"], r["skill_id"]) for r in pools["acme_bullets:02"]] == [("reb_grew", "skill_lead")]
    entry, = receipt["sections"]
    assert entry["decision"] == "slot_required_to_take_the_episode"
    assert (entry["slot_id"], entry["displaced_root_id"], entry["covered_requirement_ids"]) == ("acme_bullets:02", "reb_b", ["jdreq:lead"])


def test_the_next_slot_is_tried_and_the_plan_is_kept_when_no_slot_can_take_the_episode() -> None:
    inputs = _coverage_inputs()
    tried: list[str] = []

    def solve(specs: Any, pools: Any) -> dict[str, Any]:
        tried.append(next(s["slot_id"] for s in specs if s.get("required_root_id")))
        raise ResumeGraphAllocationError("infeasible", receipt={})

    plan, receipt = cover_role_scope_requirements(solve=solve, **inputs)
    assert plan is inputs["plan"]
    assert tried == ["acme_bullets:02", "acme_bullets:01"]
    assert receipt["sections"][0]["decision"] == "no_slot_can_take_the_episode"


@pytest.mark.parametrize("case", ["no_line", "already_in_bullets", "in_summary", "skill_not_verified"])
def test_the_allocation_is_not_solved_again_when_the_rule_does_not_apply(case: str) -> None:
    inputs = _coverage_inputs()
    if case == "no_line":
        inputs["coverage_receipt"] = {"status": "unavailable", "requirement_lines": inputs["coverage_receipt"]["requirement_lines"]}
    elif case == "already_in_bullets":
        inputs["plan"]["assignments"][2].update({"root_id": "reb_grew", "root_claim_scope": "Scaled the engineering organization from 8 to 28."})
    elif case == "in_summary":
        inputs["plan"]["assignments"][0]["root_id"] = "reb_grew"
    else:
        inputs["section_plans"]["acme_bullets"]["graph_candidate_decision_ledger"][0]["authority_pass"] = False

    def solve(specs: Any, pools: Any) -> dict[str, Any]:
        raise AssertionError("the allocation must not be solved again")

    plan, receipt = cover_role_scope_requirements(solve=solve, **inputs)
    assert plan is inputs["plan"]
    assert not [e for e in receipt["sections"] if e["decision"] == "slot_required_to_take_the_episode"]
