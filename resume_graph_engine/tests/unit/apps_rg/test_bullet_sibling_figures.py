"""apps-test-model: LAW. Sibling bullet slots of one section carry distinct display figures.

Run 2186a600ca45 (run 41), slalom_bullets: the allocation handed bul_slalom_001 and bul_slalom_002
stated results that both carried "100%", and the first draft failed the overlap check: "Numeric figure
'100%' repeated 2 times across ['slalom_bullets:B1', 'slalom_bullets:B2'] (cap=1); allocate distinct
outcome figures." The allocation now gives each figure to one slot (with the overlap engine's own figure
normalization), lets a metric whose figure a sibling metric holds fall back to its stated result, and
tells each writer which figures its sibling slots own.
"""
from __future__ import annotations

from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    BULLET_PROOF_BUSINESS_OUTCOME,
    BULLET_PROOF_KIND_KEY,
    BULLET_PROOF_QUANTIFIED_METRIC,
    BULLET_PROOF_TEXT_KEY,
    BULLET_SIBLING_FIGURES_KEY,
    bullet_proof_figures,
    bullet_sibling_figures_rule,
    distinct_sibling_bullet_proofs,
    experience_bullet_mandatory_proof,
)
from apps_rg.runtime.quality.text_units import extract_normalized_number_units

# Run 41's slalom_bullets proofs (stated results for slots 001/002, a quantified metric for 003).
R41_B1_RESULT = (
    "Delivered 100% provenance coverage, 100% citation accuracy, 100% currentness accuracy, 0% orphan-node "
    "drift, and zero silent data corruption"
)
R41_B2_RESULT = (
    "Achieved 100% deterministic gate conformance, 100% citation accuracy, 100% abstention precision, and "
    "100% provenance coverage with zero leakage"
)
R41_B3_METRIC = "99% policy-gate auditability"


def _row(slot: str, *, outcome: str = "", metric: str = "", section: str = "slalom_bullets") -> dict[str, Any]:
    return {
        "section_id": section,
        "claim_unit_id": f"{section}:{slot}",
        "root_claim_outcome": outcome,
        "metric_text": metric,
    }


def _run41_rows() -> list[dict[str, Any]]:
    return [
        _row("bul_slalom_001", outcome=R41_B1_RESULT),
        _row("bul_slalom_002", outcome=R41_B2_RESULT),
        _row("bul_slalom_003", metric=R41_B3_METRIC, outcome="Reached 99% policy-gate auditability and 100% replay coverage"),
        _row("bul_slalom_004", outcome=""),
    ]


def _owned(row: dict[str, Any]) -> dict[str, str]:
    return {r["figure"]: r["claim_unit_id"].rsplit(":", 1)[-1] for r in row[BULLET_SIBLING_FIGURES_KEY]}


def test_proof_figures_use_the_overlap_engines_normalization() -> None:
    for text in (R41_B1_RESULT, "Secured $5M in annual contract value and 3.5x pipeline", R41_B3_METRIC):
        assert bullet_proof_figures(text) == list(dict.fromkeys(extract_normalized_number_units(text)))
    assert bullet_proof_figures(R41_B2_RESULT) == ["100%"]


def test_run_41_slot_002_is_told_slot_001_owns_100_percent() -> None:
    rows = distinct_sibling_bullet_proofs(_run41_rows())
    by_slot = {r["claim_unit_id"].rsplit(":", 1)[-1]: r for r in rows}
    # The proofs themselves stay: both slots only have stated results.
    assert experience_bullet_mandatory_proof(by_slot["bul_slalom_001"]) == (BULLET_PROOF_BUSINESS_OUTCOME, R41_B1_RESULT)
    assert experience_bullet_mandatory_proof(by_slot["bul_slalom_002"]) == (BULLET_PROOF_BUSINESS_OUTCOME, R41_B2_RESULT)
    assert experience_bullet_mandatory_proof(by_slot["bul_slalom_003"]) == (BULLET_PROOF_QUANTIFIED_METRIC, R41_B3_METRIC)
    assert _owned(by_slot["bul_slalom_001"]) == {"99%": "bul_slalom_003"}
    assert _owned(by_slot["bul_slalom_002"]) == {"99%": "bul_slalom_003", "100%": "bul_slalom_001", "0%": "bul_slalom_001"}
    rule = bullet_sibling_figures_rule(by_slot["bul_slalom_002"][BULLET_SIBLING_FIGURES_KEY])
    assert "100% (bul_slalom_001)" in rule
    assert "never write one of them in this bullet" in rule
    assert bullet_sibling_figures_rule([]) == ""


