"""Skills terms are worded from evidence the grounding gate can see, and rewrites touch only failing units.

Before this contract the writer saw only each allocated skill's internal graph wording, while
``x2_competency_term_grounded_in_cited_evidence`` scored terms against the verified root-claim text
as well. Both rewrite loops then asked the drafter to rephrase the WHOLE section "from its own skill
wording", so terms that already passed were reworded into new failures. Now:

* the writer table shows a row's verified evidence only when it is contained in the gate's own
  evidence for that row's skill and fact ids (prompt evidence is a subset of gate evidence);
* the pre-judge rewrite and the voice repair send only the units that fail, with that same
  evidence, and compose the section by unit id (frozen units are kept verbatim);
* the governance header follows the governance category's own allocated units.
"""

from __future__ import annotations

import copy
import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.validators.competencies_x2 import (
    competencies_cited_evidence_text_by_id,
    run_competencies_x2_gates,
)

_GROUNDING_GATE = "x2_competency_term_grounded_in_cited_evidence"
_ROUTE_CLAIM = "Built a deterministic route-selection layer with cache fallback for grounded actions."
_REVIEW_CLAIM = "Designed approval queues that route low-confidence answers to human reviewers."
_UNVETTED_CLAIM = "Ran a global quantum trading desk."


def _ledger_meta() -> dict[str, Any]:
    return {
        "proof_pool_type": "augmented_skills_graph",
        "graph_candidate_decision_ledger": [
            {"candidate_type": "role_episode_root", "candidate_id": "reb_route", "authority_pass": True, "claim_text": _ROUTE_CLAIM},
            {"candidate_type": "source_fact", "candidate_id": "fact_route", "root_id": "reb_route", "authority_pass": True},
            {
                "candidate_type": "leaf_skill",
                "candidate_id": "skill_route_selection",
                "authority_pass": True,
                "skill_text": "Deterministic route selection | cache fallback routing",
            },
            {"candidate_type": "role_episode_root", "candidate_id": "reb_review", "authority_pass": True, "claim_text": _REVIEW_CLAIM},
            {"candidate_type": "source_fact", "candidate_id": "fact_review", "root_id": "reb_review", "authority_pass": True},
            {
                "candidate_type": "leaf_skill",
                "candidate_id": "skill_hitl_review",
                "authority_pass": True,
                "skill_text": "HITL escalation architecture | approval queues",
            },
            # Failed authority: its text is not gate evidence, so the writer must never see it.
            {"candidate_type": "role_episode_root", "candidate_id": "reb_unvetted", "authority_pass": False, "claim_text": _UNVETTED_CLAIM},
            {"candidate_type": "source_fact", "candidate_id": "fact_unvetted", "root_id": "reb_unvetted", "authority_pass": False},
        ],
    }


def _row(uid: str, bundle: str, skill: str, fact: str, skill_text: str, claim: str) -> dict[str, Any]:
    return {
        "claim_unit_id": uid,
        "competency_bundle_id": bundle,
        "skill_id": skill,
        "fact_id": fact,
        "skill_text": skill_text,
        "root_claim_text": claim,
    }


def _allocation_rows() -> list[dict[str, Any]]:
    route_skill = "Deterministic route selection | cache fallback routing"
    review_skill = "HITL escalation architecture | approval queues"
    return [
        _row("competencies:skill:01", "ccb_platform", "skill_route_selection", "fact_route", route_skill, _ROUTE_CLAIM),
        _row("competencies:skill:02", "ccb_platform", "skill_route_selection", "fact_route", route_skill, _ROUTE_CLAIM),
        _row("competencies:skill:03", "ccb_governance", "skill_hitl_review", "fact_review", review_skill, _REVIEW_CLAIM),
        _row("competencies:skill:04", "ccb_governance", "skill_route_selection", "fact_route", route_skill, _ROUTE_CLAIM),
        # The row's claim is not in the gate's evidence for its ids (authority failed): never rendered.
        _row("competencies:skill:05", "ccb_governance", "skill_hitl_review", "fact_unvetted", review_skill, _UNVETTED_CLAIM),
    ]


def _term(uid: str, text: str, skill: str, fact: str) -> dict[str, Any]:
    return {
        "term": text,
        "text": text,
        "allocation_claim_unit_id": uid,
        "source_skill_ids": [skill],
        "source_fact_id": fact,
        "source_fact_ids": [fact],
    }


def _section() -> list[dict[str, Any]]:
    """Unit 02 is worded off its evidence; unit 04 duplicates unit 01; unit 05 has no term yet."""
    return [
        {
            "competency_bundle_id": "ccb_platform",
            "category_label": "AI Platform Architecture",
            "source_fact_ids": ["fact_route"],
            "terms": [
                _term("competencies:skill:01", "Deterministic route selection with cache fallback", "skill_route_selection", "fact_route"),
                _term("competencies:skill:02", "Quantum portfolio optimization for trading desks", "skill_route_selection", "fact_route"),
            ],
        },
        {
            "competency_bundle_id": "ccb_governance",
            "category_label": "AI Governance",
            "source_fact_ids": ["fact_review"],
            "terms": [
                _term("competencies:skill:03", "Approval queues for human reviewer escalation", "skill_hitl_review", "fact_review"),
                _term("competencies:skill:04", "Deterministic route selection with cache fallback", "skill_route_selection", "fact_route"),
            ],
        },
    ]


_PROOF_BLOB = f"{_ROUTE_CLAIM} {_REVIEW_CLAIM}".lower()


def _gate_text(text_by_id: dict[str, str], *ids: str) -> str:
    return " ".join(" ".join(text_by_id.get(cid, "").split()) for cid in ids)


def _unit_texts(section: list[dict[str, Any]]) -> dict[str, str]:
    return {t["allocation_claim_unit_id"]: t["text"] for c in section for t in c["terms"]}


# --- Shared vocabulary -------------------------------------------------------------------------


def test_internal_names_are_never_translated_into_words_the_row_lacks() -> None:
    """Unit competencies:skill:08 (runs ea8f794a4f80, 53623f556818, f2123e9f6f43).

    The skill wording was "Graph aware relationship grounding | Graph-aware grounding via ADG structural
    queries for blast radius and deps"; the writer, told to render internal names as the plain
    capability they deliver, wrote "Graph-aware dependency and change impact analysis", and the
    grounding gate failed it on four words no evidence of the row states. Both prompts now carry one
    rule: shorthand is left out or named with the row's own words, never translated.
    """
    from apps_rg.runtime.contracts import prompt_validator_vocab_ssot as ssot
    from apps_rg.runtime.validators.competencies_x2 import unsupported_term_tokens

    rule = ssot.COMPETENCY_INTERNAL_NAME_RULE
    assert "never translated into plain words" in rule and "'deps'" in rule and "'blast radius'" in rule
    wording = "Graph aware relationship grounding | Graph-aware grounding via ADG structural queries for blast radius and deps."
    assert set(unsupported_term_tokens("Graph-aware dependency and change impact analysis", wording)) == {
        "dependency",
        "change",
        "impact",
        "analysis",
    }
    # The rewrite that passed words the same skill from its own wording ('through' is the one word
    # the wording lacks, under the gate's half-the-words limit).
    rewrite = "Graph-aware relationship grounding through structural queries"
    assert unsupported_term_tokens(rewrite, wording) == ["through"]


def test_grounding_thresholds_and_evidence_rule_live_in_the_vocab_ssot() -> None:
    from apps_rg.runtime.contracts import prompt_validator_vocab_ssot as ssot
    from apps_rg.runtime.validators import competencies_x2

    assert ssot.COMPETENCY_GROUNDING_PREFIX_LEN == 5
    assert ssot.COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE == 0.5
    assert "worded only from that row's skill wording or its verified evidence text" in ssot.COMPETENCY_TERM_EVIDENCE_RULE
    # The gate reads the SSOT values; it no longer keeps its own copies.
    assert competencies_x2.COMPETENCY_GROUNDING_PREFIX_LEN == ssot.COMPETENCY_GROUNDING_PREFIX_LEN
    assert competencies_x2.COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE == ssot.COMPETENCY_MAX_UNSUPPORTED_TERM_TOKEN_SHARE
    assert not hasattr(competencies_x2, "MAX_UNSUPPORTED_TERM_TOKEN_SHARE")
    assert not hasattr(competencies_x2, "_GROUNDING_PREFIX_LEN")


# --- Writer table: prompt evidence is a subset of gate evidence ----------------------------------


