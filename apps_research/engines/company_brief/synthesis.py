"""LLM synthesis mixin for CompanyBriefEngine."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

from apps_research.engines.company_brief.shared import _cbe


_PROMPT_FRAME_CHARS = 6_000  # topic, JD anchors and instructions around the notes


def _notes_chars_per_topic(topic_count: int) -> int:
    """How many note characters each research topic may carry inside the prompt token ceiling."""
    cap_tokens = _cbe("_company_brief_prompt_token_cap", lambda: 36_000)()
    # The budget check estimates 3 characters per token with a 1.12 safety margin.
    budget_chars = int(cap_tokens * 3 / 1.12) - _PROMPT_FRAME_CHARS
    return max(2_000, budget_chars // max(1, topic_count))


def _fit_notes(blob: str, limit: int) -> str:
    """The notes whole, or whole leading notes up to ``limit`` characters."""
    text = str(blob or "").strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = head.rfind("\n\n")
    return (head[:cut] if cut > 0 else head).rstrip()


class _CompanyBriefSynthesisMixin:
    """Provides structured JSON synthesis, targeting-brief plans, and plain-markdown consumer briefs."""

    def _synthesize(
        self,
        *,
        topic: str,
        findings: Dict[str, str],
        jd_facets: List[str],
        depth: str,
        jd_context: Dict[str, Any] | None = None,
        jd_anchor: Optional[Path] = None,
        judge_v3_repair_guidance: str = "",
        prior_brief_plan: Mapping[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """LLM-synthesize raw research into structured facets.

        The company brief path drafts with the pinned Claude model on the
        keyless headless Claude CLI. When ``apps_rg_targeting_brief_enabled`` (env or
        jd_context), prints the apps_rg targeting brief from the plan the writer answers
        ``apps_rg_targeting_brief_v1.md`` with.
        """
        from apps_research.prompt_assembly.apps_rg_targeting_brief import (  # noqa: PLC0415
            apps_rg_targeting_brief_enabled,
        )
        from apps_research.prompt_assembly.consumer_briefs import (  # noqa: PLC0415
            consumer_brief_template_id,
        )

        consumer_template_id = consumer_brief_template_id(jd_context=jd_context)
        if apps_rg_targeting_brief_enabled(jd_context=jd_context):
            kwargs: Dict[str, Any] = {
                "topic": topic,
                "findings": findings,
                "jd_context": jd_context or {},
                "jd_anchor": jd_anchor,
            }
            if judge_v3_repair_guidance.strip():
                kwargs["judge_v3_repair_guidance"] = judge_v3_repair_guidance
            if prior_brief_plan:
                kwargs["prior_brief_plan"] = prior_brief_plan
            return self._synthesize_apps_rg_targeting_brief(**kwargs)
        base_prompt = self._build_synthesis_prompt(topic=topic, findings=findings, jd_facets=jd_facets)
        if judge_v3_repair_guidance.strip():
            base_prompt = f"{base_prompt}\n\n{judge_v3_repair_guidance.strip()}\n"
        base_synthesis = self._draft_synthesize(prompt=base_prompt, topic=topic, jd_facets=jd_facets)
        if consumer_template_id in {
            "downstream_research_substrate_v1",
            "apps_lic_research_substrate_v1",
            "apps_exec_executive_brief_v1",
        }:
            consumer_keys = {
                "downstream_research_substrate_v1": (
                    "downstream_research_substrate_text",
                    "downstream_research_substrate_disposition",
                    "downstream_research_substrate_block_reason",
                ),
                "apps_lic_research_substrate_v1": (
                    "apps_lic_research_substrate_text",
                    "apps_lic_research_substrate_disposition",
                    "apps_lic_research_substrate_block_reason",
                ),
                "apps_exec_executive_brief_v1": (
                    "apps_exec_executive_brief_text",
                    "apps_exec_executive_brief_disposition",
                    "apps_exec_executive_brief_block_reason",
                ),
            }
            consumer_output_key, consumer_disposition_key, consumer_block_reason_key = consumer_keys[
                consumer_template_id
            ]
            consumer = self._synthesize_consumer_brief(
                topic=topic,
                findings=findings,
                jd_context=jd_context or {},
                jd_anchor=jd_anchor,
                template_id=consumer_template_id,
                output_key=consumer_output_key,
                disposition_key=consumer_disposition_key,
                block_reason_key=consumer_block_reason_key,
            )
            return {**base_synthesis, **consumer}

        return base_synthesis

    def _draft_synthesize(
        self,
        *,
        prompt: str,
        topic: str,
        jd_facets: List[str],
    ) -> Dict[str, Any]:
        """Synthesize via the pinned Claude drafting model on the keyless headless Claude CLI.

        Uses the pinned apps_research briefing model. Returns the parsed
        synthesis dict on success and fails closed on transport, empty-response,
        or parse failure.
        """
        enforce_budget = _cbe("_enforce_company_brief_prompt_budget")
        model_name = _cbe("APPS_RESEARCH_BRIEF_MODEL")
        invoke_brief = _cbe("invoke_ide_cli_company_brief")
        system_prompt = _cbe("COMPANY_BRIEF_STATIC_SYSTEM_PROMPT")
        emit_marker = _cbe("_emit_company_brief_marker")
        gateway_err = _cbe("AppsResearchProviderGatewayError")
        unavailable_err = _cbe("CompanyBriefUnavailableError", RuntimeError)

        enforce_budget(prompt)
        started = time.time()
        try:
            result = invoke_brief(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                application_validator=lambda text: self._parse_synthesis(
                    text,
                    topic=topic,
                    jd_facets=jd_facets,
                ),
            )
        except gateway_err as exc:
            self.logger.info("[CompanyBriefEngine] claude_cli model=%s failed: %s", model_name, exc)
            emit_marker(
                accepted=False,
                model_used=model_name,
                fallback_reason=str(exc.receipt.get("validation_reason") or "claude_cli_exception"),
                latency_ms=(time.time() - started) * 1000.0,
            )
            raise unavailable_err(
                f"{topic}: Claude CLI synthesis failed for model={model_name}: {type(exc).__name__}: {exc}"
            ) from exc
        observed_model = str(result.receipt["observed_model"])
        self._last_company_brief_generation_model_observed = observed_model
        self._last_company_brief_generation_provider_receipt = dict(result.receipt)
        emit_marker(
            accepted=True,
            model_used=observed_model,
            fallback_reason="none",
            latency_ms=(time.time() - started) * 1000.0,
        )
        return dict(result.output)

    def _synthesize_consumer_brief(
        self,
        *,
        topic: str,
        findings: Dict[str, str],
        jd_context: Dict[str, Any],
        jd_anchor: Optional[Path],
        template_id: str,
        output_key: str,
        disposition_key: str,
        block_reason_key: str,
        gate_verdict: str = "",
        gate_reason: str = "",
    ) -> Dict[str, Any]:
        """Synthesize a compact downstream consumer brief."""
        from apps_research.prompt_assembly.consumer_briefs import (  # noqa: PLC0415
            build_consumer_brief_prompt,
            extract_jd_text,
            format_research_findings,
        )
        from apps_research.types.apps_rg_targeting_brief_contract import (  # noqa: PLC0415
            normalize_markdown_brief_text,
        )

        unavailable_err = _cbe("CompanyBriefUnavailableError", RuntimeError)
        company_name = str(jd_context.get("company_name") or "").strip() or topic
        jd_text = extract_jd_text(jd_context=jd_context, jd_anchor=jd_anchor)
        research_notes = format_research_findings(findings)
        has_research = bool(research_notes.strip())
        gate_failed = str(gate_verdict).upper() in {"FAIL", "EMPTY", "CONFLICTED"}
        if not has_research or gate_failed:
            raise unavailable_err(
                f"{company_name}: consumer brief blocked: "
                f"{gate_reason or ('c0_support_gate_failed' if gate_failed else 'no_grounded_research_for_company')}"
            )

        prompt = build_consumer_brief_prompt(
            template_id=template_id,
            jd_text=jd_text,
            research_notes=research_notes,
            target_entity=company_name,
        )
        text = self._call_llm_plain_markdown(prompt).strip()
        if not text or text.upper().startswith("BLOCKED:"):
            raise unavailable_err(
                f"{company_name}: consumer brief synthesis returned "
                f"{text[:120] if text else 'synthesis_returned_empty'}"
            )

        brief_profile = "apps_lic" if template_id == "apps_lic_research_substrate_v1" else "apps_rg"
        text = normalize_markdown_brief_text(text, profile=brief_profile)
        return {
            "synthesis_template": template_id,
            "consumer_brief_template_id": template_id,
            "consumer_brief_output_key": output_key,
            output_key: text,
            "company_brief_text": text,
            disposition_key: "SEALED",
        }

    def _call_llm_plain_markdown(self, prompt: str) -> str:
        """Claude CLI drafting route for plain-text consumer briefs."""
        return self._draft_synthesize_plain(prompt=prompt)

    def _draft_synthesize_plain(self, *, prompt: str) -> str:
        from apps_research.prompt_assembly.consumer_briefs import (  # noqa: PLC0415
            CONSUMER_BRIEF_STATIC_SYSTEM_PROMPT,
        )

        result = self._invoke_targeting_writer(
            prompt=prompt, system_prompt=CONSUMER_BRIEF_STATIC_SYSTEM_PROMPT, application_validator=lambda text: text
        )
        return str(result.output)

    def _call_llm_brief_plan(self, prompt: str) -> Any:
        """The targeting-brief writer's answer: the JSON object of ``BRIEF_PLAN_SCHEMA``."""
        from apps_research.engines.company_brief.brief_plan import BRIEF_PLAN_SCHEMA  # noqa: PLC0415
        from apps_research.prompt_assembly.apps_rg_targeting_brief import (  # noqa: PLC0415
            TARGETING_BRIEF_STATIC_SYSTEM_PROMPT,
        )

        return self._invoke_targeting_writer(
            prompt=prompt, system_prompt=TARGETING_BRIEF_STATIC_SYSTEM_PROMPT, json_schema=BRIEF_PLAN_SCHEMA
        ).parsed

    def _invoke_targeting_writer(
        self,
        *,
        prompt: str,
        system_prompt: str,
        json_schema: Dict[str, Any] | None = None,
        application_validator: Callable[[Any], Any] | None = None,
    ) -> Any:
        """One writer call; records the model that answered and its receipt, and fails closed."""
        enforce_budget = _cbe("_enforce_company_brief_prompt_budget")
        model_name = _cbe("APPS_RESEARCH_BRIEF_MODEL")
        invoke_brief = _cbe("invoke_ide_cli_company_brief")
        gateway_err = _cbe("AppsResearchProviderGatewayError")
        unavailable_err = _cbe("CompanyBriefUnavailableError", RuntimeError)

        enforce_budget(prompt)
        options: Dict[str, Any] = {}
        if json_schema is not None:
            options["json_schema"] = json_schema
        if application_validator is not None:
            options["application_validator"] = application_validator
        try:
            result = invoke_brief(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                **options,
            )
        except gateway_err as exc:
            self.logger.info(
                "[CompanyBriefEngine] targeting brief claude_cli model=%s failed: %s",
                model_name,
                exc,
            )
            raise unavailable_err(
                f"targeting brief Claude CLI synthesis failed for model={model_name}: {type(exc).__name__}: {exc}"
            ) from exc
        self._last_targeting_generation_model_observed = str(result.receipt["observed_model"])
        self._last_targeting_generation_provider_receipt = dict(result.receipt)
        return result

    @staticmethod
    def _build_synthesis_prompt(
        *, topic: str, findings: Dict[str, str], jd_facets: List[str]
    ) -> str:
        # Each topic gets an equal share of the prompt budget, so all retrieved notes reach the writer and a
        # long topic is cut at a note boundary rather than refused whole by the budget check.
        share = _notes_chars_per_topic(len(findings))
        joined = "\n\n".join(
            f"### {facet}\n{_fit_notes(blob, share) or '(no research available)'}"
            for facet, blob in findings.items()
        )
        jd_hint = ", ".join(jd_facets[:25]) if jd_facets else "(none provided)"
        return (
            f"Target company: {topic}\n"
            f"Job-description anchor terms (for relevance weighting): {jd_hint}\n\n"
            f"Research notes:\n{joined}\n\n"
            "Synthesize and return the structured JSON company brief matching the required system schema."
        )

    def _parse_synthesis(
        self, text: str, *, topic: str, jd_facets: List[str]
    ) -> Dict[str, Any]:
        unavailable_err = _cbe("CompanyBriefUnavailableError", RuntimeError)
        try:
            first = text.find("{")
            last = text.rfind("}")
            if first >= 0 and last > first:
                return json.loads(text[first : last + 1])
        except (json.JSONDecodeError, ValueError) as exc:
            self.logger.warning("[CompanyBriefEngine] could not parse LLM JSON: %s", exc)
        raise unavailable_err(f"{topic}: structured synthesis JSON parse failed")

    @staticmethod
    def _stub_synthesis(*, topic: str, jd_facets: List[str]) -> Dict[str, Any]:
        unavailable_err = _cbe("CompanyBriefUnavailableError", RuntimeError)
        raise unavailable_err(f"{topic}: stub synthesis disabled")


__all__ = ["_CompanyBriefSynthesisMixin"]
