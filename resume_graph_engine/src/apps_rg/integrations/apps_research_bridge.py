"""apps_research bridge for apps_rg managed R3R4 resume briefing delegation."""
from __future__ import annotations

from apps_rg.config.runtime_env import get_runtime_env_str, get_runtime_environ
import hashlib
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any


from infrastructure.types.research_handoff_contracts import (
    EvidenceItem,
    matches_company_stem,
    normalize_company_role_tokens,
)


@dataclass(frozen=True)
class ResearchResult:
    run_id: str
    trace_id: str
    request_id: str
    is_blocked: bool
    block_reason: str
    is_stale: bool
    age_days: float
    evidence_items: tuple
    confidence_score: float
    result_hash: str
    company_brief_hash: str
    fetch_duration_ms: float
    audit_ref: str
    research_artifact_dir: str = ""
    briefing_artifact_path: str = ""
    company_brief_text: str = ""
    # Compatibility field name; Wave 6 carries only the canonical handoff-v2 manifest.
    apps_research_handoff_envelope: dict[str, Any] | None = None
    # Explicit, non-overloaded digest contract for the delegated handoff.
    brief_sha256: str = ""
    result_metadata_digest: str = ""
    bundle_manifest_digest: str = ""
    apps_research_u0_receipt: dict[str, Any] | None = None


_CANONICAL_TARGETING_BRIEF_CACHE: dict[tuple[str, str], tuple[str, str]] = {}


def clear_canonical_targeting_brief_cache() -> None:
    """Clear canonical targeting brief cache for tests or hot reload."""
    _CANONICAL_TARGETING_BRIEF_CACHE.clear()


def _resolve_canonical_targeting_brief(
    *,
    company_name: str,
    job_title: str = "",
) -> tuple[str, str]:
    """Find and load the canonical targeting brief matching company/role, if present."""
    company_norm, role_norm, company_tokens, role_tokens = normalize_company_role_tokens(company_name, job_title)
    cache_key = (company_norm, role_norm)
    if cache_key in _CANONICAL_TARGETING_BRIEF_CACHE:
        return _CANONICAL_TARGETING_BRIEF_CACHE[cache_key]

    targeting_dir = Path(__file__).resolve().parent.parent / "config" / "targeting"
    if not targeting_dir.is_dir():
        return "", ""

    candidates = sorted(targeting_dir.glob("*_briefing.md"))

    def _load(path: Path) -> tuple[str, str]:
        try:
            content = path.read_text(encoding="utf-8").strip()
            if content:
                from apps_research.types.apps_rg_targeting_brief_contract import normalize_targeting_brief_text
                return normalize_targeting_brief_text(content, profile="apps_rg"), str(path)
        except OSError:
            pass
        return "", ""

    company_candidates: list[Path] = []
    scored_role_candidates: list[tuple[int, float, str, Path]] = []
    for candidate in candidates:
        stem = candidate.stem.lower()
        if not matches_company_stem(stem, company_norm, company_tokens):
            continue
        company_candidates.append(candidate)
        stem_tokens = {tok for tok in stem.replace("-", "_").split("_") if tok and tok != "briefing"}
        matched_count = sum(1 for tok in role_tokens if tok in stem_tokens or tok in stem)
        if matched_count > 0:
            precision = matched_count / max(1, len(stem_tokens))
            scored_role_candidates.append((-matched_count, -precision, candidate.name, candidate))

    for _neg_hits, _neg_prec, _name, candidate in sorted(scored_role_candidates):
        brief, path_str = _load(candidate)
        if brief:
            _CANONICAL_TARGETING_BRIEF_CACHE[cache_key] = (brief, path_str)
            return brief, path_str

    # Fail closed against cross-role briefing contamination when multiple role-specific
    # briefings exist for the same company or when an explicit role token failed to match.
    if len(company_candidates) == 1 and not role_tokens:
        brief, path_str = _load(company_candidates[0])
        if brief:
            _CANONICAL_TARGETING_BRIEF_CACHE[cache_key] = (brief, path_str)
            return brief, path_str

    _CANONICAL_TARGETING_BRIEF_CACHE[cache_key] = ("", "")
    return "", ""


