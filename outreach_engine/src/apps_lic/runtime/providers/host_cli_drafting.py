"""Model-drafted outreach touches through the keyless headless host CLI (apps_lic drafting seam).

Operator policy (12/18/2026): Claude models draft, OpenAI CLI models judge, no commercial API anywhere.

- A touch is drafted by an approved Claude model (``drafting_model_ssot``) through the operator's
  signed-in Claude Code CLI (``infrastructure.sdks_mcps.host_cli_drafting_transport.run_claude``).
  Nothing here reads a provider key or calls an HTTP API.
- The prompt is the governed 8-slot outreach prompt (``prompt_assembly.compile_outreach_prompt``)
  built from the same inputs the deterministic composer uses: the candidate's verified facts (C0,
  ``[fact_id:...]`` tagged), the target opportunity, the channel, the persona and the sealed
  briefing (U0, fenced as untrusted). The response is constrained to the R0 JSON schema and parsed
  through ``OutreachProviderGateway._normalize_output``.
- Cited fact ids must be a subset of the candidate's verified (provenance-bound) facts; anything
  else fails closed with :class:`DraftFactCitationError`. The model never adds facts.
- The deterministic validation, repair and judges run unchanged on the result.

The deterministic template composer stays only for the explicit offline mode (``--offline-smoke``)
and for pytest without a configured CLI; its drafts are labelled ``offline_template`` and are never
reported as model-drafted.
"""

from __future__ import annotations

import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from infrastructure.config.env_loader import snapshot_process_env
from infrastructure.sdks_mcps.drafting_model_ssot import (
    CommercialLLMEgressBlocked,
    approved_drafting_model_label,
)
from infrastructure.sdks_mcps.host_cli_drafting_transport import (
    CLAUDE_CLI_ENV_VAR,
    ClaudeResult,
    TRANSPORT_ID as CLI_DRAFTING_TRANSPORT,
    claude_cli_ready,
    run_claude,
)

from apps_lic.domain.models import AudiencePersona, CandidateProfile, ChannelType, TargetOpportunity
from apps_lic.domain.validators import _CHANNEL_MAX_CHARS
from apps_lic.prompt_assembly.compiler import OutreachPromptCompiler
from apps_lic.prompt_assembly.contracts import R0_REQUIRED_FIELDS
from apps_lic.runtime.model_registry import OutreachModelRegistry
from apps_lic.runtime.providers.provider_gateway import (
    GatewayDispatchRequest,
    OutreachProviderGateway,
)

DRAFTING_TRANSPORT_ENV = "APPS_LIC_DRAFTING_TRANSPORT"
OFFLINE_TEMPLATE_TRANSPORT = "offline_template"
_VALID_TRANSPORTS = frozenset({CLI_DRAFTING_TRANSPORT, OFFLINE_TEMPLATE_TRANSPORT})
_EXECUTIVE_ROLE = "executive_outreach_generator"
_RECRUITER_ROLE = "recruiter_outreach_generator"


class LicDraftingError(RuntimeError):
    """A model-drafted outreach touch could not be produced; the run fails closed."""

    code = "LIC_DRAFTING_FAILED"


class LicDraftingUnavailable(LicDraftingError):
    """The drafting CLI is not configured; production runs must not fall back to templates."""

    code = "LIC_DRAFTING_CLI_UNAVAILABLE"


class DraftFactCitationError(LicDraftingError):
    """The drafted touch cites a fact id outside the candidate's verified facts."""

    code = "LIC_DRAFT_UNVERIFIED_FACT_CITATION"


def _in_pytest(env: Mapping[str, str]) -> bool:
    return bool(env.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules)


def drafting_config(config_path: Path | str | None = None) -> dict[str, Any]:
    cfg = OutreachModelRegistry.get_profiles(config_path).get("cli_drafting") or {}
    return dict(cfg) if isinstance(cfg, Mapping) else {}


