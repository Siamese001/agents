"""
True end-to-end governed runner — apps_research.

Lane trace (all substrates real; graceful degradation where store absent):

  ResearchRequest
    ↓ L1 query_planner.decompose_query(topic)         [intent decomposition → sub-queries]
    ↓ L0 AgenticRouter.route(topic)                   [route switching → research_assembly]
    ↓ C0 HybridSearchEngine.search()                  [grounded retrieval — degrades gracefully]
         EvidenceShaper.shape()                        [evidence shaping → EvidenceBundle]
    ↓ L2 authorize_and_execute()                      [chokepoint — guardrail + safety plane]
    ↓ evaluate_and_emit(bundle, ctx)                  [L5 exit gate + BUS T + L6 shadow eval]
      → ExitControlGate.evaluate()                    [L5]
      → emit_bundle_telemetry()                       [BUS T — EvidenceMetrics sealed]
      → ingest_eval_packet()                          [L6 — AsyncEvalPacket queued]
    ↓ GovernedE2ERunRecord (frozen)

No bypass.  No new packages.  No router redesign.  No collection rebuilds.
Common L1→L0→C0→L2→L5+L6 pipeline lives in GovernedAppRunner (apps_shared).
This module configures the runner for apps_research and translates the shared
GovernedAppRunRecord into the app-specific GovernedE2ERunRecord.
"""

from __future__ import annotations

import dataclasses
import uuid
from dataclasses import dataclass
from typing import Any

from apps_research.integrations.governed_app_runner import (
    GovernedAppRunner,
    GovernedAppRunRecord,
    build_app_record,
)

from apps_rg.runtime.apps_runtime_compat import (
    traces_execute,
)
from apps_research.types.research_types import ResearchRequest

_COMPANY_BRIEF_TEXT_KEYS = (
    "company_brief_text",
    "apps_rg_targeting_brief_text",
    "apps_rg_targeting_brief_markdown",
)


