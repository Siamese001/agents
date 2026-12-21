"""The agents jury follows the core-governance same-family rule (operator decision 12/20/2026).

Two ``openai`` verdicts count as two opinions only when they name their approved model id and come from two
separate calls (distinct call or attempt ids, distinct raw responses) on one sealed blind packet, and neither
call saw the other's verdict; the sealed bundle is passed through to the plugin. Every other family keeps the
distinct-family rule. Under a router without ``SAME_FAMILY_SECOND_OPINION_FAMILIES`` (plugin 1.4.1, the live
one until 1.4.2 ships) every same-family pair fails closed.

The 1.4.2 cases build real sealed packets and two-pass calls with the plugin's own builders, so they run only
when the bridge loads plugin 1.4.2 (``CORE_GOVERNANCE_MCP_DIR=<plugin 1.4.2>/mcp``).
"""
from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from apps_eval.graders.judge import multi_judge_jury as mjj
from apps_eval.graders.judge._core_governance_bridge import (
    get_judge_blind_protocol_v3,
    get_judge_v3_rigor_engine,
)
from apps_eval.graders.judge.blind_protocol import OPENAI_CLI_EVALUATOR_KIND, same_family_second_opinion_families
from apps_eval.graders.judge.multi_judge_jury import aggregate_disjoint_ide_jury_verdicts
from infrastructure.sdks_mcps.openai_cli_judge_pairing import load_openai_cli_judge_pairing

SOL = load_openai_cli_judge_pairing().slot1().model
# A non-OpenAI juror family for the distinct-family cases (agy families are retired and refused).
OPEN_WEIGHTS = "open_weights"
OTHER_KIND = "llm_subagent_blind_judge"
# A Claude-written draft is recorded with the writer's vendor family.
AUTHOR = "anthropic"
PROFILE = "executive_summary"
DRAFT = (
    "Executive Summary: Led a 40-person platform group that cut release lead time from 9 days to 2 days "
    "across 14 product teams in 2025."
)
SOURCE = "2025 platform review: release lead time fell from 9 days to 2 days across 14 product teams."
FIRST_TAKEAWAY = "A platform leader cut release lead time from 9 days to 2 days across 14 product teams in 2025."
SECOND_TAKEAWAY = "The draft credits one leader with shrinking release lead time to two days for fourteen teams."

PLUGIN_142 = bool(same_family_second_opinion_families()) and mjj._plugin_takes_sealed_bundle()
needs_142 = pytest.mark.skipif(
    not PLUGIN_142,
    reason="core-governance 1.4.2 (same-family openai second opinion) is not live; run with "
    "CORE_GOVERNANCE_MCP_DIR=<core-governance 1.4.2>/mcp",
)
# The plugin accepts an OpenAI CLI verdict only once it lists the OpenAI CLI evaluator kind (pending in 1.4.2).
PLUGIN_TAKES_OPENAI_KIND = OPENAI_CLI_EVALUATOR_KIND in getattr(
    get_judge_blind_protocol_v3(), "VALID_LLM_SUBAGENT_KINDS", frozenset()
)
needs_openai_kind = pytest.mark.skipif(
    not (PLUGIN_142 and PLUGIN_TAKES_OPENAI_KIND),
    reason="the loaded core-governance does not yet accept evaluator_kind openai_cli_headless_blind_judge",
)


def _seal() -> dict[str, Any]:
    return get_judge_blind_protocol_v3().build_sealed_v3_blind_bundle(
        case_id="AGENTS-OPENAI-CLI-JURY",
        profile_token=PROFILE,
        candidate_payload=DRAFT,
        primary_source=SOURCE,
        author_model_family=AUTHOR,
        preferred_judge_family=SOL,
    )


