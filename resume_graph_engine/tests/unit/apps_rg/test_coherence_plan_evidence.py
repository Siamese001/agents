"""apps-test-model: LAW. The whole-resume review sees the evidence, the needs and the number meanings its writers had.

Run 49 (a8748137d8e3) passed all 11 sections and this review refused it 0/2: its packet called an approved
team figure unbacked, its echo rule counted one percentage that measures two results as a repeat, and it
picked its own list of what the role needs. The plan here is sealed and read back by the production loader.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.assembly import full_resume_llm_coherence as coherence
from apps_rg.runtime.assembly.coherence_plan_evidence import (
    ALLOCATION_PLAN_UNAVAILABLE,
    bound_allocation_plan,
    same_number_different_results,
)
from apps_rg.runtime.c0.allocation.contracts_and_validation import (
    ALLOCATION_PLAN_ENV,
    ALLOCATION_PLAN_SCHEMA_VERSION,
    SECTION_ONLY_SCOPE,
    _validate_assignment_uniqueness,
    canonical_allocation_digest,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    METRIC_LABEL_PLAIN_RULE,
    SAME_NUMBER_RULE_ID,
    bullet_quantified_proof_note,
    role_scope_prompt_block,
)
from apps_rg.runtime.judges.section_role_needs_block import (
    render_whole_resume_role_needs_block,
    whole_resume_role_needs,
)
from apps_rg.runtime.quality.overlap_engine import ResumeUnit, evaluate_resume_overlap
from apps_rg.runtime.validators.unify_role_episode_x2 import _metric_token_visible_in_text
from apps_rg.runtime.validators.ibm_x2.metric_and_overlap_checks import _ibm_metric_anchors_on_assigned_bullets

_TEAM_METRIC = "adoption workshops across a 20-member distributed global team spanning EMEA and APAC"
_GUIDED = "Steered depot modernization for regulated carriers and guided a 20-member distributed global team spanning EMEA and APAC."
_NEED = {"match_tier": "clause", "source": "job_posting", "also_answers": []}
_SHRINK = {**_NEED, "source_id": "jd1", "ask": "Reduce inventory shrinkage.", "answered_part": ["inventory shrinkage"], "statement": "Cut warehouse shrinkage with cycle counts."}
_FREIGHT = {**_NEED, "source_id": "jd2", "ask": "Negotiate freight contracts.", "answered_part": ["freight contracts"], "statement": "Negotiated freight carrier contracts."}
_NEAREST = {**_SHRINK, "match_tier": "closest_ask", "statement": "Founded a depot software firm."}
_OWN = {"match_tier": "own_role_work", "source": "role_episode", "source_id": "r9", "ask": "", "answered_part": [], "statement": "Ran a print shop."}


def _plan() -> dict[str, Any]:
    plan: dict[str, Any] = {
        "schema_version": ALLOCATION_PLAN_SCHEMA_VERSION,
        "allocation_scope": SECTION_ONLY_SCOPE,
        "global_uniqueness_claimed": False,
        "assignments": [
            {
                "section_id": "acme_narrative",
                "claim_unit_id": "acme_narrative:derived:01",
                "root_id": "reb_acme",
                "fact_id": "fact_adoption",
                "root_claim_text": "Led depot modernization for regulated carriers.",
                "root_scope_metric_outcome_id": "metric_acme_team",
                "root_scope_metric_text": _TEAM_METRIC,
                "root_scope_metric_sources": [
                    {"fact_id": "fact_sales", "text": "Oversaw engagements, guiding a 20-member distributed sales team."}
                ],
                "counts_toward_global_uniqueness": False,
            }
        ],
        "section_role_needs": {
            "sections": {
                "headline": [_FREIGHT],
                "executive_summary": [_SHRINK],
                "acme_bullets": [_SHRINK],
                "beta_bullets": [_NEAREST],
                "beta_narrative": [_OWN],
            },
            "posting_asks_no_section_evidence_answers": [{"ask": "Play competitive chess."}],
        },
    }
    plan["uniqueness_receipt"] = _validate_assignment_uniqueness(plan["assignments"])
    plan["allocation_plan_digest"] = canonical_allocation_digest(plan)
    return plan


def _resume(digest: str, narrative: str = _GUIDED) -> dict[str, Any]:
    return {
        "sections": [
            {
                "section_id": "acme_narrative",
                "section_kind": "generated_lane",
                "l2_output_snapshot": {
                    "resume_graph_allocation_plan_digest": digest,
                    "resume_display_text": narrative,
                    "claim_ledger": [{"claim_text": narrative, "source_fact_ids": ["fact_adoption"]}],
                    # What a narrative writer returns: its own plan, with no fact rows and no team fact.
                    "selected_fact_plan": {"note": "one sentence"},
                },
            }
        ]
    }


def _saved(tmp_path: Path, plan: dict[str, Any]) -> Path:
    path = tmp_path / "resume_graph_allocation" / "resume_graph_allocation_plan.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(plan), encoding="utf-8")
    return tmp_path / "final_resume_assembly" / "final_resume.json"


def _prompt(packet: dict[str, Any]) -> str:
    return coherence._build_prompt(full_resume_text="x", target_company="", target_role="", jd_context="", evidence_packet=packet)


def test_a_narratives_team_fact_reaches_the_judge_with_the_relation_the_facts_state(tmp_path: Path) -> None:
    sealed = _plan()
    resume = _resume(sealed["allocation_plan_digest"])
    plan, problem = bound_allocation_plan(resume, _saved(tmp_path, sealed))
    assert plan is not None and problem == ""

    without = coherence.build_full_resume_evidence_packet(resume)["sections"][0]
    assert without["unbacked_figures"] == ["20"]  # run 49's packet, word for word what both judges cited

    packet = coherence.build_full_resume_evidence_packet(resume, plan)
    section = packet["sections"][0]
    assert "unbacked_figures" not in section
    assert _TEAM_METRIC in section["figure_evidence"][0]["evidence"]
    (group,) = section["role_scope_evidence"]["groups"]
    assert "the facts say the role guided this group" in group["relation_stated"]
    prompt = _prompt(packet)
    assert "guiding a 20-member distributed sales team" in prompt and _TEAM_METRIC in prompt
    assert "Led depot modernization for regulated carriers." in prompt


def test_an_invented_team_size_stays_unbacked() -> None:
    plan = _plan()
    resume = _resume(plan["allocation_plan_digest"], "Steered depot modernization and managed a 40-member team.")
    section = coherence.build_full_resume_evidence_packet(resume, plan)["sections"][0]
    assert section["unbacked_figures"] == ["40"]


@pytest.mark.parametrize("damage", ["missing", "other_plan", "edited"])
def test_a_resume_whose_plan_cannot_be_matched_is_blocked_before_any_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    monkeypatch.delenv(ALLOCATION_PLAN_ENV, raising=False)
    plan = _plan()
    resume = _resume(plan["allocation_plan_digest"])
    path = tmp_path / "final_resume_assembly" / "final_resume.json"
    if damage == "other_plan":
        other = {**plan, "assignments": [{**plan["assignments"][0], "root_claim_text": "Ran depots."}]}
        other["allocation_plan_digest"] = canonical_allocation_digest(other)
        path = _saved(tmp_path, other)
    elif damage == "edited":
        path = _saved(tmp_path, {**plan, "assignments": [{**plan["assignments"][0], "root_claim_text": "Ran depots."}]})

    def _no_call(**_: Any) -> list[Any]:
        raise AssertionError("a judge was called without the plan its checks read")

    monkeypatch.setattr(coherence, "run_full_resume_coherence_judges", _no_call)
    review = coherence.emit_full_resume_llm_coherence_review(final_resume=resume, final_resume_path=path, output_dir=tmp_path / "out")
    assert review["full_resume_coherence_pass"] is False
    assert any(ALLOCATION_PLAN_UNAVAILABLE in str(b) for b in review["blockers"])


def test_the_plan_this_process_is_bound_to_is_read_when_none_is_saved_beside_the_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan()
    bound = tmp_path / "bound.json"
    bound.write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setenv(ALLOCATION_PLAN_ENV, str(bound))
    found, problem = bound_allocation_plan(_resume(plan["allocation_plan_digest"]), tmp_path / "a" / "final_resume.json")
    assert found is not None and problem == ""
    assert bound_allocation_plan({"sections": [{"section_id": "x", "copied_text_exact": "y"}]}, None) == (None, "")


def test_the_review_reads_the_whole_statement_a_bullet_was_written_from() -> None:
    """Run 49: a fact row's one claim line named neither the client nor the platform move its proof text states."""
    claim = "Led agent work for depots; for a national carrier, moved legacy Python wrappers to a typed runtime."
    proof = "Moved a national carrier from legacy Python wrappers to a typed agent runtime."
    fact = {"fact_id": "f1", "claim_text": "Led agent work for depots", "bullet_proof_text": proof, "raw_chunk": "Frame as depot metric_outcome_id guidance."}
    snapshot = {
        "claim_ledger": [{"claim_text": claim, "source_fact_ids": ["f1"]}],
        "selected_fact_plan": {
            "facts": [fact],
            # A sliced plan also names other employers' candidates: none of their text is this section's evidence.
            "selected_nodes": ["reb_ibm_nlp_ml_decision_support"],
        },
    }
    packet = coherence.build_full_resume_evidence_packet({"sections": [{"section_id": "acme_bullets", "l2_output_snapshot": snapshot}]})
    statements = [row["statement"] for row in packet["sections"][0]["verified_statements"]]
    assert proof in statements and proof in _prompt(packet)
    assert not [s for s in statements if "NLP" in s or "metric_outcome_id" in s]


