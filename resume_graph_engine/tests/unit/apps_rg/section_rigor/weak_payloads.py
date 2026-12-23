"""Deliberately weak section payloads — each must trip a named X2 gate."""

from __future__ import annotations

import json
from typing import Any

from tests.unit.apps_rg.section_rigor.lane_registry import WeakFailCase


def _gate_pass(results: list, gate_id: str) -> bool:
    for g in results:
        gid = getattr(g, "gate_id", None) or (g.get("gate_id") if isinstance(g, dict) else None)
        if gid == gate_id:
            return bool(getattr(g, "pass_", g.get("pass") if isinstance(g, dict) else False))
    raise AssertionError(f"missing gate {gate_id}")


def _fake_judges() -> list[dict[str, Any]]:
    return [
        {"provider_key": "slot1_judge", "evaluator_mode": "MOCKED", "provider_blocked": False, "pass": True},
        {"provider_key": "openai_chatgpt", "evaluator_mode": "MOCKED", "provider_blocked": False, "pass": True},
        {"provider_key": "anthropic_claude", "evaluator_mode": "MOCKED", "provider_blocked": False, "pass": True},
    ]


def _competencies_weak_generic_keywords():
    from apps_rg.runtime.validators.competencies_x2 import run_competencies_x2_gates

    term = lambda t: {"text": t, "source_fact_id": "bul_unify_001", "source_fact_ids": ["bul_unify_001"]}
    weak = [
        {
            "category_label": f"Cat {i}",
            "terms": [term("team scaling"), term("pipeline analytics"), term("synergy modeling")],
            "source_fact_ids": ["bul_unify_001"],
        }
        for i in range(6)
    ]
    parsed = {
        "competencies": weak,
        "selected_fact_plan": {"selected_fact_ids": ["bul_unify_001"]},
        "claim_ledger": [
            {
                "claim_id": "c1",
                "claim_text": "Built agentic AI platforms with runtime governance.",
                "source_fact_ids": ["bul_unify_001"],
            }
        ],
        "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False},
    }
    return run_competencies_x2_gates(
        competencies=weak,
        parsed_output=parsed,
        claim_ledger=parsed["claim_ledger"],
        jd_text="",
        bullet_texts_lower=[],
        resume_support_blob="agentic platform orchestration governance",
        allowed_fact_ids={"bul_unify_001", "bul_unify_002"},
        runtime_generation_status="REAL_LLM",
    )


def _competencies_weak_fragments():
    from apps_rg.runtime.validators.competencies_x2 import run_competencies_x2_gates

    term = lambda t: {"text": t, "source_fact_id": "bul_unify_001", "source_fact_ids": ["bul_unify_001"]}
    weak = [
        {
            "category_label": "Technology Strategy & Innovation",
            "terms": [term("designed"), term("platform leads"), term("including senior engineers")],
            "source_fact_ids": ["bul_unify_001"],
        },
        {
            "category_label": "AI Platform Leadership",
            "terms": [term("led"), term("built"), term("managed")],
            "source_fact_ids": ["bul_unify_002"],
        },
    ]
    for i in range(5):
        weak.append(
            {
                "category_label": f"Engineering Area {i}",
                "terms": [
                    term("agentic platform orchestration"),
                    term("policy-gated routing"),
                    term("runtime governance"),
                ],
                "source_fact_ids": ["bul_unify_001"],
            }
        )
    parsed = {
        "competencies": weak,
        "selected_fact_plan": {"selected_fact_ids": ["bul_unify_001"]},
        "claim_ledger": [
            {
                "claim_id": "c1",
                "claim_text": "Built agentic AI platforms with runtime governance.",
                "source_fact_ids": ["bul_unify_001"],
            }
        ],
        "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False},
    }
    return run_competencies_x2_gates(
        competencies=weak,
        parsed_output=parsed,
        claim_ledger=parsed["claim_ledger"],
        jd_text="",
        bullet_texts_lower=[],
        resume_support_blob="agentic platform orchestration governance engineering",
        allowed_fact_ids={"bul_unify_001", "bul_unify_002"},
        runtime_generation_status="REAL_LLM",
    )


def _competencies_weak_unapproved_labels():
    from apps_rg.runtime.validators.competencies_x2 import run_competencies_x2_gates

    term = lambda t: {"text": t, "source_fact_id": "bul_unify_001", "source_fact_ids": ["bul_unify_001"]}
    weak = []
    for i, label in enumerate(
        (
            "Random Cat",
            "Misc Skills",
            "Foo Bar",
            "Data Platforms",
            "Sales Accounts",
            "Engineering Cluster",
        )
    ):
        weak.append(
            {
                "category_label": label,
                "terms": [
                    term("agentic platform orchestration"),
                    term("policy-gated routing"),
                    term("runtime governance"),
                ],
                "source_fact_ids": ["bul_unify_001"],
            }
        )
    parsed = {
        "competencies": weak,
        "selected_fact_plan": {"selected_fact_ids": ["bul_unify_001"]},
        "claim_ledger": [
            {
                "claim_id": "c1",
                "claim_text": "Built agentic AI platforms with runtime governance.",
                "source_fact_ids": ["bul_unify_001"],
            }
        ],
        "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False},
    }
    return run_competencies_x2_gates(
        competencies=weak,
        parsed_output=parsed,
        claim_ledger=parsed["claim_ledger"],
        jd_text="",
        bullet_texts_lower=[],
        resume_support_blob="agentic platform orchestration governance",
        allowed_fact_ids={"bul_unify_001", "bul_unify_002"},
        runtime_generation_status="REAL_LLM",
    )


