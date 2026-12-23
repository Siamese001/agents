"""The role needs each judged section is graded against are fixed, sealed and shared by writer and judges."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.contracts_and_validation import ResumeGraphAllocationError
from apps_rg.runtime.c0.allocation.section_role_needs import (
    CLOSEST_TIER,
    OWN_WORK_TIER,
    SECTION_ROLE_NEEDS_KEY,
    add_narrative_role_needs,
    build_section_role_needs,
    judged_need_sections,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import NARRATIVE_WORK_BINDING_GATE_ID
from apps_rg.runtime.judges.executive_summary_judge_packet import build_executive_summary_judge_packet
from apps_rg.runtime.judges.executive_summary_judge_packet import render_judge_prompt_from_packet as render_summary
from apps_rg.runtime.judges.grade_only_judge_packet import build_grade_only_judge_packet, render_judge_prompt_from_packet
from apps_rg.runtime.judges.section_role_needs_block import (
    SectionRoleNeedsMissing,
    omission_check_id,
    render_judge_role_needs_block,
    render_writer_role_needs_block,
    require_section_role_needs,
    writer_role_needs_text,
)
from apps_rg.runtime.quality.result_binding import result_binding_gate_row, summary_result_binding_gate_row
from apps_rg.runtime.validators.competencies_x2 import competency_unit_gate_failures
from apps_rg.runtime.validators.narrative_mandate_scope_x2 import narrative_team_mandate_scope_gates

JD = """Responsibilities
- Reduce warehouse inventory shrinkage across regional depots.
- Negotiate freight carrier contracts and customs clearance.
- Lead forecasting for seasonal demand.
- Play competitive chess.
"""


def _row(section: str, root: str, text: str) -> dict[str, Any]:
    return {
        "section_id": section,
        "root_id": root,
        "claim_unit_id": f"{section}:{root}",
        "root_claim_text": text,
        "root_claim_action": text,
        "root_claim_scope": "",
        "root_claim_outcome": "",
    }


SHRINK = ("r_shrink", "Cut warehouse inventory shrinkage with cycle counts at nine depots.")
FREIGHT = ("r_freight", "Negotiated freight carrier contracts and customs clearance for two ports.")
DEMAND = ("r_demand", "Rebuilt seasonal demand forecasting for grocery lines.")


def _assignments() -> list[dict[str, Any]]:
    return [
        _row("headline", *SHRINK),
        _row("headline", *FREIGHT),
        _row("slalom_bullets", *FREIGHT),
        _row("slalom_bullets", *DEMAND),
        _row("ey_bullets", *DEMAND),
    ]


def _build(rows: list[dict[str, Any]] | None = None, jd: str = JD, **kw: Any) -> dict[str, Any]:
    return build_section_role_needs(rows or _assignments(), jd_text=jd, **kw)


def test_lists_follow_the_postings_order_and_name_only_allocated_statements() -> None:
    record = _build()
    headline = record["sections"]["headline"]
    assert [n["root_id"] for n in headline] == ["r_shrink", "r_freight"]
    assert [n["root_id"] for n in record["sections"]["slalom_bullets"]] == ["r_freight", "r_demand"]
    assert "ey_bullets" not in record["sections"]  # no judge grades it
    jd_lines = {line[2:].strip() for line in JD.splitlines() if line.startswith("- ")}
    assert all(n["ask"] in jd_lines for needs in record["sections"].values() for n in needs)
    assert [a["ask"] for a in record["posting_asks_no_section_evidence_answers"]] == ["Play competitive chess."]


def test_the_same_inputs_give_the_same_digest_and_a_changed_need_does_not() -> None:
    record = _build()
    from_saved_plan = _build(json.loads(json.dumps(_assignments(), sort_keys=True)))  # as a plan replay reads them
    assert from_saved_plan == record
    changed = _build(jd=JD.replace("customs", "border"))
    assert changed["section_role_needs_digest"] != record["section_role_needs_digest"]


def test_a_backed_need_left_off_a_section_is_recorded_with_its_reason() -> None:
    crowd = [
        ("r_a", "Ran cold storage audits for vaccines."),
        ("r_b", "Designed pallet robotics cells."),
        *(SHRINK, FREIGHT),
    ]
    jd = "Responsibilities\n- Cold storage audits.\n- Pallet robotics cells.\n- Warehouse inventory shrinkage.\n- Freight carrier contracts.\n"
    record = _build([_row("headline", *c) for c in crowd] + [_row("slalom_bullets", *FREIGHT)], jd=jd)
    assert len(record["sections"]["headline"]) == 3
    left = [(o["section_id"], o["ask"], o["reason"]) for o in record["needs_left_off_a_section"]]
    assert left == [("headline", "Freight carrier contracts.", "section_list_is_full")]


def test_a_backed_posting_need_on_no_list_fails_the_plan() -> None:
    crowd = [("r_a", "Ran cold storage audits for vaccines."), ("r_b", "Designed pallet robotics cells."), SHRINK, FREIGHT]
    jd = "Responsibilities\n- Cold storage audits.\n- Pallet robotics cells.\n- Warehouse inventory shrinkage.\n- Freight carrier contracts.\n"
    with pytest.raises(ResumeGraphAllocationError) as err:
        _build([_row("headline", *c) for c in crowd], jd=jd)
    assert err.value.receipt["unsatisfied_constraints"] == ["section_role_needs_posting_coverage"]


def test_a_judged_section_with_no_need_fails_the_plan() -> None:
    with pytest.raises(ResumeGraphAllocationError) as err:
        _build([_row("headline", "r_x", "Wrote limericks."), _row("slalom_bullets", *SHRINK)])
    assert err.value.receipt["empty_sections"] == ["headline"]


def test_an_employers_bullets_that_share_no_word_with_the_posting_list_its_own_work() -> None:
    """A short posting about other work stopped the whole run at one early employer's bullets (12/22/2026)."""
    record = _build([_row("headline", *SHRINK), _row("slalom_bullets", "r_x", "Wrote limericks.")])
    (need,) = record["sections"]["slalom_bullets"]
    assert (need["match_tier"], need["root_id"], need["statement"]) == (OWN_WORK_TIER, "r_x", "Wrote limericks.")
    judge = render_judge_role_needs_block("slalom_bullets", [need])
    assert "The section shows it by stating" in judge and "is off-role, and is a NO" in judge
    assert "Answer NO on mandate_relevant_selection when any listed need is absent" in judge


