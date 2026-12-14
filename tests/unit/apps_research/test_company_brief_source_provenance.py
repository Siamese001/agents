"""Brief-grounded source provenance scoping: homonym/off-entity sources leave the judge envelope.

Retrieval admits documents by lexical company-name match, so a same-name organization
can enter findings. These tests pin that the C0 ``source_urls`` and the Judge v3
``verified_external_sources`` envelope keep only evidence reflected in the sealed brief.
All entities are fictional.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from apps_research.engines.company_brief.source_provenance import (
    EvidenceRecord,
    brief_grounding_terms,
    parse_evidence_records,
    scope_sources_to_brief,
    verified_external_sources,
)
from apps_research.engines.company_brief_engine import CompanyBriefEngine

TARGET_URL = "https://news.example/northwind-cro"
TARGET_URL_2 = "https://wire.example/northwind-ranking"
HOMONYM_URL = "https://northwind-rights.example/"
HOMONYM_URL_2 = "https://sportsdesk.example/northwind-federation"

JD_TEXT = (
    "Northwind is hiring a Chief Technology Officer to lead software engineering, data, "
    "security, and infrastructure for our small-business lending platform. You will report "
    "to the President and work with regulators and funding partners."
)

BRIEF_TEXT = (
    "# Northwind briefing\n"
    "Northwind ranked among Ledgerline's top payments innovators for 2026.\n"
    "- The appointment of Imogen Castellane as chief revenue officer signals commercial expansion.\n"
    "- Downstream disambiguation note: ignore unrelated homonym entities sharing the Northwind "
    "name in human-rights advocacy and federation campaigning.\n"
)


def _v2_chunk(title: str, snippet: str, url: str, query: str = "Northwind overview") -> str:
    return (
        f"<document>{title}</document>\n<chunk_context>{query}</chunk_context>\n"
        f"- {title}: {snippet} ({url})\n{url}"
    )


def _findings() -> dict[str, str]:
    return {
        "company_basics": "\n\n".join(
            [
                _v2_chunk(
                    "Home - Northwind, changing the conversation on rights",
                    "Northwind (non-profit organization). Hard-hitting advocacy to stop human "
                    "rights abuses, migrant labour exploitation, and federation corruption.",
                    HOMONYM_URL,
                ),
                _v2_chunk(
                    "Northwind Ranked Among Ledgerline's Top Payments Innovators 2026",
                    "Source: Wire Example. (Article published Wed, 22 Jul 2026 07:00:00 GMT.) "
                    "Northwind Ranked Among Ledgerline's Top Payments Innovators 2026 Wire Example",
                    TARGET_URL_2,
                ),
            ]
        ),
        "leadership_and_org": "\n\n".join(
            [
                _v2_chunk(
                    "Northwind Appoints Imogen Castellane Chief Revenue Officer",
                    "Source: News Example. (Article published Wed, 17 Jun 2026 07:00:00 GMT.) "
                    "Northwind Appoints Imogen Castellane Chief Revenue Officer News Example",
                    TARGET_URL,
                ),
                _v2_chunk(
                    "Advocacy group Northwind files complaint against federation president",
                    "Source: Sportsdesk. (Article published Mon, 09 Nov 2026 08:00:00 GMT.) "
                    "Advocacy group Northwind files complaint against federation president Sportsdesk",
                    HOMONYM_URL_2,
                ),
            ]
        ),
    }


def test_homonym_sources_excluded_and_target_sources_kept() -> None:
    scope = scope_sources_to_brief(
        _findings(), brief_text=BRIEF_TEXT, company_name="Northwind", jd_text=JD_TEXT
    )

    assert scope.mode == "brief_grounded"
    assert set(scope.kept_urls) == {TARGET_URL, TARGET_URL_2}
    assert set(scope.excluded_urls) == {HOMONYM_URL, HOMONYM_URL_2}
    summary = scope.summary()
    assert summary["excluded_source_urls"] == scope.excluded_urls
    assert summary["excluded_record_count"] == len(scope.excluded)


def test_exclusion_sentences_are_negative_evidence_not_grounding() -> None:
    terms = brief_grounding_terms(BRIEF_TEXT)

    assert "advocacy" not in terms
    assert "federation" not in terms
    assert "castellane" in terms


def test_publisher_name_does_not_ground_an_off_entity_record() -> None:
    findings = {
        "recent_news_and_signals": _v2_chunk(
            "Charity Northwind demands audit of federation money",
            "Source: Ledgerline Innovators Weekly. (Article published Sat, 28 Nov 2026 03:45:00 GMT.) "
            "Charity Northwind demands audit of federation money Ledgerline Innovators Weekly",
            HOMONYM_URL_2,
        ),
        "company_basics": _v2_chunk(
            "Northwind Appoints Imogen Castellane Chief Revenue Officer",
            "Northwind Appoints Imogen Castellane Chief Revenue Officer",
            TARGET_URL,
        ),
    }

    scope = scope_sources_to_brief(
        findings, brief_text=BRIEF_TEXT, company_name="Northwind", jd_text=JD_TEXT
    )

    assert HOMONYM_URL_2 in scope.excluded_urls
    assert TARGET_URL in scope.kept_urls


def test_jd_vocabulary_alone_never_grounds_and_never_excludes() -> None:
    jd_only = _v2_chunk(
        "Northwind small-business lending platform",
        "Northwind lending platform for small business data and security.",
        "https://jd-echo.example/",
    )
    off_entity = _v2_chunk(
        "Northwind lending platform festival",
        "Northwind lending festival celebrates folk music, pottery, lanterns, and orchards.",
        "https://festival.example/",
    )
    target = _v2_chunk(
        "Northwind Appoints Imogen Castellane Chief Revenue Officer",
        "Northwind Appoints Imogen Castellane Chief Revenue Officer",
        TARGET_URL,
    )
    scope = scope_sources_to_brief(
        {"company_basics": "\n\n".join([jd_only, off_entity, target])},
        brief_text=BRIEF_TEXT + "\nNorthwind runs a small-business lending platform.\n",
        company_name="Northwind",
        jd_text=JD_TEXT,
    )

    assert "https://jd-echo.example/" in scope.kept_urls
    assert "https://festival.example/" in scope.excluded_urls


@pytest.mark.parametrize("brief_text", ["", "   "])
def test_missing_brief_text_leaves_envelope_unscoped(brief_text: str) -> None:
    scope = scope_sources_to_brief(
        _findings(), brief_text=brief_text, company_name="Northwind", jd_text=JD_TEXT
    )

    assert scope.mode == "unscoped"
    assert scope.excluded == []
    assert HOMONYM_URL in scope.kept_urls


def test_no_grounded_record_falls_back_to_unscoped_rather_than_empty() -> None:
    scope = scope_sources_to_brief(
        _findings(),
        brief_text="# Northwind\n- Quarterly orchard yields rose sharply.\n",
        company_name="Northwind",
        jd_text=JD_TEXT,
    )

    assert scope.mode == "unscoped"
    assert len(scope.kept) == len(parse_evidence_records(_findings()))


def test_parse_legacy_findings_shape() -> None:
    blob = (
        "Northwind Appoints Imogen Castellane: Chief Revenue Officer named\n"
        f"{TARGET_URL}\n"
        "Untitled note without a link"
    )

    records = parse_evidence_records({"leadership_and_org": blob})

    assert records == [
        EvidenceRecord(
            "leadership_and_org",
            "Northwind Appoints Imogen Castellane: Chief Revenue Officer named",
            TARGET_URL,
        ),
        EvidenceRecord("leadership_and_org", "Untitled note without a link", ""),
    ]


def test_verified_external_sources_dedupes_by_url_and_carries_url() -> None:
    findings = _findings()
    findings["role_context"] = findings["leadership_and_org"]
    scope = scope_sources_to_brief(
        findings, brief_text=BRIEF_TEXT, company_name="Northwind", jd_text=JD_TEXT
    )

    entries = verified_external_sources(scope)

    assert sorted(e["url"] for e in entries) == sorted([TARGET_URL, TARGET_URL_2])
    assert all(HOMONYM_URL not in e["evidence"] for e in entries)


def test_c0_bundle_source_urls_exclude_homonyms_but_gate_counts_unchanged() -> None:
    engine = CompanyBriefEngine()
    common: dict[str, Any] = {
        "topic": "Northwind",
        "depth_profile": "COMPANY_BRIEF_STANDARD",
        "profile_cfg": {},
        "findings": _findings(),
        "jd_context": {"company_name": "Northwind", "content": JD_TEXT},
    }

    scoped = engine._build_c0_bundle(
        synthesis={"apps_rg_targeting_brief_markdown": BRIEF_TEXT}, **common
    )
    unscoped = engine._build_c0_bundle(synthesis={}, **common)

    scoped_sps = scoped["source_portfolio_summary"]
    assert set(scoped_sps["source_urls"]) == {TARGET_URL, TARGET_URL_2}
    assert scoped_sps["source_scope"]["mode"] == "brief_grounded"
    assert set(scoped_sps["source_scope"]["excluded_source_urls"]) == {HOMONYM_URL, HOMONYM_URL_2}
    unscoped_sps = unscoped["source_portfolio_summary"]
    assert HOMONYM_URL in unscoped_sps["source_urls"]
    assert unscoped_sps["source_scope"]["mode"] == "unscoped"
    assert scoped_sps["total_final_sources"] == unscoped_sps["total_final_sources"]


def test_engine_judge_payload_scopes_sources_and_carries_jd_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = CompanyBriefEngine()
    captured: list[dict[str, Any]] = []
    passing_card = MagicMock(
        passed=True,
        status="PASSED",
        llm_judge_executed=True,
        normalized_unit_score=1.0,
        failed_check_ids=(),
        preflight_failed_gates=(),
        profile_id="company_research_brief:targeting_brief_handoff",
    )
    passing_card.to_dict.return_value = {"passed": True}

    monkeypatch.setenv("APPS_RESEARCH_JUDGE_TRANSPORT", "ide_cli")
    monkeypatch.setattr(
        engine,
        "_resolve_jd_context",
        lambda _inp: {"company_name": "Northwind", "content": JD_TEXT},
    )
    monkeypatch.setattr(engine, "_run_research_v2", lambda **_kw: _findings())
    monkeypatch.setattr(engine, "_run_research_adaptive", lambda **_kw: _findings())
    monkeypatch.setattr(engine, "_load_jd_facets", lambda _anchor: [])
    monkeypatch.setattr(
        engine,
        "_synthesize",
        lambda **_kw: {
            "synthesis_template": "apps_rg_targeting_brief_synthesis_v1",
            "targeting_brief_disposition": "SEALED",
            "apps_rg_targeting_brief_markdown": BRIEF_TEXT,
            "apps_rg_targeting_brief_sidecar": {"company_name": "Northwind"},
        },
    )
    monkeypatch.setattr(engine, "_evaluate_c0_pa_gate", lambda **_kw: ("PASS", "", ""))
    monkeypatch.setattr(engine, "_targeting_c0_gate_allows_handoff", lambda **_kw: True)

    def _fake_ide_judge(**kwargs: Any) -> tuple[Any, Any]:
        captured.append(dict(kwargs["brief_payload"]))
        return MagicMock(passed=True), passing_card

    monkeypatch.setattr(
        "apps_research.engines.judges.v3_brief_judge.run_research_brief_ide_cli_judge",
        _fake_ide_judge,
    )
    monkeypatch.setattr(
        "apps_research.engines.company_brief_engine._emit_company_brief_marker",
        lambda **_kw: "",
    )

    brief = engine.execute({"topic": "Northwind", "depth": "standard"})

    payload = captured[0]
    assert set(payload["verified_source_urls"]) == {TARGET_URL, TARGET_URL_2}
    evidence_urls = {entry.get("url") for entry in payload["verified_external_sources"]}
    assert evidence_urls == {TARGET_URL, TARGET_URL_2}
    assert payload["verified_direct_sources"] == [{"kind": "job_description", "evidence": JD_TEXT}]
    assert not any(
        isinstance(value, str) and value == JD_TEXT for value in payload.values()
    ), "JD source text must not be a top-level string linted as authored brief text"
    lineage_urls = brief["_c0_bundle"]["source_portfolio_summary"]["source_urls"]
    assert HOMONYM_URL not in lineage_urls


def test_jd_source_does_not_trip_stage_a_preflight_on_authored_text() -> None:
    """A real JD (long, em-dashes) carried as a source must not fail the brief's Stage A lint."""
    from apps_research.engines.judges.v3_brief_judge import run_research_brief_preflight

    long_jd = " ".join([JD_TEXT.replace("You will", "You will \u2014 from day one \u2014")] * 40)
    payload = {
        "company_name": "Northwind",
        "targeting_brief_text": "# Northwind briefing\n- Imogen Castellane leads revenue.",
        "verified_external_sources": [{"family": "company_basics", "evidence": "x", "url": TARGET_URL}],
        "verified_direct_sources": [{"kind": "job_description", "evidence": long_jd}],
    }

    receipt = run_research_brief_preflight(payload)

    assert receipt.passed, receipt.failed_gates
    leaked = dict(payload, verified_job_description_source=long_jd)
    assert not run_research_brief_preflight(leaked).passed


