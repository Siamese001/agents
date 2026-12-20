"""Governed app runner — L1 L0 C0 L2 L5+L6 pipeline base for apps_research."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from infrastructure.config.env_loader import get_env_str
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from infrastructure.config.env_loader import get_env_bool

_log = logging.getLogger(__name__)

_STRICT_GOVERNANCE_ENV = "STRICT_GOVERNANCE"


def _strict_governance_enabled() -> bool:
    return get_env_bool(_STRICT_GOVERNANCE_ENV, False)


class GovernanceContractViolation(RuntimeError):
    """Raised when STRICT_GOVERNANCE=1 and a mandatory phase fails."""
    pass


@dataclass(frozen=True)
class _PlanOutput:
    sub_queries: tuple[str, ...] = ()
    fallback_used: bool = False
    error: str = ""


@dataclass(frozen=True)
class _RouteOutput:
    intent: str = ""
    target_name: str = ""
    confidence: float = 0.0
    fallback_used: bool = False
    error: str = ""


@dataclass(frozen=True)
class GovernedAppRunRecord:
    """Sealed record of one governed app E2E pipeline run."""

    run_id: str
    app_name: str
    query: str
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
    l2_executed: bool = True
    error: str = ""
    l1_error: str = ""
    l0_error: str = ""
    c0_error: str = ""
    l2_error: str = ""
    l5_error: str = ""
    l6_error: str = ""
    hitl_error: str = ""


def build_app_record(
    target_cls: type,
    core: GovernedAppRunRecord,
    *,
    aliases: Mapping[str, str] | None = None,
    **app_specific: Any,
) -> Any:
    """Construct a per-app frozen dataclass from a substrate record."""
    aliases_dict = dict(aliases or {})
    kwargs: dict[str, Any] = {}
    for f in dataclasses.fields(target_cls):
        if f.name in app_specific:
            kwargs[f.name] = app_specific[f.name]
            continue
        mapped_name = aliases_dict.get(f.name, f.name)
        if hasattr(core, mapped_name):
            kwargs[f.name] = getattr(core, mapped_name)
            continue
        if f.default is not dataclasses.MISSING:
            kwargs[f.name] = f.default
        elif f.default_factory is not dataclasses.MISSING:
            kwargs[f.name] = f.default_factory()

    return target_cls(**kwargs)


class GovernedAppRunner:
    """Governed pipeline runner for apps_research."""

    APP_NAME: str = ""
    CAPABILITY_TOKEN: str = ""
    ROUTING_TARGET: str = ""
    ROUTING_KEYWORDS: list[str] = []
    HITL_ENABLED: bool = False

    def __init__(self, collection: str = "process_docs") -> None:
        self._collection = collection
        self._last_c0_error: str = ""
        self._hitl_controller: Any = None
        self._hitl_run_state_store: Any = None
        self._cached_router: Any = None

    def _l1_plan(
        self,
        topic: str,
        *,
        depth_profile: str,
        jd_context: Mapping[str, Any] | None = None,
    ) -> _PlanOutput:
        """L1: the coverage families of ``topic`` at ``depth_profile``, the same plan retrieval runs.

        The families are the denominator of ``support_coverage``; a fallback to the bare topic is an
        honest, recorded degradation (``fallback_used`` and ``error``), never the normal path.
        """
        cleaned = str(topic or "").strip()
        if not cleaned:
            return _PlanOutput(sub_queries=(), fallback_used=True, error="empty topic rejected")
        try:
            from apps_research.engines.query_decomposer import decompose_coverage_families  # noqa: PLC0415

            plans = decompose_coverage_families(cleaned, depth_profile, dict(jd_context or {}) or None)
            queries = tuple(p.query for p in plans if getattr(p, "query", "").strip())
            if queries:
                return _PlanOutput(sub_queries=queries, fallback_used=False, error="")
        except Exception as exc:  # guardian: allow-broad-exception -- bounded L1 fallback surfaced via error
            return _PlanOutput(
                sub_queries=(cleaned,),
                fallback_used=True,
                error=f"{type(exc).__name__}: {exc}",
            )
        return _PlanOutput(sub_queries=(cleaned,), fallback_used=True, error="no coverage families generated")

    async def _l1_plan_async(
        self,
        topic: str,
        *,
        depth_profile: str,
        jd_context: Mapping[str, Any] | None = None,
    ) -> _PlanOutput:
        return self._l1_plan(topic, depth_profile=depth_profile, jd_context=jd_context)

    def _l0_route(self, query: str) -> _RouteOutput:
        low = str(query or "").lower()
        keywords = tuple(str(k).lower() for k in (self.ROUTING_KEYWORDS or ()) if str(k).strip())
        matched = [kw for kw in keywords if kw in low]
        if matched:
            confidence = round(min(0.95, 0.70 + 0.05 * len(matched)), 4)
            return _RouteOutput(
                intent=query,
                target_name=self.ROUTING_TARGET or "research_assembly",
                confidence=confidence,
                fallback_used=False,
                error="",
            )
        return _RouteOutput(
            intent=query,
            target_name=self.ROUTING_TARGET or "research_assembly",
            confidence=0.50,
            fallback_used=True,
            error="",
        )

    async def _l0_route_async(self, query: str) -> _RouteOutput:
        return self._l0_route(query)

    def _c0_retrieve(
        self,
        query: str,
        *,
        inject_chunks: list[Any] | None = None,
    ) -> tuple[int, Any]:
        docs: list[Any] = list(inject_chunks or ())
        c0_err = ""
        from apps_research.integrations import search_retrieval  # noqa: PLC0415

        if search_retrieval.is_retrieval_configured():
            try:
                docs.extend(search_retrieval.retrieve(query, top_k=5))
            except Exception as exc:  # guardian: allow-broad-exception -- retrieval failure recorded honestly for fail-closed gating
                c0_err = f"{type(exc).__name__}: {exc}"
        elif not docs:
            c0_err = "web retrieval provider disabled/unconfigured and no inject_chunks supplied"
        self._last_c0_error = c0_err
        if not docs:
            return 0, {"docs": [], "urls": (), "error": c0_err}
        urls = tuple(
            dict.fromkeys(
                str(
                    getattr(d, "url", None)
                    or (d.get("source") or d.get("url") if isinstance(d, Mapping) else "")
                    or ""
                ).strip()
                for d in docs
            )
        )
        return len(docs), {"docs": docs, "urls": tuple(u for u in urls if u), "error": c0_err}

    def _l2_execute(self, query: str, bundle: Any) -> tuple[bool, str]:
        return True, ""

    def _l5_gate(self, bundle: Any) -> tuple[bool, str, str]:
        docs = bundle.get("docs") if isinstance(bundle, Mapping) else ()
        if not docs:
            return False, "abstain_insufficient_grounding", "no grounded evidence chunks available"
        return True, "allow_response", ""

    def _l6_eval(self, bundle: Any, run_id: str) -> tuple[bool, str]:
        return True, ""

    async def run_governed_core_async(
        self,
        query: str,
        *,
        depth_profile: str,
        jd_context: Mapping[str, Any] | None = None,
        run_id: str = "",
        inject_chunks: list[Any] | None = None,
    ) -> GovernedAppRunRecord:
        return await asyncio.to_thread(
            self.run_governed_core,
            query,
            depth_profile=depth_profile,
            jd_context=jd_context,
            run_id=run_id,
            inject_chunks=inject_chunks,
        )

    def run_governed_core(
        self,
        query: str,
        *,
        depth_profile: str,
        jd_context: Mapping[str, Any] | None = None,
        run_id: str = "",
        inject_chunks: list[Any] | None = None,
    ) -> GovernedAppRunRecord:
        """Run L1 to L6 for ``query``. ``depth_profile`` (and ``jd_context``) shape the L1 plan, whose
        family count is the ``support_coverage`` denominator, so every caller states its depth."""
        run_id = run_id or str(uuid.uuid4())

        plan = self._l1_plan(query, depth_profile=depth_profile, jd_context=jd_context)
        route = self._l0_route(query)
        self._last_c0_error = ""
        c0_raw_count, bundle = self._c0_retrieve(query, inject_chunks=inject_chunks)
        c0_shaped_count = c0_raw_count
        c0_err = (
            str(bundle.get("error") or "")
            if isinstance(bundle, Mapping)
            else str(getattr(self, "_last_c0_error", "") or "")
        )
        l2_ok, l2_err = self._l2_execute(query, bundle)
        l5_ok, gate_disposition, l5_err = self._l5_gate(bundle)
        l6_ok, l6_err = self._l6_eval(bundle, run_id)

        grounded = bool(c0_shaped_count > 0 and l2_ok and l5_ok)
        support_coverage = (
            round(min(1.0, c0_shaped_count / max(1, len(plan.sub_queries))), 4)
            if grounded
            else 0.0
        )
        citation_count = (
            len(bundle.get("urls") or ())
            if isinstance(bundle, Mapping)
            else c0_shaped_count
        )

        errors = [e for e in (plan.error, route.error, c0_err, l2_err, l5_err, l6_err) if e]
        aggregate_error = "; ".join(errors) if errors else ""

        return GovernedAppRunRecord(
            run_id=run_id,
            app_name=self.APP_NAME or "apps_research",
            query=query,
            l1_sub_queries=plan.sub_queries,
            l1_fallback=plan.fallback_used,
            l0_intent=route.intent,
            l0_target=route.target_name,
            l0_confidence=route.confidence,
            l0_fallback=route.fallback_used,
            c0_raw_count=c0_raw_count,
            c0_shaped_count=c0_shaped_count,
            c0_collection=self._collection,
            disposition="proceed" if (l5_ok and grounded) else "abstain",
            gate_disposition=gate_disposition,
            grounded=grounded,
            citation_count=citation_count,
            support_coverage=support_coverage,
            l6_ingested=l6_ok,
            l2_executed=l2_ok,
            error=aggregate_error,
            l1_error=plan.error,
            l0_error=route.error,
            c0_error=c0_err,
            l2_error=l2_err,
            l5_error=l5_err,
            l6_error=l6_err,
            hitl_error="",
        )


__all__ = [
    "GovernanceContractViolation",
    "GovernedAppRunRecord",
    "GovernedAppRunner",
    "build_app_record",
]
