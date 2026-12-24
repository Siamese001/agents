"""Outreach states only approved career records, never claims the sought role, and steers each recipient type."""

from __future__ import annotations

import csv
import dataclasses
import json
import re
import zipfile
from pathlib import Path

import pytest

from apps_lic.cli_subcommands.eval_show_validate import _reconstruct_eval_context
from apps_lic.cli_subcommands.parser_and_run import _apply_recipient_flags, _build_parser
from apps_lic.domain.models import (
    AudiencePersona,
    CandidateFact,
    CandidateProfile,
    CandidateProfileLoader,
    ChannelType,
    RecipientClass,
    RelationshipDistance,
    TargetOpportunity,
    parse_recipient_class,
    persona_for_recipient,
    recipient_class_from_title,
)
from apps_lic.judges import ide_cli_judge
from apps_lic.judges.evaluator import ExecutiveOutreachJudgePanel
from apps_lic.pipeline.compiler import get_executive_signature_block, get_recruiter_signature_block
from apps_lic.pipeline.mission_loader import MissionLoader
from apps_lic.pipeline.orchestrator import OutreachOrchestrator
from apps_lic.runtime.c0 import sequence_allocation
from apps_lic.runtime.dispatch import canonical_dispatch
from apps_lic.runtime.providers.host_cli_drafting import HostCliOutreachDrafter, salutation_for
from infrastructure.config import base_resume_reader, career_record_reader
from infrastructure.config.base_resume_reader import BaseResumeError, load_base_resume
from infrastructure.config.career_record_reader import CareerRecordError, load_career_records

ENGINE_ROOT = Path(__file__).resolve().parents[1]
PROFILE = json.loads((ENGINE_ROOT / "config" / "candidate_profile.json").read_text(encoding="utf-8"))
SOUGHT_ROLE = "Head of AI Enablement"


def _opportunity(recipient_class: RecipientClass = RecipientClass.HIRING_MANAGER, **changes: object) -> TargetOpportunity:
    values: dict = {
        "opportunity_id": "opp_1", "company_name": "Northwind Bank", "role_title": SOUGHT_ROLE,
        "industry": "Banking", "recipient_name": "Dana Cole", "recipient_title": "Leader",
        "recipient_class": recipient_class,
        "strategic_priorities": ["governed AI adoption in care centers"],
        "briefing_text": "Northwind Bank is moving AI pilots into daily operations.\nCare centers come first.",
    }
    return TargetOpportunity(**{**values, **changes})


def _trusted_instructions(recipient_class: RecipientClass, touch_number: int = 1) -> tuple[str, str]:
    compiled, _ = HostCliOutreachDrafter().build_prompt(
        candidate=CandidateProfileLoader.load_default(), opportunity=_opportunity(recipient_class),
        channel=ChannelType.LINKEDIN_INMAIL, persona=AudiencePersona.EXECUTIVE_CONTACT, touch_number=touch_number,
    )
    return next(slot.content for slot in compiled.slots if slot.slot_id == "I0"), compiled.prompt_hash


# --- facts -----------------------------------------------------------------------------------------


def test_every_default_fact_is_a_career_record_with_its_base_resume_job() -> None:
    records, jobs = load_career_records(), {job.job_id: job for job in load_base_resume().jobs}
    facts = CandidateProfileLoader.load_default().verified_facts
    assert [f.fact_id for f in facts] == PROFILE["career_record_ids"]
    for fact in facts:
        record = records.find(fact.fact_id)
        job = jobs[record.job.job_id]
        assert fact.statement == record.statement and fact.metric == ("; ".join(record.results) or None)
        assert (fact.employer, fact.role_title, fact.dates) == (job.employer, job.title, job.dates)
        assert fact.source_reference == f"career_record:{record.record_id}"


def test_no_base_resume_accomplishment_reaches_outreach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = CandidateProfileLoader.load_default()
    resume = json.loads(base_resume_reader.active_base_resume_path().read_text(encoding="utf-8"))
    for job in resume["facts"]["employment"]:
        for bullet in job["bullets"]:
            bullet.update(text="ZZBASEONLY saved $999M", metric_raw="$999M")
    copy = tmp_path / "resume.json"
    copy.write_text(json.dumps(resume), encoding="utf-8")
    monkeypatch.setattr(base_resume_reader, "active_base_resume_path", lambda _root=None: copy)
    CandidateProfileLoader.clear_cache()
    try:
        assert CandidateProfileLoader.load_default() == before
    finally:
        CandidateProfileLoader.clear_cache()