def test_every_line_copied_from_the_base_resume_reaches_the_review_as_printed() -> None:
    from apps_rg.runtime.assembly.full_resume_text import flatten_final_resume_to_text

    resume = {
        "sections": [
            {"section_id": "education", "section_kind": "locked_copy_inline", "copied_text_exact": json.dumps(
                [{"degree": "BSc in Logistics", "institution": "Depot College", "honors": "With Distinction", "fact_id": "edu1"}])},
            {"section_id": "certifications", "section_kind": "locked_copy_inline", "copied_text_exact": json.dumps(
                [{"name": "Certified Loader", "issuing_organization": "Depot Board", "year": "2010", "fact_id": "cert1"}])},
        ],
        "locked_copy_invariants": {
            key: {"copied_text_exact": json.dumps(value)}
            for key, value in {
                "company_names": [f"Employer {n}" for n in range(5)],
                "titles": [f"Title {n}" for n in range(5)],
                "locations": [f"Town {n}" for n in range(5)],
                "dates": [{"start_date": f"200{n}-01", "end_date": f"200{n}-12"} for n in range(5)],
            }.items()
        },
    }
    prompt = _prompt(coherence.build_full_resume_evidence_packet(resume))
    printed = flatten_final_resume_to_text(resume)
    assert "BSc in Logistics, Depot College (With Distinction)" in printed
    for line in ("BSc in Logistics, Depot College (With Distinction)", "Certified Loader, Depot Board, 2010",
                 "Employer 2 — Title 2", "Town 2 | Jan 2002 – Dec 2002"):
        assert line in prompt, line


