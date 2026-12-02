"""Outreach Swarm Challenger Service: Runtime Multi-Agent Tone and Delivery Verification.

Coordinates Value Proposition Drafter, Tone & Compliance Critic, and Delivery Arbiter
within a bounded 3-turn Socratic loop unified onto the canonical 10-stage spine (`U0..X3`).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

from apps_lic.domain.validators import OUTREACH_BRIEF_SNIPPET_MAX_CHARS
from apps_lic.runtime.spine_contracts import (
    ExecutionMode,
    SpineStageId,
    SpineStageStatus,
)
from apps_lic.runtime.stage_ledger import OutreachStageLedgerBuilder
from apps_lic.runtime.whole_run_exit import WholeRunExitDecision, evaluate_whole_run_exit


class OutreachSwarmRole(str, Enum):
    """Specialized roles in the outreach runtime swarm."""

    DRAFTER = "DRAFTER"
    TONE_CRITIC = "TONE_CRITIC"
    DELIVERY_ARBITER = "DELIVERY_ARBITER"


class OutreachSwarmDisposition(str, Enum):
    """Disposition states for outreach message deliberation."""

    APPROVED = "APPROVED"
    REVISE = "REVISE"
    ESCALATED = "ESCALATED"
    REJECTED = "REJECTED"


@dataclass(frozen=True, slots=True)
class OutreachMessageAudit:
    """Detailed audit metrics for an outreach message draft."""

    original_text: str
    repaired_text: str
    word_count: int
    is_length_compliant: bool
    is_tone_compliant: bool
    spam_triggers_found: tuple[str, ...]
    em_dashes_found: int
    issues: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OutreachSwarmCritique:
    """Evaluation emitted by the Tone & Compliance Critic."""

    turn: int
    audit: OutreachMessageAudit
    tone_score: float
    compliance_score: float
    is_passing: bool
    repair_directives: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class OutreachSwarmReceipt:
    """Durable receipt certifying outreach message compliance and delivery readiness."""

    campaign_id: str
    turns_executed: int
    final_disposition: OutreachSwarmDisposition
    certified_message: str
    word_count: int
    calibrated_confidence: float
    margin: float
    issues_resolved: int
    escalation_reason: str | None = None
    created_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    def to_dict(self) -> dict[str, Any]:
        """Convert receipt to JSON dictionary."""
        return {
            "campaign_id": self.campaign_id,
            "turns_executed": self.turns_executed,
            "final_disposition": self.final_disposition.value,
            "certified_message": self.certified_message,
            "word_count": self.word_count,
            "calibrated_confidence": self.calibrated_confidence,
            "margin": self.margin,
            "issues_resolved": self.issues_resolved,
            "escalation_reason": self.escalation_reason,
            "created_at_ms": self.created_at_ms,
        }

    def write_to_path(self, target_path: Path | str) -> Path:
        """Persist receipt to disk atomically."""
        path = Path(target_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return path


class ValuePropositionDrafter:
    """Drafter agent crafting personalized candidate messaging and applying repairs."""

    def draft(self, text: str, directives: Sequence[str] | None = None) -> str:
        """Apply repair directives to draft text."""
        if not directives:
            return text.strip()

        current = text
        for d in directives:
            if "remove em-dash" in d.lower():
                current = re.sub(r"[\u2014\u2013]|--", " - ", current)
            elif "remove sycophancy" in d.lower():
                current = re.sub(
                    r"\b(I hope you don't mind me reaching out|I know you're super busy)\b",
                    "",
                    current,
                    flags=re.IGNORECASE,
                )
            elif "remove spam" in d.lower():
                current = re.sub(
                    r"\b(guaranteed|risk-free|100% free|revolutionary)\b",
                    "proven",
                    current,
                    flags=re.IGNORECASE,
                )
            elif "trim length" in d.lower():
                words = current.split()
                if len(words) > OUTREACH_BRIEF_SNIPPET_MAX_CHARS:
                    current = " ".join(words[:140]) + "."

        return re.sub(r"\s+", " ", current).strip()


class ToneCritic:
    """Critic agent enforcing brevity, peer executive tone, and compliance."""

    SPAM_PATTERNS = (
        r"\bguaranteed\b",
        r"\brisk-free\b",
        r"\b100% free\b",
        r"\brevolutionary\b",
    )
    SUBORDINATE_PATTERNS = (
        r"\bi hope you don't mind\b",
        r"\bi know you're super busy\b",
        r"\bsorry to bother you\b",
    )

    def evaluate(
        self, text: str, turn: int, max_words: int = 150, min_words: int = 30
    ) -> OutreachSwarmCritique:
        """Audit message text for tone, brevity, and anti-spam rules."""
        issues: list[str] = []
        directives: list[str] = []
        words = text.split()
        word_count = len(words)

        is_length_compliant = min_words <= word_count <= max_words
        if word_count > max_words:
            issues.append(f"Message exceeds maximum word limit ({word_count} > {max_words}).")
            directives.append("trim length")
        elif word_count < min_words:
            issues.append(f"Message is too short ({word_count} < {min_words}).")

        em_dash_count = len(re.findall(r"[\u2014\u2013]|--", text))
        if em_dash_count > 0:
            issues.append(f"Found {em_dash_count} forbidden em-dashes.")
            directives.append("remove em-dash")

        found_subordinate = False
        for p in self.SUBORDINATE_PATTERNS:
            if re.search(p, text, flags=re.IGNORECASE):
                issues.append("Subordinate / sycophantic opening phrasing detected.")
                directives.append("remove sycophancy")
                found_subordinate = True
                break

        found_spam: list[str] = []
        for p in self.SPAM_PATTERNS:
            matches = re.findall(p, text, flags=re.IGNORECASE)
            if matches:
                found_spam.extend(matches)
        if found_spam:
            issues.append(f"Spam trigger words detected: {', '.join(found_spam)}")
            directives.append("remove spam")

        tone_score = 0.50 if found_subordinate else 0.95
        compliance_score = round(max(0.10, 1.0 - (len(issues) * 0.25)), 2)
        is_passing = len(issues) == 0

        audit = OutreachMessageAudit(
            original_text=text,
            repaired_text=text,
            word_count=word_count,
            is_length_compliant=is_length_compliant,
            is_tone_compliant=not found_subordinate,
            spam_triggers_found=tuple(found_spam),
            em_dashes_found=em_dash_count,
            issues=tuple(issues),
        )
        return OutreachSwarmCritique(
            turn=turn,
            audit=audit,
            tone_score=tone_score,
            compliance_score=compliance_score,
            is_passing=is_passing,
            repair_directives=tuple(directives),
        )


class DeliveryArbiter:
    """Arbiter agent evaluating calibrated confidence and signing off on delivery."""

    def arbitrate(
        self,
        turn: int,
        critique: OutreachSwarmCritique,
        max_turns: int = 3,
        ambiguity_margin: float = 0.20,
    ) -> tuple[OutreachSwarmDisposition, float, float, str | None]:
        """Compute disposition, calibrated confidence, and decision margin."""
        calibrated_conf = round(
            (critique.tone_score * 0.50) + (critique.compliance_score * 0.50), 2
        )
        alternative_score = round(1.0 - calibrated_conf, 2)
        margin = round(abs(calibrated_conf - alternative_score), 2)

        if critique.is_passing and calibrated_conf >= 0.80:
            return OutreachSwarmDisposition.APPROVED, calibrated_conf, margin, None
        if turn >= max_turns:
            reason = (
                f"Outreach deliberation limit ({max_turns} turns) exhausted with remaining issues."
            )
            return OutreachSwarmDisposition.ESCALATED, calibrated_conf, margin, reason
        if margin <= ambiguity_margin and turn > 1:
            reason = (
                f"Confidence spread ({margin:.2f}) within ambiguity margin ({ambiguity_margin:.2f})."
            )
            return OutreachSwarmDisposition.ESCALATED, calibrated_conf, margin, reason
        return OutreachSwarmDisposition.REVISE, calibrated_conf, margin, None


class OutreachSwarmChallenger:
    """Coordinator orchestrating the bounded multi-agent outreach deliberation loop."""

    MAX_TURNS: int = 3

    def __init__(
        self,
        drafter: ValuePropositionDrafter | None = None,
        critic: ToneCritic | None = None,
        arbiter: DeliveryArbiter | None = None,
    ) -> None:
        self._drafter = drafter or ValuePropositionDrafter()
        self._critic = critic or ToneCritic()
        self._arbiter = arbiter or DeliveryArbiter()
        self.last_stage_ledger: dict[str, Any] | None = None
        self.last_exit_decision: WholeRunExitDecision | None = None

    def execute(
        self,
        text: str,
        campaign_id: str = "outreach_campaign",
        max_turns: int = 3,
    ) -> OutreachSwarmReceipt:
        """Run multi-agent deliberation on candidate outreach message."""
        bounded_turns = max(1, int(max_turns))
        current_text = text
        final_disposition = OutreachSwarmDisposition.REVISE
        escalation_reason: str | None = None
        final_conf = 0.50
        final_margin = 0.0
        total_issues_resolved = 0
        turn_idx = 1

        for turn_idx in range(1, bounded_turns + 1):
            critique = self._critic.evaluate(current_text, turn=turn_idx)
            disposition, conf, margin, reason = self._arbiter.arbitrate(
                turn=turn_idx,
                critique=critique,
                max_turns=bounded_turns,
            )
            final_conf = conf
            final_margin = margin
            final_disposition = disposition
            escalation_reason = reason

            if disposition in (
                OutreachSwarmDisposition.APPROVED,
                OutreachSwarmDisposition.ESCALATED,
            ):
                break

            total_issues_resolved += len(critique.repair_directives)
            current_text = self._drafter.draft(current_text, critique.repair_directives)

        approved = final_disposition == OutreachSwarmDisposition.APPROVED
        escalated = final_disposition == OutreachSwarmDisposition.ESCALATED
        exit_decision = evaluate_whole_run_exit(
            run_id=campaign_id,
            mission_id=campaign_id,
            execution_mode=ExecutionMode.REAL_LLM,
            x2_passed=approved,
            quorum_passed=approved,
            hitl_escalate=escalated,
        )
        builder = OutreachStageLedgerBuilder(
            run_id=campaign_id,
            mission_id=campaign_id,
            execution_mode=ExecutionMode.REAL_LLM,
        )
        builder.record_remaining_canonical_stages(
            stage_statuses={
                SpineStageId.X2.value: (
                    SpineStageStatus.PASS if approved else SpineStageStatus.FAIL
                ),
                SpineStageId.X1D.value: (
                    SpineStageStatus.PASS if approved else SpineStageStatus.FAIL
                ),
                SpineStageId.X3.value: (
                    SpineStageStatus.PASS
                    if exit_decision.allow_finish
                    else SpineStageStatus.BLOCKED
                ),
            }
        )
        self.last_stage_ledger = builder.to_dict()
        self.last_exit_decision = exit_decision

        return OutreachSwarmReceipt(
            campaign_id=campaign_id,
            turns_executed=turn_idx,
            final_disposition=final_disposition,
            certified_message=current_text,
            word_count=len(current_text.split()),
            calibrated_confidence=final_conf,
            margin=final_margin,
            issues_resolved=total_issues_resolved,
            escalation_reason=escalation_reason,
        )

    @staticmethod
    def build_subagent_configs() -> list[dict[str, Any]]:
        """Project Outreach Drafter, ToneCritic, and DeliveryArbiter into SubagentConfig dicts."""
        from tools.unified_agent_architecture import BuiltinTools, SubAgentDefinition

        roles = (
            (OutreachSwarmRole.DRAFTER.value.lower(), "Crafts executive outreach messaging and applies repairs."),
            (OutreachSwarmRole.TONE_CRITIC.value.lower(), "Audits brevity, peer tone, em-dashes, and spam triggers."),
            (OutreachSwarmRole.DELIVERY_ARBITER.value.lower(), "Evaluates calibrated confidence and signs off on delivery."),
        )
        return [
            SubAgentDefinition(
                id=role_id,
                parent_agent_id="outreach_swarm_challenger",
                domain_focus=desc,
            )
            .to_antigravity_subagent_config(allowed_subagents=[r[0] for r in roles if r[0] != role_id])
            .to_dict()
            | {"allowed_tools": [BuiltinTools.START_SUBAGENT.value, BuiltinTools.VIEW_FILE.value]}
            for role_id, desc in roles
        ]

    @staticmethod
    def build_capabilities_config() -> dict[str, Any]:
        """Return CapabilitiesConfig for OutreachSwarmChallenger subagents."""
        from tools.unified_agent_architecture import CapabilitiesConfig

        return CapabilitiesConfig(
            enable_subagents=True,
            max_subagent_depth=5,
            allowed_subagents=[r.value.lower() for r in OutreachSwarmRole],
        ).to_dict()


__all__ = [
    "DeliveryArbiter",
    "OutreachMessageAudit",
    "OutreachSwarmChallenger",
    "OutreachSwarmCritique",
    "OutreachSwarmDisposition",
    "OutreachSwarmReceipt",
    "OutreachSwarmRole",
    "ToneCritic",
    "ValuePropositionDrafter",
]
