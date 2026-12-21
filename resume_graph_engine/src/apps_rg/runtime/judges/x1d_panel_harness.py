"""apps_rg-owned multi-provider judge panel harness.

This module mirrors the small app-facing panel contract surface used by the
executive-summary X1D proof path without importing concrete apps_rg judge
internals.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

_REQUIRED_TASK = "GRADE_ONLY"
RECONCILE_POLICY_VERSION = "gate_closure_v1"


@dataclass(frozen=True)
class CanonicalJudgeContract:
    """Immutable grading contract consumed by all panel providers."""

    section_id: str
    user_prompt: str
    deterministic_gate_summary: Mapping[str, Any]
    judge_task: str = _REQUIRED_TASK
    output_schema_ref: str = ""
    proof_boundary: Mapping[str, Any] | None = None
    canonical_hash: str | None = None

    def contract_hash(self) -> str:
        if self.canonical_hash:
            return self.canonical_hash
        return compute_contract_hash(self)

    def input_hash(self) -> str:
        return compute_contract_hash(self)[:16]


def compute_contract_hash(contract: CanonicalJudgeContract) -> str:
    payload = {
        "judge_task": contract.judge_task,
        "section_id": contract.section_id,
        "user_prompt": contract.user_prompt,
        "deterministic_gate_summary": dict(contract.deterministic_gate_summary),
        "output_schema_ref": contract.output_schema_ref,
        "proof_boundary": dict(contract.proof_boundary or {}),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_contract(contract: CanonicalJudgeContract) -> list[str]:
    errors: list[str] = []
    if str(contract.judge_task).upper() != _REQUIRED_TASK:
        errors.append(f"judge_task must be {_REQUIRED_TASK!r}, got {contract.judge_task!r}")
    if not str(contract.section_id).strip():
        errors.append("section_id is required")
    if not str(contract.user_prompt).strip():
        errors.append("user_prompt is required")
    if not contract.deterministic_gate_summary:
        errors.append("deterministic_gate_summary is required")
    boundary = contract.proof_boundary or {}
    for flag in (
        "jd_is_targeting_context_only",
        "briefing_is_targeting_context_only",
        "judges_must_not_rewrite",
    ):
        if flag in boundary and boundary[flag] is not True:
            errors.append(f"proof_boundary.{flag} must be true when present")
    return errors


@dataclass(frozen=True)
class DeclaredTransportPolicy:
    """Declared transport knobs audited against TransportReceipt."""

    max_output_tokens: int
    json_output_lock: str
    temperature: float | None = None
    thinking_level: str | None = None
    system_includes_score_schema: bool = True


@dataclass(frozen=True)
class TransportReceipt:
    """Observed provider transport fields for parity audit."""

    provider_key: str
    contract_hash: str
    max_output_tokens: int
    temperature: float | None
    json_output_lock: str
    finish_or_stop_reason: str | None
    parse_status: str
    attempt: int = 1
    thinking_level: str | None = None


@dataclass(frozen=True)
class PanelJudgeOutcome:
    """Normalized outcome from one provider after parse and score law."""

    provider_key: str
    contract_hash: str
    input_hash: str
    evaluator_mode: str
    provider_status: str
    score: float | None
    score_scale: str
    threshold: float
    pass_: bool
    decisive_failure: bool
    findings: tuple[str, ...] = field(default_factory=tuple)
    cited_sentence_indexes: tuple[int, ...] = field(default_factory=tuple)
    remediation_suggestions: tuple[str, ...] = field(default_factory=tuple)
    transport_receipt: TransportReceipt | None = None
    raw_body: dict[str, Any] | None = None


@dataclass(frozen=True)
class TransportParityViolation:
    code: str
    detail: str
    provider_key: str = ""


@dataclass(frozen=True)
class GateClosureRule:
    gate_id: str
    forbidden_finding_codes: frozenset[str]
    required_gate_status: str = "pass"


@dataclass(frozen=True)
class GateClosureMap:
    rules: tuple[GateClosureRule, ...]
    version: str = RECONCILE_POLICY_VERSION


@dataclass(frozen=True)
class PanelRunResult:
    contract_hash: str
    outcomes: tuple[PanelJudgeOutcome, ...]
    transport_violations: tuple[TransportParityViolation, ...]
    attempts: tuple["JudgeAttemptReceipt", ...] = field(default_factory=tuple)

    def diagnostic_output(self, section_id: str = "") -> dict[str, Any]:
        return extract_x1d_diagnostic(self.outcomes, section_id=section_id)


#: Attempt statuses. ``JUDGED``: the judge model returned a verdict (``verdict`` says PASS or FAIL). ``BLOCKED``: the
#: provider returned a non-retriable blocked outcome (no verdict). ``RETRYABLE_FAILURE`` / ``EXHAUSTED``: a transport or
#: parse failure that was (or could no longer be) retried. Only ``JUDGED`` attempts executed a judge.
ATTEMPT_JUDGED = "JUDGED"
ATTEMPT_BLOCKED = "BLOCKED"
ATTEMPT_RETRYABLE_FAILURE = "RETRYABLE_FAILURE"
ATTEMPT_EXHAUSTED = "EXHAUSTED"
JUDGE_ATTEMPT_STATUSES: frozenset[str] = frozenset(
    {ATTEMPT_JUDGED, ATTEMPT_BLOCKED, ATTEMPT_RETRYABLE_FAILURE, ATTEMPT_EXHAUSTED}
)


@dataclass(frozen=True)
class JudgeAttemptReceipt:
    """One panel-authorized judge attempt, including retry exhaustion."""

    provider_key: str
    contract_hash: str
    attempt: int
    max_attempts: int
    status: str
    error: str = ""
    receipt_attempt: int = 0
    verdict: str = ""


def panel_outcome_is_blocked(outcome: "PanelJudgeOutcome") -> bool:
    """True when the outcome carries no verdict: the provider was blocked, unavailable, or never judged."""
    mode = str(outcome.evaluator_mode or "").upper()
    status = str(outcome.provider_status or "").upper()
    return (
        mode.startswith("BLOCKED")
        or status.startswith("BLOCKED")
        or mode == "MOCKED"
        or status in {"MOCKED", "JUDGE_PROVIDER_BLOCKED"}
        or outcome.score is None
    )


def judge_attempt_receipt_for_outcome(
    outcome: "PanelJudgeOutcome",
    *,
    provider_key: str,
    contract_hash: str,
    attempt: int,
    max_attempts: int,
    receipt_attempt: int,
) -> JudgeAttemptReceipt:
    """Record what the attempt produced: a verdict (``JUDGED``) or a block (``BLOCKED``), never a block as a pass."""
    if panel_outcome_is_blocked(outcome):
        detail = next((str(f) for f in outcome.findings if str(f).strip()), "")
        return JudgeAttemptReceipt(
            provider_key=provider_key,
            contract_hash=contract_hash,
            attempt=attempt,
            max_attempts=max_attempts,
            status=ATTEMPT_BLOCKED,
            error=f"{outcome.provider_status}: {detail}".rstrip(": ") if detail else str(outcome.provider_status),
            receipt_attempt=receipt_attempt,
        )
    return JudgeAttemptReceipt(
        provider_key=provider_key,
        contract_hash=contract_hash,
        attempt=attempt,
        max_attempts=max_attempts,
        status=ATTEMPT_JUDGED,
        receipt_attempt=receipt_attempt,
        verdict="PASS" if outcome.pass_ and not outcome.decisive_failure else "FAIL",
    )


class AdapterInvokeError(Exception):
    """Transport or parse failure, not content-quality FAIL."""


class JudgeProviderAdapter(Protocol):
    provider_key: str

    def declared_policy(self, *, attempt: int = 1) -> DeclaredTransportPolicy:
        """Return declared transport policy for parity preflight."""

    def invoke(
        self,
        contract: CanonicalJudgeContract,
        *,
        attempt: int = 1,
    ) -> tuple[PanelJudgeOutcome, TransportReceipt]:
        """Grade contract and return normalized outcome plus transport receipt."""


class PanelAdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, JudgeProviderAdapter] = {}

    def register(self, adapter: JudgeProviderAdapter) -> None:
        key = str(adapter.provider_key)
        if not key:
            raise ValueError("adapter.provider_key is required")
        self._adapters[key] = adapter

    def get(self, provider_key: str) -> JudgeProviderAdapter:
        try:
            return self._adapters[provider_key]
        except KeyError as exc:
            raise KeyError(f"no panel adapter registered for {provider_key!r}") from exc

    def keys(self) -> frozenset[str]:
        return frozenset(self._adapters.keys())


class JudgePanelRunner:
    """Fan-out grading: identical contract hash and user prompt for every provider."""

    def __init__(self, registry: PanelAdapterRegistry) -> None:
        self._registry = registry

    def run(
        self,
        contract: CanonicalJudgeContract,
        provider_keys: list[str],
        *,
        max_attempts: int = 2,
    ) -> PanelRunResult:
        errors = validate_contract(contract)
        if errors:
            raise ValueError("; ".join(errors))

        contract_hash = contract.contract_hash()
        outcomes: list[PanelJudgeOutcome] = []
        violations: list[TransportParityViolation] = []
        attempt_receipts: list[JudgeAttemptReceipt] = []

        def _execute_single_provider(
            key: str,
        ) -> tuple[PanelJudgeOutcome, list[TransportParityViolation], list[JudgeAttemptReceipt]]:
            adapter = self._registry.get(key)
            outcome: PanelJudgeOutcome | None = None
            receipt = None
            last_exc: Exception | None = None
            key_attempts: list[JudgeAttemptReceipt] = []
            key_violations: list[TransportParityViolation] = []

            from apps_rg.runtime.providers.wallclock_http_guard import (
                is_lane_cancelled,
                resolve_judge_total_budget_s,
            )
            import random
            import time

            deadline = time.monotonic() + resolve_judge_total_budget_s()
            for attempt in range(1, max(max_attempts, 1) + 1):  # guardian: allow-retry-without-backoff -- bounded panel adapter retries
                if is_lane_cancelled() or (attempt > 1 and time.monotonic() >= deadline):
                    break
                declared = adapter.declared_policy(attempt=attempt)
                try:
                    outcome, receipt = adapter.invoke(contract, attempt=attempt)
                    key_attempts.append(
                        judge_attempt_receipt_for_outcome(
                            outcome,
                            provider_key=key,
                            contract_hash=contract_hash,
                            attempt=attempt,
                            max_attempts=max(max_attempts, 1),
                            receipt_attempt=int(receipt.attempt),
                        )
                    )
                    break
                except AdapterInvokeError as exc:  # guardian: allow-retry-without-backoff -- bounded panel adapter retries
                    last_exc = exc
                    key_attempts.append(
                        JudgeAttemptReceipt(
                            provider_key=key,
                            contract_hash=contract_hash,
                            attempt=attempt,
                            max_attempts=max(max_attempts, 1),
                            status=(
                                ATTEMPT_EXHAUSTED
                                if attempt >= max(max_attempts, 1)
                                else ATTEMPT_RETRYABLE_FAILURE
                            ),
                            error=str(exc),
                        )
                    )
                    if attempt < max(max_attempts, 1) and not is_lane_cancelled():
                        rem = deadline - time.monotonic()
                        if rem > 0.2:
                            backoff_s = min(8.0, (1.5 ** (attempt - 1)) + random.uniform(0.15, 0.65))
                            time.sleep(min(backoff_s, max(0.0, rem - 0.1)))
                    continue

            if outcome is None or receipt is None:
                msg = str(last_exc) if last_exc else "adapter returned no outcome"
                outcome = PanelJudgeOutcome(
                    provider_key=key,
                    contract_hash=contract_hash,
                    input_hash=contract.input_hash(),
                    evaluator_mode="BLOCKED",
                    provider_status="JUDGE_PROVIDER_BLOCKED",
                    score=None,
                    score_scale="0_to_5",
                    threshold=4.0,
                    pass_=False,
                    decisive_failure=False,
                    findings=(msg,),
                )
            else:
                if outcome.contract_hash != contract_hash:
                    key_violations.append(
                        TransportParityViolation(
                            code="contract_hash_mismatch",
                            detail=f"outcome hash {outcome.contract_hash!r} != {contract_hash!r}",
                            provider_key=key,
                        )
                    )
                key_violations.extend(audit_transport_parity(key, declared, receipt))

            return outcome, key_violations, key_attempts

        if len(provider_keys) > 1:
            from apps_rg.runtime.providers.wallclock_http_guard import DaemonWorkerPool

            with DaemonWorkerPool(
                max_workers=min(len(provider_keys), 4),
                thread_name_prefix="apps-rg-panel-judge",
            ) as executor:
                futures = {key: executor.submit(_execute_single_provider, key) for key in provider_keys}
                results = {key: futures[key].result() for key in provider_keys}
            for key in provider_keys:
                outcome, key_violations, key_attempts = results[key]
                outcomes.append(outcome)
                violations.extend(key_violations)
                attempt_receipts.extend(key_attempts)
        else:
            for key in provider_keys:
                outcome, key_violations, key_attempts = _execute_single_provider(key)
                outcomes.append(outcome)
                violations.extend(key_violations)
                attempt_receipts.extend(key_attempts)

        return PanelRunResult(
            contract_hash=contract_hash,
            outcomes=tuple(outcomes),
            transport_violations=tuple(violations),
            attempts=tuple(attempt_receipts),
        )


def audit_provider_transport_profile(
    provider_key: str,
    declared: DeclaredTransportPolicy,
    observed: TransportReceipt,
) -> list[TransportParityViolation]:
    return audit_transport_parity(provider_key, declared, observed)


def audit_transport_parity(
    provider_key: str,
    declared: DeclaredTransportPolicy,
    observed: TransportReceipt,
) -> list[TransportParityViolation]:
    violations: list[TransportParityViolation] = []
    if observed.provider_key != provider_key:
        violations.append(
            TransportParityViolation(
                code="provider_key_mismatch",
                detail=f"observed={observed.provider_key!r}",
                provider_key=provider_key,
            )
        )
    if observed.max_output_tokens < declared.max_output_tokens:
        violations.append(
            TransportParityViolation(
                code="max_output_tokens_below_declared",
                detail=f"observed={observed.max_output_tokens} declared={declared.max_output_tokens}",
                provider_key=provider_key,
            )
        )
    if declared.json_output_lock and observed.json_output_lock != declared.json_output_lock:
        violations.append(
            TransportParityViolation(
                code="json_output_lock_mismatch",
                detail=f"observed={observed.json_output_lock!r} declared={declared.json_output_lock!r}",
                provider_key=provider_key,
            )
        )
    if observed.temperature != declared.temperature:
        violations.append(
            TransportParityViolation(
                code="temperature_mismatch",
                detail=(
                    f"observed={observed.temperature!r} "
                    f"declared={declared.temperature!r}"
                ),
                provider_key=provider_key,
            )
        )
    if declared.thinking_level and observed.thinking_level != declared.thinking_level:
        violations.append(
            TransportParityViolation(
                code="thinking_level_mismatch",
                detail=(
                    f"observed={observed.thinking_level!r} "
                    f"declared={declared.thinking_level!r}"
                ),
                provider_key=provider_key,
            )
        )
    if declared.system_includes_score_schema and observed.parse_status == "missing_schema_anchor":
        violations.append(
            TransportParityViolation(
                code="system_missing_score_schema",
                detail="parse_status indicates missing schema anchor",
                provider_key=provider_key,
            )
        )
    if observed.finish_or_stop_reason in frozenset({"max_tokens", "length", "model_length"}):
        violations.append(
            TransportParityViolation(
                code="truncation_stop_reason",
                detail=f"finish/stop reason={observed.finish_or_stop_reason!r}",
                provider_key=provider_key,
            )
        )
    return violations


def extract_x1d_diagnostic(
    judges_or_outcomes: Any,
    section_id: str = "",
) -> dict[str, Any]:
    """Extract structured, actionable diagnostic feedback from panel outcomes or judge outputs."""
    outcomes_list: list[Any] = []
    if isinstance(judges_or_outcomes, PanelRunResult):
        outcomes_list = list(judges_or_outcomes.outcomes)
    elif isinstance(judges_or_outcomes, (list, tuple)):
        outcomes_list = list(judges_or_outcomes)
    elif isinstance(judges_or_outcomes, dict) and "judges" in judges_or_outcomes:
        outcomes_list = list(judges_or_outcomes["judges"])
    else:
        outcomes_list = [judges_or_outcomes] if judges_or_outcomes else []

    all_pass = True
    has_decisive_failure = False
    scores: dict[str, float | None] = {}
    findings: list[str] = []
    cited_sentence_indexes: list[int] = []
    remediation_suggestions: list[str] = []
    seen_findings: set[str] = set()
    seen_suggestions: set[str] = set()

    for item in outcomes_list:
        if item is None:
            continue
        if isinstance(item, dict):
            provider = str(item.get("provider_key") or item.get("provider_name") or item.get("judge_id") or "unknown")
            item_pass = bool(item.get("pass_") if "pass_" in item else item.get("pass", True))
            item_decisive = bool(item.get("decisive_failure", False))
            score = item.get("score")
            raw_findings = item.get("findings") or item.get("fail_reasons") or item.get("quality_flags") or []
            raw_sentences = item.get("cited_sentence_indexes") or []
            raw_remediation = item.get("remediation_suggestions") or []
        else:
            provider = str(getattr(item, "provider_key", "") or getattr(item, "judge_id", "") or "unknown")
            item_pass = bool(getattr(item, "pass_", True))
            item_decisive = bool(getattr(item, "decisive_failure", False))
            score = getattr(item, "score", None)
            raw_findings = getattr(item, "findings", ())
            raw_sentences = getattr(item, "cited_sentence_indexes", ())
            raw_remediation = getattr(item, "remediation_suggestions", ())

        scores[provider] = float(score) if isinstance(score, (int, float)) else None
        if not item_pass:
            all_pass = False
        if item_decisive:
            has_decisive_failure = True

        for f in (raw_findings if isinstance(raw_findings, (list, tuple)) else [raw_findings]):
            f_str = str(f).strip()
            if f_str and f_str not in seen_findings:
                seen_findings.add(f_str)
                findings.append(f_str)

        for s in (raw_sentences if isinstance(raw_sentences, (list, tuple)) else [raw_sentences]):
            try:
                s_int = int(s)
                if s_int not in cited_sentence_indexes:
                    cited_sentence_indexes.append(s_int)
            except (ValueError, TypeError):
                pass

        for r in (raw_remediation if isinstance(raw_remediation, (list, tuple)) else [raw_remediation]):
            r_str = str(r).strip()
            if r_str and r_str not in seen_suggestions:
                seen_suggestions.add(r_str)
                remediation_suggestions.append(r_str)

    joined_diag_low = " ".join([*findings, *remediation_suggestions]).lower()
    has_cited_syntax_defect = bool(
        cited_sentence_indexes
        and any(
            m in joined_diag_low
            for m in (
                "subjectless",
                "omits a grammatical subject",
                "missing a subject",
                "missing subject",
                "sentence fragment",
                "grammatical fragment",
                "starts lowercase",
                "starts with lowercase",
                "lowercase 'positions'",
                "syntax_lead_fragment",
                "closing_fragment",
                "dropped_subject",
                "exec_summary_syntax_fragment",
            )
        )
    )
    repair_needed = (not all_pass) or has_cited_syntax_defect

    instructions: list[str] = []
    if repair_needed:
        for f in findings:
            instructions.append(f"Resolve finding: {f}")
        for r in remediation_suggestions:
            instructions.append(f"Apply suggestion: {r}")
        if cited_sentence_indexes:
            instructions.append(f"Focus specifically on sentences: {sorted(cited_sentence_indexes)}")

    return {
        "section_id": section_id,
        "all_pass": all_pass and not has_cited_syntax_defect,
        "has_decisive_failure": has_decisive_failure,
        "scores": scores,
        "findings": findings,
        "cited_sentence_indexes": sorted(cited_sentence_indexes),
        "remediation_suggestions": remediation_suggestions,
        "repair_needed": repair_needed,
        "instructions": instructions,
    }


__all__ = [
    "ATTEMPT_BLOCKED",
    "ATTEMPT_EXHAUSTED",
    "ATTEMPT_JUDGED",
    "ATTEMPT_RETRYABLE_FAILURE",
    "JUDGE_ATTEMPT_STATUSES",
    "JudgeAttemptReceipt",
    "AdapterInvokeError",
    "CanonicalJudgeContract",
    "DeclaredTransportPolicy",
    "GateClosureMap",
    "GateClosureRule",
    "JudgePanelRunner",
    "JudgeProviderAdapter",
    "PanelAdapterRegistry",
    "PanelJudgeOutcome",
    "PanelRunResult",
    "TransportParityViolation",
    "TransportReceipt",
    "audit_provider_transport_profile",
    "audit_transport_parity",
    "compute_contract_hash",
    "extract_x1d_diagnostic",
    "judge_attempt_receipt_for_outcome",
    "panel_outcome_is_blocked",
    "validate_contract",
]

