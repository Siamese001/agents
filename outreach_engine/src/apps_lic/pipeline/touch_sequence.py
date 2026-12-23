"""Multi-touch sequence cadence planning, deterministic repair, and isolated regeneration."""

from __future__ import annotations

import re
import uuid
from typing import Any, List, Optional, Sequence

from apps_lic.domain.models import (
    AudiencePersona,
    AuthoritativeVerdict,
    CandidateProfile,
    ChannelType,
    OutreachMessageDraft,
    RecipientClass,
    RelationshipDistance,
    TargetOpportunity,
    TouchPoint,
    TouchSequence,
    persona_for_recipient,
)
from apps_lic.domain.repair import DeterministicDraftRepairer
from apps_lic.domain.validators import (
    ChannelLengthValidator,
    EmDashValidator,
    ForbiddenClaimsValidator,
    GroundingValidator,
    MarkdownLinkValidator,
    QuestionEndingValidator,
    SpamTriggerValidator,
    SubordinateToneValidator,
)
from apps_lic.judges.evaluator import ExecutiveOutreachJudgePanel
from apps_lic.pipeline.compiler import (
    PromptCompiler,
    get_executive_signature_block,
    get_recruiter_signature_block,
)
from apps_lic.runtime.spine_contracts import (
    CANONICAL_SPINE_STAGE_ORDER,
    ExecutionMode,
    SpineStageId,
    SpineStageStatus,
)
from apps_lic.runtime.providers.host_cli_drafting import (
    OFFLINE_TEMPLATE_TRANSPORT,
    DraftedTouch,
    HostCliOutreachDrafter,
    offline_template_provenance,
    resolve_lic_drafting_transport,
    salutation_for,
    summarize_drafting_provenance,
)
from apps_lic.runtime.stage_ledger import OutreachStageLedgerBuilder
from apps_lic.runtime.whole_run_exit import evaluate_whole_run_exit


def _verdict_feedback(verdict: AuthoritativeVerdict | None) -> list[str]:
    """Failure reasons and violations from the last verdict, fed back to the drafter on regeneration."""
    if verdict is None:
        return []
    out: list[str] = []
    for item in [*(verdict.failure_reasons or ()), *(verdict.violations or ())]:
        s = str(item).strip()
        if s and s not in out:
            out.append(s)
    return out