def test_profile_file_states_no_facts_titles_or_summary() -> None:
    assert not {"verified_facts", "target_title", "current_title", "executive_summary"} & set(PROFILE)
    with pytest.raises(CareerRecordError):
        CandidateProfileLoader.load_from_dict({**PROFILE, "current_title": "Chief Example Officer"})


@pytest.mark.parametrize("bullet_id", ["bul_ibm_001", "bul_ibm_002"])
def test_base_resume_bullets_cannot_be_listed_in_the_profile(bullet_id: str) -> None:
    with pytest.raises(CareerRecordError, match="no record"):
        CandidateProfileLoader.load_from_dict({**PROFILE, "career_record_ids": [bullet_id]})


def test_missing_career_records_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    CandidateProfileLoader.clear_cache()
    monkeypatch.setattr(career_record_reader, "_RECORDS_REL", tmp_path)
    with pytest.raises(CareerRecordError):
        CandidateProfileLoader.load_default()


def test_missing_base_resume_or_profile_fails_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    CandidateProfileLoader.clear_cache()
    with pytest.raises(FileNotFoundError):
        CandidateProfileLoader.load_default(tmp_path / "none.json")
    monkeypatch.setattr(base_resume_reader, "_repo_root", lambda _root: tmp_path)
    with pytest.raises(BaseResumeError):
        CandidateProfileLoader.load_default()


def test_editing_the_resume_file_refreshes_the_cached_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = base_resume_reader.active_base_resume_path()
    copy = tmp_path / "resume.json"
    text = source.read_text(encoding="utf-8")
    copy.write_text(text, encoding="utf-8")
    monkeypatch.setattr(base_resume_reader, "active_base_resume_path", lambda _root=None: copy)
    CandidateProfileLoader.clear_cache()
    try:
        before = CandidateProfileLoader.load_default().current_title
        copy.write_text(text.replace(f'"title": "{before}"', '"title": "Edited Example Title"', 1), encoding="utf-8")
        assert CandidateProfileLoader.load_default().current_title == "Edited Example Title"
    finally:
        CandidateProfileLoader.clear_cache()


@pytest.mark.parametrize("name", ["charles_truist_mission.json", "truist_pascal_brief.json"])
def test_missions_without_facts_use_the_profile_career_records(name: str) -> None:
    candidate, _ = MissionLoader.load_from_file(ENGINE_ROOT / "data" / "fixtures" / name)
    assert candidate.verified_facts == CandidateProfileLoader.load_default().verified_facts


def test_the_career_graph_only_ranks_the_senders_own_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    candidate = CandidateProfileLoader.load_default()
    wanted = next(f for f in candidate.verified_facts if f.fact_id == "reb_insurtech_regulated_aws_control_implementation")

    def chunk(text: str) -> SimpleNamespace:
        return SimpleNamespace(fact_id="graph_1", verbatim_span=text, final_score=0.9)

    pool = SimpleNamespace(abstained=False, chunks=[chunk(f"[IBM] Closed deals exceeding $15M. {wanted.statement}")])
    monkeypatch.setattr(
        sequence_allocation, "QuadHybridCandidateRetriever",
        lambda **_kw: SimpleNamespace(retrieve=lambda _query: pool),
    )

    def pick() -> object:
        return sequence_allocation.retrieve_calibrated_lead_fact_for_opportunity(
            candidate, _opportunity(), db_path=Path(__file__)
        )

    assert pick() == wanted
    pool.chunks = [chunk("zzzz qqqq")]
    assert pick() is None