def resolve_lic_drafting_transport(
    *,
    offline_smoke: bool = False,
    environ: Mapping[str, str] | None = None,
    config_path: Path | str | None = None,
) -> str:
    """Return ``claude_cli`` (model drafting) or ``offline_template`` (labelled offline composer).

    Production (outside pytest, not ``--offline-smoke``) always drafts with the CLI; the offline
    template can only be selected by the explicit offline mode or inside pytest.
    """
    env = snapshot_process_env() if environ is None else environ
    if offline_smoke:
        return OFFLINE_TEMPLATE_TRANSPORT
    raw = str(env.get(DRAFTING_TRANSPORT_ENV) or "").strip().lower()
    if raw in {"external_api", "api", "anthropic_api", "openai"}:
        raise CommercialLLMEgressBlocked(f"apps_lic drafting transport {raw!r}")
    if raw and raw not in _VALID_TRANSPORTS:
        raise LicDraftingError(f"Unknown {DRAFTING_TRANSPORT_ENV}={raw!r}; expected {sorted(_VALID_TRANSPORTS)}")
    in_pytest = _in_pytest(env)
    if raw == OFFLINE_TEMPLATE_TRANSPORT:
        if not in_pytest:
            raise LicDraftingError(
                f"{DRAFTING_TRANSPORT_ENV}=offline_template is only honoured in tests; use --offline-smoke "
                "for an offline run (its drafts are labelled offline, never model-drafted)."
            )
        return OFFLINE_TEMPLATE_TRANSPORT
    configured = str(drafting_config(config_path).get("transport") or CLI_DRAFTING_TRANSPORT).strip().lower()
    if configured == "external_api":
        raise CommercialLLMEgressBlocked("apps_lic cli_drafting.transport external_api")
    if configured != CLI_DRAFTING_TRANSPORT:
        raise LicDraftingError(f"cli_drafting.transport must be {CLI_DRAFTING_TRANSPORT!r}, got {configured!r}")
    if raw == CLI_DRAFTING_TRANSPORT or not in_pytest:
        return CLI_DRAFTING_TRANSPORT
    cli_var = str(drafting_config(config_path).get("cli_env_var") or CLAUDE_CLI_ENV_VAR)
    cli_bin = str(env.get(cli_var) or "").strip()
    if cli_bin and claude_cli_ready(cli_bin)[0]:
        return CLI_DRAFTING_TRANSPORT
    return OFFLINE_TEMPLATE_TRANSPORT


def drafting_cli_preflight(*, config_path: Path | str | None = None) -> tuple[bool, str]:
    """Cheap readiness check for production runs (does not call a model)."""
    cfg = drafting_config(config_path)
    cli_bin = str(snapshot_process_env().get(str(cfg.get("cli_env_var") or CLAUDE_CLI_ENV_VAR)) or "") or None
    return claude_cli_ready(cli_bin, allow_desktop_bundle=bool(cfg.get("allow_desktop_bundle", False)))


def require_drafting_cli_ready(*, offline_smoke: bool = False, config_path: Path | str | None = None) -> str:
    """Production preflight: fail closed with a clear message when the drafting CLI is unavailable."""
    transport = resolve_lic_drafting_transport(offline_smoke=offline_smoke, config_path=config_path)
    if transport == CLI_DRAFTING_TRANSPORT:
        ok, why = drafting_cli_preflight(config_path=config_path)
        if not ok:
            raise LicDraftingUnavailable(
                "DRAFTING_CLI_UNAVAILABLE: outreach drafts are written only by an approved Claude model through "
                f"the signed-in, keyless Claude Code CLI ({why}). Sign in with `claude` then /login, or run "
                "--offline-smoke for a labelled offline template run (never model-drafted)."
            )
    return transport


def cli_json_schema(r0_schema: Mapping[str, Any]) -> dict[str, Any]:
    """R0 schema as the Claude CLI accepts it: the CLI's validator rejects the draft-2020-12 ``$schema``
    meta reference, so only that key is dropped; the field contract itself is unchanged."""
    return {k: v for k, v in dict(r0_schema).items() if k != "$schema"}