class TouchSequencePlanner:
    """Plans multi-touch outreach sequences unified onto the canonical 10-stage spine.

    Touches are drafted by an approved Claude model through the keyless headless CLI
    (``HostCliOutreachDrafter``); the deterministic composer below runs only in the explicit
    offline mode and its drafts are labelled ``offline_template``.
    """

    MAX_TOUCH_RETRIES: int = 2

    def __init__(self, *, offline_smoke: bool = False, drafter: HostCliOutreachDrafter | None = None) -> None:
        self.offline_smoke = bool(offline_smoke)
        self._drafter = drafter
        self._spam_validator = SpamTriggerValidator()
        self._length_validator = ChannelLengthValidator()
        self._question_validator = QuestionEndingValidator()
        self._grounding_validator = GroundingValidator()
        self._dash_validator = EmDashValidator()
        self._link_validator = MarkdownLinkValidator()
        self._tone_validator = SubordinateToneValidator()
        self._forbidden_validator = ForbiddenClaimsValidator()
        self._judge_panel = ExecutiveOutreachJudgePanel()
        self._compiler = PromptCompiler()

    def drafting_transport(self) -> str:
        """``claude_cli`` (model-drafted) or ``offline_template`` (explicit offline mode / pytest only)."""
        return resolve_lic_drafting_transport(offline_smoke=self.offline_smoke)

    def draft_with_model(
        self,
        *,
        candidate: CandidateProfile,
        opportunity: TargetOpportunity,
        channel: ChannelType,
        persona: AudiencePersona,
        touch_number: int,
        attempt: int,
        prior_subject: str = "",
        prior_fact_ids: Sequence[str] = (),
        feedback: Sequence[str] = (),
    ) -> DraftedTouch | None:
        if self.drafting_transport() == OFFLINE_TEMPLATE_TRANSPORT:
            return None
        if self._drafter is None:
            self._drafter = HostCliOutreachDrafter()
        return self._drafter.draft_touch(
            candidate=candidate,
            opportunity=opportunity,
            channel=channel,
            persona=persona,
            touch_number=touch_number,
            prior_subject=prior_subject,
            prior_fact_ids=prior_fact_ids,
            feedback=feedback,
            attempt=attempt,
        )

    @staticmethod
    def _draft_metadata(attempt: int, provenance: dict[str, Any], drafted: DraftedTouch | None) -> dict[str, Any]:
        metadata: dict[str, Any] = {"attempt": attempt, "drafting_provenance": provenance}
        if drafted is not None:
            metadata["writer_first_draft"] = drafted.raw_record()
        return metadata

    @staticmethod
    def _keep_first_draft(first: TouchPoint, redrafted: TouchPoint) -> None:
        """Carry the writer's first text over to a redraft, so the run folder keeps what was written first."""
        raw = first.draft.metadata.get("writer_first_draft")
        if raw:
            redrafted.draft.metadata["writer_first_draft"] = raw

    def _generate_touch_1(
        self,
        candidate: CandidateProfile,
        opportunity: TargetOpportunity,
        effective_primary: ChannelType,
        persona: AudiencePersona,
        day_offset: int,
        sequence_id: str,
        attempt: int = 0,
        feedback: Sequence[str] = (),
    ) -> TouchPoint:
        drafted = self.draft_with_model(
            candidate=candidate, opportunity=opportunity, channel=effective_primary, persona=persona,
            touch_number=1, attempt=attempt, feedback=feedback,
        )
        provenance: dict[str, Any] = drafted.provenance if drafted else offline_template_provenance(1, attempt=attempt)
        grounded_facts = candidate.grounded_facts
        role_sought = candidate.target_title or opportunity.role_title
        if drafted is not None:
            t1_subject, t1_body, facts_used = drafted.subject, drafted.body, list(drafted.fact_ids)
        elif persona == AudiencePersona.EXECUTIVE_RECRUITER and effective_primary != ChannelType.LINKEDIN_CONNECTION:
            t1_body = (
                f"{salutation_for(opportunity.recipient_name)}\n\n"
                f"Targeting {role_sought} leadership opportunities at {opportunity.company_name}. "
                f"{self._compiler.experience_sentence(grounded_facts[0]) if grounded_facts else ''}".strip()
                + "\n\n"
                f"Would you be open to a brief conversation regarding current or upcoming mandates?"
            )
            t1_subject = f"{opportunity.company_name} / {opportunity.role_title} perspective"
            facts_used = [grounded_facts[0].fact_id] if grounded_facts else []
        else:
            t1_subject, t1_body, facts_used = self._compiler.render_draft_message(
                candidate, opportunity, effective_primary, audience_persona=persona
            )

        sig_block = ""
        if effective_primary in (ChannelType.LINKEDIN_INMAIL, ChannelType.EMAIL):
            sig_block = (
                get_recruiter_signature_block(candidate)
                if persona == AudiencePersona.EXECUTIVE_RECRUITER
                else get_executive_signature_block(candidate)
            )

        t1_draft = OutreachMessageDraft(
            draft_id=f"{sequence_id}_t1",
            channel=effective_primary,
            subject=t1_subject or self._default_subject(opportunity),
            body=t1_body,
            signature_block=sig_block,
            grounded_facts_used=facts_used,
            research_metadata={"research_digest": opportunity.research_digest},
            audience_persona=persona,
            metadata=self._draft_metadata(attempt, provenance, drafted),
        )
        return TouchPoint(
            touch_number=1,
            day_offset=day_offset,
            channel=effective_primary,
            objective="Initial hook and strategic value exchange proposition",
            draft=t1_draft,
        )

    def _generate_touch_2(
        self,
        candidate: CandidateProfile,
        opportunity: TargetOpportunity,
        persona: AudiencePersona,
        day_offset: int,
        sequence_id: str,
        t1_subject: str = "",
        attempt: int = 0,
        feedback: Sequence[str] = (),
        t1_fact_ids: Sequence[str] = (),
    ) -> TouchPoint:
        subj = self._thread_subject(t1_subject, opportunity)
        drafted = self.draft_with_model(
            candidate=candidate, opportunity=opportunity, channel=ChannelType.FOLLOW_UP, persona=persona,
            touch_number=2, attempt=attempt, prior_subject=subj[4:], prior_fact_ids=t1_fact_ids, feedback=feedback,
        )
        provenance: dict[str, Any] = drafted.provenance if drafted else offline_template_provenance(2, attempt=attempt)
        grounded_facts = candidate.grounded_facts
        if drafted is not None:
            t2_body, facts_used = drafted.body, list(drafted.fact_ids)
        elif len(grounded_facts) > 1:
            fact_idx = min(1 + attempt, len(grounded_facts) - 1) if attempt > 0 else 1
            fact_obj = grounded_facts[fact_idx]
            experience, facts_used = self._compiler.experience_sentence(fact_obj), [fact_obj.fact_id]
        else:
            experience, facts_used = "", []

        if drafted is None:
            if opportunity.relationship_distance == RelationshipDistance.FORMER_COLLEAGUE:
                lead_in = f"Recalled our shared work and thought of {opportunity.company_name}."
            elif opportunity.relationship_distance == RelationshipDistance.WARM_REFERRAL:
                lead_in = f"Given our mutual network, thought of {opportunity.company_name}'s priorities."
            else:
                lead_in = f"Thought of {opportunity.company_name} after some related work."

            t2_body = (
                f"{salutation_for(opportunity.recipient_name)}\n\n"
                f"Following up briefly on my note. {lead_in} {experience}".rstrip()
                + "\n\n"
                f"Open to a 10-minute introductory conversation?"
            )
        t2_draft = OutreachMessageDraft(
            draft_id=f"{sequence_id}_t2",
            channel=ChannelType.FOLLOW_UP,
            subject=subj,
            body=t2_body,
            grounded_facts_used=facts_used,
            research_metadata={"research_digest": opportunity.research_digest},
            audience_persona=persona,
            metadata=self._draft_metadata(attempt, provenance, drafted),
        )
        return TouchPoint(
            touch_number=2,
            day_offset=day_offset,
            channel=ChannelType.FOLLOW_UP,
            objective="Specific proof point and momentum bump",
            draft=t2_draft,
        )

    @staticmethod
    def _default_subject(opportunity: TargetOpportunity) -> str:
        """Subject when the draft has none. Executives and board members are not told about the role."""
        if opportunity.recipient_class in (RecipientClass.EXECUTIVE_PEER, RecipientClass.BOARD_MEMBER):
            return f"{opportunity.company_name} perspective"
        return f"{opportunity.company_name} / {opportunity.role_title} perspective"

    @staticmethod
    def _thread_subject(t1_subject: str, opportunity: TargetOpportunity) -> str:
        """Follow-ups reply in the opening touch's thread."""
        clean = re.sub(r"^(?:Re:\s*)+", "", t1_subject or "", flags=re.IGNORECASE).strip()
        return f"Re: {clean or TouchSequencePlanner._default_subject(opportunity)}"

    def _generate_touch_3(
        self,
        candidate: CandidateProfile,
        opportunity: TargetOpportunity,
        persona: AudiencePersona,
        day_offset: int,
        sequence_id: str,
        attempt: int = 0,
        feedback: Sequence[str] = (),
        t1_subject: str = "",
    ) -> TouchPoint:
        # The close stays in the same thread: a fresh "checking in" subject reads as a templated nudge.
        thread_subject = self._thread_subject(t1_subject, opportunity)
        drafted = self.draft_with_model(
            candidate=candidate, opportunity=opportunity, channel=ChannelType.FOLLOW_UP, persona=persona,
            touch_number=3, attempt=attempt, prior_subject=thread_subject[4:], feedback=feedback,
        )
        if drafted is not None:
            t3_subject = thread_subject
            t3_body, t3_facts, provenance = drafted.body, list(drafted.fact_ids), drafted.provenance
        else:
            if opportunity.relationship_distance == RelationshipDistance.FORMER_COLLEAGUE:
                mid = f"I know how busy things get. If timing is not right at {opportunity.company_name}, no problem at all."
            else:
                mid = f"I realize priorities shift quickly. If now is not the right time for {opportunity.company_name}, no worries at all."
            t3_body = (
                f"{salutation_for(opportunity.recipient_name)}\n\n"
                f"{mid}\n\n"
                f"Would it be helpful to reconnect next quarter instead?"
            )
            t3_subject, t3_facts = thread_subject, []
            provenance = offline_template_provenance(3, attempt=attempt)
        t3_draft = OutreachMessageDraft(
            draft_id=f"{sequence_id}_t3",
            channel=ChannelType.FOLLOW_UP,
            subject=t3_subject,
            body=t3_body,
            grounded_facts_used=t3_facts,
            research_metadata={"research_digest": opportunity.research_digest},
            audience_persona=persona,
            metadata=self._draft_metadata(attempt, provenance, drafted),
        )
        return TouchPoint(
            touch_number=3,
            day_offset=day_offset,
            channel=ChannelType.FOLLOW_UP,
            objective="Polite closing touch with long-term optionality",
            draft=t3_draft,
        )

    def _evaluate_and_repair_touch(
        self,
        touch: TouchPoint,
        candidate: CandidateProfile,
        opportunity: TargetOpportunity,
    ) -> AuthoritativeVerdict:
        """Repairs formatting and channel constraints deterministically before evaluating authoritative verdict."""
        DeterministicDraftRepairer.repair_draft(touch.draft, channel=touch.channel)
        verdict = self._judge_panel.evaluate_authoritative(touch.draft, candidate, opportunity)
        d = touch.draft
        d.metadata["authoritative_verdict"] = verdict.to_dict()
        d.metadata["validation_violations"] = list(verdict.violations)
        d.metadata["evaluation_report"] = verdict.to_dict()
        d.metadata["passed"] = verdict.passed
        d.metadata["status"] = verdict.status
        d.metadata["failure_reasons"] = list(verdict.failure_reasons)
        return verdict

    def plan_sequence(
        self,
        candidate: CandidateProfile,
        opportunity: TargetOpportunity,
        primary_channel: ChannelType = ChannelType.LINKEDIN_INMAIL,
        audience_persona: Optional[AudiencePersona] = None,
    ) -> TouchSequence:
        sequence_id = f"seq_{uuid.uuid4().hex[:8]}"
        persona = audience_persona or persona_for_recipient(opportunity.recipient_class)
        effective_primary = (
            ChannelType.LINKEDIN_INMAIL
            if opportunity.recipient_class == RecipientClass.BOARD_MEMBER
            and primary_channel == ChannelType.LINKEDIN_CONNECTION
            else primary_channel
        )
        if opportunity.relationship_distance in (RelationshipDistance.WARM_REFERRAL, RelationshipDistance.FORMER_COLLEAGUE):
            day_offsets = [0, 3, 7]
        elif opportunity.relationship_distance == RelationshipDistance.SECOND_DEGREE:
            day_offsets = [0, 4, 9]
        else:
            day_offsets = [0, 4, 10]

        t1 = self._generate_touch_1(candidate, opportunity, effective_primary, persona, day_offsets[0], sequence_id, attempt=0)
        v1 = self._evaluate_and_repair_touch(t1, candidate, opportunity)
        t2 = self._generate_touch_2(
            candidate, opportunity, persona, day_offsets[1], sequence_id, t1_subject=t1.draft.subject, attempt=0,
            t1_fact_ids=t1.draft.grounded_facts_used,
        )
        v2 = self._evaluate_and_repair_touch(t2, candidate, opportunity)
        t3 = self._generate_touch_3(
            candidate, opportunity, persona, day_offsets[2], sequence_id, attempt=0, t1_subject=t1.draft.subject
        )
        v3 = self._evaluate_and_repair_touch(t3, candidate, opportunity)

        final_touches: List[TouchPoint] = []
        blocked_summary: List[dict] = []
        regenerated_touch_numbers: List[int] = []

        for idx, (touch, verdict) in enumerate(zip([t1, t2, t3], [v1, v2, v3])):
            touch_num = idx + 1
            if verdict.passed:
                final_touches.append(touch)
                continue

            regenerated_touch_numbers.append(touch_num)
            current_touch, current_verdict = touch, verdict

            for attempt in range(1, self.MAX_TOUCH_RETRIES + 1):
                feedback = _verdict_feedback(current_verdict)
                if touch_num == 1:
                    new_touch = self._generate_touch_1(
                        candidate, opportunity, effective_primary, persona, day_offsets[0], sequence_id, attempt=attempt,
                        feedback=feedback,
                    )
                elif touch_num == 2:
                    new_touch = self._generate_touch_2(
                        candidate, opportunity, persona, day_offsets[1], sequence_id, t1_subject=t1.draft.subject, attempt=attempt,
                        feedback=feedback, t1_fact_ids=t1.draft.grounded_facts_used,
                    )
                else:
                    new_touch = self._generate_touch_3(
                        candidate, opportunity, persona, day_offsets[2], sequence_id, attempt=attempt, feedback=feedback,
                        t1_subject=t1.draft.subject,
                    )
                self._keep_first_draft(touch, new_touch)
                current_verdict = self._evaluate_and_repair_touch(new_touch, candidate, opportunity)
                current_touch = new_touch
                if current_verdict.passed:
                    current_touch.draft.metadata["regenerated"] = True
                    current_touch.draft.metadata["retry_attempts"] = attempt
                    break

            final_touches.append(current_touch)
            if not current_verdict.passed:
                blocked_summary.append({
                    "touch_number": current_touch.touch_number,
                    "day_offset": current_touch.day_offset,
                    "channel": current_touch.channel.value,
                    "objective": current_touch.objective,
                    "status": "BLOCKED",
                    "failure_reasons": list(current_verdict.failure_reasons),
                    "violations": list(current_verdict.violations),
                })

        seq_status = "PASSED" if not blocked_summary else "BLOCKED"
        all_passed = seq_status == "PASSED"
        tournament_summary = self._judge_panel.evaluate_persona_tournament(
            [t.draft for t in final_touches[:2]], candidate, opportunity
        )
        tournament_summary["requires_human_signoff"] = False

        drafting_summary = summarize_drafting_provenance(
            [t.draft.metadata.get("drafting_provenance") for t in final_touches]
        )
        run_mode = ExecutionMode.OFFLINE_SMOKE if self.offline_smoke else ExecutionMode.REAL_LLM
        drafter_families = {
            str(p.get("drafter_family")) for p in drafting_summary["touches"] if p.get("model_drafted") and p.get("drafter_family")
        }
        exit_decision = evaluate_whole_run_exit(
            run_id=sequence_id,
            mission_id=opportunity.opportunity_id,
            execution_mode=run_mode,
            x2_passed=all_passed,
            quorum_passed=all_passed,
            pct_certificates_count=len(candidate.verified_facts),
            drafter_family=(sorted(drafter_families)[0] if len(drafter_families) == 1 else None),
        )
        ledger_builder = OutreachStageLedgerBuilder(
            run_id=sequence_id,
            mission_id=opportunity.opportunity_id,
            execution_mode=run_mode,
        )
        ledger_builder.record_remaining_canonical_stages(
            stage_statuses={
                SpineStageId.X2.value: SpineStageStatus.PASS if all_passed else SpineStageStatus.FAIL,
                SpineStageId.X1D.value: SpineStageStatus.PASS if all_passed else SpineStageStatus.FAIL,
                SpineStageId.X3.value: SpineStageStatus.PASS if exit_decision.allow_finish else SpineStageStatus.BLOCKED,
            }
        )

        return TouchSequence(
            sequence_id=sequence_id,
            candidate_id=candidate.candidate_id,
            opportunity_id=opportunity.opportunity_id,
            touches=final_touches,
            sealed_resolution=opportunity.sealed_resolution,
            status=seq_status,
            blocked_touches=blocked_summary,
            metadata={
                "unnecessary_synthesis_count": 0,
                "regenerated_touches": regenerated_touch_numbers,
                "max_touch_retries": self.MAX_TOUCH_RETRIES,
                "persona_tournament": tournament_summary,
                "requires_human_signoff": False,
                "x3_disposition": exit_decision.x3_disposition.value,
                "canonical_spine_stages": [s.value for s in CANONICAL_SPINE_STAGE_ORDER],
                "stage_ledger": ledger_builder.to_dict(),
                "drafting": drafting_summary,
            },
        )

    def regenerate_failing_touch(
        self,
        sequence: TouchSequence,
        touch_number: int,
        candidate: CandidateProfile,
        opportunity: TargetOpportunity,
        max_retries: Optional[int] = None,
    ) -> TouchSequence:
        """Regenerates ONLY the designated failing touch in an existing sequence, preserving all passing touches."""
        retries = max_retries if max_retries is not None else self.MAX_TOUCH_RETRIES
        updated_touches: List[TouchPoint] = []
        new_blocked: List[dict] = []
        target_idx = touch_number - 1
        if target_idx < 0 or target_idx >= len(sequence.touches):
            return sequence

        for idx, touch in enumerate(sequence.touches):
            if idx != target_idx:
                updated_touches.append(touch)
                continue

            day_offset, channel = touch.day_offset, touch.channel
            persona = touch.draft.audience_persona or AudiencePersona.EXECUTIVE_CONTACT
            current_touch = touch
            verdict = self._evaluate_and_repair_touch(current_touch, candidate, opportunity)

            for attempt in range(1, retries + 1):
                feedback = _verdict_feedback(verdict)
                if touch_number == 1:
                    new_touch = self._generate_touch_1(
                        candidate, opportunity, channel, persona, day_offset, sequence.sequence_id, attempt=attempt,
                        feedback=feedback,
                    )
                elif touch_number == 2:
                    t1_subj = sequence.touches[0].draft.subject if sequence.touches else ""
                    new_touch = self._generate_touch_2(
                        candidate, opportunity, persona, day_offset, sequence.sequence_id, t1_subject=t1_subj, attempt=attempt,
                        feedback=feedback,
                    )
                else:
                    new_touch = self._generate_touch_3(
                        candidate, opportunity, persona, day_offset, sequence.sequence_id, attempt=attempt, feedback=feedback,
                        t1_subject=sequence.touches[0].draft.subject if sequence.touches else "",
                    )
                self._keep_first_draft(touch, new_touch)
                verdict = self._evaluate_and_repair_touch(new_touch, candidate, opportunity)
                current_touch = new_touch
                if verdict.passed:
                    current_touch.draft.metadata["regenerated"] = True
                    current_touch.draft.metadata["retry_attempts"] = attempt
                    break

            updated_touches.append(current_touch)
            if not verdict.passed:
                new_blocked.append({
                    "touch_number": current_touch.touch_number,
                    "day_offset": current_touch.day_offset,
                    "channel": current_touch.channel.value,
                    "objective": current_touch.objective,
                    "status": "BLOCKED",
                    "failure_reasons": list(verdict.failure_reasons),
                    "violations": list(verdict.violations),
                })

        for b in sequence.blocked_touches:
            if b.get("touch_number") != touch_number and b not in new_blocked:
                new_blocked.append(b)

        seq_status = "PASSED" if not new_blocked else "BLOCKED"
        meta = dict(sequence.metadata or {})
        meta["unnecessary_synthesis_count"] = 0
        meta.setdefault("regenerated_touches", []).append(touch_number)
        meta["drafting"] = summarize_drafting_provenance(
            [t.draft.metadata.get("drafting_provenance") for t in updated_touches]
        )

        return TouchSequence(
            sequence_id=sequence.sequence_id,
            candidate_id=sequence.candidate_id,
            opportunity_id=sequence.opportunity_id,
            touches=updated_touches,
            sealed_resolution=sequence.sealed_resolution,
            status=seq_status,
            blocked_touches=new_blocked,
            metadata=meta,
        )


__all__ = ["TouchSequencePlanner"]