@pytest.mark.parametrize("path", [
    *sorted((ENGINE_ROOT / "config" / "targeting").glob("*_briefing.md")),
    *sorted((ENGINE_ROOT / "data" / "fixtures").glob("*.json")),
], ids=lambda p: p.name)
def test_every_offline_draft_states_only_career_records(path: Path, tmp_path: Path) -> None:
    allowed = {r.record_id: r.statement for r in load_career_records().records}
    candidate, opportunity = MissionLoader.load_from_file(path)
    before = list(candidate.verified_facts)
    draft, verdict = OutreachOrchestrator(offline_smoke=True).generate_single_draft(
        candidate, opportunity, ChannelType.LINKEDIN_INMAIL, auto_research=False, artifact_dir=tmp_path
    )
    assert verdict.passed, verdict.failure_reasons
    assert draft.grounded_facts_used and set(draft.grounded_facts_used) <= set(allowed)
    assert allowed[draft.grounded_facts_used[0]].rstrip(".")[1:60] in draft.body
    assert candidate.verified_facts == before
    saved = json.loads((tmp_path / "run_manifest.json").read_text(encoding="utf-8"))["candidate"]["verified_facts"]
    assert {f["source_reference"] for f in saved} == {f"career_record:{f.fact_id}" for f in before}


def test_writer_and_judge_see_the_same_fact_text_with_its_job(monkeypatch: pytest.MonkeyPatch) -> None:
    candidate = CandidateProfileLoader.load_default()
    compiled, _ = HostCliOutreachDrafter().build_prompt(
        candidate=candidate, opportunity=_opportunity(), channel=ChannelType.LINKEDIN_INMAIL,
        persona=AudiencePersona.EXECUTIVE_CONTACT, touch_number=1,
    )
    seen: dict = {}

    def fake_judge(**kwargs: object) -> object:
        seen.update(kwargs)
        raise RuntimeError("captured")

    monkeypatch.setattr(ide_cli_judge, "call_outreach_panel_ide_cli_judge", fake_judge)
    draft, _ = OutreachOrchestrator(offline_smoke=True).generate_single_draft(
        candidate, _opportunity(), ChannelType.LINKEDIN_INMAIL, auto_research=False
    )
    with pytest.raises(RuntimeError, match="captured"):
        ExecutiveOutreachJudgePanel().evaluate_ide_cli(draft, candidate, _opportunity(RecipientClass.HIRING_MANAGER))
    assert seen["recipient_class"] == "hiring_manager"
    for fact in CandidateProfileLoader.load_default().verified_facts:
        assert f"{fact.role_title} at {fact.employer}, {fact.dates}" in fact.evidence_text
        assert f"[fact_id:{fact.fact_id}] {fact.evidence_text}" in compiled.rendered_prompt
        assert f"{fact.fact_id}: {fact.evidence_text}" in seen["verified_facts"]


# --- the role being sought is never a held job -----------------------------------------------------


def _claims_sought_role(text: str) -> bool:
    return bool(re.search(rf"\b(?:as|am|was)\s+(?:the\s+|an?\s+)?{re.escape(SOUGHT_ROLE)}", text, re.IGNORECASE))


@pytest.mark.parametrize("recipient_class", list(RecipientClass))
@pytest.mark.parametrize("channel", list(ChannelType))
def test_offline_drafts_use_the_held_job_not_the_sought_role(
    recipient_class: RecipientClass, channel: ChannelType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sequence_allocation, "retrieve_calibrated_lead_fact_for_opportunity", lambda *_a, **_k: None)
    candidate = CandidateProfileLoader.load_default(overrides={"target_title": SOUGHT_ROLE})
    employers = {f.employer for f in candidate.verified_facts}
    draft, verdict = OutreachOrchestrator(offline_smoke=True).generate_single_draft(
        candidate, _opportunity(recipient_class), channel, auto_research=False
    )
    assert verdict.passed, verdict.failure_reasons
    assert not _claims_sought_role(draft.body)
    assert any(f"at {employer}, I " in draft.body.replace("At ", "at ") for employer in employers)
    assert SOUGHT_ROLE not in draft.signature_block


def test_signatures_show_the_current_job_and_never_the_sought_role() -> None:
    job = load_base_resume().current_job
    candidate = CandidateProfileLoader.load_default(overrides={"target_title": SOUGHT_ROLE})
    assert get_executive_signature_block(candidate).splitlines()[1] == f"{job.title}, {job.employer}"
    assert SOUGHT_ROLE not in get_recruiter_signature_block(candidate)
    bare = CandidateProfile(candidate_id="c", full_name="Pat Lee", target_title=SOUGHT_ROLE)
    assert get_executive_signature_block(bare) == "Pat Lee"
    assert CandidateProfileLoader.load_default(overrides={"full_name": "Pat Lee"}).current_role == ""