@dataclass(frozen=True)
class DraftingProvenance:
    """Who wrote a touch: the model through the CLI, or the labelled offline template."""

    transport: str
    model_drafted: bool
    touch_number: int
    attempt: int = 0
    role: str = ""
    drafter_family: str = ""
    model_requested: str = ""
    model_reported: str = ""
    drafting_model_label: str = ""
    session_id: str | None = None
    prompt_hash: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    duration_seconds: float | None = None
    feedback_applied: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["feedback_applied"] = list(self.feedback_applied)
        return out


def offline_template_provenance(touch_number: int, *, attempt: int = 0) -> dict[str, Any]:
    return DraftingProvenance(
        transport=OFFLINE_TEMPLATE_TRANSPORT,
        model_drafted=False,
        touch_number=int(touch_number),
        attempt=int(attempt),
    ).to_dict()


@dataclass(frozen=True)
class DraftedTouch:
    subject: str
    body: str
    fact_ids: list[str]
    provenance: dict[str, Any]
    metric_bindings: dict[str, str] = field(default_factory=dict)


_TOUCH_BRIEFS: dict[int, str] = {
    1: (
        "Touch 1 (initial note): open with a sharp, specific observation about the company's stated priority, "
        "connect it to 1-2 of the verified facts in C0, and close with one low-friction peer question."
    ),
    2: (
        "Touch 2 (follow-up, a few days later): briefly follow up on the earlier note, add ONE different verified "
        "proof point from C0 than touch 1 would lead with, and close with a short question about a brief conversation."
    ),
    3: (
        "Touch 3 (polite close): acknowledge that timing may not be right, cite no new facts unless essential, "
        "keep it short and warm, and close with a question offering to reconnect later."
    ),
}


def _persona_role(persona: AudiencePersona | None) -> str:
    return _RECRUITER_ROLE if persona == AudiencePersona.EXECUTIVE_RECRUITER else _EXECUTIVE_ROLE


# Role placeholders the mission loaders use when no person is named; they must never be greeted by name.
_PLACEHOLDER_NAME_TOKENS = frozenset(
    {"executive", "hiring", "leader", "talent", "lead", "partner", "stakeholder", "team", "recruiter", "manager"}
)


def salutation_for(recipient_name: str | None) -> str:
    """Return a peer greeting: first name only for a real person ("Hi Charles,"), else a plain "Hi,".

    A full-name greeting ("Hi Charles Morris,") reads as mail-merge filler, so the drafter is told to use
    the first name; role placeholders such as "Executive Hiring Leader" get no name at all.
    """
    tokens = [t for t in str(recipient_name or "").replace(",", " ").split() if t]
    if not tokens or any(t.lower().strip(".") in _PLACEHOLDER_NAME_TOKENS for t in tokens):
        return "Hi,"
    return f"Hi {tokens[0]},"


def opportunity_briefing_evidence(opportunity: TargetOpportunity) -> tuple[str, bool]:
    """The opportunity context the drafter is given (verified briefing only); judges see the same text."""
    return _briefing_for_prompt(opportunity)


def _briefing_for_prompt(opportunity: TargetOpportunity) -> tuple[str, bool]:
    sealed = getattr(opportunity, "sealed_resolution", None) or {}
    is_verified = bool(sealed.get("is_verified", True))
    if sealed.get("resolution_source") == "HERMETIC_FALLBACK":
        is_verified = False
    brief_text = str(getattr(opportunity, "briefing_text", "") or "")
    if "UNVERIFIED OFFLINE FALLBACK" in brief_text:
        is_verified = False
    lines = [
        f"Company: {opportunity.company_name}",
        f"Role: {opportunity.role_title}",
        f"Industry: {opportunity.industry}",
        f"Recipient: {opportunity.recipient_name} ({opportunity.recipient_title})",
        f"Recipient class: {getattr(opportunity.recipient_class, 'value', opportunity.recipient_class)}",
        f"Relationship: {getattr(opportunity.relationship_distance, 'value', opportunity.relationship_distance)}",
        f"Briefing verified: {'yes' if is_verified else 'no'}",
    ]
    if is_verified and opportunity.strategic_priorities:
        lines.append("Verified strategic priorities: " + "; ".join(str(p) for p in opportunity.strategic_priorities))
    if is_verified and brief_text.strip():
        lines.append("Sealed briefing:\n" + brief_text.strip())
    return "\n".join(lines), is_verified