def _skill(root: str, text: str, terms: str) -> dict[str, Any]:
    return {**_row("competencies", root, text), "claim_unit_id": f"competencies:{terms}", "skill_text": terms}


BAKERY = ("r_bread", "Opened neighborhood bakeries and wrote sourdough starter guides.")


def test_a_skills_list_that_answers_no_ask_lists_its_own_work_and_the_terms_that_show_it() -> None:
    """A one-line healthcare posting stopped the whole run at the skills block (12/22/2026)."""
    rows = [_skill(*BAKERY, "Sourdough starter guides | baking"), _skill("r_verse", "Wrote limericks.", "Choral conducting")]
    record = _build([_row("headline", *SHRINK), *rows])
    (need,) = record["sections"]["competencies"]
    assert record["match_tier_by_section"]["competencies"] == need["match_tier"] == OWN_WORK_TIER
    assert (need["root_id"], need["shown_by_terms"]) == ("r_bread", ["Sourdough starter guides"])
    judge = render_judge_role_needs_block("competencies", [need])
    assert "1. The candidate's own verified work: Opened neighborhood bakeries" in judge
    assert "Allocated terms that can show it: Sourdough starter guides" in judge
    assert "having done the posting's work is off-role, and is a NO" in judge
    assert "Answer NO on target_role_relevance when any listed need is absent" in judge
    assert "This role's" not in judge + render_writer_role_needs_block("competencies", [need])
    assert "do not borrow the posting's words" in render_writer_role_needs_block("competencies", [need])