def _competencies_weak_two_items():
    from apps_rg.runtime.validators.competencies_x2 import run_competencies_x2_gates

    term = lambda t: {"text": t, "source_fact_id": "bul_unify_001", "source_fact_ids": ["bul_unify_001"]}
    weak = [
        {
            "category_label": f"Cat {i}",
            "terms": [term("team scaling"), term("margin expansion")],
            "source_fact_ids": ["bul_unify_001"],
        }
        for i in range(6)
    ]
    parsed = {
        "competencies": weak,
        "selected_fact_plan": {"selected_fact_ids": ["bul_unify_001"]},
        "claim_ledger": [
            {
                "claim_id": "c1",
                "claim_text": "Built agentic AI platforms with runtime governance.",
                "source_fact_ids": ["bul_unify_001"],
            }
        ],
        "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False},
    }
    return run_competencies_x2_gates(
        competencies=weak,
        parsed_output=parsed,
        claim_ledger=parsed["claim_ledger"],
        jd_text="",
        bullet_texts_lower=[],
        resume_support_blob="agentic platform orchestration governance",
        allowed_fact_ids={"bul_unify_001", "bul_unify_002"},
        runtime_generation_status="REAL_LLM",
    )


def _headline_weak_pipe_segments():
    from apps_rg.runtime.validators.headline_x2 import run_headline_x2_gates

    hl = "SVP Engineering | Agentic AI Platforms | Distributed AI Infrastructure"
    parsed = {
        "headline_line": hl,
        "selected_fact_plan": {"section_id": "headline", "required_fact_ids": ["bul_unify_001"]},
        "claim_ledger": [{"claim_text": hl, "source_fact_ids": ["bul_unify_001"]}],
        "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False},
    }
    return run_headline_x2_gates(
        headline_line=hl,
        parsed_output=parsed,
        claim_ledger=parsed["claim_ledger"],
        jd_text="enterprise platform",
        target_company="",
        target_title="SVP Engineering",
        resume_support_blob=json.dumps({"employment": [], "header": {"name": "A B"}}),
        employer_names_lower=["contoso"],
        allowed_fact_ids={"bul_unify_001"},
        runtime_generation_status="MOCKED",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output=json.dumps(parsed),
        x1d_judges=_fake_judges(),
    )


def _headline_weak_segment_decomposition():
    from apps_rg.runtime.validators.headline_x2 import run_headline_x2_gates

    hl = "SVP Engineering | Governed Agentic Platforms | Runtime Infrastructure | Regulated Delivery"
    parsed = {
        "headline_line": hl,
        "selected_fact_plan": {"section_id": "headline", "required_fact_ids": ["bul_unify_001"]},
        "claim_ledger": [{"claim_text": hl, "source_fact_ids": ["bul_unify_001"]}],
        "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False},
    }
    return run_headline_x2_gates(
        headline_line=hl,
        parsed_output=parsed,
        claim_ledger=parsed["claim_ledger"],
        jd_text="enterprise platform",
        target_company="",
        target_title="SVP Engineering",
        resume_support_blob=json.dumps({"employment": [], "header": {"name": "A B"}}),
        employer_names_lower=["contoso"],
        allowed_fact_ids={"bul_unify_001"},
        runtime_generation_status="MOCKED",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output=json.dumps(parsed),
        x1d_judges=_fake_judges(),
    )


def _headline_weak_silent_row_drop():
    from apps_rg.runtime.validators.headline_x2 import run_headline_x2_gates

    hl = "SVP Engineering | Governed Agentic Platforms | Runtime Infrastructure | Regulated Delivery"
    parsed = {
        "headline_line": hl,
        "_headline_ledger_rows_dropped": 1,
        "selected_fact_plan": {"section_id": "headline", "required_fact_ids": []},
        "claim_ledger": [],
        "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False, "briefing_used_as_proof": False},
    }
    return run_headline_x2_gates(
        headline_line=hl,
        parsed_output=parsed,
        claim_ledger=[],
        jd_text="",
        target_company="",
        target_title="SVP Engineering",
        resume_support_blob="{}",
        employer_names_lower=[],
        allowed_fact_ids=set(),
        runtime_generation_status="MOCKED",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output=json.dumps(parsed),
        x1d_judges=_fake_judges(),
    )


