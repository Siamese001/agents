"""Outreach drafting on the keyless headless Claude CLI and OpenAI CLI-only judging (operator policy 12/18/2026).

A fixture ``claude`` executable stands in for the signed-in Claude Code CLI: it answers the R0 JSON
contract for each touch, so these tests exercise the real subprocess transport, prompt assembly,
R0 parsing, fact-id subset enforcement, deterministic repair/validation and the OpenAI CLI judge routing
(the file name keeps its historical agy label because the policy registry cites it).
"""

from __future__ import annotations

import json
import stat
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

from apps_eval.graders.judge.blind_protocol import OPENAI_CLI_EVALUATOR_KIND
from apps_lic.domain.models import (
    AudiencePersona,
    CandidateFact,
    CandidateProfile,
    ChannelType,
    RecipientClass,
    RelationshipDistance,
    TargetOpportunity,
)
from apps_lic.judges import ide_cli_judge as lic_ide
from apps_lic.judges.evaluator import ExecutiveOutreachJudgePanel
from apps_lic.pipeline.touch_sequence import TouchSequencePlanner
from apps_lic.runtime.model_registry import OutreachModelRegistry
from apps_lic.runtime.providers import host_cli_drafting as hcd
from apps_lic.runtime.whole_run_exit import evaluate_whole_run_exit
from infrastructure.sdks_mcps import host_cli_drafting_transport as cct
from infrastructure.sdks_mcps.openai_cli_transport import OpenAICliResult, clear_openai_cli_quota_cooldowns
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing
from infrastructure.sdks_mcps.drafting_model_ssot import (
    COMMERCIAL_LLM_KEY_NAMES,
    CommercialLLMEgressBlocked,
    UnapprovedDraftingModelError,
)

PROFILES = Path(__file__).resolve().parents[1] / "config" / "provider_profiles.yaml"
PAIRING = load_openai_cli_judge_pairing()


def _openai_cli_result(model: str, effort: str | None, payload: dict[str, Any], *, thread: str, tokens: int = 420) -> OpenAICliResult:
    return OpenAICliResult(model_requested=model, judge_model_label=model, effort=str(effort), status="SUCCESS",
                       response=json.dumps(payload), structured_output=payload,
                       usage={"total_tokens": tokens}, thread_id=thread, duration_seconds=1.0)


def _panel_result(**overrides: Any) -> lic_ide.LicIdeCliJudgeResult:
    slot1 = PAIRING.slot1("standard")
    fields: dict[str, Any] = {"passed": True, "score": 0.9, "normalized_unit_score": 0.9}
    fields.update(overrides)
    return lic_ide.LicIdeCliJudgeResult("rubric_panel", slot1.model, slot1.model, slot1.effort, "openai", **fields)

_FAKE = textwrap.dedent(
    """\
    #!{python}
    import json, os, re, sys
    args = sys.argv[1:]
    if args == ["--version"]:
        print("2.1.345 (Claude Code)")
        sys.exit(0)
    prompt = sys.stdin.read()
    log_dir = os.environ["FAKE_CLAUDE_LOG_DIR"]
    n = len(os.listdir(log_dir)) + 1
    leaked = sorted(k for k in os.environ if k in {keys!r})
    with open(os.path.join(log_dir, "call_%03d.json" % n), "w", encoding="utf-8") as fh:
        json.dump({{"argv": args, "prompt": prompt, "leaked": leaked}}, fh)
    model = args[args.index("--model") + 1]
    touch = int(re.search(r"touch_number must be (\\d+)", prompt).group(1))
    facts = re.findall(r"^\\[fact_id:([^\\].]+)\\] ([^\\n(]+)", prompt, re.M)
    name = re.search(r"Start the body with 'Hi ([^,']+),'", prompt).group(1)
    mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
    feedback = "PREVIOUS ATTEMPT FAILED" in prompt
    fid, stmt = facts[min(touch - 1, len(facts) - 1)]
    stmt = stmt.strip().rstrip(".")
    if touch == 3:
        body = "Hi %s,\\n\\nI realize priorities shift quickly, so no pressure at all.\\n\\nWould it help to reconnect next quarter instead?" % name
        cited = []
    else:
        lead = stmt[0].lower() + stmt[1:]
        body = "Hi %s,\\n\\nIn my recent work I %s.\\n\\nWould a short exchange on how you are approaching this be useful?" % (name, lead)
        cited = [fid]
    if mode == "no_question_first" and touch == 1 and not feedback:
        body = body.rsplit("\\n\\n", 1)[0]
    if mode == "invent_fact" and touch == 1:
        cited = [fid, "fact_invented_999"]
    out = {{"touch_number": touch, "subject": "Platform reliability perspective", "body": body,
            "cited_fact_ids": cited, "metric_bindings": {{}}}}
    payload = {{"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(out),
               "structured_output": out, "session_id": "sess-%03d" % n, "duration_ms": 900,
               "usage": {{"input_tokens": 1200, "output_tokens": 180}},
               "modelUsage": {{model: {{"inputTokens": 1200}}}}}}
    print(json.dumps(payload))
    """
)


