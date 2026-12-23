"""A stated result reaches a writer or a judge only when the approved career sources hold it.

Run 48 published two Unify results that no base resume line or approved ledger claim held: faster
model-risk approval and audit readiness, and replayable execution "delivered" with audit-grade proof
across client deployments. Both came from the ``claim_outcome`` of a role-episode bundle. The operator
ruled that neither may be used. These tests build every section's writer prompt and judge packet from
today's career data with the production allocator, proof loader, prompt compilers and packet builders,
and find neither statement in any of them. Real graph, no model or network call.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from apps_rg.runtime.c0.allocation.contracts_and_validation import (
    ALLOCATION_PLAN_ENV,
    ALLOCATION_USAGE_LEDGER_ENV,
    SECTION_EVIDENCE_CONTRACTS_ENV,
    SECTION_SOURCE_PLANS_ENV,
)
from apps_rg.runtime.c0.allocation.orchestration import (
    build_whole_resume_graph_allocation,
    write_whole_resume_graph_allocation_bundle,
)
from apps_rg.runtime.c0.c0_fact_anchor import (
    build_judge_allowed_fact_packet,
    hydrate_judge_allowed_fact_packet_rows,
)
from apps_rg.runtime.c0.graph_skill_embedding_allocation import GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV
from apps_rg.runtime.c0.section_proof_loader import load_section_proof_for_lane
from apps_rg.runtime.internal.generated_lane_contract import GENERATED_LANES
from apps_rg.runtime.judges.executive_summary_judge_packet import enrich_allowed_fact_packet_for_judges
from apps_rg.runtime.model_free_preflight.prompt_replay import replay_lane_prompt
from apps_rg.runtime.model_free_preflight.transport_guard import guard_attempts, model_free_guard
from apps_rg.runtime.reasoning.CareerThesisAlignmentAgent import execute_career_thesis_alignment
from apps_rg.runtime.sections.competencies_judge_fact_packet import competencies_judge_fact_packet
from apps_rg.runtime.sections.headline_v2.evidence_firewall import build_headline_allowed_fact_packet
from apps_rg.runtime.sections.ibm_bullets.metric_repairs import ibm_bullets_judge_fact_packet
from apps_rg.runtime.sections.role_episode.judge_fact_packet import role_episode_judge_fact_packet

RGE_ROOT = Path(__file__).resolve().parents[4]
INVENTORY = RGE_ROOT / "src/apps_rg/fact_inventory"
BASE_RESUME = RGE_ROOT / "src/apps_rg/resume/base/amit_ayer_base_resume_v1.json"
LEDGER = (
    RGE_ROOT / "artifacts/apps_rg/fact_inventory/master_candidate_skills_fact_ledger_20260518T1100Z.json"
)
PLATFORM = "reb_unify_agentic_platform_architecture"
GOVERNANCE = "reb_unify_regulated_enterprise_ai_governance"
# Fragments of the two refused statements that no approved wording shares.
REFUSED = ("model-risk approval", "audit-grade proof bundles")
# The wording the operator held back on 12/22/2026, by row, for him to restore. Test-only reading:
# no writer, judge or allocator opens it.
HELD_RECORD = RGE_ROOT.parent / "config/governance/held_career_wording.json"
# Fragments of the held results that no approved wording shares.
HELD = (
    "120+ service dependencies",
    "18 architecture violation",
    "silent runtime regressions",
    "regulated data estates",
    "enterprise deal expansion",
    "technical validation cycles",
    "partner-led modernization pipeline",
    "fragmented ai pilots",
    "prototype-to-production delivery cycles",
    "converted fragmented pilots",
    "human-in-the-loop cost",
    "zero leakage",
    "manual technician review",
    "serial-number misreads",
    "asset-data corruption",
    "staff augmentation",
    "fixed-capacity",
    "ungrounded claim",
    "ungrounded executive recommendations",
    "live consulting operations",
    "enterprise carrier traction",
    "greenfield cloud",
    "measurable carrier modernization",
    "classified carrier workloads",
    "technical debt",
    "technical-debt",
    "reserved-instance optimization",
    "minimized cutover downtime",
    "control ownership matrices",
    "security sign-off",
    "security compliance artifacts",
    "enabling compliant insurer",
    "streamline carrier operations",
    "accelerated pricing decisions",
    "rto/rpo",
    "incident runbooks",
)
# Fragments of the Slalom figures and results one rewrite added to the ledger with no older source, then of
# older bundle wording with no source either. The operator held them all; each has a number (S1, S2, ...) in the record's ``operator_items``.
HELD_SLALOM = (
    "$3.5m",
    # The bare word stays allowed: two prompt rules name it as a label never to use.
    "scada grid",
    "scada/maximo",
    "scada telemetry",
    "grid-restoration",
    "call-center deflection",
    "calls from the call center",
    "outage self-service",
    "$25m",
    "$6.77m",
    "33 enterprise ai",
    "33 ai and analytics",
    "29 active",
    "co-delivery charters",
    "documentum",
    "volume-x-price",
    "break-even",
    "11 core",
    "off track",
    "citation accuracy",
    "abstention precision",
    "provenance coverage",
    "primary-field",
    "ocr accuracy",
    "full-plate",
    "maximo",
    "functional remediation",
    "50-user",
    "intelligence portal",
    "lost afterward",
    "3,500+",
    "576 workstreams",
    "currentness accuracy",
    "review bottlenecks",
    "silent data corruption",
    "orphan-node",
    "38 fail-closed",
    "sidecar agents",
    "engineering turnaround",
    "delivery turnaround",
    "silent governance drift",
    "zero-drift governance",
    "zero governance drift",
    "eliminated silent drift",
    "lower inference cost",
    # Older bundle wording that no base resume line or ledger claim states (S33 onward, and S24).
    "99% policy-gate",
    "accelerated prototype-to-production",
    "client delivery cycle time",
    "frontier model capabilities",
    "advanced reasoning solution patterns",
    "firm-wide practice leadership",
    "capability roadmaps",
    "ai practice pipeline",
    "ai adoption rate",
    "regulated client workloads",
    "regulated client analytics",
    "auditability in regulated environments",
    "regulated enterprise advisory",
    "regulated data governance",
    "data quality guardrails",
    "high-risk business decisions",
    "safety-critical agent",
    "mission-critical data estates",
    "enterprise lakehouse and",
    "agentic control-plane operating model",
    "forward-deployed multi-agent",
    "cost governance, and model routing",
    "evaluation feedback across enterprise ai deployments",
    "sandboxed tool execution and egress",
    "t&m nte",
    "utility generation sites",
    "across client programs",
    "enterprise leadership teams",
    "audio and document ingestion",
    "client verification frameworks",
    "audit-ready decision logs",
    "structured prompt compilation and",
    "5,750",
    "partner rebates",
    "$2.4m anthropic",
    "$2,376k",
    "claude code",
    "claude managed agents",
    "human handoffs",
    "openai codex",
    "openai frontier",
    "notebooklm",
    "model armor",
)
_ROLE = "Chief AI Officer"
_JD = (
    "Chief AI Officer. Own the enterprise agentic AI platform and its engineering roadmap. Lead AI governance, "
    "model risk, audit readiness and regulatory compliance for banking and insurance. Build multi-agent "
    "orchestration with replayable, auditable execution, and lead engineering teams."
)


def _refused_in(text: str) -> list[str]:
    return [phrase for phrase in (*REFUSED, *HELD, *HELD_SLALOM) if phrase in text.lower()]


def _plain(value: Any) -> Any:
    def _default(item: Any) -> Any:
        return sorted(item) if isinstance(item, (set, frozenset)) else str(item)

    return json.loads(json.dumps(value, default=_default))


@pytest.fixture(scope="module")
def section_inputs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, dict[str, str]]]:
    """Each section's writer prompt and judge packet, built from one real whole-resume allocation."""
    run_dir = tmp_path_factory.mktemp("outcome_authority") / "full_resume_outcome_authority"
    args = SimpleNamespace(
        jd_text=_JD, briefing=_JD, target_company="Example Co", target_title=_ROLE, target_role=_ROLE, base_resume_ref=""
    )
    out: dict[str, dict[str, str]] = {}
    with model_free_guard() as guard, pytest.MonkeyPatch.context() as patch:
        bundle = build_whole_resume_graph_allocation(
            repo_root=RGE_ROOT, target_role=_ROLE, jd_text=_JD, briefing_text=_JD
        )
        allocation_dir = run_dir / "modular_r4" / "resume_graph_allocation"
        refs = write_whole_resume_graph_allocation_bundle(bundle, output_dir=allocation_dir)
        # The career plan every writer prompt quotes, built from the bundle themes as a live run builds it.
        career_plan = asdict(
            execute_career_thesis_alignment(
                allocation_dir,
                target_company="Example Co",
                target_role=_ROLE,
                c0_evidence_items=bundle["allocation_plan"]["assignments"],
                job_description_text=_JD,
                mandate_route=bundle["allocation_plan"].get("mandate_route"),
            )
        )
        patch.setenv(ALLOCATION_PLAN_ENV, refs["allocation_plan"])
        patch.setenv(ALLOCATION_USAGE_LEDGER_ENV, refs["usage_ledger"])
        patch.setenv(SECTION_EVIDENCE_CONTRACTS_ENV, refs["section_final_evidence_contracts"])
        patch.setenv(SECTION_SOURCE_PLANS_ENV, refs["section_plans"])
        patch.delenv(GRAPH_SKILL_EMBEDDING_ALLOWLISTS_ENV, raising=False)
        for section in GENERATED_LANES:
            pool, *_ = load_section_proof_for_lane(section_id=section, args=args, repo_root=RGE_ROOT)
            out[section] = {
                "writer": _writer_prompt(section, pool, run_dir, tmp_path_factory, career_plan),
                "judge": json.dumps(_judge_packet(section, pool), default=str),
            }
        assert sum(guard_attempts(guard).values()) == 0
    yield out