def _unify_bullets_weak_count():
    from apps_rg.runtime.validators.unify_bullets_x2 import run_unify_bullets_x2_gates

    bullets = [{"bullet_id": f"bul_unify_00{i}", "text": f"Bullet {i}."} for i in range(1, 4)]
    parsed = {
        "bullets": bullets,
        "claim_ledger": [],
        "jd_alignment": {"targeting_only": True, "jd_used_as_proof": False},
    }
    return run_unify_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=[],
        jd_text="",
        allowed_fact_ids=set(),
        runtime_generation_status="MOCKED",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output="{}",
        x1d_judges=_fake_judges(),
    )


def _exec_summary_jd_alignment() -> dict:
    return {
        "targeting_only": True,
        "jd_used_as_proof": False,
        "briefing_used_as_proof": False,
        "companion_context_used_as_proof": False,
    }


_EXEC_SUMMARY_TWO_SENTENCES = "Engineering executive leads platform delivery. Outcomes stay grounded in facts."
_EXEC_SUMMARY_REPEATED_OPENERS = (
    "Leads governed AI platform delivery for regulated enterprises. "
    "Leads engineering teams that ship audited agent workflows. "
    "Leads commercial adoption of reusable platform services. "
    "Leads operating discipline from intake to production release."
)
_EXEC_SUMMARY_WEAK_JD = "The leader will own the enterprise data platform roadmap and vendor strategy."
_EXEC_SUMMARY_JD_COPY = (
    "Technology executive ready to own the enterprise data platform roadmap and vendor strategy. "
    "Built governed agent platforms. Scaled engineering teams. Directed production release discipline."
)


def _executive_summary_weak(text: str, *, empty_claim_text: bool = False):
    from apps_rg.runtime.sections.executive_summary_v2 import evaluate_executive_summary_v2_x2
    from apps_rg.runtime.sections.executive_summary_v2.x2_invariants import split_sentences

    return evaluate_executive_summary_v2_x2(
        resume_display_text=text,
        claim_ledger=[
            {"claim_text": "" if empty_claim_text else sentence, "source_fact_ids": ["bul_unify_001"]}
            for sentence in split_sentences(text)
        ],
        parsed_output={"resume_display_text": text, "jd_alignment": _exec_summary_jd_alignment()},
        allowed_fact_ids={"bul_unify_001"},
        verified_numbers=frozenset(),
        verified_corpus_lower="governed agent platforms",
        target_company="Synthetic Enterprise Corp.",
        jd_text=_EXEC_SUMMARY_WEAK_JD,
    )


def _unify_narrative_weak_empty_sentence():
    from apps_rg.runtime.validators.unify_narrative_x2 import run_unify_narrative_x2_gates

    parsed = {"narrative_sentence": "", "claim_ledger": [], "jd_alignment": {"targeting_only": True}}
    return run_unify_narrative_x2_gates(
        narrative_sentence="",
        parsed_output=parsed,
        claim_ledger=[],
        jd_text="",
        runtime_generation_status="MOCKED",
        companion_bullet_texts="",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output="{}",
        x1d_judges=_fake_judges(),
        allowed_fact_ids=set(),
    )


def _unify_narrative_weak_word_budget():
    from apps_rg.runtime.validators.unify_narrative_x2 import run_unify_narrative_x2_gates

    narrative = " ".join(["platform"] * 60)
    ledger = [{"claim_text": narrative, "source_fact_ids": ["bul_unify_001"]}]
    parsed = {"narrative_sentence": narrative, "claim_ledger": ledger, "jd_alignment": {"targeting_only": True}}
    return run_unify_narrative_x2_gates(
        narrative_sentence=narrative,
        parsed_output=parsed,
        claim_ledger=ledger,
        jd_text="",
        runtime_generation_status="MOCKED",
        companion_bullet_texts="",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output="{}",
        x1d_judges=_fake_judges(),
        allowed_fact_ids={"bul_unify_001"},
    )


def _ibm_bullets_weak_count():
    from apps_rg.runtime.validators.ibm_bullets_x2 import run_ibm_bullets_x2_gates

    bullets = [{"bullet_id": "bul_ibm_001", "text": "Only one."}]
    parsed = {"bullets": bullets, "claim_ledger": [], "jd_alignment": {"targeting_only": True}}
    return run_ibm_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=[],
        jd_text="",
        allowed_fact_ids=set(),
        runtime_generation_status="MOCKED",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output="{}",
        x1d_judges=_fake_judges(),
    )


def _ibm_narrative_weak_empty_sentence():
    from apps_rg.runtime.validators.ibm_narrative_x2 import run_ibm_narrative_x2_gates

    parsed = {"narrative_sentence": "", "claim_ledger": [], "jd_alignment": {"targeting_only": True}}
    return run_ibm_narrative_x2_gates(
        narrative_sentence="",
        parsed_output=parsed,
        claim_ledger=[],
        jd_text="",
        runtime_generation_status="MOCKED",
        companion_bullet_texts="",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output="{}",
        x1d_judges=_fake_judges(),
        allowed_fact_ids=[],
    )