@pytest.mark.parametrize("recipient_class", [RecipientClass.TALENT_PARTNER, RecipientClass.EXECUTIVE_PEER])
def test_campaign_and_exports_print_the_held_job(tmp_path: Path, recipient_class: RecipientClass) -> None:
    candidate = CandidateProfileLoader.load_default(overrides={"target_title": SOUGHT_ROLE})
    sequence = OutreachOrchestrator(offline_smoke=True).generate_full_campaign(
        candidate, _opportunity(recipient_class), auto_research=False, artifact_dir=tmp_path
    )
    assert sequence.status == "PASSED", sequence.blocked_touches
    assert not any(_claims_sought_role(t.draft.body) for t in sequence.touches)
    label = f"{candidate.full_name} ({candidate.current_role})"
    review = next(tmp_path.glob("*.md")).read_text(encoding="utf-8")
    with zipfile.ZipFile(next(tmp_path.glob("*.docx"))) as archive:
        packet = archive.read("word/document.xml").decode("utf-8")
    bundle = json.loads((tmp_path / "outreach_sequence_bundle.json").read_text(encoding="utf-8"))
    assert label in review and label in packet
    assert bundle["candidate"]["title"] == candidate.current_role
    for text in (review, packet, *(" ".join(r) for r in csv.reader(next(tmp_path.glob("*.csv")).open(encoding="utf-8")))):
        assert f"({SOUGHT_ROLE})" not in text and not _claims_sought_role(text)


def test_saved_run_keeps_the_job_behind_each_fact(tmp_path: Path) -> None:
    candidate = CandidateProfileLoader.load_default()
    OutreachOrchestrator(offline_smoke=True).generate_single_draft(
        candidate, _opportunity(), ChannelType.LINKEDIN_INMAIL, auto_research=False, artifact_dir=tmp_path
    )
    rebuilt, _ = _reconstruct_eval_context(tmp_path / "run_manifest.json")
    assert rebuilt.current_role == candidate.current_role
    assert rebuilt.verified_facts[: len(PROFILE["career_record_ids"])] == CandidateProfileLoader.load_default().verified_facts


# --- recipient types -------------------------------------------------------------------------------


@pytest.mark.parametrize("touch_number", [1, 2, 3])
def test_four_recipient_types_give_four_trusted_blocks(touch_number: int) -> None:
    built = {rc: _trusted_instructions(rc, touch_number) for rc in RecipientClass}
    # Same persona for all four, so only the recipient type can make these differ.
    assert len({text.replace(rc.value, "") for rc, (text, _h) in built.items()}) == 4
    assert len({prompt_hash for _t, prompt_hash in built.values()}) == 4