def test_writer_table_shows_only_evidence_the_grounding_gate_scores_for_that_row() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCY_TERM_EVIDENCE_RULE
    from apps_rg.runtime.sections.competency_term_slots import allocated_competency_term_table
    from apps_rg.runtime.validators.competencies_x2 import competency_unit_evidence_text, unsupported_term_tokens

    text_by_id = competencies_cited_evidence_text_by_id(_ledger_meta())
    rows = _allocation_rows()
    table = allocated_competency_term_table(rows, ["ccb_platform", "ccb_governance"], evidence_text_by_id=text_by_id)

    assert COMPETENCY_TERM_EVIDENCE_RULE in table
    shown = dict(re.findall(r'allocation_claim_unit_id="([^"]+)".*?verified evidence: "([^"]*)"', table))
    assert shown == {
        "competencies:skill:01": _ROUTE_CLAIM,
        "competencies:skill:02": _ROUTE_CLAIM,
        "competencies:skill:03": _REVIEW_CLAIM,
        "competencies:skill:04": _ROUTE_CLAIM,
    }
    assert _UNVETTED_CLAIM not in table
    for row in rows:
        evidence = competency_unit_evidence_text(row, text_by_id)
        if not evidence:
            continue
        gate_text = _gate_text(text_by_id, row["skill_id"], row["fact_id"])
        assert evidence in gate_text
        # Wording a term straight from the shown evidence can never fail the grounding gate.
        assert unsupported_term_tokens(evidence, gate_text) == []


@pytest.mark.parametrize("text_by_id", [None, {}])
def test_writer_table_shows_no_evidence_without_the_gate_evidence_map(text_by_id: dict[str, str] | None) -> None:
    from apps_rg.runtime.sections.competency_term_slots import allocated_competency_term_table

    table = allocated_competency_term_table(_allocation_rows(), evidence_text_by_id=text_by_id)
    assert "verified evidence" not in table.split("competency_bundle_id=", 1)[1]
    assert _ROUTE_CLAIM not in table


# --- Failing-units-only diagnostic ---------------------------------------------------------------


def _unit_gate_kwargs() -> dict[str, Any]:
    return dict(
        proof_pool_metadata=_ledger_meta(),
        resume_support_blob=_PROOF_BLOB,
        c0_proof_blob=_PROOF_BLOB,
        jd_text="",
        briefing_text="",
        bullet_texts_lower=[],
        allowed_fact_ids={"fact_route", "fact_review"},
    )


def test_unit_gate_failures_charge_only_the_failing_units_and_match_x2() -> None:
    from apps_rg.runtime.validators.competencies_x2 import (
        COMPETENCY_DUPLICATE_GATE_IDS,
        COMPETENCY_ECHO_GATE_IDS,
        COMPETENCY_PER_TERM_GATE_IDS,
        COMPETENCY_REPETITION_GATE_IDS,
        competency_unit_gate_failures,
    )

    section = _section()
    text_by_id = competencies_cited_evidence_text_by_id(_ledger_meta())
    fails = competency_unit_gate_failures(section, evidence_text_by_id=text_by_id, **_unit_gate_kwargs())

    assert set(fails) == {"competencies:skill:02", "competencies:skill:04"}
    assert [r["gate_id"] for r in fails["competencies:skill:02"]] == [_GROUNDING_GATE]
    assert "quantum" in fails["competencies:skill:02"][0]["detail"]
    assert {r["gate_id"] for r in fails["competencies:skill:04"]} == {
        *COMPETENCY_DUPLICATE_GATE_IDS,
        *COMPETENCY_ECHO_GATE_IDS,  # a duplicated term also adds nothing to the term it repeats
    }

    with tempfile.TemporaryDirectory() as tmp:
        gates = run_competencies_x2_gates(
            competencies=section,
            parsed_output={"competencies": section},
            claim_ledger=[],
            jd_text="",
            bullet_texts_lower=[],
            resume_support_blob=_PROOF_BLOB,
            c0_proof_blob=_PROOF_BLOB,
            allowed_fact_ids={"fact_route", "fact_review"},
            runtime_generation_status="REAL_LLM",
            artifacts_dir=Path(tmp),
            proof_pool_metadata=_ledger_meta(),
        )
    unit_gates = {
        *COMPETENCY_PER_TERM_GATE_IDS,
        *COMPETENCY_REPETITION_GATE_IDS,
        *COMPETENCY_DUPLICATE_GATE_IDS,
        *COMPETENCY_ECHO_GATE_IDS,
    }
    x2_failed = {g.gate_id for g in gates if not g.pass_ and g.gate_id in unit_gates}
    assert x2_failed == {r["gate_id"] for rows in fails.values() for r in rows}


def test_unit_gate_failures_charge_every_unit_that_carries_an_overloaded_word() -> None:
    from apps_rg.runtime.validators.competencies_x2 import competency_unit_gate_failures

    section = _section()
    section[0]["terms"][1] = _term("competencies:skill:02", "Cache fallback routing for grounded actions", "skill_route_selection", "fact_route")
    section[1]["terms"][1] = _term("competencies:skill:04", "Deterministic cache fallback layer design", "skill_route_selection", "fact_route")
    section[1]["terms"].append(
        _term("competencies:skill:05", "Grounded cache fallback for reviewer routing", "skill_hitl_review", "fact_review")
    )
    fails = competency_unit_gate_failures(section, **_unit_gate_kwargs())

    # "cache" and "fallback" appear in four terms (limit 3): every unit using them is charged, unit 03 is not.
    assert set(fails) == {"competencies:skill:01", "competencies:skill:02", "competencies:skill:04", "competencies:skill:05"}
    for uid, rows in fails.items():
        gate_ids = {r["gate_id"] for r in rows}
        assert {"x2_competencies_keyword_repetition_limit", "x2_no_keyword_stuffing"} <= gate_ids, uid
        assert any("'cache'" in r["detail"] for r in rows), uid


def test_rewrite_request_freezes_passing_units_and_sends_failing_ones_with_their_gate_evidence() -> None:
    from apps_rg.runtime.sections.competency_term_slots import (
        competency_missing_allocation_units,
        competency_unit_rewrite_request,
    )

    section = _section()
    text_by_id = competencies_cited_evidence_text_by_id(_ledger_meta())
    rows = _allocation_rows()
    assert competency_missing_allocation_units(section, rows) == ["competencies:skill:05"]
    reasons = {
        "competencies:skill:02": [f"{_GROUNDING_GATE}: words not in its own evidence: ['quantum']"],
        "competencies:skill:05": ["x2_competencies_all_terms_allocated: the section has no term for this allocated unit"],
    }
    request = competency_unit_rewrite_request(section, allocation_rows=rows, unit_reasons=reasons, evidence_text_by_id=text_by_id)

    assert [u["allocation_claim_unit_id"] for u in request["frozen_units"]] == [
        "competencies:skill:01",
        "competencies:skill:03",
        "competencies:skill:04",
    ]
    sent = {u["allocation_claim_unit_id"]: u for u in request["units_to_reword"]}
    assert set(sent) == {"competencies:skill:02", "competencies:skill:05"}
    assert sent["competencies:skill:02"]["current_term"] == "Quantum portfolio optimization for trading desks"
    assert sent["competencies:skill:02"]["verified_evidence"] == _ROUTE_CLAIM
    assert sent["competencies:skill:02"]["verified_evidence"] in _gate_text(text_by_id, "skill_route_selection", "fact_route")
    # A missing unit is sent with empty wording; its claim is not gate evidence, so none is shown.
    assert sent["competencies:skill:05"]["current_term"] == ""
    assert sent["competencies:skill:05"]["verified_evidence"] == ""
    assert sent["competencies:skill:05"]["competency_bundle_id"] == "ccb_governance"
    assert sent["competencies:skill:05"]["skill_wording"] == "HITL escalation architecture | approval queues"


def test_word_budget_counts_the_frozen_units_uses() -> None:
    from apps_rg.runtime.sections.competency_term_slots import competency_unit_rewrite_request

    section = _section()
    section[0]["terms"][1] = _term("competencies:skill:02", "Cache routing for grounded actions", "skill_route_selection", "fact_route")
    section[1]["terms"][0] = _term("competencies:skill:03", "Cache-aware reviewer approval queues", "skill_hitl_review", "fact_review")
    section[1]["terms"][1] = _term("competencies:skill:04", "Cache layer for deterministic routing", "skill_route_selection", "fact_route")
    # "cache" now appears in all four terms; only unit 04 is sent, so the three frozen uses spend the budget.
    request = competency_unit_rewrite_request(
        section,
        allocation_rows=_allocation_rows(),
        unit_reasons={"competencies:skill:04": ["x2_competencies_keyword_repetition_limit: repeats 'cache'"]},
    )
    assert request["word_budgets"]["cache"] == 0
    # Unit 05 has no term, so it is always sent with empty wording.
    assert [u["allocation_claim_unit_id"] for u in request["units_to_reword"]] == ["competencies:skill:04", "competencies:skill:05"]