def _writer_prompt(
    section: str, pool: Any, run_dir: Path, tmp: pytest.TempPathFactory, career_plan: dict[str, Any]
) -> str:
    plan = _plain(pool.selected_fact_plan)
    metadata = {**_plain(pool.proof_pool_metadata), "frozen_allocation_materialized": True}
    allowed = sorted(pool.allowed_fact_ids)
    payload = {
        **metadata,
        "run_id": "outcome-authority",
        "section_id": section,
        "target_company": "Example Co",
        "target_title": _ROLE,
        "target_role": _ROLE,
        "jd_text": _JD,
        "briefing": _JD,
        "selected_fact_plan": plan,
        "selected_graph_evidence_plan": plan,
        "allowed_fact_ids": allowed,
        "allowed_graph_evidence_ids": allowed,
        "proof_pool_metadata": metadata,
        "career_thesis_plan": career_plan,
        # The bridge the lane reads its bundles through; a live lane composes it from the same pool.
        "section_fec_bridge": {
            "route_contract_ref": "test:outcome-authority",
            "pa_proof_authority_metadata": metadata,
        },
    }
    for employer in ("unify", "ibm", "slalom", "insurtech"):
        payload[f"{employer}_header"] = {
            "employer": employer,
            "title": "Title",
            "location": "City, ST",
            "start_date": "2020-01",
            "end_date": "2021-01",
            "is_current": False,
            "fact_id": f"exp_{employer}_001",
        }
    lane_dir = run_dir / "lanes" / section
    lane_dir.mkdir(parents=True)
    files = {"runtime_payload.json": payload, "selected_fact_plan.json": plan}
    for employer in ("unify", "ibm"):
        files[f"companion_{employer}_bullets_context.json"] = {"text": "- a finished bullet"}
    for name, content in files.items():
        (lane_dir / name).write_text(json.dumps(content, default=str), encoding="utf-8")
    (lane_dir / "companion_generated_sections.txt").write_text("(none)\n", encoding="utf-8")
    return replay_lane_prompt(section, lane_dir, tmp.mktemp(section)).compiled_text


