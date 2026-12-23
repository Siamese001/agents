"""The coherence judge is handed verified proof for every figure a section draft states.

Live OpenAI CLI rehearsal on run 44 (a7df330a02c9): the coherence packet lacked Unify's "18
architecture violation patterns" (the plan fact row held it only in its proof text, which the prompt
dropped) and every IBM bullet figure ($10M, 20%, $1B, BCBS 239, 99.9%): the IBM plans carry no fact
rows. The packet now carries, per section, the verified sentence stating each figure, read from the
section's plan fact rows and the metric nodes and role-episode bundles it cites.
"""
from __future__ import annotations

import json

from apps_rg.runtime.assembly.coherence_figure_evidence import (
    coherence_packet_unbacked_figures,
    figure_keys,
    section_figure_evidence,
)
from apps_rg.runtime.assembly.coherence_prompt_compact import compact_evidence_packet_for_prompt
from apps_rg.runtime.assembly.full_resume_llm_coherence import build_full_resume_evidence_packet

UNIFY_CLAIM = (
    "Built a dependency-graph intelligence accelerator mapping 120+ service dependencies and gated 18 "
    "architecture violation patterns pre-merge."
)
UNIFY_FACT = {
    "fact_id": "bul_unify_004",
    "claim_text": "Built a dependency-graph intelligence accelerator mapping 120+ service dependencies",
    "bullet_proof_text": (
        "Improved architecture visibility and refactor blast-radius control across 120+ service dependencies "
        "with 18 architecture violation patterns gated pre-merge"
    ),
}
IBM_CLAIM = (
    "Led AWS modernization for bank and insurer workloads with BCBS 239-aligned reference architectures that "
    "sustained 99.9% production uptime."
)
IBM_METRIC = "metric_ibm_regulated_reference_architecture_reuse"


def _final_resume() -> dict:
    return {
        "sections": [
            {
                "section_id": "unify_bullets",
                "l2_output_snapshot": {
                    "claim_ledger": [{"claim_text": UNIFY_CLAIM, "source_fact_ids": ["bul_unify_004"]}],
                    "selected_fact_plan": {"facts": [UNIFY_FACT]},
                },
            },
            {
                "section_id": "ibm_bullets",
                "l2_output_snapshot": {
                    # Run 44's IBM bullet ledger cites the slot and a slot-local metric id, never the
                    # approved metric node; its plan is keyed by slot with no fact rows.
                    "claim_ledger": [{"claim_text": IBM_CLAIM, "source_fact_ids": ["bul_ibm_005", "bul_ibm_005_metric_8682fc06"]}],
                    "selected_fact_plan": {
                        "bul_ibm_005": {
                            "fact_ids": ["bul_ibm_005", IBM_METRIC],
                            "metric_outcome_ids": [IBM_METRIC],
                            "role_episode_bundle_id": "reb_ibm_aws_modernization_architecture",
                        }
                    },
                },
            },
        ]
    }


def test_every_stated_figure_reaches_the_prompt_packet() -> None:
    packet = build_full_resume_evidence_packet(_final_resume())
    prompt = compact_evidence_packet_for_prompt(packet)
    sent = json.dumps(prompt, ensure_ascii=False)
    assert "18 architecture violation patterns" in sent
    assert "99.9% production uptime" in sent and "BCBS 239" in sent
    assert coherence_packet_unbacked_figures(packet, prompt) == {}
    for section in packet["sections"]:
        assert "unbacked_figures" not in section, section["section_id"]


def test_the_completeness_check_names_a_figure_the_packet_never_states() -> None:
    packet = build_full_resume_evidence_packet(_final_resume())
    prompt = compact_evidence_packet_for_prompt(packet)
    for section in prompt["sections"]:
        section.pop("figure_evidence", None)
        section.pop("verified_statements", None)
    gaps = coherence_packet_unbacked_figures(packet, prompt)
    assert "18" in gaps["unify_bullets"]
    assert {"239", "99.9%"} <= set(gaps["ibm_bullets"])


def test_a_figure_no_verified_text_states_is_reported_not_invented() -> None:
    snapshot = {"claim_ledger": [], "selected_fact_plan": {"facts": [UNIFY_FACT]}}
    rows, unbacked = section_figure_evidence(snapshot, ["Cut cycle time by 45%."], {}, find_bundle=lambda _bid: None)
    assert rows == [] and unbacked == ["45%"]


def test_figure_keys_normalize_money_percent_and_counts() -> None:
    assert figure_keys("$5M ACV, 99.9% uptime, 18 patterns, a 20-member team, $1 billion, in 2019") == [
        "$5m", "99.9%", "18", "20", "$1b",
    ]
