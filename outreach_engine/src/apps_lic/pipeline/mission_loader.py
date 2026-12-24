"""Polymorphic Mission and Opportunity Loader for outreach_engine."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Tuple

from apps_lic.domain.models import (
    DEFAULT_RECIPIENT_CLASS,
    DEFAULT_RECIPIENT_TITLES,
    CandidateProfile,
    CandidateProfileLoader,
    RecipientClass,
    RelationshipDistance,
    TargetOpportunity,
    parse_relationship_distance,
    require_only_known_sender_keys,
    resolve_recipient_class,
)
from infrastructure.config.career_record_reader import CareerRecordError

# What sender_profile may hold. "title" and "target_title" name the role being sought, not a job that was held.
_SENDER_PROFILE_KEYS = frozenset(
    {"name", "title", "target_title", "key_competencies", "linkedin_url", "github_url", "phone", "email", "location",
     "career_record_ids"}
)
_SENDER_CLAIM_KEYS = frozenset(
    {"verified_facts", "candidate_facts", "current_title", "current_employer", "candidate_background", "candidate_summary"}
)

# A briefing title reads "Company (TICKER) - Role targeting brief", with a hyphen or a longer dash.
_TITLE_SEPARATOR_RE = re.compile(r"\s+[-\u2013\u2014]\s+")
_TITLE_SUFFIX_RE = re.compile(r"\s+(?:targeting brief|briefing|brief)\s*$", re.IGNORECASE)
_TRAILING_PARENTHESES_RE = re.compile(r"\s*\([^()]*\)\s*$")


def _split_briefing_title(line: str) -> tuple[str, str] | None:
    """Return (company, role) from a briefing title line, or None when the line is not such a title."""
    clean = _TITLE_SUFFIX_RE.sub("", line.lstrip("#").strip())
    parts = _TITLE_SEPARATOR_RE.split(clean, maxsplit=1)
    if len(parts) != 2:
        return None
    # The ticker after the company and the context note after the role are not part of either name.
    company, role = (_TRAILING_PARENTHESES_RE.sub("", part).strip() for part in parts)
    return (company, role) if company and role else None


class MissionLoader:
    """Loads and standardizes candidate profiles and target opportunities."""

    @staticmethod
    def load_from_file(brief_path: str | Path) -> Tuple[CandidateProfile, TargetOpportunity]:
        path = Path(brief_path)
        if not path.is_file():
            repo_root = Path(__file__).resolve().parent.parent.parent.parent
            cand = repo_root / path
            if cand.is_file():
                path = cand
            else:
                raise FileNotFoundError(f"Brief/mission file not found: {brief_path}")

        content = path.read_text(encoding="utf-8")
        if path.suffix.lower() in (".md", ".txt"):
            return MissionLoader.load_from_text(content, default_id=path.stem)
        if path.suffix.lower() in (".yaml", ".yml"):
            import yaml

            try:
                data = yaml.safe_load(content)
            except Exception as exc:
                raise ValueError(f"Corrupted YAML in mission file {brief_path}: {exc}") from exc
            if not isinstance(data, dict):
                raise ValueError(f"Expected dictionary payload in YAML file {brief_path}, got {type(data).__name__}")
            return MissionLoader.load_from_dict(data, default_id=path.stem)
        if path.suffix.lower() == ".json":
            try:
                data = json.loads(content)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Corrupted JSON in mission file {brief_path}: {exc}") from exc
            return MissionLoader.load_from_dict(data, default_id=path.stem)

        try:
            data = json.loads(content)
            return MissionLoader.load_from_dict(data, default_id=path.stem)
        except json.JSONDecodeError:
            return MissionLoader.load_from_text(content, default_id=path.stem)

    @staticmethod
    def _coerce_str_list(raw: Any) -> list[str]:
        if raw is None:
            return []
        if isinstance(raw, str):
            s = raw.strip()
            return [s] if s else []
        if isinstance(raw, (list, tuple, set)):
            return [str(x).strip() for x in raw if str(x).strip()]
        return []

    @staticmethod
    def load_from_text(text: str, default_id: str = "mission_01") -> Tuple[CandidateProfile, TargetOpportunity]:
        from apps_lic.integrations.apps_research_bridge import _extract_priorities_from_text

        clean_text = text.strip()
        priorities = _extract_priorities_from_text(clean_text)

        # Detect company name and role title
        company_name = "Target Company"
        role_title = "Head of Engineering"

        first_line = clean_text.splitlines()[0].strip() if clean_text.splitlines() else ""
        title_parts = _split_briefing_title(first_line)
        if title_parts:
            c_cand, r_cand = title_parts
            if c_cand and not c_cand.lower().startswith(("briefing", "executive", "strategic", "overview", "table")):
                company_name = c_cand
            if r_cand and not r_cand.lower().startswith(("targeting", "brief", "notes")):
                role_title = r_cand
        else:
            for m in re.finditer(r"^#+\s*(.+)$", clean_text, re.MULTILINE):
                header = m.group(1).strip()
                if header.lower().startswith((
                    "jd complement", "company dna", "company strategy", "do not use",
                    "positioning", "outreach", "leadership", "ai, data", "partnership", "recent events"
                )):
                    continue
                if ":" in header:
                    cand = header.split(":", 1)[1].strip()
                elif _TITLE_SEPARATOR_RE.search(header):
                    cand = _TITLE_SEPARATOR_RE.split(header, maxsplit=1)[0].strip()
                else:
                    cand = header
                cand = re.sub(r"(?i)^(?:targeting brief|company briefing|briefing for|research brief)\s*", "", cand).strip()
                if cand and not cand.lower().startswith(("briefing", "executive", "strategic", "overview", "table")):
                    company_name = cand
                    break

        candidate = CandidateProfileLoader.load_default(
            overrides={
                "candidate_id": f"cand_{default_id}",
                "target_title": role_title,
            }
        )
        opportunity = TargetOpportunity(
            opportunity_id=f"opp_{default_id}",
            company_name=company_name,
            role_title=role_title,
            industry="Enterprise Technology",
            recipient_name=DEFAULT_RECIPIENT_TITLES[DEFAULT_RECIPIENT_CLASS],
            recipient_title=DEFAULT_RECIPIENT_TITLES[DEFAULT_RECIPIENT_CLASS],
            recipient_class=DEFAULT_RECIPIENT_CLASS,
            relationship_distance=RelationshipDistance.COLD,
            strategic_priorities=priorities,
            briefing_text=clean_text,
        )
        return candidate, opportunity

    @staticmethod
    def _sender_record_ids(*sources: Dict[str, Any]) -> Any:
        """The career records a mission chooses, or None for the profile's own list.

        A mission may not state facts about the sender or the sender's current job.
        """
        chosen = None
        for source in sources:
            stated = sorted(k for k in _SENDER_CLAIM_KEYS if source.get(k))
            if stated:
                raise CareerRecordError(
                    f"A mission may not state {', '.join(stated)} for the sender. The sender's facts "
                    "come only from the career records and the title and employer from the "
                    "base resume: list career_record_ids instead."
                )
            if chosen is None:
                chosen = source.get("career_record_ids")
        return chosen

    @staticmethod
    def load_from_dict(data: Dict[str, Any], default_id: str = "mission_01") -> Tuple[CandidateProfile, TargetOpportunity]:
        if not isinstance(data, dict):
            raise ValueError(f"Expected dictionary payload, got {type(data).__name__}")

        # Structure 1: Full mission fixture (e.g. charles_truist_mission.json)
        if "sender_profile" in data and "recipient_profile" in data:
            sp = data.get("sender_profile") if isinstance(data.get("sender_profile"), dict) else {}
            rp = data.get("recipient_profile") if isinstance(data.get("recipient_profile"), dict) else {}
            jd = data.get("job_description") if isinstance(data.get("job_description"), dict) else {}
            default_cand = CandidateProfileLoader.load_default()

            require_only_known_sender_keys(sp, _SENDER_PROFILE_KEYS, "sender_profile")
            raw_comps = sp.get("key_competencies")
            overrides: dict[str, Any] = {
                "candidate_id": f"cand_{default_id}",
                "full_name": sp.get("name") or None,
                "target_title": sp.get("target_title") or sp.get("title") or jd.get("title") or default_cand.target_title,
                "career_record_ids": MissionLoader._sender_record_ids(sp, data),
                "key_competencies": MissionLoader._coerce_str_list(raw_comps) if raw_comps is not None else None,
                "linkedin_url": sp.get("linkedin_url") or None,
                "github_url": sp.get("github_url") or None,
                "phone": sp.get("phone") or None,
                "email": sp.get("email") or None,
                "location": sp.get("location") or None,
            }
            candidate = CandidateProfileLoader.load_default(overrides=overrides)

            company_name = rp.get("company") or jd.get("company") or "Target Company"
            company_context = jd.get("company_context", "")

            priorities = MissionLoader._coerce_str_list(jd.get("strategic_priorities") or data.get("strategic_priorities"))
            if jd.get("responsibilities"):
                priorities.extend(MissionLoader._coerce_str_list(jd["responsibilities"]))
            if jd.get("summary"):
                priorities.append(str(jd["summary"]).strip())

            r_class = resolve_recipient_class(
                rp.get("recipient_class") or data.get("recipient_class"), rp.get("title"),
                name=rp.get("name"), briefing=company_context,
            )
            rel_dist = parse_relationship_distance(
                rp.get("relationship_distance") or data.get("relationship_distance")
            )

            opportunity = TargetOpportunity(
                opportunity_id=f"opp_{default_id}",
                company_name=company_name,
                role_title=jd.get("title", "Head of Enterprise Strategy"),
                industry=str(jd.get("industry") or rp.get("industry") or "Banking & Financial Services"),
                recipient_name=rp.get("name") or DEFAULT_RECIPIENT_TITLES[r_class],
                recipient_title=rp.get("title") or DEFAULT_RECIPIENT_TITLES[r_class],
                recipient_class=r_class,
                relationship_distance=rel_dist,
                strategic_priorities=priorities,
                briefing_text=company_context,
            )
            return candidate, opportunity

        # Structure 2: Simple brief (e.g. truist_pascal_brief.json)
        if "recipient_company" in data:
            from apps_lic.integrations.apps_research_bridge import _extract_priorities_from_text

            freeform = str(data.get("freeform_text", "")).strip()
            priorities = MissionLoader._coerce_str_list(data.get("strategic_priorities"))
            if not priorities and freeform:
                priorities = _extract_priorities_from_text(freeform)
            if not priorities:
                priorities = ["Core platform modernization"]

            # Classify recipient
            recipient_title = str(data.get("recipient_title") or "Head of Engineering").strip()
            r_class = resolve_recipient_class(
                data.get("recipient_class"), recipient_title, name=data.get("recipient_name"), briefing=freeform
            )
            rel_dist = parse_relationship_distance(data.get("relationship_distance"))

            default_cand = CandidateProfileLoader.load_default()
            overrides = {
                "candidate_id": f"cand_{default_id}",
                "full_name": data.get("candidate_name") or default_cand.full_name,
                "target_title": data.get("candidate_title") or data.get("target_title") or data.get("target_role") or default_cand.target_title,
                "career_record_ids": MissionLoader._sender_record_ids(data),
            }
            candidate = CandidateProfileLoader.load_default(overrides=overrides)
            opportunity = TargetOpportunity(
                opportunity_id=f"opp_{default_id}",
                company_name=str(data.get("recipient_company") or "Target Company").strip(),
                role_title=str(data.get("target_role") or "Engineering Leader").strip(),
                industry="Financial Services & Banking",
                recipient_name=str(data.get("recipient_name") or DEFAULT_RECIPIENT_TITLES[r_class]).strip(),
                recipient_title=recipient_title,
                recipient_class=r_class,
                relationship_distance=rel_dist,
                strategic_priorities=priorities,
                briefing_text=freeform,
            )
            return candidate, opportunity

        # Structure 3: apps_research handoff envelope format
        if isinstance(data.get("payload"), dict) and "company_brief" in (data.get("payload") or {}):
            payload = data["payload"]
            role = payload.get("role_title") or payload.get("target_title") or payload.get("role") or "Head of Engineering"
            candidate = CandidateProfileLoader.load_default(
                overrides={
                    "candidate_id": f"cand_{default_id}",
                    "full_name": payload.get("candidate_name") or None,
                    "target_title": payload.get("target_title") or role,
                    "career_record_ids": MissionLoader._sender_record_ids(payload, data),
                }
            )
            target_co = str(payload.get("company_name") or payload.get("target_company") or "Target Enterprise").strip()
            strat_p = (
                MissionLoader._coerce_str_list(payload.get("role_areas_of_focus"))
                or MissionLoader._coerce_str_list(payload.get("industry_trends"))
            )
            opportunity = TargetOpportunity(
                opportunity_id=f"opp_{default_id}",
                company_name=target_co,
                role_title=role,
                industry="Enterprise Technology",
                recipient_name=DEFAULT_RECIPIENT_TITLES[RecipientClass.TALENT_PARTNER],
                recipient_title=DEFAULT_RECIPIENT_TITLES[RecipientClass.TALENT_PARTNER],
                recipient_class=RecipientClass.TALENT_PARTNER,
                relationship_distance=RelationshipDistance.COLD,
                strategic_priorities=strat_p,
                briefing_text=payload.get("company_brief", ""),
            )
            return candidate, opportunity

        raise ValueError("Unrecognized brief structure in data payload")


__all__ = ["MissionLoader"]
