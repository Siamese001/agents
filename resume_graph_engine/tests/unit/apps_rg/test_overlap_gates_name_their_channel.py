"""ADV3-5: overlap gates once named for cosine name the channel that failed them.

The role-episode "cosine" gates (and their IBM, Unify and executive summary siblings) pass and fail on
the whole overlap report. Live runs recorded them failing on a shared narrative/bullet opener or on a
repeated figure, never on a cosine; the writer and the reports were told "cosine". Today each such gate
is an ``..._overlap`` gate whose detail names its failing channel(s), the thresholds are unchanged, and
saved runs map the retired ids through ``contracts/x2_gate_ids``.
"""

from __future__ import annotations

from apps_rg.runtime.contracts.writer_limits_ssot import narrative_bullet_cosine_max, within_section_cosine_max
from apps_rg.runtime.contracts.x2_gate_ids import (
    canonical_gate_id,
    narrative_bullet_overlap_gate_id,
    within_section_bullet_overlap_gate_id,
)
from apps_rg.runtime.quality.overlap_engine import evaluate_narrative_section_overlap, overlap_channel
from apps_rg.runtime.sections.role_episode.lane_generation import failing_overlap_channels, overlap_rewrite_hint
from apps_rg.runtime.sections.role_episode_lane import run_slalom_bullets_x2_gates, run_slalom_narrative_x2_gates
from apps_rg.runtime.validators.narrative_quality_x2 import check_narrative_bullet_cosine_similarity

_COMPANION = (
    "- bul_slalom_001: Directed cloud migration for twelve regional carriers onto governed AWS landing zones.\n"
    "- bul_slalom_002: Built evaluation harnesses for claims triage models across underwriting teams."
)


def _narrative_gates(sentence: str) -> dict[str, dict]:
    gates = run_slalom_narrative_x2_gates(
        l2={"narrative_sentence": sentence, "companion_bullet_texts": _COMPANION, "claim_ledger": []},
        allowed=["bul_slalom_001", "bul_slalom_002"],
        runtime_generation_status="REAL_LLM",
    )
    return {str(g["gate_id"]): g for g in gates}


def test_a_shared_opener_is_named_as_such_not_as_cosine() -> None:
    # Same opening verb as bul_slalom_001, no shared vocabulary or figure: only the opener channel fails.
    gates = _narrative_gates(
        "Directed a practice of forty consultants advising insurers on responsible generative AI adoption and policy."
    )
    gid = narrative_bullet_overlap_gate_id("slalom_narrative")
    assert gid == "x2_slalom_narrative_narrative_bullet_overlap"
    assert "x2_slalom_narrative_narrative_bullet_cosine_similarity" not in gates
    gate = gates[gid]
    assert gate["pass"] is False
    assert gate["observed_value"]["failing_channels"] == ["shared_opener"]
    assert gate["observed_value"]["max_pairwise_content_cosine"] <= gate["observed_value"]["cosine_limit"]
    assert gate["observed_value"]["cosine_limit"] == narrative_bullet_cosine_max()
    assert "failing channel(s): shared_opener" in gate["failure_reason"]
    assert failing_overlap_channels(list(gates.values())) == ("shared_opener",)


def test_the_rewrite_hint_names_the_opener_fix_not_a_cosine_echo() -> None:
    gates = list(_narrative_gates(
        "Directed a practice of forty consultants advising insurers on responsible generative AI adoption and policy."
    ).values())
    hint = overlap_rewrite_hint(gates, ["carriers"], _COMPANION)
    assert "OVERLAP FIX (shared opener)" in hint
    assert "'directed'" in hint
    assert "COSINE ECHO" not in hint
    # With no failed overlap channel the vocabulary guard is kept as before.
    assert "CRITICAL COSINE ECHO FIX" in overlap_rewrite_hint([], ["carriers"], _COMPANION)


