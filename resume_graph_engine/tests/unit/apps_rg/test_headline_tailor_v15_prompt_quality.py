"""Prompt-only quality checks for headline_tailor_v1 (no runtime proof claims)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from apps_rg.repository_layout import apps_rg_package_root
from apps_rg.runtime.validators.headline_x2 import (
    _EXTRA_HYPE_MARKERS_RE,
    _KEYWORD_STUFF_RE,
    _METRIC_RE,
    headline_word_count,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE_PATH = apps_rg_package_root(REPO_ROOT) / "prompt_assembly/templates/headline_tailor_v1.yaml"

_BANNED_VOICE_FRAGMENTS = (
    "visionary",
    "thought leader",
    "digital transformation",
    "innovation leadership",
    "strategic leader",
    "ai evangelist",
    "technology evangelist",
    "results-driven",
    "proven leader",
    "world-class",
    "cutting-edge",
    "leveraging",
)


def _extract_many_shot_headlines(txt: str) -> list[str]:
    start = txt.index("<many_shot_examples>")
    end = txt.index("</many_shot_examples>")
    block = txt[start:end]
    return [ln.strip() for ln in block.splitlines() if ln.strip().count(" | ") == 2]


def test_template_version_is_1_7() -> None:
    raw = yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))
    assert raw.get("version") == "1.7"


def test_many_shot_examples_word_counts_and_banned_patterns() -> None:
    from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import headline_hyphenated_words
    from apps_rg.runtime.sections.section_product_shape_ssot import HEADLINE_MAX_CHARS
    from apps_rg.runtime.validators.headline_x2 import has_valid_headline_prefix

    txt = TEMPLATE_PATH.read_text(encoding="utf-8")
    examples = _extract_many_shot_headlines(txt)
    assert len(examples) >= 4
    for hl in examples:
        assert hl.count(" | ") == 2
        assert not headline_hyphenated_words(hl), hl
        assert has_valid_headline_prefix(hl), hl
        assert not hl.startswith(("SVP ", "Senior Vice President", "VP ", "Chief ", "CTO")), hl
        wc = headline_word_count(hl)
        assert 8 <= wc <= 10, (hl, wc)
        assert len(hl) <= HEADLINE_MAX_CHARS, (hl, len(hl))
        assert _METRIC_RE.search(hl) is None
        assert _KEYWORD_STUFF_RE.search(hl) is None
        assert _EXTRA_HYPE_MARKERS_RE.search(hl) is None
        assert not re.search(r"\d", hl), hl
        low = hl.lower()
        for frag in _BANNED_VOICE_FRAGMENTS:
            assert frag not in low, (frag, hl)


def test_many_shot_examples_material_theme_variation() -> None:
    from apps_rg.runtime.validators.headline_x2 import has_valid_headline_prefix

    txt = TEMPLATE_PATH.read_text(encoding="utf-8")
    examples = _extract_many_shot_headlines(txt)
    pairs: list[tuple[str, str]] = []
    for hl in examples:
        parts = [p.strip() for p in hl.split(" | ")]
        assert len(parts) == 3
        assert has_valid_headline_prefix(hl), hl
        pairs.append((parts[1].lower(), parts[2].lower()))
    assert len(set(pairs)) >= 4


def test_contrastive_section_preserves_mechanical_copy_warning() -> None:
    txt = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "<contrastive_examples>" in txt
    assert "Agentic AI Platforms | Distributed AI Infrastructure" in txt
    assert "flat ledger" in txt.lower() or "flat bul_" in txt.lower()


def test_prompt_blocks_redundant_partner_ecosystem_segments() -> None:
    txt = TEMPLATE_PATH.read_text(encoding="utf-8").lower()
    assert "partner/alliance/channel/co-sell/hyperscaler" in txt
    assert "hyperscaler alliance co-sell" in txt
    assert "partner channel alliance" in txt


@pytest.fixture(scope="module")
def template_yaml() -> dict:
    return yaml.safe_load(TEMPLATE_PATH.read_text(encoding="utf-8"))


def test_slot_bodies_contain_required_sections(template_yaml: dict) -> None:
    slots = template_yaml["slot_bodies"]
    for key in ("S0", "D0", "I0", "E0", "R0"):
        assert key in slots
        body = slots[key]
        assert isinstance(body, str)
        assert len(body.strip()) > 50


def test_hash_fields_include_critical_slots(template_yaml: dict) -> None:
    hf = template_yaml.get("hash_fields") or []
    assert "slot_bodies.S0" in hf
    assert "slot_bodies.I0" in hf
    assert "slot_bodies.R0" in hf