def test_composition_applies_only_sent_units_and_keeps_ids_and_categories() -> None:
    from apps_rg.runtime.sections.competency_term_slots import (
        compose_competencies_from_unit_rewrites,
        competency_unit_rewrite_request,
    )

    section = _section()
    before = copy.deepcopy(section)
    request = competency_unit_rewrite_request(
        section,
        allocation_rows=_allocation_rows(),
        unit_reasons={"competencies:skill:02": ["grounding"], "competencies:skill:05": ["missing"]},
        evidence_text_by_id=competencies_cited_evidence_text_by_id(_ledger_meta()),
    )
    composed, applied = compose_competencies_from_unit_rewrites(
        section,
        request,
        [
            {"allocation_claim_unit_id": "competencies:skill:01", "term": "Frozen unit text the model must not change"},
            {"allocation_claim_unit_id": "competencies:skill:02", "term": "  Deterministic route-selection   for grounded actions "},
            {"allocation_claim_unit_id": "competencies:skill:02", "term": "Second answer for the same unit"},
            {"allocation_claim_unit_id": "competencies:skill:05", "term": "Approval queue escalation to human reviewers"},
            {"allocation_claim_unit_id": "competencies:skill:99", "term": "Unknown unit"},
        ],
    )

    assert section == before  # the input is never edited in place
    assert sorted(applied) == ["competencies:skill:02", "competencies:skill:05"]
    texts = _unit_texts(composed)
    assert texts["competencies:skill:01"] == "Deterministic route selection with cache fallback"
    assert texts["competencies:skill:02"] == "Deterministic route-selection for grounded actions"
    assert texts["competencies:skill:03"] == "Approval queues for human reviewer escalation"
    assert "competencies:skill:99" not in texts
    assert [c["competency_bundle_id"] for c in composed] == ["ccb_platform", "ccb_governance"]
    assert [c["category_label"] for c in composed] == ["AI Platform Architecture", "AI Governance"]
    added = composed[1]["terms"][-1]
    assert added["allocation_claim_unit_id"] == "competencies:skill:05"
    assert added["text"] == "Approval queue escalation to human reviewers"
    assert added["source_skill_ids"] == ["skill_hitl_review"]
    assert added["source_fact_id"] == "fact_unvetted"
    for before_t, after_t in zip(before[0]["terms"], composed[0]["terms"]):
        assert {k: v for k, v in before_t.items() if k not in {"term", "text"}} == {
            k: v for k, v in after_t.items() if k not in {"term", "text"}
        }


# --- Repair agent: the bounded branch ------------------------------------------------------------


def _cli_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_rg.runtime.providers import ide_cli_generation as icg

    monkeypatch.setattr(icg, "uses_cli_drafting", lambda *_a, **_k: True)
    monkeypatch.setattr(icg, "cli_drafting_unavailable_reason", lambda *_a, **_k: None)


def _bounded_request() -> dict[str, Any]:
    from apps_rg.runtime.sections.competency_term_slots import competency_unit_rewrite_request

    return competency_unit_rewrite_request(
        _section(),
        allocation_rows=_allocation_rows(),
        unit_reasons={"competencies:skill:02": [f"{_GROUNDING_GATE}: words not in its own evidence: ['quantum']"]},
        evidence_text_by_id=competencies_cited_evidence_text_by_id(_ledger_meta()),
    )


