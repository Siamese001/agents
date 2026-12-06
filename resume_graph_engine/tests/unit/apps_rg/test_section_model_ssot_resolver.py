"""SSOT: apps_rg per-section generator models resolve from explicit YAML pins."""
from __future__ import annotations

import pytest

from apps_rg.runtime.section_model_limits import SectionModelSSOTError
from apps_rg.runtime.section_model_limits import resolve_section_generation_model as resolve

_NEON_MEDIUM = "gemini-4-neon-medium"
_CARBON_HIGH = "gemini-4-carbon-high"


def test_sonnet_bullet_lanes() -> None:
    for section in ("competencies", "unify_bullets", "ibm_bullets", "insurtech_bullets", "ey_bullets", "headline"):
        assert resolve(section, environ={}) == _NEON_MEDIUM, section


def test_high_signal_lanes_are_sonnet_5() -> None:
    assert resolve("executive_summary", environ={}) == _CARBON_HIGH


def test_missing_or_unknown_section_fails_closed() -> None:
    with pytest.raises(SectionModelSSOTError):
        resolve(None, environ={})
    with pytest.raises(SectionModelSSOTError):
        resolve("some_unmapped_section", environ={})


def test_operator_env_pin_is_ignored() -> None:
    pin = {"APPS_RG_EXTERNAL_CLAUDE_MODEL": "ignored-operator-override"}
    assert resolve("unify_bullets", environ=pin) == _NEON_MEDIUM
    assert resolve("headline", environ=pin) == _NEON_MEDIUM
    assert resolve("executive_summary", environ=pin) == _CARBON_HIGH
