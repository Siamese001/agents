"""Unit tests for Wave 3: the production prior-research lookup never ranks on a stand-in embedding."""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from unittest import mock

from apps_research.engines import research_retrieval_engine
from apps_research.engines.hop_research_retrieval_engine import HopResearchRetrievalEngine
from apps_research.engines.research_retrieval_engine import InMemoryResearchStore, ResearchRetrievalEngine


def test_production_prior_research_lookup_never_scores_on_a_stand_in_embedding() -> None:
    """The live hop finds no prior research, embeds nothing and asks for no API key.

    The earlier rule, that a missing commercial embedding key must raise, was retired: the in-memory store now
    builds its vector locally and never asks for a key. The vector itself is covered in
    ``test_provider_guard_enforcement.py``; this test guards the only production route to the store.
    """
    context = {"research_request": SimpleNamespace(topic="insurance AI governance")}
    no_key = mock.patch("infrastructure.live_execution.api_key", side_effect=AssertionError("an API key was requested"))
    # ``wraps`` keeps the real vector, so the spy only counts calls.
    embed_spy = mock.patch.object(InMemoryResearchStore, "_mock_embed", wraps=InMemoryResearchStore()._mock_embed)

    with no_key as api_key, embed_spy as embed:
        production_env = mock.patch.dict(os.environ, {"PYTEST_CURRENT_TEST": "", "APPS_RG_TEST_HARNESS": ""})
        no_pytest = mock.patch("sys.modules", {k: v for k, v in sys.modules.items() if k != "pytest"})
        with production_env, no_pytest:
            result = HopResearchRetrievalEngine().execute(context)
        # Checked after the call returns, because the hop swallows some errors raised inside it.
        assert result == {"retrieved_research": []}
        assert embed.call_count == 0
        assert api_key.call_count == 0

        # Positive control: over a filled store the same hop does embed and return a result, so the zero above
        # is not caused by a renamed method or an error the hop swallowed.
        filled = ResearchRetrievalEngine(InMemoryResearchStore())
        filled.index_research(
            content="insurance AI governance", topic="insurance AI governance", artifact_mode="brief",
            quality_score=0.9, source_count=1, claim_types={},
        )
        embed.reset_mock()
        with mock.patch.object(research_retrieval_engine, "create_retrieval_engine", return_value=filled):
            control = HopResearchRetrievalEngine().execute(context)
        assert [row["topic"] for row in control["retrieved_research"]] == ["insurance AI governance"]
        assert embed.call_count == 1