def _call(
    bundle: dict[str, Any],
    *,
    tag: str,
    takeaway: str,
    effort: str = "high",
    model: str = SOL,
    family: str = "openai",
    kind: str = OPENAI_CLI_EVALUATOR_KIND,
) -> dict[str, Any]:
    """One separate two-pass call on the sealed packet, stamped the way the plugin's headless runner stamps it."""
    bp = get_judge_blind_protocol_v3()
    prof = get_judge_v3_rigor_engine().JudgeRubricRegistryV3.load_central().get_profile(PROFILE)
    order = list(range(len(prof.checks)))
    pass2_prompt, _ = bp.assemble_v3_pass2_prompt(
        prof,
        cold_read_takeaway=takeaway,
        candidate_draft=bundle["candidate_draft_clean"],
        primary_source=bundle["primary_source_text"],
        counterweights=bundle["verified_counterweights"],
        question_order=order,
    )
    checks = {chk.id: {"verdict": "YES", "evidence_span": ""} for chk in prof.checks}
    p1 = json.dumps({"cold_read_takeaway": takeaway}, sort_keys=True)
    p2 = json.dumps({"checks": checks}, sort_keys=True)
    raw = bp.compute_sha256_hex(p1 + "\n---PASS2---\n" + p2)
    labelled = f"{model}-{effort}" if family == "openai" else model
    return {
        "evaluator_kind": kind,
        "judge_model_family": family,
        "judge_model_id": labelled,
        "requested_model_id": labelled,
        "reasoning_effort": effort,
        "external_http_call_count": 0,
        "score_scale": "0_to_1",
        "bundle_digest": bundle["bundle_digest"],
        "artifact_sha256": bundle["artifact_sha256"],
        "rubric_sha256": bundle["rubric_sha256"],
        "author_model_family": bundle["author_model_family"],
        "cold_read_takeaway": takeaway,
        "checks": checks,
        "failure_tags": [],
        "question_order": order,
        "raw_response_sha256": raw,
        "verdict": "PASS",
        "normalized_unit_score": 1.0,
        "critical_veto_triggered": False,
        "llm_judge_executed": True,
        "runner_invocation_record": {
            "requested_model_id": labelled,
            "stream_init_model": labelled,
            "echo_nonce_verified": True,
            "pass_scheduling": "sequential",
            "pass1_completed_before_pass2": True,
            "pass1_conversation_id": f"{tag}-pass1",
            "pass2_conversation_id": f"{tag}-pass2",
            "pass1_prompt_sha256": bp.compute_sha256_hex(bundle["judge_visible_envelope"]["pass1_prompt"]),
            "pass2_prompt_sha256": bp.compute_sha256_hex(pass2_prompt),
            "tool_calls_attempted": 0,
            "raw_response_sha256": raw,
            "pass1_raw_stdout": p1,
            "pass2_raw_stdout": p2,
        },
    }


def _jury(bundle: dict[str, Any], members: list[dict[str, Any]], **kw: Any) -> Any:
    params: dict[str, Any] = {
        "expected_artifact_sha256": bundle["artifact_sha256"],
        "expected_bundle_digest": bundle["bundle_digest"],
        "expected_rubric_sha256": bundle["rubric_sha256"],
        "author_model_family": AUTHOR,
        "sealed_bundle": bundle,
    }
    params.update(kw)
    return aggregate_disjoint_ide_jury_verdicts("AGENTS-OPENAI-CLI-JURY", members, **params)


def _plain(family: str, model: str, *, call: str, kind: str = OPENAI_CLI_EVALUATOR_KIND) -> dict[str, Any]:
    """A minimal verdict (no plugin builders), enough for the checks that run before the plugin is asked."""
    return {
        "case_id": "AGENTS-OPENAI-CLI-JURY",
        "artifact_sha256": "c" * 64,
        "verdict": "PASS",
        "normalized_unit_score": 0.95,
        "evaluator_kind": kind,
        "judge_model_family": family,
        "requested_model_id": model,
        "call_id": call,
        "raw_response_sha256": call * 64,
        "bundle_digest": "1" * 64,
        "external_http_call_count": 0,
    }


def _agg(members: list[dict[str, Any]], **kw: Any) -> Any:
    return aggregate_disjoint_ide_jury_verdicts("AGENTS-OPENAI-CLI-JURY", members, expected_artifact_sha256="c" * 64, **kw)


# --- runs under any plugin --------------------------------------------------------------------------------------


def test_two_verdicts_of_one_non_openai_family_are_still_refused() -> None:
    with pytest.raises(ValueError, match="duplicate model family 'open_weights'"):
        _agg(
            [
                _plain(OPEN_WEIGHTS, "", call="a", kind=OTHER_KIND),
                _plain(OPEN_WEIGHTS, "", call="b", kind=OTHER_KIND),
            ]
        )


@pytest.mark.parametrize(
    ("family", "model", "kind"),
    [
        ("carbon", "gemini-4-carbon-high", "antigravity_ide_blind_subagent_judge"),  # ssot: exempt(HARDCODED_MODEL_LITERAL)
        ("neon", "", OTHER_KIND),
        (OPEN_WEIGHTS, "", "antigravity_headless_blind_judge"),
    ],
)
def test_a_retired_agy_juror_is_refused(family: str, model: str, kind: str) -> None:
    # No agy family (or Antigravity runner kind) sits on a jury, even beside an approved OpenAI CLI member.
    with pytest.raises(ValueError, match="RETIRED_JUDGE_(FAMILY|EVALUATOR_KIND)_REFUSED"):
        _agg([_plain("openai", f"{SOL}-high", call="a"), _plain(family, model, call="b", kind=kind)])