@pytest.mark.parametrize("recipient_class", list(RecipientClass))
def test_only_the_first_touch_bars_a_meeting_request(recipient_class: RecipientClass) -> None:
    rule = "do not ask for a call, a meeting, a calendar slot or a resume review"
    assert rule in _trusted_instructions(recipient_class, 1)[0]
    assert rule not in _trusted_instructions(recipient_class, 2)[0]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Director of Talent Acquisition", RecipientClass.TALENT_PARTNER),
        ("SVP Talent Acquisition", RecipientClass.TALENT_PARTNER),
        ("Board Director", RecipientClass.BOARD_MEMBER),
        ("Director of Engineering", None),
        ("VP Engineering", None),
        ("VP, Board Relations", None),
        ("Director, Board Reporting", None),
        ("Principal Engineer, Office of the CTO", None),
        ("Hiring Manager, Platform", RecipientClass.HIRING_MANAGER),
        ("Executive Recruiter, CIO Practice", RecipientClass.TALENT_PARTNER),
        ("Partner, CTO & CIO Executive Search", RecipientClass.TALENT_PARTNER),
        ("Technology Recruiter (CTO org)", RecipientClass.TALENT_PARTNER),
        ("Board Member, former CEO", RecipientClass.BOARD_MEMBER),
        ("Independent Director (former CFO)", RecipientClass.BOARD_MEMBER),
        ("Chairman of the Board", RecipientClass.BOARD_MEMBER),
        ("Chief Talent Officer", RecipientClass.EXECUTIVE_PEER),
        ("Chairman and CEO", RecipientClass.EXECUTIVE_PEER),
        ("Senior VP Engineering", RecipientClass.EXECUTIVE_PEER),
        ("Sr. Vice President, Engineering", RecipientClass.EXECUTIVE_PEER),
        ("SVP Engineering", RecipientClass.EXECUTIVE_PEER),
        ("Vice President, Platforms", None),
        ("CEO", RecipientClass.EXECUTIVE_PEER),
        ("Chief AI & Data Officer (CAIO)", RecipientClass.EXECUTIVE_PEER),
        ("Senior Vice President, Data", RecipientClass.EXECUTIVE_PEER),
        ("CTO and Board Member", RecipientClass.EXECUTIVE_PEER),
        ("", None),
    ],
)
def test_recipient_class_from_title_matches_whole_words(title: str, expected: RecipientClass | None) -> None:
    assert recipient_class_from_title(title) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("senior executive", RecipientClass.EXECUTIVE_PEER),
        ("executive_contact", RecipientClass.EXECUTIVE_PEER),
        ("CEO", RecipientClass.EXECUTIVE_PEER),
        ("executive recruiter", RecipientClass.TALENT_PARTNER),
        ("Hiring Manager", RecipientClass.HIRING_MANAGER),
        ("board", RecipientClass.BOARD_MEMBER),
    ],
)
def test_recipient_class_text_means_the_same_everywhere(raw: str, expected: RecipientClass) -> None:
    assert parse_recipient_class(raw) == expected
    assert _opportunity(raw).recipient_class == expected  # type: ignore[arg-type]
    _, opp = MissionLoader.load_from_dict({"recipient_company": "Acme", "recipient_class": raw})
    assert opp.recipient_class == expected


def test_unknown_recipient_class_is_refused() -> None:
    with pytest.raises(ValueError, match="Unknown recipient class"):
        _opportunity("director")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2nd_degree", RelationshipDistance.SECOND_DEGREE),
        ("second degree", RelationshipDistance.SECOND_DEGREE),
        ("1st", RelationshipDistance.FIRST_DEGREE),
        ("first_degree", RelationshipDistance.FIRST_DEGREE),
        ("warm intro", RelationshipDistance.WARM_REFERRAL),
        ("former_colleague", RelationshipDistance.FORMER_COLLEAGUE),
        ("no idea", RelationshipDistance.COLD),
        ("first outreach", RelationshipDistance.COLD),
        ("First contact", RelationshipDistance.COLD),
        ("no warm intro", RelationshipDistance.COLD),
        ("not a former colleague", RelationshipDistance.COLD),
        ("colleague of a colleague", RelationshipDistance.COLD),
    ],
)
def test_relationship_text_means_the_same_everywhere(raw: str, expected: RelationshipDistance) -> None:
    assert _opportunity(relationship_distance=raw).relationship_distance == expected
    _, opp = MissionLoader.load_from_dict({"recipient_company": "Acme", "relationship_distance": raw})
    assert opp.relationship_distance == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Dr. Jane Smith", "Hi Jane,"),
        ("Prof. Dr. Jane Smith", "Hi Jane,"),
        ("Dr. Smith", "Hi Dr. Smith,"),
        ("Jane Smith, PhD", "Hi Jane,"),
        ("Board Member", "Hi,"),
        ("Senior Executive", "Hi,"),
        ("Morris, Charles", "Hi Charles,"),
        ("Morris, Charles, SVP", "Hi Charles,"),
        ("Smith, Dr. Jane", "Hi Jane,"),
        ("Dr. Patel, MD", "Hi Dr. Patel,"),
        ("Charles Morris, SVP Strategy", "Hi Charles,"),
        ("Head of AI", "Hi,"),
        ("VP Engineering", "Hi,"),
        ("Chief Technology Officer", "Hi,"),
        ("Search Committee", "Hi,"),
        ("TBD", "Hi,"),
        ("Unknown", "Hi,"),
        ("N/A", "Hi,"),
    ],
)
def test_salutation_greets_a_first_name_or_nobody(name: str, expected: str) -> None:
    assert salutation_for(name) == expected


def _flags(*argv: str) -> object:
    return _build_parser().parse_args(["run", *argv])


