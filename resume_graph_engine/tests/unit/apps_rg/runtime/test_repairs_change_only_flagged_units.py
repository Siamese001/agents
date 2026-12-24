"""A judge-driven repair changes only what a failing judge flagged, on every path.

In run 46 the summary's third draft, a rewrite of its judged second draft, shared none of its five sentences, so
sentences nobody had faulted could get worse. Each test hands a stub writer's reply that rewrites everything to a
real repair path and checks that only the flagged unit moved. No model is called.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_rg.runtime.quality import flagged_unit_repair as fur
from apps_rg.runtime.quality import recovery_base as rb


def _row(findings: list[str], *, score: float = 0.6, passed: bool = False, key: str = "slot1_judge") -> dict[str, Any]:
    return {
        "provider_key": key, "provider_name": key, "evaluator_mode": "MODEL_BACKED", "provider_status": "MODEL_BACKED",
        "score_scale": "0_to_1", "score": score, "threshold": 0.8, "pass": passed, "decisive_failure": not passed, "findings": findings,
    }


def _result(raw: str) -> ProviderResult:
    return ProviderResult(
        provider_requested="external_claude", provider_attempted=True, provider_available=True, exact_provider_error=None,
        runtime_generation_status="REAL_LLM", model="writer", raw_model_output=raw, provider_response={},
    )


# --- The shared rules ---------------------------------------------------------------------------

UNITS = [
    fur.RepairUnit("1", "Led a platform team of twenty engineers.", ("reb_a",)),
    fur.RepairUnit("2", "Built claims software that cut review time in half.", ("reb_b",)),
    fur.RepairUnit("3", "Advised boards on model risk.", ("reb_c",)),
]
NEEDS = [{"root_id": "reb_a"}, {"root_id": "reb_missing"}]


def test_a_quote_opens_the_unit_it_falls_in_and_nothing_else() -> None:
    scope = fur.repair_scope(UNITS, [_row(['voice [AI_CADENCE]: cut review time in half'])])
    assert scope.open_ids == ("2",)


def test_a_quote_across_units_opens_each_of_them() -> None:
    scope = fur.repair_scope(UNITS, [_row(['flow [CHOPPY]: twenty engineers. Built claims software'])])
    assert scope.open_ids == ("1", "2")


@pytest.mark.parametrize(
    ("finding", "opened"),
    [
        ("remit [MISSING]: OMISSION: need 1 is not shown", "1"),  # the unit that cites the need's own fact
        ("remit [MISSING]: OMISSION: need 2 is not shown", "3"),  # nobody cites it: last unit serving no listed need
        ("remit [MISSING]: words that appear nowhere in this draft", "3"),
        ("a plain remark with no quote", "3"),
        ("remit [MISSING]: " + " ".join(u.text for u in UNITS), "3"),  # the whole section quoted places nothing
    ],
)
def test_an_omission_or_unplaced_finding_opens_exactly_one_unit(finding: str, opened: str) -> None:
    assert fur.repair_scope(UNITS, [_row([finding])], role_needs=NEEDS).open_ids == (opened,)


def test_an_omission_opens_the_unit_about_that_work_not_the_one_that_cites_everything() -> None:
    units = [fur.RepairUnit("1", "Leader", ("reb_a", "reb_b", "reb_c")), fur.RepairUnit("2", "X", ("reb_b",)), fur.RepairUnit("3", "Y", ("reb_a",))]
    assert fur.omission_unit_id(units, "OMISSION: need 1", [{"root_id": "reb_a"}]) == "3"


def test_passing_advisory_and_blocked_judges_open_nothing() -> None:
    quote = ["voice [X]: Advised boards on model risk"]
    rows = [_row(quote, passed=True), {**_row(quote), "advisory_only": True}, {**_row(quote), "provider_blocked": True}]
    assert fur.repair_scope(UNITS, rows).open_ids == ()


def test_a_bullet_check_opens_the_slots_it_names_and_a_missing_slot() -> None:
    bullets = [{"bullet_id": f"b_{n}", "bullet_text": f"Text {n}."} for n in (1, 2)]
    named = [{"gate_id": "x2_len", "failure_reason": "b_2:400 characters"}, {"gate_id": "x2_x1d_slot1", "failure_reason": "b_1"}]
    assert fur.bullet_repair_scope(bullets, ["b_1", "b_2"], named, []).open_ids == ("b_2",)
    assert fur.bullet_repair_scope(bullets, ["b_1", "b_2", "b_3"], [{"gate_id": "x2_count"}], []).open_ids == ("b_3",)
    assert fur.bullet_repair_scope(bullets, ["b_1", "b_2"], [{"gate_id": "x2_count"}], []).open_ids == ("b_1", "b_2")


# --- Summary ------------------------------------------------------------------------------------

SUMMARY = "Engineering executive for regulated firms. Built claims software for insurers. Led a team of twenty engineers. Holds an actuarial fellowship."
SUMMARY_ROWS = [
    {"claim_text": text, "source_fact_ids": [fact]}
    for text, fact in zip(SUMMARY.replace(". ", ".|").split("|"), ("reb_a", "reb_b", "reb_c", "reb_d"), strict=True)
]


def test_a_per_bullet_check_opens_only_the_bullets_that_failed_it() -> None:
    bullets = [{"bullet_id": f"b_{n}", "bullet_text": f"Built part {n} of the scheduling platform."} for n in (1, 2, 3)]
    gate = {
        "gate_id": "x2_example_density_required",
        "failure_reason": "each bullet needs an outcome",
        "observed_value": [
            {"bullet_id": "b_1", "passed": True, "failure_reason": None},
            {"bullet_id": "b_2", "passed": False, "failure_reason": "b_2: missing=['outcome']"},
            {"bullet_id": "b_3", "passed": True, "failure_reason": None},
        ],
    }
    scope = fur.bullet_repair_scope(bullets, ["b_1", "b_2", "b_3"], [gate], [])
    assert scope.open_ids == ("b_2",)
    assert "missing=['outcome']" in scope.reasons["b_2"][0]



def _run_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, replies: list[dict[str, Any]], verdicts: list[list[dict[str, Any]]]
) -> tuple[Any, list[dict[str, Any]], list[str]]:
    from apps_rg.runtime.sections.executive_summary_v2 import blind_judge_and_loop as loop
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import GenerationTurnOutput

    calls: list[dict[str, Any]] = []
    judged: list[str] = []

    def _writer(**kwargs: Any) -> GenerationTurnOutput:
        calls.append(kwargs)
        doc = replies[len(calls) - 1]
        return GenerationTurnOutput(
            attempt=kwargs["attempt"], messages=[], compiled_prompt="p", prompt_hash="h", model_name="m", temperature=0.4,
            runtime_generation_status="REAL_LLM", raw_output=json.dumps(doc), parsed_output=doc,
            resume_display_text=str(doc.get("resume_display_text") or ""), claim_ledger=list(doc.get("claim_ledger") or []),
            parse_error="", provider_request_data={}, provider_result_data={"provider_available": True},
        )

    def _judges(**kwargs: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        judged.append(kwargs["turn"].resume_display_text)
        return verdicts[len(judged) - 1], {}

    monkeypatch.setattr(loop, "evaluate_executive_summary_v2_x2", lambda **_k: [{"gate_id": "g", "pass": True}])
    outcome = loop.run_bounded_v2_generation_and_judge_loop(
        provider_name="external_claude", judge_mode="live", temperature=0.4, input_payload_hash="i", run_id="r", artifact_dir=tmp_path,
        target_company="Acme", target_title="Chief", jd_text="JD", briefing_text="", selected_fact_plan={"facts": []},
        allowed_fact_ids={"reb_a", "reb_b", "reb_c", "reb_d"}, allowed_fact_ids_ordered=["reb_a", "reb_b", "reb_c", "reb_d"],
        compact_verified_facts=[], verified_numbers=set(), verified_corpus_lower="", proof_pool_metadata={},
        generate_turn_fn=_writer, evaluate_judges_fn=_judges,
    )
    return outcome, calls, judged


FAIL_S3 = [_row(["voice [FLAT]: Led a team of twenty engineers"])]
PASS_ALL = [_row([], score=1.0, passed=True), _row([], score=1.0, passed=True, key="openai_chatgpt")]
FULL = {"resume_display_text": SUMMARY, "claim_ledger": SUMMARY_ROWS}


def test_summary_repair_keeps_every_unflagged_sentence_when_the_writer_rewrites_them_all(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    new = "All new opening. Another new sentence. Guided twenty engineers to production. A new ending."
    rows = [{"claim_text": s, "source_fact_ids": ["reb_a"]} for s in new.replace(". ", ".|").split("|")]
    outcome, calls, judged = _run_summary(
        monkeypatch, tmp_path, [FULL, {"resume_display_text": new, "claim_ledger": rows}], [FAIL_S3, PASS_ALL]
    )
    expected = SUMMARY.replace("Led a team of twenty engineers.", "Guided twenty engineers to production.")
    assert judged == [SUMMARY, expected] and outcome.final_turn.resume_display_text == expected
    ledger = outcome.final_turn.claim_ledger
    assert ledger[2]["claim_text"] == "Guided twenty engineers to production."
    assert [ledger[n] for n in (0, 1, 3)] == [SUMMARY_ROWS[n] for n in (0, 1, 3)]
    assert calls[1]["prior_draft"] == SUMMARY and "sentence 3" in calls[1]["repair_block"]
    assert json.loads(outcome.final_turn.raw_output)["resume_display_text"] == expected


def test_summary_repairs_restart_from_the_best_judged_draft_and_ties_do_not_replace_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _fix(text: str) -> dict[str, Any]:
        return {"repaired_sentences": [{"sentence": 3, "text": text, "source_fact_ids": ["reb_c"]}, {"sentence": 1, "text": "Not asked for."}]}

    outcome, calls, judged = _run_summary(
        monkeypatch, tmp_path, [FULL, _fix("Same score sentence."), _fix("Worse sentence.")],
        [FAIL_S3, [_row(["voice [FLAT]: Same score sentence"])], [_row(["voice [FLAT]: Worse sentence"], score=0.2)]],
    )
    assert outcome.final_turn.resume_display_text == SUMMARY and outcome.winning_attempt == 1
    assert all("Not asked for." not in text for text in judged)
    assert calls[2]["prior_draft"] == SUMMARY and "Same score sentence." in calls[2]["rejection_feedback"]


def test_a_repair_the_judges_accept_stays_when_their_new_finding_was_already_in_the_draft(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Run 48: the second draft fixed sentence 1 for both judges and was refused over an unchanged sentence. The
    third turn went back to the first draft and its answered findings; the new finding was never repaired."""
    other = SUMMARY.split(". ")[1]
    fixed = {"repaired_sentences": [{"sentence": 3, "text": "Guided twenty engineers to production.", "source_fact_ids": ["reb_c"]}]}
    second = [_row([], score=1.0, passed=True), _row([f"entailment [UNSUPPORTED]: {other}"], score=0.6, key="openai_chatgpt")]
    outcome, calls, judged = _run_summary(
        monkeypatch, tmp_path,
        [FULL, fixed, {"repaired_sentences": [{"sentence": 2, "text": "Built the claims software.", "source_fact_ids": ["reb_b"]}]}],
        [[_row(["voice [FLAT]: Led a team of twenty engineers"], score=0.75)] * 2, second, PASS_ALL],
    )
    assert "Guided twenty engineers to production." in calls[2]["prior_draft"]
    assert "- sentence 2:" in calls[2]["repair_block"] and "- sentence 3:" not in calls[2]["repair_block"]
    assert other in calls[2]["rejection_feedback"] and "Led a team of twenty engineers" not in calls[2]["rejection_feedback"]
    assert "Guided twenty engineers to production." in judged[2] and outcome.final_turn.resume_display_text == judged[2]


