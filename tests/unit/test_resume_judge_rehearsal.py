"""ops_scripts/resume_judge_rehearsal.py on a small synthetic saved run.

Dry mode builds every packet through the section runners with zero model calls. Live mode is driven end to end
through the production judge dispatch with a fake OpenAI CLI (a script in a temporary folder) and the synthetic
sign-in the root conftest installs; no test ever starts an installed CLI.
"""

from __future__ import annotations

import json
import stat
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest

from infrastructure.sdks_mcps import openai_cli_transport as cx
from infrastructure.sdks_mcps.drafting_model_ssot import COMMERCIAL_LLM_KEY_NAMES
from ops_scripts import resume_judge_rehearsal as rh

x1d_ide_cli = rh.x1d_ide_cli

SPAN = "Built the shared evaluation platform"
SECTIONS = ("headline", "executive_summary", "ibm_bullets", "unify_narrative")
NEEDS_SECTIONS = SECTIONS

# A fake OpenAI CLI: answers --version, logs every call, and answers the judge's own output schema: every
# check YES quoting SPAN, except the check named by "no_check", which it answers NO with SPAN. The transport
# passes the CLI only allowlisted variables, so the fake reads its controls from fake_control.json beside it.
_FAKE_CLI = textwrap.dedent(
    """\
    #!{python}
    import json, os, sys
    args = sys.argv[1:]
    if args == ["--version"]:
        print("codex-cli 0.177.3")
        sys.exit(0)
    prompt = sys.stdin.read()
    ctl = json.load(open(os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "fake_control.json"), encoding="utf-8"))
    with open(ctl["log"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"argv": args, "prompt_len": len(prompt)}}) + "\\n")
    schema = json.load(open(args[args.index("--output-schema") + 1], encoding="utf-8"))
    no_check = ctl.get("no_check", "")
    span = ctl["span"]
    checks = {{}}
    for cid in schema["properties"]["checks"]["properties"]:
        verdict = "NO" if cid == no_check else "YES"
        checks[cid] = {{"reason": "fake judge reason for " + cid, "verdict": verdict, "evidence_span": span}}
    answer = json.dumps({{"cold_read_takeaway": "fake cold read of the draft", "checks": checks, "failure_tags": []}})
    def emit(obj):
        print(json.dumps(obj), flush=True)
    emit({{"type": "thread.started", "thread_id": "thread-" + str(abs(hash(prompt + " ".join(args))) % 10**9)}})
    emit({{"type": "turn.started"}})
    emit({{"type": "item.completed", "item": {{"id": "item_9", "type": "agent_message", "text": answer}}}})
    with open(args[args.index("-o") + 1], "w", encoding="utf-8") as fh:
        fh.write(answer)
    emit({{"type": "turn.completed", "usage": {{"input_tokens": 3000, "cached_input_tokens": 0, "output_tokens": 400,
          "reasoning_output_tokens": 100}}}})
    """
)


def _write(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2)
    path.write_text(text, encoding="utf-8")


def _facts() -> list[dict[str, Any]]:
    return [
        {"fact_id": "fact_platform", "claim_text": f"{SPAN} used by twelve product teams."},
        {"fact_id": "fact_team", "claim_text": "Led a team of 40 engineers across three sites."},
    ]


def _targeting() -> dict[str, str]:
    return {
        "target_title": "Chief Example Officer",
        "target_company": "Example Labs",
        "jd_text": "The role leads applied AI platforms and engineering teams.",
        "briefing": "Example Labs is growing its AI platform group.",
    }


def _role_needs(section: str) -> list[dict[str, Any]]:
    return [
        {
            "need_id": f"{section}#need1",
            "source": "job_posting",
            "source_id": "jdreq:1",
            "ask": _targeting()["jd_text"],
            "answered_part": ["The role leads applied AI platforms"],
            "statement": f"{SPAN} used by twelve product teams.",
            "root_id": "fact_platform",
            "match_tier": "clause",
            "also_answers": [],
        }
    ]


def _grade_only_packet(section: str, candidate: dict[str, Any], rubric: str = "old rubric") -> dict[str, Any]:
    return {
        "judge_packet_version": "apps_rg_grade_only_judge_packet_v2",
        "section": section,
        "candidate_output": candidate,
        "claim_ledger": [{"claim_text": SPAN, "source_fact_ids": ["fact_platform"]}],
        "allowed_fact_packet": {"allowed_fact_ids": ["fact_platform", "fact_team"], "facts": _facts()},
        "targeting_context": _targeting(),
        "deterministic_gate_summary": {"x2_judge_snapshot_pending": {"pass": True}, "x2_overlap_engine": {}},
        "section_specific_rubric": rubric,
        **({"section_role_needs": _role_needs(section)} if section in NEEDS_SECTIONS else {}),
    }