def _mapping_from(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump()
        if isinstance(dumped, dict):
            return dumped
    return {}


def _find_company_brief_mapping(value: Any, *, _depth: int = 0) -> dict[str, Any]:
    """Find the company brief payload even when a hop stage nests it."""
    if _depth > 5:
        return {}

    mapping = _mapping_from(value)
    if mapping:
        nested = _mapping_from(mapping.get("company_brief"))
        if nested:
            return nested
        if any(str(mapping.get(key) or "").strip() for key in _COMPANY_BRIEF_TEXT_KEYS):
            return mapping
        if isinstance(mapping.get("apps_rg_targeting_brief_sidecar"), dict):
            return mapping
        for child in mapping.values():
            found = _find_company_brief_mapping(child, _depth=_depth + 1)
            if found:
                return found
        return {}

    if isinstance(value, (list, tuple)):
        for child in value:
            found = _find_company_brief_mapping(child, _depth=_depth + 1)
            if found:
                return found
    return {}


# ---------------------------------------------------------------------------
# App-specific stage output types (kept for backward compatibility)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResearchPlanOutput:
    """L1 stage output: sub-queries derived from the research topic."""

    sub_queries: tuple[str, ...]
    planner: str = "query_planner"
    fallback_used: bool = False


@dataclass(frozen=True)
class L0RouteDecision:
    """L0 stage output: intent classification and routing target."""

    intent: str
    target_name: str
    confidence: float
    router: str = "AgenticRouter"
    fallback_used: bool = False


@dataclass(frozen=True)
class GovernedE2ERunRecord:
    """Sealed record of one true end-to-end governed run.

    Fields
    ------
    run_id:           Correlation key (= ResearchRequest.trace_id or generated UUID).
    topic:            Research topic.
    l1_sub_queries:   Sub-queries produced by L1 query_planner.
    l1_fallback:      True when L1 gracefully fell back to the original topic.
    l0_intent:        Intent label assigned by L0 router.
    l0_target:        Routing target chosen by L0 router.
    l0_confidence:    L0 routing confidence (0.0–1.0).
    l0_fallback:      True when L0 gracefully fell back.
    c0_raw_count:     Chunks from real retrieval (0 when ChromaDB/sparse index absent).
    c0_shaped_count:  Chunks after EvidenceShaper.shape() (incl. any injected chunks).
    c0_collection:    ChromaDB collection queried.
    disposition:      WeakSupportDisposition.value — proceed / refine / abstain / escalate.
    gate_disposition: ExitDisposition.value — allow_response / deny_return / …
    grounded:         True when gate result reports grounded_replayable=True.
    citation_count:   Citation anchors built from the shaped bundle.
    support_coverage: Share of the brief's required topics that its own evidence covers; a record
        without such a brief has kept pages over planned topics (0.0 when no results).
    l6_ingested:      True when L6 ingest_eval_packet() was invoked successfully.
    error:            "" on success; aggregated phase-error message on failure.
    l2_executed:      True when authorize_and_execute() ran without error.

    Per-phase error fields (W1 hardening — ADG G1)
    ----------------------------------------------
    l1_error / l0_error / c0_error / l2_error / l5_error / l6_error / hitl_error:
        Empty on success; exception message on failure. Surfacing per-phase
        identity replaces the prior whole-pipeline broad catch in the substrate.
    """

    run_id: str
    topic: str
    l1_sub_queries: tuple[str, ...]
    l1_fallback: bool
    l0_intent: str
    l0_target: str
    l0_confidence: float
    l0_fallback: bool
    c0_raw_count: int
    c0_shaped_count: int
    c0_collection: str
    disposition: str
    gate_disposition: str
    grounded: bool
    citation_count: int
    support_coverage: float
    l6_ingested: bool
    error: str
    l2_executed: bool = False
    # ── Per-phase errors (W1 hardening — default "" preserves back-compat) ──
    l1_error: str = ""
    l0_error: str = ""
    c0_error: str = ""
    l2_error: str = ""
    l5_error: str = ""
    l6_error: str = ""
    hitl_error: str = ""
    # ── Inner pipeline checkpoints (Wave 5 — plan apps-hop-substrate-four-apps-b4a2c9) ──
    # Populated by ResearchHopOrchestrator after the outer substrate run.
    # Shape: tuple of dicts with keys stage_id/stage_name/status/duration_ms/error.
    # Default empty tuple preserves back-compat for callers that existed
    # before the inner pipeline was wired in (apps-hop-substrate-four-apps-b4a2c9).
    hop_checkpoints: tuple[dict, ...] = ()
    hop_terminal_error: str = ""
    # ── FEC v1.1 fields (apps-research-spine-deferred-followup-9c3e1a P1.1) ──
    # Populated from the inner hop pipeline when company_brief engine attaches
    # _depth_profile and _c0_bundle to the brief output.
    research_depth_profile: str = ""
    fec_run_context: dict = dataclasses.field(default_factory=dict)
    # ── L4 durable write path (apps-research-deferred-scope-b7e3d2 W3 / DS-3) ──
    # commit_receipt_ref from DurableWriteGateway.commit() after the run.
    # "PENDING" when the commit was never attempted (degraded path).
    # "BLOCKED" when UWG rejected the commit.
    # "COMMIT_FAILED" when the commit raised unexpectedly.
    l4_brief_committed: str = "PENDING"
    # Bridge-facing evidence lineage (AppsResearchBridge._translate reads this).
    evidence_items: tuple[Any, ...] = ()
    confidence_score: float = 0.0
    company_brief_text: str = ""
    # U0 ingress authority proof.  The shared spine handoff attaches the exact
    # receipt before returning this otherwise-frozen producer record.
    apps_research_u0_receipt: dict[str, Any] = dataclasses.field(default_factory=dict)
    apps_research_u0_receipt_digest: str = ""


# ---------------------------------------------------------------------------
# GovernedResearchRun — subclass of GovernedAppRunner
# ---------------------------------------------------------------------------


def _company_brief_text_from_fec(fec_ctx: dict[str, Any]) -> str:
    """Extract apps_rg targeting brief markdown from hop FEC context when present."""
    brief = _find_company_brief_mapping(fec_ctx)
    for key in _COMPANY_BRIEF_TEXT_KEYS:
        text = str(brief.get(key) or "").strip()
        if text:
            return text
    return ""


class GovernedResearchRun(GovernedAppRunner):
    """True E2E governed runner for apps_research.

    Configures the shared GovernedAppRunner for research artifact assembly
    and translates GovernedAppRunRecord → GovernedE2ERunRecord.

    Usage::

        runner = GovernedResearchRun(collection="process_docs")

        # Degraded path — real retrieval; degrades gracefully without ChromaDB
        rec = runner.run_governed_e2e(request)

        # Happy-path demonstration — inject well-formed HybridSearchResult chunks
        rec = runner.run_governed_e2e(request, inject_chunks=[...])

    ``inject_chunks`` are appended to the real (possibly empty) retrieval result
    BEFORE EvidenceShaper.shape() runs.  The C0 shaping pipeline is always real;
    only the source of raw chunks differs between happy and degraded paths.
    """

    APP_NAME = "apps_research"
    CAPABILITY_TOKEN = "apps_research.governed_e2e.v1"
    ROUTING_TARGET = "research_assembly"
    ROUTING_KEYWORDS = [
        "research",
        "analysis",
        "study",
        "compare",
        "trend",
        "governance",
        "agentic",
        "ai",
    ]

    def __init__(self, collection: str = "process_docs") -> None:
        super().__init__(collection=collection)
        self._last_c0_bundle: Any | None = None

    def _c0_retrieve(
        self,
        query: str,
        *,
        inject_chunks: list[Any] | None = None,
    ) -> tuple[int, Any]:
        """C0 retrieve with bundle capture for bridge evidence translation."""
        raw_count, bundle = super()._c0_retrieve(query, inject_chunks=inject_chunks)
        self._last_c0_bundle = bundle
        return raw_count, bundle

    @traces_execute(layer="L3_ORCHESTRATION")
    def run_governed_e2e(
        self,
        request: ResearchRequest,
        *,
        inject_chunks: list[Any] | None = None,
    ) -> GovernedE2ERunRecord:
        """Run one governed end-to-end research pass.  Returns a frozen sealed record.

        A job with a frozen research brief that recorded both judge passes reuses it: no substrate
        search, no hop pipeline (retrieval, generation, judges). A job whose frozen entry cannot be
        reused fails closed before any retrieval (see :meth:`_frozen_brief_record`).
        """
        run_id = request.trace_id or str(uuid.uuid4())
        record = self._frozen_brief_record(request, run_id=run_id)
        if record is None:
            record = self._fresh_record(request, run_id=run_id, inject_chunks=inject_chunks)
        return self._commit_and_trace(record)

    def _frozen_brief_record(
        self,
        request: ResearchRequest,
        *,
        run_id: str,
    ) -> GovernedE2ERunRecord | None:
        """The record of a run that reuses its job's frozen brief, or ``None`` to research afresh.

        The reused record carries the frozen sealed text, the frozen handoff sidecar and grounding,
        and the reuse record citing both frozen judge verdicts; it has no retrieval of its own
        (``c0_raw_count`` 0, ``c0_collection`` ``frozen_research_brief``). An entry that exists but
        cannot be reused (no recorded judge pass, tampered, no longer sealing) yields a blocked
        record with ``hop_terminal_error`` set and no brief text: never a silent skip or re-judge.
        """
        from apps_research.engines.company_brief.frozen_brief import FrozenBriefError  # noqa: PLC0415
        from apps_research.engines.company_brief.frozen_reuse import (  # noqa: PLC0415
            REUSE_C0_COLLECTION,
            REUSE_GATE_DISPOSITION,
            frozen_brief_reuse_for_request,
        )
        from apps_research.engines.query_decomposer import _resolve_depth_profile  # noqa: PLC0415
        from apps_research.integrations.evidence_lineage import evidence_from_company_brief  # noqa: PLC0415

        jd_context = dict(getattr(request, "jd_context", {}) or {})
        company = str(jd_context.get("company_name") or "").strip() or str(request.topic or "").strip()
        depth_profile = _resolve_depth_profile(str(getattr(request, "depth_profile", "") or "standard"))
        try:
            reuse = frozen_brief_reuse_for_request(
                topic=company,
                jd_context=jd_context,
                depth_profile=depth_profile,
            )
            blocked_reason = ""
        except FrozenBriefError as exc:
            reuse = None
            blocked_reason = f"frozen_research_brief_unusable: {exc}"
        if reuse is None and not blocked_reason:
            return None
        route = self._l0_route(request.topic)
        # No retrieval plan runs for a frozen brief: it has no retrieval of its own.
        common: dict[str, Any] = {
            "run_id": run_id,
            "topic": request.topic,
            "l1_sub_queries": (),
            "l1_fallback": False,
            "l0_intent": route.intent,
            "l0_target": route.target_name,
            "l0_confidence": route.confidence,
            "l0_fallback": route.fallback_used,
            "c0_raw_count": 0,
            "c0_shaped_count": 0,
            "c0_collection": REUSE_C0_COLLECTION,
            "l6_ingested": False,
            "l2_executed": False,
            "l0_error": route.error,
            "research_depth_profile": depth_profile,
        }
        if reuse is None:
            return GovernedE2ERunRecord(
                **common,
                disposition="abstain",
                gate_disposition="abstain_frozen_brief_unusable",
                grounded=False,
                citation_count=0,
                support_coverage=0.0,
                error=blocked_reason,
                hop_terminal_error=blocked_reason,
                fec_run_context={"research_depth_profile": depth_profile},
            )
        grounding = reuse.grounding
        support = float(grounding.get("support_coverage") or 0.0)
        fec_context: dict[str, Any] = {
            "company_brief": reuse.company_brief,
            "research_depth_profile": depth_profile,
            "c0_bundle": reuse.company_brief["_c0_bundle"],
            "frozen_brief_reuse": reuse.reuse,
        }
        if reuse.company_brief.get("_jd_context"):
            fec_context["jd_context"] = reuse.company_brief["_jd_context"]
        return GovernedE2ERunRecord(
            **common,
            disposition="proceed",
            gate_disposition=REUSE_GATE_DISPOSITION,
            # Grounded by the frozen run's sources, which both judges saw; cited, not re-fetched.
            grounded=True,
            citation_count=len(reuse.source_urls),
            support_coverage=support,
            error="",
            hop_checkpoints=(
                {
                    "stage_id": "frozen_brief_reuse",
                    "stage_name": "frozen_research_brief_reuse",
                    "status": "PASS",
                    "duration_ms": 0.0,
                    "error": "",
                },
            ),
            hop_terminal_error="",
            fec_run_context=fec_context,
            evidence_items=evidence_from_company_brief(reuse.company_brief, default_confidence=support),
            confidence_score=float(grounding.get("confidence_score") or 0.0),
            company_brief_text=reuse.brief_text,
        )

    def _fresh_record(
        self,
        request: ResearchRequest,
        *,
        run_id: str,
        inject_chunks: list[Any] | None,
    ) -> GovernedE2ERunRecord:
        """Research afresh: substrate search, then the hop pipeline (retrieval, generation, judges)."""
        core: GovernedAppRunRecord = self.run_governed_core(
            query=request.topic,
            depth_profile=request.depth_profile,
            jd_context=request.jd_context,
            run_id=run_id,
            inject_chunks=inject_chunks,
        )

        # ── Inner pipeline checkpoints (Wave 5 — plan apps-hop-substrate-four-apps-b4a2c9) ──
        # Run the 3-stage apps_research inner pipeline after the substrate returns.
        # Isolated helper so inner pipeline failures cannot take down substrate
        # record assembly — mirror of apps_lic Wave 2.5 posture.
        hop_payload = self._run_hop_pipeline(
            request=request,
            run_id=run_id,
            trace_id=request.trace_id or "",
        )

        # W5: build_app_record handles all substrate fields automatically.
        # apps_research renames `query` -> `topic`; everything else is name-matched.
        fec_ctx = hop_payload.get("fec_context", {})
        from apps_research.integrations.evidence_lineage import (  # noqa: PLC0415
            company_brief_coverage,
            materialize_research_evidence,
        )

        hop_terminal_error = str(hop_payload.get("terminal_error") or "").strip()
        company_brief = _find_company_brief_mapping(fec_ctx)
        # The substrate search asks for the bare topic and keeps a few pages; the brief rests on its own
        # retrieval. When a brief states its coverage, the record reports that and not the page count.
        brief_coverage = company_brief_coverage(company_brief)
        support = float(core.support_coverage or 0.0) if brief_coverage is None else brief_coverage
        evidence_items = materialize_research_evidence(
            bundle=self._last_c0_bundle,
            request=request,
            support_coverage=support,
            company_brief=company_brief,
        )
        if brief_coverage is None:
            grounded = bool(core.grounded and (core.c0_raw_count > 0 or evidence_items) and not hop_terminal_error)
            effective_support = support if grounded or core.c0_raw_count else 0.0
            best_item = max((getattr(item, "confidence", 0.0) for item in evidence_items), default=0.0)
            effective_confidence = float(max(support, best_item)) if grounded or evidence_items else 0.0
            effective_disposition = "proceed" if grounded and core.disposition == "proceed" else "abstain"
            effective_gate_disp = (
                core.gate_disposition
                if grounded or "abstain" in core.gate_disposition
                else "abstain_ungrounded_research"
            )
        else:
            grounded = bool(support > 0.0 and evidence_items and not hop_terminal_error)
            effective_support = effective_confidence = support if grounded else 0.0
            effective_disposition = "proceed" if grounded else "abstain"
            effective_gate_disp = "allow_response" if grounded else "abstain_ungrounded_research"
        company_brief_text = _company_brief_text_from_fec(fec_ctx)
        record = build_app_record(
            GovernedE2ERunRecord, core,
            aliases={"topic": "query"},
            grounded=grounded,
            support_coverage=effective_support,
            disposition=effective_disposition,
            gate_disposition=effective_gate_disp,
            hop_checkpoints=hop_payload["checkpoints"],
            hop_terminal_error=hop_terminal_error,
            research_depth_profile=fec_ctx.get("research_depth_profile"),
            fec_run_context=fec_ctx,
            evidence_items=evidence_items,
            confidence_score=effective_confidence,
            company_brief_text=company_brief_text,
        )
        return record

    def _commit_and_trace(self, record: GovernedE2ERunRecord) -> GovernedE2ERunRecord:
        """Commit the provenance record (L4, best effort) and emit the post-run trace."""
        # ── L4 durable write path (DS-3) — fail-soft ──────────────────────────
        # Commit a provenance record through UWG.  Import is lazy so that the
        # substrate path is never broken by import-time failures in the writer.
        try:
            from apps_research.integrations.research_brief_uwg_writer import (  # noqa: PLC0415
                commit_brief_record,
            )

            brief = commit_brief_record(record)
            # Return a new frozen record with the commit receipt attached.
            import dataclasses as _dc  # noqa: PLC0415
            record = _dc.replace(record, l4_brief_committed=brief.commit_receipt_ref)
        except (ImportError, AttributeError, TypeError, ValueError, RuntimeError):  # guardian: allow-log-and-swallow -- L4 UWG write is best-effort provenance; research pipeline must never break
            import logging as _logging  # noqa: PLC0415
            _logging.getLogger(__name__).warning(
                "GovernedResearchRun: L4 brief commit failed for run_id=%s",
                record.run_id,
                exc_info=True,
            )

        try:
            from agents.observability.trace_collector import compute_scenario_fingerprint, emit_post_run_trace_safe  # noqa: PLC0415

            scen_fp = compute_scenario_fingerprint(
                app_id="apps_research",
                raw_input={"topic": record.topic},
            )
            emit_post_run_trace_safe(
                app_id="apps_research",
                run_id=record.run_id,
                session_id=record.run_id,
                terminal_status="PASS" if (not record.error and record.grounded) else "FAIL",
                raw_input={"topic": record.topic, "scenario_fingerprint": scen_fp},
                output_summary={
                    "disposition": record.disposition,
                    "gate_disposition": record.gate_disposition,
                    "citation_count": record.citation_count,
                    "scenario_fingerprint": scen_fp,
                },
                gate_outcomes={
                    "x2_gates": {"grounded": bool(record.grounded), "l6_ingested": bool(record.l6_ingested)},
                    "error": record.error,
                },
                telemetry={"latency_ms": float(getattr(record, "latency_ms", 0.0) or 1.0)},
                scenario_fingerprint=scen_fp,
            )
        except (ImportError, OSError, ValueError, RuntimeError):  # guardian: allow-silent-swallow -- observer-only trace hook must never break governed research runs
            pass

        return record

    # ------------------------------------------------------------------
    # Inner pipeline driver (Wave 5 — plan apps-hop-substrate-four-apps-b4a2c9)
    # ------------------------------------------------------------------

    def _run_hop_pipeline(
        self,
        *,
        request: ResearchRequest,
        run_id: str,
        trace_id: str,
    ) -> dict[str, Any]:
        """Execute the 3-stage apps_research inner pipeline (R3_SIMPLE_GROUNDED_READ).

        Isolated helper so failure modes cannot take down the substrate
        record assembly — any exception inside the inner pipeline is
        captured and surfaced via ``hop_terminal_error`` instead of
        propagating.
        """
        try:
            # Lazy import keeps the substrate-only import surface unchanged
            # for existing consumers that don't exercise the inner pipeline.
            from apps_research.reasoning.ResearchHopOrchestrator import (  # noqa: PLC0415
                ResearchHopOrchestrator,
            )

            orchestrator = ResearchHopOrchestrator()
            record = orchestrator.run(
                context={"research_request": request},
                run_id=run_id,
                trace_id=trace_id,
            )
            checkpoints = tuple(
                {
                    "stage_id": cp.stage_id,
                    "stage_name": cp.stage_name,
                    "status": cp.status.value,
                    "duration_ms": cp.duration_ms,
                    "error": cp.error,
                }
                for cp in record.checkpoints
            )
            # Extract FEC v1.1 context from hop pipeline result
            fec_context: dict[str, Any] = {}
            try:
                final_ctx = getattr(record, "final_context", None) or {}
                brief = _find_company_brief_mapping(final_ctx)
                if not brief:
                    brief = _find_company_brief_mapping(
                        tuple(cp.output for cp in record.checkpoints)
                    )
                if brief:
                    fec_context["company_brief"] = brief
                    depth_profile = brief.get("_depth_profile")
                    c0_bundle = brief.get("_c0_bundle")
                    jd_context = brief.get("_jd_context")
                    if depth_profile:
                        fec_context["research_depth_profile"] = depth_profile
                    if c0_bundle:
                        fec_context["c0_bundle"] = c0_bundle
                    if jd_context:
                        fec_context["jd_context"] = jd_context
            except (AttributeError, TypeError, KeyError):
                pass
            # Guarantee research_depth_profile is always present — fall back to
            # the request field when the engine didn't attach _depth_profile.
            if "research_depth_profile" not in fec_context:
                fec_context["research_depth_profile"] = getattr(request, "depth_profile", "") or ""
            return {
                "checkpoints": checkpoints,
                "terminal_error": record.terminal_error,
                "fec_context": fec_context,
            }
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, ImportError) as exc:
            # guardian: allow-broad-exception -- inner-DAG failures must not
            # destroy the substrate record; surface as terminal_error and
            # continue to record assembly.
            return {
                "checkpoints": (),
                "terminal_error": f"hop_pipeline_error: {type(exc).__name__}: {exc}",
                "fec_context": {},
            }


# ----------------------------------------------------------------------
# OTEL coverage — module-load emit per check_apps_otel_coverage.py.
# Phase A of W-OTEL waves: structural wiring at import time.
# Phase B (per-method spans on execute() paths) is tracked separately.
# Pattern matches lifecycle_trace_contract.py and apps_research/engines.
# ----------------------------------------------------------------------
from apps_rg.runtime.apps_runtime_compat import (  # noqa: E402
    _emit_records_telemetry_event,
)

_emit_records_telemetry_event("p4", 'apps_research.integrations.governed_research_run', "module_loaded")