class HostCliOutreachDrafter:
    """Draft one outreach touch with an approved Claude model through the headless CLI."""

    def __init__(
        self,
        *,
        config_path: Path | str | None = None,
        runner: Callable[..., ClaudeResult] = run_claude,
        claude_bin: str | os.PathLike[str] | None = None,
    ) -> None:
        self._config_path = config_path
        self._runner = runner
        self._claude_bin = claude_bin
        self._compiler = OutreachPromptCompiler()

    def _role_entry(self, role: str) -> Mapping[str, Any]:
        entry = (OutreachModelRegistry.get_profiles(self._config_path).get("profiles") or {}).get(role) or {}
        return entry if isinstance(entry, Mapping) else {}

    def resolve_drafting_pin(self, persona: AudiencePersona | None) -> tuple[str, str, str, str]:
        """Return (role, model, label, effort); unapproved or keyed lanes fail closed before launch."""
        role = _persona_role(persona)
        pin = OutreachModelRegistry.get_model_pin(role, self._config_path)
        entry = self._role_entry(role)
        transport = str(entry.get("transport") or "").strip().lower()
        if transport != CLI_DRAFTING_TRANSPORT:
            if transport == "external_api" or str(entry.get("provider_class") or "") == "external_api":
                raise CommercialLLMEgressBlocked(f"apps_lic {role} keyed drafting lane")
            raise LicDraftingError(f"{role} must draft on transport {CLI_DRAFTING_TRANSPORT!r}, got {transport!r}")
        if pin.backup_model or pin.backup_provider:
            raise CommercialLLMEgressBlocked(f"apps_lic {role} backup lane {pin.backup_model or pin.backup_provider!r}")
        label = approved_drafting_model_label(pin.model)
        return role, pin.model, label, pin.reasoning_effort

    def build_prompt(
        self,
        *,
        candidate: CandidateProfile,
        opportunity: TargetOpportunity,
        channel: ChannelType,
        persona: AudiencePersona | None,
        touch_number: int,
        prior_subject: str = "",
        feedback: Sequence[str] = (),
    ) -> tuple[Any, set[str]]:
        facts = list(candidate.grounded_facts)
        if not facts:
            raise LicDraftingError("Candidate has no verified, provenance-bound facts to draft from (fail closed).")
        allowed = {f.fact_id for f in facts}
        c0 = [
            f"[fact_id:{f.fact_id}] {f.statement}" + (f" (metric: {f.metric})" if getattr(f, "metric", None) else "")
            for f in facts
        ]
        ceiling = _CHANNEL_MAX_CHARS.get(channel, 2000)
        persona_val = getattr(persona, "value", persona) or AudiencePersona.EXECUTIVE_CONTACT.value
        subject_rule = (
            "subject must be an empty string (LinkedIn connection notes have no subject)."
            if channel == ChannelType.LINKEDIN_CONNECTION
            else (
                f"subject must be exactly 'Re: {prior_subject}'." if (touch_number == 2 and prior_subject)
                else "subject is a short, specific line (no clickbait)."
            )
        )
        greeting = salutation_for(opportunity.recipient_name)
        i0_parts = [
            self._compiler.default_slot_body("I0"),
            "TOUCH CONTRACT:",
            f"- {_TOUCH_BRIEFS.get(int(touch_number), _TOUCH_BRIEFS[3])}",
            f"- Channel: {channel.value}; body at most {ceiling} characters; {subject_rule}",
            f"- Start the body with '{greeting}' (first name only, never the full name) and end it with a "
            "question mark. No signature, no sign-off.",
            f"- Audience persona: {persona_val}. Peer-to-peer tone; never subordinate, salesy, or flattering.",
            "- Use only the [fact_id:...] facts in C0 and list every fact you use in cited_fact_ids. "
            "Do not add employers, titles, metrics, or company facts that are not in C0 or the verified briefing.",
            "- Mention company priorities only when the briefing says it is verified.",
            f"- touch_number must be {int(touch_number)}; metric_bindings maps each metric you quote to its fact_id.",
        ]
        if feedback:
            i0_parts.append("PREVIOUS ATTEMPT FAILED THESE CHECKS (fix every one):")
            i0_parts.extend(f"- {str(item)[:300]}" for item in list(feedback)[:12] if str(item).strip())
        brief, _verified = _briefing_for_prompt(opportunity)
        compiled = self._compiler.compile(
            template_id=f"apps_lic_touch_{int(touch_number)}_{channel.value}",
            touch_number=int(touch_number),
            i0="\n".join(p for p in i0_parts if p),
            c0=c0,
            untrusted_brief=brief,
            allowed_fact_ids=allowed,
        )
        return compiled, allowed

    def draft_touch(
        self,
        *,
        candidate: CandidateProfile,
        opportunity: TargetOpportunity,
        channel: ChannelType,
        persona: AudiencePersona | None,
        touch_number: int,
        prior_subject: str = "",
        feedback: Sequence[str] = (),
        attempt: int = 0,
    ) -> DraftedTouch:
        role, model, label, effort = self.resolve_drafting_pin(persona)
        compiled, allowed = self.build_prompt(
            candidate=candidate,
            opportunity=opportunity,
            channel=channel,
            persona=persona,
            touch_number=touch_number,
            prior_subject=prior_subject,
            feedback=feedback,
        )
        cfg = drafting_config(self._config_path)
        timeout_s = int(cfg.get("timeout_s") or 600)
        allow_bundle = bool(cfg.get("allow_desktop_bundle", False))
        holder: dict[str, ClaudeResult] = {}

        def _transport(req: GatewayDispatchRequest, _pin: Any, _provider: str, active_model: str) -> Any:
            result = self._runner(
                req.rendered_prompt,
                model=active_model,
                json_schema=cli_json_schema(compiled.r0_json_schema),
                effort=effort,
                timeout_s=timeout_s,
                claude_bin=self._claude_bin,
                allow_desktop_bundle=allow_bundle,
            )
            holder["result"] = result
            return result.structured_output if isinstance(result.structured_output, Mapping) else result.response

        gateway = OutreachProviderGateway(config_path=self._config_path, transport_fn=_transport)
        request = GatewayDispatchRequest.from_compiled_prompt(
            compiled, lane=role, touch_number=int(touch_number), fault_inject_override=""
        )
        try:
            response = gateway.dispatch(request)
        except CommercialLLMEgressBlocked:
            raise
        except Exception as exc:  # guardian: allow-broad-exception -- every transport/gateway failure fails the draft closed with its cause
            raise LicDraftingError(f"Touch {touch_number} drafting failed closed: {exc}") from exc
        result = holder.get("result")
        if result is None or response.used_fallback:
            raise LicDraftingError(f"Touch {touch_number} drafting produced no CLI receipt (fail closed).")
        payload = dict(response.structured_output or {})
        missing = [f for f in R0_REQUIRED_FIELDS if f not in payload]
        if missing:
            raise LicDraftingError(f"Touch {touch_number} draft is missing R0 fields {missing} (fail closed).")
        try:
            got_touch = int(payload.get("touch_number"))
        except (TypeError, ValueError) as exc:
            raise LicDraftingError(f"Touch {touch_number} draft has a non-integer touch_number.") from exc
        if got_touch != int(touch_number):
            raise LicDraftingError(f"Draft answered touch {got_touch}, expected touch {touch_number} (fail closed).")
        body = payload.get("body")
        subject = payload.get("subject")
        cited = payload.get("cited_fact_ids")
        bindings = payload.get("metric_bindings")
        if not isinstance(body, str) or not body.strip() or not isinstance(subject, str):
            raise LicDraftingError(f"Touch {touch_number} draft has an empty body or a non-string subject.")
        if not isinstance(cited, list) or not all(isinstance(x, str) for x in cited):
            raise LicDraftingError(f"Touch {touch_number} draft cited_fact_ids is not a list of strings.")
        if not isinstance(bindings, Mapping):
            raise LicDraftingError(f"Touch {touch_number} draft metric_bindings is not an object.")
        fact_ids: list[str] = []
        for fid in (x.strip() for x in cited):
            if fid and fid not in fact_ids:
                fact_ids.append(fid)
        unverified = [f for f in fact_ids if f not in allowed]
        bound = [str(v).strip() for v in bindings.values() if str(v).strip()]
        unverified.extend(f for f in bound if f not in allowed and f not in unverified)
        if unverified:
            raise DraftFactCitationError(
                f"Touch {touch_number} cites fact ids outside the verified facts: {sorted(set(unverified))} (fail closed)."
            )
        if channel == ChannelType.LINKEDIN_CONNECTION:
            subject = ""
        provenance = DraftingProvenance(
            transport=result.transport,
            model_drafted=True,
            touch_number=int(touch_number),
            attempt=int(attempt),
            role=role,
            drafter_family=OutreachModelRegistry.normalize_provider_family(result.model_reported or model),
            model_requested=model,
            model_reported=result.model_reported,
            drafting_model_label=result.drafting_model_label or label,
            session_id=result.session_id,
            prompt_hash=compiled.prompt_hash,
            usage=dict(result.usage),
            duration_seconds=result.duration_seconds,
            feedback_applied=tuple(str(x) for x in feedback),
        )
        return DraftedTouch(
            subject=subject.strip(),
            body=body.strip(),
            fact_ids=fact_ids,
            provenance=provenance.to_dict(),
            metric_bindings={str(k): str(v) for k, v in bindings.items()},
        )