@pytest.fixture()
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text(_FAKE.format(python=sys.executable, keys=sorted(COMMERCIAL_LLM_KEY_NAMES)), encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    log_dir = tmp_path / "calls"
    log_dir.mkdir()
    monkeypatch.setenv(cct.CLAUDE_CLI_ENV_VAR, str(binary))
    monkeypatch.setenv("FAKE_CLAUDE_LOG_DIR", str(log_dir))
    monkeypatch.delenv(hcd.DRAFTING_TRANSPORT_ENV, raising=False)
    monkeypatch.setenv("APPS_LIC_JUDGE_TRANSPORT", "deterministic")
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(key, "sk-test-not-real")
    cct._version_banner.cache_clear()
    OutreachModelRegistry.clear_cache()
    return log_dir


def _calls(log_dir: Path) -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(log_dir.glob("call_*.json"))]


def _candidate() -> CandidateProfile:
    return CandidateProfile(
        candidate_id="cand_cli_01",
        full_name="Alex Rivera",
        target_title="VP of Platform Engineering",
        current_title="VP of Platform Engineering",
        executive_summary="Platform engineering executive.",
        verified_facts=[
            CandidateFact("fact_cli_1", "reliability", "Cut production incident volume by 38% across 40 services", "38%", "cand_chunk_01"),
            CandidateFact("fact_cli_2", "scale", "Led a 120-person platform organization through a cloud migration", "120", "cand_chunk_02"),
            CandidateFact("fact_cli_3", "delivery", "Shortened release cycles from monthly to weekly", None, "cand_chunk_03"),
            CandidateFact("fact_unbound", "claim", "An unsourced claim the model must never see", None, None),
        ],
    )


def _opportunity() -> TargetOpportunity:
    return TargetOpportunity(
        opportunity_id="opp_cli_01",
        company_name="Northwind Bank",
        role_title="Head of Platform Engineering",
        industry="Financial Services",
        recipient_name="Jordan",
        recipient_title="CTO",
        recipient_class=RecipientClass.HIRING_MANAGER,
        relationship_distance=RelationshipDistance.COLD,
        strategic_priorities=["platform reliability"],
        briefing_text="Northwind Bank is prioritizing platform reliability across its core banking estate.",
        sealed_resolution={"is_verified": True, "resolution_source": "MANUAL", "evidence_count": 1},
    )


