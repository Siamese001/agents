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
    EvidenceSources,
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
    COMPETENCY_INTERNAL_NAME_RULE,
    ENGINEERING_IDIOM_EXAMPLES,
    BULLET_FINISHED_WORK_RULE,
    METRIC_LABEL_PLAIN_RULE,
    METRIC_PHRASE_MIN_STEM_RATIO,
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
from apps_rg.runtime.contracts.writer_limits_ssot import (
    UNIFY_FACT_COPY_FAILS_AT_WORDS,
    unify_fact_copy_rule,
    unify_fact_copy_slot_rule,
)
from apps_rg.runtime.sections.ibm_bullets.frozen_allocation import _materialize_ibm_bullets_from_frozen_allocation
from apps_rg.runtime.sections.unify_graph_role_episode_registry import get_bundle_by_id
from apps_rg.runtime.sections.unify_role_episode_evidence import (
    attach_role_episode_bundles_to_proof_pool_metadata,
    format_unify_role_episode_evidence_pack,
)
from apps_rg.runtime.validators.bullet_quality_floor_x2 import check_experience_bullet_evidence_density
from apps_rg.runtime.validators.unify_x2.gate_evals import _eval_unify_plan_and_archive_overlap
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


def test_the_judges_receive_the_evidence_of_the_plan_saved_beside_the_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The emitter itself, up to the provider call: the prompt each judge would be sent."""
    monkeypatch.delenv(ALLOCATION_PLAN_ENV, raising=False)
    plan = _plan()
    sent: dict[str, str] = {}

    def _capture(_key: str, prompt: str, _model: str, input_hash: str, provider_key: str, **_: Any) -> Any:
        sent[provider_key] = prompt
        return coherence._mocked(provider_key, input_hash)

    monkeypatch.setattr(coherence, "_call_openai", _capture)
    monkeypatch.setattr(coherence, "resolve_x1d_provider_credentials", lambda *_: ("keyless", "test"))
    monkeypatch.setattr(coherence, "_deterministic_preflight_blockers", lambda _resume: [])
    coherence.emit_full_resume_llm_coherence_review(
        final_resume=_resume(plan["allocation_plan_digest"]),
        final_resume_path=_saved(tmp_path, plan),
        output_dir=tmp_path / "out",
    )
    assert set(sent) == set(coherence.DEFAULT_JUDGE_ROSTER)
    for prompt in sent.values():
        assert _TEAM_METRIC in prompt and "guiding a 20-member distributed sales team" in prompt
        assert "the facts say the role guided this group" in prompt
        assert "Led depot modernization for regulated carriers." in prompt
        assert _SHRINK["statement"] in prompt and "Reduce inventory shrinkage." in prompt
        assert "unbacked_figures\":" not in prompt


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
    # The redraft kept "blast radius" as one of the label's main words. The rule names the idiom, from the list the
    # Skills rule uses, and the gate accepts the sentence above, which states none.
    for idiom in ENGINEERING_IDIOM_EXAMPLES:
        assert idiom not in plain.lower()
        assert f"'{idiom}'" in METRIC_LABEL_PLAIN_RULE and f"'{idiom}'" in COMPETENCY_INTERNAL_NAME_RULE


# Production-shaped ids: a summary cites a role episode and its metric node, a bullet cites its slot and a ledger fact.
_FILINGS, _HIRING = "reb_unify_regulated_enterprise_ai_governance", "reb_unify_platform_commercialization_leadership"
_SLOTS = {"bul_unify_001": _FILINGS, "bul_unify_005": _HIRING, "bul_ey_001": "reb_ey_audit", "bul_slalom_001": "reb_slalom_pilots"}
_EVIDENCE = {
    "executive_summary": [("metric_unify_compliance_submission_acceleration_40pct", "40% faster regulatory compliance submissions via LLM document intelligence")],
    "unify_bullets": [
        (_FILINGS, "Deployed LLM-based document intelligence to accelerate regulatory submissions by 40%."),
        ("bul_unify_005", "Scaled the engineering organization from 8 to 28."),
    ],
    "ey_bullets": [("bul_ey_001", "Cut audit remediation costs by 40%.")],
    "slalom_bullets": [("bul_slalom_001", "Converted 5 of 8 depot assessments into signed work.")],
}


def _section(section_id: str, text: str, *sources: str) -> dict[str, Any]:
    return {"section_id": section_id, "visible_claims": [{"claim_text": text, "source_fact_ids": list(sources)}]}


def _listed(*sections: dict[str, Any]) -> list[dict[str, Any]]:
    assignments = [{"section_id": "x", "claim_unit_id": f"x:{slot}", "root_id": root} for slot, root in _SLOTS.items()]
    return same_number_different_results(sections, _EVIDENCE, EvidenceSources({"assignments": assignments}, {}))


_FASTER = _section(
    "executive_summary", "Deployed document review that made regulatory submissions 40% faster.",
    _FILINGS, "metric_unify_compliance_submission_acceleration_40pct",
)
_COSTS = _section("ey_bullets", "Achieved a 40% reduction in audit remediation costs.", "bul_ey_001")
_GREW = _section("unify_bullets", "Grew the engineering team from 8 to 28 people.", "bul_unify_005", "fact_engineering_platform_006")
_WON = _section("slalom_bullets", "Won signed work from 5 of 8 depot assessments.", "bul_slalom_001")


def test_one_number_for_two_results_is_named_as_two_results() -> None:
    (row,) = _listed(_FASTER, _COSTS)
    assert row["figure"] == "40%" and [u["section_id"] for u in row["uses"]] == ["executive_summary", "ey_bullets"]
    assert [r["figure"] for r in _listed(_GREW, _WON)] == ["8"]
    prompt = _prompt({"sections": [], "same_number_different_results": [row]})
    assert f"{SAME_NUMBER_RULE_ID}: For zero_cross_section_metric_echo" in prompt
    assert "words that state the same result for the same work still do" in prompt
    assert SAME_NUMBER_RULE_ID not in _prompt({"sections": [], "same_number_different_results": []})


@pytest.mark.parametrize(
    "third",
    [
        # The summary's result in other words, under a slot id the summary never cites.
        _section("unify_bullets", "Cut the time banks need to file with supervisors by 40% using automated document reading.", "bul_unify_005"),
        _section("unify_bullets", "Made regulatory submissions 40% faster.", "bul_unify_001"),
        # No verified text of the section states the figure, or the claim's section has no evidence at all.
        _section("slalom_bullets", "Cut claims leakage by 40%.", "bul_slalom_001"),
        _section("acme_bullets", "Cut claims leakage by 40%."),
    ],
)
def test_a_figure_with_any_use_that_may_be_a_repeat_is_never_excused(third: dict[str, Any]) -> None:
    assert _listed(_FASTER, _COSTS, third) == []


def test_a_headcount_change_restated_in_another_section_is_not_a_second_result() -> None:
    """Both numbers of "from 8 to 28" repeat, and this section's evidence states an 8 of its own but no 28."""
    again = _section("slalom_bullets", "Hired talent, taking headcount from 8 to 28 in one year.", "bul_slalom_001")
    assert _listed(_GREW, again) == []


