"""Promotion jury evidence spans verify against the packet as the prompt renders it.

The prompt serializes the packet in insertion order, so a judge quoting across two keys
(``"approved_clusters": [], "applied_deltas": {...``) must verify; an unusable verdict must seal a
FAIL receipt instead of aborting an apply whose ledger is already mutated.
"""
from __future__ import annotations

import json
from pathlib import Path

from infrastructure.sdks_mcps.agy_cli_transport import AgyResult
from tools.graph_hygiene_judge_v3 import evaluate_hygiene_promotion_jury_v3

_ENVELOPE = "<sealed_blind_evaluation_envelope order=\"draft_before_source\">\n"
_DIFF_PACKET = {
    "approved_clusters": [],
    "applied_deltas": {"item_decisions": [{"item_key": "skill_x", "action_kind": "lock_skill_internal_only"}]},
    "post_ledger_sha256": "a" * 64,
}


def _judge_quoting(span_from_prompt):
    def _fn(prompt: str, model: str, schema: dict, effort: str) -> AgyResult:
        checks_spec = ((schema.get("properties") or {}).get("checks") or {}).get("properties") or {}
        first = next(iter(checks_spec))
        body = prompt.split(_ENVELOPE, 1)[1].split("</sealed_blind_evaluation_envelope>", 1)[0]
        span = span_from_prompt(body)
        checks = {cid: {"verdict": "YES", "evidence_span": ""} for cid in checks_spec}
        checks[first] = {"verdict": "NO", "evidence_span": span}
        out = {"cold_read_takeaway": "Flagged one check.", "checks": checks, "failure_tags": []}
        return AgyResult(
            model_requested=model, model_reported=model, status="SUCCESS", response=json.dumps(out),
            structured_output=out, usage={"total_tokens": 100}, conversation_id=f"conv-{model}",
        )

    return _fn


def _cross_key_span(body: str) -> str:
    start = body.index('"approved_clusters": [], "applied_deltas"')
    return body[start : start + len('"approved_clusters": [], "applied_deltas": {"item_decisions": [')]


def test_cross_key_span_in_prompt_order_verifies(tmp_path: Path) -> None:
    receipt = evaluate_hygiene_promotion_jury_v3(
        diff_packet=_DIFF_PACKET,
        receipt_path=tmp_path / "judge" / "receipt.json",
        artifact_path=tmp_path / "judge" / "artifact.json",
        call_fn=_judge_quoting(_cross_key_span),
    )
    assert receipt["llm_judge_executed"] is True
    assert receipt["distinct_families"] >= 2
    assert receipt["failed_check_ids"], "the NO verdict with a verbatim span is scored, not rejected"


def test_unverifiable_span_seals_fail_receipt_instead_of_raising(tmp_path: Path) -> None:
    receipt_path = tmp_path / "judge" / "receipt.json"
    receipt = evaluate_hygiene_promotion_jury_v3(
        diff_packet=_DIFF_PACKET,
        receipt_path=receipt_path,
        artifact_path=tmp_path / "judge" / "artifact.json",
        call_fn=_judge_quoting(lambda _body: "text that never appears in the packet"),
    )
    assert receipt["status"] == "FAIL" and receipt["passed"] is False
    assert receipt["blocked_reason"].startswith("BLOCKED_JURY_VERDICT_UNUSABLE:JudgeV3SchemaError")
    assert json.loads(receipt_path.read_text(encoding="utf-8"))["status"] == "FAIL"


def test_span_quoting_the_sealed_envelope_wrapper_verifies(tmp_path: Path) -> None:
    receipt = evaluate_hygiene_promotion_jury_v3(
        diff_packet=_DIFF_PACKET,
        receipt_path=tmp_path / "judge" / "receipt.json",
        artifact_path=tmp_path / "judge" / "artifact.json",
        call_fn=_judge_quoting(lambda _body: '"source_evidence_after_draft": {}'),
    )
    assert receipt["llm_judge_executed"] is True
    assert receipt["failed_check_ids"]