def _judge_packet(section: str, pool: Any) -> Any:
    plan = _plain(pool.selected_fact_plan)
    facts = plan["facts"]
    allowed = sorted(pool.allowed_fact_ids)
    metadata = _plain(pool.proof_pool_metadata)
    if section == "competencies":
        return competencies_judge_fact_packet(
            plan_facts=facts, allowed_fact_ids=allowed, proof_pool_metadata=metadata
        )
    if section == "headline":
        return build_headline_allowed_fact_packet(
            selected_fact_plan=plan,
            proof_pool_ref="",
            proof_pool_digest="",
            allowed_fact_ids=allowed,
            proof_pool_metadata=metadata,
        )
    if section == "executive_summary":
        return enrich_allowed_fact_packet_for_judges(facts, allowed)
    if section == "ibm_bullets":
        return ibm_bullets_judge_fact_packet(ibm_facts=facts, ibm_header={})
    if section in {"unify_bullets", "unify_narrative", "ibm_narrative"}:
        return build_judge_allowed_fact_packet(facts=facts, allowed_fact_ids=allowed)
    return role_episode_judge_fact_packet(plan, allowed)


@pytest.mark.parametrize("section", GENERATED_LANES)
@pytest.mark.parametrize("reader", ("writer", "judge"))
def test_no_section_shows_a_refused_or_held_statement(
    section_inputs: dict[str, dict[str, str]], section: str, reader: str
) -> None:
    text = section_inputs[section][reader]
    if reader == "writer":  # every writer but the summary's quotes the career plan
        assert ("CAREER_THESIS_GUIDANCE" in text) is (section != "executive_summary")
    assert "reb_" in text, "the section carries its bundle evidence, so the check is not vacuous"
    assert _refused_in(text) == []