def test_another_employers_work_is_never_shown_as_a_role_sections_own_evidence() -> None:
    """The draft's own ids choose what is read: an IBM claim citing Unify work had that work shown as its proof."""
    claim = "Converted bespoke client delivery into reusable platform IP and earned $22M at IBM."
    own = "reb_ibm_aws_modernization_architecture"
    plan = _plan()
    plan["assignments"] = [{**plan["assignments"][0], "section_id": "ibm_narrative", "root_id": own}]

    def _packet(section_id: str, *cited: str) -> dict[str, Any]:
        snapshot = {"claim_ledger": [{"claim_text": claim, "source_fact_ids": list(cited)}], "selected_fact_plan": {"note": "x"}}
        return coherence.build_full_resume_evidence_packet({"sections": [{"section_id": section_id, "l2_output_snapshot": snapshot}]}, plan)

    borrowed = _packet("ibm_narrative", _HIRING, own)
    section = borrowed["sections"][0]
    assert {row["employer"] for row in section["verified_statements"]} <= {"IBM", ""}
    assert section["unbacked_figures"] == ["$22m"]
    assert "Converted bespoke client delivery into reusable platform IP deployed" not in _prompt(borrowed)
    # The summary covers the whole career; each statement there carries its source and employer to the judge.
    prompt = _prompt(_packet("executive_summary", _HIRING))
    assert "Converted bespoke client delivery into reusable platform IP deployed" in prompt
    assert '"employer":"Unify Consulting"' in prompt and f'"source_id":"{_HIRING}"' in prompt


