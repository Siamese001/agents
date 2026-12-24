"""Missions cannot state facts about the sender, drafts cannot claim jobs or held figures, and writer text is kept."""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from apps_lic.cli_subcommands.parser_and_run import _apply_recipient_flags, _build_parser
from apps_lic.domain.models import (
    CandidateFact,
    CandidateProfile,
    CandidateProfileLoader,
    ChannelType,
    OutreachMessageDraft,
    RecipientClass,
    TargetOpportunity,
    resolve_recipient_class,
)
from apps_lic.domain.repair import DeterministicDraftRepairer
from apps_lic.domain.validators import (
    HELD_FIGURE_STATED,
    RECIPIENT_COMPANY_CLAIMED,
    SOUGHT_ROLE_CLAIMED,
    SenderClaimsValidator,
)
from apps_lic.judges.evaluator import ExecutiveOutreachJudgePanel
from apps_lic.pipeline.mission_loader import MissionLoader
from apps_lic.pipeline.orchestrator import OutreachOrchestrator
from apps_lic.runtime.providers.host_cli_drafting import (
    CAMPAIGN_FIRST_DRAFTS_FILE,
    DRAFTING_TRANSPORT_ENV,
    SINGLE_FIRST_DRAFT_FILE,
    HostCliOutreachDrafter,
    recipient_contract_lines,
)
from infrastructure.config import career_record_reader
from infrastructure.config.career_record_reader import CareerRecordError, HeldCareerFigureError
from infrastructure.sdks_mcps.host_cli_drafting_transport import ClaudeResult

ENGINE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ENGINE_ROOT.parent
SOUGHT_ROLE = "Head of AI Enablement"


def _opportunity(**changes: Any) -> TargetOpportunity:
    values: dict[str, Any] = {
        "opportunity_id": "opp_1", "company_name": "Truist Financial Corporation",
        "role_title": f"{SOUGHT_ROLE}, Truist Care Centers", "industry": "Banking", "recipient_name": "Dana Cole",
        "recipient_title": "VP Engineering", "strategic_priorities": ["governed AI adoption in care centers"],
        "briefing_text": "Truist is moving AI pilots into daily operations.\nCare centers come first.",
    }
    return TargetOpportunity(**{**values, **changes})


def _sender(**overrides: Any) -> CandidateProfile:
    return CandidateProfileLoader.load_default(overrides={"target_title": SOUGHT_ROLE, **overrides})


# --- missions and profiles --------------------------------------------------------------------------

_FULL_MISSION = {
    "recipient_profile": {"name": "Dana Cole", "title": "CTO", "company": "Truist"},
    "job_description": {"title": SOUGHT_ROLE, "company": "Truist"},
}
_OWN_FACT = {"statement": "Won $15M of partner revenue", "employer": "IBM", "source_reference": "note"}


@pytest.mark.parametrize("sender", [
    {"verified_facts": [_OWN_FACT]},
    {"verified_facts": ["Cut cost by 30% as Head of AI at IBM"]},
    {"current_title": SOUGHT_ROLE},
    {"current_employer": "Truist"},
    {"background": "Built the payments platform at Truist"},
    {"achievements": ["Won an award"]},
])
def test_a_mission_may_not_state_facts_or_jobs_for_the_sender(sender: dict) -> None:
    with pytest.raises(CareerRecordError, match="career_record_ids"):
        MissionLoader.load_from_dict({**_FULL_MISSION, "sender_profile": {"name": "Amit Ayer", **sender}})


@pytest.mark.parametrize("claim", [
    {"verified_facts": [_OWN_FACT]}, {"current_title": SOUGHT_ROLE}, {"current_employer": "Truist"},
])
@pytest.mark.parametrize("mission", [
    {**_FULL_MISSION, "sender_profile": {"name": "Amit Ayer"}},
    {"recipient_company": "Truist", "recipient_title": "CTO"},
    {"payload": {"company_name": "Truist", "company_brief": "A bank.", "role_title": SOUGHT_ROLE}},
])
def test_no_mission_shape_accepts_a_claim_at_the_top_level(mission: dict, claim: dict) -> None:
    with pytest.raises(CareerRecordError, match="career_record_ids"):
        MissionLoader.load_from_dict({**mission, **claim})


def test_a_mission_may_choose_career_records_but_not_held_or_unknown_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    def load(ids: Any) -> CandidateProfile:
        return MissionLoader.load_from_dict({"recipient_company": "Truist", "career_record_ids": ids})[0]

    chosen = load(["reb_unify_runtime_reliability_governance", "reb_ey_erm_risk_governance"])
    assert [f.source_reference for f in chosen.verified_facts] == ["career_record:reb_unify_runtime_reliability_governance", "career_record:reb_ey_erm_risk_governance"]
    with pytest.raises(CareerRecordError, match="no record"):
        load(["bul_unify_004"])  # a base resume bullet is never a fact
    with pytest.raises(CareerRecordError, match="no record"):
        load(["made_up"])
    with pytest.raises(CareerRecordError, match="non-empty list"):
        load("reb_unify_runtime_reliability_governance")
    records = career_record_reader.load_career_records()
    held = dataclasses.replace(records, held_record_ids=frozenset({"reb_ibm_nlp_ml_decision_support"}))
    monkeypatch.setattr("apps_lic.domain.models.load_career_records", lambda: held)
    with pytest.raises(HeldCareerFigureError):
        load(["reb_ibm_nlp_ml_decision_support"])


