"""Missions cannot state facts about the sender, drafts cannot claim jobs or held figures, and writer text is kept."""

from __future__ import annotations

import ast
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
from infrastructure.config.base_resume_reader import BaseResumeError, HeldFigureError, load_base_resume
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
    with pytest.raises(BaseResumeError, match="base_resume_bullet_ids"):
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
    with pytest.raises(BaseResumeError, match="base_resume_bullet_ids"):
        MissionLoader.load_from_dict({**mission, **claim})


def test_a_mission_may_choose_base_resume_bullets_but_not_held_or_unknown_ones() -> None:
    def load(ids: Any) -> CandidateProfile:
        return MissionLoader.load_from_dict({"recipient_company": "Truist", "base_resume_bullet_ids": ids})[0]

    chosen = load(["bul_unify_003", "bul_ey_002"])
    assert [f.source_reference for f in chosen.verified_facts] == ["base_resume:bul_unify_003", "base_resume:bul_ey_002"]
    with pytest.raises(HeldFigureError):
        load(["bul_ibm_002"])
    with pytest.raises(BaseResumeError, match="no bullet"):
        load(["made_up"])
    with pytest.raises(BaseResumeError, match="non-empty list"):
        load("bul_unify_003")


@pytest.mark.parametrize("extra", [
    {"verified_facts": [_OWN_FACT]}, {"title": "Chief Agentic AI Officer"}, {"current_title": "Chief Agentic AI Officer"},
    {"executive_summary": "Built $4.2B payments at 99.995%"},
])
def test_a_profile_file_may_not_state_facts_or_a_title(
    extra: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "profile.json"
    path.write_text(json.dumps({"full_name": "Amit Ayer", "base_resume_bullet_ids": ["bul_unify_004"], **extra}))
    monkeypatch.setenv("OUTREACH_CANDIDATE_PROFILE_PATH", str(path))
    with pytest.raises(BaseResumeError, match="may not state"):
        CandidateProfileLoader.load_default()
    path.write_text(json.dumps({"full_name": "Amit Ayer"}))
    with pytest.raises(BaseResumeError, match="non-empty list"):
        CandidateProfileLoader.load_default()


@pytest.mark.parametrize("override", [
    {"current_title": SOUGHT_ROLE}, {"current_employer": "Truist"}, {"verified_facts": [CandidateFact("f", "c", "x")]},
])
def test_callers_may_not_override_the_senders_job_or_facts(override: dict) -> None:
    with pytest.raises(BaseResumeError, match="may not be overridden"):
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
        grounded_facts_used=["bul_unify_004"],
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
])
def test_naming_the_role_or_the_company_is_not_a_claim(sentence: str) -> None:
    assert SenderClaimsValidator().validate(sentence, _sender(), _opportunity()) == (True, [])


def test_a_held_figure_from_another_job_passes_only_when_that_fact_is_cited() -> None:
    resume = load_base_resume()
    assert "$15M" in resume.find_bullet("bul_ey_001")[1].statement
    sender = _sender(base_resume_bullet_ids=["bul_ey_001", "bul_ibm_001"])
    check = SenderClaimsValidator().validate
    text = "I directed a $15M transformation program."
    assert check(text, sender, _opportunity(), cited_fact_ids=["bul_ey_001"])[0]
    assert not check(text, sender, _opportunity(), cited_fact_ids=["bul_ibm_001"])[0]
    assert not check("At IBM I won $15M.", sender, _opportunity(), cited_fact_ids=["bul_ey_001"])[0]


def test_a_role_the_sender_really_held_may_be_named() -> None:
    held = _opportunity(company_name="Acme", role_title="Partner")
    assert SenderClaimsValidator().validate("As Partner at IBM, I architected AI platforms.", _sender(), held)[0]
    assert not SenderClaimsValidator().validate("As Partner at Acme, I architected AI platforms.", _sender(), held)[0]


# --- the writer's text ------------------------------------------------------------------------------


class _Writer:
    """Stands in for the drafting CLI: returns the queued bodies and keeps every prompt."""

    def __init__(self, *bodies: str) -> None:
        self.bodies, self.prompts = list(bodies), []

    def __call__(self, prompt: str, *, model: str, **_kwargs: Any) -> ClaudeResult:
        self.prompts.append(prompt)
        body = self.bodies.pop(0) if len(self.bodies) > 1 else self.bodies[0]
        touch = int(prompt.split("touch_number must be ", 1)[1][0])
        out = {"touch_number": touch, "subject": "Care centers \u2014 speed or audit", "body": body,
               "cited_fact_ids": ["bul_unify_004"], "metric_bindings": {}}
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
    told = ["The earlier note already used [fact_id:bul_unify_004]" in prompt for prompt in writer.prompts]
    assert told == [False, True, False]
    # With one fact in all there is no other result to turn to, so nothing is ruled out.
    orchestrator, writer = _live(monkeypatch, _GOOD)
    orchestrator.generate_full_campaign(
        _sender(base_resume_bullet_ids=["bul_unify_004"]), _opportunity(), auto_research=False
    )
    assert not any("The earlier note already used" in prompt for prompt in writer.prompts)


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


def test_the_sender_keeps_the_held_title_however_the_name_is_typed() -> None:
    sender = _sender()
    for name in (sender.full_name.lower(), sender.full_name.replace(" ", "  ")):
        assert _sender(full_name=name).current_role == sender.current_role != ""
