"""B2: the writer is told every limit its checks enforce, from the constant the check uses.

One test (or a small group) per audit finding. Each pins a mismatch the audit found between what a
writer prompt stated and what the deterministic check enforced, by reading the prompt the code
compiles today and the constant the check applies today; the model-free preflight's writer-contract
readers (``model_free_preflight/writer_contract.py``) are used as the parser of the prompt side, so
these tests and the preflight agree on what a prompt "states".
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from apps_rg.runtime.contracts import writer_limits_ssot as limits
from apps_rg.runtime.model_free_preflight import writer_contract as wc
from apps_rg.runtime.quality.overlap_engine import load_default_overlap_policy
from apps_rg.runtime.sections.role_episode.lane_config import _ROLE_LANES
from apps_rg.runtime.sections.role_episode.prompt_compiler import _compiled_prompt
from apps_rg.runtime.sections.section_product_shape_ssot import (
    NARRATIVE_MAX_CHARS,
    NARRATIVE_MAX_WORDS,
    NARRATIVE_PREFERRED_WORD_MAX,
    NARRATIVE_PREFERRED_WORD_MIN,
    ROLE_EPISODE_NARRATIVE_MIN_WORDS,
)

RUNTIME_ROOT = Path(__file__).resolve().parents[3] / "src" / "apps_rg" / "runtime"
COMPANION = "- bul_slalom_001: Directed platform delivery for regulated utilities.\n- bul_slalom_002: Built release gates."


def _role_prompt(section_id: str, companion: str = COMPANION) -> str:
    prefix = "bul_" + section_id.rsplit("_", 1)[0]
    return _compiled_prompt(
        _ROLE_LANES[section_id],
        {
            "selected_fact_plan": {
                "facts": [{"fact_id": f"{prefix}_001", "claim_text": "Delivered a production platform."}],
                "allocation_assignments": [{"section_id": section_id, "claim_unit_id": f"{section_id}:{prefix}_001"}],
            },
            "allowed_fact_ids": [f"{prefix}_001"],
            "proof_pool_metadata": {"role_episode_bundle_consumption": True, "role_episode_bundles": []},
            "companion_bullet_texts": companion,
        },
    )


def _ibm_narrative_prompt(companion: str = "- bul_ibm_001: Directed cloud modernization.") -> str:
    from apps_rg.runtime.sections.ibm_narrative_pa import _i0_from_spec, _u0

    header = {"employer": "IBM", "title": "Partner", "location": "NY", "start_date": "2015", "end_date": "2019"}
    payload: dict[str, Any] = {"ibm_header": header, "allowed_fact_ids": ["bul_ibm_001"]}
    return _i0_from_spec(payload, companion) + "\n" + _u0(companion, payload)


def _unify_narrative_prompt(companion: str = "- bul_unify_001: Directed platform delivery.") -> str:
    from apps_rg.runtime.sections.unify_narrative_pa import _legacy_i0, _u0

    header = {"employer": "Unify Consulting", "title": "SVP", "location": "S", "start_date": "2022", "end_date": "2024"}
    return _legacy_i0({"unify_header": header}, companion) + "\n" + _u0(True, "ACCEPTED_FINALIZED")


def _num(value: float) -> str:
    return limits.limit_text(value)


# --------------------------------------------------------------------------- ADV3-4 / ADV4-3 / ADV6-10
def test_every_narrative_prompt_states_the_narrative_to_bullet_cosine_the_overlap_check_enforces() -> None:
    enforced = _num(load_default_overlap_policy().max_narrative_to_bullet_idf_cosine)
    prompts = {
        "slalom_narrative": _role_prompt("slalom_narrative"),
        "insurtech_narrative": _role_prompt("insurtech_narrative"),
        "ibm_narrative": _ibm_narrative_prompt(),
        "unify_narrative": _unify_narrative_prompt(),
    }
    for lane, prompt in prompts.items():
        # The Unify narrative used to be told no limit; the others said 0.35 (plus a 0.38 pool cosine).
        assert wc.stated_bullet_cosine(prompt) == {enforced}, lane
        assert "0.38" not in prompt and "0.35" not in prompt, lane


def test_narrative_cosine_check_defaults_to_the_policy_ceiling() -> None:
    from apps_rg.runtime.validators.narrative_quality_x2 import (
        check_narrative_bullet_cosine_similarity,
        check_within_section_bullet_cosine_similarity,
    )

    policy = load_default_overlap_policy()
    narrative = check_narrative_bullet_cosine_similarity("Directed platform delivery.", ["Built release gates."])
    within = check_within_section_bullet_cosine_similarity(["Built release gates.", "Directed platform delivery."])
    assert within.threshold == {"max_pairwise_cosine": policy.max_within_section_idf_cosine}
    assert "max_pairwise_cosine" in str(narrative.threshold)
    assert str(policy.max_narrative_to_bullet_idf_cosine) in str(narrative.threshold)


def test_bullet_lanes_are_told_the_within_section_signature_and_figure_limits() -> None:
    policy = load_default_overlap_policy()
    rule = limits.bullet_overlap_rule()
    assert wc.stated_within_section_cosine(rule) == {_num(policy.max_within_section_idf_cosine)}
    assert wc.stated_signature_term_cap(rule) == {_num(policy.max_signature_term_occurrences_per_resume)}
    assert wc.stated_bullet_figure_cap(rule) == {_num(policy.max_number_unit_occurrences_per_resume)}
    for lane in ("slalom_bullets", "insurtech_bullets"):
        assert rule in _role_prompt(lane, companion=""), lane
    from apps_rg.runtime.sections import ibm_bullets_pa, unify_bullets_pa

    for module in (ibm_bullets_pa, unify_bullets_pa):
        assert "bullet_overlap_rule()" in Path(module.__file__).read_text(encoding="utf-8"), module.__name__


def test_every_bullet_prompt_states_the_one_length_cap_the_checks_apply() -> None:
    from apps_rg.runtime.validators.bullet_line_discipline_x2 import DEFAULT_BULLET_MAX_CHARS
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import BULLET_MAX_CHARS

    assert BULLET_MAX_CHARS == DEFAULT_BULLET_MAX_CHARS
    rule = limits.bullet_length_rule()
    assert wc.stated_bullet_max_chars(rule) == {_num(BULLET_MAX_CHARS)}
    for lane in ("slalom_bullets", "insurtech_bullets"):
        # These prompts stated no length at all on main.
        assert wc.stated_bullet_max_chars(_role_prompt(lane, companion="")) == {_num(BULLET_MAX_CHARS)}, lane
    unify_src = (RUNTIME_ROOT / "sections" / "unify_bullets_pa.py").read_text(encoding="utf-8")
    # Unify said "AT MOST 300 characters" next to "over 320 characters is rejected".
    assert "300 characters" not in unify_src and "bullet_length_rule()" in unify_src


def test_rewrite_turns_state_the_policy_ceilings_not_their_own() -> None:
    sources = {
        rel: (RUNTIME_ROOT / rel).read_text(encoding="utf-8")
        for rel in (
            "sections/role_episode/lane_generation.py",
            "sections/role_narrative_v2/blind_judge_and_loop.py",
            "sections/role_narrative_v2/contract_emitter.py",
            "reasoning/bullet_pool_reselection.py",
        )
    }
    for rel, src in sources.items():
        assert not re.search(r"cosine\s*<=\s*0?\.\d", src), rel


# --------------------------------------------------------------------------- ADV4-9
def test_every_narrative_prompt_states_one_word_band_inside_the_gate() -> None:
    band = f"{NARRATIVE_PREFERRED_WORD_MIN}-{NARRATIVE_PREFERRED_WORD_MAX}"
    prompts = {
        "slalom_narrative": _role_prompt("slalom_narrative"),
        "insurtech_narrative": _role_prompt("insurtech_narrative"),
        "ibm_narrative": _ibm_narrative_prompt(),
        "unify_narrative": _unify_narrative_prompt(),
    }
    for lane, prompt in prompts.items():
        # Five bands were stated before (20-34, 22-36, 24-38, 28-52, 34-48).
        assert wc.stated_narrative_word_band(prompt) == {band}, lane
        assert wc.stated_narrative_max_words(prompt) == {_num(NARRATIVE_MAX_WORDS)}, lane
    for lane in ("slalom_narrative", "insurtech_narrative"):
        assert wc.stated_narrative_min_words(prompts[lane]) == {_num(ROLE_EPISODE_NARRATIVE_MIN_WORDS)}, lane
    # The preferred band fits the character gate at the ~8.3 characters a word saved narratives used.
    assert NARRATIVE_PREFERRED_WORD_MAX * 8.3 < NARRATIVE_MAX_CHARS
    assert NARRATIVE_PREFERRED_WORD_MAX < NARRATIVE_MAX_WORDS


def test_narrative_rewrite_turns_state_the_one_band_and_the_gate_cap() -> None:
    src = (RUNTIME_ROOT / "sections" / "role_narrative_v2" / "blind_judge_and_loop.py").read_text(encoding="utf-8")
    assert "355 chars" not in src and not re.search(r"\(\d{2}-\d{2} words", src)
    assert src.count("narrative_length_rule()") == 4
    rule = limits.narrative_length_rule()
    assert wc.stated_narrative_word_band(rule) == {f"{NARRATIVE_PREFERRED_WORD_MIN}-{NARRATIVE_PREFERRED_WORD_MAX}"}
    assert wc.stated_narrative_max_chars(rule) == {_num(NARRATIVE_MAX_CHARS)}


@pytest.mark.parametrize("lane", ["slalom_narrative", "insurtech_narrative"])
def test_role_episode_narrative_gate_and_prompt_share_the_word_floor(lane: str) -> None:
    from apps_rg.runtime.sections.role_episode.x2_gates import run_role_episode_x2_gates

    short = " ".join(["Directed"] + ["delivery"] * (ROLE_EPISODE_NARRATIVE_MIN_WORDS - 2)) + "."
    gates = run_role_episode_x2_gates(
        section_id=lane,
        l2={"narrative_sentence": short, "claim_ledger": []},
        allowed=[],
        runtime_generation_status="REAL_LLM",
    )
    budget = next(g for g in gates if g["gate_id"] == f"x2_{lane}_word_budget")
    assert budget["pass"] is False
    assert f"min {ROLE_EPISODE_NARRATIVE_MIN_WORDS} words" in str(budget.get("reason") or budget.get("failure_reason"))


# --------------------------------------------------------------------------- ADV3-7
def test_headline_prompt_offers_only_signal_words_the_gate_accepts() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS,
        HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS,
    )
    from apps_rg.runtime.validators.headline_positioning_x2 import (
        governance_signal_families_matched,
        platform_or_runtime_signal_families_matched,
    )

    # The prompt offered "Platform" and "Platforms"; neither alone matches a positioning family.
    assert not platform_or_runtime_signal_families_matched("Data Platforms")
    assert not {"Platform", "Platforms"} & set(HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS)
    for word in HEADLINE_SIGNAL_FLOOR_PLATFORM_TOKENS:
        assert platform_or_runtime_signal_families_matched(word), word
    for word in HEADLINE_SIGNAL_FLOOR_GOVERNANCE_TOKENS:
        assert governance_signal_families_matched(word), word
    src = (RUNTIME_ROOT / "sections" / "headline_pa.py").read_text(encoding="utf-8")
    assert "10-14 words" not in src and "10 to 14 words" not in src


# --------------------------------------------------------------------------- ADV3-8 / ADV4-6
def _ibm_bullet_hold_hits(text: str, slot: str = "bul_ibm_003") -> list[str]:
    from apps_rg.runtime.validators.ibm_x2.gate_evals import _eval_hold_metrics

    hits, _ = _eval_hold_metrics([{"bullet_id": slot, "bullet_text": text}])
    return hits


def _ibm_narrative_hold_hits(text: str) -> list[str]:
    from apps_rg.runtime.sections.ibm_role_episode_evidence import scan_forbidden_metrics_in_text

    return scan_forbidden_metrics_in_text(text)


def test_ibm_hold_matches_whole_figures_so_150_percent_is_not_50_percent() -> None:
    for scan in (_ibm_bullet_hold_hits, _ibm_narrative_hold_hits):
        assert scan("Grew partner-sourced pipeline 150% year over year.") == []
        assert scan("Held error rates under 0.50% in production.") == []
        assert scan("Cut onboarding time by 50% across regulated accounts.") == ["50%"]


def test_ibm_hold_releases_every_30m_spelling_and_keeps_every_other_held_figure() -> None:
    # The operator's binding ruling: "$30M cloud and AI transformation portfolio" may be used.
    for text in (
        "Led architecture and commercial ownership of a $30M cloud and AI transformation portfolio.",
        "Grew a $30M Cloud Pak partner portfolio across banking accounts.",
    ):
        assert _ibm_bullet_hold_hits(text) == [] and _ibm_narrative_hold_hits(text) == [], text
    for text, figure in (
        ("Cut costs 25% across the portfolio.", "25%"),
        ("Cut costs 35 percent across the portfolio.", "35%"),
        ("Lifted margin 40% for insurers.", "40%"),
        ("Generated $15M in incremental revenue.", "$15M"),
        ("Generated 15M incremental revenue through alliances.", "$15M"),
    ):
        assert _ibm_bullet_hold_hits(text) == [figure], text
        assert _ibm_narrative_hold_hits(text) == [figure], text


def test_ibm_prompt_states_every_figure_and_slot_exemption_the_hold_gates_apply() -> None:
    from apps_rg.runtime.contracts.metric_lexical_primitives import (
        IBM_HELD_FIGURE_SLOT_EXEMPTIONS,
        ibm_held_figure_slot_exemption_rule,
        ibm_held_metric_figures_label,
        ibm_section_held_figures,
    )
    from apps_rg.runtime.sections.ibm_role_episode_evidence import format_ibm_role_episode_evidence_pack

    hold_line = f"- HOLD and DO_NOT_PROMOTE metrics are forbidden in output ({ibm_held_metric_figures_label()})."
    probes = ("25%", "30%", "35%", "40%", "50%", "$15M", "$30M")
    rejected = {fig for fig in probes if _ibm_narrative_hold_hits(f"Delivered {fig} outcome.")}
    # 50% was enforced but never stated; the stated set is now exactly what the gates reject.
    assert wc.stated_held_figures(hold_line) == rejected == set(ibm_section_held_figures())
    narrative_pack = format_ibm_role_episode_evidence_pack({}, section_id="ibm_narrative")
    assert hold_line in narrative_pack and ibm_held_figure_slot_exemption_rule() not in narrative_pack
    bullets_pack = format_ibm_role_episode_evidence_pack({}, section_id="ibm_bullets")
    assert hold_line in bullets_pack and ibm_held_figure_slot_exemption_rule() in bullets_pack
    for slot, figures in IBM_HELD_FIGURE_SLOT_EXEMPTIONS.items():
        for figure in figures:
            assert f"{slot}: {figure}" in ibm_held_figure_slot_exemption_rule()
            assert figure not in _ibm_bullet_hold_hits(f"Delivered {figure} outcome.", slot=slot)
            assert figure in _ibm_bullet_hold_hits(f"Delivered {figure} outcome.", slot="bul_ibm_001")


def test_operator_holds_15m_and_30_percent_in_every_ibm_slot() -> None:
    """12/18/2026 operator ruling: $15M and 30% stay held everywhere, including the two base-resume
    slots (bul_ibm_005, bul_ibm_002) whose own approved metric states them; $30M stays released."""
    from apps_rg.runtime.contracts.metric_lexical_primitives import (
        IBM_HELD_FIGURE_PLACEHOLDER,
        IBM_HELD_FIGURE_SLOT_EXEMPTIONS,
        ibm_held_figure_slot_exemption_rule,
        redact_ibm_held_figures,
    )

    assert IBM_HELD_FIGURE_SLOT_EXEMPTIONS == {}
    for slot in ("bul_ibm_005", "bul_ibm_002", "bul_ibm_001"):
        assert _ibm_bullet_hold_hits("Closed $15M incremental co-sell revenue.", slot=slot) == ["$15M"]
        assert _ibm_bullet_hold_hits("Cut cycle time 30%.", slot=slot) == ["30%"]
        assert _ibm_bullet_hold_hits("Owned a $30M cloud and AI transformation portfolio.", slot=slot) == []
        assert redact_ibm_held_figures("$15M alliance revenue, 30% faster", slot_id=slot).count(
            IBM_HELD_FIGURE_PLACEHOLDER
        ) == 2
    rule = ibm_held_figure_slot_exemption_rule()
    assert "no slot exceptions" in rule and "bul_ibm_005" not in rule and "bul_ibm_002" not in rule


def test_ibm_writer_is_not_handed_a_held_figure_its_slot_may_not_state() -> None:
    from apps_rg.runtime.contracts.metric_lexical_primitives import IBM_HELD_FIGURE_PLACEHOLDER, redact_ibm_held_figures

    anchor = "Unified pipelines, cut release time 25%, and lifted adoption 30% across 150% pipeline growth."
    shown = redact_ibm_held_figures(anchor, slot_id="bul_ibm_003")
    assert _ibm_bullet_hold_hits(shown) == [] and IBM_HELD_FIGURE_PLACEHOLDER in shown and "150%" in shown
    # The slot whose own metric is 30% gets no exception either (operator ruling 12/18/2026).
    own_metric_slot = redact_ibm_held_figures(anchor, slot_id="bul_ibm_002")
    assert "30%" not in own_metric_slot and "25%" not in own_metric_slot and "150%" in own_metric_slot
    assert _ibm_bullet_hold_hits(own_metric_slot, slot="bul_ibm_002") == []
    src = (RUNTIME_ROOT / "sections" / "ibm_role_episode_evidence.py").read_text(encoding="utf-8")
    assert "redact_ibm_held_figures(_raw_chunk, slot_id=slot_id)" in src
    gate_src = (RUNTIME_ROOT / "validators" / "ibm_x2" / "gate_evals.py").read_text(encoding="utf-8")
    assert "bul_ibm_002" not in gate_src and "15m incremental" not in gate_src


# --------------------------------------------------------------------------- ADV3-11
# Bullets the gerund gate failed live (runs 053b12379329, 9726f2147fcf, 0ead0a8baefb): each had two
# participles plus a noun the gate counted ("offering", "scanning", "learning", "reasoning").
RECORDED_NOUN_ING_FAILURES = (
    "Directed AWS Partner offering and accelerator management, delivering BCBS 239-aligned AWS partner solution "
    "blueprints and reusable migration accelerators sustaining 99.9% production uptime across regulated banking and "
    "insurance accounts.",
    "Led enterprise DevSecOps release resilience frameworks and automated release pipelines for containerized workloads "
    "across regulated hybrid-cloud platforms, delivering 100% automated CI/CD security release-gate scanning across "
    "regulated banking pipelines (sustaining 99.9% production uptime).",
    "Built a production 7-layer modular agentic software delivery platform with 26 autonomous governance sidecar agents, "
    "38 fail-closed release-readiness gates, warm in-process Model Context Protocol (MCP) tool servers, closed-loop "
    "learning across 8 telemetry surfaces, and a 50-user executive intelligence portal, compressing engineering "
    "turnaround and enforcing zero-drift governance.",
    "Engineered a multi-stage strategic decision intelligence engine orchestrating 18 specialized reasoning roles across "
    "6 analytical modalities with independent cross-provider LLM judge panels and confidence-calibrated Bayesian "
    "human-in-the-loop (HITL) escalation, cutting executive review bottlenecks while achieving 99% policy-gate "
    "auditability and 100% abstention precision.",
)


@pytest.mark.parametrize("text", RECORDED_NOUN_ING_FAILURES)
def test_gerund_gate_does_not_count_ing_nouns(text: str) -> None:
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import (
        BULLET_MAX_GERUNDS,
        ING_NOUN_SENSE_WORDS,
        count_participial_gerunds,
    )

    hits = count_participial_gerunds(text)
    assert len(hits) <= BULLET_MAX_GERUNDS, hits
    assert not set(hits) & ING_NOUN_SENSE_WORDS, hits


@pytest.mark.parametrize(
    "text",
    [
        "Orchestrating pipelines, streamlining releases, and achieving uptime across regulated banks.",
        # Noun-sense words still count where they open a verb phrase.
        "Streaming claims data, learning from outcomes, and scanning code daily across insurers.",
        "Built platforms by streaming claims data, while learning from outcomes and scanning code daily.",
        "Delivered 9 ingestion feeds streaming policy and claim signals, compressing latency and enforcing controls.",
    ],
)
def test_gerund_gate_still_fails_stacked_participles(text: str) -> None:
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import BULLET_MAX_GERUNDS, count_participial_gerunds

    assert len(count_participial_gerunds(text)) > BULLET_MAX_GERUNDS, count_participial_gerunds(text)


def test_bullet_prompts_state_the_participial_cap_the_gate_counts() -> None:
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import BULLET_MAX_GERUNDS

    expected = {_num(BULLET_MAX_GERUNDS)}
    assert wc.stated_gerund_cap(limits.bullet_gerund_cap_text()) == expected
    for lane in ("slalom_bullets", "insurtech_bullets"):
        assert wc.stated_gerund_cap(_role_prompt(lane, companion="")) == expected, lane
    for rel in ("sections/unify_bullets_pa.py", "sections/ibm_bullets_pa.py"):
        src = (RUNTIME_ROOT / rel).read_text(encoding="utf-8")
        assert "bullet_gerund_cap_text()" in src and "at most 2 participial" not in src, rel
        # The prompts used to name "-ing" nouns as words to avoid ("streaming ... bundling", "offering").
        assert "'-ing' modifiers" not in src and "'offering ... packaging" not in src, rel


# --------------------------------------------------------------------------- ADV4-10
def _exec_system_prompt() -> str:
    from apps_rg.runtime.sections.executive_summary_v2.prompt_and_generate import (
        load_v2_prompt_template,
        render_v2_system_prompt,
    )

    return render_v2_system_prompt(load_v2_prompt_template())


def test_exec_summary_prompt_states_the_bands_and_cadence_the_v2_gates_apply() -> None:
    from apps_rg.runtime.sections.executive_summary_v2 import x2_invariants as inv

    prompt = _exec_system_prompt()
    assert wc.stated_exec_sentence_band(prompt) == {f"{inv.MIN_SENTENCES}-{inv.MAX_SENTENCES}"}
    assert wc.stated_exec_char_band(prompt) == {f"{inv.MIN_CHARS}-{inv.MAX_CHARS}"}
    assert wc.stated_exec_max_words(prompt) == {_num(inv.MAX_WORDS)}
    assert wc.stated_exec_sentence_max_chars(prompt) == {_num(inv.MAX_CHARS_PER_SENTENCE)}
    # The prompt said a 4-word spread and one trailing "-ing" clause; the live gate checks 3 and 2.
    assert wc.stated_exec_word_spread(prompt) == {_num(inv.MIN_WORD_SPREAD)}
    assert wc.stated_exec_participle_tails(prompt) == {_num(inv.MAX_PARTICIPLE_TAILS)}
    template = (Path(inv.__file__).resolve().parents[3] / "prompt_assembly" / "templates" / "executive_summary_v2.yaml").read_text(
        encoding="utf-8"
    )
    for literal in ("520", "980", "145 words", "4-word spread", "ONE trailing"):
        assert literal not in template, literal


def test_exec_summary_cadence_gate_reads_the_stated_constants() -> None:
    from apps_rg.runtime.sections.executive_summary_v2 import x2_invariants as inv

    def cadence(text: str) -> dict[str, Any]:
        gates = inv.evaluate_executive_summary_v2_x2(
            resume_display_text=text, claim_ledger=[], parsed_output=None, allowed_fact_ids=set(),
            verified_numbers=frozenset(), verified_corpus_lower="", target_company="", jd_text="",
        )
        return next(g for g in gates if g["gate_id"] == "x2_v2_cadence_and_opener_variety")

    base = ["Directed {} platform delivery for regulated banks and insurers.", "Built {} engineering teams.", "Owned {} pricing models."]
    short = " ".join(s.format("x") for s in base)
    spread = max(len(s.split()) for s in short.split(". ")) - min(len(s.split()) for s in short.split(". "))
    assert spread >= inv.MIN_WORD_SPREAD and "word_spread" not in str(cadence(short)["failure_reason"])
    tails = "Directed delivery, building teams. Built platforms, scaling teams. Owned models, pricing risk across regulated insurers today."
    assert f"participle_tails=3>{inv.MAX_PARTICIPLE_TAILS}" in str(cadence(tails)["failure_reason"])


def test_exec_summary_roll_call_names_base_resume_employers_the_prompt_names() -> None:
    import json

    from apps_rg.runtime.sections.executive_summary_v2 import x2_invariants as inv

    base = json.loads((RUNTIME_ROOT.parent / "resume" / "base" / "amit_ayer_base_resume_v1.json").read_text(encoding="utf-8"))
    employers = [str(e.get("employer") or "") for e in (base.get("facts") or base).get("employment") or []]
    for name in inv.ROLL_CALL_EMPLOYERS:
        assert any(emp.startswith(name) for emp in employers), name
        assert f'"at {name}"' in _exec_system_prompt()
    src = Path(inv.__file__).read_text(encoding="utf-8")
    assert '("ibm", "slalom", "unify", "ernst")' not in src and "(?:ibm|slalom|unify)" not in src


# --------------------------------------------------------------------------- ADV4-8
SLALOM_RUNTIME_SCALING_OUTCOME = (
    "Achieved 100% deterministic gate conformance, 100% citation accuracy, 100% abstention precision, and 100% "
    "provenance coverage with zero leakage across regulated production workflows."
)


def test_mandatory_result_hands_the_writer_no_more_same_figure_anchors_than_the_gate_permits() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import (
        BULLET_MAX_ABSOLUTE_OUTCOMES,
        BULLET_MAX_SAME_FIGURE_REPEATS,
        bullet_business_outcome_proof_rule,
        figure_capped_proof,
    )
    from apps_rg.runtime.validators.bullet_quality_floor_x2 import bullet_figure_stack, check_bullet_figure_stacking

    # The ledger's outcome alone breaks the per-bullet figure gate (four 100% figures, five absolute outcomes).
    assert not check_bullet_figure_stacking("bul_slalom_004", SLALOM_RUNTIME_SCALING_OUTCOME).passed
    capped = figure_capped_proof(SLALOM_RUNTIME_SCALING_OUTCOME)
    stack = bullet_figure_stack(capped)
    assert check_bullet_figure_stacking("bul_slalom_004", capped).passed
    assert capped.count("100%") <= BULLET_MAX_SAME_FIGURE_REPEATS
    assert stack["absolute_outcome_count"] <= BULLET_MAX_ABSOLUTE_OUTCOMES
    # Kept in the evidence's own words, from the start of the list.
    assert capped.startswith("Achieved 100% deterministic gate conformance")
    assert f"mandatory_result: {capped} (MANDATORY" in bullet_business_outcome_proof_rule(SLALOM_RUNTIME_SCALING_OUTCOME)
    within = "Cut reporting latency and accelerated pricing decisions."
    assert figure_capped_proof(within) == within