def test_an_openai_verdict_naming_only_its_family_is_refused() -> None:
    other = _plain(OPEN_WEIGHTS, "", call="b", kind=OTHER_KIND)
    with pytest.raises(ValueError, match="must name its approved model id"):
        _agg([_plain("openai", "", call="a"), other])
    with pytest.raises(ValueError, match="must name its approved model id"):
        _agg([_plain("openai", "gpt-6.2-sol-ultra", call="a"), other])


def test_the_evaluator_kind_must_match_the_family() -> None:
    other = _plain(OPEN_WEIGHTS, "", call="b", kind=OTHER_KIND)
    with pytest.raises(ValueError, match="must carry evaluator_kind"):
        _agg([_plain("openai", SOL, call="a", kind=OTHER_KIND), other])
    with pytest.raises(ValueError, match="carries the OpenAI CLI evaluator kind"):
        _agg([_plain("openai", SOL, call="a"), _plain(OPEN_WEIGHTS, "", call="b")])
    # The effort-suffixed model id names the approved model.
    pooled = _agg([_plain("openai", f"{SOL}-high", call="a"), other], author_model_family=AUTHOR)
    assert pooled.verdict == "PASS" and set(pooled.member_families) == {"openai", OPEN_WEIGHTS}


def test_a_sol_pair_without_the_sealed_packet_is_refused() -> None:
    with pytest.raises(ValueError, match="duplicate model family 'openai'"):
        _agg([_plain("openai", SOL, call="a"), _plain("openai", SOL, call="b")], author_model_family=AUTHOR)


@pytest.mark.skipif(PLUGIN_142, reason="checks the fail-closed behavior of a 1.4.1 router only")
def test_a_1_4_1_router_admits_no_same_family_pair() -> None:
    assert same_family_second_opinion_families() == frozenset()


# --- plugin 1.4.2 -----------------------------------------------------------------------------------------------


@needs_openai_kind
def test_a_sol_pair_from_separate_calls_clears_the_jury() -> None:
    bundle = _seal()
    members = [
        _call(bundle, tag="sol-1", takeaway=FIRST_TAKEAWAY, effort="medium"),
        _call(bundle, tag="sol-2", takeaway=SECOND_TAKEAWAY),
    ]
    jury = _jury(bundle, members)
    assert jury.passed is True and jury.verdict == "PASS"
    assert jury.member_families == ("openai",) and jury.member_count == 2
    record = jury.to_verdict_dict()["second_opinion"]
    assert record["kind"] == "same_family_openai_call"
    # The plugin needs the sealed packet to accept the pair.
    with pytest.raises(ValueError, match="SECOND_OPINION_BLIND_PACKET_REQUIRED"):
        _jury(bundle, members, sealed_bundle=None)


@needs_142
def test_the_same_sol_verdict_submitted_twice_is_refused() -> None:
    bundle = _seal()
    first = _call(bundle, tag="sol-1", takeaway=FIRST_TAKEAWAY)
    with pytest.raises(ValueError, match="duplicate model family 'openai'"):
        _jury(bundle, [first, copy.deepcopy(first)])


@needs_142
def test_a_second_sol_call_that_saw_the_first_verdict_is_refused() -> None:
    bundle = _seal()
    first = _call(bundle, tag="sol-1", takeaway=FIRST_TAKEAWAY)
    leaked = _call(bundle, tag="sol-2", takeaway=SECOND_TAKEAWAY)
    leaked["runner_invocation_record"]["pass2_raw_stdout"] += FIRST_TAKEAWAY
    with pytest.raises(ValueError, match="duplicate model family 'openai'"):
        _jury(bundle, [first, leaked])


@needs_142
def test_a_sol_pair_on_openai_written_work_is_refused() -> None:
    bundle = _seal()
    members = [_call(bundle, tag="sol-1", takeaway=FIRST_TAKEAWAY), _call(bundle, tag="sol-2", takeaway=SECOND_TAKEAWAY)]
    with pytest.raises(ValueError, match="self-grading"):
        _jury(bundle, members, author_model_family="gpt-5.6-luna")  # ssot: exempt(HARDCODED_MODEL_LITERAL)


@needs_142
def test_three_sol_calls_are_not_three_opinions() -> None:
    bundle = _seal()
    members = [
        _call(bundle, tag="sol-1", takeaway=FIRST_TAKEAWAY),
        _call(bundle, tag="sol-2", takeaway=SECOND_TAKEAWAY),
        _call(bundle, tag="sol-3", takeaway="Release lead time fell to two days for fourteen product teams."),
    ]
    with pytest.raises(ValueError, match="at most two"):
        _jury(bundle, members)
