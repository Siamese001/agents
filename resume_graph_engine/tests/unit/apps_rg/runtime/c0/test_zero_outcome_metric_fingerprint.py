"""apps-test-model: LAW. Absolute zero outcomes join the cross-section metric fingerprint.

"zero workstreams escalated as off track" carries no digits, so the numeric fingerprint left it empty and two
visible sections (an executive summary claim restating its role episode's outcome and a bullet
metric) could both surface it; the whole-resume coherence panel fails that as a metric echo.
"""
from __future__ import annotations

from typing import Any

from apps_rg.runtime.c0.allocation.candidate_normalization import _normalize_candidate
from apps_rg.runtime.c0.allocation.contracts_and_validation import _slot_from_row
from apps_rg.runtime.c0.allocation.solver import allocate_candidate_sets
from apps_rg.runtime.quality.rare_term_lexicon import RareTermLexicon, extract_zero_outcomes


def test_zero_outcomes_normalize_spaced_and_hyphenated_forms() -> None:
    assert extract_zero_outcomes("delivered with zero workstreams escalated as off track") == ("workstreams escalated",)
    assert extract_zero_outcomes("11 workstreams with zero workstreams escalated as off track across transitions") == ("workstreams escalated",)
    assert extract_zero_outcomes("7 zero-rollback AWS migration waves") == ("rollback",)
    assert extract_zero_outcomes("zero silent data corruption") == ("silent data",)
    assert extract_zero_outcomes("zero across the board") == ()
    assert extract_zero_outcomes("no absolute outcome here") == ()


def test_metric_fingerprint_collides_on_shared_zero_outcome_only() -> None:
    lex = RareTermLexicon.from_default_fact_inventory()
    a = lex.extract_metric_fingerprint("utility modernization charters delivered with zero workstreams escalated as off track")
    b = lex.extract_metric_fingerprint("multi-SOW utility portfolio with zero workstreams escalated as off track")
    c = lex.extract_metric_fingerprint("cutovers completed with zero silent data corruption")
    assert "zero:workstreams escalated" in a & b
    assert not ({t for t in a if t.startswith("zero:")} & c)


def _row(section: str, slot_id: str, skill: str, root: str, *, metric_text: str = "", outcome: str = "") -> dict[str, Any]:
    return {
        "candidate_id": f"c:{slot_id}:{skill}",
        "section_id": section,
        "claim_unit_id": slot_id,
        "skill_id": skill,
        "fact_id": f"fact_{skill}",
        "metric_outcome_id": f"m_{skill}" if metric_text else "",
        "metric_text": metric_text,
        "root_id": root,
        "root_claim_outcome": outcome,
        "authority_pass": True,
        "proof_strength_raw": 1.0,
        "target_alignment_score": 1.0,
        "path_confidence_raw": 1.0,
        "source_independence_score": 1.0,
        "employer_lane": "slalom",
        "source_family": "slalom",
        "graph_path_ids": [f"root:{root}"],
        "edge_ids": [f"edge:{root}:{skill}"],
        "citation_refs": [f"fact_{skill}"],
    }


def test_summary_claims_its_root_outcome_zero_tokens_but_bullets_use_metric_only() -> None:
    summary = _slot_from_row({"slot_id": "executive_summary:claim:02", "section_id": "executive_summary"})
    bullet = _slot_from_row({"slot_id": "slalom_bullets:bul_slalom_004", "section_id": "slalom_bullets"})
    outcome = "Stewarded $25M+ portfolio with zero workstreams escalated as off track across quarterly transitions"
    s_row, _ = _normalize_candidate(_row("executive_summary", summary.slot_id, "s1", "reb_a", outcome=outcome), slot=summary)
    b_row, _ = _normalize_candidate(_row("slalom_bullets", bullet.slot_id, "b1", "reb_b", outcome=outcome), slot=bullet)
    assert "zero:workstreams escalated" in s_row["metric_fingerprint_tokens"]
    assert "zero:workstreams escalated" not in b_row["metric_fingerprint_tokens"]


def test_allocator_never_surfaces_the_same_zero_outcome_in_two_visible_sections() -> None:
    summary_slot = "executive_summary:claim:01"
    bullet_slot = "slalom_bullets:bul_slalom_001"
    slots = [
        {"slot_id": summary_slot, "section_id": "executive_summary", "metric_required": False},
        {"slot_id": bullet_slot, "section_id": "slalom_bullets", "metric_required": False},
    ]
    candidates = {
        summary_slot: [
            _row("executive_summary", summary_slot, "lead", "reb_lead",
                 outcome="Led 11 workstreams with zero workstreams escalated as off track across quarterly transitions"),
        ],
        bullet_slot: [
            {**_row("slalom_bullets", bullet_slot, "deliver", "reb_deliver",
                    metric_text="client charters delivered with zero workstreams escalated as off track"), "target_alignment_score": 9.0},
            _row("slalom_bullets", bullet_slot, "graph", "reb_graph", metric_text="3,500+ governed entities"),
        ],
    }
    plan = allocate_candidate_sets(
        candidate_sets=candidates, slot_specs=slots, graph_digest="g" * 64, policy_digest="p" * 64,
        max_fact_reuse=3, max_source_family_share=1.0,
    )
    chosen = {a["claim_unit_id"]: a["skill_id"] for a in plan["assignments"]}
    assert chosen[summary_slot] == "lead"
    # The higher-aligned bullet would echo the summary's zero outcome, so the allocator picks the other.
    assert chosen[bullet_slot] == "graph"
