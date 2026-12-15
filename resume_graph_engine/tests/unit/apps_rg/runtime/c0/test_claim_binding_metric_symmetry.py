"""The claim binder reads rendered claims and their allocated verified text with one metric recognizer."""

from __future__ import annotations

import pytest

from apps_rg.runtime.c0.resume_graph_claim_binding import (
    validate_claim_rows_against_resume_graph_allocation,
)
from apps_rg.runtime.contracts.metric_lexical_primitives import (
    extract_exact_metric_value_unit,
    extract_exact_metric_value_units,
)

_VERIFIED_OUTCOME = (
    "Eliminated post-meeting commitment loss across a 50-user account team, delivering "
    "sub-250ms real-time guidance and 0% silent signal loss over 14TB of recordings, "
    "cutting p95 latency from 1,200ms and saving $500 K a year."
)


def _plan() -> dict:
    return {
        "allocation_plan_digest": "digest-1",
        "assignments": [
            {
                "section_id": "acme_bullets",
                "claim_unit_id": "acme_bullets:bul_acme_004",
                "root_id": "reb_acme_copilot",
                "fact_id": "fact_acme_008",
                "skill_id": "skill_runtime_design",
                "metric_outcome_id": "",
                "metric_value": "",
                "metric_unit": "",
                "root_claim_outcome": _VERIFIED_OUTCOME,
                "citation_refs": ["fact_acme_008"],
            }
        ],
    }


def _failures(text: str) -> list[str]:
    claim = {"claim_text": text, "bullet_id": "bul_acme_004", "source_fact_ids": ["bul_acme_004"]}
    return validate_claim_rows_against_resume_graph_allocation(
        section_id="acme_bullets", claim_rows=[claim], selected_fact_plan=_plan()
    )


def test_all_pairs_reads_every_pattern_and_match() -> None:
    pairs = extract_exact_metric_value_units("sub-250ms guidance, 0% loss, $5M saved and 12 engineers led")
    assert pairs == {("250", "LATENCY_MS"), ("0", "PERCENT"), ("5", "USD_M"), ("12", "COUNT_ENGINEERS")}
    # The single-pair reader keeps its first-pattern answer.
    assert extract_exact_metric_value_unit("sub-250ms guidance and 0% loss") == ("0", "PERCENT")


@pytest.mark.parametrize(
    ("text", "pair"),
    [
        ("$500k program", ("500", "USD_K")),
        ("$500 K program", ("500", "USD_K")),
        ("$2B portfolio", ("2", "USD_B")),
        ("1,200ms p95", ("1200", "LATENCY_MS")),
        ("1,200 records", ("1200", "COUNT_RECORDS")),
        ("14TB migrated", ("14", "DATA_VOLUME_TB")),
        ("14 GB migrated", ("14", "DATA_VOLUME_GB")),
    ],
)
def test_units_and_whole_numbers(text: str, pair: tuple[str, str]) -> None:
    assert extract_exact_metric_value_unit(text) == pair


@pytest.mark.parametrize(
    "text",
    [
        "Deployed a privacy-isolated advisory copilot with sub-250ms guidance for a 50-user account team.",
        "Delivered sub-250ms guidance and 0% silent signal loss for the account team.",
        "Cut p95 latency from 1,200ms while saving $500 K a year.",
    ],
)
def test_verified_metrics_bind(text: str) -> None:
    assert _failures(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "Deployed a privacy-isolated advisory copilot with sub-400ms guidance.",
        # An unverified figure after a verified one is still checked.
        "Delivered 0% silent signal loss and 900ms guidance for the account team.",
        "Delivered sub-250ms guidance over 9TB of recordings.",
        # Not the tail of the verified 1,200ms, and not 14TB read as 14GB.
        "Cut p95 latency to 200ms.",
        "Processed 14GB of recordings.",
    ],
)
def test_unverified_metrics_fail(text: str) -> None:
    assert "claim_1:rendered_metric_exact_value_unit_binding_failed" in _failures(text)