def test_profiles_route_drafting_to_cli_and_every_judge_to_openai_cli() -> None:
    OutreachModelRegistry.clear_cache()
    doc = yaml.safe_load(PROFILES.read_text(encoding="utf-8"))
    assert doc["cli_routing_policy"]["external_api_retained_only_for"] == []
    assert doc["cli_drafting"]["transport"] == "claude_cli"
    assert doc["ide_cli_judging"]["cli_env_var"] == "OPENAI_CLI_BIN"
    for role in ("executive_outreach_generator", "recruiter_outreach_generator"):
        pin = OutreachModelRegistry.get_model_pin(role)
        assert pin.transport == "claude_cli" and pin.provider_family == "anthropic"
        assert pin.model == "claude-sonnet-5-6" and not pin.backup_model and not pin.backup_provider
    for role in ("rubric_judge_panel", "x1d_proof_judge_primary", "x1d_proof_judge_secondary"):
        pin = OutreachModelRegistry.get_model_pin(role)
        # A judge profile names a pairing role, never a slug: its model and effort come from the shared pairing.
        assert "model" not in doc["profiles"][role] and "reasoning_effort" not in doc["profiles"][role], role
        assert pin.transport == "openai_cli" and pin.provider_family == "openai" and pin.pairing_role, role
        assert pin.model in PAIRING.judge_models(), role
    assert OutreachModelRegistry.get_model_pin("x1d_proof_judge_primary").model == PAIRING.slot1("enhanced").model
    assert OutreachModelRegistry.get_model_pin("x1d_proof_judge_primary").reasoning_effort == PAIRING.slot1("enhanced").effort
    assert OutreachModelRegistry.get_model_pin("rubric_judge_panel").reasoning_effort == PAIRING.slot1("standard").effort
    primary, secondary, p_backups, s_backups = lic_ide.resolve_lic_ide_judge_slots("anthropic")
    assert (primary.model, secondary.model) == (PAIRING.slot1().model, PAIRING.slot2().model)
    # A backup equal to the slot's own model is no backup: with one approved model there is none.
    assert p_backups == [m for m in [PAIRING.selector().model] if m != primary.model]
    assert s_backups == [m for m in [PAIRING.selector().model] if m != secondary.model]
    with pytest.raises(lic_ide.LicIdeCliJudgeConfigError):
        lic_ide.resolve_lic_ide_judge_slots("openai")
    with pytest.raises(lic_ide.LicIdeCliJudgeConfigError, match="UNAPPROVED_JUDGE_MODEL"):
        lic_ide.assert_outreach_judge_models(["claude-sonnet-5-6"])
    with pytest.raises(lic_ide.LicIdeCliJudgeConfigError, match="UNAPPROVED_JUDGE_MODEL"):
        lic_ide.assert_outreach_judge_models(["gemini-4-carbon-high"])
    for role in ("x1d_proof_judge_primary", "x1d_proof_judge_secondary"):
        assert OutreachModelRegistry.verify_cross_family_orthogonality("anthropic", role) is True
    decision = evaluate_whole_run_exit(x2_passed=True, quorum_passed=True, drafter_family="anthropic")
    assert decision.drafter_judge_orthogonal is True and decision.x3_disposition.value == "X3D_ALLOW_FINISH"


def test_fixture_cli_drafts_all_three_touches_with_provenance(fake_cli: Path) -> None:
    planner = TouchSequencePlanner()
    assert planner.drafting_transport() == "claude_cli"
    seq = planner.plan_sequence(_candidate(), _opportunity(), ChannelType.LINKEDIN_INMAIL, audience_persona=AudiencePersona.EXECUTIVE_CONTACT)
    calls = _calls(fake_cli)
    assert len(calls) >= 3
    for call in calls:
        argv = call["argv"]
        assert call["leaked"] == []
        assert argv[argv.index("--model") + 1] == "claude-sonnet-5-6"
        assert argv[argv.index("--tools") + 1] == ""
        schema = json.loads(argv[argv.index("--json-schema") + 1])
        assert set(schema["required"]) >= {"touch_number", "subject", "body", "cited_fact_ids", "metric_bindings"}
        assert "$schema" not in schema  # the real CLI rejects the draft-2020-12 meta reference
        assert "[fact_id:fact_cli_1]" in call["prompt"] and "fact_unbound" not in call["prompt"]
        assert "<untrusted_data>" in call["prompt"]
    assert [t.touch_number for t in seq.touches] == [1, 2, 3]
    for touch in seq.touches:
        prov = touch.draft.metadata["drafting_provenance"]
        assert prov["model_drafted"] is True and prov["transport"] == "claude_cli"
        assert prov["drafting_model_label"] == "Claude Sonnet 5.6" and prov["drafter_family"] == "anthropic"
        assert prov["session_id"].startswith("sess-") and prov["usage"]["output_tokens"] == 180
        assert set(touch.draft.grounded_facts_used) <= {"fact_cli_1", "fact_cli_2", "fact_cli_3"}
        assert touch.draft.body.startswith("Hi Jordan,")
    assert seq.touches[1].draft.subject.startswith("Re: ")
    drafting = seq.metadata["drafting"]
    assert drafting["model_drafted"] is True and drafting["execution_label"] == "MODEL_DRAFTED"
    assert drafting["drafting_model_labels"] == ["Claude Sonnet 5.6"]


