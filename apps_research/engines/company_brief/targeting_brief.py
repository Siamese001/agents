"""Apps RG targeting brief: the writer's plan, the printed brief, its repair, its sidecar, and the X2 judge.

The writer picks source facts by number and writes a few short phrases (``brief_plan``); the program
prints the brief. The first draft and the judge repair go through one path: one answer, one correction
that names every problem, then the run stops.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from apps_research.engines.company_brief.brief_attempts import BriefAttemptLog
from apps_research.engines.company_brief.brief_facts import FactSheet, collect_brief_facts
from apps_research.engines.company_brief.brief_plan import (
    BriefInputs,
    BriefItem,
    ComposedBrief,
    compose_brief,
    locate_passage,
    numbered_facts,
)
from apps_research.engines.company_brief.shared import _cbe

_SAME_BRIEF_PROBLEM = "this answer prints the same briefing the reviewers rejected; change what they rejected"


def _correction_prompt(prompt: str, *, answer: Any, problems: tuple[str, ...], company_name: str) -> str:
    """The same request again, with the refused answer and every problem found in it."""
    lines = [
        prompt,
        "",
        "YOUR LAST ANSWER WAS REFUSED BEFORE ANYONE READ IT. This is the only correction.",
        "Your last answer (data):",
        json.dumps(answer, ensure_ascii=False),
        "",
        "What is wrong with it:",
        *(f"- {problem}" for problem in problems),
        "",
        "Answer with the whole JSON object again. Fix every problem listed, and keep the rest as it was.",
    ]
    if isinstance(answer, Mapping) and answer.get("company_identified") is False:
        lines.append(
            f"The research passed the check that it covers {company_name!r}. When several organizations share that "
            "name, pick the facts about the one in the JD's industry and ignore the others."
        )
    return "\n".join(lines)


class _CompanyBriefTargetingBriefMixin:
    """Writes, seals and judges the apps_rg targeting brief."""

    def _synthesize_apps_rg_targeting_brief(
        self,
        *,
        topic: str,
        findings: Dict[str, str],
        jd_context: Dict[str, Any],
        jd_anchor: Optional[Path],
        gate_verdict: str = "",
        gate_reason: str = "",
        judge_v3_repair_guidance: str = "",
        prior_brief_plan: Mapping[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """Synthesize the apps_rg briefing packet as a sealed markdown artifact.

        The company is identified strictly from ``company_name`` (falls back to
        ``topic`` only when absent) so the JD/role never pollutes company
        identification. The JD is passed as relevance context only.

        ``prior_brief_plan`` is the ``apps_rg_targeting_brief_plan`` of the brief a judge rejected; with
        it, ``judge_v3_repair_guidance`` says what to change.
        """
        from apps_research.integrations.apps_rg_handoff import (  # noqa: PLC0415
            x2_judge_receipt_passes,
        )
        from apps_research.prompt_assembly.apps_rg_targeting_brief import (  # noqa: PLC0415
            build_targeting_brief_prompt,
            extract_jd_text,
            format_research_findings,
        )
        from apps_research.types.apps_rg_targeting_brief_contract import (  # noqa: PLC0415
            BriefStatus,
            assess_targeting_brief_semantics,
        )

        unavailable_err = _cbe("CompanyBriefUnavailableError", RuntimeError)
        company_name = str(jd_context.get("company_name") or "").strip() or topic
        jd_text = extract_jd_text(jd_context=jd_context, jd_anchor=jd_anchor)
        # The prompts and judges read a copy cut to their budget; the freeze and the reuse of a brief check
        # it against the whole job description, so it is written against the whole one too.
        whole_jd_text = extract_jd_text(jd_context=jd_context, jd_anchor=jd_anchor, max_chars=0)
        research_notes = format_research_findings(findings)
        is_repair = bool(judge_v3_repair_guidance.strip())
        attempt_log = self._attempt_log()
        attempt_log.begin(
            kind="judge_repair" if is_repair else "first_draft",
            jd_text=jd_text,
            research_notes=research_notes,
        )
        has_research = bool(research_notes.strip())
        gate_failed = str(gate_verdict).upper() in {"FAIL", "EMPTY", "CONFLICTED"}
        if not has_research or gate_failed:
            raise unavailable_err(
                f"{company_name}: apps_rg targeting brief blocked: "
                f"{gate_reason or ('c0_support_gate_failed' if gate_failed else 'no_grounded_research_for_company')}"
            )
        sheet = collect_brief_facts(research_notes, jd_text=whole_jd_text)
        attempt_log.fact_sheet(sheet)
        if not sheet.facts:
            raise unavailable_err(
                f"{company_name}: apps_rg targeting brief blocked: no_usable_fact_with_a_source_page; "
                f"left_out={len(sheet.left_out)}"
            )
        inputs = BriefInputs(
            topic=topic,
            company_name=company_name,
            job_title=str(jd_context.get("job_title") or jd_context.get("role") or "").strip(),
            jd_text=whole_jd_text,
            research_notes=research_notes,
            sheet=sheet,
        )
        # A job's frozen brief is reused before retrieval (frozen_reuse); a request that reaches
        # synthesis writes a fresh brief, judged below.
        prompt = build_targeting_brief_prompt(
            jd_text=jd_text, numbered_facts=numbered_facts(sheet), target_entity=company_name
        )
        rejected_text = ""
        if is_repair:
            prior = dict(prior_brief_plan or {})
            rejected_text = str(prior.get("text") or "")
            prompt = "\n\n".join(
                [
                    prompt,
                    "THE BRIEFING THAT WAS REJECTED (data)\nYour answer was:\n"
                    f"{json.dumps(prior.get('answer'), ensure_ascii=False)}\nIt was printed as:\n{rejected_text}",
                    judge_v3_repair_guidance.strip(),
                ]
            )
        answer, brief = self._write_brief(
            prompt=prompt, inputs=inputs, step="judge_repair" if is_repair else "draft", rejected_text=rejected_text
        )
        sealed = brief.sealed
        semantic_assessment = assess_targeting_brief_semantics(
            sealed.company_brief_text,
            jd_text=jd_text,
            research_notes=research_notes,
            source_family_keys=tuple(findings.keys()),
            profile="apps_rg",
        )
        source_register = [
            {
                "family": family,
                "has_content": bool((blob or "").strip()),
                "char_count": len((blob or "").strip()),
            }
            for family, blob in sorted(findings.items(), key=lambda item: item[0])
        ]
        x2_judge_receipt = self._run_apps_rg_handoff_x2_judge(
            brief_text=sealed.company_brief_text,
            jd_text=jd_text,
            research_notes=research_notes,
            source_register=source_register,
        )
        attempt_log.handoff_verdict(draft_text=sealed.company_brief_text, receipt=x2_judge_receipt)
        if not x2_judge_receipt_passes(x2_judge_receipt):
            diagnostic_ref = self._persist_x2_blocked_receipt(
                company_name=company_name,
                brief_text=sealed.company_brief_text,
                jd_text=jd_text,
                x2_judge_receipt=x2_judge_receipt,
                source_register=source_register,
            )
            diagnostic_suffix = f"; diagnostic_ref={diagnostic_ref}" if diagnostic_ref else ""
            raise unavailable_err(
                f"{company_name}: apps_rg targeting brief X2 judge failed: "
                f"{x2_judge_receipt.get('status', 'MISSING_RECEIPT')}; "
                f"reason={x2_judge_receipt.get('reason', 'missing_model_backed_pass')}"
                f"{diagnostic_suffix}"
            )
        model_name = str(
            getattr(self, "_last_targeting_generation_model_observed", "") or ""
        ).strip()
        if not model_name:
            raise unavailable_err(
                f"{company_name}: targeting brief generation model was not observed"
            )
        return {
            "synthesis_template": "apps_rg_targeting_brief_synthesis_v1",
            "apps_rg_targeting_brief_markdown": sealed.company_brief_text,
            "apps_rg_targeting_brief_sidecar": self._build_targeting_brief_sidecar(
                company_name=company_name,
                brief_text=sealed.company_brief_text,
                jd_text=jd_text,
                research_notes=research_notes,
                findings=findings,
                gate_verdict=gate_verdict,
                gate_reason=gate_reason,
                model_name=model_name,
                semantic_override=semantic_assessment,
                x2_judge_receipt=x2_judge_receipt,
                source_register=source_register,
                brief=brief,
                sheet=sheet,
            ),
            # What a judge repair starts from: the answer, what was printed, and where each line comes from.
            "apps_rg_targeting_brief_plan": {
                "answer": answer,
                "text": sealed.company_brief_text,
                "items": [{"place": item.place, "text": item.text} for item in brief.items],
            },
            "targeting_brief_disposition": BriefStatus.SEALED.value,
            "targeting_brief_char_count": sealed.char_count,
            "targeting_brief_bullet_count": sealed.bullet_count,
            "targeting_brief_section_count": sealed.section_count,
        }

    def _write_brief(
        self, *, prompt: str, inputs: BriefInputs, step: str, rejected_text: str
    ) -> tuple[Any, ComposedBrief]:
        """The writer's answer and the brief printed from it; one correction, then the run stops."""
        unavailable_err = _cbe("CompanyBriefUnavailableError", RuntimeError)
        attempt_log = self._attempt_log()
        answer: Any = None
        problems: tuple[str, ...] = ()
        for step_name in (step, f"{step}_correction"):
            if problems:
                prompt = _correction_prompt(
                    prompt, answer=answer, problems=problems, company_name=inputs.company_name
                )
            answer = self._call_llm_brief_plan(prompt)
            attempt_log.writer_answer(
                step=step_name, prompt=prompt, raw_text=json.dumps(answer, ensure_ascii=False, indent=2)
            )
            brief = compose_brief(answer, inputs)
            problems = brief.problems
            if not problems and brief.text == rejected_text:
                problems = (_SAME_BRIEF_PROBLEM,)
            attempt_log.contract_check(step=step_name, text=brief.text, violations=problems)
            if not problems:
                return answer, brief
        if isinstance(answer, Mapping) and answer.get("company_identified") is False:
            raise unavailable_err(
                f"{inputs.company_name}: apps_rg targeting brief synthesis returned "
                "BLOCKED: COMPANY_NOT_IDENTIFIABLE"
            )
        raise unavailable_err(
            f"{inputs.company_name}: apps_rg targeting brief rejected: contract_validation_failed; "
            f"violations={'; '.join(problems)}"
        )

    def _attempt_log(self) -> BriefAttemptLog:
        """This run's draft log; in memory only until ``execute`` points it at the run folder."""
        log = getattr(self, "_brief_attempt_log", None)
        if log is None:
            log = BriefAttemptLog(None, company="")
            self._brief_attempt_log = log
        return log

    @staticmethod
    def _build_judge_v3_repair_guidance(
        failed_card: Any,
        *,
        brief_plan: Mapping[str, Any] | None = None,
        handoff_judge_reason: str = "",
    ) -> str:
        """What the one judge repair is told about each failed check.

        For every check: the judge's question, the writer's rule, the rejected passage word for word, and,
        for a targeting brief (``brief_plan``), which part of the writer's answer it was printed from. The
        judge quotes one example per check, so the repair is also told to look for the same defect elsewhere.
        """
        from apps_eval.graders.judge.v3_registry import JudgeRubricRegistryV3  # noqa: PLC0415
        from apps_research.prompt_assembly.apps_rg_targeting_brief import (  # noqa: PLC0415
            BRIEF_JUDGE_PROFILE,
            brief_judge_check_rules,
        )

        failed_checks = list(getattr(failed_card, "failed_check_ids", ()) or ())
        preflight_gates = list(getattr(failed_card, "preflight_failed_gates", ()) or ())
        failure_tags = list(getattr(failed_card, "failure_tags", ()) or ())
        rationale = str(getattr(failed_card, "cold_read_takeaway", "") or "").strip()
        checks_map = getattr(failed_card, "checks", None)
        checks_map = checks_map if isinstance(checks_map, Mapping) else {}
        profile_id = str(getattr(failed_card, "profile_id", "") or "")
        questions = {
            check.id: check.question for check in JudgeRubricRegistryV3.load().get_profile(profile_id).checks
        }
        rules = brief_judge_check_rules() if profile_id == BRIEF_JUDGE_PROFILE else {}
        items = [BriefItem(**item) for item in (brief_plan or {}).get("items") or ()]
        lines = [
            "JUDGE_V3_REPAIR_GUIDANCE (this is the only repair; every failed check below must pass):",
            f"- Failed checks: {', '.join(failed_checks) if failed_checks else 'none'}",
        ]
        if preflight_gates:
            lines.append(f"- Preflight failed gates: {', '.join(preflight_gates)}")
        if failure_tags:
            lines.append(f"- Failure tags: {', '.join(failure_tags)}")
        if rationale:
            lines.append(f"- The judge's summary: {rationale}")
        if handoff_judge_reason.strip():
            # The second judge can pass a draft and still name the defect the first one rejects next.
            lines.append(f"- What the second reviewer said of the same draft: {handoff_judge_reason.strip()}")
        for check_id in failed_checks:
            detail = checks_map.get(check_id)
            span = str(detail.get("evidence_span") or "").strip() if isinstance(detail, Mapping) else ""
            lines += ["", f"FAILED CHECK {check_id}"]
            if questions.get(check_id):
                lines.append(f'The judge asked: "{questions[check_id]}" and answered NO.')
            if rules.get(check_id):
                lines.append(f"The rule it breaks: {rules[check_id]}")
            if not span:
                continue
            lines.append(f"Rejected text, word for word:\n<<<REJECTED_START>>>\n{span}\n<<<REJECTED_END>>>")
            lines += [f"It was printed from: {item.place}" for item in locate_passage(span, items)]
        lines += [
            "",
            "HOW TO REPAIR",
            "- The judge quotes one example per failed check, not every case. Read the whole draft against each "
            "failed rule and fix every case, not only the quoted one.",
            "- Changing a few words around the same claim fails again.",
        ]
        if items:
            lines += [
                "- The program prints each fact in its source's words, so you cannot reword one. When a fact was "
                "rejected: leave it out, show it in a section whose header is true of it, or give the meaning of "
                "its terms.",
                "- When a topic was rejected: name the subject in the fact's own words, tie the topic to another "
                "fact, or leave the item out. When a meaning was rejected: give a plainer one, or leave out the "
                "facts that use the term.",
                "- Keep every part of your answer that breaks no rule, and answer with the whole JSON object.",
            ]
        else:
            lines.append("- Leave every sentence that breaks no rule word for word as it is.")
        return "\n".join(lines)

    def _build_targeting_brief_sidecar(
        self,
        *,
        company_name: str,
        brief_text: str,
        jd_text: str,
        research_notes: str,
        findings: Dict[str, str],
        gate_verdict: str,
        gate_reason: str,
        model_name: str,
        semantic_override: Any | None = None,
        x2_judge_receipt: dict[str, Any] | None = None,
        source_register: list[dict[str, Any]] | None = None,
        brief: ComposedBrief,
        sheet: FactSheet,
    ) -> Dict[str, Any]:
        """Build the structured sidecar carried from apps_research to apps_rg."""
        from apps_research.integrations.apps_rg_handoff import (  # noqa: PLC0415
            APPS_RG_HANDOFF_GENERATION_PROVIDER,
            x2_judge_receipt_passes,
        )
        from apps_research.integrations.search_retrieval import retrieval_config_snapshot  # noqa: PLC0415
        from apps_research.types.apps_rg_targeting_brief_contract import (  # noqa: PLC0415
            assess_targeting_brief_semantics,
            validate_targeting_brief_text,
        )

        brief_model = _cbe("APPS_RESEARCH_BRIEF_MODEL")
        brief_effort = _cbe("APPS_RESEARCH_BRIEF_REASONING_EFFORT")

        semantics = semantic_override or assess_targeting_brief_semantics(
            brief_text,
            jd_text=jd_text,
            research_notes=research_notes,
            source_family_keys=tuple(findings.keys()),
            profile="apps_rg",
        )
        validation = validate_targeting_brief_text(
            brief_text,
            jd_text=jd_text,
            profile="apps_rg",
        )
        resolved_source_register = source_register or [
            {
                "family": family,
                "has_content": bool((blob or "").strip()),
                "char_count": len((blob or "").strip()),
            }
            for family, blob in sorted(findings.items(), key=lambda item: item[0])
        ]
        judge_receipt = dict(x2_judge_receipt or {})
        model_backed_x2_passed = x2_judge_receipt_passes(judge_receipt)
        digest = hashlib.sha256(brief_text.encode("utf-8")).hexdigest() if brief_text else ""
        retrieval_snapshot = retrieval_config_snapshot(query_families=list(findings.keys()))
        semantic_score = judge_receipt.get("score", semantics.score)
        judge_name = judge_receipt.get("judge_name", semantics.judge_name)
        judge_model = judge_receipt.get("judge_model", semantics.judge_model)
        handoff_eligible = bool(semantics.handoff_eligible and model_backed_x2_passed)
        blocked_reason = "ok"
        if not handoff_eligible:
            blocked_reason = (
                "x2_model_backed_judge_not_pass"
                if not model_backed_x2_passed
                else str(getattr(semantics, "reason", "") or "semantic_handoff_not_eligible")
            )
        return {
            "schema_version": "apps_research.apps_rg_targeting_brief_sidecar/v1",
            "company_name": company_name,
            "generation_provider": APPS_RG_HANDOFF_GENERATION_PROVIDER,
            "generation_model_requested": brief_model,
            "generation_model": model_name,
            "generation_reasoning_effort": brief_effort,
            "generation_model_observation_status": "OBSERVED_PROVIDER_RESPONSE",
            "generation_provider_evidence": dict(
                getattr(self, "_last_targeting_generation_provider_receipt", {}) or {}
            ),
            "provider_call_attempted": True,
            "judge_name": judge_name,
            "judge_model": judge_model,
            "briefing_semantic_score": semantic_score,
            "semantic_gate_mode": "model_backed_llm_judge",
            "handoff_eligible": handoff_eligible,
            "reason": blocked_reason,
            "x2_judge_receipt": judge_receipt,
            "deterministic_semantic_assessment": semantics.as_dict(),
            "role_archetype": semantics.role_archetype,
            "evidence_intents": list(semantics.evidence_intents),
            "required_sections_present": list(semantics.required_sections_present),
            "missing_sections": list(semantics.missing_sections),
            "source_families_present": list(semantics.source_families_present),
            "source_families_missing": list(semantics.source_families_missing),
            "signal_terms_present": list(semantics.signal_terms_present),
            "signal_terms_missing": list(semantics.signal_terms_missing),
            "retrieval_config": retrieval_snapshot,
            "source_register": resolved_source_register,
            "gate_verdict": gate_verdict,
            "gate_reason": gate_reason,
            "text_char_count": validation.char_count,
            "bullet_count": validation.bullet_count,
            "section_count": validation.section_count,
            "brief_text_sha256": digest,
            "budget_repair": dict(brief.budget_repair),
            # The facts the brief prints word for word, and the source statements it could not use.
            "facts_shown": [dict(fact) for fact in brief.facts_shown],
            "facts_left_out": sheet.left_out_summary(),
        }

    def _run_apps_rg_handoff_x2_judge(
        self,
        *,
        brief_text: str,
        jd_text: str,
        research_notes: str,
        source_register: list[dict[str, Any]],
    ) -> dict[str, Any]:
        from apps_research.integrations.apps_rg_handoff import (  # noqa: PLC0415
            run_apps_rg_handoff_x2_judge,
        )

        return run_apps_rg_handoff_x2_judge(
            brief_text=brief_text,
            jd_text=jd_text,
            research_notes=research_notes,
            source_register=source_register,
        )

    def _persist_x2_blocked_receipt(
        self,
        *,
        company_name: str,
        brief_text: str,
        jd_text: str,
        x2_judge_receipt: dict[str, Any],
        source_register: list[dict[str, Any]],
    ) -> str:
        """Write fail-closed X2 diagnostics without authorizing handoff."""
        root_fn = _cbe("_source_repository_root")
        try:
            repo_root = root_fn()
            out_dir = repo_root / "artifacts" / "apps_research" / "x2_judge_failures"
            out_dir.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(f"{company_name}\n{brief_text}".encode("utf-8")).hexdigest()[:12]
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            path = out_dir / f"{timestamp}_{digest}.json"
            payload = {
                "schema_version": "apps_research.x2_blocked_receipt.v1",
                "company_name": company_name,
                "emitted_at_utc": datetime.now(timezone.utc).isoformat(),
                "brief_text_sha256": hashlib.sha256(str(brief_text or "").encode("utf-8")).hexdigest(),
                "jd_text_sha256": hashlib.sha256(str(jd_text or "").encode("utf-8")).hexdigest(),
                "handoff_authorized": False,
                "x2_judge_receipt": dict(x2_judge_receipt or {}),
                "source_register": list(source_register or []),
                "brief_text": str(brief_text or ""),
            }
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            return str(path)
        except (OSError, TypeError, ValueError) as exc:
            self.logger.warning("[CompanyBriefEngine] failed to persist X2 blocked receipt: %s", exc)
            return ""


__all__ = ["_CompanyBriefTargetingBriefMixin"]