def _ibm_narrative_weak_meta_disclaimer():
    from apps_rg.runtime.validators.ibm_narrative_x2 import run_ibm_narrative_x2_gates

    narrative = (
        "At IBM, led cloud foundations without claiming IBM delivered modern agentic platform products."
    )
    ledger = [{"claim_text": narrative, "source_fact_ids": ["bul_ibm_001"]}]
    return run_ibm_narrative_x2_gates(
        narrative_sentence=narrative,
        parsed_output={"narrative_sentence": narrative, "claim_ledger": ledger},
        claim_ledger=ledger,
        jd_text="",
        runtime_generation_status="MOCKED",
        companion_bullet_texts="",
        companion_aware=False,
        provider_requested="mock",
        provider_attempted="mock",
        raw_output="{}",
        x1d_judges=_fake_judges(),
        allowed_fact_ids=["bul_ibm_001"],
    )


def _unify_bullets_weak_empty_claim_text():
    from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS, run_unify_bullets_x2_gates

    bullets, parsed = [], {"bullets": [], "claim_ledger": []}
    for bid in UNIFY_BULLET_IDS:
        text = f"Outcome for {bid}."
        bullets.append({"bullet_id": bid, "bullet_text": text, "source_fact_ids": [bid]})
    bullets[0]["bullet_text"] = "Valid text."
    ledger = [{"claim_text": "", "source_fact_ids": ["bul_unify_001"]}]
    for b in bullets[1:]:
        ledger.append({"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]})
    parsed = {"bullets": bullets, "claim_ledger": ledger}
    return run_unify_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(UNIFY_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output="{}",
        x1d_judges=_fake_judges(),
    )


def _unify_bullets_weak_protected_metrics():
    from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS, run_unify_bullets_x2_gates

    bullets = [{"bullet_id": bid, "bullet_text": f"Text {bid}.", "source_fact_ids": [bid]} for bid in UNIFY_BULLET_IDS]
    for b in bullets:
        if b["bullet_id"] == "bul_unify_006":
            b["bullet_text"] = "Scaled leadership without $22M or margin metrics."
    ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets]
    parsed = {"bullets": bullets, "claim_ledger": ledger}
    return run_unify_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(UNIFY_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=_fake_judges(),
    )


def _unify_bullets_weak_metric_anchor():
    from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS, run_unify_bullets_x2_gates

    bullets = []
    ledger = []
    for bid in UNIFY_BULLET_IDS:
        text = f"Governance outcome for {bid} without numeric anchors."
        if bid == "bul_unify_006":
            text = "Scaled global platform programs without revenue or margin figures."
        bullets.append({"bullet_id": bid, "bullet_text": text, "source_fact_ids": [bid]})
        ledger.append({"claim_text": text, "source_fact_ids": [bid]})
    parsed = {"bullets": bullets, "claim_ledger": ledger}
    return run_unify_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(UNIFY_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=_fake_judges(),
    )


def _unify_bullets_weak_text_claim_coverage():
    from apps_rg.runtime.validators.unify_bullets_x2 import (
        UNIFY_BULLET_IDS,
        build_unify_bullets_text_claim_coverage,
        run_unify_bullets_x2_gates,
    )

    bullets = [{"bullet_id": bid, "bullet_text": f"Delivery {bid}.", "source_fact_ids": [bid]} for bid in UNIFY_BULLET_IDS]
    ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets]
    cov = build_unify_bullets_text_claim_coverage(bullets, ledger, set(UNIFY_BULLET_IDS))
    row0 = dict(cov["sentences"][0])
    mc = [dict(row0["material_claims"][0])]
    mc[0]["claim_text"] = bullets[-1]["bullet_text"]
    row0["material_claims"] = mc
    cov["sentences"] = [row0, *cov["sentences"][1:]]
    parsed = {"bullets": bullets, "claim_ledger": ledger, "text_claim_coverage": cov}
    return run_unify_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(UNIFY_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=_fake_judges(),
    )


def _unify_narrative_weak_requires_finalized():
    from apps_rg.runtime.validators.unify_narrative_x2 import run_unify_narrative_x2_gates

    narrative = "Led enterprise platform delivery and commercialization across regulated programs."
    ledger = [{"claim_text": narrative, "source_fact_ids": ["bul_unify_001"]}]
    return run_unify_narrative_x2_gates(
        narrative_sentence=narrative,
        parsed_output={"narrative_sentence": narrative, "claim_ledger": ledger},
        claim_ledger=ledger,
        jd_text="",
        runtime_generation_status="REAL_LLM",
        companion_bullet_texts="",
        companion_bullets_status="NOT_FINALIZED",
        companion_bullets_reason="x3_not_ALLOW:X3_BLOCK",
        provider_requested="retired_provider_profile",
        provider_attempted="retired_provider_profile",
        raw_output="{}",
        x1d_judges=_fake_judges(),
        allowed_fact_ids={"bul_unify_001"},
    )