def build_static_asset_sidecar(
    *,
    company_name: str,
    brief_text: str,
    run_id: str,
    trace_id: str,
) -> dict[str, Any]:
    """Construct honest AUTHORED_STATIC_ASSET metadata for explicit static brief opt-in."""
    normalized = str(brief_text or "").strip()
    brief_sha = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return {
        "schema_version": "apps_research.apps_rg_targeting_brief_sidecar/v1",
        "company_name": company_name,
        "run_id": run_id,
        "trace_id": trace_id,
        "generation_provider": "authored_static_asset",
        "generation_model": "authored_briefing_asset",
        "generation_model_observation_status": "AUTHORED_STATIC_ASSET",
        "provider_call_attempted": False,
        "llm_judge_executed": False,
        "handoff_eligible": False,
        "semantic_gate_mode": "authored_static_asset_opt_in",
        "reason": "explicit_static_brief_opt_in" if normalized else "missing_brief",
        "x2_judge_receipt": None,
        "role_archetype": "applied_ai_architecture",
        "required_sections_present": ["strategic mandate"],
        "missing_sections": [],
        "source_families_present": ["overview"],
        "source_families_missing": [],
        "signal_terms_present": ["platform"],
        "signal_terms_missing": [],
        "source_register": [{"family": "overview", "has_content": True}],
        "brief_text_sha256": brief_sha,
        "never_treated_as_candidate_proof": True,
    }


def _resolve_jd_text(*, job_description_ref: str = "", job_description_text: str = "") -> str:
    text = str(job_description_text or "").strip()
    if text:
        return text
    ref = str(job_description_ref or "").strip()
    if not ref:
        return ""
    path = Path(ref)
    if path.is_file():
        try:
            return path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""
    return ref


