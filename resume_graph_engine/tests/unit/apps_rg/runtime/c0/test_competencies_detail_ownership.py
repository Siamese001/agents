"""apps-test-model: LAW. The Skills section owns no figure: details other sections own never reach its writer.

Run f2123e9f6f43 printed "Engineering organization scaling from 8 to 28" in Skills while a Unify
bullet stated the same growth, because the Skills writer table showed that fact's evidence as
"verified evidence" and asked the writer to prefer its wording. The competencies slice now carries a
``detail_ownership`` payload naming every figure, count, zero outcome and team growth its rows'
prose states that a summary or role section owns, and the writer is shown its evidence and skill
wording without them (prompt input only; the grounding gate still scores the full verified text).
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.detail_ownership import (
    DETAIL_OWNERSHIP_KEY,
    LOCKED_COPY_OWNER,
    RESERVED_ROLE_SCOPE_KEY,
    competencies_writer_text,
    decide_competencies_detail_ownership,
    section_detail_ownership,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    reserved_detail_gates,
    reserved_details_prompt_block,
    role_scope_prompt_block,
)
from apps_rg.runtime.quality.resume_details import extract_details, without_details
from apps_rg.runtime.sections import competency_term_slots
from apps_rg.runtime.sections.competency_term_slots import (
    allocated_competency_term_table,
    competency_unit_rewrite_request,
    competency_unit_skill_wording,
)
from apps_rg.runtime.validators import competencies_x2

_GROWTH_CLAIM = "Productized core agentic AI platform capabilities and scaled the engineering organization from 8 to 28"
_SKILL_TEXT = (
    "Engineering organization leadership | Directed 105 software engineers and data leaders across 12 delivery pods"
    " | GraphRAG retrieval design"
)


def _row(section_id: str, **fields: Any) -> dict[str, Any]:
    return {"section_id": section_id, "counts_toward_global_uniqueness": True, "metric_fingerprint_tokens": [], **fields}


def _skills_row(uid: str = "competencies:skill:19", **fields: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "claim_unit_id": uid,
        "competency_bundle_id": "ccb_engineering_leadership",
        "skill_id": "skill_engineering_organization_leadership",
        "fact_id": "fact_platform_006",
        "skill_label": "Engineering organization leadership",
        "skill_text": _SKILL_TEXT,
        "root_claim_text": _GROWTH_CLAIM,
        "root_claim_outcome": "35% reduction in regulatory findings",
    }
    return _row("competencies", **{**defaults, **fields})


_PLAN = {
    "assignments": [
        _row("executive_summary", root_claim_text="Directed 105 software engineers and data leaders across enterprise AI charters."),
        _row(
            "unify_bullets",
            root_claim_text="Productized the agentic AI platform and scaled the engineering organization from 8 to 28.",
            metric_text="35% reduction in regulatory findings",
            metric_fingerprint_tokens=["num:35%"],
        ),
        _skills_row(),
    ]
}


def test_skills_rows_reserve_the_details_other_sections_own() -> None:
    decided = decide_competencies_detail_ownership(_PLAN)
    reserved = {row["label"]: (row["owner_section_id"], row["rule"]) for row in decided["reserved_details"]}
    assert reserved == {
        "35% (reduction regulatory findings)": ("unify_bullets", "allocated_to_section"),
        "105 software engineers": ("executive_summary", "allocated_to_section"),
    }
    growth = {row["statement"]: row["owner_section_id"] for row in decided[RESERVED_ROLE_SCOPE_KEY]}
    assert growth["engineering organization from 8 to 28"] == "unify_bullets"
    # "12 delivery pods" is stated by no other section, and a signature term ("GraphRAG") is counted
    # in the Skills section's own overlap pool: neither is reserved.
    assert not any("12" in label or "graphrag" in label.lower() for label in reserved)


def test_a_detail_only_the_locked_copy_prints_goes_to_the_locked_copy() -> None:
    plan = {"assignments": [_skills_row(root_claim_outcome="Cut cloud spend by 41% across the estate")]}
    decided = decide_competencies_detail_ownership(plan, locked_lines=["Cut cloud spend by 41% across the estate."])
    assert [(row["label"].split()[0], row["owner_section_id"]) for row in decided["reserved_details"]] == [
        ("41%", LOCKED_COPY_OWNER)
    ]
    assert decide_competencies_detail_ownership(plan)["reserved_details"] == []


def test_writer_text_drops_owned_details_clause_by_clause() -> None:
    ownership = decide_competencies_detail_ownership(_PLAN)
    assert competencies_writer_text(_SKILL_TEXT, ownership) == (
        "Engineering organization leadership | Directed software engineers and data leaders across 12 delivery pods"
        " | GraphRAG retrieval design"
    )
    assert competencies_writer_text(_GROWTH_CLAIM, ownership) == (
        "Productized core agentic AI platform capabilities and scaled the engineering organization"
    )
    assert competencies_writer_text("35% reduction in regulatory findings", ownership) == "reduction in regulatory findings"
    # Without a payload the text is only whitespace-collapsed.
    assert competencies_writer_text("  Directed 105   engineers ", None) == "Directed 105 engineers"


def test_without_details_only_removes_words() -> None:
    text = "Scaled the engineering organization from 8 to 28 engineers, with 35% fewer regulatory findings (35%)."
    out = without_details(
        text,
        [d for d in extract_details("35% fewer regulatory findings") if d.kind == "num"],
        scope_statements=["engineering organization from 8 to 28"],
    )
    assert out == "Scaled the engineering organization, with fewer regulatory findings."
    words = text.replace(",", " ").replace(".", " ").replace("(", " ").replace(")", " ").split()
    assert all(word in words for word in out.replace(",", " ").replace(".", " ").split())


def test_skill_wording_drops_owned_details_before_it_is_cut_to_length() -> None:
    ownership = decide_competencies_detail_ownership(_PLAN)
    row = _skills_row()
    assert "105" in competency_unit_skill_wording(row)
    assert "105" not in competency_unit_skill_wording(row, ownership)
    long_row = _skills_row(skill_text="Directed 105 software engineers " + "x" * 300)
    assert len(competency_unit_skill_wording(long_row, ownership)) == 240


@pytest.fixture()
def evidence_by_unit(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    # The grounding gate holds the row's evidence; the writer is shown a subset of it.
    monkeypatch.setattr(competencies_x2, "competency_unit_evidence_text", lambda row, by_id: by_id.get(str(row.get("fact_id")), ""))
    return {"fact_platform_006": _GROWTH_CLAIM}


def test_writer_table_shows_evidence_without_another_sections_growth(evidence_by_unit: dict[str, str]) -> None:
    ownership = decide_competencies_detail_ownership(_PLAN)
    before = allocated_competency_term_table([_skills_row()], evidence_text_by_id=evidence_by_unit)
    after = allocated_competency_term_table([_skills_row()], evidence_text_by_id=evidence_by_unit, detail_ownership=ownership)
    assert "from 8 to 28" in before and "105 software engineers" in before
    assert "from 8 to 28" not in after and "105" not in after
    assert 'verified evidence: "Productized core agentic AI platform capabilities and scaled the engineering organization"' in after


def test_rewrite_request_shows_the_same_text_as_the_table(evidence_by_unit: dict[str, str]) -> None:
    ownership = decide_competencies_detail_ownership(_PLAN)
    row = _skills_row()
    competencies = [
        {
            "competency_bundle_id": "ccb_engineering_leadership",
            "terms": [{"text": "Engineering organization scaling from 8 to 28", "allocation_claim_unit_id": row["claim_unit_id"]}],
        }
    ]
    request = competency_unit_rewrite_request(
        competencies,
        allocation_rows=[row],
        unit_reasons={row["claim_unit_id"]: ["states a figure another section owns"]},
        evidence_text_by_id=evidence_by_unit,
        detail_ownership=ownership,
    )
    (unit,) = [u for u in request["units_to_reword"] if u["allocation_claim_unit_id"] == row["claim_unit_id"]]
    assert unit["verified_evidence"] == competency_term_slots.competency_unit_writer_evidence(row, evidence_by_unit, ownership)
    assert "8 to 28" not in unit["verified_evidence"] and "105" not in unit["skill_wording"]


def test_role_and_summary_blocks_and_gates_ignore_the_skills_payload() -> None:
    plan = {DETAIL_OWNERSHIP_KEY: section_detail_ownership(_PLAN, section_id="competencies", locked_lines=())}
    assert plan[DETAIL_OWNERSHIP_KEY]["reserved_details"]
    assert reserved_details_prompt_block(plan) == ""
    assert role_scope_prompt_block(plan) == ""
    assert all(gate["pass"] is True for gate in reserved_detail_gates("Scaled the organization from 8 to 28 with 35% fewer findings.", plan))