@pytest.mark.parametrize("bundle_id", (PLATFORM, GOVERNANCE))
def test_the_refused_bundles_hydrate_clean_for_any_job(bundle_id: str) -> None:
    """Every section fills missing evidence rows from the inventory, whichever bundles a job selects."""
    rows = hydrate_judge_allowed_fact_packet_rows(existing_facts=[], target_ids=[bundle_id], repo_root=RGE_ROOT)
    assert [row["fact_id"] for row in rows] == [bundle_id]
    assert _refused_in(json.dumps(rows)) == []


def _held_rows() -> list[dict[str, str]]:
    return json.loads(HELD_RECORD.read_text(encoding="utf-8"))["rows"]


def _owners(value: Any, owner_id: str) -> Iterator[dict[str, Any]]:
    """Every object the file keeps under ``owner_id``: as a key's value, or carrying it as an identifier."""
    if isinstance(value, dict):
        if any(value.get(k) == owner_id for k in _ID_KEYS):
            yield value
        for key, item in value.items():
            if key == "approved_metric_outcome_ids" and isinstance(item, dict) and owner_id in item:
                yield {key: item[owner_id]}
            elif key == owner_id and isinstance(item, dict):
                yield item
            else:
                yield from _owners(item, owner_id)
    elif isinstance(value, list):
        for item in value:
            yield from _owners(item, owner_id)


_ID_KEYS = ("role_episode_bundle_id", "candidate_fact_id", "metric_outcome_id", "skill_id", "node_id", "id")


def test_the_slalom_facts_are_the_text_the_operator_went_back_to() -> None:
    """No rewritten claim is left as the ledger's text, and each held figure keeps its number."""
    ledger = {f["candidate_fact_id"]: f for f in json.loads(LEDGER.read_text(encoding="utf-8"))["candidate_facts"]}
    held = [row for row in _held_rows() if row["employer"] == "slalom" and row["id"] in ledger]
    assert {(r["id"], r["field"]) for r in held} == {
        (f"fact_slalom_{n:03d}", field)
        for n in (1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12)
        for field in ("claim_text", "proof_text", "metric_values")
    }
    assert all(ledger[r["id"]][r["field"]] == r["text_in_use"] for r in held)
    slalom = [f for k, f in ledger.items() if k.startswith("fact_slalom_")]
    assert _refused_in(json.dumps(slalom)) == []
    numbers = {n for row in _held_rows() for n in row.get("operator_items", ())}
    assert numbers == {f"S{n}" for n in range(1, 54)}


def test_the_held_record_keeps_every_row_and_matches_the_career_data() -> None:
    """The operator restores a row by putting ``held_text`` back; the record then drops that row."""
    outcomes = [row for row in _held_rows() if row["field"] == "claim_outcome"]
    assert len(outcomes) == 27
    docs: dict[Path, Any] = {}
    for row in _held_rows():
        home = RGE_ROOT.parent / row["file"] if "file" in row else INVENTORY / f"{row['employer']}_role_episode_bundles.json"
        if home not in docs:
            docs[home] = json.loads(home.read_text(encoding="utf-8"))
        field, _, index = row["field"].rstrip("]").partition("[")
        values = [
            node[field][int(index)] if index else node[field]
            for node in _owners(docs[home], row["id"])
            if field in node
        ]
        assert row["text_in_use"] in values, row["id"]
        assert row["held_text"] not in values and row["held_text"] != row["text_in_use"]


def test_held_wording_reaches_no_reader_for_any_job() -> None:
    """The prompts above cover one job; every held bundle, whichever job selects it, hydrates clean."""
    ids = sorted({row["id"] for row in _held_rows() if row["id"].startswith("reb_")})
    rows = hydrate_judge_allowed_fact_packet_rows(existing_facts=[], target_ids=ids, repo_root=RGE_ROOT)
    assert sorted(row["fact_id"] for row in rows) == ids
    assert _refused_in(json.dumps(rows)) == []
    for employer in ("unify", "slalom", "insurtech"):
        doc = json.loads((INVENTORY / f"{employer}_role_episode_bundles.json").read_text(encoding="utf-8"))
        approved_nodes = [n for n in doc["metric_outcome_nodes"].values() if n.get("approved") is not False]
        # A bundle's ``metric_candidates`` are themselves held rows waiting for a source; none is evidence.
        bundles = [{k: v for k, v in b.items() if k != "metric_candidates"} for b in doc["bundles"]]
        assert _refused_in(json.dumps([bundles, approved_nodes])) == []