def test_a_metric_label_without_a_figure_is_restated_in_words_the_visibility_gate_accepts() -> None:
    """Run 49 printed a coined metric label whole because the writer was told to name one; the gate never needed that."""
    metric = "metric_unify_dependency_graph_refactor_blast_radius_visibility"
    plain = "Mapped software dependencies so modernization planning had visibility into what each change would touch."
    assert _metric_token_visible_in_text(metric, plain)
    assert _metric_token_visible_in_text(metric, "Mapped how old systems call each other.") is None
    assert "keeping most of that token's main words" in METRIC_LABEL_PLAIN_RULE
    assert "not stacked together as a label" in METRIC_LABEL_PLAIN_RULE


def test_a_bare_number_is_two_results_only_when_different_things_are_counted() -> None:
    grew = _section("acme_bullets", "Grew the engineering team from 8 to 28 people.", "fact_a")
    won = _section("beta_bullets", "Won signed work from 5 of 8 depot assessments.", "fact_b")
    assert [r["figure"] for r in same_number_different_results([grew, won])] == ["8"]
    again = _section("beta_bullets", "Hired engineers until the team went from 8 to 28 people.", "fact_b")
    assert same_number_different_results([grew, again]) == []


def _section(section_id: str, text: str, *sources: str) -> dict[str, Any]:
    return {"section_id": section_id, "visible_claims": [{"claim_text": text, "source_fact_ids": list(sources)}]}


_FASTER = _section("executive_summary", "Deployed document review that made regulatory submissions 40% faster.", "fact_a")
_COSTS = _section("early_career", "Achieved a 40% reduction in audit remediation costs.", "fact_b")


def test_one_number_for_two_results_is_named_as_two_results() -> None:
    (row,) = same_number_different_results([_FASTER, _COSTS])
    assert row["figure"] == "40%" and [u["section_id"] for u in row["uses"]] == ["executive_summary", "early_career"]
    prompt = _prompt({"sections": [], "same_number_different_results": [row]})
    assert f"{SAME_NUMBER_RULE_ID}: For zero_cross_section_metric_echo" in prompt
    assert "words that state the same result for the same work still do" in prompt
    assert SAME_NUMBER_RULE_ID not in _prompt({"sections": [], "same_number_different_results": []})