def test_the_judge_is_told_to_hold_every_section_to_the_relation_the_facts_state() -> None:
    plan = _plan()
    packet = coherence.build_full_resume_evidence_packet(_resume(plan["allocation_plan_digest"], "Managed a 20-member team."), plan)
    assert "unbacked_figures" not in packet["sections"][0]  # the size is right; only the verb is inflated
    prompt = _prompt(packet)
    assert "they do not say the role led or managed it" in prompt
    assert "words in any section that say the candidate led, managed, directed or built such a group must match its relation_stated" in prompt
    assert "a stronger verb than the facts state is a NO" in prompt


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


def test_an_ask_folded_into_another_need_is_still_a_need_of_the_whole_resume() -> None:
    """Run 49: two answered posting asks sat only in ``also_answers``, so leaving them out was "not an omission"."""
    folded = {"source": "job_posting", "source_id": "jd3", "ask": "Run agents in production.", "answered_part": ["agents in production"]}
    same_ask = {"source": "job_posting", "source_id": "jd2", "ask": _FREIGHT["ask"], "answered_part": ["contracts"]}
    plan = {"section_role_needs": {"sections": {"headline": [_FREIGHT], "acme_bullets": [{**_SHRINK, "also_answers": [folded, same_ask]}],
                                                "beta_bullets": [{**_NEAREST, "also_answers": [folded]}]}}}
    needs = {n["ask"]: n["answers"] for n in whole_resume_role_needs(plan)}
    assert list(needs) == [_FREIGHT["ask"], _SHRINK["ask"], folded["ask"]]
    assert [(a["statement"], a["answered_part"]) for a in needs[folded["ask"]]] == [
        (_SHRINK["statement"], ["agents in production"]), (_NEAREST["statement"], ["agents in production"])]
    assert not any(a["closest"] for a in needs[folded["ask"]])
    assert [a["statement"] for a in needs[_FREIGHT["ask"]]] == [_FREIGHT["statement"], _SHRINK["statement"]]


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
    # A change measured in words has no figure to find, so the writer is told what the check reads: the whole metric.
    worded = "CCAR and derivative stress-test cycles compressed from weeks to hours across containerized HPC risk workflows"
    note = bullet_quantified_proof_note(worded)
    assert "word for word" in note and "the wording is not" not in note
    assert _anchored(f"Built risk systems, with {worded}.", worded)
    plain = "Built risk systems that compressed CCAR capital-review and derivative stress tests {change} with containerized high-performance computing."
    for dropped in ("from weeks to hours", "", "from hours to weeks", "from weeks to days"):
        assert not _anchored(plain.format(change=dropped), worded), dropped
    assert not _anchored("Cut a reporting job from weeks to hours for banks.", worded)  # the change, for other work
    bare = "executive architecture workshops for regulated banks"
    assert "word for word" in bullet_quantified_proof_note(bare)
    assert not _anchored("Ran architecture workshops with bank executives.", bare)


def test_an_ibm_bullet_restated_as_the_note_asks_is_not_swapped_for_source_text() -> None:
    metric = "traceable M&A technology-integration synergy and risk-model consolidation across a $1B regulated financial portfolio"
    row = {
        "section_id": "ibm_bullets", "claim_unit_id": "ibm_bullets:bul_ibm_001", "metric_text": metric,
        "root_claim_text": "Built decision-support data models and BI views that connected modernization programs to executive operating decisions",
    }

    def _printed(text: str) -> str:
        parsed = {"bullets": [{"bullet_id": "bul_ibm_001", "bullet_text": text}]}
        assert _materialize_ibm_bullets_from_frozen_allocation(parsed, selected_fact_plan={"allocation_assignments": [row]})
        return parsed["bullets"][0]["bullet_text"]

    follows = (
        "Built data models and BI dashboards that made technology integration savings from mergers traceable and "
        "brought risk models together across a $1B regulated financial portfolio, which improved executive decisions."
    )
    too_loose = "Built BI dashboards that tracked savings from joining merged banks' systems worth $1B, which improved executive decisions."
    assert _printed(follows) == follows
    assert _printed(too_loose) != too_loose  # the limit the note states
    assert f"at least {round(METRIC_PHRASE_MIN_STEM_RATIO * 10)} in 10 of its main words" in bullet_quantified_proof_note(metric)