def test_cli_recipient_flags_name_the_recipient() -> None:
    base = _opportunity(RecipientClass.EXECUTIVE_PEER, recipient_title="SVP, Strategy")
    assert _flags().audience is None  # type: ignore[attr-defined]
    assert _apply_recipient_flags(_flags(), base) is base
    named = _apply_recipient_flags(_flags("--recipient-class", "board_member", "--recipient-name", "Lee Park"), base)
    assert (named.recipient_class, named.recipient_name, named.recipient_title) == (
        RecipientClass.BOARD_MEMBER, "Lee Park", "Board Member",
    )
    titled = _apply_recipient_flags(_flags("--recipient-title", "Director of Talent Acquisition"), base)
    assert titled.recipient_class == RecipientClass.TALENT_PARTNER
    assert persona_for_recipient(titled.recipient_class) == AudiencePersona.EXECUTIVE_RECRUITER
    assert _apply_recipient_flags(_flags("--audience", "recruiter"), base).recipient_class == RecipientClass.TALENT_PARTNER
    with pytest.raises(ValueError, match="does not match"):
        _apply_recipient_flags(_flags("--audience", "executive", "--recipient-class", "talent_partner"), base)


@pytest.mark.parametrize(
    ("raw", "expected_class", "expected_title"),
    [
        ({"recipient_class": "executive"}, RecipientClass.EXECUTIVE_PEER, "Senior Executive"),
        ({"lead_profile": {"title": "Chief Risk Officer"}}, RecipientClass.EXECUTIVE_PEER, "Chief Risk Officer"),
        ({}, RecipientClass.HIRING_MANAGER, "Hiring Leader"),
        ({"lead_profile": {"title": "VP Engineering"}}, RecipientClass.HIRING_MANAGER, "VP Engineering"),
        ({"audience_persona": "recruiter"}, RecipientClass.TALENT_PARTNER, "Talent Partner"),
    ],
)
def test_dispatch_labels_the_recipient_by_type(
    raw: dict, expected_class: RecipientClass, expected_title: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[TargetOpportunity] = []

    def capture(_self: object, _candidate: object, opportunity: TargetOpportunity, *_a: object, **_k: object) -> None:
        seen.append(opportunity)
        raise RuntimeError("captured")

    monkeypatch.setattr(OutreachOrchestrator, "generate_single_draft", capture)
    canonical_dispatch.run_canonical_apps_lic_spine({"offline_smoke": True, **raw}, tmp_path)
    assert (seen[0].recipient_class, seen[0].recipient_title) == (expected_class, expected_title)


# --- briefings -------------------------------------------------------------------------------------


BRIEFINGS = {
    "aig_svp_enterprise_architecture_briefing.md": ("AIG", "SVP Enterprise Architecture"),
    "anthropic_manager_applied_ai_architecture_partnerships_briefing.md": (
        "Anthropic", "Manager of Applied AI Architecture, Partnerships",
    ),
    "brown_brown_chief_ai_architect_briefing.md": ("Brown & Brown", "Chief AI Architect"),
    "citi_head_of_ai_strategy_briefing.md": ("Citi", "Head of AI Strategy - Firmwide AI"),
    "truist_pascal_briefing.md": ("Truist Financial", "Head of Agentic Engineering"),
}


def test_every_briefing_file_has_an_expected_title() -> None:
    assert {p.name for p in (ENGINE_ROOT / "config" / "targeting").glob("*_briefing.md")} == set(BRIEFINGS)


@pytest.mark.parametrize("name", sorted(BRIEFINGS))
def test_briefings_load_with_the_right_company_and_role(name: str) -> None:
    candidate, opportunity = MissionLoader.load_from_file(ENGINE_ROOT / "config" / "targeting" / name)
    assert (opportunity.company_name, opportunity.role_title) == BRIEFINGS[name]
    assert opportunity.role_title not in opportunity.recipient_title
    assert candidate.current_role == CandidateProfileLoader.load_default().current_role


def test_facts_without_a_job_stay_usable() -> None:
    fact = CandidateFact("f", "scale", "scaled a platform", metric="3x", source_reference="dossier")
    assert fact.evidence_text == "scaled a platform (metric: 3x)"
    assert dataclasses.replace(fact, employer="Example Co").evidence_text.endswith("(job: Example Co)")