def test_no_production_code_reads_the_held_record() -> None:
    readers = [
        path
        for path in (RGE_ROOT / "src").rglob("*.py")
        if HELD_RECORD.name in path.read_text(encoding="utf-8")
    ]
    assert readers == []


def _bundles(employer: str) -> dict[str, dict[str, Any]]:
    doc = json.loads((INVENTORY / f"{employer}_role_episode_bundles.json").read_text(encoding="utf-8"))
    return {row["role_episode_bundle_id"]: row for row in doc["bundles"]}


@pytest.mark.parametrize(
    ("bundle_id", "fact_id"),
    ((PLATFORM, "fact_engineering_platform_001"), (GOVERNANCE, "fact_governance_002")),
)
def test_the_replaced_outcome_is_the_bundles_own_approved_claim(bundle_id: str, fact_id: str) -> None:
    claims = {
        row["candidate_fact_id"]: row["claim_text"]
        for row in json.loads(LEDGER.read_text(encoding="utf-8"))["candidate_facts"]
    }
    bundle = _bundles("unify")[bundle_id]
    assert fact_id in bundle["linked_source_fact_ids"]
    assert bundle["claim_outcome"] == claims[fact_id]


# Outcomes worded differently from every approved claim and base resume line on 12/22/2026, by the
# SHA-256 prefix of their text. They wait for the operator's decision and are not approved by being
# listed. The list only shrinks: a new or reworded outcome uses approved wording word for word.
_WAITING_FOR_A_DECISION = {
    "reb_early_career_actuarial_pricing_reserving": "ee6098ea20b8",
    "reb_early_career_derivatives_greeks_hedging": "33248c5a363f",
    "reb_early_career_stochastic_capital_hpc": "26fe8f1aee33",
    "reb_early_career_credentials_quantitative_pedigree": "1f754f9c51ba",
    "reb_ey_regulatory_analytics_modernization": "72113aad1214",
    "reb_ey_capital_optimization_solvency": "72113aad1214",
    "reb_ey_ccar_capital_liquidity_stress_testing": "72113aad1214",
    "reb_ey_insurance_core_modernization": "72113aad1214",
    "reb_ey_erm_risk_governance": "72113aad1214",
    "reb_ibm_aws_modernization_architecture": "a5496bef4bf5",
    "reb_ibm_cognitive_business_decision_support": "c859f10c1fa9",
    "reb_ibm_presales_solution_engineering": "a63b2f404f64",
    "reb_ibm_offering_accelerator_management": "9e843f5c3839",
    "reb_ibm_revenue_sales_target_execution": "b987a21ba988",
    "reb_ibm_nlp_ml_decision_support": "580d61febde6",
    "reb_ibm_data_modeling_bi_decision_support": "2cf021c8b85a",
    "reb_ibm_customer_success_value_realization": "434ecb007a77",
    "reb_ibm_aws_alliance_partner_cosell_gtm": "36115682af50",
    "reb_ibm_devsecops_release_resilience": "19c00eb4b4da",
    "reb_unify_production_adoption_lifecycle": "2f32b042e580",
    "reb_unify_platform_commercialization_leadership": "378df4aacc0e",
    "reb_unify_enterprise_adoption_revenue": "77773109d628",
}


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def test_no_new_outcome_enters_without_approved_wording() -> None:
    """Both refused statements entered as outcome text that no approved source held."""
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))["candidate_facts"]
    approved = [row["claim_text"] for row in ledger]
    approved += _strings(json.loads(BASE_RESUME.read_text(encoding="utf-8")))
    unapproved = {
        bundle["role_episode_bundle_id"]: hashlib.sha256(outcome.encode("utf-8")).hexdigest()[:12]
        for path in sorted(INVENTORY.glob("*_role_episode_bundles.json"))
        for bundle in json.loads(path.read_text(encoding="utf-8"))["bundles"]
        if (outcome := bundle["claim_outcome"].strip()) and not any(outcome in text for text in approved)
    }
    assert unapproved == _WAITING_FOR_A_DECISION