def test_voice_repair_sends_only_failing_units_with_their_evidence_and_composes_by_id(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCY_TERM_EVIDENCE_RULE
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent as evra

    _cli_ready(monkeypatch)
    prompts: list[str] = []

    def _fake_llm(section_id: str, prompt: str, model: str = evra.DEFAULT_REPAIR_MODEL) -> dict[str, Any]:
        prompts.append(prompt)
        return {
            "reworded_terms": [
                {"allocation_claim_unit_id": "competencies:skill:01", "term": "A frozen unit the model tried to change"},
                {"allocation_claim_unit_id": "competencies:skill:02", "term": "Deterministic route-selection layer design"},
            ],
            "rationale": "reworded from the verified evidence",
        }

    monkeypatch.setattr(evra, "_call_llm_repair", _fake_llm)
    data, rec = evra.repair_section_with_executive_voice_agent(
        section_id="competencies",
        candidate_data={"competencies": _section(), "claim_ledger": []},
        diagnostic={
            "repair_needed": True,
            "findings": ["One term claims capabilities its evidence does not state."],
            "remediation_suggestions": [],
            "competency_unit_rewrite": _bounded_request(),
        },
        targeting_context={"target_title": "Head of AI", "jd_text": "Lead governed AI platforms."},
        artifact_dir=tmp_path,
    )

    assert len(prompts) == 1
    prompt = prompts[0]
    frozen_block = prompt.split("FROZEN TERMS", 1)[1].split("TERMS_TO_REWORD:", 1)[0]
    reword_block = prompt.split("TERMS_TO_REWORD:", 1)[1].split("WORD BUDGETS", 1)[0]
    assert 'allocation_claim_unit_id="competencies:skill:02"' in reword_block
    assert f'verified evidence: "{_ROUTE_CLAIM}"' in reword_block
    for frozen_uid in ("competencies:skill:01", "competencies:skill:03", "competencies:skill:04"):
        assert frozen_uid in frozen_block
        assert frozen_uid not in reword_block
    assert COMPETENCY_TERM_EVIDENCE_RULE in prompt
    assert "reword from the verified evidence shown" in prompt
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCY_INTERNAL_NAME_RULE

    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCY_PLAIN_TERM_RULE

    assert COMPETENCY_INTERNAL_NAME_RULE in prompt
    assert COMPETENCY_PLAIN_TERM_RULE in prompt
    assert "as the plain capability they deliver" not in prompt
    assert "own skill wording" not in prompt

    texts = _unit_texts(data["competencies"])
    assert texts["competencies:skill:01"] == "Deterministic route selection with cache fallback"
    assert texts["competencies:skill:02"] == "Deterministic route-selection layer design"
    assert rec.repair_succeeded is True
    assert rec.repair_mechanism == "llm_unit_rewrite"
    assert json.loads((tmp_path / "x1_repair_receipt.json").read_text(encoding="utf-8"))["repair_mechanism"] == "llm_unit_rewrite"


def test_voice_repair_without_a_live_drafter_leaves_an_allocated_section_unchanged() -> None:
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent as evra

    section = _section()
    request = {
        "schema_version": "competencies_unit_rewrite_request_v1",
        "frozen_units": [{"allocation_claim_unit_id": "competencies:skill:01", "competency_bundle_id": "ccb_platform", "term": "x"}],
        "units_to_reword": [{"allocation_claim_unit_id": "competencies:skill:02", "competency_bundle_id": "ccb_platform", "current_term": "y"}],
        "word_budgets": {},
    }
    data, rec = evra.repair_section_with_executive_voice_agent(
        section_id="competencies",
        candidate_data={"competencies": copy.deepcopy(section), "claim_ledger": []},
        diagnostic={"repair_needed": True, "findings": ["f"], "competency_unit_rewrite": request},
        mock_mode=True,
    )
    # The legacy mock padded the section to six categories with invented terms.
    assert data["competencies"] == section
    assert rec.repair_succeeded is False


# --- Prompt wording ------------------------------------------------------------------------------


def test_rewrite_instructions_no_longer_say_reword_from_own_skill_wording() -> None:
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent as evra
    from apps_rg.runtime.sections import competencies_lane_execution as cle

    lane_src = Path(cle.__file__).read_text(encoding="utf-8")
    evra_src = Path(evra.__file__).read_text(encoding="utf-8")
    for src in (lane_src, evra_src):
        assert "own skill wording" not in src
        assert "REWORD_FROM_OWN_CITED_EVIDENCE" not in src
    assert "REWORD_FROM_VERIFIED_EVIDENCE_SHOWN" in lane_src


def test_legacy_skills_repair_prompt_carries_no_candidate_ids_or_always_surface_rules() -> None:
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent as evra

    prompt = evra._build_competencies_repair_prompt(
        [{"category_label": "AI Governance", "terms": [{"term": "Approval queue escalation design", "source_fact_id": "fact_a"}]}],
        {"findings": ["Header overstates the terms."], "remediation_suggestions": []},
        [{"fact_id": "fact_a", "claim_text": "Designed approval queues for human review."}],
        {"target_title": "Head of AI", "jd_text": "Lead governed AI platforms."},
    )
    for token in (
        "fact_governance_005",
        "skill_risk_model_risk",
        "skill_credit_adjudication_default_risk",
        "fact_slalom_007",
        "fact_slalom_009",
        "fact_engineering_platform_001",
        "fact_quant_hpc",
        "exp_early_career",
        "ALWAYS surface",
        "own skill wording",
    ):
        assert token not in prompt, token


# --- Governance header follows its own allocated units -------------------------------------------


def _governance_section(gov_skill: str, gov_text: str) -> list[dict[str, Any]]:
    return [
        {
            "competency_bundle_id": "ccb_agentic_platforms",
            "category_label": "Platforms",
            "terms": [_term("competencies:skill:01", "Deterministic route selection with cache fallback", "skill_route_selection", "fact_route")],
        },
        {
            "competency_bundle_id": "ccb_runtime_governance",
            "category_label": "Governance",
            "terms": [_term("competencies:skill:02", gov_text, gov_skill, "fact_review")],
        },
    ]


def test_governance_header_follows_the_governance_units_not_evidence_merely_allowed() -> None:
    from apps_rg.runtime.reasoning.competencies_graph_pool import (
        align_competency_category_display_labels,
        category_supports_model_risk_header,
    )

    allowed = {"fact_route", "fact_review", "skill_risk_model_risk"}
    plain = _governance_section("skill_hitl_review", "Approval queues for human reviewer escalation")
    assert category_supports_model_risk_header(plain, allowed_ids=allowed, target_role_profile="enterprise_ai_leadership") is False
    labels = align_competency_category_display_labels(
        {"competencies": plain}, target_role_profile="enterprise_ai_leadership", allowed_fact_ids=allowed
    )
    # The header keeps only what the units back: escalation and approval back AI governance; no
    # unit backs an enterprise-risk or compliance claim.
    assert labels["competencies"][1]["resume_display_label"] == "AI Governance"

    cited = _governance_section("skill_risk_model_risk", "Model validation and challenge workflows")
    assert category_supports_model_risk_header(cited, allowed_ids=allowed, target_role_profile="enterprise_ai_leadership") is True
    labels = align_competency_category_display_labels(
        {"competencies": cited}, target_role_profile="enterprise_ai_leadership", allowed_fact_ids=allowed
    )
    # The model-risk variant is chosen, then trimmed to what the unit's skill backs (model risk only).
    assert labels["competencies"][1]["resume_display_label"] == "Model Risk"

    # The writer prompt applies the same rule to the governance bundle's allocation rows.
    from apps_rg.runtime.reasoning.competencies_graph_pool import category_units_evidence_model_risk

    assert category_units_evidence_model_risk(
        [{"text": "HITL escalation architecture | approval queues", "source_fact_id": "fact_review", "source_skill_ids": ["skill_hitl_review"]}]
    ) is False
    assert category_units_evidence_model_risk(
        [{"text": "Model validation", "source_fact_id": "fact_review", "source_skill_ids": ["skill_risk_model_risk"]}]
    ) is True


def test_legacy_unallocated_sections_keep_the_allowed_evidence_header_rule() -> None:
    from apps_rg.runtime.reasoning.competencies_graph_pool import category_supports_model_risk_header

    legacy = _governance_section("skill_hitl_review", "Approval queues for human reviewer escalation")
    for cat in legacy:
        for t in cat["terms"]:
            t.pop("allocation_claim_unit_id")
    assert category_supports_model_risk_header(
        legacy, allowed_ids={"skill_risk_model_risk"}, target_role_profile="banking_model_risk_ai"
    ) is True
    assert category_supports_model_risk_header(legacy, allowed_ids=set(), target_role_profile="banking_model_risk_ai") is False


# --- Product shape -------------------------------------------------------------------------------


def test_skills_product_shape_names_the_grounding_gate() -> None:
    from apps_rg.runtime.rigor.lane_registry import LANE_CRITICAL_GATES
    from apps_rg.runtime.sections.section_product_shape_ssot import section_product_shape

    assert _GROUNDING_GATE in section_product_shape("competencies").required_gate_ids
    assert _GROUNDING_GATE in LANE_CRITICAL_GATES["competencies"]


# --- Lane wiring: the pre-judge rewrite sends only the failing unit ------------------------------


def _fake_pool(facts: list[dict[str, Any]]) -> SimpleNamespace:
    return SimpleNamespace(
        bullet_rows=facts,
        allowed_fact_ids={f["fact_id"] for f in facts},
        selected_fact_plan={"facts": facts},
        proof_pool_metadata={},
        proof_pool_digest="dig",
        proof_pool_ref="ref",
        proof_source="augmented_skills_graph",
        broad_skills_ledger_ref="",
        broad_skills_ledger_digest="",
        broad_skills_ledger_present=False,
        srfs_ref="",
        srfs_present=False,
        base_resume_override_used=False,
        base_resume_fallback_used=False,
        targeting_inputs_used={},
        section="competencies",
    )


def test_lane_prejudge_rewrite_sends_only_the_failing_unit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from apps_rg.runtime.c0 import competencies_graph_authority as cga
    from apps_rg.runtime.c0 import section_proof_loader as spl
    from apps_rg.runtime.judges import competencies_x1d as comp_x1d_mod
    from apps_rg.runtime.providers.provider_contract import ProviderResult
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent as ev_mod
    from apps_rg.runtime.sections import competencies_lane_execution as cle
    from apps_rg.runtime.validators import competencies_x2 as x2_mod

    cle._ensure_helpers_hydrated()
    facts = [{"fact_id": "fact_route", "claim_text": _ROUTE_CLAIM}, {"fact_id": "fact_review", "claim_text": _REVIEW_CLAIM}]
    writer = _section()
    monkeypatch.setattr(
        spl,
        "load_section_proof_for_lane",
        lambda **_k: (_fake_pool(facts), {"candidate_name": "Candidate"}, tmp_path / "base.json", "bh", None),
    )

    def _fake_wire_fec(**kw: Any) -> None:
        rp = kw.get("runtime_payload")
        if isinstance(rp, dict):
            rp["canonical_evidence_set_digest"] = "dig_1"
            rp["fec_allowed_fact_ids_digest"] = "dig_1"

    monkeypatch.setattr("apps_rg.runtime.sections.upstream_evidence_block.wire_spine_c0_fec_or_block", _fake_wire_fec)
    monkeypatch.setattr(
        cle,
        "compile_competencies_prompt",
        lambda *_a, **_k: SimpleNamespace(
            section_id="competencies",
            apps_rg_prompt_template_ref="ref",
            artifact=SimpleNamespace(template_id="tpl", prompt_hash="ph", slot_count=2, messages=[{"role": "user", "content": "u"}]),
        ),
    )
    monkeypatch.setattr(cle, "rel_posix", lambda *_a, **_k: "artifacts/test/comp")
    monkeypatch.setattr("apps_rg.runtime.c0.section_proof_loader.apply_proof_pool_to_usage_ledger", lambda doc, _p: doc)
    monkeypatch.setattr(cle, "competencies_provider_preflight_disabled", lambda: True)
    selector_contexts: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "apps_rg.runtime.reasoning.bullet_lane_generation.generate_bullet_lane_with_sc_and_claude",
        lambda **k: selector_contexts.append(k["targeting_context"]) or (
            ProviderResult(
                provider_requested="external_claude",
                provider_attempted=True,
                provider_available=True,
                exact_provider_error=None,
                runtime_generation_status="REAL_LLM",
                model="claude-sonnet-5-5-medium",
                raw_model_output=json.dumps({"competencies": writer}),
                provider_response={},
            ),
            json.dumps({"competencies": writer}),
            {"competencies": copy.deepcopy(writer), "claim_ledger": [{"claim_text": _ROUTE_CLAIM, "source_fact_ids": ["fact_route"]}]},
            "",
            {"selection_mode": "sc"},
        ),
    )
    for name in (
        "find_bullet_restatement_term",
        "collapse_duplicate_competency_terms",
        "repair_structured_competencies_source_facts",
        "coerce_structured_competencies_resume_support",
        "dedupe_structured_competency_terms",
        "reduce_competency_keyword_stuffing",
        "canonicalize_competency_terms_for_proof",
        "expand_structured_competencies_min_two_terms",
        "prune_claim_ledger_bullet_paste",
        "finalize_runtime_proof_run",
    ):
        monkeypatch.setattr(cle, name, lambda *_a, **_k: None)
    monkeypatch.setattr("apps_rg.runtime.sections.competencies_capability_projection.finalize_competencies_v3_output", lambda p, **_k: p)
    monkeypatch.setattr("apps_rg.runtime.section_l2_lane_integration.prepare_section_l2_before_provider", lambda *_a, **_k: None)
    monkeypatch.setattr("apps_rg.runtime.section_l2_lane_integration.finalize_section_l2_after_output", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "apps_rg.runtime.section_runtime_exhaust_lane_integration.finalize_section_runtime_exhaust_before_l6", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "apps_rg.runtime.section_runtime_exhaust_lane_integration.gate_section_l6_shadow_after_exhaust", lambda *_a, **_k: None
    )
    monkeypatch.setattr("apps_rg.runtime.spine.exit_lane_hooks.finalize_section_exit_after_l2", lambda *_a, **_k: None)
    monkeypatch.setattr(comp_x1d_mod, "run_competencies_judges", lambda **_k: [])
    monkeypatch.setattr(
        cle,
        "run_competencies_x2_gates",
        lambda **_k: [SimpleNamespace(to_dict=lambda: {"gate_id": _GROUNDING_GATE, "pass": False, "severity": "BLOCK"})],
    )
    # Treat the section as allocated-only and let the per-unit evaluator charge one unit.
    monkeypatch.setattr(cga, "allocated_only_competencies_plan", lambda *_a, **_k: True)
    monkeypatch.setattr(
        x2_mod,
        "competency_unit_gate_failures",
        lambda comps, **_k: {"competencies:skill:02": [{"gate_id": _GROUNDING_GATE, "detail": "words not in its own evidence: ['quantum']"}]},
        raising=False,
    )
    diagnostics: list[dict[str, Any]] = []
    monkeypatch.setattr(
        ev_mod,
        "repair_section_with_executive_voice_agent",
        lambda **kw: diagnostics.append(kw["diagnostic"]) or ({}, SimpleNamespace(repair_attempted=True, repair_succeeded=False)),
    )

    out_dir = tmp_path / "comp"
    out_dir.mkdir()
    cle.run_competencies_lane_execution(
        SimpleNamespace(
            provider="external_claude",
            temperature=0.35,
            target_title="Head of AI",
            target_company="Acme",
            jd_text="JD",
            briefing="Brief",
            base_resume="",
            mock_judges=False,
            allow_non_allow_exit_zero=False,
            allow_test_mock_judges=False,
            allow_test_mock_provider=False,
            x1d_judges="slot1_judge",
        ),
        artifact_dir_override=out_dir,
        print_output=False,
    )

    # The pool selector is handed the packet the Skills judges read, from this lane's own facts.
    packet = selector_contexts[0]["judge_fact_packet"]
    assert {r["fact_id"]: r["claim_text"] for r in packet["facts"]} == {f["fact_id"]: f["claim_text"] for f in facts}

    assert diagnostics, "the pre-judge rewrite never called the repair agent"
    assert "competency_unit_rewrite" in diagnostics[0], "the pre-judge rewrite sent the whole section"
    request = diagnostics[0]["competency_unit_rewrite"]
    assert [u["allocation_claim_unit_id"] for u in request["units_to_reword"]] == ["competencies:skill:02"]
    assert {u["allocation_claim_unit_id"] for u in request["frozen_units"]} == {
        "competencies:skill:01",
        "competencies:skill:03",
        "competencies:skill:04",
    }
    remediation = " ".join(diagnostics[0]["remediation_suggestions"])
    assert "verified evidence shown" in remediation
    assert "own skill wording" not in remediation
    receipt = json.loads((out_dir / "competencies_unit_rewrite_receipt.json").read_text(encoding="utf-8"))
    attempt = receipt["attempts"][0]
    assert attempt["loop"] == "x2_prejudge_rewrite"
    assert [u["allocation_claim_unit_id"] for u in attempt["sent_units"]] == ["competencies:skill:02"]
    assert attempt["changed_unit_ids"] == []