def _unify_narrative_weak_empty_claim():
    from apps_rg.runtime.validators.unify_narrative_x2 import run_unify_narrative_x2_gates

    narrative = "Led enterprise platform delivery and commercialization across regulated programs."
    ledger = [{"claim_text": "   ", "source_fact_ids": ["bul_unify_001"]}]
    return run_unify_narrative_x2_gates(
        narrative_sentence=narrative,
        parsed_output={"narrative_sentence": narrative, "claim_ledger": ledger},
        claim_ledger=ledger,
        jd_text="",
        runtime_generation_status="MOCKED",
        companion_bullet_texts="- bul_unify_001: text",
        companion_bullets_status="ACCEPTED_FINALIZED",
        x1d_judges=_fake_judges(),
        allowed_fact_ids={"bul_unify_001"},
    )


def _ibm_bullets_weak_empty_claim():
    from apps_rg.runtime.validators.ibm_bullets_x2 import IBM_BULLET_IDS, run_ibm_bullets_x2_gates

    bullets = [{"bullet_id": bid, "bullet_text": f"IBM {bid}.", "source_fact_ids": [bid]} for bid in IBM_BULLET_IDS]
    ledger = [{"claim_text": "", "source_fact_ids": ["bul_ibm_001"]}]
    parsed = {"bullets": bullets, "claim_ledger": ledger}
    return run_ibm_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(IBM_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=_fake_judges(),
    )


def _ibm_bullets_weak_metric_anchor():
    from apps_rg.runtime.validators.ibm_bullets_x2 import IBM_BULLET_IDS, run_ibm_bullets_x2_gates

    bullets = []
    ledger = []
    for bid in IBM_BULLET_IDS:
        text = f"Cloud foundations for {bid} without KPI restatement."
        if bid == "bul_ibm_005":
            text = "Led hyperscaler alliances without revenue or uptime metrics."
        bullets.append({"bullet_id": bid, "bullet_text": text, "source_fact_ids": [bid]})
        ledger.append({"claim_text": text, "source_fact_ids": [bid]})
    parsed = {"bullets": bullets, "claim_ledger": ledger}
    return run_ibm_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(IBM_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=_fake_judges(),
    )


def _ibm_bullets_weak_unify_runtime_terms():
    from apps_rg.runtime.validators.ibm_bullets_x2 import IBM_BULLET_IDS, run_ibm_bullets_x2_gates

    bullets = [{"bullet_id": bid, "bullet_text": f"IBM {bid}.", "source_fact_ids": [bid]} for bid in IBM_BULLET_IDS]
    bullets[0]["bullet_text"] = "Delivered agentic runtime with GraphRAG for IBM regulated clients."
    ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets]
    parsed = {"bullets": bullets, "claim_ledger": ledger}
    return run_ibm_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(IBM_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=_fake_judges(),
    )


def _ibm_narrative_weak_career_bridge():
    from apps_rg.runtime.validators.ibm_narrative_x2 import run_ibm_narrative_x2_gates

    narrative = (
        "At IBM, led cloud foundations, establishing discipline that supported later production AI "
        "platform leadership."
    )
    ledger = [{"claim_text": narrative, "source_fact_ids": ["bul_ibm_001"]}]
    return run_ibm_narrative_x2_gates(
        narrative_sentence=narrative,
        parsed_output={"narrative_sentence": narrative, "claim_ledger": ledger},
        claim_ledger=ledger,
        jd_text="",
        runtime_generation_status="MOCKED",
        companion_bullet_texts="- bul_ibm_001: text",
        companion_bullets_status="ACCEPTED_FINALIZED",
        companion_aware=True,
        x1d_judges=_fake_judges(),
        allowed_fact_ids=["bul_ibm_001"],
    )


def _ibm_narrative_weak_requires_finalized():
    from apps_rg.runtime.validators.ibm_narrative_x2 import run_ibm_narrative_x2_gates

    narrative = (
        "At IBM, led enterprise-scale cloud, data, lineage, and observability foundations for regulated "
        "financial services delivery."
    )
    ledger = [{"claim_text": narrative, "source_fact_ids": ["bul_ibm_001"]}]
    return run_ibm_narrative_x2_gates(
        narrative_sentence=narrative,
        parsed_output={"narrative_sentence": narrative, "claim_ledger": ledger},
        claim_ledger=ledger,
        jd_text="",
        runtime_generation_status="REAL_LLM",
        companion_bullet_texts="",
        companion_bullets_status="PENDING",
        companion_bullets_reason="ibm_bullets_not_accepted_finalized",
        companion_aware=True,
        provider_requested="retired_provider_profile",
        provider_attempted="retired_provider_profile",
        x1d_judges=_fake_judges(),
        allowed_fact_ids=["bul_ibm_001"],
    )