def test_a_repeated_figure_is_named_as_such_in_the_bullet_overlap_gate() -> None:
    # Nothing but the figure is shared. The wording is long enough that the figure's weight stays well under the
    # cosine limit when the career data, which sets the word weights, changes.
    bullets = [
        {
            "bullet_id": "bul_slalom_001",
            "bullet_text": (
                "Rebuilt carrier intake workflows on AWS landing zones with event-driven document extraction and "
                "straight-through adjudication, cutting claims cycle time 40% across nine regional insurers, two reinsurers and a mutual cooperative."
            ),
            "source_fact_ids": ["bul_slalom_001"],
        },
        {
            "bullet_id": "bul_slalom_002",
            "bullet_text": (
                "Raised underwriting precision with red-team suites, drift monitors, bias audits and quarterly calibration "
                "reviews for actuarial partners, lifting broker renewal retention 40% within eighteen months of nationwide rollout."
            ),
            "source_fact_ids": ["bul_slalom_002"],
        },
    ]
    gates = run_slalom_bullets_x2_gates(
        l2={"bullets": bullets, "claim_ledger": [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets]},
        allowed=["bul_slalom_001", "bul_slalom_002"],
        runtime_generation_status="REAL_LLM",
    )
    by_id = {str(g["gate_id"]): g for g in gates}
    gate = by_id[within_section_bullet_overlap_gate_id("slalom_bullets")]
    assert gate["pass"] is False
    assert gate["observed_value"]["failing_channels"] == ["repeated_figure"]
    assert gate["observed_value"]["cosine_limit"] == within_section_cosine_max()
    assert "repeated_figure" in gate["failure_reason"]
    assert not any(gid.endswith("_cosine_similarity") for gid in by_id)


def test_channels_cover_every_finding_type_the_engine_emits() -> None:
    assert overlap_channel("NARRATIVE_TO_BULLET_SHARED_OPENER") == "shared_opener"
    assert overlap_channel("REPEATED_NUMBER_UNIT") == "repeated_figure"
    assert overlap_channel("WITHIN_SECTION_IDF_COSINE_EXCEEDED") == "cosine"
    assert overlap_channel("CROSS_SECTION_DENSE_COSINE_EXCEEDED") == "dense_cosine"
    assert overlap_channel("NARRATIVE_TO_BULLET_TRIGRAM_ECHO") == "phrase_echo"
    assert overlap_channel("REPEATED_SIGNATURE_TERM") == "repeated_signature_term"
    report = evaluate_narrative_section_overlap(
        "Directed the cloud practice that grew revenue 40%.",
        ["Directed migration of insurers to AWS, growing revenue 40%."],
        section_id="slalom_narrative",
    )
    assert {"shared_opener", "repeated_figure"} <= set(report.failing_channels())
    assert "failing channel(s):" in report.diagnostic_summary()


def test_a_stricter_caller_cosine_limit_fails_on_the_cosine_channel_with_a_true_reason() -> None:
    narrative = "Advised carrier executives on responsible generative AI adoption across regulated portfolios."
    bullets = ["Advised carrier executives on responsible generative AI adoption policy."]
    result = check_narrative_bullet_cosine_similarity(narrative, bullets, max_pairwise_cosine=0.0)
    assert result.gate_id == "x2_narrative_bullet_overlap"
    assert result.passed is False
    assert "cosine" in result.observed_value["failing_channels"]
    assert "OVERLAP_ENGINE_PASS" not in str(result.failure_reason)


def test_retired_cosine_ids_map_to_the_overlap_ids() -> None:
    assert canonical_gate_id("x2_slalom_narrative_narrative_bullet_cosine_similarity") == narrative_bullet_overlap_gate_id("slalom_narrative")
    assert canonical_gate_id("x2_insurtech_bullets_within_section_bullet_cosine_similarity") == within_section_bullet_overlap_gate_id("insurtech_bullets")
    assert canonical_gate_id("x2_within_section_bullet_cosine_similarity") == "x2_within_section_bullet_overlap"
    assert canonical_gate_id("x2_narrative_bullet_cosine_similarity") == "x2_narrative_bullet_overlap"
    assert canonical_gate_id("x2_exec_summary_bullet_cosine_similarity") == "x2_exec_summary_bullet_overlap"