def test_regeneration_recalls_cli_with_failure_feedback(fake_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "no_question_first")
    seq = TouchSequencePlanner().plan_sequence(_candidate(), _opportunity(), ChannelType.LINKEDIN_INMAIL)
    prompts = [c["prompt"] for c in _calls(fake_cli)]
    retry = [p for p in prompts if "PREVIOUS ATTEMPT FAILED" in p]
    assert retry, "the failing touch must be redrafted with the validator feedback"
    assert "touch_number must be 1" in retry[0]
    t1 = seq.touches[0].draft
    assert t1.metadata["drafting_provenance"]["attempt"] >= 1
    assert t1.metadata["drafting_provenance"]["feedback_applied"]
    assert len(prompts) <= 3 + TouchSequencePlanner.MAX_TOUCH_RETRIES * 3


def test_invented_fact_id_fails_closed(fake_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "invent_fact")
    drafter = hcd.HostCliOutreachDrafter()
    with pytest.raises(hcd.DraftFactCitationError, match="fact_invented_999"):
        drafter.draft_touch(
            candidate=_candidate(), opportunity=_opportunity(), channel=ChannelType.LINKEDIN_INMAIL,
            persona=AudiencePersona.EXECUTIVE_CONTACT, touch_number=1,
        )


def _profiles_with(tmp_path: Path, role: str, **overrides: Any) -> Path:
    doc = yaml.safe_load(PROFILES.read_text(encoding="utf-8"))
    doc["profiles"][role].update(overrides)
    out = tmp_path / "provider_profiles.yaml"
    out.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return out


@pytest.mark.parametrize("model", ["claude-fable-5-2", "claude-opus-4-7", "gemini-4-carbon-high", "gpt-5.6-luna"])
def test_unapproved_drafting_model_fails_before_launch(fake_cli: Path, tmp_path: Path, model: str) -> None:
    cfg = _profiles_with(tmp_path, "executive_outreach_generator", model=model)
    OutreachModelRegistry.clear_cache()
    drafter = hcd.HostCliOutreachDrafter(config_path=cfg)
    with pytest.raises(UnapprovedDraftingModelError):
        drafter.draft_touch(
            candidate=_candidate(), opportunity=_opportunity(), channel=ChannelType.LINKEDIN_INMAIL,
            persona=AudiencePersona.EXECUTIVE_CONTACT, touch_number=1,
        )
    assert _calls(fake_cli) == []


