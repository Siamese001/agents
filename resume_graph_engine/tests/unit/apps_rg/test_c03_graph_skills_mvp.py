"""C0.3 graph-skills MVP — judge graph visibility + targeting keywords (plan c03-graph-skills-mvp-b4f9a2)."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from apps_rg.runtime.c0.c03_graph_ref_policy import (
    merge_graph_targeting_jd_alignment,
    resolve_role_family_projection,
)


def test_resolve_role_family_projection_parses_sqlite_row_body() -> None:
    class _FakeConn:
        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            return self

        def fetchone(self) -> tuple[Any, ...]:
            return (
                "SVP_ENGINEERING_AI_PLATFORM",
                "SVP_ENGINEERING_AI_PLATFORM",
                '{"track_a": 0.8}',
                '["enterprise AI", "digital transformation"]',
                "marketplace claims require human confirmation",
            )

        def close(self) -> None:
            return None

    with patch(
        "apps_rg.fact_inventory.augmented_skills_graph_sqlite.default_graph_sqlite_path",
        return_value=__import__("pathlib").Path("fake.db"),
    ), patch(
        "apps_rg.fact_inventory.augmented_skills_graph_sqlite.open_graph_sqlite",
        return_value=_FakeConn(),
    ), patch(
        "apps_rg.runtime.c0.c03_graph_ref_policy.resolve_c0_pillar_hints",
        return_value=["pillar_ai_platform"],
    ), patch(
        "pathlib.Path.is_file",
        return_value=True,
    ):
        out = resolve_role_family_projection("SVP_ENGINEERING_AI_PLATFORM")
    assert out["sqlite_projection_row_found"] is True
    assert out["targeting_keywords"] == ["enterprise AI", "digital transformation"]
    assert out["track_weight_profile"] == {"track_a": 0.8}
    assert "marketplace" in out["proof_policy_note"]


def test_merge_graph_targeting_briefing_supplement_requires_authorized_source() -> None:
    merged = merge_graph_targeting_jd_alignment(
        {},
        role_family_projection={"role_family_key": "SVP_ENGINEERING_AI_PLATFORM", "pillar_hint_ids": []},
        briefing_text="Lead digital transformation and cloud modernization for regulated insurers.",
        briefing_source="FRESH_APPS_RESEARCH",
    )
    supplement = merged["graph_targeting"]["briefing_targeting_supplement"]
    assert supplement, "briefing_targeting_supplement must be non-empty for authorized briefing"

    blocked = merge_graph_targeting_jd_alignment(
        {},
        role_family_projection={"role_family_key": "SVP_ENGINEERING_AI_PLATFORM", "pillar_hint_ids": []},
        briefing_text="Lead digital transformation and cloud modernization for regulated insurers.",
        briefing_source="RUN_SPECIFIC",
    )
    assert blocked["graph_targeting"]["briefing_targeting_supplement"] == []


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