def test_a_skills_list_with_a_matching_term_never_falls_back_to_its_own_work() -> None:
    rows = [_skill(*BAKERY, "Sourdough starter guides"), _skill(*FREIGHT, "Freight carrier contracts")]
    (need,) = _build([_row("headline", *SHRINK), *rows])["sections"]["competencies"]
    assert (need["root_id"], need["match_tier"]) == ("r_freight", "clause")


@pytest.mark.parametrize("terms", ["Choral conducting", "FSA Fellowship | Fellow of the Society of Actuaries"])
def test_skills_whose_terms_name_no_allocated_work_still_fail_the_plan(terms: str) -> None:
    """Neither a term unrelated to its work nor a credential, which the skills check refuses, can show a need."""
    work = "Holds an FSA fellowship and wrote limericks."
    with pytest.raises(ResumeGraphAllocationError) as err:
        _build([_row("headline", *SHRINK), _skill("r_verse", work, terms)])
    assert err.value.receipt["empty_sections"] == ["competencies"]


@pytest.mark.parametrize(("term", "grounded"), [("Freight carrier contracts", False), ("Sourdough starter guides", True)])
def test_a_term_claiming_the_postings_work_is_refused_without_a_judge(term: str, grounded: bool) -> None:
    """The own-work need opens no way to claim the ask: each term must be worded from the evidence it cites."""
    unit = {"term": term, "source_fact_ids": ["r_bread"], "source_fact_id": "r_bread", "allocation_claim_unit_id": "competencies:skill:01"}
    failures = competency_unit_gate_failures(
        [{"category": "Operations", "terms": [unit]}], proof_pool_metadata={}, jd_text=JD, evidence_text_by_id={"r_bread": BAKERY[1]}
    )
    refused = {row["gate_id"] for rows in failures.values() for row in rows}
    assert ("x2_competency_term_grounded_in_cited_evidence" in refused) is not grounded


def test_a_section_no_clause_matches_gets_the_closest_ask_and_says_so() -> None:
    record = _build([_row("headline", *SHRINK), _row("slalom_bullets", "r_y", "Opened regional bakeries.")])
    (need,) = record["sections"]["slalom_bullets"]
    assert need["match_tier"] == CLOSEST_TIER
    block = render_judge_role_needs_block("slalom_bullets", [need])
    assert "Closest part of the ask: Reduce warehouse inventory shrinkage across regional depots" in block


def test_brief_facts_follow_the_posting_and_need_real_overlap() -> None:
    facts = [
        {"fact_id": "1", "text": "Depots reuse pallet robotics cells for chilled vaccines.", "url": "https://example.test"},
        {"fact_id": "2", "text": "The company opened an office last year.", "url": "https://example.test"},
    ]
    rows = _assignments() + [_row("headline", "r_b", "Designed pallet robotics cells for chilled vaccines.")]
    headline = _build(rows, brief_source_facts=facts)["sections"]["headline"]
    assert [n["source"] for n in headline] == ["job_posting", "job_posting", "research_brief_source_fact"]


def test_an_ask_is_answered_by_delivered_work_never_by_the_setting() -> None:
    row = {**_row("slalom_bullets", "r_led", "Rebuilt seasonal demand forecasting."), "root_claim_scope": "Freight carrier contracts and customs clearance."}
    needs = _build([_row("headline", *FREIGHT), row])["sections"]["slalom_bullets"]
    assert [n["answered_part"] for n in needs] == [["Lead forecasting for seasonal demand"]]