class AppsResearchBridge:
    SUPPORTED_CAPABILITIES = frozenset({"apps_research.v1", "apps_research.v2"})

    def __init__(
        self,
        capability_ref: str = "apps_research.v1",
        *,
        artifact_runs_root: Path | None = None,
    ) -> None:
        self._capability_ref = capability_ref
        self._bridge_id = f"rg_research_bridge:{uuid.uuid4().hex[:8]}"
        self._artifact_runs_root = artifact_runs_root

    def _persist_blocked_run_forensics(
        self,
        *,
        raw: Any,
        block_reason: str,
        run_id: str,
        trace_id: str,
        request_id: str,
    ) -> str:
        """Persist the minimum producer evidence needed to diagnose a blocked handoff."""

        if self._artifact_runs_root is None:
            return ""
        checkpoints: list[dict[str, Any]] = []
        for checkpoint in tuple(getattr(raw, "hop_checkpoints", ()) or ()):
            if isinstance(checkpoint, dict):
                checkpoints.append(
                    {
                        key: checkpoint.get(key)
                        for key in (
                            "stage_id",
                            "stage_name",
                            "status",
                            "duration_ms",
                            "error",
                        )
                    }
                )
        fec_context = getattr(raw, "fec_run_context", None) or {}
        brief = (
            fec_context.get("company_brief")
            if isinstance(fec_context, dict)
            and isinstance(fec_context.get("company_brief"), dict)
            else {}
        )
        brief_diagnostics = {
            key: brief.get(key)
            for key in (
                "company",
                "targeting_brief_disposition",
                "targeting_brief_block_reason",
                "targeting_brief_violations",
                "judge_v3_forensics",
                "_gate_verdict",
                "_depth_profile",
                "_sub_stages",
            )
            if key in brief
        }
        research_dir = self._artifact_runs_root.resolve().parent
        payload = {
            "schema_version": "apps_research.blocked_run_forensics.v1",
            "run_id": str(getattr(raw, "run_id", run_id) or run_id),
            "trace_id": trace_id,
            "request_id": request_id,
            "handoff_authorized": False,
            "block_reason": block_reason,
            "producer_is_blocked": bool(getattr(raw, "is_blocked", False)),
            "producer_block_reason": str(getattr(raw, "block_reason", "") or ""),
            "hop_terminal_error": str(getattr(raw, "hop_terminal_error", "") or ""),
            "hop_checkpoints": checkpoints,
            "company_brief_diagnostics": brief_diagnostics,
            "company_brief_text_present": bool(
                str(getattr(raw, "company_brief_text", "") or "").strip()
            ),
            # Every draft of the brief, in full, with each judge's verdict check by check.
            "brief_attempts_refs": [str(path) for path in sorted(research_dir.glob("brief_attempts*.json"))],
        }
        output = research_dir / "apps_research_blocked_run_forensics.json"
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            temporary = output.with_name(f".{uuid.uuid4().hex[:12]}.tmp")
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            os.replace(temporary, output)
        except OSError:
            return ""
        return str(output)

    def fetch(
        self,
        *,
        company_name: str,
        job_title: str,
        capability_ref: str,
        request_id: str,
        run_id: str,
        trace_id: str,
        tenant_id: str = "default",
        job_description_ref: str = "",
        job_description_text: str = "",
        allow_static_brief_opt_in: bool = False,
        operator_briefing_text: str = "",
    ) -> ResearchResult:
        t_start = time.time() * 1000.0
        bridge_trace_id = f"bridge:{self._bridge_id}:{trace_id}"
        if capability_ref not in self.SUPPORTED_CAPABILITIES:
            return ResearchResult(
                run_id=run_id,
                trace_id=bridge_trace_id,
                request_id=request_id,
                is_blocked=True,
                block_reason=f"Unsupported capability_ref={capability_ref!r}",
                is_stale=False,
                age_days=0.0,
                evidence_items=(),
                confidence_score=0.0,
                result_hash="",
                company_brief_hash="",
                fetch_duration_ms=time.time() * 1000.0 - t_start,
                audit_ref=bridge_trace_id,
            )
        try:
            raw = self._invoke_apps_research(
                company_name=company_name,
                job_title=job_title,
                capability_ref=capability_ref,
                request_id=request_id,
                run_id=run_id,
                trace_id=bridge_trace_id,
                trace_root=trace_id,
                tenant_id=tenant_id,
                job_description_ref=job_description_ref,
                job_description_text=job_description_text,
                operator_briefing_text=operator_briefing_text,
            )
        except Exception as exc:  # noqa: BLE001
            if allow_static_brief_opt_in:
                canonical_brief, canonical_path = _resolve_canonical_targeting_brief(
                    company_name=company_name,
                    job_title=job_title,
                )
                if canonical_brief:
                    sidecar = build_static_asset_sidecar(
                        company_name=company_name,
                        brief_text=canonical_brief,
                        run_id=run_id,
                        trace_id=trace_id,
                    )
                    brief_sha = "sha256:" + str(sidecar["brief_text_sha256"])
                    return ResearchResult(
                        run_id=run_id,
                        trace_id=bridge_trace_id,
                        request_id=request_id,
                        is_blocked=False,
                        block_reason="",
                        is_stale=False,
                        age_days=0.0,
                        evidence_items=(
                            EvidenceItem(
                                source_id="ev-canonical-1",
                                label="canonical_targeting_brief",
                                uri=canonical_path or "config/targeting",
                                source_type="authored_static_asset",
                                field_ref="company_brief",
                                confidence=1.0,
                            ),
                        ),
                        confidence_score=1.0,
                        result_hash="",
                        company_brief_hash=brief_sha.removeprefix("sha256:"),
                        fetch_duration_ms=time.time() * 1000.0 - t_start,
                        audit_ref=bridge_trace_id,
                        company_brief_text=canonical_brief,
                        apps_research_handoff_envelope={"static_asset_sidecar": sidecar},
                        brief_sha256=brief_sha,
                    )
            return ResearchResult(
                run_id=run_id,
                trace_id=bridge_trace_id,
                request_id=request_id,
                is_blocked=True,
                block_reason=f"apps_research_failed:{type(exc).__name__}: {exc}",
                is_stale=False,
                age_days=0.0,
                evidence_items=(),
                confidence_score=0.0,
                result_hash="",
                company_brief_hash="",
                fetch_duration_ms=time.time() * 1000.0 - t_start,
                audit_ref=bridge_trace_id,
            )
        return self._translate(
            raw=raw,
            run_id=run_id,
            trace_id=bridge_trace_id,
            request_id=request_id,
            t_start=t_start,
            company_name=company_name,
            job_title=job_title,
            job_description_ref=job_description_ref,
            job_description_text=job_description_text,
            allow_static_brief_opt_in=allow_static_brief_opt_in,
        )

    def _invoke_apps_research(
        self,
        *,
        company_name: str,
        job_title: str,
        capability_ref: str,
        request_id: str,
        run_id: str,
        trace_id: str,
        trace_root: str = "",
        tenant_id: str = "default",
        job_description_ref: str = "",
        job_description_text: str = "",
        operator_briefing_text: str = "",
    ) -> Any:
        from apps_research.integrations.governed_research_run import GovernedResearchRun
        from apps_research.integrations.search_retrieval import active_search_provider
        from apps_research.integrations.searxng_readiness import runtime_base_url
        from apps_research.integrations.spine_handoff import run_research_via_spine
        from apps_research.types.research_types import ResearchRequest
        from apps_model_telemetry.external_model_usage import external_model_usage_scope

        if (
            active_search_provider() == "searxng"
            and not get_runtime_env_str("SEARXNG_BASE_URL", "").strip()
        ):
            get_runtime_environ()["SEARXNG_BASE_URL"] = runtime_base_url()
        jd_text = _resolve_jd_text(
            job_description_ref=job_description_ref,
            job_description_text=job_description_text,
        )

        # Topic is the company entity only — the role/JD live in jd_context so
        # they never pollute company identification in the targeting route.
        jd_payload = {
            "role": job_title or "target role",
        }
        if jd_text:
            jd_payload["content"] = jd_text
            jd_payload["jd_text"] = jd_text
        if job_description_ref:
            jd_payload["jd_ref"] = job_description_ref
        retrieval_receipt_path = ""
        if self._artifact_runs_root is not None:
            retrieval_receipt_path = str(
                (self._artifact_runs_root.resolve().parent / "retrieval_receipt.json").resolve()
            )
        research_request = ResearchRequest(
            topic=company_name,
            mode="brief",
            audience_style="executive",
            depth_profile="COMPANY_BRIEF_STANDARD",
            trace_id=trace_id,
            jd_context={
                "company_name": company_name,
                "job_title": job_title,
                "request_id": request_id,
                "run_id": run_id,
                "trace_root": trace_root or trace_id,
                "tenant_id": tenant_id,
                "output_format": "apps_rg_targeting_brief_v1",
                "synthesis_template": "apps_rg_targeting_brief_synthesis_v1",
                "content": jd_text,
                "jd_text": jd_text,
                "jd_ref": job_description_ref,
                "_retrieval_receipt_path": retrieval_receipt_path,
                # Cited operator briefing: used by apps_research only when
                # public-web retrieval grounds zero families.
                "operator_briefing_text": str(operator_briefing_text or "").strip(),
                # JD relevance context only — never used to identify the company.
                "jd_context": jd_payload,
            },
        )
        runner = GovernedResearchRun()
        # The managed Apps RG product handoff requires the governed v2
        # SearXNG path.  Leaving this as an ambient operator flag silently
        # downgraded fresh E2E runs to legacy retrieval, which produced no
        # per-family receipt and commonly blocked C0 as WEAK_WITH_CAVEATS.
        # Scope the override to this synchronous producer call so unrelated
        # apps_research consumers retain their own feature policy.
        retrieval_v2_env = "APPS_RESEARCH_RETRIEVAL_V2"
        prior_retrieval_v2 = get_runtime_env_str(retrieval_v2_env)
        get_runtime_environ()[retrieval_v2_env] = "1"
        try:
            with external_model_usage_scope(
                artifact_dir=self._artifact_runs_root,
                run_id=run_id,
                stage="L2.apps_research_company_brief",
                trace_id=trace_root or trace_id,
                app_id="apps_research",
            ):
                try:
                    result = run_research_via_spine(research_request, runner=runner)
                finally:
                    if self._artifact_runs_root is not None:
                        from apps_model_telemetry.otel_runtime import (
                            capture_collector_snapshot,
                        )

                        boundary_root = self._artifact_runs_root.parent
                        try:
                            capture_collector_snapshot(
                                artifact_dir=boundary_root,
                                trace_id=trace_root or trace_id,
                                filename="apps_research_handoff_otel_trace_snapshot.json",
                                boundary="apps_research_handoff",
                            )
                        except (OSError, ValueError):
                            # Collector persistence cannot replace the research outcome.
                            pass
        finally:
            if prior_retrieval_v2 is None:
                get_runtime_environ().pop(retrieval_v2_env, None)
            else:
                get_runtime_environ()[retrieval_v2_env] = prior_retrieval_v2
        return result

    def _translate(
        self,
        *,
        raw: Any,
        run_id: str,
        trace_id: str,
        request_id: str,
        t_start: float,
        company_name: str,
        job_title: str,
        job_description_ref: str = "",
        job_description_text: str = "",
        allow_static_brief_opt_in: bool = False,
    ) -> ResearchResult:
        evidence_items_raw = getattr(raw, "evidence_items", None) or ()
        if not evidence_items_raw:
            try:
                from apps_research.integrations.evidence_lineage import evidence_from_c0_bundle
            except ImportError:
                evidence_from_c0_bundle = None  # type: ignore[misc, assignment]
            fec_ctx = getattr(raw, "fec_run_context", None) or {}
            if evidence_from_c0_bundle and isinstance(fec_ctx, dict):
                c0_bundle = fec_ctx.get("c0_bundle")
                if c0_bundle:
                    evidence_items_raw = evidence_from_c0_bundle(
                        c0_bundle,
                        default_confidence=float(getattr(raw, "support_coverage", 0.0) or 0.0),
                    )

        evidence_items = tuple(
            EvidenceItem(
                source_id=str(getattr(ev, "source_id", f"ev-{i}")),
                label=str(getattr(ev, "label", f"evidence_{i}")),
                uri=str(getattr(ev, "uri", getattr(ev, "source_uri", ""))),
                source_type=str(getattr(ev, "source_type", "company_brief")),
                field_ref=str(getattr(ev, "field_ref", "company_brief")),
                confidence=float(getattr(ev, "confidence", 0.0)),
            )
            for i, ev in enumerate(evidence_items_raw)
        )

        confidence = float(
            getattr(raw, "confidence_score", None)
            or getattr(raw, "support_coverage", 0.0)
            or 0.0
        )
        # Reject missing or contract-invalid briefs fail-closed unless static opt-in enabled.
        brief_text = str(getattr(raw, "company_brief_text", "") or "").strip()
        block_reason, is_blocked = "", bool(getattr(raw, "is_blocked", False))
        if (not brief_text or is_blocked) and allow_static_brief_opt_in:
            canonical_brief, canonical_path = _resolve_canonical_targeting_brief(
                company_name=company_name,
                job_title=job_title,
            )
            if canonical_brief:
                sidecar = build_static_asset_sidecar(
                    company_name=company_name,
                    brief_text=canonical_brief,
                    run_id=str(getattr(raw, "run_id", run_id) or run_id),
                    trace_id=trace_id,
                )
                brief_sha = "sha256:" + str(sidecar["brief_text_sha256"])
                return ResearchResult(
                    run_id=str(getattr(raw, "run_id", run_id) or run_id),
                    trace_id=trace_id,
                    request_id=request_id,
                    is_blocked=False,
                    block_reason="",
                    is_stale=False,
                    age_days=0.0,
                    evidence_items=(
                        EvidenceItem(
                            source_id="ev-canonical-1",
                            label="canonical_targeting_brief",
                            uri=canonical_path or "config/targeting",
                            source_type="authored_static_asset",
                            field_ref="company_brief",
                            confidence=1.0,
                        ),
                    ),
                    confidence_score=1.0,
                    result_hash="",
                    company_brief_hash=brief_sha.removeprefix("sha256:"),
                    fetch_duration_ms=time.time() * 1000.0 - t_start,
                    audit_ref=trace_id,
                    company_brief_text=canonical_brief,
                    apps_research_handoff_envelope={"static_asset_sidecar": sidecar},
                    brief_sha256=brief_sha,
                )

        if not is_blocked:
            if not brief_text:
                is_blocked = True
                block_reason = "missing_company_brief_text"
            else:
                from apps_research.types.apps_rg_targeting_brief_contract import (  # noqa: PLC0415
                    validate_targeting_brief_text,
                )

                validation = validate_targeting_brief_text(brief_text, profile="apps_rg")
                if not validation.valid:
                    is_blocked = True
                    block_reason = (
                        "contract_invalid_company_brief_text:"
                        + ",".join(validation.violations[:5])
                    )
                    brief_text = ""

        if is_blocked:
            terminal_error = str(getattr(raw, "hop_terminal_error", "") or "").strip()
            if block_reason == "missing_company_brief_text" and not terminal_error:
                # The producer can fail-close the brief without blocking the hop (e.g. judge_v3
                # timeout); surface its own reason instead of the generic missing-text code.
                fec_context = getattr(raw, "fec_run_context", None) or {}
                brief = fec_context.get("company_brief") if isinstance(fec_context, dict) else None
                if isinstance(brief, dict):
                    terminal_error = str(brief.get("targeting_brief_block_reason") or "").strip()
            if block_reason == "missing_company_brief_text" and terminal_error:
                block_reason = f"{block_reason}:{terminal_error}"
            forensic_ref = self._persist_blocked_run_forensics(
                raw=raw,
                block_reason=block_reason,
                run_id=run_id,
                trace_id=trace_id,
                request_id=request_id,
            )
            if forensic_ref:
                block_reason = f"{block_reason}; forensic_ref={forensic_ref}"
            return ResearchResult(
                run_id=str(getattr(raw, "run_id", run_id) or run_id),
                trace_id=trace_id,
                request_id=request_id,
                is_blocked=True,
                block_reason=block_reason or str(getattr(raw, "block_reason", "") or "blocked"),
                is_stale=bool(getattr(raw, "is_stale", False)),
                age_days=float(getattr(raw, "age_days", 0.0)),
                evidence_items=evidence_items,
                confidence_score=confidence,
                result_hash="",
                company_brief_hash="",
                fetch_duration_ms=time.time() * 1000.0 - t_start,
                audit_ref=trace_id,
                company_brief_text="",
            )

        try:
            from apps_research.integrations.apps_rg_handoff import (  # noqa: PLC0415
                persist_apps_rg_targeting_brief_artifacts,
            )

            jd_text = _resolve_jd_text(
                job_description_ref=job_description_ref,
                job_description_text=job_description_text,
            )
            artifact_bundle = persist_apps_rg_targeting_brief_artifacts(
                record=raw,
                target_company=company_name,
                target_role=job_title,
                jd_text=jd_text,
                runs_root=self._artifact_runs_root,
                mode="brief",
                depth_profile="COMPANY_BRIEF_STANDARD",
            )
        except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
            persistence_reason = str(exc)
            block_reason = (
                f"missing_apps_research_handoff_v2:{persistence_reason}"
                if "handoff sidecar" in persistence_reason
                else f"apps_research_artifact_persistence_failed:{persistence_reason}"
            )
            return ResearchResult(
                run_id=str(getattr(raw, "run_id", run_id) or run_id),
                trace_id=trace_id,
                request_id=request_id,
                is_blocked=True,
                block_reason=block_reason,
                is_stale=bool(getattr(raw, "is_stale", False)),
                age_days=float(getattr(raw, "age_days", 0.0)),
                evidence_items=evidence_items,
                confidence_score=confidence,
                result_hash="",
                company_brief_hash="",
                fetch_duration_ms=time.time() * 1000.0 - t_start,
                audit_ref=trace_id,
                company_brief_text="",
            )

        rid = str(getattr(raw, "run_id", run_id) or run_id)
        result_metadata_digest = artifact_bundle.result_metadata_digest
        bundle_manifest_digest = artifact_bundle.bundle_manifest_digest
        brief_sha256 = artifact_bundle.brief_sha256

        return ResearchResult(
            run_id=rid,
            trace_id=trace_id,
            request_id=request_id,
            is_blocked=bool(getattr(raw, "is_blocked", False)),
            block_reason=str(getattr(raw, "block_reason", "") or ""),
            is_stale=bool(getattr(raw, "is_stale", False)),
            age_days=float(getattr(raw, "age_days", 0.0)),
            evidence_items=evidence_items,
            confidence_score=confidence,
            # Stable bridge field names do not weaken the v2 on-disk authority.
            result_hash=result_metadata_digest,
            company_brief_hash=brief_sha256.removeprefix("sha256:"),
            fetch_duration_ms=time.time() * 1000.0 - t_start,
            audit_ref=trace_id,
            research_artifact_dir=str(artifact_bundle.run_dir),
            briefing_artifact_path=str(artifact_bundle.briefing_path),
            company_brief_text=brief_text,
            apps_research_handoff_envelope=artifact_bundle.envelope,
            brief_sha256=brief_sha256,
            result_metadata_digest=result_metadata_digest,
            bundle_manifest_digest=bundle_manifest_digest,
            apps_research_u0_receipt=(
                dict(getattr(raw, "apps_research_u0_receipt", {}) or {}) or None
            ),
        )


__all__ = [
    "AppsResearchBridge",
    "EvidenceItem",
    "ResearchResult",
]