def test_summary_repair_that_changes_no_flagged_sentence_is_not_judged_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _outcome, calls, judged = _run_summary(monkeypatch, tmp_path, [FULL, FULL, FULL], [FAIL_S3])
    assert judged == [SUMMARY] and len(calls) == 3


# --- Bullets: the pool lanes --------------------------------------------------------------------

BULLETS = [{"bullet_id": f"bul_ibm_00{n}", "bullet_text": f"Judged bullet number {word}.", "source_fact_ids": [f"f{n}"]} for n, word in ((1, "one"), (2, "two"), (3, "three"))]
BULLET_ROWS = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in BULLETS]
BULLET_IDS = tuple(b["bullet_id"] for b in BULLETS)


def _run_pool_rewrite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, replies: list[list[dict[str, Any]]],
    rebuild_edit: Callable[[list[dict[str, Any]]], None] = lambda _b: None, score: float = 1.0,
) -> tuple[Any, str, list[Any]]:
    from apps_rg.runtime.reasoning.bullet_pool_reselection import LaneRebuildState, run_bullet_judge_llm_rewrite
    from apps_rg.runtime.section_repair_ledger import init_ledger

    init_ledger(tmp_path, section_id="ibm_bullets", run_id="r")
    turns: list[Any] = []

    def _writer(_provider: str, payload: dict[str, Any], **_k: Any) -> ProviderResult:
        turns.append(payload["messages"])
        return _result(json.dumps({"bullets": replies[len(turns) - 1]}))

    def _rebuild(doc: dict[str, Any]) -> LaneRebuildState:
        bullets = [dict(b) for b in doc["bullets"]]
        rebuild_edit(bullets)
        return LaneRebuildState(
            parsed=doc, bullets=bullets, claim_ledger=doc["claim_ledger"], coverage={}, parsed_for_x2=doc, canon_doc={},
            usage_doc={}, display_text="", parse_status="OK",
        )

    monkeypatch.setattr("apps_rg.runtime.providers.section_provider_call.call_section_model_provider", _writer)
    res, raw = run_bullet_judge_llm_rewrite(
        artifact_dir=tmp_path, section_id="ibm_bullets", run_id="r", provider_name="external_claude", provider_payload={},
        base_messages=[{"role": "user", "content": "Write"}], prior_raw_output='{"stale": "pool reply"}', required_bullet_ids=BULLET_IDS,
        parsed={"bullets": BULLETS}, bullets=BULLETS, claim_ledger=BULLET_ROWS, parsed_for_x2={},
        x1d=[_row(["voice [FLAT]: Judged bullet number two"])], x2=[{"gate_id": "g", "pass": True}], usage_doc={}, canon_doc={},
        runtime_generation_status="REAL_LLM", judge_mode="live", parse_json_fn=lambda s: (json.loads(s), ""), post_chain=lambda d: d,
        rebuild_state=_rebuild,
        run_x2=lambda st, _x: [{"gate_id": "g", "pass": "LONG" not in str(st.bullets), "failure_reason": "too long"}],
        run_judges=lambda _s, _k: [_row([], score=score, passed=score >= 0.8)],
        write_usage_ledger=lambda _s: None, write_lane_artifacts=lambda _s, _x: None,
    )
    return res, raw, turns


