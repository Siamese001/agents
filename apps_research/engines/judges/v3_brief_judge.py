"""Clean-Slate Judge v3 Runner for `apps_research` Company & Targeting Briefs (`<= 190L`).

Separates Stage A deterministic preflight (prompt injection, empty text, buzzwords,
missing source citations) from Stage B atomic binary evaluation (`YES` / `NO` +
verbatim `evidence_span` on `NO`) bound to `company_research_brief` profiles in
`config/governance/judge_rubrics_v3.json`. Emits `llm_judge_executed=False` and
`normalized_unit_score=None` when Stage A blocks or LLM execution is offline.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

from apps_eval.graders.judge._core_governance_bridge import (
    get_judge_blind_protocol_v3,
    get_judge_ide_router_v3,
)
from apps_eval.graders.judge.blind_protocol import infer_provider_family
from apps_eval.graders.judge.preflight_lint import PreflightLintReceipt, run_preflight_lint
from apps_eval.graders.judge.v3_evaluator import (
    DEFAULT_V3_DRAFT_KEYS,
    JudgeV3SchemaError,
    JudgeV3Scorecard,
    build_self_grading_refused_v3_scorecard,
    build_skipped_v3_scorecard,
    build_v3_evaluation_bundle,
    build_v3_response_schema,
    parse_and_seal_v3_verdict,
)
from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3

_log = logging.getLogger(__name__)

RESEARCH_JUDGE_TRANSPORT_ENV = "APPS_RESEARCH_JUDGE_TRANSPORT"
RESEARCH_JUDGE_TIMEOUT_ENV = "APPS_RESEARCH_IDE_CLI_JUDGE_TIMEOUT_S"
# Parity with apps_rg X1D CLI judges (420s standard / 480s high effort). 240s timed out a
# high-effort FairSquare brief judge at 240.2s, which fail-closed the brief and blocked the run.
DEFAULT_RESEARCH_JUDGE_TIMEOUT_S = 420
JUDGE_VISIBLE_LEAK_STATUS = "BLOCKED_JUDGE_VISIBLE_LEAK"
# A judge that shares the brief writer's family would grade its own family's text; the blind protocol
# rejects that verdict when it is sealed, so the call is refused before any model time is spent.
JUDGE_SELF_GRADING_STATUS = "BLOCKED_JUDGE_SELF_GRADING"
# The rubric profile asked for more reasoning effort than the research brief judge pin allows.
JUDGE_EFFORT_ABOVE_PIN_STATUS = "BLOCKED_JUDGE_EFFORT_ABOVE_PIN"
# The OpenAI CLI judge model is cooling down after a quota error.
JUDGE_QUOTA_COOLDOWN_STATUS = "BLOCKED_JUDGE_QUOTA_COOLDOWN"

# The targeting sidecar is handoff metadata for apps_rg: generation/judge model identities,
# X2 verdicts, semantic scores, and gate dispositions. Only raw retrieval provenance is
# evidence a blind judge may see; everything else anchors the verdict or reveals the author.
_JUDGE_SAFE_SIDECAR_KEYS: frozenset[str] = frozenset({"company_name", "source_register"})
# The targeting payload's authored artifact; every other key is source evidence for it.
TARGETING_BRIEF_DRAFT_KEYS: tuple[str, ...] = ("targeting_brief_text",)


def judge_safe_sidecar(sidecar: Mapping[str, Any] | None) -> dict[str, Any]:
    """Project a targeting-brief sidecar to the allowlisted, non-priming fields."""
    return {k: v for k, v in dict(sidecar or {}).items() if k in _JUDGE_SAFE_SIDECAR_KEYS}


# Quoted source evidence the judge must read verbatim.
_JUDGE_EVIDENCE_KEYS: frozenset[str] = frozenset(
    {"verified_external_sources", "verified_direct_sources", "verified_source_urls"}
)
# Leak tokens that never belong in authored prose or quoted sources (author/judge identities).
_IDENTITY_LEAK_MARKERS: tuple[str, ...] = ("model_family", "model_label", "gemini-", "antigravity-")


def judge_visible_payload_leaks(
    payload: Mapping[str, Any],
    *,
    draft_keys: Sequence[str] = TARGETING_BRIEF_DRAFT_KEYS,
) -> list[str]:
    """Return blind-protocol leaks (model identities, scoring hints) in a judge payload.

    The protocol scans wrapper metadata; like its own [CANDIDATE DRAFT]/[SOURCE RECORDS]
    stripping, the authored draft and quoted evidence are content, where words such as
    "Company profile:" are prose. Content is still checked for author/judge identities.
    A payload without any draft key is wholly the draft (as the v3 evaluation bundle treats it).
    """
    scan = get_judge_blind_protocol_v3().scan_judge_visible_leaks
    present_drafts = [k for k in draft_keys if k in payload]
    content_keys = set(present_drafts or payload) | (_JUDGE_EVIDENCE_KEYS & set(payload))
    metadata = {k: v for k, v in payload.items() if k not in content_keys}
    content = {k: v for k, v in payload.items() if k in content_keys}
    leaks = list(scan(json.dumps(metadata, ensure_ascii=False, sort_keys=True))) if metadata else []
    leaks += [
        hit
        for hit in scan(json.dumps(content, ensure_ascii=False, sort_keys=True))
        if any(marker in hit.lower() for marker in _IDENTITY_LEAK_MARKERS)
    ]
    return list(dict.fromkeys(leaks))
HIGH_EFFORT_RESEARCH_JUDGE_TIMEOUT_S = 480


def _default_research_judge_model_id() -> str:
    """The pinned Judge v3 brief judge model (fails closed through ``AppsResearchModelPinError``)."""
    from apps_research.config.model_pins import research_brief_judge_pin  # noqa: PLC0415

    return research_brief_judge_pin().model


#: Most words the preflight allows across the authored strings of a brief payload.
RESEARCH_BRIEF_MAX_WORDS = 1200


def run_research_brief_preflight(
    brief_payload: Mapping[str, Any] | str,
    *,
    required_sources: Sequence[str] = (),
    max_words: int | None = RESEARCH_BRIEF_MAX_WORDS,
) -> PreflightLintReceipt:
    """Stage A zero-token deterministic preflight for Research company/targeting briefs."""
    return run_preflight_lint(
        brief_payload,
        required_grounding_ids=required_sources,
        enforce_anti_ai_filter=True,
        forbid_prompt_injection=True,
        max_words=max_words,
    )


def evaluate_research_brief_v3(
    *,
    artifact_id: str,
    brief_payload: Mapping[str, Any],
    profile_token: str = "company_research_brief:company_brief_synthesis",
    author_model_family: str = "anthropic",
    llm_raw_response: Mapping[str, Any] | str | None = None,
    judge_model_id: str | None = None,
    required_sources: Sequence[str] = (),
    artifact_path: Path | None = None,
    verify_verbatim_in: str | None = None,
    draft_keys: Sequence[str] = DEFAULT_V3_DRAFT_KEYS,
) -> tuple[PreflightLintReceipt, JudgeV3Scorecard]:
    """Execute Stage A preflight followed by Stage B Judge v3 sealing (or honest SKIPPED_NO_LLM)."""
    reg = JudgeRubricRegistryV3.load()
    bundle, profile, _prompt = build_v3_evaluation_bundle(
        profile_token=profile_token,
        artifact_id=artifact_id,
        raw_input=brief_payload,
        author_model_family=author_model_family,
        registry=reg,
        artifact_path=artifact_path,
        draft_keys=draft_keys,
    )
    preflight = run_research_brief_preflight(brief_payload, required_sources=required_sources)
    if not preflight.passed:
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            preflight_receipt=preflight,
        )
    if judge_visible_payload_leaks(bundle.payload, draft_keys=draft_keys):
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            reason=JUDGE_VISIBLE_LEAK_STATUS,
        )
    if llm_raw_response is None:
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            reason="SKIPPED_NO_LLM",
        )
    resolved_model = judge_model_id or _default_research_judge_model_id()
    scorecard = parse_and_seal_v3_verdict(
        llm_raw_response,
        bundle=bundle,
        profile=profile,
        rubric_sha256=reg.rubric_sha256,
        judge_model_id=resolved_model,
        artifact_disk_path=artifact_path,
        verify_verbatim_in=verify_verbatim_in,
    )
    return preflight, scorecard


def _verbatim_corpus_for_payload(payload: Any) -> str:
    """Build a lossless verbatim verification corpus containing both JSON and unescaped leaf text.

    ``json.dumps`` escapes newlines as ``\\n`` and quotes as ``\\"``, which causes
    genuine verbatim multi-line quotes from ``company_brief_text`` to fail exact
    substring verification unless unescaped string fields are included alongside
    the serialized JSON packet.
    """
    parts: list[str] = [json.dumps(payload, ensure_ascii=False)]

    def _collect(node: Any) -> None:
        if isinstance(node, str):
            if node:
                parts.append(node)
        elif isinstance(node, Mapping):
            for val in node.values():
                _collect(val)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _collect(item)

    _collect(payload)
    return "\n".join(parts)


def _research_judge_timeout_s(effort: str, env: Mapping[str, str]) -> int:
    """IDE CLI research judge timeout: env override > high-effort budget > standard budget."""
    raw_t = str(env.get(RESEARCH_JUDGE_TIMEOUT_ENV) or "").strip()
    if raw_t.isdigit() and int(raw_t) > 0:
        return int(raw_t)
    if str(effort or "").strip().lower() in {"high", "xhigh", "max"}:
        return HIGH_EFFORT_RESEARCH_JUDGE_TIMEOUT_S
    return DEFAULT_RESEARCH_JUDGE_TIMEOUT_S


def run_research_brief_ide_cli_judge(
    *,
    artifact_id: str,
    brief_payload: Mapping[str, Any],
    profile_token: str = "company_research_brief:company_brief_synthesis",
    author_model_family: str = "anthropic",
    required_sources: Sequence[str] = (),
    artifact_path: Path | None = None,
    openai_cli_bin: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
    draft_keys: Sequence[str] = DEFAULT_V3_DRAFT_KEYS,
) -> tuple[PreflightLintReceipt, JudgeV3Scorecard]:
    """Run Judge v3 for a company or targeting brief on the keyless headless OpenAI CLI.

    The model is the pinned research brief judge (OpenAI CLI pairing Slot 2); the reasoning effort is the
    rubric profile's, capped by that pin. The historical ``ide_cli`` name and ``BLOCKED_IDE_CLI_*``
    statuses are kept for callers. The OpenAI CLI does not report the served model, so the sealed
    verdict names the requested approved model.
    """
    from apps_research.config.model_pins import effort_rank, research_brief_judge_pin  # noqa: PLC0415
    from infrastructure.config.env_loader import snapshot_process_env  # noqa: PLC0415
    from infrastructure.sdks_mcps.openai_cli_transport import (  # noqa: PLC0415
        OPENAI_CLI_ENV_VAR,
        OpenAICliQuotaExhaustedError,
        OpenAICliTransportError,
        openai_cli_ready,
        is_openai_cli_model_quota_cooled_down,
        mark_openai_cli_model_quota_exhausted,
        run_openai_cli_structured,
    )

    reg = JudgeRubricRegistryV3.load()
    pin = research_brief_judge_pin()
    writer_family = infer_provider_family(author_model_family)
    # A judge that shares the writer's family (any gpt or OpenAI CLI author: every judge runs on the OpenAI CLI) would grade its
    # own family's text, and an unknown writer cannot be proven outside it: refused before a bundle is
    # sealed or any model time is spent.
    if writer_family in {"", "unknown"} or infer_provider_family(pin.model) == writer_family:
        preflight = run_research_brief_preflight(brief_payload, required_sources=required_sources)
        return preflight, build_self_grading_refused_v3_scorecard(
            profile=reg.get_profile(profile_token),
            rubric_sha256=reg.rubric_sha256,
            artifact_id=artifact_id,
            raw_input=brief_payload,
            author_model_family=writer_family,
            reason=JUDGE_SELF_GRADING_STATUS,
        )
    bundle, profile, prompt = build_v3_evaluation_bundle(
        profile_token=profile_token,
        artifact_id=artifact_id,
        raw_input=brief_payload,
        author_model_family=author_model_family,
        registry=reg,
        artifact_path=artifact_path,
        draft_keys=draft_keys,
    )

    def _blocked(reason: str) -> JudgeV3Scorecard:
        return build_skipped_v3_scorecard(
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            reason=reason,
        )

    preflight = run_research_brief_preflight(brief_payload, required_sources=required_sources)
    if not preflight.passed:
        return preflight, build_skipped_v3_scorecard(
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            preflight_receipt=preflight,
        )
    if judge_visible_payload_leaks(bundle.payload, draft_keys=draft_keys):
        return preflight, _blocked(JUDGE_VISIBLE_LEAK_STATUS)
    effort = str(
        get_judge_ide_router_v3().select_ide_reasoning_effort(
            profile.archetype,
            assurance_tier=profile.assurance_tier,
            profile_reasoning=profile.reasoning_effort,
        )
    ).strip().lower()
    if effort_rank(effort) < 0 or effort_rank(effort) > effort_rank(pin.reasoning_effort):
        return preflight, _blocked(JUDGE_EFFORT_ABOVE_PIN_STATUS)
    if is_openai_cli_model_quota_cooled_down(pin.model):
        return preflight, _blocked(JUDGE_QUOTA_COOLDOWN_STATUS)
    env = snapshot_process_env() if environ is None else environ
    bin_path = str(openai_cli_bin or env.get(OPENAI_CLI_ENV_VAR) or "")
    ok, _why = openai_cli_ready(bin_path or None)
    if not ok:
        return preflight, _blocked("BLOCKED_IDE_CLI_UNAVAILABLE")
    timeout_s = _research_judge_timeout_s(effort, env)
    try:
        res = run_openai_cli_structured(
            prompt,
            model=pin.model,
            json_schema=build_v3_response_schema(profile),
            effort=effort,
            timeout_s=timeout_s,
            openai_cli_bin=bin_path or None,
        )
        raw_obj = res.structured_output if isinstance(res.structured_output, dict) else res.response
        scorecard = parse_and_seal_v3_verdict(
            raw_obj,
            bundle=bundle,
            profile=profile,
            rubric_sha256=reg.rubric_sha256,
            judge_model_id=res.model_requested,
            artifact_disk_path=artifact_path,
            verify_verbatim_in=_verbatim_corpus_for_payload(bundle.payload),
            conversation_id=res.thread_id,
            usage=res.usage,
        )
        return preflight, scorecard
    except OpenAICliQuotaExhaustedError as exc:
        mark_openai_cli_model_quota_exhausted(pin.model, str(exc))
        _log.warning("research brief judge call failed [%s]: %s", exc.code, exc)
        return preflight, _blocked("BLOCKED_IDE_CLI_CALL_FAILED")
    except (OpenAICliTransportError, JudgeV3SchemaError, ValueError) as exc:
        # The status names no cause, so the cause goes to the log: a hang and a bad answer need different fixes.
        _log.warning(
            "research brief judge call failed [%s]: %s", getattr(exc, "code", "") or type(exc).__name__, str(exc)[:400]
        )
        return preflight, _blocked("BLOCKED_IDE_CLI_CALL_FAILED")


__all__ = [
    "JUDGE_EFFORT_ABOVE_PIN_STATUS",
    "JUDGE_QUOTA_COOLDOWN_STATUS",
    "JUDGE_SELF_GRADING_STATUS",
    "JUDGE_VISIBLE_LEAK_STATUS",
    "TARGETING_BRIEF_DRAFT_KEYS",
    "RESEARCH_JUDGE_TRANSPORT_ENV",
    "judge_safe_sidecar",
    "judge_visible_payload_leaks",
    "evaluate_research_brief_v3",
    "run_research_brief_ide_cli_judge",
    "run_research_brief_preflight",
]