FINTECH_JD = (
    "Northwind, a fintech company named a top employer, seeks a Chief Information Officer to lead "
    "data, security, and engineering for its lending platform."
)
FINTECH_BRIEF = (
    "# Northwind briefing\n"
    "- Industry recognition: Northwind was named to the 2026 World's Top Fintech Companies list.\n"
    "- Not to be confused with the Northwind human-rights advocacy group sharing the same name.\n"
)
RANKING_URL = "https://wire.example/northwind-world-top-fintech"


def test_shared_phrase_outside_jd_grounds_a_record_of_jd_vocabulary() -> None:
    """A ranking headline whose words are mostly JD vocabulary still supports the brief that
    quotes it; dropping it left the judge to veto a sourced claim as fabricated."""
    findings = {
        "company_basics": "\n\n".join(
            [
                _v2_chunk(
                    "Northwind Named One of Statista's World's Top Fintech Companies 2026",
                    "Source: Wire Example. (Article published Wed, 22 Jul 2026 07:00:00 GMT.) "
                    "Northwind Named One of Statista's World's Top Fintech Companies 2026 Wire Example",
                    RANKING_URL,
                ),
                _v2_chunk(
                    "Home - Northwind, changing the conversation on rights",
                    "Northwind (non-profit organization). Hard-hitting advocacy to stop human "
                    "rights abuses, migrant labour exploitation, and federation corruption.",
                    HOMONYM_URL,
                ),
            ]
        )
    }

    scope = scope_sources_to_brief(
        findings, brief_text=FINTECH_BRIEF, company_name="Northwind", jd_text=FINTECH_JD
    )

    assert RANKING_URL in scope.kept_urls
    assert HOMONYM_URL in scope.excluded_urls
    assert any(e.get("url") == RANKING_URL for e in verified_external_sources(scope))


