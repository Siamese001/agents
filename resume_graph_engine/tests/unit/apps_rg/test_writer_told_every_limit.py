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
    assert src.count("narrative_length_rule()") == 3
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