def summarize_drafting_provenance(provenances: Sequence[Mapping[str, Any] | None]) -> dict[str, Any]:
    """Collapse per-touch provenance into the run receipt ``drafting`` block."""
    items = [dict(p) for p in provenances if isinstance(p, Mapping) and p]
    transports = sorted({str(p.get("transport") or "") for p in items if p.get("transport")})
    model_drafted = bool(items) and all(bool(p.get("model_drafted")) for p in items)
    return {
        "transport": transports[0] if len(transports) == 1 else ("mixed" if transports else "none"),
        "model_drafted": model_drafted,
        "execution_label": "MODEL_DRAFTED" if model_drafted else "OFFLINE_TEMPLATE_NOT_MODEL_DRAFTED",
        "drafting_model_labels": sorted({str(p["drafting_model_label"]) for p in items if p.get("drafting_model_label")}),
        "models_reported": sorted({str(p["model_reported"]) for p in items if p.get("model_reported")}),
        "session_ids": [str(p["session_id"]) for p in items if p.get("session_id")],
        "touches": items,
    }


__all__ = [
    "CLI_DRAFTING_TRANSPORT",
    "DRAFTING_TRANSPORT_ENV",
    "DraftFactCitationError",
    "DraftedTouch",
    "DraftingProvenance",
    "HostCliOutreachDrafter",
    "LicDraftingError",
    "LicDraftingUnavailable",
    "OFFLINE_TEMPLATE_TRANSPORT",
    "drafting_cli_preflight",
    "drafting_config",
    "offline_template_provenance",
    "require_drafting_cli_ready",
    "resolve_lic_drafting_transport",
    "summarize_drafting_provenance",
]
