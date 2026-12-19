"""Role-episode bullet normalization and graph rendering helpers."""
from __future__ import annotations

from typing import Any

from apps_rg.runtime.reasoning.employment_bullet_pool import FINAL_BULLET_COUNT
from .lane_config import (
    ROLE_EPISODE_FINAL_BULLET_COUNT,
    ROLE_EPISODE_GRAPH_BULLET_RENDERER_VERSION,
    RoleEpisodeLaneConfig,
    _bullet_sentence,
    _compact_text,
    _facts_from_plan,
    _normalize_source_ids,
    _sentence,
    resolve_role_episode_expected_bullet_count,
)
from .narrative_binding import _strip_targeting_only_experience_claims

def _normalize_bullets(
    parsed: dict[str, Any],
    *,
    cfg: RoleEpisodeLaneConfig,
    allowed: list[str],
    allow_prose_mutation: bool = True,
    expected_bullet_count: int | None = None,
    facts: list[dict[str, Any]] | None = None,
    selected_fact_plan: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    rows = parsed.get("bullets") if isinstance(parsed, dict) else None
    resolved_count = (
        int(expected_bullet_count)
        if expected_bullet_count is not None
        else resolve_role_episode_expected_bullet_count(
            cfg,
            facts=facts,
            selected_fact_plan=selected_fact_plan,
            allowed=allowed,
        )
    )
    count = resolved_count if resolved_count > 0 else (len(rows) if isinstance(rows, list) else 0)
    out: list[dict[str, Any]] = []
    if isinstance(rows, list):
        for idx, row in enumerate(rows[:count]):
            if not isinstance(row, dict):
                continue
            raw_txt = str(row.get("bullet_text") or row.get("text") or "")
            if allow_prose_mutation:
                text, _hits = _strip_targeting_only_experience_claims(raw_txt, allow_prose_mutation=True)
                from apps_rg.runtime.sections.cross_section_signal_guards import (
                    rewrite_generic_consulting_phrases,
                )

                text = rewrite_generic_consulting_phrases(text)
            else:
                text = raw_txt
            text = _bullet_sentence(text)
            if not text:
                continue
            source_fact_ids = _normalize_source_ids(
                row.get("source_fact_ids"), allowed, idx
            )
            expected_ids = {
                f"{cfg.bullet_prefix}_{slot + 1:03d}"
                for slot in range(count)
            }
            source_bound_ids = [
                fact_id for fact_id in source_fact_ids if fact_id in expected_ids
            ]
            canonical_id = (
                source_bound_ids[0]
                if len(set(source_bound_ids)) == 1
                else f"{cfg.bullet_prefix}_{idx + 1:03d}"
            )
            out.append(
                {
                    # An exact proof-fact id is the slot authority. Positional
                    # fallback remains for rows without a usable source id.
                    # Position-only normalization mislabeled out-of-order EY
                    # rows and created false cross-bullet duplicates.
                    "bullet_id": canonical_id,
                    "bullet_text": text,
                    "source_fact_ids": source_fact_ids,
                }
            )
    return out


def _source_fact_ids_from_bullets(bullets: list[dict[str, Any]]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for row in bullets:
        if not isinstance(row, dict):
            continue
        for raw in row.get("source_fact_ids") or []:
            fid = str(raw or "").strip()
            if fid and fid not in seen:
                seen.add(fid)
                out.append(fid)
    return out


def _deterministic_graph_bullet_render(
    *,
    cfg: RoleEpisodeLaneConfig,
    facts: list[dict[str, Any]],
    allowed: list[str],
    expected_bullet_count: int | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    allowed_set = {str(x).strip() for x in allowed if str(x).strip()}
    if not cfg.allow_deterministic_graph_render or not allowed_set:
        return out
    target_count = (
        int(expected_bullet_count)
        if expected_bullet_count is not None
        else resolve_role_episode_expected_bullet_count(cfg, facts=facts, allowed=allowed)
    )
    for fact in facts:
        fid = str(fact.get("fact_id") or fact.get("candidate_fact_id") or "")
        if fid not in allowed_set:
            continue
        text = _bullet_sentence(str(fact.get("claim_text") or fact.get("text") or ""))
        if not text:
            continue
        idx = len(out)
        out.append(
            {
                "bullet_id": f"{cfg.bullet_prefix}_{idx + 1:03d}",
                "bullet_text": text,
                "source_fact_ids": [fid],
            }
        )
        if len(out) >= target_count:
            break
    return out


def _fact_id_from_row(fact: dict[str, Any]) -> str:
    return str(fact.get("fact_id") or fact.get("candidate_fact_id") or "").strip()

