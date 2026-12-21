"""Fail-closed Clean-Slate Judge v3 Declarative Rubric Registry (`<= 160L`, Centralized `core-governance` Adapter).

Delegates profile catalog loading, 3-tier passing criteria, and non-degenerate weight
enforcement to `~/.gemini/config/plugins/core-governance/mcp/judge_v3_rigor_engine.py`.
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from apps_eval.graders.judge._core_governance_bridge import (
    get_judge_blind_protocol_v3,
    get_judge_v3_rigor_engine,
)

_eng = get_judge_v3_rigor_engine()
AtomicCheckSpec = _eng.AtomicCheckSpec
JudgeProfileV3 = _eng.JudgeProfileV3
UnknownJudgeProfileError = _eng.UnknownJudgeProfileError
VALID_PILLARS = _eng.VALID_PILLARS
MAX_CHECK_WORDS = _eng.MAX_CHECK_WORDS
MAX_COLD_READ_WORDS = _eng.MAX_COLD_READ_WORDS
MAX_RENDERED_RUBRIC_WORDS = _eng.MAX_RENDERED_RUBRIC_WORDS
MAX_RENDERED_RUBRIC_CHARS = _eng.MAX_RENDERED_RUBRIC_CHARS
render_v3_rubric_prompt = _eng.render_v3_rubric_prompt  # internal audit rendering (weights, tags); never judge-visible


def render_v3_judge_visible_rubric(profile: JudgeProfileV3, *, quote_every_verdict: bool = False) -> str:
    """Render the single-pass Stage B rubric a blind judge may see.

    Weights, critical flags, failure tags, and profile labels stay server-side: scoring
    (`score_v3_atomic_checks`) applies them and derives failure tags from failed checks.
    The response contract is unchanged (check-id keys, YES/NO, verbatim evidence_span).
    Fails closed if the rendered text trips the central blind-protocol leak scan.

    ``quote_every_verdict`` asks for a short reason before each verdict and an exact quote on
    YES as well as NO, so a YES has to point at the words that earn it.
    """
    lines = [
        "You are an independent reviewer reading this artifact cold. Do not use tools.",
        f"First, answer this question in cold_read_takeaway: {profile.cold_read_question}",
        (
            "Then, for each check below, give a short reason, then YES or NO, then an evidence_span: "
            "one unbroken run of words copied exactly from the artifact's prose, never JSON or field "
            "names, never two quotes joined. A YES quotes the words that earn it (no exact quote "
            "counts as NO); a NO quotes the failing words or starts with OMISSION:."
            if quote_every_verdict
            else "Then answer every check below YES or NO; every NO requires a verbatim evidence_span."
        ),
        "CHECKS:",
    ]
    lines.extend(f"- {chk.id}: {chk.question}" for chk in profile.checks)
    lines.append(
        'Return ONLY JSON: {"cold_read_takeaway":"...","checks":{"<check_id>":'
        '{"reason":"...","verdict":"YES|NO","evidence_span":"..."}},"failure_tags":[]}'
        if quote_every_verdict
        else 'Return ONLY JSON: {"cold_read_takeaway":"...","checks":{"<check_id>":'
        '{"verdict":"YES|NO","evidence_span":"..."}},"failure_tags":[]}'
    )
    rendered = "\n".join(lines)
    wc = len(rendered.split())
    if wc > MAX_RENDERED_RUBRIC_WORDS or len(rendered) > MAX_RENDERED_RUBRIC_CHARS:
        raise _eng.JudgeRubricV3Error(
            f"Rendered judge-visible rubric '{profile.profile_id}' exceeds anti-bloat cap ({wc}w/{len(rendered)}c)."
        )
    get_judge_blind_protocol_v3().assert_judge_visible_clean(
        rendered, label=f"judge_visible_rubric:{profile.profile_id}"
    )
    return rendered

DEFAULT_JUDGE_RUBRICS_V3_REL_PATH = Path("config/governance/judge_rubrics_v3.json")
REQUIRED_CLUSTERS: tuple[str, ...] = (
    "resume_sections",
    "resume_whole_coherence",
    "outreach_sequence",
    "company_research_brief",
    "agent_trace_and_calibration",
    "graph_hygiene",
)


def compute_rubric_doc_sha256(payload: Mapping[str, Any]) -> str:
    clean = {k: v for k, v in payload.items() if k != "rubric_sha256"}
    encoded = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class JudgeRubricRegistryV3:
    """Immutable, fail-closed Judge v3 profile registry backed by centralized `core-governance`."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.rubric_id: str = "judge_rubrics_v3"
        self.rubric_sha256: str = str(inner.rubric_sha256)

    @classmethod
    def load(cls, rubric_path: Path | None = None) -> JudgeRubricRegistryV3:
        repo_root = Path(__file__).resolve().parents[3]
        target = Path(rubric_path).resolve() if rubric_path is not None else (repo_root / DEFAULT_JUDGE_RUBRICS_V3_REL_PATH)
        if not target.is_file():
            raise FileNotFoundError(f"Judge v3 rubric SSOT missing at '{target}'.")
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping) or str(raw.get("rubric_id") or "") not in {"judge_rubrics_v3", "judge_archetypes_v3"}:
            raise ValueError("Invalid Judge v3 rubric_id; expected 'judge_rubrics_v3'.")
        expected_sha = compute_rubric_doc_sha256(raw)
        observed_sha = str(raw.get("rubric_sha256") or "").strip()
        if not observed_sha or observed_sha != expected_sha:
            raise ValueError(f"Judge v3 rubric SHA-256 mismatch: expected {expected_sha}, got {observed_sha!r}.")
        try:
            local_catalog = target.parent / "judge_archetypes_v3.json"
            if raw.get("central_catalog_ref") and local_catalog.is_file():
                inner = _eng.JudgeRubricRegistryV3.load(target, central_catalog_path=local_catalog)
            else:
                inner = _eng.JudgeRubricRegistryV3.load(target)
        except Exception as exc:
            msg = str(exc)
            if "exceeds 25 words" in msg:
                msg = f"{msg} (violates <=25-word rule)"
            raise ValueError(msg) from exc

        seen_clusters = {p.cluster for p in inner.list_profiles()}
        missing_clusters = sorted(set(REQUIRED_CLUSTERS) - seen_clusters)
        if missing_clusters:
            raise ValueError(f"Judge v3 registry missing required clusters: {missing_clusters}.")
        return cls(inner)

    def get_profile(self, token: str) -> Any:
        return self._inner.get_profile(token)

    def list_profiles(self) -> tuple[Any, ...]:
        return self._inner.list_profiles()

    def to_document_dict(self) -> dict[str, Any]:
        """Materialize canonical standalone document dict for adversarial tamper testing."""
        profs_out: dict[str, Any] = {}
        for p in self.list_profiles():
            profs_out[p.profile_id] = {
                "archetype": p.archetype,
                "assurance_tier": p.assurance_tier,
                "reasoning_effort": p.reasoning_effort,
                "cluster": p.cluster,
                "title": p.title,
                "cold_read_question": p.cold_read_question,
                "pass_threshold": p.pass_threshold,
                "checks": [asdict(c) for c in p.checks],
            }
        doc: dict[str, Any] = {
            "schema_version": "3.1.0",
            "rubric_id": "judge_rubrics_v3",
            "profiles": profs_out,
        }
        doc["rubric_sha256"] = compute_rubric_doc_sha256(doc)
        return doc


__all__ = [
    "AtomicCheckSpec",
    "DEFAULT_JUDGE_RUBRICS_V3_REL_PATH",
    "JudgeProfileV3",
    "JudgeRubricRegistryV3",
    "MAX_CHECK_WORDS",
    "MAX_COLD_READ_WORDS",
    "MAX_RENDERED_RUBRIC_CHARS",
    "MAX_RENDERED_RUBRIC_WORDS",
    "REQUIRED_CLUSTERS",
    "UnknownJudgeProfileError",
    "VALID_PILLARS",
    "compute_rubric_doc_sha256",
    "render_v3_judge_visible_rubric",
    "render_v3_rubric_prompt",
]