def test_phrase_shared_only_through_the_jd_does_not_ground() -> None:
    echo = _v2_chunk(
        "Northwind lending platform festival",
        "Northwind lending platform festival celebrates folk music, pottery, and lanterns.",
        "https://festival.example/",
    )
    appointment = _v2_chunk(
        "Northwind Appoints Imogen Castellane Chief Revenue Officer",
        "Northwind Appoints Imogen Castellane Chief Revenue Officer",
        TARGET_URL,
    )
    brief = (
        "# Northwind briefing\n- Northwind runs a lending platform for small business.\n"
        "- Imogen Castellane was appointed chief revenue officer.\n"
    )
    jd = "Northwind is hiring to scale its lending platform."

    scope = scope_sources_to_brief(
        {"company_basics": echo, "leadership_and_org": appointment},
        brief_text=brief,
        company_name="Northwind",
        jd_text=jd,
    )

    assert scope.mode == "brief_grounded"
    assert "https://festival.example/" in scope.excluded_urls
    assert TARGET_URL in scope.kept_urls


def test_verified_external_sources_keeps_distinct_claims_sharing_one_url() -> None:
    from apps_research.engines.company_brief.source_provenance import (
        EvidenceRecord,
        SourceScope,
        verified_external_sources,
    )

    url = "https://newco.example/product"
    records = [
        EvidenceRecord("tech_stack_and_tools", "Agents need human approval", url),
        EvidenceRecord("tech_stack_and_tools", "Hosted on Azure in the EU", url),
        EvidenceRecord("tech_stack_and_tools", "Hosted on Azure in the EU", url),
    ]
    scope = SourceScope(mode="brief_grounded", kept=records)
    entries = verified_external_sources(scope)
    assert [e["evidence"] for e in entries] == ["Agents need human approval", "Hosted on Azure in the EU"]


