"""One held-figure rule for the IBM producers and the check that judges their plan (W5 re-attack NEW-2, ADV4-6).

The allocator and the IBM lane used to filter metrics with HOLD_METRIC_TEXT_RE (the executive-summary
scrub) and a literal foreign-metric list, while the pre-drafting plan check and the IBM X2 gates used
scan_ibm_held_figures. "50% faster partner onboarding", "$15 million ...", "15M incremental ..." and
"30 percent ..." passed the producer filter and failed the check (probe
~/.local/state/resume-hardening/w5/attack/probes/new2_plan_check.py). Both sides now decide with
``planned_ibm_held_figures``; the parallel lists are gone.
"""
from __future__ import annotations

from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.slot_candidates import (
    _candidate_sets_from_section_plans,
    slot_may_offer_metric,
)
from apps_rg.runtime.contracts import metric_lexical_primitives as mlp
from apps_rg.runtime.model_free_preflight.contracts import FAIL, PASS, RowSink
from apps_rg.runtime.model_free_preflight.plan_replay import (
    IBM_HOLD_GATE_BY_SECTION,
    check_planned_held_figures,
)

# The four metric texts the NEW-2 probe planted into an IBM row of run 42's frozen plan.
PROBE_TEXTS = (
    "50% faster partner onboarding",
    "$15 million in incremental alliance revenue",
    "15M incremental revenue",
    "30 percent lower run cost",
)
ACCEPTED_TEXTS = (
    "20% joint revenue growth",
    "$30M cloud and AI transformation portfolio",
    "150% pipeline growth",
    "99.9% production uptime",
)


def _plan_check_status(section: str, unit: str, text: str) -> str:
    sink = RowSink("t")
    check_planned_held_figures(
        sink, "live_plan", section, [{"section_id": section, "claim_unit_id": unit, "metric_text": text}]
    )
    (row,) = sink.rows
    return row.status


@pytest.mark.parametrize("section,unit", [("ibm_bullets", "ibm_bullets:bul_ibm_002"), ("ibm_narrative", "ibm_narrative:claim:01")])
@pytest.mark.parametrize("text", PROBE_TEXTS)
def test_probe_metrics_the_check_rejects_are_never_offered(section: str, unit: str, text: str) -> None:
    assert _plan_check_status(section, unit, text) == FAIL
    assert slot_may_offer_metric(section, unit, text) is False


@pytest.mark.parametrize("text", ACCEPTED_TEXTS)
def test_metrics_the_check_accepts_stay_offerable(text: str) -> None:
    for section, unit in (("ibm_bullets", "ibm_bullets:bul_ibm_001"), ("ibm_narrative", "ibm_narrative:claim:01")):
        assert _plan_check_status(section, unit, text) == PASS
        assert slot_may_offer_metric(section, unit, text) is True


def test_other_sections_are_not_filtered_by_the_ibm_hold() -> None:
    for text in PROBE_TEXTS:
        assert slot_may_offer_metric("unify_bullets", "unify_bullets:bul_unify_001", text) is True


def test_producer_sections_are_the_sections_the_check_scans() -> None:
    assert tuple(IBM_HOLD_GATE_BY_SECTION) == mlp.IBM_HELD_FIGURE_SECTIONS


def test_the_parallel_hold_lists_are_retired() -> None:
    assert not hasattr(mlp, "HOLD_METRIC_TEXT_RE")
    assert not hasattr(mlp, "IBM_FOREIGN_METRIC_SCRUB_RE")
    assert not hasattr(mlp, "section_allows_hold_metric_scrub")
    # The executive summary holds the same figures minus the IBM-section-only 50%, from the same tuples.
    assert set(mlp.held_figures_for_section("executive_summary")) == set(mlp.ibm_section_held_figures()) - {"50%"}


def _ibm_plan(metrics: list[tuple[str, str]]) -> dict[str, Any]:
    root = "reb_ibm_aws_alliance_partner_cosell_gtm"
    rows: list[dict[str, Any]] = [
        {
            "candidate_id": root,
            "candidate_type": "role_episode_root",
            "candidate_path_id": f"root:{root}",
            "root_id": root,
            "employer_lane": "ibm",
            "authority_pass": True,
        },
        {
            "candidate_id": "skill_partner_hyperscaler_cosell",
            "candidate_type": "leaf_skill",
            "candidate_path_id": f"root:{root}/skill:s1",
            "root_id": root,
            "authority_pass": True,
            "skill_label": "Hyperscaler Co-Sell",
        },
        {
            "candidate_id": "exp_ibm_001",
            "candidate_type": "source_fact",
            "candidate_path_id": f"root:{root}/fact:f1",
            "root_id": root,
            "authority_pass": True,
        },
    ]
    for metric_id, text in metrics:
        rows.append(
            {
                "candidate_id": metric_id,
                "candidate_type": "metric_outcome",
                "candidate_path_id": f"root:{root}/metric:{metric_id}",
                "root_id": root,
                "authority_pass": True,
                "approved": True,
                "metric": text,
                "section_eligibility": ["ibm_bullets"],
            }
        )
    return {"ibm_bullets": {"target_role_profile": "svp_agentic_engineering", "graph_candidate_decision_ledger": rows}}


def test_allocator_never_offers_an_ibm_slot_a_held_metric() -> None:
    metrics = [(f"metric_held_{i}", text) for i, text in enumerate(PROBE_TEXTS)] + [("metric_ok", "20% joint revenue growth")]
    cands = _candidate_sets_from_section_plans(
        _ibm_plan(metrics),
        [
            {
                "slot_id": "ibm_bullets:bul_ibm_002",
                "section_id": "ibm_bullets",
                "metric_required": True,
                "employer_lane": "ibm",
            }
        ],
    )
    offered = {str(r.get("metric_outcome_id") or "") for r in cands["ibm_bullets:bul_ibm_002"]}
    assert offered == {"metric_ok"}


def test_mock_path_hold_strip_uses_the_gate_predicate() -> None:
    from apps_rg.runtime.sections.ibm_bullets.metric_repairs import demote_hold_metrics

    parsed = {
        "bullets": [
            {"bullet_id": "bul_ibm_003", "bullet_text": "Cut partner onboarding time by 50% across regulated banks.", "metric_raw": "50%", "has_metric": True},
            {"bullet_id": "bul_ibm_004", "bullet_text": "Grew alliance revenue by $15 million across hyperscalers.", "metric_raw": "", "has_metric": False},
        ]
    }
    demote_hold_metrics(parsed)
    for bullet in parsed["bullets"]:
        assert mlp.scan_ibm_held_figures(bullet["bullet_text"]) == []
    assert parsed["bullets"][0]["metric_raw"] == ""
