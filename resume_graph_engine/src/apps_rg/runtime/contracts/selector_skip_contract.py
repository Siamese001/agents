"""What a pool selection records when no selector model scored it, and how every reader tells.

A pool selector is a model call that ranks candidate paths. Often there is nothing to rank (one
candidate) or nobody to ask (no signed-in CLI, a test's mocked mode), and the lane carries on with the
candidate it has. The receipt must then say exactly that: the selection was *skipped* and why. It names
no model or provider, and it carries no score and no pass verdict.

- A **skip receipt** (:func:`selector_skip_receipt`) is what ``bullet_pool_claude_selector_judge.json``
  holds when no call was made. Its X1D row keeps ``evaluator_mode`` and ``provider_status``
  :data:`SELECTOR_SKIPPED`.
- A **skipped selection row** (:func:`skipped_selection_row`) is one slot of ``bullet_pool_selection.json``
  that no model scored. A score on such a row is allowed only when it was really computed, and then
  ``score_source`` names the deterministic check it came from.
- :data:`SELECTOR_NO_VERDICT` marks an X1D selector row whose call was made and returned nothing usable.
- :func:`judge_row_verdict` is the one word a report prints for any X1D row, so a skipped row can never
  read as PASS (nor as a judge's FAIL).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

SELECTOR_SKIP_RECEIPT_SCHEMA: Final[str] = "apps_rg.selector_skip_receipt.v1"
#: ``evaluator_mode`` and ``provider_status`` of a selection no model was asked to make.
SELECTOR_SKIPPED: Final[str] = "SELECTOR_SKIPPED"
#: ``evaluator_mode`` and ``provider_status`` of a selector call that was made and gave no usable answer.
SELECTOR_NO_VERDICT: Final[str] = "SELECTOR_NO_VERDICT"
SELECTION_STATUS_SKIPPED: Final[str] = "skipped"

SKIP_SINGLE_CANDIDATE: Final[str] = "single_candidate_no_model_call"
SKIP_SINGLE_PATH_BYPASS: Final[str] = "single_path_bypass_no_model_call"
SKIP_MOCKED_MODE: Final[str] = "mocked_mode_no_model_call"
SKIP_SELECTOR_UNAVAILABLE: Final[str] = "selector_unavailable_no_model_call"
SKIP_NO_PARSED_CANDIDATES: Final[str] = "no_parsed_candidates_no_model_call"
SKIP_NO_ELIGIBLE_CANDIDATES: Final[str] = "no_eligible_candidates_no_model_call"
SKIP_NO_RECEIPT: Final[str] = "no_selector_receipt_on_disk"
#: Row-only reasons: a call was made, but this slot's text is not what the model scored.
SKIP_SELECTOR_CALL_FAILED: Final[str] = "selector_call_failed_first_complete_path_used"
SKIP_REHYDRATED_TEXT: Final[str] = "frozen_allocation_rehydrated_text_not_model_scored"
SKIP_GOVERNED_COMPLETION: Final[str] = "governed_required_bundle_completion_not_model_scored"

SKIP_REASON_TEXT: Final[dict[str, str]] = {
    SKIP_SINGLE_CANDIDATE: "single candidate, no model call",
    SKIP_SINGLE_PATH_BYPASS: "single-path bypass, no model call",
    SKIP_MOCKED_MODE: "mocked mode, no model call",
    SKIP_SELECTOR_UNAVAILABLE: "selector unavailable, no model call",
    SKIP_NO_PARSED_CANDIDATES: "no parsed candidate, no model call",
    SKIP_NO_ELIGIBLE_CANDIDATES: "no eligible candidate, no model call",
    SKIP_NO_RECEIPT: "no selector receipt on disk, no model call recorded",
    SKIP_SELECTOR_CALL_FAILED: "selector call failed, first complete path used",
    SKIP_REHYDRATED_TEXT: "text restored from the frozen allocation, not model scored",
    SKIP_GOVERNED_COMPLETION: "required category added from its governed bundle, not model scored",
}


def selector_skip_receipt(
    *,
    section_id: str,
    judge_role: str,
    reason: str,
    detail: str = "",
    candidate_paths: int = 0,
) -> dict[str, Any]:
    """The selector receipt for a selection no model was asked to make."""
    return {
        "schema_version": SELECTOR_SKIP_RECEIPT_SCHEMA,
        "judge_id": f"x1d_{str(section_id or '').strip().lower() or 'pool'}_selector_skipped",
        "judge_role": judge_role,
        "section_id": section_id,
        "selection_status": SELECTION_STATUS_SKIPPED,
        "evaluator_mode": SELECTOR_SKIPPED,
        "provider_status": SELECTOR_SKIPPED,
        "skip_reason": reason,
        "skip_reason_text": SKIP_REASON_TEXT.get(reason, reason),
        "skip_detail": str(detail or ""),
        "candidate_paths": int(candidate_paths),
        "model_called": False,
        "provider_name": "",
        "provider_key": "",
        "model_name": "",
        "pass": None,
        "score": None,
        "normalized_score": None,
        "decisive_failure": False,
        "provider_blocked": False,
        "mocked": False,
        "advisory_only": True,
        "proof_eligible_judge": False,
    }


def is_selector_skipped(row: Any) -> bool:
    """True for a skip receipt, or an X1D or report row built from one."""
    return isinstance(row, Mapping) and SELECTOR_SKIPPED in (
        str(row.get("evaluator_mode") or ""),
        str(row.get("provider_status") or ""),
    )


def skipped_selection_row(
    base: Mapping[str, Any],
    *,
    reason: str,
    score_source: str = "",
) -> dict[str, Any]:
    """``base`` marked as a slot no model scored.

    Without ``score_source`` the row carries no score and no pass. With it, the row keeps the score and
    pass the named deterministic check computed.
    """
    row = dict(base)
    row["selection_status"] = SELECTION_STATUS_SKIPPED
    row["skip_reason"] = reason
    row["model_called"] = False
    if score_source:
        row["score_source"] = score_source
    else:
        row["score"] = None
        row["passes"] = None
    return row


def is_skipped_selection_row(row: Any) -> bool:
    """True for a selection row that no model scored."""
    return (
        isinstance(row, Mapping)
        and str(row.get("selection_status") or "").strip().lower() == SELECTION_STATUS_SKIPPED
    )


def judge_row_verdict(row: Mapping[str, Any]) -> str:
    """``PASS``, ``FAIL``, ``SKIPPED``, ``NO_VERDICT`` or ``UNKNOWN`` for one X1D judge or selector row."""
    if is_selector_skipped(row):
        return "SKIPPED"
    if SELECTOR_NO_VERDICT in (str(row.get("evaluator_mode") or ""), str(row.get("provider_status") or "")):
        return "NO_VERDICT"
    if row.get("pass") is True:
        return "PASS"
    if row.get("pass") is False:
        return "FAIL"
    return "UNKNOWN"


def judge_row_key(row: Mapping[str, Any]) -> str:
    """The key a per-judge map files an X1D row under.

    A judge files under its provider. An advisory pool selector files under its own id, because its
    provider label can equal a judge's and would overwrite that judge's row.
    """
    judge_id = str(row.get("judge_id") or "")
    provider_key = str(row.get("provider_key") or "")
    if row.get("advisory_only"):
        return judge_id or str(row.get("judge_role") or "") or provider_key
    return provider_key or judge_id


def skip_reason_text(row: Mapping[str, Any]) -> str:
    """Plain words for why a skipped row was skipped."""
    reason = str(row.get("skip_reason") or "")
    return str(row.get("skip_reason_text") or SKIP_REASON_TEXT.get(reason, reason) or "no model call")


def skipped_selector_cell(row: Mapping[str, Any]) -> str:
    """A run report's summary cell for a skipped selector."""
    return f"Pool selector (Advisory Selector): SKIPPED ({skip_reason_text(row)})"


__all__ = [
    "SELECTION_STATUS_SKIPPED",
    "SELECTOR_NO_VERDICT",
    "SELECTOR_SKIPPED",
    "SELECTOR_SKIP_RECEIPT_SCHEMA",
    "SKIP_GOVERNED_COMPLETION",
    "SKIP_MOCKED_MODE",
    "SKIP_NO_ELIGIBLE_CANDIDATES",
    "SKIP_NO_PARSED_CANDIDATES",
    "SKIP_NO_RECEIPT",
    "SKIP_REASON_TEXT",
    "SKIP_REHYDRATED_TEXT",
    "SKIP_SELECTOR_CALL_FAILED",
    "SKIP_SELECTOR_UNAVAILABLE",
    "SKIP_SINGLE_CANDIDATE",
    "SKIP_SINGLE_PATH_BYPASS",
    "is_selector_skipped",
    "is_skipped_selection_row",
    "judge_row_key",
    "judge_row_verdict",
    "selector_skip_receipt",
    "skip_reason_text",
    "skipped_selection_row",
    "skipped_selector_cell",
]
