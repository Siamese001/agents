"""apps-test-model: LAW. One detail-ownership decision between the executive summary and each role section.

The allocation makes roots and allocated metrics unique, but every writer also sees its rows'
theme, claim, scope, and outcome prose, so the summary and a role section restated the same
signature term, figure, or zero outcome ("GraphRAG", "35% fewer regulatory findings", "zero red
escalations") and the whole-resume overlap check and coherence judges flagged the echo. The
ownership is decided once from the frozen allocation and carried in each C0 slice as
``detail_ownership``; prompts and X2 gates read that payload (see the lane wiring tests).
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.detail_ownership import (
    DETAIL_OWNERSHIP_KEY,
    LOCKED_COPY_OWNER,
    decide_competencies_detail_ownership,
    decide_detail_ownership,
    locked_copy_lines,
    section_detail_ownership,
)
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID,
    ROLE_SECTION_RESERVED_DETAIL_GATE_ID,
    reserved_detail_gates,
    reserved_details_prompt_block,
)
from apps_rg.runtime.quality.resume_details import ResumeDetail, extract_details, stated_reserved_details


def _row(section_id: str, *, tokens: tuple[str, ...] = (), metric_text: str = "", claim: str = "", counts: bool = True) -> dict[str, Any]:
    return {
        "section_id": section_id,
        "metric_fingerprint_tokens": list(tokens),
        "metric_text": metric_text,
        "root_claim_text": claim,
        "counts_toward_global_uniqueness": counts,
    }


_PLAN = {
    "assignments": [
        _row("executive_summary", tokens=("zero:workstreams escalated",), claim="Led 100+ engineers across outcome-led pods with zero workstreams escalated as off track."),
        _row(
            "executive_summary",
            tokens=("num:40%",),
            metric_text="40% faster regulatory compliance submissions",
            claim="Instituted AI governance with GraphRAG grounding and BCBS 239-aligned lineage controls.",
        ),
        _row(
            "slalom_bullets",
            tokens=("num:99%",),
            metric_text="99% policy-gate auditability",
            claim="Moved fragmented pilots into governed production with zero workstreams escalated as off track using GraphRAG retrieval.",
        ),
        _row(
            "unify_bullets",
            tokens=("num:35%",),
            metric_text="35% reduction in regulatory findings",
            claim="Cut regulatory findings and delivered 40% faster regulatory compliance submissions.",
        ),
        _row(
            "ibm_bullets",
            tokens=("sig:bcbs 239", "num:40%"),
            metric_text="40% reduction in audit remediation costs",
            claim="Built BCBS 239-aligned reference architectures.",
        ),
        # Derived narrative rows mirror companion bullets and do not count toward uniqueness.
        _row("ibm_narrative", tokens=("num:20%",), claim="Steered regulated cloud modernization for banking accounts.", counts=False),
        # Competencies are not overlap units; their allocation decides nothing here.
        _row("competencies", tokens=("sig:graphrag",), claim="GraphRAG retrieval design"),
    ]
}


def _reserved(decided: dict[str, Any], section_id: str) -> dict[str, tuple[str, str]]:
    return {row["label"]: (row["owner_section_id"], row["rule"]) for row in decided[section_id]["reserved_details"]}


def test_summary_must_not_state_role_allocated_details_nor_shared_unallocated_ones() -> None:
    summary = _reserved(decide_detail_ownership(_PLAN), "executive_summary")

    assert summary == {
        "99% (policy-gate auditability)": ("slalom_bullets", "allocated_to_role_section"),
        "35% (reduction regulatory findings)": ("unify_bullets", "allocated_to_role_section"),
        "BCBS 239": ("ibm_bullets", "allocated_to_role_section"),
        "40% (reduction audit remediation)": ("ibm_bullets", "allocated_to_role_section"),
        "GraphRAG": ("slalom_bullets", "named_by_both_allocated_to_neither"),
    }


def test_summary_keeps_every_detail_it_was_allocated() -> None:
    reserved = [ResumeDetail.from_mapping(r) for r in decide_detail_ownership(_PLAN)["executive_summary"]["reserved_details"]]
    own = extract_details("Led pods with zero workstreams escalated as off track and 40% faster regulatory compliance submissions.")

    assert {d.key for d in own} == {"zero:workstreams escalated", "num:40%"}
    assert not any(r.same_detail(d) for r in reserved for d in own)


def test_role_section_gets_only_the_summary_owned_details_its_own_evidence_names() -> None:
    decided = decide_detail_ownership(_PLAN)

    assert _reserved(decided, "slalom_bullets") == {"zero workstreams escalated": ("executive_summary", "allocated_to_summary")}
    assert _reserved(decided, "unify_bullets") == {"40% (faster regulatory compliance)": ("executive_summary", "allocated_to_summary")}
    # The IBM evidence names 40% only for audit remediation: a different detail from the summary's 40%.
    assert _reserved(decided, "ibm_bullets") == {}
    assert _reserved(decided, "ibm_narrative") == {}


def test_detail_allocated_to_both_sides_is_reserved_for_neither_but_binds_a_third_section() -> None:
    plan = {
        "assignments": [
            _row("executive_summary", tokens=("num:35%",), metric_text="35% reduction in regulatory findings"),
            _row("unify_bullets", tokens=("num:35%",), metric_text="35% reduction in regulatory findings"),
            _row("slalom_bullets", claim="Reduced regulatory findings 35% across banking AI rollouts."),
        ]
    }
    decided = decide_detail_ownership(plan)

    assert _reserved(decided, "executive_summary") == {}
    assert _reserved(decided, "unify_bullets") == {}
    assert _reserved(decided, "slalom_bullets") == {"35% (reduction regulatory findings)": ("executive_summary", "allocated_to_summary")}


def test_detail_named_only_by_the_summary_evidence_stays_free() -> None:
    plan = {"assignments": [_row("executive_summary", claim="GraphRAG grounding for governed agents."), _row("slalom_bullets", claim="Agent evaluation.")]}

    assert decide_detail_ownership(plan)["executive_summary"]["reserved_details"] == []


def test_derived_narrative_rows_add_evidence_but_own_no_detail() -> None:
    # A derived row's figure has no wording of its own; owning it would reserve 20% in every context.
    summary = _reserved(decide_detail_ownership(_PLAN), "executive_summary")
    assert not any(label.startswith("20%") for label in summary)

    plan = {
        "assignments": [
            _row("executive_summary", tokens=("zero:workstreams escalated",)),
            _row("slalom_narrative", claim="Kept delivery pods at zero workstreams escalated as off track.", counts=False),
        ]
    }
    assert _reserved(decide_detail_ownership(plan), "slalom_narrative") == {"zero workstreams escalated": ("executive_summary", "allocated_to_summary")}


@pytest.mark.parametrize(
    ("text", "stated"),
    [
        ("Cut regulatory findings 35% across banking AI rollouts.", True),  # shares context stems
        ("Raised partner revenue 35% across alliance programs.", False),  # different context
        ("Improved regulatory reporting quality.", False),
    ],
)
def test_percentages_match_only_when_their_contexts_collide(text: str, stated: bool) -> None:
    reserved = extract_details("35% reduction in regulatory findings")

    assert bool(stated_reserved_details(text, reserved)) is stated


def test_summary_must_not_restate_locked_copy_details_or_wording_its_evidence_shares() -> None:
    locked = (
        "Optimized capital reserve requirements under Solvency II and AG43, reducing redundant capital holdings by 12%.",
        "Built stochastic capital models and HPC-based valuation frameworks for scenario testing and capital adequacy.",
        "Directed a regulatory analytics transformation program across audit workflows.",
    )
    plan = {
        "assignments": [
            _row("executive_summary", tokens=("sig:ag43",), claim="Capital modeling for Solvency II reserves and AG43 rules."),
            _row("executive_summary", claim="Stochastic capital models and HPC-based valuation frameworks for scenario testing."),
            _row("slalom_bullets", claim="Agent evaluation."),
        ]
    }
    summary = decide_detail_ownership(plan, locked_lines=locked)["executive_summary"]

    # AG43 was allocated to the summary, so the allocation wins; 12% is not in the summary's evidence.
    assert {r["label"]: (r["owner_section_id"], r["rule"]) for r in summary["reserved_details"]} == {
        "Solvency II": (LOCKED_COPY_OWNER, "stated_by_locked_copy"),
    }
    assert summary["locked_copy_sentences"] == [locked[1]]


def test_section_detail_ownership_covers_summary_role_and_competencies_sections() -> None:
    competencies = section_detail_ownership(_PLAN, section_id="competencies", locked_lines=())
    assert competencies is not None and competencies["section_id"] == "competencies"
    assert competencies["locked_copy_status"] == "given"
    assert section_detail_ownership(_PLAN, section_id="headline") is None
    assert section_detail_ownership(_PLAN, section_id="ey_bullets", locked_lines=()) == {"section_id": "ey_bullets", "reserved_details": []}
    summary = section_detail_ownership(_PLAN, section_id="executive_summary", locked_lines=())
    assert summary == {**decide_detail_ownership(_PLAN)["executive_summary"], "locked_copy_status": "given"}


@pytest.mark.parametrize("section_id", ["executive_summary", "slalom_bullets", "unify_bullets"])
def test_prompt_block_and_gate_name_the_same_details(section_id: str) -> None:
    section_plan = {DETAIL_OWNERSHIP_KEY: decide_detail_ownership(_PLAN)[section_id]}
    labels = [row["label"] for row in section_plan[DETAIL_OWNERSHIP_KEY]["reserved_details"]]
    block = reserved_details_prompt_block(section_plan)
    expected_gate = EXEC_SUMMARY_RESERVED_DETAIL_GATE_ID if section_id == "executive_summary" else ROLE_SECTION_RESERVED_DETAIL_GATE_ID

    assert labels and all(f'"{label}"' in block for label in labels)
    for label in labels:
        stating = f"Delivered the program with {label.replace(' (', ' ').rstrip(')')}."
        gate = reserved_detail_gates(stating, section_plan)[0]
        assert gate["gate_id"] == expected_gate
        assert gate["pass"] is False and f'"{label}"' in gate["failure_reason"]
    assert reserved_detail_gates("Delivered the program on schedule.", section_plan)[0]["pass"] is True


def test_slicer_emits_detail_ownership_for_summary_and_role_slices() -> None:
    from pathlib import Path

    from apps_rg.runtime.c0.resume_graph_allocation import (
        ALL_CLAIM_BEARING_SECTIONS,
        build_whole_resume_graph_allocation,
        slice_section_plan_for_allocation,
    )

    bundle = build_whole_resume_graph_allocation(
        repo_root=Path(__file__).resolve().parents[5],
        target_role="Chief AI Officer",
        jd_text="Enterprise AI platform leadership for a regulated bank: model risk, agentic AI, governed data.",
    )
    plan = bundle["allocation_plan"]
    decided = decide_detail_ownership(plan, locked_lines=locked_copy_lines())
    for section_id in ALL_CLAIM_BEARING_SECTIONS:
        sliced = slice_section_plan_for_allocation(
            section_plan=bundle["section_plans"][section_id],
            allocation_plan=plan,
            final_evidence_contract=bundle["section_final_evidence_contracts"][section_id],
            section_id=section_id,
        )
        if section_id == "headline":
            assert DETAIL_OWNERSHIP_KEY not in sliced
            continue
        if section_id == "competencies":
            assert sliced[DETAIL_OWNERSHIP_KEY] == {
                **decide_competencies_detail_ownership(plan, locked_lines=locked_copy_lines()),
                "locked_copy_status": "loaded",
            }
            continue
        expected = decided.get(section_id) or {"section_id": section_id, "reserved_details": []}
        if section_id == "executive_summary":
            expected = {**expected, "locked_copy_status": "loaded"}
        assert sliced[DETAIL_OWNERSHIP_KEY] == expected