def test_keyed_paths_fail_closed(fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    keyed = _profiles_with(tmp_path, "executive_outreach_generator", provider_class="external_api", transport="external_api")
    OutreachModelRegistry.clear_cache()
    with pytest.raises(CommercialLLMEgressBlocked):
        OutreachModelRegistry.get_model_pin("executive_outreach_generator", keyed)
    backup_dir = tmp_path / "backup"
    backup_dir.mkdir()
    backup = _profiles_with(backup_dir, "executive_outreach_generator", backup_provider="openai", backup_model="gpt-5.6-luna")
    OutreachModelRegistry.clear_cache()
    with pytest.raises(CommercialLLMEgressBlocked):
        hcd.HostCliOutreachDrafter(config_path=backup).resolve_drafting_pin(AudiencePersona.EXECUTIVE_CONTACT)
    with pytest.raises(CommercialLLMEgressBlocked):
        lic_ide.resolve_lic_judge_transport("external_api")
    monkeypatch.setenv(hcd.DRAFTING_TRANSPORT_ENV, "external_api")
    with pytest.raises(CommercialLLMEgressBlocked):
        hcd.resolve_lic_drafting_transport()
    assert _calls(fake_cli) == []


def test_production_never_falls_back_to_the_template(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"PATH": "/nonexistent"}
    monkeypatch.setattr(hcd, "_in_pytest", lambda _env: False)
    assert hcd.resolve_lic_drafting_transport(environ=env) == "claude_cli"
    with pytest.raises(hcd.LicDraftingError, match="offline-smoke"):
        hcd.resolve_lic_drafting_transport(environ={hcd.DRAFTING_TRANSPORT_ENV: "offline_template"})
    assert hcd.resolve_lic_drafting_transport(offline_smoke=True, environ=env) == "offline_template"


def test_offline_smoke_template_is_labelled_not_model_drafted(fake_cli: Path) -> None:
    seq = TouchSequencePlanner(offline_smoke=True).plan_sequence(_candidate(), _opportunity(), ChannelType.LINKEDIN_INMAIL)
    assert _calls(fake_cli) == []
    for touch in seq.touches:
        prov = touch.draft.metadata["drafting_provenance"]
        assert prov["transport"] == "offline_template" and prov["model_drafted"] is False
        assert not prov["drafting_model_label"]
    assert seq.metadata["drafting"]["execution_label"] == "OFFLINE_TEMPLATE_NOT_MODEL_DRAFTED"
    assert seq.metadata["x3_disposition"] == "X3E_SAFE_ABSTAIN"


def test_panel_judge_runs_on_openai_cli_with_the_real_drafter_family(fake_cli: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_openai_cli_quota_cooldowns()
    drafted = hcd.HostCliOutreachDrafter().draft_touch(
        candidate=_candidate(), opportunity=_opportunity(), channel=ChannelType.LINKEDIN_INMAIL,
        persona=AudiencePersona.EXECUTIVE_CONTACT, touch_number=1,
    )
    from apps_lic.domain.models import OutreachMessageDraft

    draft = OutreachMessageDraft(
        draft_id="d1", channel=ChannelType.LINKEDIN_INMAIL, subject=drafted.subject, body=drafted.body,
        grounded_facts_used=drafted.fact_ids, metadata={"drafting_provenance": drafted.provenance},
    )
    seen: dict[str, Any] = {}

    def fake_panel(**kwargs: Any) -> lic_ide.LicIdeCliJudgeResult:
        seen.update(kwargs)
        lic_ide.assert_outreach_judge_models([PAIRING.slot1().model], drafter_family=kwargs["drafter_family"])
        return _panel_result()

    monkeypatch.setattr(lic_ide, "call_outreach_panel_ide_cli_judge", fake_panel)
    panel = ExecutiveOutreachJudgePanel()
    out = panel.evaluate_ide_cli(draft, _candidate(), _opportunity())
    if out["status"] == "STAGE_A_BLOCKED":
        pytest.fail(f"fixture draft should clear the deterministic gate: {out['deterministic_violations']}")
    assert seen["drafter_family"] == "anthropic"
    assert out["ide_cli_judge"]["provider_family"] == "openai" and out["ide_cli_judge"]["transport"] == "openai_cli"


def test_x1d_quorum_on_openai_cli_reports_anthropic_writer_vs_openai_judges(monkeypatch: pytest.MonkeyPatch) -> None:
    from apps_lic.judges.evaluator import GradeOnlyJudgePacket, evaluate_x1d_judge_quorum

    clear_openai_cli_quota_cooldowns()
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (True, ""))
    models: list[str] = []
    check_ids = [c.id for c in lic_ide._sequence_v3_profile().checks]

    def fake_run_openai_cli(prompt: str, *, model: str, json_schema: dict[str, Any], effort: str | None = None, **_: Any) -> OpenAICliResult:
        models.append(model)
        payload = {"cold_read_takeaway": "Grounded peer-level sequence.",
                   "checks": {k: {"verdict": "YES", "evidence_span": ""} for k in check_ids}, "failure_tags": []}
        return _openai_cli_result(model, effort, payload, thread=f"t_{len(models)}", tokens=300)

    monkeypatch.setattr(lic_ide, "run_openai_cli_structured", fake_run_openai_cli)
    packet = GradeOnlyJudgePacket(
        touches=({"touch_number": 1, "subject": "s", "body": "Cut incidents by 38% [fact_id:fact_cli_1]. Worth comparing notes?", "cited_fact_ids": ["fact_cli_1"]},),
        allocated_fact_ids_by_touch={1: ["fact_cli_1"]}, drafter_model_id="claude-sonnet-5-6", drafter_family="anthropic",
    )
    report = evaluate_x1d_judge_quorum(packet, transport="ide_cli", openai_cli_bin="/fake/codex")
    assert models == [PAIRING.slot1().model, PAIRING.slot2().model]
    assert report.votes[0].thread_id != report.votes[1].thread_id  # two independent calls
    assert report.drafter_family == "anthropic" and report.drafter_judge_orthogonal is True
    assert {v.provider_family for v in report.votes} == {"openai"}
    openai = evaluate_x1d_judge_quorum(packet, drafter_family="openai", drafter_model_id="gpt-5.6-luna", transport="ide_cli", openai_cli_bin="/fake/codex")
    assert openai.self_grading_blocked is True and openai.quorum_passed is False
    assert len(models) == 2, "an unapproved writer never reaches a judge"


def test_no_keyed_vendor_client_under_outreach_src() -> None:
    src = Path(__file__).resolve().parents[1] / "src"
    banned = ("import anthropic", "from anthropic", "import openai", "from openai", "google.generativeai", "from google import genai")
    hits = [
        f"{p.relative_to(src)}: {b}"
        for p in src.rglob("*.py")
        for b in banned
        if b in p.read_text(encoding="utf-8")
    ]
    assert hits == []


def test_production_preflight_fails_closed_without_the_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(hcd, "_in_pytest", lambda _env: False)
    monkeypatch.delenv(hcd.DRAFTING_TRANSPORT_ENV, raising=False)
    monkeypatch.setenv(cct.CLAUDE_CLI_ENV_VAR, str(tmp_path / "missing-claude"))
    cct._version_banner.cache_clear()
    with pytest.raises(hcd.LicDraftingUnavailable, match="DRAFTING_CLI_UNAVAILABLE"):
        hcd.require_drafting_cli_ready()
    assert hcd.require_drafting_cli_ready(offline_smoke=True) == "offline_template"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Charles Morris", "Hi Charles,"),
        ("Jordan", "Hi Jordan,"),
        ("Executive Hiring Leader", "Hi,"),
        ("Talent Lead", "Hi,"),
        ("", "Hi,"),
        (None, "Hi,"),
    ],
)
def test_salutation_uses_first_name_and_skips_role_placeholders(name: Any, expected: str) -> None:
    assert hcd.salutation_for(name) == expected