# --- Lane, end to end: compose, rebuild, the real X2 re-run and commit -------------------------
# Six allocated bundles of three units, each unit with its own verified root claim. Only the drafter
# is fake; X2, the per-unit evaluator, the allocation structure and the candidate rebuild are real.

_FULL_UNITS: tuple[tuple[str, str], ...] = (
    # (bundle, visible term); each unit's verified claim is built by _full_claim
    ("ccb_agentic_platforms", "Agentic workflow orchestration across service teams"),
    ("ccb_agentic_platforms", "Platform roadmap for shared model gateways"),
    ("ccb_agentic_platforms", "Tool-calling runtime with typed contracts"),
    ("ccb_runtime_governance", "Policy enforcement for regulated model releases"),
    ("ccb_runtime_governance", "Audit trails for automated approval decisions"),
    ("ccb_runtime_governance", "Human review queues for low-confidence answers"),
    ("ccb_retrieval_context_engineering", "Retrieval pipelines over versioned document stores"),
    ("ccb_retrieval_context_engineering", "Context assembly with citation checks"),
    ("ccb_retrieval_context_engineering", "Hybrid search ranking with feedback signals"),
    ("ccb_llmops_reliability", "Evaluation harnesses for prompt regressions"),
    ("ccb_llmops_reliability", "Telemetry dashboards for latency budgets"),
    ("ccb_llmops_reliability", "Canary rollouts with automatic rollback"),
    ("ccb_distributed_systems_engineering", "Event streaming for near-real-time analytics"),
    ("ccb_distributed_systems_engineering", "Lakehouse migration from legacy warehouses"),
    ("ccb_distributed_systems_engineering", "Schema contracts for downstream consumers"),
    ("ccb_engineering_leadership", "Engineering hiring plans for platform squads"),
    ("ccb_engineering_leadership", "Quarterly delivery reviews with product leads"),
    ("ccb_engineering_leadership", "Architecture review boards for design decisions"),
)


def _full_uid(i: int) -> str:
    return f"competencies:skill:{i + 1:02d}"


def _full_claim(term: str) -> str:
    """The unit's verified claim: every word of its term, never the term verbatim (a term copied
    whole from a claim fails x2_no_bullet_outcome_restatement)."""
    words = term.split()
    half = len(words) // 2
    return f"Delivered {' '.join(words[:half]).lower()} work, then {' '.join(words[half:])} for the business."


