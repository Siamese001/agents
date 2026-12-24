"""A job intro's writer, its citation check and its judges read one packet, and a refused rewrite is told its own refusal.

One live intro cited its cloud work to a bullet id its judges had no row for, and both refused it as unsupported. The
rewrite that dropped the work was refused by a code check, and the next turn repeated the reviewers' first findings, so
the writer put the work back.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.judges.intro_fact_packet import (
    build_intro_judge_fact_packet,
    companion_source_facts,
    fact_ids_with_text,
    intro_writer_evidence_block,
)
from apps_rg.runtime.judges.judge_evidence_statements import SELECTOR_EVIDENCE_PACKET_KEY, judge_evidence_statements
from apps_rg.runtime.section_repair_ledger import init_ledger
from apps_rg.runtime.sections.role_episode.judge_fact_packet import role_episode_judge_fact_packet
from apps_rg.runtime.sections.role_narrative_v2 import blind_judge_and_loop as loop
from apps_rg.runtime.validators.narrative_quality_x2 import check_narrative_technical_specificity

INTROS = ("unify", "ibm", "slalom", "insurtech")


def _row(fact_id: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"fact_id": fact_id, "role_episode_bundle_id": f"reb_{fact_id}", "claim_text": text, "raw_chunk": text, **extra}


def _packet(employer: str) -> dict[str, Any]:
    plan = {"facts": [_row(f"reb_{employer}_scope", "Led the platform practice for regulated clients.")]}
    bullets = {
        "facts": [
            _row(f"bul_{employer}_001", "Built evaluation gates for claims agents."),
            _row(f"bul_{employer}_002", "Moved reporting onto shared cloud services."),
        ]
    }
    allowed = [f"reb_{employer}_scope", f"bul_{employer}_001", f"bul_{employer}_002", f"bul_{employer}_002_metric_1a2b3c4d", "skill_x"]
    return build_intro_judge_fact_packet(
        plan, companion_facts=companion_source_facts(bullets, {f"bul_{employer}_001", f"bul_{employer}_002"}), allowed_fact_ids=allowed
    )


@pytest.mark.parametrize("employer", INTROS)
def test_every_citable_id_arrives_with_its_text(employer: str) -> None:
    packet = _packet(employer)
    assert set(packet["allowed_fact_ids"]) == {f"reb_{employer}_scope", f"bul_{employer}_001", f"bul_{employer}_002"}
    assert set(packet["allowed_fact_ids"]) <= fact_ids_with_text(packet["facts"])


@pytest.mark.parametrize("employer", INTROS)
def test_the_writer_reads_every_statement_its_judges_read(employer: str) -> None:
    packet = _packet(employer)
    block = intro_writer_evidence_block({SELECTOR_EVIDENCE_PACKET_KEY: packet})
    statements = judge_evidence_statements(packet)
    assert statements and all(s.text in block for s in statements)
    assert "metric_1a2b3c4d" not in block and "skill_x" not in block


def test_a_finished_bullets_row_is_the_one_its_own_run_was_written_from() -> None:
    row = next(f for f in _packet("unify")["facts"] if f["fact_id"] == "bul_unify_002")
    assert row["role_episode_bundle_id"] == "reb_bul_unify_002" and "shared cloud services" in row["claim_text"]


def test_an_intro_with_no_packet_shows_no_block() -> None:
    assert intro_writer_evidence_block({}) == ""


def test_an_id_that_is_its_own_only_text_is_not_text() -> None:
    assert fact_ids_with_text([{"fact_id": "bul_x_001", "claim_text": "bul_x_001"}, {"fact_id": "bul_x_002", "raw_chunk": " "}]) == frozenset()


@pytest.mark.parametrize("section_id", ["slalom_narrative", "insurtech_narrative"])
def test_the_shared_role_lane_offers_only_ids_its_judges_hold_a_row_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, section_id: str
) -> None:
    from apps_rg.runtime.sections import role_episode_lane
    from apps_rg.runtime.sections.role_episode import lane_ingress

    key = section_id.removesuffix("_narrative")
    plan = {"facts": [_row(f"reb_{key}_scope", "Led the platform practice for regulated clients."), {"fact_id": f"reb_{key}_bare"}]}
    pool = SimpleNamespace(
        selected_fact_plan=plan, allowed_fact_ids_ordered=[f"reb_{key}_scope", f"reb_{key}_bare", "skill_x"],
        proof_pool_ref="ref", proof_pool_digest="dig", proof_pool_metadata={},
    )  # fmt: skip
    prompts: list[dict[str, Any]] = []

    def _compiled(_cfg: Any, payload: dict[str, Any]) -> str:
        prompts.append(dict(payload))
        return "prompt"

    fakes = {
        "load_section_proof_for_lane": lambda **_k: (pool, {}, tmp_path / "base.json", "bh", None),
        "wire_spine_c0_fec_or_block": lambda **_k: None,
        "resolve_frozen_allocation_bullet_ids": lambda *_a: (),
        "load_role_episode_companion_bullets": lambda *_a, **_k: ({}, ""),
        "_role_header": lambda *_a: {},
        "_compiled_prompt": _compiled,
        "prepare_section_l2_before_provider": lambda *_a, **_k: None,
    }
    for module in (lane_ingress, role_episode_lane):
        for name, fake in fakes.items():
            monkeypatch.setattr(module, name, fake, raising=False)
    lane_ingress.run_role_episode_ingress_stage(
        section_id, SimpleNamespace(provider="external_claude", temperature=0.3), artifact_dir_override=tmp_path
    )
    (payload,) = prompts
    packet = role_episode_judge_fact_packet(payload["selected_fact_plan"], payload["allowed_fact_ids"], {})
    assert payload["allowed_fact_ids"] == [f"reb_{key}_scope"]
    # The checks of the evidence contract still read every id the contract holds.
    assert payload["evidence_contract_fact_ids"] == [f"reb_{key}_scope", f"reb_{key}_bare", "skill_x"]
    assert set(packet["allowed_fact_ids"]) <= fact_ids_with_text(packet["facts"])


@pytest.mark.parametrize(("text", "passes"), [
    ("Moved regulated hybrid-cloud workloads for lenders.", True),
    ("Moved regulated cloud workloads for lenders.", True),
    ("Moved long-standing back-office workloads for lenders.", False),
    ("Moved cloudy-day workloads for lenders.", False),
])
def test_a_hyphenated_compound_counts_for_its_parts_and_nothing_else(text: str, passes: bool) -> None:
    assert check_narrative_technical_specificity(text).passed is passes


def _result(sentence: str) -> SimpleNamespace:
    raw = json.dumps({"narrative_sentence": sentence, "claim_ledger": [{"claim_text": sentence, "source_fact_ids": ["bul_ibm_001"]}]})
    return SimpleNamespace(runtime_generation_status="REAL_LLM", raw_model_output=raw)


FIRST, REFUSED, LAST = "Led the first draft at the client.", "Led the refused draft at the client.", "Led the final draft at the client."
OLD_FINDING, REASON = "The cloud clause is unsupported.", "x2_tech: names no technology"
JUDGED = [{"judge_id": "j", "provider_key": "slot1_judge", "pass": False, "score": 3.0, "findings": [OLD_FINDING]}]


def _asserts_second_turn_is_about_the_refusal(turns: list[list[dict[str, str]]]) -> None:
    assert len(turns) == 2 and OLD_FINDING in turns[0][-1]["content"]
    shown, note = turns[1][-2]["content"], turns[1][-1]["content"]
    assert REFUSED in shown and FIRST not in shown
    assert REASON in note and OLD_FINDING not in note and "X1D_JUDGE_FEEDBACK_REVISION" not in note


def test_the_ibm_turn_after_a_refusal_names_that_refusal_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    turns: list[list[dict[str, str]]] = []
    queue = [_result(REFUSED), _result(LAST)]
    init_ledger(tmp_path, section_id="ibm_narrative", run_id="r")
    monkeypatch.setattr(loop, "generate_section", lambda payload, **_k: (turns.append(list(payload["messages"])), queue.pop(0))[1])
    monkeypatch.setattr(loop, "run_ibm_narrative_judges", lambda **_k: [SimpleNamespace(to_dict=lambda: {**JUDGED[0], "pass": True, "score": 5.0})])
    parsed = json.loads(_result(FIRST).raw_model_output)
    _, final, _, accepted = loop.apply_ibm_narrative_judge_feedback_rewrite(
        messages=[{"role": "user", "content": "u"}], provider_payload={}, raw_output=json.dumps(parsed), parsed=parsed, x1d=JUDGED,
        runtime_payload={"run_id": "r", "allowed_fact_ids": ["bul_ibm_001"]}, artifact_dir=tmp_path, runtime_generation_status="REAL_LLM",
        companion_text="- bul_ibm_001: Led delivery.", judge_keys=["slot1_judge"], judge_mode="blocked_if_unavailable",
        allowed_fact_packet={}, targeting_context={}, x2_check_fn=lambda cand, _raw: [REASON] if cand["narrative_sentence"] == REFUSED else [],
    )  # fmt: skip
    _asserts_second_turn_is_about_the_refusal(turns)
    assert accepted and final["narrative_sentence"] == LAST


def test_the_unify_turn_after_a_refusal_names_that_refusal_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    turns: list[list[dict[str, str]]] = []
    queue = [_result(REFUSED), _result(LAST)]
    init_ledger(tmp_path, section_id="unify_narrative", run_id="r")
    monkeypatch.setattr(loop, "call_section_model_provider", lambda _p, payload, **_k: (turns.append(list(payload["messages"])), queue.pop(0))[1])
    monkeypatch.setattr(loop, "pre_judge_failed_gate_ids", lambda gates: [g["gate_id"] for g in gates if not g["pass"]])
    scores = iter([JUDGED[0], {**JUDGED[0], "pass": True, "score": 5.0}])
    monkeypatch.setattr(loop, "run_unify_narrative_judges", lambda **_k: [SimpleNamespace(to_dict=lambda row=next(scores): row)])
    parsed = json.loads(_result(FIRST).raw_model_output)
    loop.run_unify_narrative_v2_healing_loop(
        messages=[{"role": "user", "content": "u"}], provider_payload={}, provider_name="claude_cli", raw_output=json.dumps(parsed), parsed=parsed,
        runtime_payload={"run_id": "r", "allowed_fact_ids": ["bul_unify_001"]}, artifact_dir=tmp_path, runtime_generation_status="REAL_LLM",
        companion_text="", judge_keys=["slot1_judge"], judge_mode="blocked_if_unavailable", allowed_fact_packet={}, targeting_context={},
        run_x2_fn=lambda cand, _c: [{"gate_id": "x2_tech", "pass": cand["narrative_sentence"] != REFUSED, "failure_reason": "names no technology"}],
        sync_artifacts_fn=lambda *_a: {},
    )  # fmt: skip
    _asserts_second_turn_is_about_the_refusal(turns)