@pytest.fixture(autouse=True)
def _production_judge_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production judges run on the keyless OpenAI CLI. Pinned here because another package's conftest sets the
    process-wide default to ``external_api`` at import, which reroutes the slots when the suites run together."""
    monkeypatch.setenv(x1d_ide_cli.JUDGE_TRANSPORT_ENV, "ide_cli")


@pytest.fixture()
def saved_run(tmp_path: Path) -> Path:
    run = tmp_path / "saved" / "full_resume_test0001"
    _write(run / "validated_inputs" / "job_description_text.abc.txt", _targeting()["jd_text"])
    _write(run / "apps_rg_u0_validated_request.json", {"target_role": "Chief Example Officer", "target_company": "Example Labs"})
    brief = run / "research" / "delegated_briefing.txt"
    _write(brief, _targeting()["briefing"])
    _write(run / "ingress_raw.json", {"manual_brief": f"/elsewhere/{run.name}/research/delegated_briefing.txt"})
    lanes = run / "lanes"
    headline = f"AI Platform Executive | {SPAN}"
    _write(lanes / "headline" / "headline_judge_packet.json", _grade_only_packet(
        "headline", {"headline_line": headline, "resume_display_text": headline, "companion_context": "Other sections."}))
    bullets = [{"bullet_id": "b1", "bullet_text": f"{SPAN} used by twelve product teams."},
               {"bullet_id": "b2", "bullet_text": "Led a team of 40 engineers across three sites."}]
    _write(lanes / "ibm_bullets" / "ibm_bullets_judge_packet.json", _grade_only_packet(
        "ibm_bullets", {"bullets": bullets, "resume_display_text": "\n".join(b["bullet_text"] for b in bullets)}))
    narrative = f"{SPAN} and led a team of 40 engineers."
    _write(lanes / "unify_narrative" / "unify_narrative_judge_packet.json", _grade_only_packet(
        "unify_narrative", {"narrative_sentence": narrative, "resume_display_text": narrative,
                            "companion_bullets_context": "Companion bullet text."}))
    _write(lanes / "unify_narrative" / "runtime_payload.json", {})
    summary = f"{SPAN} used by twelve product teams. Led a team of 40 engineers across three sites."
    _write(lanes / "executive_summary" / "judge_packet.json", {
        "judge_packet_version": "executive_summary_judge_packet_v3_blind",
        "section": "executive_summary",
        "candidate_output": {"resume_display_text": summary,
                             "claim_ledger": [{"claim_text": summary, "source_fact_ids": ["fact_platform", "fact_team"]}]},
        "claim_ledger": [{"claim_text": summary, "source_fact_ids": ["fact_platform", "fact_team"]}],
        "allowed_fact_packet": _facts(),
        "targeting_context": _targeting(),
        "section_rubric": "old rubric",
        "section_role_needs": _role_needs("executive_summary"),
    })
    _write(lanes / "executive_summary" / "selected_fact_plan.json", {"facts": _facts()})
    for section in SECTIONS:
        _write(lanes / section / "x2_gate_outputs.json", {"gates": []})
    _write(run / "modular_r4" / "final_resume_assembly" / "final_resume.json", {
        "final_resume_hash": "abc",
        "candidate_identity": {"name": "Test Person"},
        "sections": [
            {"section_id": "headline", "assemble_order": 1, "l2_output_snapshot": {"headline_line": headline}},
            {"section_id": "executive_summary", "assemble_order": 2, "l2_output_snapshot": {"resume_display_text": summary}},
        ],
    })
    return run


@pytest.fixture()
def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / "fakebin" / "codex"
    binary.parent.mkdir()
    binary.write_text(_FAKE_CLI.format(python=sys.executable), encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "fake_cli_calls.jsonl"
    monkeypatch.setenv(cx.OPENAI_CLI_ENV_VAR, str(binary))
    (binary.parent / "fake_control.json").write_text(json.dumps({"log": str(log), "span": SPAN}), encoding="utf-8")
    for key in COMMERCIAL_LLM_KEY_NAMES:
        monkeypatch.delenv(key, raising=False)
    cx._version_banner.cache_clear()
    return log


def _calls(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []


def _args(saved_run: Path, out: Path, *extra: str) -> list[str]:
    sections = [arg for section in SECTIONS for arg in ("--section", section)]
    return ["--run-dir", str(saved_run), "--out-dir", str(out), *sections, *extra]


def test_dry_mode_builds_every_packet_with_zero_model_calls(saved_run: Path, fake_cli: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    before = rh.source_tree_stamp(saved_run)

    assert rh.main(_args(saved_run, out)) == rh.EXIT_OK

    assert _calls(fake_cli) == []
    receipt = json.loads((out / "rehearsal_receipt.json").read_text(encoding="utf-8"))
    assert receipt["mode"] == "dry" and receipt["build_tripwire_attempts"] == {} and receipt["saved_run_changed"] == {}
    assert rh.source_tree_stamp(saved_run) == before
    rows = {r["section"]: r for r in json.loads((out / "dry_token_table.json").read_text(encoding="utf-8"))["rows"]}
    assert set(rows) == {*SECTIONS, rh.COHERENCE_SECTION}
    for row in rows.values():
        assert row["prompt_tokens_est"] > 0
        assert row["input_token_ceiling"] == cx.OPENAI_CLI_TRIMMED_INPUT_TOKEN_CEILING + row["prompt_tokens_est"] + row["schema_tokens_est"]
        assert {s["slot"] for s in row["slots"].values()} == {"Slot 1", "Slot 2"}
    for section in SECTIONS:
        assert rows[section]["draft_unchanged"] is True
        assert rows[section]["rubric_changed_since_run"] is True  # the fixture's "old rubric" is not today's
        assert Path(rows[section]["packet_path"]).is_file()
    assert not (out / "verdict_table.json").exists()
    assert "| headline |" in (out / "dry_token_table.md").read_text(encoding="utf-8")


def test_dry_packets_are_the_section_runners_own(saved_run: Path, tmp_path: Path) -> None:
    run = rh.validate_run_dir(saved_run)
    job = rh.build_section_job(run, "unify_narrative", tmp_path / "out")
    packet = json.loads(Path(job.packet_path).read_text(encoding="utf-8"))

    assert job.runner == "run_unify_narrative_judges"
    # The runner moves companion text out of the draft into targeting context, as production does.
    assert "companion_bullets_context" not in packet["candidate_output"]
    assert packet["targeting_context"]["companion_context"] == "Companion bullet text."
    assert packet["section_specific_rubric"] != "old rubric"
    assert job.full_prompt.startswith(rh.V3_JUDGE_SYSTEM_PROMPT)
    assert packet["candidate_output"]["narrative_sentence"] in job.full_prompt


def test_live_mode_dispatches_both_slots_and_the_coherence_review(saved_run: Path, fake_cli: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"

    status = rh.main(_args(saved_run, out, "--live", "--max-calls", "30"))

    calls = _calls(fake_cli)
    assert len(calls) == 2 * (len(SECTIONS) + 1)
    efforts = [next(a.split("=", 1)[1] for a in c["argv"] if a.startswith("model_reasoning_effort=")) for c in calls]
    assert sorted(efforts) == ["high"] * (len(SECTIONS) + 1) + ["medium"] * (len(SECTIONS) + 1)
    table = json.loads((out / "verdict_table.json").read_text(encoding="utf-8"))
    rows = table["rows"]
    assert table["calls_started"] == len(calls)
    assert {(r["section"], r["slot"]) for r in rows} == {(s, slot) for s in (*SECTIONS, rh.COHERENCE_SECTION) for slot in ("Slot 1", "Slot 2")}
    for row in rows:
        assert row["prompt_matches_build"] is True
        assert row["input_tokens"] == 3000 and row["output_tokens"] == 400
        assert row["within_ceiling"] is True
        assert row["latency_s"] is not None and row["model"]
    assert {r["effort"] for r in rows if r["slot"] == "Slot 1"} == {"high"}
    assert {r["effort"] for r in rows if r["slot"] == "Slot 2"} == {"medium"}
    receipt = json.loads((out / "rehearsal_receipt.json").read_text(encoding="utf-8"))
    assert receipt["sign_in"]["passed"] is True and receipt["saved_run_changed"] == {}
    assert receipt["calls_with_unbuilt_prompt"] == 0
    assert len(list((out / "raw").glob("*.json"))) == len(calls)
    assert status in (rh.EXIT_OK, rh.EXIT_REJECTIONS)
    assert (out / "coherence" / "full_resume_llm_coherence_review.json").is_file()


def test_live_rejection_records_the_failed_check_and_the_judges_words(
    saved_run: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.runtime.judges.v3_section_judge import get_apps_rg_v3_profile

    check_id = get_apps_rg_v3_profile("ibm_bullets").checks[0].id
    control = fake_cli.parent / "fakebin" / "fake_control.json"
    control.write_text(json.dumps({**json.loads(control.read_text(encoding="utf-8")), "no_check": check_id}), encoding="utf-8")
    out = tmp_path / "out"

    status = rh.main(["--run-dir", str(saved_run), "--out-dir", str(out), "--section", "ibm_bullets", "--no-coherence", "--live"])

    assert status == rh.EXIT_REJECTIONS
    rows = json.loads((out / "verdict_table.json").read_text(encoding="utf-8"))["rows"]
    assert len(rows) == 2
    for row in rows:
        assert row["outcome"] == "FAIL"
        [failed] = row["failed_checks"]
        assert failed["check_id"] == check_id and failed["verdict"] == "NO"
        assert failed["evidence_span"] == SPAN and failed["reason"] == f"fake judge reason for {check_id}"
    assert check_id in (out / "verdict_table.md").read_text(encoding="utf-8")


def test_live_budget_is_a_hard_cap(saved_run: Path, fake_cli: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"

    rh.main(_args(saved_run, out, "--live", "--max-calls", "3", "--no-coherence", "--section-workers", "1"))

    assert len(_calls(fake_cli)) <= 3
    rows = json.loads((out / "verdict_table.json").read_text(encoding="utf-8"))["rows"]
    assert sum(1 for r in rows if r["outcome"] in ("PASS", "FAIL")) <= 3
    assert any(r["outcome"] in ("NOT_RUN", "BLOCKED") for r in rows)


def test_live_refuses_without_the_enterprise_sign_in(
    saved_run: Path, fake_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "no_sign_in"))
    out = tmp_path / "out"

    assert rh.main(_args(saved_run, out, "--live")) == rh.EXIT_SIGN_IN_REFUSED

    assert _calls(fake_cli) == []
    receipt = json.loads((out / "rehearsal_receipt.json").read_text(encoding="utf-8"))
    assert receipt["sign_in"]["refused"] is True and receipt["sign_in"]["code"] == "JUDGE_SIGN_IN_UNAVAILABLE"
    assert not (out / "dry_token_table.json").exists()


def test_output_folder_inside_the_saved_run_is_refused(saved_run: Path) -> None:
    assert rh.main(["--run-dir", str(saved_run), "--out-dir", str(saved_run / "rehearsal")]) == rh.EXIT_BAD_INPUT
    assert not (saved_run / "rehearsal").exists()


def test_a_non_cli_judge_transport_is_refused(saved_run: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(x1d_ide_cli.JUDGE_TRANSPORT_ENV, "external_api")
    assert rh.main(["--run-dir", str(saved_run), "--out-dir", str(tmp_path / "out")]) == rh.EXIT_BAD_INPUT
    assert not (tmp_path / "out" / "dry_token_table.json").exists()


def test_coherence_context_is_found_inside_the_moved_run(saved_run: Path) -> None:
    text, source = rh.coherence_context(rh.validate_run_dir(saved_run))
    # Both whole, labeled as the assembler labels them (final_resume_assembler._resolve_full_resume_jd_context).
    assert text == f"JOB_DESCRIPTION:\n{_targeting()['jd_text']}\n\nBRIEFING:\n{_targeting()['briefing']}"
    assert "research/delegated_briefing.txt" in source


def test_meter_refuses_past_the_budget_without_calling() -> None:
    meter = rh.CallMeter(1, {rh.sha256_text("p"): "headline"})
    seen: list[str] = []

    def real(prompt: str, **_: Any) -> Any:
        seen.append(prompt)
        raise cx.OpenAICliTimeoutError("slow")

    metered = meter.wrap(real)
    with pytest.raises(cx.OpenAICliTimeoutError):
        metered("p", model="m", json_schema={})
    with pytest.raises(rh.RehearsalBudgetExhausted):
        metered("p", model="m", json_schema={})
    assert seen == ["p"] and meter.started == 1
    assert [r.refused_by_budget for r in meter.records] == [False, True]
    assert meter.records[0].section == "headline" and meter.records[0].error_type == "OpenAICliTimeoutError"