def _all_new(text: str) -> list[dict[str, Any]]:
    return [{"bullet_id": bid, "bullet_text": f"{text} {bid}.", "source_fact_ids": ["f9"]} for bid in BULLET_IDS]


def test_pool_bullet_rewrite_replaces_only_the_flagged_slot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    res, raw, turns = _run_pool_rewrite(monkeypatch, tmp_path, [_all_new("New")])
    assert res.fired and res.bullets == [BULLETS[0], _all_new("New")[1], BULLETS[2]]
    assert [r["claim_text"] for r in res.claim_ledger] == [b["bullet_text"] for b in res.bullets]
    assert json.loads(raw)["bullets"] == res.bullets
    assert "Judged bullet number one." in turns[0][1]["content"], "the writer was shown a stale reply, not the judged draft"


def test_pool_follow_up_turn_is_held_to_the_same_slot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    res, _raw, turns = _run_pool_rewrite(monkeypatch, tmp_path, [_all_new("LONG"), _all_new("Short")])
    assert len(turns) == 2 and res.bullets == [BULLETS[0], _all_new("Short")[1], BULLETS[2]]


def test_pool_rewrite_is_refused_when_a_rebuild_touches_an_unflagged_bullet(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def _edit(bullets: list[dict[str, Any]]) -> None:
        bullets[0]["bullet_text"] += " Edited."

    res, _raw, _turns = _run_pool_rewrite(monkeypatch, tmp_path, [_all_new("New")], rebuild_edit=_edit)
    assert not res.fired and res.bullets == BULLETS and res.receipt["rejected_reason"] == "unflagged_bullet_changed"


def test_pool_rewrite_that_scores_no_better_is_dropped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    res, _raw, _turns = _run_pool_rewrite(monkeypatch, tmp_path, [_all_new("New")], score=0.6)
    assert not res.fired and res.bullets == BULLETS and res.receipt["rejected_reason"] == "rejudge_not_improved"


# --- Competencies -------------------------------------------------------------------------------


def _skills() -> list[dict[str, Any]]:
    terms = ["Agentic workflow orchestration", "Retrieval pipelines at scale", "Audit trails for approvals"]
    return [{"category_label": "Skills", "terms": [{"term": t, "allocation_claim_unit_id": f"u{n}", "source_fact_ids": [f"reb_{n}"]} for n, t in enumerate(terms)]}]


@pytest.mark.parametrize(
    ("finding", "opened"),
    [
        ("voice [FLAT]: Retrieval pipelines at scale", ["u1"]),
        ("role_fit [MISSING]: OMISSION: need 1 has no term", ["u0"]),
        ("competency_scan_order [ORDER]: the section reads as a list of tools", ["u2"]),
    ],
)
def test_a_judge_finding_never_opens_the_whole_skills_section(finding: str, opened: list[str]) -> None:
    from apps_rg.runtime.sections.competency_term_slots import competency_judge_repair_reasons

    reasons = competency_judge_repair_reasons(_skills(), [_row([finding])], findings=[finding], role_needs=[{"root_id": "reb_0"}])
    assert list(reasons) == opened


# --- Recovery -----------------------------------------------------------------------------------


def _finished_lane(root: Path, rows: list[dict[str, Any]], *, status: str = "REAL_LLM") -> Path:
    lane = root / "ibm_bullets"
    lane.mkdir(parents=True)
    files = {
        "parsed_output.json": {"parsed": {"bullets": BULLETS, "claim_ledger": BULLET_ROWS, "selected_fact_plan": {"facts": []}}},
        "provider_response.json": {"runtime_generation_status": status, "model": "writer-model"},
        "x1d_llm_judge_outputs.json": {"judges": rows},
    }
    for name, doc in files.items():
        (lane / name).write_text(json.dumps(doc), encoding="utf-8")
    return lane


def _bind(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lane: Path) -> None:
    path = rb.write_recovery_base_manifest(tmp_path, rb.recovery_base_lanes({"ibm_bullets": str(lane)}))
    monkeypatch.setenv(rb.RECOVERY_BASE_MANIFEST_ENV, str(path))


def test_recovery_opens_with_the_judged_draft_and_calls_no_writer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from apps_rg.runtime.providers import section_provider_call as spc

    _bind(monkeypatch, tmp_path, _finished_lane(tmp_path / "first", FAIL_S3))
    monkeypatch.setattr(spc, "build_section_provider_gateway", lambda **_k: pytest.fail("the writer was called"))
    payload = {"messages": [{"role": "user", "content": "Write"}], "force_new_seed": True, "_reasoning_section_lane": "ibm_bullets"}
    out = spc.call_section_model_provider("external_claude", payload, artifact_dir=tmp_path, run_id="r")
    assert json.loads(out.raw_model_output) == {"bullets": BULLETS, "claim_ledger": BULLET_ROWS}
    assert out.model == "writer-model" and out.provider_response["recovery_base"]["transport_executed_this_invocation"] is False


def test_recovery_revision_turns_and_other_lanes_still_reach_the_writer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _bind(monkeypatch, tmp_path, _finished_lane(tmp_path / "first", FAIL_S3))
    opening = {"messages": [{"role": "user", "content": "Write"}], "force_new_seed": True}
    assert rb.recovered_opening_draft("ibm_bullets", opening) is not None
    assert rb.recovered_opening_draft("ibm_bullets", {**opening, "messages": [*opening["messages"], {"role": "assistant", "content": "{}"}]}) is None
    assert rb.recovered_opening_draft("ibm_bullets", {**opening, "force_new_seed": False}) is None
    assert rb.recovered_opening_draft("unify_bullets", opening) is None


def test_a_bullet_retry_in_recovery_reaches_the_writer_and_never_gets_the_saved_draft_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The retry note is a user turn, so the retry was taken for the opening call and got the refused draft again."""
    from apps_rg.runtime.judges.bullet_pool_claude_selector import PoolSelectionResult
    from apps_rg.runtime.providers import section_provider_call as spc
    from apps_rg.runtime.reasoning import bullet_lane_generation as generation

    _bind(monkeypatch, tmp_path, _finished_lane(tmp_path / "first", FAIL_S3))
    asked: list[str] = []

    def writer(**kwargs: Any) -> Any:
        def generate(_profile: Any, prompt: Any, **_k: Any) -> Any:
            asked.append("\n".join(block.content for block in prompt.prompt_blocks))
            raise RuntimeError("the stub writer was reached")

        return SimpleNamespace(generate=generate)

    monkeypatch.setattr(spc, "build_section_provider_gateway", writer)
    monkeypatch.setattr(
        generation,
        "run_claude_bullet_pool_selection",
        lambda **_: PoolSelectionResult(
            merged_parsed={"bullets": [], "claim_ledger": []}, selections=[], judge_output=None, selection_mode="test", source_path_by_slot={}
        ),
    )
    ids = tuple(str(b["bullet_id"]) for b in BULLETS)
    payload = {"messages": [{"role": "user", "content": "Write"}], "force_new_seed": True, "_reasoning_section_lane": "ibm_bullets"}
    try:
        generation.generate_bullet_lane_with_sc_and_claude(
            section_lane="ibm_bullets", slot_kind="bullets", provider_payload=payload, provider_profile="external_claude",
            parse_model_json=lambda text: (json.loads(text), ""), normalize_parsed=lambda p: p, artifact_dir=tmp_path,
            required_bullet_ids=ids, targeting_context={}, judge_mode="blocked_if_unavailable", use_sc_path=True,
        )  # fmt: skip
    except RuntimeError:
        pass
    assert asked and all("RETRY:" in prompt for prompt in asked)


def test_only_a_lane_a_real_judge_failed_has_a_base(tmp_path: Path) -> None:
    lanes = {
        "passed": _finished_lane(tmp_path / "a", PASS_ALL),
        "blocked": _finished_lane(tmp_path / "b", [{**_row([]), "provider_blocked": True}]),
        "no_writer": _finished_lane(tmp_path / "c", FAIL_S3, status="BLOCKED"),
        "failed": _finished_lane(tmp_path / "d", FAIL_S3),
    }
    assert list(rb.recovery_base_lanes({k: str(v) for k, v in lanes.items()})) == ["failed"]


def test_recovery_keeps_a_verdict_only_for_the_identical_judge_request(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from apps_rg.runtime.judges import x1d_ide_cli as cli

    lane = _finished_lane(tmp_path / "first", FAIL_S3)
    calls: list[str] = []
    model, effort = cli.second_judge_model("ibm_bullets")

    def _fake_cli(prompt: str, **kw: Any) -> Any:
        calls.append(prompt)
        return cli.OpenAICliResult(
            model_requested=kw["model"], judge_model_label=kw["model"], effort=kw["effort"], status="ok", response="{}",
            structured_output={"answer": len(calls)}, thread_id="t",
        )

    monkeypatch.setattr(cli, "run_openai_cli_structured", _fake_cli)

    def _judge(prompt: str, base: Path, key: str = "openai_chatgpt") -> None:
        cli.call_ide_cli_judge(
            prompt=prompt, model=model, input_hash="h", provider_key=key, artifact_base=base, reasoning_effort=str(effort), section_id="ibm_bullets"
        )

    _judge("Grade this", lane)
    _bind(monkeypatch, tmp_path, lane)
    again = tmp_path / "again"
    _judge("Grade this", again)
    assert len(calls) == 1
    raw = json.loads(next(again.glob("*provider_response_raw*")).read_text(encoding="utf-8"))
    assert raw["structured_output"] == {"answer": 1} and raw["reused_from"].startswith(str(lane))
    _judge("Grade this repaired draft", again)
    _judge("Grade this", again, key="slot1_judge")
    assert len(calls) == 3


@pytest.mark.parametrize(("rows", "expected"), [(FAIL_S3, ["ibm_bullets"]), (PASS_ALL, [])])
def test_recovery_agent_hands_its_dispatch_the_judged_drafts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, rows: list[dict[str, Any]], expected: list[str]
) -> None:
    from apps_rg.runtime.c0 import c0_perf_sync_helpers as c0
    from apps_rg.runtime.orchestration import patch_run
    from apps_rg.runtime.orchestration.ResumeRunRecoveryAgent import ResumeRunRecoveryAgent

    lane = _finished_lane(tmp_path / "first", rows)
    seen: list[bool] = []

    def _dispatch(*_a: Any, **_k: Any) -> dict[str, Any]:
        seen.append(rb.recovery_source_dir("ibm_bullets") == lane)
        return {"exit_code": 0, "target_lanes": ["ibm_bullets"]}

    monkeypatch.setattr(patch_run, "build_patch_plan", lambda *_a, **_k: SimpleNamespace(target_lanes=["ibm_bullets"]))
    monkeypatch.setattr(patch_run, "execute_patch_run", _dispatch)
    monkeypatch.setattr(c0, "collect_sealed_c0_manifest_for_lanes", lambda *_a, **_k: {"ibm_bullets": {"source_lane_dir": str(lane)}})
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    failing = {"x3_disposition": "X3A_DENY_REROUTE", "status": "BLOCKED", "signals": {"core_x3_non_authorizing_lanes": ["ibm_bullets"]}}
    ResumeRunRecoveryAgent(artifact_dir=run_dir).attempt_recovery(
        whole_run_exit=failing, whole_run_exit_identity={"run_id": "r"}, raw_request={}
    )
    assert seen == [bool(expected)]
    assert rb.recovery_source_dir("ibm_bullets") is None, "the base must not outlive the recovery round"


# --- Bullets: the role episode lanes ------------------------------------------------------------


def test_role_episode_bullet_rewrite_replaces_only_the_flagged_slot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from apps_rg.runtime.sections import role_episode_lane as rel_mod
    from apps_rg.runtime.sections.role_episode import lane_config as lc
    from apps_rg.runtime.sections.role_episode import lane_generation as lg

    ids = ["bul_slalom_001", "bul_slalom_002", "bul_slalom_003"]
    facts = [{"fact_id": i, "claim_text": f"Fact {i}."} for i in ids]
    first = [{"bullet_id": i, "bullet_text": f"Judged {i}.", "source_fact_ids": [i]} for i in ids]
    reply = [{**b, "bullet_text": f"Rewritten {b['bullet_id']}."} for b in first]
    meta = {"generation_mode": "sc", "selection_mode": "sc", "source_path_by_slot": dict.fromkeys(ids, "sc_path_0")}
    prompts: list[str] = []

    def _writer(_provider: str, payload: dict[str, Any], **_k: Any) -> ProviderResult:
        prompts.append(payload["messages"][-1]["content"])
        return _result(json.dumps({"bullets": reply}))

    def _judges(**kw: Any) -> list[dict[str, Any]]:
        return PASS_ALL if "Rewritten" in str(kw["l2"]["bullets"]) else [_row(["voice [FLAT]: Judged bul_slalom_002"])]

    raw = json.dumps({"bullets": first})
    for mod in (lg, rel_mod):
        monkeypatch.setattr(mod, "rel_posix", lambda *_a, **_k: "artifacts/test/slalom")
        monkeypatch.setattr(mod, "apply_proof_pool_to_usage_ledger", lambda doc, _p: doc)
        monkeypatch.setattr(mod, "generate_bullet_lane_with_sc_and_claude", lambda **_k: (_result(raw), raw, json.loads(raw), "", meta))
        monkeypatch.setattr(mod, "_materialize_bullet_generation", lambda **kw: (kw["parsed"]["bullets"], {}))
        monkeypatch.setattr(mod, "_normalize_role_episode_bullet_pool_parsed", lambda parsed, **_k: parsed)
        monkeypatch.setattr(mod, "_reconcile_final_materialized_selection_gate", lambda **_k: None)
        monkeypatch.setattr(mod, "run_role_episode_x2_gates", lambda **_k: [{"gate_id": "g", "pass": True}])
        monkeypatch.setattr(mod, "_judge_rows", _judges)
    monkeypatch.setattr(lg, "resolve_role_episode_required_bullet_ids", lambda *_a, **_k: ids)
    monkeypatch.setattr("apps_rg.runtime.providers.section_provider_call.call_section_model_provider", _writer)
    pool = SimpleNamespace(
        bullet_rows=facts, allowed_fact_ids=ids, selected_fact_plan={"facts": facts}, proof_pool_metadata={}, proof_pool_digest="d",
        proof_pool_ref="ref", proof_source="augmented_skills_graph", broad_skills_ledger_ref="", broad_skills_ledger_digest="",
        broad_skills_ledger_present=False, srfs_ref="", srfs_present=False, base_resume_override_used=False,
        base_resume_fallback_used=False, targeting_inputs_used={}, section="slalom_bullets",
    )
    employment = [{"employer": "Slalom Consulting", "title": "Senior Director", "start_date": "2020", "end_date": "2023", "bullets": []}]
    res = lg.run_role_episode_generation_stage(
        SimpleNamespace(provider="external_claude", temperature=0.35, target_title="SVP", target_company="Acme", jd_text="JD", briefing="", mock_judges=False),
        {
            "sid": "slalom_bullets", "cfg": lc._ROLE_LANES["slalom_bullets"], "max_output_tokens": 1200, "run_id": "r", "artifact_dir": tmp_path,
            "runtime_payload": {"run_id": "r", "jd_text": "JD", "target_title": "SVP", "target_company": "Acme", "briefing": ""},
            "pool": pool, "base": {"candidate_name": "C", "facts": {"employment": employment}}, "selected_fact_plan": {"facts": facts},
            "allowed_fact_ids": ids, "facts": facts, "companion_text": "", "prompt_text": "Write", "prompt_hash": "p" * 20,
            "compiled_obj": SimpleNamespace(system_preamble="s"), "generation_model": "m",
        },
        provider_gateway_fn=lambda *_a, **_k: None,
    )
    assert [b["bullet_text"] for b in res["l2"]["bullets"]] == ["Judged bul_slalom_001.", "Rewritten bul_slalom_002.", "Judged bul_slalom_003."]
    assert len(prompts) == 1 and "ONLY THESE BULLETS MAY CHANGE" in prompts[0]
    assert res["l2"]["generation_meta"]["source_path_by_slot"] == {**dict.fromkeys(ids, "sc_path_0"), "bul_slalom_002": "in_lane_rewrite"}