def test_a_brief_fact_answered_by_listed_work_is_shown_beside_it() -> None:
    facts = [{"fact_id": "1", "text": "Nine depots run cycle counts nightly.", "url": "https://example.test"}]
    need = _build(brief_source_facts=facts)["sections"]["headline"][0]
    assert [(o["source"], o["ask"]) for o in need["also_answers"]] == [("research_brief_source_fact", facts[0]["text"])]


def test_only_sections_with_a_judged_omission_check_get_a_list() -> None:
    assert judged_need_sections(["headline", "executive_summary", "competencies", "ibm_bullets", "ey_bullets", "ibm_narrative"]) == (
        "competencies",
        "executive_summary",
        "headline",
        "ibm_bullets",
        "ibm_narrative",
    )


def test_writer_and_judge_blocks_print_the_same_needs() -> None:
    needs = _build()["sections"]["headline"]
    judge, writer = render_judge_role_needs_block("headline", needs), render_writer_role_needs_block("headline", needs)
    tail = judge[judge.index("1. Ask") :]
    assert tail and writer.endswith(tail)
    assert omission_check_id("headline") in judge and "OMISSION: need <number>" in judge


def _summary_packet(needs: list[dict[str, Any]]) -> dict[str, Any]:
    fact = {"fact_id": "r_shrink", "claim_text": SHRINK[1]}
    return build_executive_summary_judge_packet(
        resume_display_text=SHRINK[1],
        claim_ledger=[{"claim_text": SHRINK[1], "source_fact_ids": ["r_shrink"]}],
        allowed_fact_packet=[fact],
        allowed_fact_ids=["r_shrink"],
        targeting_context={"jd_text": JD, "target_title": "Head", SECTION_ROLE_NEEDS_KEY: needs},
        selected_fact_plan={"facts": [fact]},
    )


def test_both_judge_packets_carry_the_list_outside_the_targeting_text() -> None:
    needs = _build()["sections"]["headline"]
    packet = _summary_packet(needs)
    assert packet[SECTION_ROLE_NEEDS_KEY] == needs and SECTION_ROLE_NEEDS_KEY not in packet["targeting_context"]
    assert render_judge_role_needs_block("executive_summary", needs) in render_summary(packet)
    grade = build_grade_only_judge_packet(
        section_id="headline",
        candidate_output={"headline_line": "x"},
        claim_ledger=[],
        allowed_fact_packet={"facts": [], "allowed_fact_ids": []},
        targeting_context={"jd_text": JD, SECTION_ROLE_NEEDS_KEY: needs},
        deterministic_gate_summary={},
        section_rubric="rubric",
        rubric_ref="ref",
    )
    assert render_judge_role_needs_block("headline", needs) in render_judge_prompt_from_packet(grade)


def test_a_judged_section_without_a_list_is_refused_and_others_are_not() -> None:
    with pytest.raises(SectionRoleNeedsMissing):
        require_section_role_needs("headline", [])
    with pytest.raises(SectionRoleNeedsMissing):
        require_section_role_needs("ibm_narrative", [])
    require_section_role_needs("projects", [])


# --- role narratives: their own work only, and never an unchecked list ---


def _narrative_row(root: str, text: str, number: int = 1, **extra: Any) -> dict[str, Any]:
    row = {**_row("insurtech_narrative", root, text), "claim_unit_id": f"insurtech_narrative:derived:{number:02d}"}
    return {**row, **extra}


def _with_narratives(*rows: dict[str, Any], jd: str = JD) -> dict[str, Any]:
    everything = [*_assignments(), *rows]
    return add_narrative_role_needs(_build(jd=jd), everything, jd_text=jd)


def test_a_narrative_lists_only_what_its_own_rows_state() -> None:
    record = _with_narratives(_narrative_row(*FREIGHT))
    (need,) = record["sections"]["insurtech_narrative"]
    assert need["root_id"] == "r_freight" and need["match_tier"] == "clause"
    # Demand and shrinkage are asked for and other sections hold them; this role's rows do not.
    assert "shrinkage" not in render_judge_role_needs_block("insurtech_narrative", [need])