def test_a_slot_with_no_measured_result_is_not_steered_to_a_word_its_check_reads() -> None:
    """Run 49's redraft wrote "highly available", which the density check does not read as a result. The slot has no
    approved result, so the check asks for none, and its writer is not told which word would pass."""
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import row_states_result

    bundle = get_bundle_by_id("reb_unify_distributed_ecosystem_engineering")
    assert bundle is not None
    metric = "high-availability distributed service patterns for enterprise AI platforms"
    assert not row_states_result({"metric_text": metric, "root_claim_outcome": bundle.get("claim_outcome")})
    draft = "Architected cloud-native microservices on AWS and Databricks Lakehouse that connected data pipelines and vector services."
    assert not check_experience_bullet_evidence_density("b", draft).passed
    assert check_experience_bullet_evidence_density("b", draft, resultless_slot_ids={"b"}).passed
    assert "noun" not in BULLET_FINISHED_WORK_RULE and "check" not in BULLET_FINISHED_WORK_RULE


def test_the_writer_is_told_the_copied_run_limit_the_gate_applies() -> None:
    fact = "Productized platform capabilities into commercial IP and scaled the engineering organization from 8 to 28"

    def _hits(text: str) -> list[str]:
        plan = {"facts": [{"fact_id": "bul_unify_005", "claim_text": fact}]}
        return _eval_unify_plan_and_archive_overlap([{"bullet_id": "bul_unify_005", "bullet_text": text}], {"selected_fact_plan": plan}, None)[4]

    words = fact.split()
    assert _hits("Earned revenue: " + " ".join(words[-UNIFY_FACT_COPY_FAILS_AT_WORDS:])) == ["bul_unify_005"]
    assert _hits("Earned revenue: " + " ".join(words[-UNIFY_FACT_COPY_FAILS_AT_WORDS + 1 :])) == []
    assert _hits("Grew the engineering team from 8 to 28 people.") == []
    assert f"may share {UNIFY_FACT_COPY_FAILS_AT_WORDS} or more words in a row" in unify_fact_copy_rule()
    # The slot line names the run a writer keeps for its figures, and that run is one the gate refuses.
    kept = unify_fact_copy_slot_rule(fact).split("'")[1]
    assert kept == "scaled the engineering organization from 8 to 28" and _hits(f"{kept}, earning revenue") == ["bul_unify_005"]
    assert unify_fact_copy_slot_rule("Built depot graphs that expose chains and reduce the risk of change") == ""


def test_the_unify_writer_receives_the_finished_work_rule_and_both_copy_rules() -> None:
    """The evidence pack itself, with run 49's layout of slots 004 and 005."""
    scaling = "Productized platform capabilities into commercial IP and scaled the engineering organization from 8 to 28"
    slots = {
        "bul_unify_004": ("reb_unify_distributed_ecosystem_engineering", "Architected cloud-native services that connected data pipelines"),
        "bul_unify_005": ("reb_unify_platform_commercialization_leadership", scaling),
    }
    facts = []
    for slot_id, (bundle_id, claim) in slots.items():
        bundle = get_bundle_by_id(bundle_id)
        assert bundle is not None
        facts.append(
            {
                "fact_id": slot_id,
                "role_episode_bundle_id": bundle_id,
                "metric_outcome_ids": bundle["linked_metric_outcome_ids"][:1],
                "claim_text": claim,
            }
        )
    plan = {
        "section_id": "unify_bullets",
        "role_family_key": "HEALTHCARE_PAYER_DATA_AI",
        "unify_bullet_slot_bundle_map_resolved": {slot_id: bundle_id for slot_id, (bundle_id, _) in slots.items()},
        "facts": facts,
    }
    meta = attach_role_episode_bundles_to_proof_pool_metadata({"selected_graph_evidence_plan": plan}, section_id="unify_bullets")
    pack = format_unify_role_episode_evidence_pack(
        {"selected_fact_plan": plan, "proof_pool_metadata": meta}, section_id="unify_bullets"
    )
    header, rest = pack.split("bul_unify_004 | compose_one_bullet_from:")
    slot_004, slot_005 = rest.split("bul_unify_005 | compose_one_bullet_from:")

    assert unify_fact_copy_rule() in header
    finished = BULLET_FINISHED_WORK_RULE
    assert finished in slot_004 and "name it with this noun" not in slot_004
    assert finished not in slot_005
    assert unify_fact_copy_slot_rule(scaling) and unify_fact_copy_slot_rule(scaling) in slot_005
    assert "FACT COPY LIMIT for this slot" not in slot_004  # its fact holds no figure to keep