def test_a_metric_whose_figure_a_sibling_metric_holds_falls_back_to_its_stated_result() -> None:
    rows = distinct_sibling_bullet_proofs(
        [
            _row("bul_ibm_001", metric="$10M in annual savings", section="ibm_bullets"),
            _row(
                "bul_ibm_002",
                metric="$10M in recovered revenue",
                outcome="Cut model release time from 6 months to 3 weeks",
                section="ibm_bullets",
            ),
            _row("bul_ibm_003", metric="$10M in avoided losses", section="ibm_bullets"),
        ]
    )
    kinds = [experience_bullet_mandatory_proof(r) for r in rows]
    assert kinds[0] == (BULLET_PROOF_QUANTIFIED_METRIC, "$10M in annual savings")
    assert kinds[1] == (BULLET_PROOF_BUSINESS_OUTCOME, "Cut model release time from 6 months to 3 weeks")
    # No stated result to fall back to: the metric stays, and its writer is told slot 001 owns $10m.
    assert kinds[2] == (BULLET_PROOF_QUANTIFIED_METRIC, "$10M in avoided losses")
    assert _owned(rows[2])["$10m"] == "bul_ibm_001"


def test_the_pass_is_idempotent_and_keeps_row_order() -> None:
    once = distinct_sibling_bullet_proofs(list(reversed(_run41_rows())))
    assert [r["claim_unit_id"] for r in once] == [r["claim_unit_id"] for r in reversed(_run41_rows())]
    assert distinct_sibling_bullet_proofs(once) == once
    # A stale stamp is re-derived from the row itself.
    stale = [dict(r, **{BULLET_PROOF_KIND_KEY: "quantified_metric", BULLET_PROOF_TEXT_KEY: "stale"}) for r in _run41_rows()]
    assert distinct_sibling_bullet_proofs(stale) == distinct_sibling_bullet_proofs(_run41_rows())


def test_the_allocation_finalizer_pass_only_touches_bullet_sections() -> None:
    from apps_rg.runtime.c0.allocation.contracts_and_validation import _sibling_distinct_bullet_proofs

    narrative = {"section_id": "slalom_narrative", "claim_unit_id": "slalom_narrative:n1", "root_claim_outcome": R41_B1_RESULT}
    rows = [narrative, *_run41_rows(), _row("bul_unify_001", outcome=R41_B2_RESULT, section="unify_bullets")]
    out = _sibling_distinct_bullet_proofs(rows)
    assert out[0] == narrative
    assert [r["claim_unit_id"] for r in out] == [r["claim_unit_id"] for r in rows]
    # Sections are separate: the Unify slot owns its own 100% even though a Slalom slot holds one too.
    assert out[-1][BULLET_SIBLING_FIGURES_KEY] == []
    assert _owned(out[2])["100%"] == "bul_slalom_001"


def test_the_role_episode_writer_states_the_sibling_figures_for_its_slot() -> None:
    from apps_rg.runtime.sections.role_episode.prompt_compiler import _allocated_proof_lines, _allocation_proof_entry

    row = distinct_sibling_bullet_proofs(_run41_rows())[1]
    entry = _allocation_proof_entry(row, metric_id_key="metric_outcome_id", metric_text_key="metric_text")
    lines = _allocated_proof_lines(entry, bullet_lane=True)
    assert any(bullet_sibling_figures_rule(row[BULLET_SIBLING_FIGURES_KEY]) in line for line in lines)
    assert not any("SIBLING FIGURES" in line for line in _allocated_proof_lines(entry, bullet_lane=False))
