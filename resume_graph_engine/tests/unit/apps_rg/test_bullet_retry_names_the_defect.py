"""apps-test-model: LAW. A bullet section's second draft is told which slot failed, which check refused it and what was missing.

The recovery draft got the first prompt again, unchanged, and repeated the mistake (bul_slalom_004, 12/23/2026).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from apps_rg.runtime.judges.bullet_pool_claude_selector import PoolSelectionResult
from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_rg.runtime.reasoning import bullet_lane_generation as generation
from apps_rg.runtime.reasoning.employment_bullet_pool import EMPLOYMENT_BULLET_LANES, REQUIRED_BULLET_IDS

_GOOD = "Built a retrieval service on AWS Bedrock that cut review time by {n}%."
_BASE = [{"role": "system", "content": "rules"}, {"role": "user", "content": "first prompt"}]
# Every section whose drafts are asked for again. Ernst & Young and early career bullets are drafted once.
_LANES = {lane: len(REQUIRED_BULLET_IDS[lane]) for lane in EMPLOYMENT_BULLET_LANES}


def _drafts_sent(section_lane: str, bullets: list[dict[str, Any]], selector: Any, tmp_path: Path, *, raw: str = "") -> list[str]:
    """The prompts of every draft, first to last. The provider and the selector's model are stand-ins; the filters are real."""
    ids = tuple(b["bullet_id"] for b in bullets)
    sent: list[str] = []

    def provider(_profile: Any, payload: dict[str, Any], **_: Any) -> ProviderResult:
        sent.append("\n".join(str(m["content"]) for m in payload["messages"]))
        return ProviderResult(
            provider_requested="external_claude", provider_attempted=True, provider_available=True, exact_provider_error=None,
            runtime_generation_status="REAL_LLM", model="m", provider_response={},
            raw_model_output=raw or json.dumps({"bullets": bullets, "claim_ledger": []}),
        )  # fmt: skip

    def parse(text: str) -> tuple[dict[str, Any] | None, str]:
        try:
            return json.loads(text), ""
        except json.JSONDecodeError as exc:
            return None, f"json: {exc.msg}"

    with (
        patch("apps_rg.runtime.reasoning.bullet_lane_self_consistency.call_section_model_provider", side_effect=provider),
        patch.object(generation, "run_claude_bullet_pool_selection", side_effect=selector),
    ):
        generation.generate_bullet_lane_with_sc_and_claude(
            section_lane=section_lane, slot_kind="bullets", provider_payload={"model": "m", "messages": list(_BASE)},
            parse_model_json=parse, normalize_parsed=lambda p: p, artifact_dir=tmp_path, required_bullet_ids=ids,
            targeting_context={"allowed_fact_ids": list(ids), "selector_requires_valid_candidates": True},
            judge_mode="blocked_if_unavailable", use_sc_path=True,
        )  # fmt: skip
    return sent


def _selects(rows: list[dict[str, Any]], bullets: list[dict[str, Any]]) -> Any:
    kept = [b for b in bullets if b["bullet_id"] in {r["bullet_id"] for r in rows if r["passes"]}]
    return lambda **_: PoolSelectionResult(
        merged_parsed={"bullets": kept, "claim_ledger": []}, selections=rows, judge_output=None, selection_mode="test", source_path_by_slot={}
    )


def _section(section_lane: str) -> list[dict[str, Any]]:
    stem = section_lane.removesuffix("_bullets")
    return [
        {"bullet_id": f"bul_{stem}_{n:03d}", "bullet_text": _GOOD.format(n=n + 10), "source_fact_ids": [f"bul_{stem}_{n:03d}"]}
        for n in range(1, _LANES[section_lane] + 1)
    ]