def test_operator_briefing_lines_always_reach_the_judge_while_homonyms_still_leave() -> None:
    """A brief paraphrased the operator's cited services line too loosely for term overlap, so scoping
    dropped that line as off-entity and the judge failed the brief for a claim it never saw."""
    from apps_research.engines.company_brief.operator_briefing import operator_briefing_findings

    briefing = (
        "## Pricing and business model\n"
        "- Northwind offers AI transformation services (assessment, advisory, planning, implementation) "
        "via retainers and custom AI development. Source: https://northwind.example/company\n"
    )
    added, _receipt = operator_briefing_findings(
        briefing, families=["commercial_motion"], existing_findings={"commercial_motion": ""}
    )
    findings = {**_findings(), **added}
    brief = BRIEF_TEXT + "Northwind runs an AI transformation advisory and custom-development practice.\n"

    # As in the live job description, the role text itself speaks of AI transformation and development,
    # so only two of the line's distinctive terms overlap the paraphrase.
    jd = JD_TEXT + " You will drive AI transformation and product development."
    scope = scope_sources_to_brief(findings, brief_text=brief, company_name="Northwind", jd_text=jd)

    assert "https://northwind.example/company" in scope.kept_urls
    assert set(scope.excluded_urls) == {HOMONYM_URL, HOMONYM_URL_2}
    evidence = [e["evidence"] for e in verified_external_sources(scope)]
    assert any("AI transformation services" in e for e in evidence)
