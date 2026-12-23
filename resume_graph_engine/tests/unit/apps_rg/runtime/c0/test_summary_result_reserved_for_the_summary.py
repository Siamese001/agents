"""apps-test-model: LAW. A result the summary tells is the summary's, figure and words alike.

12/23: the summary told the 40% faster submissions, and the Unify bullet on the same role episode, told only that
the figure was taken, repeated the result in the summary's words ("that automated compliance reviews").
"""
from __future__ import annotations

from typing import Any

from apps_rg.runtime.c0.allocation.detail_ownership import section_detail_ownership
from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
    RESERVED_RESULTS_KEY,
    reserved_details_prompt_block,
    slot_business_outcome,
    slot_own_intent,
    slot_own_signals,
)

ROOT = "reb_acme_controls"
SUMMARY_RESULT = "40% faster permit submissions via document intelligence"
OUTCOME = "Deployed document intelligence to automate permit reviews and accelerate submissions by 40%."
OWN = "35% fewer findings across depot rollouts"


def _row(section: str, unit: str, metric_id: str, metric: str, root: str = ROOT) -> dict[str, Any]:
    return {
        "section_id": section, "claim_unit_id": f"{section}:{unit}", "root_id": root, "metric_outcome_id": metric_id,
        "metric_text": metric, "bullet_proof_text": metric, "root_claim_text": "Set up depot controls and permit checks",
        "root_claim_outcome": OUTCOME, "metric_fingerprint_tokens": [f"num:{m}" for m in metric.split()[:1]],
    }


def _ownership(*bullets: dict[str, Any]) -> dict[str, Any]:
    plan = {"assignments": [_row("executive_summary", "claim:01", "m_submissions", SUMMARY_RESULT), *bullets]}
    return section_detail_ownership(plan, section_id="acme_bullets", locked_lines=()) or {}


def test_the_bullet_leaves_the_whole_result_and_tells_its_own() -> None:
    ownership = _ownership(_row("acme_bullets", "bul_acme_006", "m_findings", OWN))
    (entry,) = ownership[RESERVED_RESULTS_KEY]
    assert entry["claim_unit_ids"] == ["bul_acme_006"] and entry["own_result"] == OWN
    assert entry["statements"] == [SUMMARY_RESULT, OUTCOME]

    plan = {"detail_ownership": ownership}
    block = reserved_details_prompt_block(plan)
    assert "neither with its figure nor in words alone" in block
    assert OUTCOME in block and f'its own result is "{OWN}"' in block
    # The slot no longer offers the summary's result as its role episode's outcome.
    assert slot_business_outcome(plan, ROOT, OUTCOME) == OWN
    assert slot_business_outcome(plan, "reb_other", OUTCOME) == OUTCOME
    assert slot_own_intent(plan, ROOT, "Frame as leadership; 35% fewer findings and 40% faster permits allowed") == "Frame as leadership"
    signals = ["Automated permit reviews and submissions using document intelligence", "Depot controls and rollout checkpoints that cut findings"]
    assert slot_own_signals(plan, ROOT, signals) == signals[1:]
    assert slot_own_signals(plan, "reb_other", signals) == signals


def test_nothing_is_reserved_without_a_different_result_of_the_same_work() -> None:
    same_result = _row("acme_bullets", "bul_acme_006", "m_submissions", SUMMARY_RESULT)
    other_work = _row("acme_bullets", "bul_acme_001", "m_findings", OWN, root="reb_acme_other")
    no_result = {**_row("acme_bullets", "bul_acme_002", "", ""), "bullet_proof_text": ""}
    for row in (same_result, other_work, no_result):
        ownership = _ownership(row)
        assert RESERVED_RESULTS_KEY not in ownership
        assert "RESULTS_TOLD_BY" not in reserved_details_prompt_block({"detail_ownership": ownership})