@pytest.mark.parametrize("extra", [
    {"verified_facts": [_OWN_FACT]}, {"title": "Chief Agentic AI Officer"}, {"current_title": "Chief Agentic AI Officer"},
    {"executive_summary": "Built $4.2B payments at 99.995%"},
])
def test_a_profile_file_may_not_state_facts_or_a_title(
    extra: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "profile.json"
    path.write_text(json.dumps({"full_name": "Amit Ayer", "career_record_ids": ["reb_unify_production_adoption_lifecycle"], **extra}))
    monkeypatch.setenv("OUTREACH_CANDIDATE_PROFILE_PATH", str(path))
    with pytest.raises(CareerRecordError, match="may not state"):
        CandidateProfileLoader.load_default()
    path.write_text(json.dumps({"full_name": "Amit Ayer"}))
    with pytest.raises(CareerRecordError, match="non-empty list"):
        CandidateProfileLoader.load_default()


@pytest.mark.parametrize("override", [
    {"current_title": SOUGHT_ROLE}, {"current_employer": "Truist"}, {"verified_facts": [CandidateFact("f", "c", "x")]},
])
def test_callers_may_not_override_the_senders_job_or_facts(override: dict) -> None:
    with pytest.raises(CareerRecordError, match="may not be overridden"):
        CandidateProfileLoader.load_default(overrides=override)


@pytest.mark.parametrize("path", [
    *sorted((ENGINE_ROOT / "config" / "targeting").glob("*.md")), *sorted((ENGINE_ROOT / "data" / "fixtures").glob("*.json")),
], ids=lambda p: p.name)
def test_no_shipped_briefing_makes_a_claim_about_the_sender(path: Path) -> None:
    _candidate, opportunity = MissionLoader.load_from_file(path)
    text = " ".join([opportunity.briefing_text, *opportunity.strategic_priorities]).lower()
    assert not {"amit", "ayer"} & set(text.replace(",", " ").replace(".", " ").split())


# --- what a draft may say about the sender ----------------------------------------------------------


@pytest.mark.parametrize(("sentence", "code"), [
    ("As Head of AI Enablement at Truist, I standardized the AI systems lifecycle.", SOUGHT_ROLE_CLAIMED),
    ("In my recent work as Head of AI Enablement, I cut release time.", SOUGHT_ROLE_CLAIMED),
    ("I led two teams as the Head of AI Enablement.", SOUGHT_ROLE_CLAIMED),
    ("When I was Head of AI Enablement, costs fell.", SOUGHT_ROLE_CLAIMED),
    ("At Truist, I built the platform.", RECIPIENT_COMPANY_CLAIMED),
    ("I standardized the AI lifecycle at Truist.", RECIPIENT_COMPANY_CLAIMED),
    ("Our team at Truist shipped it.", RECIPIENT_COMPANY_CLAIMED),
    ("As Partner at Truist, I ran it.", RECIPIENT_COMPANY_CLAIMED),
    ("As Truist's Head of AI Enablement, I standardized the AI systems lifecycle.", SOUGHT_ROLE_CLAIMED),
    ("As Truist\u2019s Head of AI Enablement, I cut release time.", SOUGHT_ROLE_CLAIMED),
    ("I held the Head of AI Enablement role and cut release time.", SOUGHT_ROLE_CLAIMED),
    ("I ran AI enablement for Truist.", RECIPIENT_COMPANY_CLAIMED),
    ("My work leading AI enablement at Truist cut release time.", RECIPIENT_COMPANY_CLAIMED),
    ("I previously ran the AI platform at Truist.", RECIPIENT_COMPANY_CLAIMED),
    ("I also built the platform at Truist.", RECIPIENT_COMPANY_CLAIMED),
    ("I recently led AI delivery at Truist.", RECIPIENT_COMPANY_CLAIMED),
    ("I now lead the platform team at Truist.", RECIPIENT_COMPANY_CLAIMED),
    ("I currently hold the Head of AI Enablement role.", SOUGHT_ROLE_CLAIMED),
    ("I once held the Head of AI Enablement role.", SOUGHT_ROLE_CLAIMED),
    ("I built the replay system now live at Truist.", RECIPIENT_COMPANY_CLAIMED),
    ("I built the controls before launch at Truist.", RECIPIENT_COMPANY_CLAIMED),
    ("I was a director at Truist.", RECIPIENT_COMPANY_CLAIMED),
    ("I cut release time at Unify Consulting as Head of AI Enablement.", SOUGHT_ROLE_CLAIMED),
    ("At IBM I led data, and at Truist I built the platform.", RECIPIENT_COMPANY_CLAIMED),
    ("At IBM I grew joint revenue between 30 and 40 percent.", HELD_FIGURE_STATED),
    ("At IBM I grew joint revenue 30 to 40 percent.", HELD_FIGURE_STATED),
    ("At IBM I reduced infrastructure overhead by thirty percent.", HELD_FIGURE_STATED),
    ("At IBM I won fifteen million dollars of partner revenue.", HELD_FIGURE_STATED),
    ("I cut cost by 30%.", HELD_FIGURE_STATED),
    ("I won $15MM of partner revenue.", HELD_FIGURE_STATED),
])
@pytest.mark.parametrize("in_subject", [False, True])
def test_a_false_job_or_a_held_figure_fails_every_gate(sentence: str, code: str, in_subject: bool) -> None:
    plain = "Truist is moving AI pilots into care centers."
    draft = OutreachMessageDraft(
        draft_id="d", channel=ChannelType.LINKEDIN_INMAIL, subject=sentence if in_subject else "Truist care centers",
        body=f"Hi Dana,\n\n{plain if in_subject else sentence}\n\nWhat would you weigh more, speed or audit?",
        grounded_facts_used=["reb_unify_production_adoption_lifecycle"],
    )
    sender = _sender()
    checked = OutreachOrchestrator(offline_smoke=True).validate_draft(draft, sender, _opportunity())
    verdict = ExecutiveOutreachJudgePanel().evaluate_authoritative(draft, sender, _opportunity())
    assert not checked.hard_gate_passed and not verdict.hard_gate_passed and not verdict.passed
    assert any(v.startswith(code) for v in checked.violations)
    assert any(v.startswith(code) for v in verdict.violations)


@pytest.mark.parametrize("sentence", [
    "As Head of AI Enablement, you own the outcome.",
    "Whoever comes in as Head of AI Enablement must settle speed against control.",
    "I would value your view on what the person hired as Head of AI Enablement must solve.",
    "I am reaching out about the Head of AI Enablement role at Truist.",
    "At Truist, I see the tension as speed against control.",
    "I have been following the care center work at Truist.",
    "I noticed the receivables launch at Truist.",
    "I led 105 engineers at Slalom and see the same tension at Truist.",
    "I standardized the AI systems lifecycle at Unify Consulting, which maps to the gap at Truist.",
    "As SVP Engineering, Agentic AI Platforms at Unify Consulting, I standardized the AI systems lifecycle.",
    "Amit Ayer -> Truist (Head of AI Enablement)",
    "I faced the tension now building at Truist.",
    "I shipped the kind of audit replay now needed at Truist.",
    "I tackled this before it reached banks at Truist scale.",
    "I led AI enablement for banks like Truist.",
    "I noticed the launch and saw Dana named as Truist's Head of AI Enablement.",
    "I read Truist's Head of AI Enablement posting.",
    # A real past employer named first, then the link to the recipient's company.
    "My work leading AI platforms at IBM is relevant for Truist.",
    "My role leading AI platforms at Unify Consulting maps to the gap at Truist.",
    "My work building governed AI at Unify Consulting speaks to the need at Truist.",
    "The platform I led at IBM would work for Truist.",
    "The controls I built at Unify Consulting would fit the care centers at Truist.",
    "What I built at IBM applies at Truist.",
    "I led AI delivery at IBM and admire the work at Truist.",
    # Getting in touch, attending and analysing are not delivery.
    "I applied for the Head of AI Enablement role at Truist.",
    "I talked with two leaders at Truist.",
    "I connected with Dana at Truist.",
    "I missed the February launch at Truist.",
    "I enjoyed the investor day at Truist.",
    "I ran the numbers for Truist.",
    "I ran a quick comparison for Truist.",
    "I ran into Dana at Truist.",
    "I managed to find one example for Truist.",
    "I owned the kind of platform now needed for Truist.",
    "I joined Truist's investor day webcast.",
    "I was at Truist's investor day.",
    "I was struck by the new chief risk officer at Truist.",
    "I have never worked at Truist.",
    # The company seen from outside.
    "As you lead the AI rollout at Truist, I would value your view.",
    "As the new chief risk officer settles in at Truist, I expect audit to matter more.",
    "At Truist, I can see the tension between speed and control.",
    "At Truist, I do not know which comes first.",
    "At Truist, I'm told care centers come first.",
    "At Truist, I recognize the same tension.",
    "By Sept. 30 and 40% of plan, audit came first.",
    # Plans and wishes.
    "If I ran the platform at Truist, I would start with audit.",
    "I would do the same as Head of AI Enablement.",
    "I'd bring that same discipline as Head of AI Enablement.",
    "I'll bring that discipline as Head of AI Enablement.",
    "I hope to bring that discipline as Head of AI Enablement.",
    "I want to do the same as Head of AI Enablement.",
    "As Head of AI Enablement, I would start with audit.",
    "My target role is Head of AI Enablement.",
    "I am a Head of AI Enablement candidate.",
])
def test_naming_the_role_or_the_company_is_not_a_claim(sentence: str) -> None:
    assert SenderClaimsValidator().validate(sentence, _sender(), _opportunity()) == (True, [])


@pytest.mark.parametrize(("company", "sentence", "code"), [
    ("Brown & Brown", "As Brown & Brown's Chief AI Architect, I cut release time.", SOUGHT_ROLE_CLAIMED),
    ("AIG", "As AIG's Chief AI Architect, I cut release time.", SOUGHT_ROLE_CLAIMED),
    ("Brown & Brown", "At Brown & Brown, I built the platform.", RECIPIENT_COMPANY_CLAIMED),
    ("JPMorgan Chase & Co.", "At JPMorgan Chase, I built the platform.", RECIPIENT_COMPANY_CLAIMED),
    ("JPMorgan Chase & Co.", "At JPMorgan Chase & Co., I built the platform.", RECIPIENT_COMPANY_CLAIMED),
    ("Wells Fargo & Company", "At Wells Fargo, I built the platform.", RECIPIENT_COMPANY_CLAIMED),
    ("Wells Fargo & Co.", "I built the platform at Wells Fargo.", RECIPIENT_COMPANY_CLAIMED),
    ("Wells Fargo & Co.", "I noticed the platform at Wells Fargo.", ""),
])
def test_a_company_name_with_an_ampersand_is_recognized(company: str, sentence: str, code: str) -> None:
    opportunity = _opportunity(company_name=company, role_title="Chief AI Architect")
    passed, found = SenderClaimsValidator().validate(sentence, _sender(target_title="Chief AI Architect"), opportunity)
    assert passed is (not code) and [v.split(":")[0] for v in found] == ([code] if code else [])


def test_a_held_figure_from_another_job_passes_only_when_that_fact_is_cited() -> None:
    ibm = _sender(career_record_ids=["reb_ibm_aws_modernization_architecture"])
    other_job = CandidateFact(
        "other_job", "experience", "Directed a $15M transformation program", source_reference="test", employer="Ernst & Young"
    )
    sender = dataclasses.replace(ibm, verified_facts=[other_job, *ibm.verified_facts])
    check = SenderClaimsValidator().validate
    text = "I directed a $15M transformation program."
    assert check(text, sender, _opportunity(), cited_fact_ids=["other_job"])[0]
    assert not check(text, sender, _opportunity(), cited_fact_ids=["reb_ibm_aws_modernization_architecture"])[0]
    assert not check("At IBM I won $15M.", sender, _opportunity(), cited_fact_ids=["other_job"])[0]


def test_a_role_the_sender_really_held_may_be_named() -> None:
    held = _opportunity(company_name="Acme", role_title="Partner")
    assert SenderClaimsValidator().validate("As Partner at IBM, I architected AI platforms.", _sender(), held)[0]
    assert not SenderClaimsValidator().validate("As Partner at Acme, I architected AI platforms.", _sender(), held)[0]


# --- the writer's text ------------------------------------------------------------------------------


class _Writer:
    """Stands in for the drafting CLI: returns the queued bodies and keeps every prompt."""

    def __init__(self, *bodies: str) -> None:
        self.bodies, self.prompts, self.fact_ids = list(bodies), [], ["reb_unify_production_adoption_lifecycle"]

    def __call__(self, prompt: str, *, model: str, **_kwargs: Any) -> ClaudeResult:
        self.prompts.append(prompt)
        fact_id = self.fact_ids.pop(0) if len(self.fact_ids) > 1 else self.fact_ids[0]
        body = self.bodies.pop(0) if len(self.bodies) > 1 else self.bodies[0]
        touch = int(prompt.split("touch_number must be ", 1)[1][0])
        out = {"touch_number": touch, "subject": "Care centers \u2014 speed or audit", "body": body,
               "cited_fact_ids": [fact_id], "metric_bindings": {}}
        return ClaudeResult(
            model_requested=model, model_reported=model, drafting_model_label="Claude Sonnet 5.6", status="success",
            response="", structured_output=out, usage={"output_tokens": 9}, session_id=f"s{len(self.prompts)}",
        )


def _live(monkeypatch: pytest.MonkeyPatch, *bodies: str) -> tuple[OutreachOrchestrator, _Writer]:
    monkeypatch.setenv(DRAFTING_TRANSPORT_ENV, "claude_cli")
    monkeypatch.setenv("APPS_LIC_JUDGE_TRANSPORT", "deterministic")
    writer = _Writer(*bodies)
    orchestrator = OutreachOrchestrator()
    orchestrator.sequence_planner._drafter = HostCliOutreachDrafter(runner=writer)
    return orchestrator, writer


_GOOD = (
    "Hi Dana,\n\nTruist is moving AI pilots into care centers. At Unify Consulting I standardized the AI systems "
    "lifecycle.\n\nWhich do you weigh more, speed or audit?"
)
_NO_QUESTION = "Hi Dana,\n\nTruist is moving AI pilots into care centers \u2014 fast.\n\nI would value your view on that tension."


def test_a_live_draft_without_a_question_goes_back_to_the_writer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    orchestrator, writer = _live(monkeypatch, _NO_QUESTION, _GOOD)
    draft, verdict = orchestrator.generate_single_draft(
        _sender(), _opportunity(), ChannelType.LINKEDIN_INMAIL, auto_research=False, artifact_dir=tmp_path
    )
    assert verdict.passed, verdict.failure_reasons
    assert draft.body == _GOOD and len(writer.prompts) == 2
    assert "does not conclude with a low-friction question" in writer.prompts[1]
    saved = json.loads((tmp_path / SINGLE_FIRST_DRAFT_FILE).read_text(encoding="utf-8"))["drafts"]
    assert [(d["raw_subject"], d["raw_body"]) for d in saved] == [("Care centers \u2014 speed or audit", _NO_QUESTION)]
    receipt = saved[0]["drafting_provenance"]
    assert (receipt["session_id"], receipt["attempt"], receipt["model_drafted"]) == ("s1", 0, True)
    assert receipt["recipient_class"] == "hiring_manager" and receipt["prompt_hash"]


def test_a_claimed_job_is_sent_back_with_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    claimed = _GOOD.replace("At Unify Consulting I", "As Head of AI Enablement at Truist, I")
    orchestrator, writer = _live(monkeypatch, claimed, _GOOD)
    draft, verdict = orchestrator.generate_single_draft(_sender(), _opportunity(), auto_research=False)
    assert verdict.passed and draft.body == _GOOD
    assert SOUGHT_ROLE_CLAIMED in writer.prompts[1] and RECIPIENT_COMPANY_CLAIMED not in writer.prompts[0]


def test_campaign_redrafts_keep_the_first_text_of_every_touch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    orchestrator, writer = _live(monkeypatch, _NO_QUESTION, _GOOD)
    sequence = orchestrator.generate_full_campaign(
        _sender(), _opportunity(), auto_research=False, artifact_dir=tmp_path
    )
    assert sequence.touches[0].draft.body == _GOOD and len(writer.prompts) == 4
    saved = json.loads((tmp_path / CAMPAIGN_FIRST_DRAFTS_FILE).read_text(encoding="utf-8"))["drafts"]
    assert [d["touch_number"] for d in saved] == [1, 2, 3]
    assert saved[0]["raw_body"] == _NO_QUESTION and saved[0]["drafting_provenance"]["attempt"] == 0


def test_the_follow_up_is_told_which_result_the_first_note_used(monkeypatch: pytest.MonkeyPatch) -> None:
    orchestrator, writer = _live(monkeypatch, _GOOD)
    orchestrator.generate_full_campaign(_sender(), _opportunity(), auto_research=False)
    told = ["The earlier note already used [fact_id:reb_unify_production_adoption_lifecycle]" in prompt for prompt in writer.prompts]
    assert told == [False, True, False]
    # With one fact in all there is no other result to turn to, so nothing is ruled out.
    orchestrator, writer = _live(monkeypatch, _GOOD)
    orchestrator.generate_full_campaign(
        _sender(career_record_ids=["reb_unify_production_adoption_lifecycle"]), _opportunity(), auto_research=False
    )
    assert not any("The earlier note already used" in prompt for prompt in writer.prompts)


def test_the_follow_up_is_written_after_the_first_note_is_settled(monkeypatch: pytest.MonkeyPatch) -> None:
    orchestrator, writer = _live(monkeypatch, _NO_QUESTION, _GOOD)
    writer.fact_ids = ["reb_unify_production_adoption_lifecycle", "reb_unify_agentic_platform_architecture", "reb_insurtech_regulated_aws_control_implementation"]
    sequence = orchestrator.generate_full_campaign(_sender(), _opportunity(), auto_research=False)
    asked = [int(prompt.split("touch_number must be ", 1)[1][0]) for prompt in writer.prompts]
    assert asked == [1, 1, 2, 3]
    assert "The earlier note already used [fact_id:reb_unify_agentic_platform_architecture]." in writer.prompts[2]
    assert [t.draft.grounded_facts_used for t in sequence.touches[:2]] == [["reb_unify_agentic_platform_architecture"], ["reb_insurtech_regulated_aws_control_implementation"]]
    assert sequence.touches[0].draft.metadata["writer_first_draft"]["raw_body"] == _NO_QUESTION

    # Redrafting only the follow-up later still rules out the result the kept first note used.
    writer.prompts.clear()
    redone = orchestrator.sequence_planner.regenerate_failing_touch(sequence, 2, _sender(), _opportunity())
    assert len(writer.prompts) == 1 and "The earlier note already used [fact_id:reb_unify_agentic_platform_architecture]." in writer.prompts[0]
    assert redone.touches[0] is sequence.touches[0]


def test_an_offline_run_leaves_no_writer_text(tmp_path: Path) -> None:
    (tmp_path / SINGLE_FIRST_DRAFT_FILE).write_text("{}", encoding="utf-8")
    OutreachOrchestrator(offline_smoke=True).generate_single_draft(
        _sender(), _opportunity(), auto_research=False, artifact_dir=tmp_path
    )
    assert not (tmp_path / SINGLE_FIRST_DRAFT_FILE).exists()


@pytest.mark.parametrize("channel", list(ChannelType))
def test_repair_never_rewords_trims_or_extends_a_model_draft(channel: ChannelType) -> None:
    body = "Hi Dana,\n\nI would love to learn more. " + "Audit replay matters here. " * 90 + "\n\nI value your view."
    draft = OutreachMessageDraft(
        draft_id="d", channel=channel, subject="", body=body, metadata={"drafting_provenance": {"model_drafted": True}},
    )
    DeterministicDraftRepairer.repair_draft(draft)
    assert draft.body.split() == body.split()
    offline = OutreachMessageDraft(draft_id="d", channel=channel, subject="", body=body)
    assert DeterministicDraftRepairer.repair_draft(offline).body.endswith("?")


# --- recipient instructions -------------------------------------------------------------------------


@pytest.mark.parametrize("recipient_class", list(RecipientClass))
@pytest.mark.parametrize("touch_number", [2, 3])
def test_later_touches_get_limits_and_no_order_to_show_a_result(recipient_class: RecipientClass, touch_number: int) -> None:
    first = " ".join(recipient_contract_lines(recipient_class, 1))
    later = " ".join(recipient_contract_lines(recipient_class, touch_number))
    assert "C0" in first and "C0" not in later and "result" not in later
    assert "touch contract above decides" in later and "wins where" not in later.split("touch contract above")[0]


def test_recruiter_opening_has_a_tension_one_result_and_an_either_or_question() -> None:
    text = " ".join(recipient_contract_lines(RecipientClass.TALENT_PARTNER, 1))
    assert "naming the role together with the one specific tension that makes this search hard" in text
    assert "one plain line" in text and "one result" in text
    assert "either/or question" in text and "the hiring leader weighs more" in text


@pytest.mark.parametrize("title", [
    "VP Engineering", "Head of Engineering", "Director of Engineering", "Hiring Manager, Platform", "Engineering Manager", "",
])
def test_every_loader_reads_an_unknown_title_as_a_hiring_manager(title: str) -> None:
    assert resolve_recipient_class(None, title) == RecipientClass.HIRING_MANAGER
    full = {"sender_profile": {}, "recipient_profile": {"name": "Dana Cole", "title": title}}
    for mission in (full, {"recipient_company": "Truist", "recipient_title": title}):
        assert MissionLoader.load_from_dict(mission)[1].recipient_class == RecipientClass.HIRING_MANAGER


def _flagged(opportunity: TargetOpportunity, *argv: str) -> TargetOpportunity:
    return _apply_recipient_flags(_build_parser().parse_args(["run", *argv]), opportunity)


def test_a_replaced_reader_does_not_leave_their_type_behind() -> None:
    charles = MissionLoader.load_from_file(ENGINE_ROOT / "data" / "fixtures" / "charles_truist_mission.json")[1]
    assert charles.recipient_class == RecipientClass.EXECUTIVE_PEER
    pat = _flagged(charles, "--recipient-name", "Pat Lee", "--recipient-title", "VP, Platform Engineering")
    assert pat.recipient_class == RecipientClass.HIRING_MANAGER
    recruiter = _opportunity(
        recipient_name="Sarah Jenkins", recipient_title="Senior Director of Talent Acquisition",
        recipient_class=RecipientClass.TALENT_PARTNER,
    )
    assert _flagged(recruiter, "--recipient-title", "Director of Engineering").recipient_class == RecipientClass.HIRING_MANAGER
    renamed = _flagged(recruiter, "--recipient-name", "Dana Lee")
    assert (renamed.recipient_class, renamed.recipient_title) == (RecipientClass.HIRING_MANAGER, "Hiring Leader")


@pytest.mark.parametrize("name", ["Charles Morris", "charles morris", "Charles  Morris"])
def test_the_same_reader_typed_differently_keeps_their_title_and_type(name: str) -> None:
    charles = MissionLoader.load_from_file(ENGINE_ROOT / "data" / "fixtures" / "charles_truist_mission.json")[1]
    same = _flagged(charles, "--recipient-name", name)
    assert (same.recipient_title, same.recipient_class) == (charles.recipient_title, RecipientClass.EXECUTIVE_PEER)
    retyped = _flagged(charles, "--recipient-title", charles.recipient_title.upper())
    assert retyped.recipient_class == RecipientClass.EXECUTIVE_PEER


@pytest.mark.parametrize("argv", [
    ("--audience", "executive"),
    ("--audience", "executive", "--recipient-title", "Technical Recruiter"),
    ("--audience", "recruiter", "--recipient-title", "Chief Technology Officer"),
    ("--audience", "recruiter", "--recipient-class", "board_member"),
])
def test_an_audience_that_does_not_fit_the_final_reader_is_refused(argv: tuple[str, ...]) -> None:
    recruiter = _opportunity(recipient_title="Recruiter", recipient_class=RecipientClass.TALENT_PARTNER)
    with pytest.raises(ValueError, match="does not match"):
        _flagged(recruiter, *argv)


@pytest.mark.parametrize("recipient_class", ["executive_peer", "board_member", "talent_partner"])
@pytest.mark.parametrize("path", sorted((ENGINE_ROOT / "config" / "targeting").glob("*.md")), ids=lambda p: p.name)
def test_a_stand_in_reader_follows_the_recipient_type(path: Path, recipient_class: str) -> None:
    candidate, opportunity = MissionLoader.load_from_file(path)
    flagged = _flagged(opportunity, "--recipient-class", recipient_class)
    # A caller may also build the opportunity with another type's stand-in.
    mixed = _opportunity(
        recipient_name="Executive Hiring Leader", recipient_title="Reader", recipient_class=RecipientClass(recipient_class)
    )
    for opp in (flagged, mixed):
        compiled, _ = HostCliOutreachDrafter().build_prompt(
            candidate=candidate, opportunity=opp, channel=ChannelType.LINKEDIN_INMAIL, persona=None, touch_number=1,
        )
        assert "Hiring Leader" not in compiled.rendered_prompt and "(no name given)" in compiled.rendered_prompt


# --- running from this copy of the repo -------------------------------------------------------------


def _import_outreach(tmp_path: Path, code: str) -> subprocess.CompletedProcess[str]:
    decoy = tmp_path / "other_checkout" / "apps_lic"
    decoy.mkdir(parents=True)
    (decoy / "__init__.py").write_text("OTHER = True\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(decoy.parent), str(REPO_ROOT)]), "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True, shell=False, timeout=60
    )


def test_outreach_engine_imports_its_own_apps_lic_not_another_checkouts(tmp_path: Path) -> None:
    done = _import_outreach(tmp_path, "import outreach_engine, apps_lic.domain.models as m; print(m.__file__)")
    assert done.returncode == 0, done.stderr
    assert Path(done.stdout.strip()).is_relative_to(ENGINE_ROOT / "src")


def test_outreach_engine_stops_when_another_apps_lic_is_already_loaded(tmp_path: Path) -> None:
    done = _import_outreach(tmp_path, "import apps_lic, outreach_engine")
    assert done.returncode != 0 and "apps_lic is already loaded from" in done.stderr


@pytest.mark.parametrize("path", ["tools/verify_release_gate.py", "ops_scripts/run_e2e_authoritative_smoke.py"])
def test_gate_scripts_export_the_held_job_as_the_senders_title(path: str) -> None:
    tree = ast.parse((REPO_ROOT / path).read_text(encoding="utf-8"))
    titles = [
        ast.unparse(kw.value)
        for call in ast.walk(tree) if isinstance(call, ast.Call)
        for kw in call.keywords if kw.arg == "candidate_title"
    ]
    assert titles == ["candidate.current_role"]


# --- the reader the role reports to -----------------------------------------------------------------


@pytest.mark.parametrize(("path", "name", "title", "expected"), [
    ("truist_pascal_briefing.md", "Pascal Belaud", "Chief AI and Data Officer", RecipientClass.HIRING_MANAGER),
    ("brown_brown_chief_ai_architect_briefing.md", "Dorothea Henderson", "CITO", RecipientClass.HIRING_MANAGER),
    ("truist_pascal_briefing.md", "Dana Reyes", "Chief Operating Officer", RecipientClass.EXECUTIVE_PEER),
])
def test_an_executive_the_role_reports_to_is_the_hiring_manager(
    path: str, name: str, title: str, expected: RecipientClass
) -> None:
    _candidate, opportunity = MissionLoader.load_from_file(ENGINE_ROOT / "config" / "targeting" / path)
    assert _flagged(opportunity, "--recipient-name", name, "--recipient-title", title).recipient_class == expected


def test_only_the_roles_own_reporting_line_makes_an_executive_the_hiring_manager() -> None:
    def _type(briefing: str, name: str = "Ana Lopez", named: str = "") -> RecipientClass:
        return resolve_recipient_class(named, "Chief Information Officer", name=name, briefing=briefing)

    assert _type("| JR1 | Reports to CIO Ana Lopez |") == RecipientClass.HIRING_MANAGER
    assert _type("Bo Diaz, Head of Data, reports to Ana Lopez") == RecipientClass.EXECUTIVE_PEER
    assert _type("| Reports to CIO Ana Lopez |", name="") == RecipientClass.EXECUTIVE_PEER
    assert _type("| Reports to CIO Ana Lopez |", named="board_member") == RecipientClass.BOARD_MEMBER


@pytest.mark.parametrize(("briefing", "name"), [
    ("This role reports to CIO Ana Lopez.", "Ana Lopez"),
    ("Based in Charlotte. The role reports to Ana Lopez, CIO.", "Ana Lopez"),
    ("Reporting to CIO Ana Lopez", "Ana Lopez"),
    ("REPORTS TO: CIO ANA LOPEZ", "Ana Lopez"),
    ("Reports to Dr. Ana Lopez", "Ana Lopez"),
    ("Reports to CIO, Ana Lopez", "Ana Lopez"),
    ("- **Reports to:** Ana Lopez", "Ana Lopez"),
    ("## Reports to\nAna Lopez, CIO", "Ana Lopez"),
    ("| Reports to | Ana Lopez |", "Ana Lopez"),
    ("| Reports to CIO Ana M. Lopez |", "Ana M. Lopez"),
    ("| Reports to CIO Ana M. Lopez |", "Ana Lopez"),
    ("| Reports to CIO Lopez |", "Ana Lopez"),
    *(("| Reports to CIO Ana Lopez |", name) for name in (
        "Ana Lopez (she/her)", "Ana Lopez Jr.", "Ana Lopez PhD", "ana lopez", "Lopez, Ana", "Dr. Ana Lopez",
    )),
])
def test_every_usual_reporting_line_is_read(briefing: str, name: str) -> None:
    found = resolve_recipient_class(None, "Chief Information Officer", name=name, briefing=f"Truist\n{briefing}\nMore.")
    assert found == RecipientClass.HIRING_MANAGER


@pytest.mark.parametrize("briefing", [
    "Bo Diaz (reports to Ana Lopez) runs data",
    "- Bo Diaz, Head of Data; reports to Ana Lopez",
    "Bo Diaz leads data. Reports to Ana Lopez.",
    "| Reports to COO Bo Diaz, a peer of Ana Lopez |",
    "Reports to COO Maria Lopez",
    "Reports to Ana Lopez's deputy",
    "Reports to the deputy of Ana Lopez",
    "This role reports to COO Bo Diaz. Ana Lopez runs technology.",
    "Report to follow. Ana Lopez spoke.",
])
def test_another_persons_reporting_line_is_not_the_roles(briefing: str) -> None:
    found = resolve_recipient_class(None, "Chief Information Officer", name="Ana Lopez", briefing=briefing)
    assert found == RecipientClass.EXECUTIVE_PEER


def test_the_interview_brief_writes_to_its_reader_as_the_hiring_manager() -> None:
    _candidate, opportunity = MissionLoader.load_from_file(ENGINE_ROOT / "data" / "fixtures" / "truist_pascal_brief.json")
    assert opportunity.recipient_class == RecipientClass.HIRING_MANAGER


@pytest.mark.parametrize("recipient_class", [RecipientClass.EXECUTIVE_PEER, RecipientClass.BOARD_MEMBER])
@pytest.mark.parametrize("touch_number", [1, 2, 3])
def test_executives_and_board_members_are_never_told_about_the_role(recipient_class: RecipientClass, touch_number: int) -> None:
    assert "Do not mention a job" in "\n".join(recipient_contract_lines(recipient_class, touch_number))


def test_a_long_dash_becomes_one_clean_comma() -> None:
    repaired, _subject = DeterministicDraftRepairer.repair_text(
        "Hi Dana,\n\nAudit replay \u2014 mostly logs\u2014matters.\n\n\u2014 Amit", model_drafted=True
    )
    assert repaired == "Hi Dana,\n\nAudit replay, mostly logs, matters.\n\nAmit"


@pytest.mark.parametrize(("written", "kept"), [
    ("Hi Dana \u2014\n\nTruist is moving.\n\nWhich?", "Hi Dana,\n\nTruist is moving.\n\nWhich?"),
    ("Hi Dana,\n\nA point \u2014 \n\nNext paragraph?", "Hi Dana,\n\nA point,\n\nNext paragraph?"),
    ("Speed, \u2014 then audit?", "Speed, then audit?"),
    ("Speed \u2014, then audit?", "Speed, then audit?"),
    ("Audit first. \u2014 Speed second?", "Audit first. Speed second?"),
    ("Audit -- then speed?", "Audit, then speed?"),
    ("One line \u2014\nnext line?", "One line,\nnext line?"),
])
def test_a_long_dash_keeps_line_breaks_and_adds_no_second_mark(written: str, kept: str) -> None:
    assert DeterministicDraftRepairer.repair_text(written, model_drafted=True)[0] == kept


def test_the_sender_keeps_the_held_title_however_the_name_is_typed() -> None:
    sender = _sender()
    for name in (sender.full_name.lower(), sender.full_name.replace(" ", "  ")):
        assert _sender(full_name=name).current_role == sender.current_role != ""


# --- everyday wordings of a claim, and honest sentences close to them --------------------------------


@pytest.mark.parametrize("sentence", [
    *(f"I {verb} the agent platform at Truist." for verb in (
        "founded", "started", "consolidated", "optimized", "mapped", "recruited for", "piloted", "tested", "governed", "wrote",
        "pioneered", "trained", "helped build", "previously ran", "co-founded")),
    "I led the hiring of forty engineers at Truist.",
    "I built the search platform at Truist.",
    "I led a gap analysis at Truist.",
    "I led AI delivery at Unify Consulting and at Truist.",
    "I led data platforms at IBM and Truist.",
    "At Truist, my team and I built the receivables agent.",
    "In 2022 I took over agent engineering at Truist.",
    "Over four years at Truist, I built the agent platform.",
    "I led agent delivery (40 engineers) at Truist.",
    "I spent three years at Truist building the agent platform.",
    "I built Truist's receivables platform.",
    "I led Truist's agentic engineering team.",
    "I oversaw architecture across Truist.",
    "I was hired by Truist to run firmwide AI.",
    "I was part of the partnerships team at Truist.",
    "Leading AI strategy at Truist, I learned to fund fewer pilots.",
])
def test_an_everyday_false_employer_claim_is_caught(sentence: str) -> None:
    passed, violations = SenderClaimsValidator().validate(sentence, _sender(), _opportunity())
    assert not passed and violations[0].startswith(RECIPIENT_COMPANY_CLAIMED)


@pytest.mark.parametrize("sentence", [
    "I led regulated AI delivery well before SR 26-2 changed the picture at Truist.",
    "I led platform engineering for ten years before The Forge opened at Truist.",
    "I designed a control library around the risks Pascal Belaud raised at Truist.",
    "I designed controls for exactly the workflows Pascal described at Truist.",
    "I led teams through the exact change announced in February at Truist.",
    "I was an engineer first, and the builder side of the role at Truist appeals to me.",
    "I run toward problems such as the one at Truist.",
    "I reviewed Truist's receivables platform launch.",
    "I read about Truist's agentic engineering team.",
    "I followed the search at Truist.",
    "I cut release time at Unify Consulting, which is the gap at Truist.",
])
def test_an_honest_sentence_close_to_a_claim_passes(sentence: str) -> None:
    assert SenderClaimsValidator().validate(sentence, _sender(), _opportunity()) == (True, [])


@pytest.mark.parametrize("message", json.loads(
    (REPO_ROOT / "evals" / "outreach_calibration_messages_v1.json").read_text(encoding="utf-8"))["messages"],
    ids=lambda m: m["message_id"])
def test_every_real_written_message_passes(message: dict) -> None:
    opportunity = _opportunity(company_name=message["company"], role_title=message["role_sought"])
    checked = SenderClaimsValidator().validate(
        message["body"], _sender(), opportunity, subject=message["subject"],
        cited_fact_ids=[fact["id"] for fact in message["cited_facts"]],
    )
    assert checked == (True, [])