@pytest.mark.parametrize(
    "third",
    [
        _section("acme_bullets", "Built a review tool that made regulatory submissions 40% faster.", "fact_c"),  # the same result
        _section("acme_bullets", "Cut claims leakage by 40%.", "fact_b"),  # evidence another use already cites
        _section("acme_bullets", "Cut claims leakage by 40%."),  # no evidence named
    ],
)
def test_a_figure_with_any_use_that_may_be_a_repeat_is_never_excused(third: dict[str, Any]) -> None:
    assert same_number_different_results([_FASTER, _COSTS, third]) == []


def test_the_review_reads_the_needs_the_plan_assigned_and_no_others() -> None:
    needs = whole_resume_role_needs(_plan())
    assert [(n["ask"], [a["statement"] for a in n["answers"]]) for n in needs] == [
        ("Negotiate freight contracts.", ["Negotiated freight carrier contracts."]),
        # Two sections given the same work make one line, and nearest work yields to work that answers the ask.
        ("Reduce inventory shrinkage.", ["Cut warehouse shrinkage with cycle counts."]),
    ]
    assert needs[1]["answers"][0]["section_ids"] == ["executive_summary", "acme_bullets"]
    prompt = _prompt({"sections": [], "whole_resume_role_needs": needs})
    assert "Answer NO on unified_mandate_arc when any listed need is shown nowhere in the resume" in prompt
    assert "so generic that it could describe any candidate" in prompt
    assert "chess" not in prompt and "Ran a print shop" not in prompt
    assert render_whole_resume_role_needs_block([]) == ""


def _role_scope_plan(shared: bool) -> dict[str, Any]:
    team = "105 software engineers"
    ownership: dict[str, Any] = {
        "section_id": "acme_narrative",
        "reserved_details": [],
        "role_scope": {
            "led": [team],
            "summary_fact_sentences": [f"Led {team} across a depot company, managing its sales pipeline"] if shared else [],
            "statements": [],
        },
    }
    if shared:
        ownership["shared_role_scale"] = [{"key": "count:105 engineers", "label": team, "section_id": "acme_narrative"}]
    return {"detail_ownership": ownership}


def test_a_shared_team_size_is_paired_with_this_roles_own_work() -> None:
    shared, own = role_scope_prompt_block(_role_scope_plan(True)), role_scope_prompt_block(_role_scope_plan(False))
    assert "put nothing after the group about its client" in shared and "may follow it" not in shared
    assert "may follow it" in own and "put nothing after the group" not in own


def test_saying_the_teams_client_twice_is_what_crosses_the_overlap_limit() -> None:
    """Run 49's first drafts: the limit stays, and the narrative without the summary's client setting passes it."""
    summary = (
        "Directed 105 software engineers and data leaders across a leading energy and utility company, managing all client "
        "relationships, delivery execution, and the sales pipeline for advanced analytics and digital operations work."
    )
    narrative = (
        "Directed 105 software engineers and data leaders{setting}, and spearheaded shared architecture standards for AI "
        "agents and a framework for delivering AI products across utility lines of business."
    )

    def _findings(setting: str) -> list[Any]:
        units = [
            ResumeUnit(unit_id="S2", section_id="executive_summary", text=summary, unit_kind="summary_sentence"),
            ResumeUnit(unit_id="N1", section_id="slalom_narrative", text=narrative.format(setting=setting), unit_kind="narrative"),
        ]
        return list(evaluate_resume_overlap(units).findings)

    assert _findings(" serving an energy and utility company")
    assert _findings("") == []


def test_a_mandatory_metric_fixes_the_figure_and_the_meaning_not_the_source_wording() -> None:
    metric = "traceable depot synergy across a $1B regulated portfolio"
    note = bullet_quantified_proof_note(metric)
    assert "exact figure" in note and "RESTATE SOURCE WORDING PLAINLY applies" in note
    assert "word for word" not in note

    def _anchored(text: str, plan_metric: str) -> bool:
        row = {"fact_id": "bul_ibm_004", "metric_raw": plan_metric, "has_metric": True}
        return _ibm_metric_anchors_on_assigned_bullets([{"bullet_id": "bul_ibm_004", "bullet_text": text}], [row])[0]

    # The writer is told what the anchor check accepts: a figure token is enough, a metric with none is read whole.
    assert _anchored("Governed what the depots saved together across a $1B portfolio.", metric)
    wordless = "stress-test cycles compressed from weeks to hours"
    assert "word for word" in bullet_quantified_proof_note(wordless)
    assert _anchored(f"Delivered {wordless} for banks.", wordless)
    assert not _anchored("Cut stress tests from weeks to hours for banks.", wordless)