def test_a_claim_carries_every_statement_of_the_sources_it_cites_and_nothing_held_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """12/23: a Slalom bullet's own source says "pre-egress PII sanitization"; the packet left that sentence out
    (its words were covered by others) and the review called the bullet's "personal data" unsupported."""
    from apps_rg.runtime.assembly import coherence_plan_evidence as plan_evidence

    root = "reb_slalom_live_copilot_acoustic_airgap"
    claim = {"claim_text": "Built privacy controls that removed personal data before it left the system", "source_fact_ids": [root]}

    def statements(claims: list[dict[str, Any]], section_id: str = "slalom_bullets") -> str:
        ibm = {"section_id": "ibm_bullets", "claim_unit_id": "ibm_bullets:bul_ibm_001", "root_id": "reb_ibm_nlp_ml_decision_support"}
        sources = plan_evidence.EvidenceSources({"assignments": [ibm]}, {})
        rows = plan_evidence.section_verified_statements(claims, [], sources, section_id=section_id)
        return " | ".join(row["statement"] for row in rows)

    assert "pre-egress PII sanitization" in statements([claim])
    # A source of another employer is no evidence in a role section, and one held back is none anywhere.
    assert statements([claim], "ibm_bullets") == ""
    real = plan_evidence.role_episode_bundles_by_id()
    held = {**real, root: {**real[root], "activation_status": "HELD_FOR_REVIEW"}}
    monkeypatch.setattr(plan_evidence, "role_episode_bundles_by_id", lambda: held)
    assert statements([claim]) == ""


def test_a_skills_row_carries_the_source_sentence_of_the_skill_it_cites(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Skills row cites a skill; its judges read that skill's own sentence and the whole-resume review did not."""
    from apps_rg.runtime.assembly import coherence_plan_evidence as plan_evidence

    rows = {
        "skill_kept": {"activation_status": "ACTIVE", "support_level": "DERIVED_SUPPORTED", "source_snippets": ["Defined depot record standards and central catalogs.", "Cut depot audit time by 30 percent."]},
        "skill_confirmed": {"activation_status": "ACTIVE_CONFIRMED", "support_level": "DIRECT_FROM_RESUME_ARCHIVE", "source_snippets": ["Wrote depot intake standards for regional crews."]},
        "skill_internal": {"activation_status": "ACTIVE", "support_level": "INTERNAL_ONLY", "source_snippets": ["Ran an internal depot tool for months."]},
        "skill_held": {"activation_status": "HELD", "support_level": "DERIVED_SUPPORTED", "source_snippets": ["Held back depot sentence for later review."]},
    }
    monkeypatch.setattr(plan_evidence, "_skill_rows_by_id", lambda: rows)
    sources = plan_evidence.EvidenceSources({"assignments": []}, {})
    carried = plan_evidence.section_verified_statements([], [], sources, section_id="competencies", skill_ids=rows)
    assert [row["statement"] for row in carried] == [
        "Defined depot record standards and central catalogs.",
        "Wrote depot intake standards for regional crews.",
    ]
    assert plan_evidence.section_verified_statements([], [], sources, section_id="competencies") == []


def test_the_summary_carries_the_approved_claims_its_own_judges_read() -> None:
    """Run 50's summary cites a role episode; the approved claims behind two of its sentences stayed out of this packet."""
    from apps_rg.runtime.assembly import coherence_plan_evidence as plan_evidence
    from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges

    root = "reb_unify_regulated_enterprise_ai_governance"
    fact = {"fact_id": root, "claim_text": "Established governance workflows", "display_override_text": "Steered one client rollout in the first year."}
    read = plan_evidence.approved_claims_the_section_judges_read([fact], "executive_summary")
    assert read == [(root, row["display_override_text"]) for row in enrich_allowed_fact_packet_for_judges([fact])]
    claims = [{"claim_text": "Steered a rollout", "source_fact_ids": [root]}]
    sources = plan_evidence.EvidenceSources({"assignments": []}, {})
    carried = plan_evidence.section_verified_statements(claims, read, sources, section_id="executive_summary")
    assert "Steered one client rollout in the first year." in [row["statement"] for row in carried]
    # The other sections' judges were never given that field, so this review is not either.
    assert plan_evidence.approved_claims_the_section_judges_read([fact], "slalom_bullets") == []
