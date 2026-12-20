"""Reuse a job's frozen research brief without retrieval, generation or judging.

A frozen entry records that its brief passed both judges when it was frozen (the apps_rg handoff
judge, X2, and the brief judge, Judge v3) together with the source grounding those judges saw
(:mod:`apps_research.engines.company_brief.frozen_brief`). Reusing it therefore runs none of the
work that only produced or judged that brief: no web retrieval, no brief generation, no judge call.
The company brief this module returns carries the sealed frozen text, the frozen handoff sidecar,
the frozen grounding and a reuse record that cites the frozen verdicts and says the judges were
skipped. Nothing here claims a judge ran in this run.

Both entry points use this one function: the governed research run (before its substrate search)
and :class:`~apps_research.engines.company_brief_engine.CompanyBriefEngine` (for direct callers).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from apps_research.engines.company_brief.c0_bundle import _CompanyBriefC0BundleMixin
from apps_research.engines.company_brief.frozen_brief import (
    FrozenBriefError,
    frozen_brief_job_text,
    frozen_brief_key,
    frozen_brief_key_material,
    load_frozen_brief,
    refresh_requested,
    reuse_record,
)

REUSE_SUB_STAGE_ID = "research.frozen_brief_reuse"
REUSE_GATE_DISPOSITION = "allow_response_frozen_brief_reuse"
REUSE_C0_COLLECTION = "frozen_research_brief"


@dataclass(frozen=True)
class FrozenBriefReuse:
    """A frozen brief reused for one request: the company brief to hand off and its provenance."""

    company_brief: dict[str, Any]
    reuse: dict[str, Any]
    entry: dict[str, Any]

    @property
    def brief_text(self) -> str:
        return str(self.company_brief.get("company_brief_text") or "")

    @property
    def grounding(self) -> Mapping[str, Any]:
        grounding = self.entry.get("frozen_grounding")
        return grounding if isinstance(grounding, Mapping) else {}

    @property
    def source_urls(self) -> list[str]:
        return [str(url) for url in (self.grounding.get("source_urls") or [])]


def _skipped(sub_stage_id: str, name: str, reason: str, **meta: Any) -> dict[str, Any]:
    return {
        "sub_stage_id": sub_stage_id,
        "sub_stage_name": name,
        "status": "SKIPPED",
        "duration_ms": 0.0,
        "meta": {"reason": reason, **meta},
    }


def frozen_brief_reuse_for_request(
    *,
    topic: str,
    jd_context: Mapping[str, Any] | None,
    depth_profile: str = "",
    jd_anchor: Path | None = None,
) -> FrozenBriefReuse | None:
    """The job's frozen brief, reused for this request, or ``None`` when the request makes a new brief.

    The job description is read exactly as brief generation reads it (``jd_context``, else the
    ``jd_anchor`` file). ``None``: the request is not an apps_rg targeting request, a refresh was
    asked for, the request carries no job description text (no job, so no entry can match), no store
    is configured (pytest without an explicit store) or the job has no entry. Raises
    :class:`FrozenBriefError` when the job has an entry that cannot be reused (unjudged, tampered, or
    no longer sealing unchanged for this company and job description): the run fails closed rather
    than skipping unjudged judges or silently writing a different brief.
    """
    from apps_research.prompt_assembly.apps_rg_targeting_brief import (  # noqa: PLC0415
        apps_rg_targeting_brief_enabled,
    )
    from apps_research.types.apps_rg_targeting_brief_contract import seal_targeting_brief  # noqa: PLC0415

    context = dict(jd_context or {})
    if not apps_rg_targeting_brief_enabled(jd_context=context) or refresh_requested():
        return None
    started = time.perf_counter()
    company_name = str(context.get("company_name") or "").strip() or str(topic or "").strip()
    # The same uncut job text the freeze keyed and re-sealed (never the prompt-budget copy).
    jd_text = frozen_brief_job_text(jd_context=context, jd_anchor=jd_anchor)
    if not jd_text:
        return None
    material = frozen_brief_key_material(
        jd_text=jd_text,
        operator_briefing_text=str(context.get("operator_briefing_text") or ""),
        target_company=company_name,
    )
    entry = load_frozen_brief(frozen_brief_key(material))
    if entry is None:
        return None
    frozen_text = str(entry.get("brief_text") or "")
    sealed = seal_targeting_brief(frozen_text, company_name=company_name, jd_text=jd_text, profile="apps_rg")
    if not sealed.is_sealed or sealed.company_brief_text != frozen_text:
        violations = ",".join(getattr(sealed, "violations", ()) or ()) or "text_changed_by_seal"
        raise FrozenBriefError(
            f"{company_name}: frozen research brief no longer seals unchanged ({violations}); "
            "rerun with a brief refresh"
        )
    reuse = reuse_record(entry, reused_in_trace_root="")
    grounding = entry["frozen_grounding"]
    c0_bundle = dict(grounding["c0_bundle"])
    gate_verdict = str(grounding.get("c0_gate_verdict") or "")
    resolved_depth = str(depth_profile or grounding.get("research_depth_profile") or "")
    verdicts = reuse["frozen_judge_verdicts"]
    sub_stages = [
        {
            "sub_stage_id": REUSE_SUB_STAGE_ID,
            "sub_stage_name": "Frozen Research Brief Reuse",
            "status": "PASS",
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
            "meta": {
                "key": reuse["key"],
                "entry_sha256": reuse["entry_sha256"],
                "judges_skipped": True,
                "retrieval_skipped": True,
                "provenance_note": reuse["provenance_note"],
            },
        },
        _skipped("research.fetch", "Evidence Retrieval", "frozen_brief_reuse", frozen_source_count=len(grounding["source_urls"])),
        _skipped("research.synthesize", "LLM Synthesis", "frozen_brief_reuse"),
        _skipped(
            "research.apps_rg_handoff_judge",
            "Apps RG Handoff Judge (X2)",
            "frozen_brief_reuse",
            frozen_verdict=dict(verdicts["apps_rg_handoff_judge"]),
        ),
        _skipped(
            "research.judge_v3",
            "Clean-Slate Judge v3 Evaluation",
            "frozen_brief_reuse",
            frozen_verdict=dict(verdicts["brief_judge_v3"]),
        ),
    ]
    brief = _CompanyBriefC0BundleMixin._assemble_brief(topic=company_name, synthesis={})
    brief.update(
        {
            "_c0_bundle": c0_bundle,
            "_depth_profile": resolved_depth,
            "_gate_verdict": gate_verdict,
            "_sub_stages": sub_stages,
            "apps_rg_targeting_brief_text": frozen_text,
            "company_brief_text": frozen_text,
            "targeting_brief_disposition": "SEALED",
            "apps_rg_targeting_brief_sidecar": {**dict(entry["handoff_sidecar"]), "frozen_brief_reuse": reuse},
            "frozen_brief_reuse": reuse,
            # The brief judge did not run in this run; its frozen verdict is cited, not re-issued.
            "judge_v3_forensics": {
                "status": "SKIPPED_FROZEN_BRIEF_REUSE",
                "judge_call_skipped": True,
                "frozen_verdict": dict(verdicts["brief_judge_v3"]),
                "provenance_note": reuse["provenance_note"],
            },
        }
    )
    if context:
        brief["_jd_context"] = context
    if gate_verdict.upper() == "WEAK_WITH_CAVEATS":
        brief["targeting_brief_c0_disposition"] = "CAVEATED_JD_COMPLETE"
        brief["targeting_brief_c0_caveat"] = str(
            (c0_bundle.get("synthesis_guidance") or {}).get("gate_caveat") or ""
        )
    return FrozenBriefReuse(company_brief=brief, reuse=reuse, entry=entry)


__all__ = [
    "FrozenBriefReuse",
    "REUSE_C0_COLLECTION",
    "REUSE_GATE_DISPOSITION",
    "REUSE_SUB_STAGE_ID",
    "frozen_brief_reuse_for_request",
]
