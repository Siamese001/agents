"""Two role-writer floors, pinned on the texts a live run produced.

1. Figure stacking: one bullet repeated a figure four times and stacked two zero outcomes, and
   repeated an outcome another bullet of the block already claimed. The writer is now told the
   limit and a deterministic gate enforces it on every bullet lane.
2. Narrative descriptors: two successive role-narrative drafts described the employer and its
   clients in words no evidence contained. The writer now sees the episode context its judges see,
   is told to take those descriptors only from evidence, and the rewrite turn quotes the judge.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.judges.v3_section_judge import evaluate_v3_judge_response_to_dict
from apps_rg.runtime.providers.provider_contract import ProviderResult
from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
from apps_rg.runtime.sections.role_episode.x2_gates import (
    run_insurtech_bullets_x2_gates,
    run_insurtech_narrative_x2_gates,
    run_slalom_bullets_x2_gates,
)

# --- Real bullet texts -------------------------------------------------------------------------
# Bullet 4 of the main-pass draft; its first judge failed crisp_active_bullet_voice and
# cross_bullet_outcome_diversity on it.
STACKED_BULLET = (
    "Engineered outcome-based agentic evaluation harnesses, fail-closed validation meshes, and "
    "OpenTelemetry lineage that enforced 100% deterministic gate conformance, 100% citation accuracy, "
    "100% abstention precision, and 100% provenance coverage, delivering audit-grade execution lineage "
    "assurance with zero silent signal loss and zero orphan-node drift across regulated enterprise AI "
    "deployments."
)
# The retry of the same bullet: the judge still flagged cross_bullet_outcome_diversity.
STACKED_BULLET_RETRY = (
    "Engineered outcome-based agentic evaluation harnesses, fail-closed validation meshes, and "
    "OpenTelemetry lineage that enforced 100% deterministic gate conformance, 100% citation accuracy, and "
    "100% abstention precision, delivering audit-grade execution lineage assurance with zero silent signal "
    "loss and zero orphan-node drift across regulated enterprise AI deployments."
)
# Bullet 3 of the same block, which already claims the abstention-precision outcome.
SIBLING_BULLET = (
    "Engineered a multi-stage strategic decision intelligence engine with independent cross-provider LLM "
    "judge panels and confidence-calibrated Bayesian human-in-the-loop (HITL) escalation, which cut "
    "executive review bottlenecks while delivering 99% policy-gate auditability and full abstention precision."
)
# Bullets of the same lane that both judges passed with no voice or diversity finding.
CLEAN_BULLETS = (
    "Architected a bi-temporal enterprise knowledge graph of 3,500+ governed entities with hybrid "
    "semantic-lexical GraphRAG retrieval and fail-closed write custody, which delivered 100% provenance "
    "coverage, 100% citation accuracy, and zero silent data corruption for high-stakes executive decision "
    "briefings.",
    "Established outcome-based evaluation harnesses, fail-closed validation meshes, and OpenTelemetry "
    "observability to deliver 100% deterministic gate conformance, citation accuracy, and audit-grade "
    "execution lineage assurance with zero silent signal loss and zero orphan-node drift across regulated "
    "enterprise AI deployments.",
    "Architected and led production agentic AI client delivery and A2A multi-agent orchestration across "
    "enterprise transformations, advancing a $3.5M modernization program, SCADA grid-restoration "
    "intelligence, and outage self-service targeting 20% call-center deflection, which moved fragmented AI "
    "pilots into governed production across 11 core workstreams.",
)

# --- Real narrative evidence and judge responses -------------------------------------------------
EPISODE_CONTEXT = (
    "2014-2017 InsurTech Co-Founder & VP of Engineering stealth-startup role episode for AWS modernization "
    "of regulated insurance workloads."
)


def _narrative_fact(fact_id: str, claim: str, theme: str, outcome: str) -> dict[str, Any]:
    return {
        "fact_id": fact_id,
        "role_episode_bundle_id": fact_id,
        "claim_text": claim,
        "domain": theme,
        # The shape the proof pool emits: the claim three times, then the context, then the outcome.
        "raw_chunk": f"{claim} {claim} {theme}. {claim} {EPISODE_CONTEXT} {outcome}",
    }


NARRATIVE_FACTS = [
    _narrative_fact(
        "reb_insurtech_aws_cloud_economics",
        "Built insurer AWS modernization business cases around workload economics, cost controls, and "
        "technical-debt retirement.",
        "AWS Cloud Economics and Cost Optimization",
        "Retired legacy technical debt and improved cloud unit economics through workload cost modeling, "
        "reserved-instance optimization, and transparent cost allocation.",
    ),
    _narrative_fact(
        "reb_insurtech_aws_shared_responsibility_operating_model",
        "Built safety operating-model framing around AWS shared responsibility and insurer-owned controls.",
        "AWS Shared-Responsibility Safety Operating Model",
        "Clarified AWS-versus-insurer control ownership matrices and safety operating artifacts, "
        "accelerating carrier security sign-off.",
    ),
]
NARRATIVE_ALLOWED = [f["fact_id"] for f in NARRATIVE_FACTS]
ROLE_HEADER = {
    "employer": "InsurTech Cloud Solutions",
    "title": "Co-Founder & VP of Engineering",
    "start_date": "2014-04",
    "end_date": "2017-03",
}


def _bundle(bundle_id: str, phrases: list[str]) -> dict[str, Any]:
    return {
        "role_episode_bundle_id": bundle_id,
        "bullet_intent": "Use only role_episode_bundle_id-bound evidence.",
        "claim_outcome": "Outcome text.",
        "operating_context": EPISODE_CONTEXT,
        "bound_skills": [
            {"skill_id": f"skill_{bundle_id}", "allowed_phrases": phrases, "activation_status": "ACTIVE_CONFIRMED"}
        ],
    }


def _narrative_runtime_payload() -> dict[str, Any]:
    return {
        "selected_fact_plan": {"facts": NARRATIVE_FACTS},
        "allowed_fact_ids": NARRATIVE_ALLOWED,
        "insurtech_header": ROLE_HEADER,
        "proof_pool_metadata": {
            "role_episode_bundle_consumption": True,
            "role_episode_bundles": [
                _bundle(NARRATIVE_ALLOWED[0], ["aws tco modeling for insurers"]),
                _bundle(NARRATIVE_ALLOWED[1], ["cloud control ownership mapping"]),
                # A bundle of the same role that this narrative was NOT allocated. Its ranking
                # phrase is where the first invented descriptor came from.
                _bundle("reb_insurtech_founder_led_market_creation", ["insurance technology", "middle-market insurers"]),
            ],
        },
    }


def _judge_response(span: str, tags: list[str]) -> dict[str, Any]:
    yes = {"evidence_span": "", "verdict": "YES"}
    return {
        "checks": {
            "episode_boundary_isolation": yes,
            "narrative_episode_grounding": {"evidence_span": span, "verdict": "NO"},
            "natural_narrative_flow": yes,
            "remit_and_mandate_framing": yes,
        },
        "cold_read_takeaway": "The narrative establishes startup remit but introduces wording the allowed facts do not support.",
        "failure_tags": tags,
    }


FIRST_DRAFT_SPAN = "engineered cloud systems for middle-market insurers"
FIRST_DRAFT_SPAN_SECOND_JUDGE = "Steered a startup that engineered cloud systems for middle-market insurers"
SECOND_DRAFT_SPAN = "Co-founded a cloud consultancy for insurance clients"


def _judge_row(provider_key: str, span: str, tags: list[str]) -> dict[str, Any]:
    row = evaluate_v3_judge_response_to_dict(_judge_response(span, tags), section_id="insurtech_narrative")
    return {**row, "provider_key": provider_key, "advisory_only": False}


def _bullet_l2(texts: list[str], prefix: str) -> tuple[dict[str, Any], list[str]]:
    bullets = [
        {"bullet_id": f"{prefix}{i:03d}", "bullet_text": t, "source_fact_ids": [f"{prefix}{i:03d}"]}
        for i, t in enumerate(texts, start=1)
    ]
    facts = [{"fact_id": b["bullet_id"], "claim_text": b["bullet_text"]} for b in bullets]
    allowed = [b["bullet_id"] for b in bullets]
    l2 = {
        "bullets": bullets,
        "claim_ledger": [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets],
        "selected_fact_plan": {"facts": facts},
        "role_episode_bundle_consumed": True,
        "display_text_authority": "model_selected_graph_bound_surface",
    }
    return l2, allowed


# ================================================================================================
# Defect 1: figure stacking
# ================================================================================================


def test_stacked_bullet_fails_the_per_bullet_figure_gate_and_clean_bullets_pass() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        BULLET_MAX_ABSOLUTE_OUTCOMES,
        BULLET_MAX_SAME_FIGURE_REPEATS,
    )
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import bullet_figure_stack, check_bullet_figure_stacking

    stack = bullet_figure_stack(STACKED_BULLET)
    assert stack["repeated_figures"] == {"100%": 4}
    assert stack["absolute_outcome_count"] == 6
    result = check_bullet_figure_stacking("bul_slalom_004", STACKED_BULLET)
    assert result.passed is False
    assert "'100%' written 4 times" in str(result.failure_reason)
    assert "6 absolute outcomes" in str(result.failure_reason)

    retry = check_bullet_figure_stacking("bul_slalom_004", STACKED_BULLET_RETRY)
    assert retry.passed is False, "three repeats of one figure plus two zero outcomes still stacks"

    for text in (*CLEAN_BULLETS, SIBLING_BULLET):
        clean = bullet_figure_stack(text)
        assert not clean["repeated_figures"]
        assert clean["absolute_outcome_count"] <= BULLET_MAX_ABSOLUTE_OUTCOMES
        assert check_bullet_figure_stacking("b", text).passed is True
    assert (BULLET_MAX_SAME_FIGURE_REPEATS, BULLET_MAX_ABSOLUTE_OUTCOMES) == (2, 3)


def test_block_gate_catches_an_outcome_two_bullets_claim_in_different_words() -> None:
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
        find_block_repeated_quantified_outcomes,
        quantified_outcome_keys,
    )

    assert "abstention precision" in quantified_outcome_keys(SIBLING_BULLET)
    assert "abstention precision" in quantified_outcome_keys(STACKED_BULLET)
    repeated = find_block_repeated_quantified_outcomes([CLEAN_BULLETS[2], SIBLING_BULLET, STACKED_BULLET])
    assert repeated == [{"outcome": "abstention precision", "bullet_ids": ["B2", "B3"]}]
    assert find_block_repeated_quantified_outcomes([CLEAN_BULLETS[0], CLEAN_BULLETS[2], SIBLING_BULLET]) == []


@pytest.mark.parametrize(
    ("runner", "section_id", "prefix"),
    [
        (run_slalom_bullets_x2_gates, "slalom_bullets", "bul_slalom_"),
        (run_insurtech_bullets_x2_gates, "insurtech_bullets", "bul_insurtech_"),
    ],
)
def test_role_episode_bullet_lanes_enforce_both_figure_gates(runner: Any, section_id: str, prefix: str) -> None:
    stack_gate = f"x2_{section_id}_bullet_figure_stacking_ceiling"
    repeat_gate = f"x2_{section_id}_block_repeated_quantified_outcome"

    l2_bad, allowed = _bullet_l2([CLEAN_BULLETS[0], CLEAN_BULLETS[2], SIBLING_BULLET, STACKED_BULLET], prefix)
    bad = {g["gate_id"]: g for g in runner(l2=l2_bad, allowed=allowed, runtime_generation_status="REAL_LLM")}
    assert bad[stack_gate]["pass"] is False
    assert f"{prefix}004" in str(bad[stack_gate]["failure_reason"])
    assert bad[repeat_gate]["pass"] is False
    assert "abstention precision" in str(bad[repeat_gate]["failure_reason"])

    l2_good, allowed = _bullet_l2([CLEAN_BULLETS[0], CLEAN_BULLETS[2], SIBLING_BULLET], prefix)
    good = {g["gate_id"]: g for g in runner(l2=l2_good, allowed=allowed, runtime_generation_status="REAL_LLM")}
    assert good[stack_gate]["pass"] is True
    assert good[repeat_gate]["pass"] is True


def test_unify_and_ibm_bullet_lanes_enforce_the_same_figure_gates() -> None:
    from apps_rg.runtime.validators.ibm_bullets_x2 import IBM_BULLET_IDS, run_ibm_bullets_x2_gates
    from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS, run_unify_bullets_x2_gates

    for runner, ids, section_id in (
        (run_unify_bullets_x2_gates, list(UNIFY_BULLET_IDS), "unify_bullets"),
        (run_ibm_bullets_x2_gates, list(IBM_BULLET_IDS), "ibm_bullets"),
    ):
        def _gates(texts_by_slot: dict[str, str]) -> dict[str, Any]:
            bullets = [
                {
                    "bullet_id": bid,
                    "bullet_text": texts_by_slot.get(bid, f"Delivered a governed platform outcome for {bid}."),
                    "source_fact_ids": [bid],
                }
                for bid in ids
            ]
            ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets]
            return {
                g.gate_id: g
                for g in runner(
                    bullets=bullets,
                    parsed_output={"bullets": bullets, "claim_ledger": ledger},
                    claim_ledger=ledger,
                    allowed_fact_ids=set(ids),
                    jd_text="",
                    runtime_generation_status="REAL_LLM",
                    x1d_judges=[],
                )
            }

        bad = _gates({ids[0]: SIBLING_BULLET, ids[1]: STACKED_BULLET})
        assert bad[f"x2_{section_id}_bullet_figure_stacking_ceiling"].pass_ is False
        assert bad[f"x2_{section_id}_block_repeated_quantified_outcome"].pass_ is False
        good = _gates({ids[0]: SIBLING_BULLET, ids[1]: CLEAN_BULLETS[0]})
        assert good[f"x2_{section_id}_bullet_figure_stacking_ceiling"].pass_ is True
        assert good[f"x2_{section_id}_block_repeated_quantified_outcome"].pass_ is True


def test_every_bullet_writer_is_told_the_figure_stacking_limit_the_gate_enforces() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import bullet_figure_stacking_prompt_rule
    from apps_rg.runtime.reasoning.bullet_pool_reselection import _bullet_line_limits
    from apps_rg.runtime.sections import ibm_bullets_pa, unify_bullets_pa

    rule = bullet_figure_stacking_prompt_rule()
    assert "at most 3 absolute outcomes" in rule
    assert "same figure more than 2 times" in rule
    assert "claimed by 1 bullet only" in rule

    for section_id in ("slalom_bullets", "insurtech_bullets"):
        facts = [{"fact_id": "f1", "claim_text": STACKED_BULLET}]
        prompt = _compiled_prompt(
            _ROLE_LANES[section_id],
            {
                "selected_fact_plan": {"facts": facts},
                "allowed_fact_ids": ["f1"],
                "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
            },
        )
        assert rule in prompt
    # The revision turn of the bullet pool restates the same limit.
    assert rule in _bullet_line_limits()
    # Unify and IBM bullet prompts build their quality block from the same rule.
    for module in (unify_bullets_pa, ibm_bullets_pa):
        assert "bullet_figure_stacking_prompt_rule()" in Path(module.__file__).read_text(encoding="utf-8")


def test_pool_selection_prefers_a_candidate_that_does_not_stack_figures() -> None:
    from apps_rg.runtime.judges.bullet_pool_claude_selector import _bullet_passes_line_discipline

    # An archived candidate the judges failed for voice; it meets every other line limit, so the
    # figure stack alone is what makes the pool prefer another path's candidate.
    stacked_within_line_limits = (
        "Engineered outcome-based agentic evaluation harnesses, fail-closed release-readiness validation "
        "meshes, and audit-grade OpenTelemetry lineage by enforcing 100% deterministic gate mesh conformance, "
        "100% citation accuracy, 100% abstention precision, and 100% provenance coverage across regulated "
        "production workflows."
    )
    clean_candidate = (
        "Built a bi-temporal enterprise knowledge graph of 3,500+ governed entities with hybrid GraphRAG "
        "retrieval and a fail-closed write-custody gateway that delivered 100% provenance coverage, 100% "
        "citation accuracy, and zero silent data corruption for high-stakes executive decision briefings."
    )
    assert _bullet_passes_line_discipline({"bullet_id": "bul_slalom_004", "bullet_text": stacked_within_line_limits}) is False
    assert _bullet_passes_line_discipline({"bullet_id": "bul_slalom_004", "bullet_text": clean_candidate}) is True


# ================================================================================================
# Defect 2: narrative employer and client descriptors
# ================================================================================================


def test_narrative_prompt_shows_the_episode_context_and_only_the_allocated_bundles() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import narrative_descriptor_grounding_prompt_rule

    prompt = _compiled_prompt(_ROLE_LANES["insurtech_narrative"], _narrative_runtime_payload())

    # The writer sees what kind of organization the employer was, in the evidence's own words.
    assert "ROLE_EPISODE_CONTEXT" in prompt
    assert f"- {EPISODE_CONTEXT}" in prompt
    # The fact's full chunk reaches the writer once (no length cap, no verbatim repeat of the claim),
    # grouped under its fact id in the judge-visible evidence block.
    evidence = prompt.split("JUDGE_VISIBLE_EVIDENCE", 1)[1]
    assert f"[{NARRATIVE_ALLOWED[0]}]" in evidence
    assert evidence.count("Built insurer AWS modernization business cases") == 1
    assert "stealth-startup role episode" in evidence
    # A bundle the narrative was not allocated is not shown, so its ranking phrases cannot leak.
    assert "reb_insurtech_founder_led_market_creation" not in prompt
    assert "middle-market" not in prompt
    # The writer is told where descriptors may come from, and skill phrases are excluded.
    assert narrative_descriptor_grounding_prompt_rule() in prompt
    assert "an allowed GRAPH_SKILL_EVIDENCE bundle states" not in prompt
    assert "ROLE_HEADER, ROLE_EPISODE_CONTEXT, or an allowed fact states" in prompt


def test_bullet_prompt_keeps_every_bundle_and_gets_no_narrative_context_block() -> None:
    payload = _narrative_runtime_payload()
    prompt = _compiled_prompt(_ROLE_LANES["insurtech_bullets"], payload)
    assert "reb_insurtech_founder_led_market_creation" in prompt
    assert "ROLE_EPISODE_CONTEXT (" not in prompt


def test_narrative_gate_fails_a_segment_qualifier_the_evidence_never_states() -> None:
    def _gates(sentence: str) -> dict[str, Any]:
        l2 = {
            "narrative_sentence": sentence,
            "claim_ledger": [{"claim_text": sentence, "source_fact_ids": NARRATIVE_ALLOWED}],
            "selected_fact_plan": {"facts": NARRATIVE_FACTS},
            "insurtech_header": ROLE_HEADER,
            "display_text_authority": "model_selected_graph_bound_surface",
        }
        rows = run_insurtech_narrative_x2_gates(l2=l2, allowed=NARRATIVE_ALLOWED, runtime_generation_status="REAL_LLM")
        return {g["gate_id"]: g for g in rows}

    gate_id = "x2_insurtech_narrative_segment_qualifier_grounded"
    invented = _gates(
        "Steered a startup that engineered cloud systems for middle-market insurers, building the AWS "
        "modernization business cases and control-ownership framing that carriers needed to adopt cloud."
    )
    assert invented[gate_id]["pass"] is False
    assert invented[gate_id]["observed_value"] == ["middle-market"]

    # The draft both judges passed on the retry.
    grounded = _gates(
        "Co-founded an insurtech venture that gave insurers an economic case for AWS modernization built on "
        "workload costs and technical-debt retirement, plus a clear split of control ownership between AWS "
        "and the carrier."
    )
    assert grounded[gate_id]["pass"] is True


def test_rewrite_block_quotes_every_judge_span_and_names_the_words_evidence_lacks() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        judge_quoted_failure_spans,
        judge_quoted_span_rewrite_block,
    )

    evidence = " ".join([ROLE_HEADER["employer"], ROLE_HEADER["title"], *[f["raw_chunk"] for f in NARRATIVE_FACTS]])
    first_pass = [
        _judge_row("slot1_judge", FIRST_DRAFT_SPAN, ["HALLUCINATED_FACT", "UNSUPPORTED_EXTRAPOLATION"]),
        _judge_row("openai_chatgpt", FIRST_DRAFT_SPAN_SECOND_JUDGE, ["UNSUPPORTED_EXTRAPOLATION"]),
    ]
    spans = judge_quoted_failure_spans(first_pass)
    assert [s["span"] for s in spans] == [FIRST_DRAFT_SPAN, FIRST_DRAFT_SPAN_SECOND_JUDGE]
    assert all(s["unsupported"] and s["check_id"] == "narrative_episode_grounding" for s in spans)

    block = judge_quoted_span_rewrite_block(first_pass, evidence_text=evidence)
    assert f'"{FIRST_DRAFT_SPAN}"' in block
    assert f'"{FIRST_DRAFT_SPAN_SECOND_JUDGE}"' in block
    assert "words in this span that your evidence does not contain: systems, middle, market" in block
    assert "do not replace them with a different descriptor" in block

    second = judge_quoted_span_rewrite_block(
        [_judge_row("slot1_judge", SECOND_DRAFT_SPAN, ["UNSUPPORTED_EXTRAPOLATION"])], evidence_text=evidence
    )
    assert f'"{SECOND_DRAFT_SPAN}"' in second
    assert "does not contain: consultancy, clients" in second

    assert judge_quoted_span_rewrite_block([{"pass": True, "findings": ["x [Y]: z"]}]) == ""


def _run_insurtech_intro_stage(lg: Any, tmp_path: Path) -> dict[str, Any]:
    """The generation stage of one job intro; the caller has replaced its writer, checks and judges."""
    payload = {**_narrative_runtime_payload(), "run_id": "run-narr-1", "jd_text": "JD", "briefing": "Brief"}
    pool = SimpleNamespace(
        bullet_rows=NARRATIVE_FACTS, allowed_fact_ids=NARRATIVE_ALLOWED, selected_fact_plan=payload["selected_fact_plan"],
        proof_pool_metadata=payload["proof_pool_metadata"], proof_pool_digest="dig", proof_pool_ref="ref",
        proof_source="augmented_skills_graph", broad_skills_ledger_ref="", broad_skills_ledger_digest="",
        broad_skills_ledger_present=False, srfs_ref="", srfs_present=False, base_resume_override_used=False,
        base_resume_fallback_used=False, targeting_inputs_used={}, section="insurtech_narrative",
    )
    base = {"candidate_name": "Candidate", "facts": {"employment": [{**ROLE_HEADER, "bullets": []}]}}
    return lg.run_role_episode_generation_stage(
        SimpleNamespace(
            provider="external_claude", temperature=0.4, target_title="Chief AI Officer", target_company="Target",
            jd_text="JD", briefing="Brief", mock_judges=False,
        ),
        {
            "sid": "insurtech_narrative",
            "cfg": _ROLE_LANES["insurtech_narrative"],
            "max_output_tokens": 1200,
            "run_id": "run-narr-1",
            "artifact_dir": tmp_path,
            "runtime_payload": payload,
            "pool": pool,
            "base": base,
            "selected_fact_plan": payload["selected_fact_plan"],
            "allowed_fact_ids": NARRATIVE_ALLOWED,
            "facts": NARRATIVE_FACTS,
            "companion_text": "",
            "prompt_text": "Write the narrative",
            "prompt_hash": "ph" * 10,
            "compiled_obj": SimpleNamespace(system_preamble="sys"),
            "generation_model": "writer-model",
        },
        provider_gateway_fn=lambda *_a, **_k: None,
    )


def test_role_episode_narrative_rewrite_turn_carries_the_judges_quoted_span(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """End to end through the role-episode stage: the judge fails grounding, and the message the
    writer receives for the rewrite quotes the span and says not to swap in another descriptor."""
    from apps_rg.runtime.sections import lane_perf_sync_helpers
    from apps_rg.runtime.sections import role_episode_lane as rel_mod
    from apps_rg.runtime.sections.role_episode import lane_generation as lg

    first_draft = (
        "Steered a startup that engineered cloud systems for middle-market insurers, building AWS "
        "modernization business cases around workload economics and insurer-owned controls."
    )
    rewrite = (
        "Co-founded a stealth startup for AWS modernization of regulated insurance workloads, building the "
        "business cases on workload economics and the shared-responsibility framing for insurer-owned controls."
    )

    def _result(sentence: str) -> ProviderResult:
        import json

        return ProviderResult(
            provider_requested="external_claude",
            provider_attempted=True,
            provider_available=True,
            exact_provider_error=None,
            runtime_generation_status="REAL_LLM",
            model="writer-model",
            raw_model_output=json.dumps(
                {
                    "narrative_sentence": sentence,
                    "claim_ledger": [{"claim_text": sentence, "source_fact_ids": NARRATIVE_ALLOWED}],
                    "source_fact_ids": NARRATIVE_ALLOWED,
                }
            ),
            provider_response={},
        )

    sent: list[list[dict[str, str]]] = []

    def _rewrite_provider(_provider: str, payload: dict[str, Any], **_k: Any) -> ProviderResult:
        sent.append(list(payload["messages"]))
        return _result(rewrite)

    failing = [
        _judge_row("slot1_judge", FIRST_DRAFT_SPAN, ["HALLUCINATED_FACT", "UNSUPPORTED_EXTRAPOLATION"]),
        _judge_row("openai_chatgpt", FIRST_DRAFT_SPAN_SECOND_JUDGE, ["UNSUPPORTED_EXTRAPOLATION"]),
    ]
    passing = [{"provider_key": "slot1_judge", "pass": True, "score": 1.0, "advisory_only": False, "findings": []}]

    def _judges(**kwargs: Any) -> list[dict[str, Any]]:
        return failing if "middle-market" in str(kwargs["l2"].get("narrative_sentence")) else passing

    monkeypatch.setattr(lane_perf_sync_helpers, "invoke_role_episode_gateway_with_usage_scope", lambda **_k: _result(first_draft))
    monkeypatch.setattr("apps_rg.runtime.providers.section_provider_call.call_section_model_provider", _rewrite_provider)
    for mod in (lg, rel_mod):
        monkeypatch.setattr(mod, "rel_posix", lambda *_a, **_k: "artifacts/test/insurtech")
        monkeypatch.setattr(mod, "apply_proof_pool_to_usage_ledger", lambda doc, _p: doc)
        monkeypatch.setattr(mod, "run_role_episode_x2_gates", lambda **_k: [{"gate_id": "g1", "pass": True}])
        monkeypatch.setattr(mod, "_judge_rows", _judges)

    res = _run_insurtech_intro_stage(lg, tmp_path)

    assert len(sent) == 1, "one rewrite turn, accepted once the judges pass"
    revision = sent[0][-1]["content"]
    assert revision.startswith("IN_LANE_REVISION (attempt 1)")
    assert "JUDGE_QUOTED_SPANS" in revision
    assert f'"{FIRST_DRAFT_SPAN}"' in revision
    assert f'"{FIRST_DRAFT_SPAN_SECOND_JUDGE}"' in revision
    assert "words in this span that your evidence does not contain: systems, middle, market" in revision
    assert "do not replace them with a different descriptor" in revision
    assert res["l2"]["narrative_sentence"] == rewrite


def test_role_episode_turn_after_a_refused_rewrite_names_that_refusal_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The next turn shows the sentence a code check refused with that check's reason, not the reviewers' older findings."""
    import json

    from apps_rg.runtime.sections import lane_perf_sync_helpers
    from apps_rg.runtime.sections import role_episode_lane as rel_mod
    from apps_rg.runtime.sections.role_episode import lane_generation as lg

    opening = "Co-founded a stealth startup for AWS modernization of regulated insurance workloads, building the business cases on workload economics"
    drafts = [f"{opening}{end}." for end in (" and insurer-owned controls", " and the shared-responsibility framing for insurer-owned controls", "")]
    reason = "names no technology a reader would know"

    def _result(sentence: str) -> ProviderResult:
        row = {"claim_text": sentence, "source_fact_ids": NARRATIVE_ALLOWED}
        return ProviderResult(
            provider_requested="external_claude", provider_attempted=True, provider_available=True, exact_provider_error=None,
            runtime_generation_status="REAL_LLM", model="writer-model", provider_response={},
            raw_model_output=json.dumps({"narrative_sentence": sentence, "claim_ledger": [row], "source_fact_ids": NARRATIVE_ALLOWED}),
        )  # fmt: skip

    sent: list[list[dict[str, str]]] = []
    queue = drafts[1:]

    def _provider(_name: str, payload: dict[str, Any], **_k: Any) -> ProviderResult:
        sent.append(list(payload["messages"]))
        return _result(queue.pop(0))

    def _gates(**kwargs: Any) -> list[dict[str, Any]]:
        refused = kwargs["l2"].get("narrative_sentence") == drafts[1]
        return [{"gate_id": "g1", "pass": not refused, "failure_reason": reason if refused else None}]

    passing = [{"provider_key": "slot1_judge", "pass": True, "score": 1.0, "advisory_only": False, "findings": []}]
    failing = [{**passing[0], "pass": False, "score": 0.4, "findings": ["an older finding"]}]
    monkeypatch.setattr(lane_perf_sync_helpers, "invoke_role_episode_gateway_with_usage_scope", lambda **_k: _result(drafts[0]))
    monkeypatch.setattr("apps_rg.runtime.providers.section_provider_call.call_section_model_provider", _provider)
    for mod in (lg, rel_mod):
        monkeypatch.setattr(mod, "rel_posix", lambda *_a, **_k: "artifacts/test/insurtech")
        monkeypatch.setattr(mod, "apply_proof_pool_to_usage_ledger", lambda doc, _p: doc)
        monkeypatch.setattr(mod, "run_role_episode_x2_gates", _gates)
        monkeypatch.setattr(mod, "_judge_rows", lambda **k: failing if k["l2"].get("narrative_sentence") == drafts[0] else passing)

    res = _run_insurtech_intro_stage(lg, tmp_path)

    assert len(sent) == 2 and "an older finding" in sent[0][-1]["content"]
    shown, note = sent[1][-2]["content"], sent[1][-1]["content"]
    assert drafts[1] in shown and drafts[0] not in shown
    assert reason in note and "an older finding" not in note
    assert res["l2"]["narrative_sentence"] == drafts[2]


def test_unify_and_ibm_narrative_rewrites_lead_with_the_quoted_span() -> None:
    from apps_rg.runtime.sections.role_narrative_v2.blind_judge_and_loop import _format_judge_findings

    rows = [_judge_row("slot1_judge", SECOND_DRAFT_SPAN, ["UNSUPPORTED_EXTRAPOLATION"])]
    findings, _suggestions = _format_judge_findings(rows)
    assert findings[0] == (
        "JUDGE_QUOTED_SPAN narrative_episode_grounding [HALLUCINATED_FACT] (verbatim from the draft): "
        f'"{SECOND_DRAFT_SPAN}"'
    )
    assert findings[1].startswith("GROUNDING REPAIR:")
    # The span is quoted once, not repeated further down inside the six-finding cap.
    assert sum(SECOND_DRAFT_SPAN in f for f in findings) == 1