@pytest.mark.parametrize("section_lane", sorted(_LANES))
def test_every_retry_names_the_slot_the_failed_check_and_what_was_missing(section_lane: str, tmp_path: Path) -> None:
    bullets = _section(section_lane)
    slot = bullets[-1]["bullet_id"]
    bullets[-1]["bullet_text"] = "Architected agent orchestration on LangGraph and AWS Bedrock with typed handoff contracts."
    rows = [{"bullet_id": b["bullet_id"], "path_index": 0, "score": 0.95, "passes": True, "rationale": "fine"} for b in bullets[:-1]]
    sent = _drafts_sent(section_lane, bullets, _selects(rows, bullets), tmp_path)
    first = [p for p in sent if "RETRY:" not in p]
    retries = sent[len(first) :]
    assert retries and all("first prompt" in p for p in sent)
    for prompt in retries:
        note = prompt[prompt.index("RETRY:") :]
        assert slot in note and bullets[-1]["bullet_text"] in note
        assert "experience_bullet_evidence_density_required" in note and "missing=['business_or_delivery_outcome']" in note
        assert bullets[0]["bullet_id"] not in note  # a slot with a winner is not named


def test_a_retry_names_a_bad_source_a_low_selector_score_and_an_absent_slot(tmp_path: Path) -> None:
    bullets = _section("slalom_bullets")
    bullets[0]["source_fact_ids"] = ["fact_of_another_job"]
    rows = [
        {"bullet_id": "bul_slalom_002", "path_index": 0, "score": 0.4, "passes": False, "rationale": "names no client"},
        {"bullet_id": "bul_slalom_003", "path_index": 0, "score": 0.95, "passes": True, "rationale": "fine"},
        {"bullet_id": "bul_slalom_004", "path_index": None, "score": 0, "passes": False, "rationale": "nothing supplied"},
    ]
    note = _drafts_sent("slalom_bullets", bullets, _selects(rows, bullets), tmp_path)[-1]
    assert "bul_slalom_001: source_fact_id_not_allowed: ['fact_of_another_job']" in note
    assert "bul_slalom_002: the selector scored it 0.4: names no client" in note
    assert "bul_slalom_004: no draft of this slot was selected" in note


def test_a_retry_never_hands_a_held_figure_back_to_the_writer(tmp_path: Path) -> None:
    from apps_rg.runtime.contracts.metric_lexical_primitives import IBM_HELD_FIGURE_PLACEHOLDER

    bullets = _section("ibm_bullets")
    draft = "Led a program on AWS Bedrock that closed $15M in work, cut cost by 30% and kept 99.9% uptime."
    bullets[0]["bullet_text"] = draft
    rows = [
        {"bullet_id": b["bullet_id"], "path_index": 0, "score": 0.4, "passes": False, "rationale": why}
        for b, why in zip(bullets, ["the 30% and $15M have no source", "names no client", "", "", ""], strict=True)
    ]
    note = _drafts_sent("ibm_bullets", bullets, _selects(rows, bullets), tmp_path)[-1]
    first, second = note[note.index("- bul_ibm_001:") :].split("- bul_ibm_002:")[:2]
    assert "$15M" not in note and "30%" not in note
    assert first.count(IBM_HELD_FIGURE_PLACEHOLDER) >= 5 and "99.9% uptime" in first
    assert "used a held figure" in first and "state no held figure" in first
    assert "used a held figure" not in second.split("- bul_ibm_003:")[0]
    # Another employer's own figure is not held: its retry shows the draft as written.
    other = _section("slalom_bullets")
    other[0]["bullet_text"] = draft
    rows = [{"bullet_id": "bul_slalom_001", "path_index": 0, "score": 0.4, "passes": False, "rationale": "too long"}]
    note = _drafts_sent("slalom_bullets", other, _selects(rows, other), tmp_path)[-1]
    assert draft in note and "used a held figure" not in note


def test_a_retry_after_an_unreadable_draft_says_so(tmp_path: Path) -> None:
    note = _drafts_sent("slalom_bullets", _section("slalom_bullets"), _selects([], []), tmp_path, raw="{not json")[-1]
    assert "a draft could not be read as JSON: json:" in note
    assert "bul_slalom_001: the draft held no bullet for this slot" in note