def test_drafting_prompt_greets_by_first_name_not_full_name(fake_cli: Path) -> None:
    import dataclasses

    opp = dataclasses.replace(_opportunity(), recipient_name="Charles Morris")
    compiled, _allowed = hcd.HostCliOutreachDrafter().build_prompt(
        candidate=_candidate(), opportunity=opp, channel=ChannelType.LINKEDIN_INMAIL,
        persona=AudiencePersona.EXECUTIVE_CONTACT, touch_number=1,
    )
    text = json.dumps(compiled, default=str) if not isinstance(compiled, str) else compiled
    assert "Start the body with 'Hi Charles,'" in text
    assert "Hi Charles Morris" not in text


def _capture_panel_prompt(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def fake_failover(**kwargs: Any) -> lic_ide.LicIdeCliJudgeResult:
        seen.update(kwargs)
        return _panel_result()

    monkeypatch.setattr(lic_ide, "_run_with_failover", fake_failover)
    return seen


def test_panel_judge_sees_the_verified_briefing_the_drafter_saw(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture_panel_prompt(monkeypatch)
    lic_ide.call_outreach_panel_ide_cli_judge(
        subject="s", body="Hi Jordan,\n\nBody?", channel="linkedin_inmail", recipient_class="hiring_manager",
        verified_facts=["fact_cli_1: Cut incidents by 38%"], company_name="Northwind Bank",
        opportunity_context="Sealed briefing:\nNorthwind runs care centers on AWS Connect.",
    )
    envelope = json.loads(seen["prompt"].split("<sealed_blind_evaluation_envelope", 1)[1].split(">", 1)[1].rsplit("</sealed_blind_evaluation_envelope>", 1)[0])
    evidence = envelope["source_evidence_after_draft"]
    assert "AWS Connect" in evidence["opportunity_context"]
    assert evidence["verified_facts"] == ["fact_cli_1: Cut incidents by 38%"]
    assert seen["pin"].model == PAIRING.slot1("standard").model and seen["pin"].reasoning_effort == PAIRING.slot1("standard").effort
    assert seen["pin"].model not in seen["backup_models"] and set(seen["backup_models"]) <= set(PAIRING.judge_models())


def test_panel_evaluator_passes_briefing_only_when_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_panel(**kwargs: Any) -> lic_ide.LicIdeCliJudgeResult:
        seen.update(kwargs)
        return _panel_result()

    monkeypatch.setattr(lic_ide, "call_outreach_panel_ide_cli_judge", fake_panel)
    from apps_lic.domain.models import OutreachMessageDraft

    draft = OutreachMessageDraft(
        draft_id="d1", channel=ChannelType.LINKEDIN_INMAIL, subject="Platform reliability perspective",
        body="Hi Jordan,\n\nIn my recent work I cut production incident volume by 38% across 40 services.\n\nWould a short exchange on how you are approaching this be useful?",
        grounded_facts_used=["fact_cli_1"], metadata={"drafting_provenance": {"drafter_family": "anthropic"}},
    )
    panel = ExecutiveOutreachJudgePanel()
    verified = _opportunity()
    out = panel.evaluate_ide_cli(draft, _candidate(), verified)
    if out["status"] == "STAGE_A_BLOCKED":
        pytest.fail(f"fixture draft should clear the deterministic gate: {out['deterministic_violations']}")
    assert "core banking estate" in seen["opportunity_context"]
    import dataclasses

    unverified = dataclasses.replace(_opportunity(), sealed_resolution={"is_verified": False, "resolution_source": "HERMETIC_FALLBACK"})
    seen.clear()
    panel.evaluate_ide_cli(draft, _candidate(), unverified)
    assert "core banking estate" not in seen["opportunity_context"]
    assert "Briefing verified: no" in seen["opportunity_context"]


def test_run_directory_persists_the_raw_openai_cli_judge_verdict(fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The OpenAI CLI Judge v3 verdict must be inspectable from the run directory, not only from live tracing."""
    from apps_lic.__main__ import main as apps_lic_main

    clear_openai_cli_quota_cooldowns()
    monkeypatch.setenv("APPS_LIC_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (True, ""))
    check_ids = [c.id for c in lic_ide._single_draft_v3_profile().checks]
    prompts: list[str] = []

    def fake_run_openai_cli(prompt: str, *, model: str, json_schema: dict[str, Any], effort: str | None = None, **_: Any) -> OpenAICliResult:
        prompts.append(prompt)
        payload = {"cold_read_takeaway": "Grounded peer note.",
                   "checks": {k: {"verdict": "YES", "evidence_span": ""} for k in check_ids}, "failure_tags": []}
        return _openai_cli_result(model, effort, payload, thread="thread_panel_1")

    monkeypatch.setattr(lic_ide, "run_openai_cli_structured", fake_run_openai_cli)
    run_dir = tmp_path / "run"
    apps_lic_main(["run", "--demo", "--artifact-dir", str(run_dir), "--json"])
    if not prompts:
        pytest.fail("the OpenAI CLI panel judge never ran (draft blocked before Stage B?)")
    report = json.loads((run_dir / "evaluation_report.json").read_text(encoding="utf-8"))
    assert report["llm_judge_executed"] is True and report["evaluator_kind"] == OPENAI_CLI_EVALUATOR_KIND
    raw = report["ide_cli_judge"]["ide_cli_judge"]
    slot1 = PAIRING.slot1("standard")
    assert raw["model_requested"] == slot1.model and raw["effort"] == slot1.effort and raw["thread_id"] == "thread_panel_1"
    assert raw["transport"] == "openai_cli" and "model_reported" not in raw
    assert set(raw["checks"]) == set(check_ids)
    receipt = json.loads((run_dir / "run_receipt.json").read_text(encoding="utf-8"))
    judging = receipt["judging"]
    assert judging["llm_judge_executed"] is True and judging["transport"] == raw["transport"]
    assert judging["model_requested"] == slot1.model and judging["checks"] == {k: "YES" for k in check_ids}
    assert "model_reported" not in judging
    draft = json.loads((run_dir / "outreach_draft.json").read_text(encoding="utf-8"))
    assert draft["judging"]["thread_id"] == "thread_panel_1"
    validation = json.loads((run_dir / "validation_report.json").read_text(encoding="utf-8"))
    assert validation["ide_cli_judge"]["llm_judge_executed"] is True


def test_failed_openai_cli_verdict_blocks_the_persisted_rubric_report() -> None:
    from apps_lic.judges.evaluator import EvaluationReport
    from apps_lic.pipeline.orchestrator_pkg.draft_and_validation import apply_ide_cli_judge_to_report, summarize_ide_cli_judge

    payload = {"passed": False, "status": "BLOCKED", "llm_judge_executed": True, "normalized_unit_score": 0.4,
               "ide_cli_judge": {"transport": "openai_cli", "model_requested": PAIRING.slot1().model,
                                 "checks": {"non_generic_peer_voice": {"verdict": "NO"}},
                                 "violations": ["non_generic_peer_voice [AI_FILLER_VOICE]: Hi Charles Morris,"]}}
    report = EvaluationReport(passed=True)
    out = apply_ide_cli_judge_to_report(report, payload)
    assert out["passed"] is False and out["status"] == "BLOCKED" and out["evaluator_kind"] == OPENAI_CLI_EVALUATOR_KIND
    assert out["ide_cli_judge"] == payload and report.passed is False
    assert "AI_FILLER_VOICE" in " ".join(report.feedback)
    assert summarize_ide_cli_judge(payload)["checks"] == {"non_generic_peer_voice": "NO"}
    assert summarize_ide_cli_judge(None) == {"llm_judge_executed": False, "status": "NOT_RUN"}
    untouched = apply_ide_cli_judge_to_report(EvaluationReport(passed=True), None)
    assert untouched["evaluator_kind"] == "deterministic_gate" and "ide_cli_judge" not in untouched


def test_failed_openai_cli_verdict_feeds_back_into_a_bounded_redraft(fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed OpenAI CLI Judge v3 verdict is sent back to the drafter as critique, within the touch retry cap."""
    from apps_lic.pipeline.orchestrator import OutreachOrchestrator

    clear_openai_cli_quota_cooldowns()
    monkeypatch.setenv("APPS_LIC_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setattr(lic_ide, "openai_cli_ready", lambda b=None: (True, ""))
    check_ids = [c.id for c in lic_ide._single_draft_v3_profile().checks]
    judge_calls: list[str] = []

    def fake_run_openai_cli(prompt: str, *, model: str, json_schema: dict[str, Any], effort: str | None = None, **_: Any) -> OpenAICliResult:
        grounding = "NO" if not judge_calls else "YES"
        judge_calls.append(grounding)
        checks = {k: {"verdict": "YES", "evidence_span": ""} for k in check_ids}
        checks["verified_candidate_grounding"] = {"verdict": grounding, "evidence_span": "" if grounding == "YES" else "Hi Jordan,"}
        payload = {"cold_read_takeaway": "Peer note.", "checks": checks,
                   "failure_tags": [] if grounding == "YES" else ["HALLUCINATED_FACT"]}
        return _openai_cli_result(model, effort, payload, thread=f"thread_{grounding}")

    monkeypatch.setattr(lic_ide, "run_openai_cli_structured", fake_run_openai_cli)
    orch = OutreachOrchestrator()
    import dataclasses

    # The fixture drafter quotes fact_cli_1, so anchor the verified priority to it (keeps Lens 3 satisfied).
    opp = dataclasses.replace(_opportunity(), strategic_priorities=["production incident volume"])
    draft, verdict = orch.generate_single_draft(_candidate(), opp, ChannelType.LINKEDIN_INMAIL,
                                                auto_research=False, artifact_dir=tmp_path / "run")
    attempts = draft.metadata["redraft_attempts"]
    if attempts[0]["status"] != "BLOCKED" or not any("HALLUCINATED_FACT" in v or "verified_candidate_grounding" in v for v in attempts[0]["violations"]):
        pytest.fail(f"first attempt should be blocked by the OpenAI CLI grounding check: {attempts}")
    assert verdict.passed is True and len(attempts) == 2 and attempts[1]["status"] == "PASSED", (judge_calls, attempts, verdict.failure_reasons, draft.metadata.get("ide_cli_judge"))
    prompts = [c["prompt"] for c in _calls(fake_cli)]
    assert "PREVIOUS ATTEMPT FAILED THESE CHECKS" not in prompts[0]
    assert any("PREVIOUS ATTEMPT FAILED THESE CHECKS" in p and "verified_candidate_grounding" in p for p in prompts[1:])
    assert draft.metadata["drafting_provenance"]["attempt"] == 1
    saved = json.loads((tmp_path / "run" / "outreach_draft.json").read_text(encoding="utf-8"))
    assert [a["status"] for a in saved["redraft_attempts"]] == ["BLOCKED", "PASSED"]