def _unify_bullets_weak_track_ranked_selection():
    from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS, run_unify_bullets_x2_gates

    bullets = [
        {"bullet_id": bid, "bullet_text": f"Outcome {bid}.", "source_fact_ids": [bid]}
        for bid in UNIFY_BULLET_IDS
    ]
    ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets]
    parsed = {
        "bullets": bullets,
        "selected_fact_plan": {
            "selection_method": "augmented_skills_graph_unify_bullets_company_hint",
            "facts": [{"fact_id": bid, "claim_text": "anchor"} for bid in UNIFY_BULLET_IDS],
        },
        "claim_ledger": ledger,
    }
    return run_unify_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(UNIFY_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=_fake_judges(),
    )


def _unify_bullets_weak_legacy_six_pack_allocation():
    from apps_rg.runtime.sections.unify_bullets_graph_evidence import (
        LEGACY_SIX_PACK_LEDGER_ORDER,
        TRACK_RANKED_SELECTION_METHOD,
    )
    from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS, run_unify_bullets_x2_gates

    bullets = [
        {"bullet_id": bid, "bullet_text": f"Outcome {bid}.", "source_fact_ids": [bid]}
        for bid in UNIFY_BULLET_IDS
    ]
    ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets]
    facts = [
        {
            "fact_id": bid,
            "ledger_candidate_fact_id": lid,
            "claim_text": f"Anchor {lid}.",
        }
        for bid, lid in zip(UNIFY_BULLET_IDS, LEGACY_SIX_PACK_LEDGER_ORDER, strict=True)
    ]
    parsed = {
        "bullets": bullets,
        "selected_fact_plan": {"selection_method": TRACK_RANKED_SELECTION_METHOD, "facts": facts},
        "claim_ledger": ledger,
    }
    return run_unify_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(UNIFY_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=_fake_judges(),
    )