def test_a_narrative_never_changes_another_list_and_is_resealed() -> None:
    before, after = _build(), _with_narratives(_narrative_row(*FREIGHT))
    assert {k: v for k, v in after["sections"].items() if k != "insurtech_narrative"} == before["sections"]
    assert after["section_role_needs_digest"] != before["section_role_needs_digest"]
    again = add_narrative_role_needs(after, [*_assignments(), _narrative_row(*FREIGHT)], jd_text=JD)
    assert again == after


def test_a_narrative_puts_whom_the_role_led_first_and_stops_at_two() -> None:
    jd = "Responsibilities\n- Warehouse inventory shrinkage.\n- Freight carrier contracts.\n- Lead the depot team.\n"
    led = _narrative_row("r_led", "Led 40 engineers across nine depots.", 3, root_claim_scope="40 engineers across nine depots.")
    needs = _with_narratives(_narrative_row(*SHRINK), _narrative_row(*FREIGHT, 2), led, jd=jd)
    assert [n["root_id"] for n in needs["sections"]["insurtech_narrative"]] == ["r_led", "r_shrink"]
    left = [o for o in needs["needs_left_off_a_section"] if o["section_id"] == "insurtech_narrative"]
    assert [(o["ask"], o["reason"]) for o in left] == [("Freight carrier contracts.", "section_list_is_full")]


def test_a_role_that_answers_no_ask_must_still_say_what_it_was() -> None:
    record = _with_narratives(_narrative_row("r_bread", "Opened regional bakeries."), _narrative_row("r_verse", "Wrote limericks.", 2))
    (need,) = record["sections"]["insurtech_narrative"]
    assert (need["match_tier"], need["root_id"]) == (OWN_WORK_TIER, "r_bread")  # "regional" is the posting's word
    judge = render_judge_role_needs_block("insurtech_narrative", [need])
    assert "This role's own verified work: Opened regional bakeries." in judge
    assert "is off-role, and is a NO" in judge and "Closest part of the ask" not in judge
    assert "Answer NO on remit_and_mandate_framing when any listed need is absent" in judge
    assert "do not borrow the posting's words" in render_writer_role_needs_block("insurtech_narrative", [need])


def test_a_judged_narrative_with_no_allocated_work_fails_the_plan() -> None:
    with pytest.raises(ResumeGraphAllocationError) as err:
        _with_narratives(_narrative_row("r_none", ""))
    assert err.value.receipt["empty_sections"] == ["insurtech_narrative"]


def test_writing_guidance_in_an_outcome_field_states_no_work() -> None:
    row = _narrative_row("r_bread", "Opened bakeries.", root_claim_outcome="Frame as freight carrier contracts and customs clearance.")
    (need,) = _with_narratives(row)["sections"]["insurtech_narrative"]
    assert need["match_tier"] == OWN_WORK_TIER


def test_the_narrative_check_keeps_its_rule_against_bullet_wins() -> None:
    need = _with_narratives(_narrative_row(*FREIGHT))["sections"]["insurtech_narrative"]
    assert "retells a companion bullet's result, figure" in render_judge_role_needs_block("insurtech_narrative", need)
    assert "companion bullet" not in render_judge_role_needs_block("headline", _build()["sections"]["headline"])


@pytest.mark.parametrize("section_id", ["unify_narrative", "ibm_narrative"])
def test_the_writers_text_for_a_prompt_without_an_evidence_block(section_id: str) -> None:
    need = _with_narratives(_narrative_row(*FREIGHT))["sections"]["insurtech_narrative"]
    payload = {"proof_pool_metadata": {"selected_graph_evidence_plan": {SECTION_ROLE_NEEDS_KEY: need}}}
    assert render_writer_role_needs_block(section_id, need) in writer_role_needs_text(section_id, payload)
    assert writer_role_needs_text(section_id, {}) == ""


