"""SSOT: apps_rg per-section generator models resolve from explicit YAML pins (Claude CLI drafting)."""
from __future__ import annotations

import pytest

from apps_rg.runtime.section_model_limits import SectionModelSSOTError
from apps_rg.runtime.section_model_limits import resolve_section_generation_model as resolve

_SONNET = "claude-sonnet-5-6"
_OPUS = "claude-opus-5-6"


def test_sonnet_bullet_lanes() -> None:
    for section in ("slalom_bullets", "unify_bullets", "ibm_bullets", "insurtech_bullets", "ey_bullets", "headline"):
        assert resolve(section, environ={}) == _SONNET, section


def test_executive_summary_is_drafted_by_opus() -> None:
    assert resolve("executive_summary", environ={}) == _OPUS


def test_competencies_are_drafted_by_opus() -> None:
    assert resolve("competencies", environ={}) == _OPUS


def test_missing_or_unknown_section_fails_closed() -> None:
    with pytest.raises(SectionModelSSOTError):
        resolve(None, environ={})
    with pytest.raises(SectionModelSSOTError):
        resolve("some_unmapped_section", environ={})


def test_operator_env_pin_is_ignored() -> None:
    pin = {"APPS_RG_EXTERNAL_CLAUDE_MODEL": "ignored-operator-override"}
    assert resolve("unify_bullets", environ=pin) == _SONNET
    assert resolve("headline", environ=pin) == _SONNET
    assert resolve("executive_summary", environ=pin) == _OPUS