def _unify_bullets_weak_archive_verbatim():
    from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS, run_unify_bullets_x2_gates

    archive = (
        "Designed and operationalized governed agentic AI platform capabilities for regulated "
        "enterprise workflows with deterministic routing and orchestration controls."
    )
    bullets = [
        {
            "bullet_id": "bul_unify_001",
            "bullet_text": (
                "Designed and operationalized governed agentic AI platform capabilities for regulated "
                "enterprises, enhancing compliance outcomes."
            ),
            "source_fact_ids": ["bul_unify_001"],
        },
        *[
            {"bullet_id": bid, "bullet_text": f"Distinct {bid}.", "source_fact_ids": [bid]}
            for bid in UNIFY_BULLET_IDS[1:]
        ],
    ]
    ledger = [{"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]} for b in bullets]
    parsed = {
        "bullets": bullets,
        "selected_fact_plan": {
            "selection_method": "augmented_skills_graph_unify_bullets_track_ranked",
            "facts": [
                {"fact_id": "bul_unify_001", "claim_text": archive},
                *[{"fact_id": bid, "claim_text": "other"} for bid in UNIFY_BULLET_IDS[1:]],
            ],
        },
        "claim_ledger": ledger,
    }
    return run_unify_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(UNIFY_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        x1d_judges=_fake_judges(),
    )


def _unify_bullets_weak_mechanism_stack():
    from apps_rg.runtime.validators.unify_bullets_x2 import UNIFY_BULLET_IDS, run_unify_bullets_x2_gates

    stack = (
        "deterministic routing, multi-agent orchestration, GraphRAG, sandboxed execution, policy gating"
    )
    bullets = []
    ledger = []
    for bid in UNIFY_BULLET_IDS:
        text = stack if bid in {"bul_unify_001", "bul_unify_002"} else f"Delivery outcome for {bid}."
        if bid == "bul_unify_004":
            text = "Reduced cycle from six months to three weeks."
        if bid == "bul_unify_006":
            text = "Generated $22M revenue, 20% margin, scaled 8 to 28 specialists."
        bullets.append(
            {
                "bullet_id": bid,
                "bullet_text": text,
                "source_fact_ids": [bid],
            }
        )
        ledger.append({"claim_text": text, "source_fact_ids": [bid]})
    parsed = {
        "bullets": bullets,
        "claim_ledger": ledger,
    }
    return run_unify_bullets_x2_gates(
        bullets=bullets,
        parsed_output=parsed,
        claim_ledger=ledger,
        allowed_fact_ids=set(UNIFY_BULLET_IDS),
        jd_text="",
        runtime_generation_status="MOCKED",
        provider_requested="mock",
        provider_attempted="mock",
        raw_output=json.dumps(parsed),
        x1d_judges=_fake_judges(),
    )


def _role_bullet_l2(*, prefix: str, bullets: list[dict]) -> dict:
    return {
        "bullets": bullets,
        "claim_ledger": [
            {"claim_text": b["bullet_text"], "source_fact_ids": b["source_fact_ids"]}
            for b in bullets
        ],
    }


def _insurtech_bullets_weak_count():
    from apps_rg.runtime.sections.role_episode_lane import run_insurtech_bullets_x2_gates

    bullets = [
        {
            "bullet_id": "bul_insurtech_001",
            "bullet_text": "First regulated outcome.",
            "source_fact_ids": ["bul_insurtech_001"],
        },
    ]
    l2 = _role_bullet_l2(prefix="bul_insurtech", bullets=bullets)
    l2["role_episode_bundle_consumed"] = True
    return run_insurtech_bullets_x2_gates(
        l2=l2,
        allowed=["bul_insurtech_001", "bul_insurtech_002"],
        runtime_generation_status="REAL_LLM",
    )


def _insurtech_bullets_weak_bundle_not_consumed():
    from apps_rg.runtime.sections.role_episode_lane import run_insurtech_bullets_x2_gates

    bullets = [
        {
            "bullet_id": f"bul_insurtech_{i:03d}",
            "bullet_text": f"Outcome {i}.",
            "source_fact_ids": [f"bul_insurtech_{i:03d}"],
        }
        for i in range(1, 4)
    ]
    l2 = _role_bullet_l2(prefix="bul_insurtech", bullets=bullets)
    l2["role_episode_bundle_consumed"] = False
    return run_insurtech_bullets_x2_gates(
        l2=l2,
        allowed=[b["bullet_id"] for b in bullets],
        runtime_generation_status="REAL_LLM",
    )


def _insurtech_narrative_weak_empty_sentence():
    from apps_rg.runtime.sections.role_episode_lane import run_insurtech_narrative_x2_gates

    return run_insurtech_narrative_x2_gates(
        l2={"narrative_sentence": "", "claim_ledger": []},
        allowed=["bul_insurtech_001"],
        runtime_generation_status="REAL_LLM",
    )


def _slalom_bullets_weak_count():
    from apps_rg.runtime.sections.role_episode_lane import run_slalom_bullets_x2_gates

    allowed = [f"bul_slalom_{i:03d}" for i in range(1, 5)]
    bullets = [
        {"bullet_id": bullet_id, "bullet_text": f"Regulated outcome {i}.", "source_fact_ids": [bullet_id]}
        for i, bullet_id in enumerate(allowed[:2], start=1)
    ]
    return run_slalom_bullets_x2_gates(
        l2=_role_bullet_l2(prefix="bul_slalom", bullets=bullets),
        allowed=allowed,
        runtime_generation_status="REAL_LLM",
    )


def _slalom_narrative_weak_empty_sentence():
    from apps_rg.runtime.sections.role_episode_lane import run_slalom_narrative_x2_gates

    return run_slalom_narrative_x2_gates(
        l2={"narrative_sentence": "", "claim_ledger": []},
        allowed=["bul_slalom_001"],
        runtime_generation_status="REAL_LLM",
    )


def all_weak_fail_cases() -> tuple[WeakFailCase, ...]:
    return (
        WeakFailCase(
            "competencies",
            "x2_competencies_no_all_generic_skill_phrase",
            _competencies_weak_generic_keywords,
        ),
        WeakFailCase("competencies", "x2_competencies_min_items_per_category", _competencies_weak_two_items),
        WeakFailCase(
            "competencies",
            "x2_competencies_no_fragment_or_one_word_terms",
            _competencies_weak_fragments,
        ),
        WeakFailCase(
            "competencies",
            "x2_competencies_approved_category_labels",
            _competencies_weak_unapproved_labels,
        ),
        WeakFailCase("headline", "x2_headline_pipe_four_segments", _headline_weak_pipe_segments),
        WeakFailCase(
            "headline",
            "x2_headline_claim_ledger_segment_decomposition",
            _headline_weak_segment_decomposition,
        ),
        WeakFailCase(
            "headline",
            "x2_headline_claim_ledger_no_silent_row_drop",
            _headline_weak_silent_row_drop,
        ),
        WeakFailCase("unify_bullets", "x2_unify_bullet_count", _unify_bullets_weak_count),
        WeakFailCase(
            "unify_bullets",
            "x2_unify_at_most_one_mechanism_dense_bullet",
            _unify_bullets_weak_mechanism_stack,
        ),
        WeakFailCase(
            "executive_summary",
            "x2_v2_sentence_band",
            lambda: _executive_summary_weak(_EXEC_SUMMARY_TWO_SENTENCES),
        ),
        WeakFailCase(
            "executive_summary",
            "x2_v2_visual_char_band",
            lambda: _executive_summary_weak(_EXEC_SUMMARY_TWO_SENTENCES),
        ),
        WeakFailCase(
            "executive_summary",
            "x2_v2_non_empty_display_text",
            lambda: _executive_summary_weak(""),
        ),
        WeakFailCase(
            "executive_summary",
            "x2_v2_cadence_and_opener_variety",
            lambda: _executive_summary_weak(_EXEC_SUMMARY_REPEATED_OPENERS),
        ),
        WeakFailCase(
            "executive_summary",
            "x2_v2_no_jd_phrase_copy",
            lambda: _executive_summary_weak(_EXEC_SUMMARY_JD_COPY),
        ),
        WeakFailCase(
            "executive_summary",
            "x2_v2_claim_ledger_parity",
            lambda: _executive_summary_weak(_EXEC_SUMMARY_REPEATED_OPENERS, empty_claim_text=True),
        ),
        WeakFailCase(
            "unify_narrative",
            "x2_unify_narrative_exactly_one_sentence",
            _unify_narrative_weak_empty_sentence,
        ),
        WeakFailCase(
            "unify_narrative",
            "x2_unify_narrative_word_budget",
            _unify_narrative_weak_word_budget,
        ),
        WeakFailCase("ibm_bullets", "x2_ibm_bullet_count", _ibm_bullets_weak_count),
        WeakFailCase(
            "ibm_narrative",
            "x2_ibm_narrative_exactly_one_sentence",
            _ibm_narrative_weak_empty_sentence,
        ),
        WeakFailCase(
            "ibm_narrative",
            "x2_ibm_narrative_no_meta_disclaimer_in_display",
            _ibm_narrative_weak_meta_disclaimer,
        ),
        WeakFailCase(
            "unify_bullets",
            "x2_claim_ledger_claim_text_non_empty",
            _unify_bullets_weak_empty_claim_text,
        ),
        WeakFailCase(
            "unify_bullets",
            "x2_unify_protected_bullet_metrics_preserved",
            _unify_bullets_weak_protected_metrics,
        ),
        WeakFailCase(
            "unify_bullets",
            "x2_unify_metric_anchor_bullet_ownership",
            _unify_bullets_weak_metric_anchor,
        ),
        WeakFailCase(
            "unify_bullets",
            "x2_text_claim_coverage_integrity",
            _unify_bullets_weak_text_claim_coverage,
        ),
        WeakFailCase(
            "unify_bullets",
            "x2_unify_track_ranked_selection_method",
            _unify_bullets_weak_track_ranked_selection,
        ),
        WeakFailCase(
            "unify_bullets",
            "x2_unify_not_legacy_six_pack_allocation",
            _unify_bullets_weak_legacy_six_pack_allocation,
        ),
        WeakFailCase(
            "unify_bullets",
            "x2_unify_no_archive_claim_verbatim",
            _unify_bullets_weak_archive_verbatim,
        ),
        WeakFailCase(
            "unify_narrative",
            "x2_unify_narrative_requires_finalized_bullets",
            _unify_narrative_weak_requires_finalized,
        ),
        WeakFailCase(
            "unify_narrative",
            "x2_claim_ledger_claim_text_non_empty",
            _unify_narrative_weak_empty_claim,
        ),
        WeakFailCase(
            "ibm_bullets",
            "x2_claim_ledger_claim_text_non_empty",
            _ibm_bullets_weak_empty_claim,
        ),
        WeakFailCase(
            "ibm_bullets",
            "x2_ibm_metric_anchor_bullet_ownership",
            _ibm_bullets_weak_metric_anchor,
        ),
        WeakFailCase(
            "ibm_bullets",
            "x2_no_unify_runtime_terms",
            _ibm_bullets_weak_unify_runtime_terms,
        ),
        WeakFailCase(
            "ibm_narrative",
            "x2_ibm_narrative_claim_ledger_clause_decomposition",
            _ibm_narrative_weak_career_bridge,
        ),
        WeakFailCase(
            "ibm_narrative",
            "x2_ibm_narrative_requires_finalized_bullets",
            _ibm_narrative_weak_requires_finalized,
        ),
        WeakFailCase(
            "insurtech_bullets",
            "x2_insurtech_bullets_bullet_count_2",
            _insurtech_bullets_weak_count,
        ),
        WeakFailCase(
            "insurtech_bullets",
            "x2_insurtech_bullets_graph_role_episode_bundle_consumed",
            _insurtech_bullets_weak_bundle_not_consumed,
        ),
        WeakFailCase("slalom_bullets", "x2_slalom_bullets_bullet_count_4", _slalom_bullets_weak_count),
        WeakFailCase(
            "slalom_narrative",
            "x2_slalom_narrative_exactly_one_sentence",
            _slalom_narrative_weak_empty_sentence,
        ),
        WeakFailCase(
            "insurtech_narrative",
            "x2_insurtech_narrative_exactly_one_sentence",
            _insurtech_narrative_weak_empty_sentence,
        ),
    )


__all__ = ["all_weak_fail_cases", "_gate_pass"]