def _full_rows(evidence: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Allocation rows; ``evidence`` replaces a unit's verified wording (skill text and claim)."""
    rows = []
    for i, (bundle, term) in enumerate(_FULL_UNITS):
        term = (evidence or {}).get(_full_uid(i), term)
        claim = _full_claim(term)
        rows.append(
            {
                "claim_unit_id": _full_uid(i),
                "section_id": "competencies",
                "competency_bundle_id": bundle,
                "skill_id": f"skill_u{i + 1:02d}",
                "fact_id": f"fact_u{i + 1:02d}",
                "root_id": f"reb_u{i + 1:02d}",
                "skill_text": term,
                "root_claim_text": claim,
            }
        )
    return rows


def _full_meta(evidence: dict[str, str] | None = None) -> dict[str, Any]:
    ledger: list[dict[str, Any]] = []
    for row in _full_rows(evidence):
        ledger += [
            {"candidate_type": "role_episode_root", "candidate_id": row["root_id"], "authority_pass": True, "claim_text": row["root_claim_text"]},
            {"candidate_type": "source_fact", "candidate_id": row["fact_id"], "root_id": row["root_id"], "authority_pass": True},
            {"candidate_type": "leaf_skill", "candidate_id": row["skill_id"], "authority_pass": True, "skill_text": row["skill_text"]},
        ]
    return {
        "proof_pool_type": "augmented_skills_graph",
        "graph_candidate_decision_ledger": ledger,
        "selected_graph_evidence_plan": {
            "allocation_assignments": _full_rows(evidence),
            "facts": _full_facts(evidence),
        },
    }


def _full_facts(evidence: dict[str, str] | None = None) -> list[dict[str, Any]]:
    return [{"fact_id": r["fact_id"], "claim_text": r["root_claim_text"]} for r in _full_rows(evidence)]


def _full_section(overrides: dict[str, str] | None = None, evidence: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """The first draft: each unit worded as its verified wording unless ``overrides`` says otherwise."""
    from apps_rg.runtime.sections.competency_capability_evidence import visible_graph_surface_taxonomy_for_bundle

    cats: dict[str, dict[str, Any]] = {}
    for row in _full_rows(evidence):
        bundle = row["competency_bundle_id"]
        if bundle not in cats:
            tax_id, tax_label = visible_graph_surface_taxonomy_for_bundle(bundle)
            cats[bundle] = {"category_id": tax_id, "category_label": tax_label, "competency_bundle_id": bundle, "terms": []}
        text = (overrides or {}).get(row["claim_unit_id"], row["skill_text"])
        cats[bundle]["terms"].append(_term(row["claim_unit_id"], text, row["skill_id"], row["fact_id"]))
    for cat in cats.values():
        cat["source_fact_ids"] = sorted({t["source_fact_id"] for t in cat["terms"]})
    return list(cats.values())


def _run_lane_real_x2(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    writer: list[dict[str, Any]],
    drafter: Any,
    evidence: dict[str, str] | None = None,
    judges: Any = lambda **_k: [],
) -> tuple[Path, list[list[dict[str, Any]]]]:
    """Run the competencies lane with the given first draft; only the drafter is fake.

    Returns the artifact dir and the failing rows of every X2 run (a pass-through spy).
    """
    from apps_rg.runtime.c0 import section_proof_loader as spl
    from apps_rg.runtime.judges import competencies_x1d as comp_x1d_mod
    from apps_rg.runtime.providers.provider_contract import ProviderResult
    from apps_rg.runtime.sections import ExecutiveVoiceRepairAgent as ev_mod
    from apps_rg.runtime.sections import competencies_lane_execution as cle

    cle._ensure_helpers_hydrated()
    _cli_ready(monkeypatch)
    facts = _full_facts(evidence)
    pool = _fake_pool(facts)
    pool.proof_pool_metadata = _full_meta(evidence)
    monkeypatch.setattr(
        spl,
        "load_section_proof_for_lane",
        lambda **_k: (pool, {"candidate_name": "Candidate"}, tmp_path / "base.json", "bh", None),
    )

    def _fake_wire_fec(**kw: Any) -> None:
        rp = kw.get("runtime_payload")
        if isinstance(rp, dict):
            rp["canonical_evidence_set_digest"] = "dig_1"
            rp["fec_allowed_fact_ids_digest"] = "dig_1"

    monkeypatch.setattr("apps_rg.runtime.sections.upstream_evidence_block.wire_spine_c0_fec_or_block", _fake_wire_fec)
    monkeypatch.setattr(
        cle,
        "compile_competencies_prompt",
        lambda *_a, **_k: SimpleNamespace(
            section_id="competencies",
            apps_rg_prompt_template_ref="ref",
            artifact=SimpleNamespace(template_id="tpl", prompt_hash="ph", slot_count=2, messages=[{"role": "user", "content": "u"}]),
        ),
    )
    monkeypatch.setattr(cle, "rel_posix", lambda *_a, **_k: "artifacts/test/comp")
    monkeypatch.setattr("apps_rg.runtime.c0.section_proof_loader.apply_proof_pool_to_usage_ledger", lambda doc, _p: doc)
    monkeypatch.setattr(cle, "competencies_provider_preflight_disabled", lambda: True)
    raw = json.dumps({"competencies": writer})
    monkeypatch.setattr(
        "apps_rg.runtime.reasoning.bullet_lane_generation.generate_bullet_lane_with_sc_and_claude",
        lambda **_k: (
            ProviderResult(
                provider_requested="external_claude",
                provider_attempted=True,
                provider_available=True,
                exact_provider_error=None,
                runtime_generation_status="REAL_LLM",
                model="claude-sonnet-5-5-medium",
                raw_model_output=raw,
                provider_response={},
            ),
            raw,
            {"competencies": copy.deepcopy(writer), "claim_ledger": []},
            "",
            {"selection_mode": "sc"},
        ),
    )
    monkeypatch.setattr(cle, "finalize_runtime_proof_run", lambda *_a, **_k: None)
    monkeypatch.setattr("apps_rg.runtime.section_l2_lane_integration.prepare_section_l2_before_provider", lambda *_a, **_k: None)
    monkeypatch.setattr("apps_rg.runtime.section_l2_lane_integration.finalize_section_l2_after_output", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "apps_rg.runtime.section_runtime_exhaust_lane_integration.finalize_section_runtime_exhaust_before_l6", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "apps_rg.runtime.section_runtime_exhaust_lane_integration.gate_section_l6_shadow_after_exhaust", lambda *_a, **_k: None
    )
    monkeypatch.setattr("apps_rg.runtime.spine.exit_lane_hooks.finalize_section_exit_after_l2", lambda *_a, **_k: None)
    monkeypatch.setattr(comp_x1d_mod, "run_competencies_judges", judges)
    monkeypatch.setattr(ev_mod, "_call_llm_repair", drafter)
    x2_runs: list[list[dict[str, Any]]] = []
    real_x2 = cle.run_competencies_x2_gates

    def _spy_x2(**kw: Any) -> Any:
        gates = real_x2(**kw)
        x2_runs.append([g.to_dict() for g in gates if not g.pass_])
        return gates

    monkeypatch.setattr(cle, "run_competencies_x2_gates", _spy_x2)
    out_dir = tmp_path / "comp"
    out_dir.mkdir()
    cle.run_competencies_lane_execution(
        SimpleNamespace(
            provider="external_claude",
            temperature=0.35,
            target_title="Head of AI Platforms",
            target_company="Acme",
            jd_text="Lead agentic platform engineering, governance, retrieval and evaluation for enterprise AI.",
            briefing="Brief",
            base_resume="",
            mock_judges=False,
            allow_non_allow_exit_zero=False,
            allow_test_mock_judges=False,
            allow_test_mock_provider=False,
            x1d_judges="slot1_judge",
        ),
        artifact_dir_override=out_dir,
        print_output=False,
    )
    return out_dir, x2_runs


def _full_text(i: int, evidence: dict[str, str] | None = None) -> str:
    return (evidence or {}).get(_full_uid(i), _FULL_UNITS[i][1])


def _scripted_drafter(answers: dict[str, str], prompts: list[str], evidence: dict[str, str] | None = None) -> Any:
    """Fake drafter: answers every unit the prompt sends, from ``answers`` or its verified wording."""

    def _drafter(section_id: str, prompt: str, model: str = "") -> dict[str, Any]:
        prompts.append(prompt)
        sent = re.findall(r'allocation_claim_unit_id="([^"]+)"', prompt.split("TERMS_TO_REWORD:", 1)[1])
        by_uid = {_full_uid(i): _full_text(i, evidence) for i in range(len(_FULL_UNITS))}
        return {"reworded_terms": [{"allocation_claim_unit_id": u, "term": answers.get(u, by_uid.get(u, ""))} for u in sent]}

    return _drafter


def _sent_ids(prompt: str) -> list[str]:
    return re.findall(r'allocation_claim_unit_id="([^"]+)"', prompt.split("TERMS_TO_REWORD:", 1)[1])


def _committed(out_dir: Path) -> list[dict[str, Any]]:
    return json.loads((out_dir / "parsed_output.json").read_text(encoding="utf-8"))["parsed"]["competencies"]


def _receipt(out_dir: Path) -> list[dict[str, Any]]:
    return json.loads((out_dir / "competencies_unit_rewrite_receipt.json").read_text(encoding="utf-8"))["attempts"]


def _x2_gate_ids(run: list[dict[str, Any]]) -> list[str]:
    return sorted(g["gate_id"] for g in run if not g["gate_id"].startswith("x2_x1d_"))


def test_lane_rewrites_only_the_off_evidence_unit_and_commits_through_real_x2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    off = {"competencies:skill:02": "Quantum portfolio optimization for trading desks"}
    prompts: list[str] = []
    out_dir, runs = _run_lane_real_x2(monkeypatch, tmp_path, _full_section(off), _scripted_drafter({}, prompts))

    assert _GROUNDING_GATE in _x2_gate_ids(runs[0])
    assert len(prompts) == 1 and _sent_ids(prompts[0]) == ["competencies:skill:02"]
    assert "pass every check" not in prompts[0]
    assert _x2_gate_ids(runs[1]) == [], "the rewritten candidate must pass the real X2 re-run"
    committed = _unit_texts(_committed(out_dir))
    for i in range(len(_FULL_UNITS)):
        # Frozen units keep their exact text (first-word casing included) through the rebuild.
        assert committed[_full_uid(i)] == _FULL_UNITS[i][1]
    attempt = _receipt(out_dir)[-1]
    assert attempt["outcome"] == "committed"
    assert attempt["changed_unit_ids"] == ["competencies:skill:02"]
    assert attempt["reworded_unit_ids"] == ["competencies:skill:02"]
    assert attempt["frozen_units_changed"] == []


@pytest.mark.parametrize(
    ("finding", "opened"),
    [
        ("concise_phrases [WORDY]: Policy enforcement for regulated model releases", "competencies:skill:04"),
        # A finding about the whole section quotes no term: one unit opens, never all eighteen.
        ("target_role_relevance [ORDER]: the section is not prioritised for the role", None),
    ],
)
def test_lane_judge_repair_rewords_one_unit_whatever_the_finding_covers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, finding: str, opened: str | None
) -> None:
    prompts: list[str] = []
    runs: list[Any] = []

    def _judges(**_k: Any) -> list[dict[str, Any]]:
        runs.append(1)
        ok = len(runs) > 1
        base = {"evaluator_mode": "MODEL_BACKED", "provider_status": "MODEL_BACKED", "provider_available": True, "provider_blocked": False}
        return [{**base, "provider_key": "slot1_judge", "provider_name": "judge", "pass": ok, "score": 1.0 if ok else 0.6, "findings": [] if ok else [finding]}]

    # The drafter answers whichever unit it is sent, so the lane alone decides how many it opens.
    out_dir, _runs = _run_lane_real_x2(
        monkeypatch, tmp_path, _full_section(), _scripted_drafter({"competencies:skill:04": "Regulated model release policy enforcement"}, prompts), judges=_judges
    )
    sent = _sent_ids(prompts[0])
    assert len(sent) == 1 and (opened is None or sent == [opened])
    changed = {u for u, text in _unit_texts(_committed(out_dir)).items() if text != _FULL_UNITS[int(u[-2:]) - 1][1]}
    assert changed == ({opened} if opened else set())


def test_lane_charges_a_repeated_signature_term_to_its_second_holder_and_commits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    evidence = {
        "competencies:skill:01": "Terraform agentic workflow orchestration across teams",
        "competencies:skill:04": "Terraform policy enforcement for regulated releases",
    }
    prompts: list[str] = []
    drafter = _scripted_drafter({"competencies:skill:04": "Policy enforcement for regulated releases"}, prompts, evidence)
    out_dir, runs = _run_lane_real_x2(monkeypatch, tmp_path, _full_section(evidence=evidence), drafter, evidence)

    assert _x2_gate_ids(runs[0]) == ["x2_overlap_engine"]
    # The first holder keeps the term; only the second holder is sent, told which term to drop.
    assert len(prompts) == 1 and _sent_ids(prompts[0]) == ["competencies:skill:04"]
    reword_block = prompts[0].split("TERMS_TO_REWORD:", 1)[1]
    assert "x2_overlap_engine" in reword_block and "'terraform'" in reword_block
    assert "rare signature term" in prompts[0]
    assert _x2_gate_ids(runs[1]) == []
    committed = _unit_texts(_committed(out_dir))
    assert committed["competencies:skill:01"] == evidence["competencies:skill:01"]
    assert committed["competencies:skill:04"] == "Policy enforcement for regulated releases"
    assert _receipt(out_dir)[-1]["outcome"] == "committed"


def test_lane_restores_a_dropped_category_with_its_allocated_label(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    writer = [c for c in _full_section() if c["competency_bundle_id"] != "ccb_engineering_leadership"]
    prompts: list[str] = []
    out_dir, runs = _run_lane_real_x2(monkeypatch, tmp_path, writer, _scripted_drafter({}, prompts))

    assert "x2_competencies_all_terms_allocated" in _x2_gate_ids(runs[0])
    assert len(prompts) == 1
    sent = _sent_ids(prompts[0])
    assert {"competencies:skill:16", "competencies:skill:17", "competencies:skill:18"} <= set(sent)
    attempt = _receipt(out_dir)[-1]
    if attempt["section_level_failures"]:
        # A section-level failure (too few categories) sends every unit.
        assert len(sent) == len(_FULL_UNITS)
    assert _x2_gate_ids(runs[-1]) == []
    restored = next(c for c in _committed(out_dir) if c["competency_bundle_id"] == "ccb_engineering_leadership")
    assert restored["category_label"] == "Engineering & Delivery Leadership"
    assert [t["allocation_claim_unit_id"] for t in restored["terms"]] == [
        "competencies:skill:16",
        "competencies:skill:17",
        "competencies:skill:18",
    ]
    assert attempt["outcome"] == "committed"
    assert attempt["changed_unit_ids"] == ["competencies:skill:16", "competencies:skill:17", "competencies:skill:18"]


def test_lane_fixes_placement_and_membership_without_calling_the_drafter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    writer = _full_section()
    moved = writer[0]["terms"].pop(2)  # unit 03 lands in the governance category
    writer[1]["terms"].append(moved)
    writer[1]["terms"].append({"term": "Unallocated stakeholder alignment workshops", "text": "Unallocated stakeholder alignment workshops"})
    prompts: list[str] = []
    out_dir, runs = _run_lane_real_x2(monkeypatch, tmp_path, writer, _scripted_drafter({}, prompts))

    assert _x2_gate_ids(runs[0]), "the misplaced draft must fail X2"
    assert prompts == [], "placement and membership never need the drafter"
    assert _x2_gate_ids(runs[1]) == []
    committed = _committed(out_dir)
    platform = next(c for c in committed if c["competency_bundle_id"] == "ccb_agentic_platforms")
    assert [t["allocation_claim_unit_id"] for t in platform["terms"]] == [_full_uid(0), _full_uid(1), _full_uid(2)]
    assert "Unallocated stakeholder alignment workshops" not in json.dumps(committed)
    attempt = _receipt(out_dir)[-1]
    assert attempt["loop"] == "allocation_structure" and attempt["outcome"] == "committed"
    structure = attempt["allocation_structure"]
    assert structure["moved"] == [
        {"allocation_claim_unit_id": "competencies:skill:03", "from_bundle": "ccb_runtime_governance", "to_bundle": "ccb_agentic_platforms"}
    ]
    assert [d["term"] for d in structure["dropped_terms"]] == ["Unallocated stakeholder alignment workshops"]
    assert attempt["changed_unit_ids"] == [] and attempt["frozen_units_changed"] == []


# --- Unit level: structure, compose, judge scope, grounding fail-closed --------------------------


def test_structure_treats_a_mis_copied_id_as_missing_plus_extra() -> None:
    from apps_rg.runtime.sections.competency_term_slots import competency_allocation_structure, competency_unit_rewrite_request

    section = _section()
    section[1]["terms"][0]["allocation_claim_unit_id"] = "competencies:skill:3"
    structured, receipt = competency_allocation_structure(section, _allocation_rows())
    assert [d["allocation_claim_unit_id"] for d in receipt["dropped_terms"]] == ["competencies:skill:3"]
    assert "competencies:skill:3" not in json.dumps(structured)
    request = competency_unit_rewrite_request(section, allocation_rows=_allocation_rows(), unit_reasons={})
    assert {u["allocation_claim_unit_id"] for u in request["units_to_reword"]} == {"competencies:skill:03", "competencies:skill:05"}
    assert request["allocation_structure"]["changed"] is True


def test_compose_creates_a_missing_category_with_its_allocated_label() -> None:
    from apps_rg.runtime.sections.competency_term_slots import (
        compose_competencies_from_unit_rewrites,
        competency_unit_rewrite_request,
    )

    rows = _allocation_rows()
    for r in rows:
        if r["competency_bundle_id"] == "ccb_governance":
            r["competency_bundle_id"] = "ccb_runtime_governance"
    section = _section()[:1]
    request = competency_unit_rewrite_request(section, allocation_rows=rows, unit_reasons={})
    answers = [{"allocation_claim_unit_id": u["allocation_claim_unit_id"], "term": f"Approval queue phrase {i}"} for i, u in enumerate(request["units_to_reword"])]
    composed, applied = compose_competencies_from_unit_rewrites(section, request, answers)
    assert applied == ["competencies:skill:03", "competencies:skill:04", "competencies:skill:05"]
    governance = composed[1]
    assert governance["category_label"] == "Governance, Risk & Compliance"
    assert [t["allocation_claim_unit_id"] for t in governance["terms"]] == applied
    assert governance["terms"][0]["source_fact_id"] == "fact_review"


def test_grounding_fails_closed_for_an_allocated_term_without_evidence() -> None:
    from apps_rg.runtime.validators.competencies_x2 import (
        check_competency_terms_grounded_in_cited_evidence,
        competency_unit_gate_failures,
    )

    section = _section()
    ok, reason, _rows = check_competency_terms_grounded_in_cited_evidence(section, proof_pool_metadata={})
    assert ok is False
    assert "competencies:skill:01" in str(reason) and "no verified evidence text" in str(reason)
    charged = competency_unit_gate_failures(section, evidence_text_by_id={}, **_unit_gate_kwargs())
    assert any(r["gate_id"] == _GROUNDING_GATE for r in charged["competencies:skill:01"])


def test_overlap_charges_only_the_second_holder_of_a_signature_term() -> None:
    from apps_rg.runtime.validators.competencies_x2 import competency_overlap_unit_charges

    section = _section()
    section[0]["terms"][0]["term"] = section[0]["terms"][0]["text"] = "Guidewire deterministic route selection"
    section[1]["terms"][0]["term"] = section[1]["terms"][0]["text"] = "Guidewire approval queues for reviewers"
    charges, attributed = competency_overlap_unit_charges(section)
    assert attributed is True
    assert list(charges) == ["competencies:skill:03"]
    assert "'guidewire'" in charges["competencies:skill:03"][0]
    # A holder already charged by another gate is reworded anyway, so it gives the term up first.
    charges2, _ = competency_overlap_unit_charges(section, charged_unit_ids={"competencies:skill:01": []})
    assert list(charges2) == ["competencies:skill:01"]


# --- Sibling terms share at most one qualifying phrase (run 2186a600ca45) ------------------------

# Run 2186a600ca45's final Skills line, failed by the whole-resume reviewer for AI filler voice.
_R41_SKILLS_TERMS = (
    "GraphRAG evidence grounding with dense/sparse retrieval",
    "Graph-aware grounding through structural relationship queries",
    "Context engineering with dense/sparse retrieval boundaries",
)
# The same category's passing Skills lines in runs ea8f794a4f80, 89fb00004417 and 519a2dfdd69d.
_PASSING_SKILLS_TERMS = (
    (
        "Hybrid retrieval design for evidence grounding",
        "Graph-aware relationship grounding through structural queries",
        "Context engineering with defined evidence boundaries",
    ),
    (
        "GraphRAG and dense-sparse evidence retrieval",
        "Relationship-aware grounding via structural graph queries",
        "Context engineering with defined retrieval boundaries",
    ),
    (
        "GraphRAG and dense/sparse retrieval for evidence grounding",
        "Graph-aware grounding using structural relationship queries",
        "Context engineering with defined evidence retrieval boundaries",
    ),
)


def _sibling_section(terms: tuple[str, ...]) -> list[dict[str, Any]]:
    return [
        {
            "competency_bundle_id": "ccb_retrieval",
            "category_label": "Enterprise AI, Analytics & Knowledge Systems",
            "source_fact_ids": ["fact_route"],
            "terms": [
                _term(f"competencies:skill:{i:02d}", t, "skill_route_selection", "fact_route") for i, t in enumerate(terms, 1)
            ],
        }
    ]


def test_qualifying_phrases_split_hyphens_and_slashes_and_keep_word_order() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        competency_qualifying_phrases,
        competency_shared_qualifying_phrases,
    )

    assert competency_qualifying_phrases("Context engineering with dense/sparse retrieval boundaries") == [
        "context engineering",
        "engineering dense",
        "dense sparse",
        "sparse retrieval",
        "retrieval boundaries",
    ]
    assert competency_shared_qualifying_phrases(_R41_SKILLS_TERMS[2], _R41_SKILLS_TERMS[0]) == ["dense sparse", "sparse retrieval"]
    # Word order counts: "retrieval evidence" is not "evidence retrieval".
    assert competency_shared_qualifying_phrases("Retrieval evidence ranking", "GraphRAG evidence retrieval") == []
    # One shared phrase is allowed (a passing main-repo Skills line held "reusable AI" twice).
    assert competency_shared_qualifying_phrases("Reusable AI delivery accelerators", "Reusable AI platform patterns") == [
        "reusable ai"
    ]


def test_sibling_phrase_gate_charges_the_later_term_of_run_41s_line_only() -> None:
    from apps_rg.runtime.validators.competencies_x2 import (
        COMPETENCY_SIBLING_PHRASE_GATE_IDS,
        SIBLING_PHRASE_GATE_ID,
        competency_sibling_phrase_repeats,
        competency_unit_gate_failures,
    )

    assert COMPETENCY_SIBLING_PHRASE_GATE_IDS == (SIBLING_PHRASE_GATE_ID,)
    rows = competency_sibling_phrase_repeats(_sibling_section(_R41_SKILLS_TERMS))
    assert [(r["allocation_claim_unit_id"], r["shared"]) for r in rows] == [
        ("competencies:skill:03", ["dense sparse", "sparse retrieval"])
    ]
    fails = competency_unit_gate_failures(_sibling_section(_R41_SKILLS_TERMS), **_unit_gate_kwargs())
    assert [r["gate_id"] for r in fails.get("competencies:skill:03", []) if r["gate_id"] == SIBLING_PHRASE_GATE_ID] == [
        SIBLING_PHRASE_GATE_ID
    ]
    assert all(SIBLING_PHRASE_GATE_ID not in {r["gate_id"] for r in fails.get(uid, [])} for uid in ("competencies:skill:01", "competencies:skill:02"))
    for terms in _PASSING_SKILLS_TERMS:
        assert competency_sibling_phrase_repeats(_sibling_section(terms)) == [], terms


def test_sibling_phrase_gate_runs_in_x2_and_fails_run_41s_line() -> None:
    from apps_rg.runtime.validators.competencies_x2 import SIBLING_PHRASE_GATE_ID

    def gate(terms: tuple[str, ...]) -> Any:
        section = _sibling_section(terms)
        with tempfile.TemporaryDirectory() as tmp:
            gates = run_competencies_x2_gates(
                competencies=section,
                parsed_output={"competencies": section},
                claim_ledger=[],
                jd_text="",
                bullet_texts_lower=[],
                resume_support_blob=_PROOF_BLOB,
                c0_proof_blob=_PROOF_BLOB,
                allowed_fact_ids={"fact_route", "fact_review"},
                runtime_generation_status="REAL_LLM",
                artifacts_dir=Path(tmp),
                proof_pool_metadata=_ledger_meta(),
            )
        return next(g for g in gates if g.gate_id == SIBLING_PHRASE_GATE_ID)

    failed = gate(_R41_SKILLS_TERMS)
    assert not failed.pass_
    assert "'dense sparse', 'sparse retrieval'" in str(failed.failure_reason)
    assert gate(_PASSING_SKILLS_TERMS[1]).pass_


def test_writer_table_and_unit_rewrite_prompt_state_the_sibling_phrase_rule() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import COMPETENCY_SIBLING_PHRASE_RULE
    from apps_rg.runtime.sections.ExecutiveVoiceRepairAgent import (
        _build_competencies_repair_prompt,
        _build_competency_unit_rewrite_prompt,
    )
    from apps_rg.runtime.sections.competency_term_slots import (
        allocated_competency_term_table,
        competency_unit_rewrite_request,
    )

    assert "'dense and sparse retrieval'" in COMPETENCY_SIBLING_PHRASE_RULE
    assert "never from a sibling row's" in COMPETENCY_SIBLING_PHRASE_RULE
    table = allocated_competency_term_table(_allocation_rows(), ["ccb_platform", "ccb_governance"])
    assert COMPETENCY_SIBLING_PHRASE_RULE in table

    rows = _allocation_rows()
    reasons = {"competencies:skill:02": ["x2_competencies_no_shared_qualifying_phrase: shares 'dense sparse'"]}
    request = competency_unit_rewrite_request(_section(), allocation_rows=rows, unit_reasons=reasons)
    unit_prompt = _build_competency_unit_rewrite_prompt(request, {"findings": ["AI_FILLER_VOICE"]}, None)
    assert COMPETENCY_SIBLING_PHRASE_RULE in unit_prompt
    assert "frozen terms of the same competency_bundle_id count as siblings" in unit_prompt
    grid_prompt = _build_competencies_repair_prompt(_section(), {"findings": ["AI_FILLER_VOICE"]}, [], None)
    assert COMPETENCY_SIBLING_PHRASE_RULE in grid_prompt