# --- a narrative never says one piece of work produced another unless its evidence does ---

SEPARATE = "Met core depot safety targets and standardized delivery checklists across nine sites."
OWN_CAUSE = "Retired old conveyor equipment and lowered unit cost through delivery cost modeling."


@pytest.mark.parametrize(
    ("sentence", "passes"),
    [
        ("Ran nine depots, meeting core depot safety targets with standardized delivery checklists.", False),
        ("Ran nine depots on standardized delivery checklists that met core depot safety targets.", False),
        ("Met core depot safety targets and standardized delivery checklists across nine sites.", True),
        ("Ran nine depots, with standardized delivery checklists and core depot safety targets met.", True),
        ("Paired core depot safety targets with standardized delivery checklists.", True),
        ("Built delivery cost modeling that retired old conveyor equipment.", True),
        ("Met core depot safety targets with juggling lessons for managers.", True),  # the judges' to grade
    ],
)
def test_separate_work_is_not_given_as_the_means_of_other_work(sentence: str, passes: bool) -> None:
    plan = {"facts": [{"fact_id": "f0", "claim_text": SEPARATE}, {"fact_id": "f1", "claim_text": OWN_CAUSE}]}
    rows = {r["gate_id"]: r for r in narrative_team_mandate_scope_gates(sentence, plan)}
    row = rows[NARRATIVE_WORK_BINDING_GATE_ID]
    assert row["pass"] is passes
    assert passes or "KEEP SEPARATE WORK SEPARATE" in row["failure_reason"]
    quoted = {
        False: "meeting core depot safety targets with standardized delivery checklists",
        True: "standardized delivery checklists that met core depot safety targets",
    }[" that met " in sentence]
    assert passes or (quoted in sentence and f"'{quoted}'" in row["failure_reason"])  # the draft's own words


# --- a summary result stays with all the work its statement credits ---

SHARED = "Set usage rules, review councils, and clause-reading software that cut audit findings by 31%."


def _binding(sentence: str, *extra: str) -> bool:
    facts = [{"fact_id": f"f{n}", "claim_text": text} for n, text in enumerate((SHARED, *extra))]
    return bool(summary_result_binding_gate_row([sentence], {"facts": facts}, [f["fact_id"] for f in facts])["pass"])


@pytest.mark.parametrize(
    ("sentence", "extra", "passes"),
    [
        ("Put in clause-reading software that cut audit findings 31%.", (), False),
        ("Set usage rules, review councils and clause-reading software that cut audit findings 31%.", (), False),
        ("Set usage rules, review councils and clause-reading software, together cutting audit findings 31%.", (), True),
        ("Cut audit findings 31% across the governance rollout.", (), True),
        (
            "Put in clause-reading software that cut audit findings 31%.",
            ("Clause-reading software cut audit findings by 31%.",),
            True,
        ),
    ],
)
def test_a_shared_result_is_not_given_to_one_piece_of_work(sentence: str, extra: tuple[str, ...], passes: bool) -> None:
    assert _binding(sentence, *extra) is passes


def test_a_bullet_that_names_the_shared_works_as_its_source_does_passes() -> None:
    packet = {"facts": [{"fact_id": "f0", "claim_text": SHARED}], "allowed_fact_ids": ["f0"]}
    whole = {"bullet_id": "b1", "bullet_text": "Set usage rules, review councils and clause-reading software that cut audit findings 31%."}
    alone = {"bullet_id": "b2", "bullet_text": "Put in clause-reading software that cut audit findings 31%."}
    row = result_binding_gate_row("slalom_bullets", [whole, alone], packet)
    assert [v["bullet_id"] for v in row["observed_value"]] == ["b2"]


def test_the_record_is_plain_json() -> None:
    record = _build()
    assert json.loads(json.dumps(record)) == copy.deepcopy(record)
