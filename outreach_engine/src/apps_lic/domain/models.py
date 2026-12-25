"""Core domain models for Lifecycle Intelligence & Communication."""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field, fields, replace
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

from infrastructure.config.base_resume_contact import load_base_resume_contact
from infrastructure.config.base_resume_reader import base_resume_fingerprint, load_base_resume
from infrastructure.config.career_record_reader import CareerRecordError, career_records_fingerprint, load_career_records
from infrastructure.config.env_loader import get_env_str


class ChannelType(str, Enum):
    LINKEDIN_INMAIL = "inmail"
    LINKEDIN_CONNECTION = "connection_note"
    EMAIL = "email"
    FOLLOW_UP = "follow_up"


class AudiencePersona(str, Enum):
    EXECUTIVE_CONTACT = "executive_contact"
    EXECUTIVE_RECRUITER = "executive_recruiter"


class RecipientClass(str, Enum):
    TALENT_PARTNER = "talent_partner"
    HIRING_MANAGER = "hiring_manager"
    EXECUTIVE_PEER = "executive_peer"
    BOARD_MEMBER = "board_member"


class RelationshipDistance(str, Enum):
    COLD = "cold"
    FIRST_DEGREE = "1st_degree"
    SECOND_DEGREE = "2nd_degree"
    WARM_REFERRAL = "warm_referral"
    FORMER_COLLEAGUE = "former_colleague"


# What a recipient is called when the brief gives no title or no name.
DEFAULT_RECIPIENT_TITLES: Dict[RecipientClass, str] = {
    RecipientClass.TALENT_PARTNER: "Talent Partner",
    RecipientClass.HIRING_MANAGER: "Hiring Leader",
    RecipientClass.EXECUTIVE_PEER: "Senior Executive",
    RecipientClass.BOARD_MEMBER: "Board Member",
}
# The one recipient type every entry point uses when nothing says who the reader is.
DEFAULT_RECIPIENT_CLASS: RecipientClass = RecipientClass.HIRING_MANAGER

_C_LEVEL = r"(?:ceo|cto|cio|cfo|coo|cdo|cpo|cro|cmo|ciso|cito|caio|caido|cdao)"
_FORMER_JOB_RE = re.compile(r"^\s*(?:(?:former|formerly|retired|previously|past)\b|ex[ -])")
_TITLE_PART_RE = re.compile(r"[,;/|()]|\s[-\u2013\u2014]\s|\band\b|&")
# "Office of the CTO", "CIO practice": the title belongs to someone who works for, or with, that executive.
_SUPPORTS_C_LEVEL_RE = re.compile(
    rf"\b(?:office of|to|for|reports to|reporting to) (?:the )?{_C_LEVEL}\b|\b{_C_LEVEL} (?:practice|org|organization|office)\b"
)
_CHIEF_OFFICER_RE = re.compile(r"^chief (?:\w+ ){0,5}?officer\b(?! (?:practice|search|recruit\w*|roles?|org|organization)\b)")
_RECRUITER_RE = re.compile(
    r"\b(?:recruit(?:er|ers|ing|ment)|sourcer|headhunter|executive search|search (?:consultant|partner)|"
    r"talent (?:acquisition|partner|sourcing|scout))\b"
)
_HIRING_RE = re.compile(r"\bhiring (?:manager|leader|lead|executive|director)\b")
_BOARD_SEAT_RE = re.compile(
    r"\b(?:(?:member|director) of the board|member board of directors|board (?:member|director|trustee|advis[eo]r|observer)|"
    r"(?:independent|non executive|nonexecutive|outside) director)\b"
)
_C_SUITE_RE = re.compile(rf"\b(?:chief|c level|c suite|{_C_LEVEL})\b")
_CHAIR_RE = re.compile(r"\b(?<!vice )chair(?:man|woman|person)?\b|^board$")
_SENIOR_RE = re.compile(
    r"\b(?:(?:executive|senior) vice president|(?<!vice )president|vice chair(?:man|woman)?|founder|senior executive)\b"
)


def _plain_words(raw: Any) -> str:
    return re.sub(r"[\W_]+", " ", str(raw or "").lower()).strip()


def same_words(left: Any, right: Any) -> bool:
    """Whether two names or titles differ at most in capitals, spacing and punctuation."""
    return _plain_words(left) == _plain_words(right)


def _plain_title(title: Any) -> str:
    """A job title in plain words: jobs once held are left out and short forms of vice president are spelled out."""
    text = str(title or "").lower()
    current = [part for part in _TITLE_PART_RE.split(text) if part.strip() and not _FORMER_JOB_RE.match(part)]
    words = _plain_words(" ".join(current) or text)
    for short, full in (("svp", "senior vp"), ("evp", "executive vp"), ("sr", "senior"), ("vp", "vice president")):
        words = re.sub(rf"\b{short}\b", full, words)
    return words


def recipient_class_from_title(title: Any) -> Optional[RecipientClass]:
    """Read the recipient type from a job title, matching whole words; None when the title does not say.

    Recruiter words win over the executives a recruiter serves. Between a board seat and an executive
    job, the one named first wins.
    """
    words = _plain_title(title)
    if _CHIEF_OFFICER_RE.search(words):
        return RecipientClass.EXECUTIVE_PEER
    if _RECRUITER_RE.search(words):
        return RecipientClass.TALENT_PARTNER
    if _HIRING_RE.search(words):
        return RecipientClass.HIRING_MANAGER
    words = _SUPPORTS_C_LEVEL_RE.sub(" ", words)
    seat, c_suite = _BOARD_SEAT_RE.search(words), _C_SUITE_RE.search(words)
    if seat and (c_suite is None or seat.start() < c_suite.start()):
        return RecipientClass.BOARD_MEMBER
    if c_suite:
        return RecipientClass.EXECUTIVE_PEER
    if re.search(r"\btalent\b", words):
        return RecipientClass.TALENT_PARTNER
    if _CHAIR_RE.search(words):
        return RecipientClass.BOARD_MEMBER
    if _SENIOR_RE.search(words):
        return RecipientClass.EXECUTIVE_PEER
    return None


def parse_recipient_class(raw: Any) -> RecipientClass:
    """Parse a recipient type named in a brief or a flag; text that names none of the four raises ValueError."""
    if isinstance(raw, RecipientClass):
        return raw
    named = recipient_class_from_title(raw)
    if named is not None:
        return named
    words = _plain_words(raw)
    if re.search(r"\b(?:hiring|manager)\b", words):
        return RecipientClass.HIRING_MANAGER
    if re.search(r"\b(?:executive|exec|peer)\b", words):
        return RecipientClass.EXECUTIVE_PEER
    raise ValueError(f"Unknown recipient class {raw!r}; use one of {[c.value for c in RecipientClass]}.")


# The role's own reporting line: "This role reports to ...", or "Reports to ..." opening a line or a table cell.
# Anywhere else, "reports to" has somebody else as its subject.
_REPORTS_TO_RE = re.compile(
    r"(?:^[\s>#*_\-\u2022]*(?:\d+[.)]\s*)?(?:reports|reporting)|^[\s>#*_\-\u2022]*(?:role|position)(?: reports)"
    r"|\b(?:you|the (?:successful|selected) candidate) (?:reports?|will report)"
    r"|\b(?:the|this) (?:role|position|job|post) (?:reports|reporting|will report))"
    r" (?:directly )?(?:in)?to\b[\s:*_]*(?P<manager>.*)",
    re.IGNORECASE,
)
# "Dr." and "M." do not end a sentence.
_SHORT_FORM_STOP_RE = re.compile(r"\b(dr|mr|mrs|ms|prof|rev|hon|jr|sr|[a-z])\.", re.IGNORECASE)


def _names_person(manager: str, given: str, surname: str) -> bool:
    """Whether ``manager``, such as "CIO Ana M. Lopez", names this person and not only someone with the surname."""
    words = [w for w in _plain_words(re.sub(r"['\u2019]s\b", " possessive", manager)).split() if w not in _HONORIFICS]
    for at, word in enumerate(words):
        if word != surname or words[at + 1 : at + 2] == ["possessive"]:
            continue
        before = [w for w in words[:at] if len(w) > 1]
        initials = [w for w in words[:at] if len(w) == 1]
        if given and given in before:
            named_after = before[: before.index(given)]
        elif not given or not before or before[-1] in _ROLE_WORDS:
            if given and initials and initials[0] != given[0]:
                continue
            named_after = before
        else:
            continue
        # "the deputy of Ana Lopez" is another person.
        if named_after[-1:] not in (["of"], ["under"], ["for"], ["with"], ["by"], ["from"]):
            return True
    return False


def _role_reports_to(name: Any, briefing: Any) -> bool:
    """Whether the briefing says the role itself reports to this person ("| Reports to CITO Ana Lopez |")."""
    if is_stand_in_name(name):
        return False
    person = [w for part in split_person_name(name)[1] for w in _plain_words(part).split()]
    if not person:
        return False
    given, surname = (person[0] if len(person) > 1 else ""), person[-1]
    cells = [c for c in re.split(r"[\n|]", str(briefing or "")) if _plain_words(c)]
    for at, cell in enumerate(cells):
        match = _REPORTS_TO_RE.search(cell)
        if match is None:
            continue
        # A heading or a table label holds only "Reports to"; the name is in the next line or cell.
        manager = match.group("manager") if _plain_words(match.group("manager")) else " ".join(cells[at + 1 : at + 2])
        parts = [p for p in re.split(r"[,;(]|\.(?=\s|$)", _SHORT_FORM_STOP_RE.sub(r"\1", manager)) if _plain_words(p)]
        # "CIO, Ana Lopez" gives the title first; otherwise what follows the first comma is not the manager.
        if len(parts) > 1 and _plain_words(parts[0]).split()[-1] in _ROLE_WORDS:
            parts = parts[1:]
        if parts and _names_person(parts[0], given, surname):
            return True
    return False


def resolve_recipient_class(
    named: Any, title: Any, persona: AudiencePersona | None = None, *, name: Any = "", briefing: Any = ""
) -> RecipientClass:
    """The recipient type every entry point uses.

    It is the type named, else a hiring manager for an executive the role reports to, else the one the title
    shows, else a recruiter when the caller asked for the recruiter persona, else the shared default.
    """
    if named is not None and str(named).strip():
        return parse_recipient_class(named)
    shown = recipient_class_from_title(title)
    if shown is None and persona == AudiencePersona.EXECUTIVE_RECRUITER:
        return RecipientClass.TALENT_PARTNER
    if shown == RecipientClass.EXECUTIVE_PEER and _role_reports_to(name, briefing):
        return RecipientClass.HIRING_MANAGER
    return shown or DEFAULT_RECIPIENT_CLASS


# Words that name a job or a group. A recipient "name" that holds one is a stand-in, not a person.
_ROLE_WORDS = frozenset(
    {"executive", "hiring", "leader", "leaders", "talent", "lead", "partner", "stakeholder", "team", "recruiter",
     "recruiting", "manager", "board", "member", "head", "chief", "officer", "president", "vice", "vp", "svp", "evp",
     "avp", "director", "search", "committee", "founder", "chair", "chairman", "chairwoman", "chairperson",
     "ceo", "cto", "cio", "cfo", "coo", "cdo", "cpo", "cro", "cmo", "ciso", "cito", "caio", "caido", "cdao"}
)
_NO_NAME = frozenset({"", "tbd", "tba", "unknown", "n a", "na", "none", "null", "to be determined", "to be confirmed", "not known"})


def names_a_role(text: Any) -> bool:
    """True when ``text`` holds a job word, such as ``VP Engineering`` or ``Search Committee``."""
    return bool(_ROLE_WORDS & set(_plain_words(text).split()))


def recipient_name_parts(name: Any) -> List[str]:
    """A recipient name split at commas and spaced dashes, without remarks in parentheses; the first part may be blank."""
    text = re.sub(r"\([^)]*\)", " ", str(name or ""))
    return [part.strip() for part in re.split(r",|\s[-\u2013\u2014|]\s", text)]


_HONORIFICS = frozenset({"dr", "mr", "mrs", "ms", "miss", "mx", "prof", "professor", "sir", "dame", "lord", "lady", "rev", "hon"})
_CREDENTIALS = frozenset(
    {"phd", "dphil", "md", "do", "dds", "jd", "esq", "mba", "ms", "msc", "ma", "ba", "bs", "bsc", "cpa", "cfa", "caia", "frm",
     "pmp", "pe", "rn", "cissp", "cisa", "cism", "ccp", "fsa", "asa", "shrm", "sphr", "phr", "jr", "sr", "ii", "iii", "iv"}
)


def split_person_name(name: Any) -> tuple[str, List[str]]:
    """A person's honorific and names in speaking order, without remarks, credentials and suffixes.

    "Morris, Charles" is read last name first.
    """
    def bare(token: str) -> str:
        return re.sub(r"[^\w]", "", token).lower()

    first, *rest = recipient_name_parts(name)
    tokens = first.split()
    if len([t for t in tokens if bare(t) not in _HONORIFICS]) == 1:
        # One word before the comma is a last name; the first name follows, unless that is a job or a credential.
        given = [t for part in rest if not names_a_role(part) for t in part.split() if bare(t) not in _CREDENTIALS]
        tokens = [*given, *tokens]
    honorific = next((t for t in tokens if bare(t) in _HONORIFICS), "")
    names = [t for t in tokens if bare(t) not in _HONORIFICS]
    while len(names) > 1 and bare(names[-1]) in _CREDENTIALS:
        names.pop()
    return honorific, names


def is_stand_in_name(name: Any) -> bool:
    """True when a recipient name is blank, unknown or a role such as ``Executive Hiring Leader``."""
    first = recipient_name_parts(name)[0]
    return _plain_words(name) in _NO_NAME or _plain_words(first) in _NO_NAME or names_a_role(first)


_NO_TIE_RE = re.compile(r"\b(?:no|not|non|never|without|isn t|aren t|wasn t)\b")
_KNOWN_TIES: tuple[tuple[re.Pattern[str], RelationshipDistance], ...] = (
    (re.compile(r"(?:an? |my )?former (?:colleague|co ?worker)"), RelationshipDistance.FORMER_COLLEAGUE),
    (re.compile(r"(?:an? |via )?(?:warm (?:intro|introduction|referral)|referral)"), RelationshipDistance.WARM_REFERRAL),
    (re.compile(r"(?:an? )?(?:second|2nd)(?: degree)?(?: connection)?"), RelationshipDistance.SECOND_DEGREE),
    (re.compile(r"(?:an? )?(?:first|1st)(?: degree)?(?: connection)?"), RelationshipDistance.FIRST_DEGREE),
)


def parse_relationship_distance(raw: Any) -> RelationshipDistance:
    """Parse a relationship written in one of the known forms.

    Anything else is cold, because a draft must not claim a tie that may not exist.
    """
    if isinstance(raw, RelationshipDistance):
        return raw
    words = _plain_words(raw)
    if not _NO_TIE_RE.search(words):
        for form, distance in _KNOWN_TIES:
            if form.fullmatch(words):
                return distance
    return RelationshipDistance.COLD


def persona_for_recipient(recipient_class: RecipientClass) -> AudiencePersona:
    """The drafting persona a recipient type uses when the caller names none."""
    if recipient_class == RecipientClass.TALENT_PARTNER:
        return AudiencePersona.EXECUTIVE_RECRUITER
    return AudiencePersona.EXECUTIVE_CONTACT


def require_matching_persona(persona: AudiencePersona | None, recipient_class: RecipientClass) -> None:
    """Refuse a drafting persona that belongs to another recipient type; the note would mix two readers."""
    if persona is not None and persona != persona_for_recipient(recipient_class):
        raise ValueError(
            f"Audience {persona.value} does not match recipient type {recipient_class.value}. "
            "Name the recipient type, or leave the audience out so it follows the recipient."
        )


@dataclass(frozen=True)
class CandidateFact:
    """A factual candidate claim or metric bound to source evidence."""
    fact_id: str
    category: str
    statement: str
    metric: Optional[str] = None
    source_reference: Optional[str] = None
    # The job this fact comes from; blank for facts that did not come from the career records.
    employer: str = ""
    role_title: str = ""
    dates: str = ""

    @property
    def held_job(self) -> str:
        """The job behind this fact, such as ``Partner at IBM, 2017-04 to 2022-10``; blank when unknown."""
        job = " at ".join(part for part in (self.role_title, self.employer) if part)
        return ", ".join(part for part in (job, self.dates) if part)

    @property
    def evidence_text(self) -> str:
        """The fact as the writer and the judge both see it: statement, metric and the job it comes from."""
        text = self.statement
        if self.metric:
            text += f" (metric: {self.metric})"
        if self.held_job:
            text += f" (job: {self.held_job})"
        return text

    @property
    def has_provenance(self) -> bool:
        """True only if this fact is bound to non-empty source evidence."""
        return bool(self.source_reference and str(self.source_reference).strip())


@dataclass(frozen=True)
class CandidateProfile:
    """The authoritative candidate dossier containing candidate facts and competencies.

    ``target_title`` is the role being sought. It is never a job the candidate has held; the held job
    is ``current_title`` at ``current_employer``.
    """
    candidate_id: str
    full_name: str
    target_title: str
    executive_summary: str = ""
    verified_facts: List[CandidateFact] = field(default_factory=list)
    key_competencies: List[str] = field(default_factory=list)
    current_title: str = ""
    current_employer: str = ""
    linkedin_url: str = ""
    github_url: str = ""
    phone: str = ""
    email: str = ""
    location: str = ""

    @property
    def current_role(self) -> str:
        """Current title and employer for signatures and exports; never the role being sought."""
        return ", ".join(part for part in (self.current_title, self.current_employer) if part)

    @property
    def grounded_facts(self) -> List[CandidateFact]:
        """Returns only candidate facts that are strictly bound to source evidence."""
        return [f for f in self.verified_facts if f.has_provenance]


# What a file may say about the sender. Facts come only from the career records, and
# titles held and employers only from the base resume.
PROFILE_FILE_KEYS: frozenset[str] = frozenset(
    {"schema_version", "candidate_id", "full_name", "name", "target_title", "key_competencies", "linkedin_url", "linkedin",
     "github_url", "github", "phone", "email", "location", "career_record_ids"}
)
# The base resume header is the one place the sender's own contact details are kept.
_CONTACT_FILE_KEYS: frozenset[str] = frozenset(
    {"linkedin_url", "linkedin", "github_url", "github", "phone", "email", "location"}
)
_NEVER_STATED_BY_CALLERS: frozenset[str] = frozenset(
    {"verified_facts", "current_title", "current_employer", "executive_summary"}
)


def require_only_known_sender_keys(data: Dict[str, Any], allowed: frozenset[str], where: str) -> None:
    """Refuse a file that states its own facts, title or employer for the sender instead of career record ids."""
    extra = sorted(str(k) for k, v in data.items() if k not in allowed and v not in (None, "", [], {}))
    if extra:
        raise CareerRecordError(
            f"{where} may not state {', '.join(extra)} for the sender. The sender's facts come only from the "
            f"career records: list career_record_ids instead. Titles, employers and contact details come "
            f"from the base resume. Allowed keys: {', '.join(sorted(allowed))}."
        )


class CandidateProfileLoader:
    """Authoritative loader for candidate profiles.

    The profile file holds the career record ids outreach may use. Facts are read from the approved
    career records; the base resume supplies the sender's name and contact details and the job behind each
    fact (employer, title, dates).
    """

    _lock = threading.Lock()
    _cached_profile: Optional[CandidateProfile] = None
    _cached_key: Optional[tuple[Any, ...]] = None

    @classmethod
    def _resolve_profile_path(cls, explicit_path: Path | str | None = None) -> Path:
        if explicit_path is not None:
            return Path(explicit_path).resolve()
        env_override = get_env_str("OUTREACH_CANDIDATE_PROFILE_PATH")
        if env_override:
            p = Path(env_override).resolve()
            if p.is_file():
                return p
        pkg_root = Path(__file__).resolve().parent.parent.parent.parent
        default_path = pkg_root / "config" / "candidate_profile.json"
        return default_path

    @staticmethod
    def _facts_from_career_records(raw_ids: Any) -> List[CandidateFact]:
        if not isinstance(raw_ids, list) or not raw_ids:
            raise CareerRecordError("career_record_ids must be a non-empty list of career record ids.")
        records = load_career_records()
        facts: List[CandidateFact] = []
        for record_id in dict.fromkeys(str(x) for x in raw_ids):
            record = records.find(record_id)
            facts.append(
                CandidateFact(
                    fact_id=record.record_id,
                    category=record.domain or "experience",
                    statement=record.statement,
                    metric="; ".join(record.results) or None,
                    source_reference=record.source_reference,
                    employer=record.job.employer,
                    role_title=record.job.title,
                    dates=record.job.dates,
                )
            )
        return facts

    @classmethod
    def load_from_dict(cls, data: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None) -> CandidateProfile:
        """Build the profile. Facts come from the career records, the current job from the base resume."""
        require_only_known_sender_keys(data, PROFILE_FILE_KEYS, "The candidate profile file")
        facts = cls._facts_from_career_records(data.get("career_record_ids"))
        current_job = load_base_resume().current_job
        contact = load_base_resume_contact()
        full_name = str(data.get("full_name") or data.get("name") or contact.full_name)
        own_details: Dict[str, str] = {}
        if _plain_words(full_name) == _plain_words(contact.full_name):
            require_only_known_sender_keys(
                data, PROFILE_FILE_KEYS - _CONTACT_FILE_KEYS, "The candidate profile file"
            )
            own_details = {
                "linkedin_url": contact.linkedin_url,
                "github_url": contact.github_url,
                "phone": contact.phone,
                "email": contact.email,
                "location": contact.location,
            }
        profile_data: Dict[str, Any] = {
            "candidate_id": str(data.get("candidate_id", "cand_exec")),
            "full_name": full_name,
            "target_title": str(data.get("target_title") or ""),
            "current_title": current_job.title,
            "current_employer": current_job.employer,
            "executive_summary": "",
            "verified_facts": facts,
            "key_competencies": list(data.get("key_competencies") or []),
            "linkedin_url": str(data.get("linkedin_url") or data.get("linkedin") or ""),
            "github_url": str(data.get("github_url") or data.get("github") or ""),
            "phone": str(data.get("phone") or ""),
            "email": str(data.get("email") or ""),
            "location": str(data.get("location") or ""),
            **own_details,
        }
        if overrides:
            stated = sorted(k for k in _NEVER_STATED_BY_CALLERS if overrides.get(k))
            if stated:
                raise CareerRecordError(
                    f"{', '.join(stated)} may not be overridden: the sender's facts come only from the career "
                    "records and the current job from the base resume. Pass career_record_ids to choose facts, "
                    "or build a CandidateProfile directly."
                )
            if overrides.get("career_record_ids") is not None:
                profile_data["verified_facts"] = cls._facts_from_career_records(overrides["career_record_ids"])
            if _plain_words(overrides.get("full_name") or profile_data["full_name"]) != _plain_words(profile_data["full_name"]):
                # The current job in the base resume belongs to the person the profile names.
                profile_data["current_title"] = profile_data["current_employer"] = ""
            valid_keys = {f.name for f in fields(CandidateProfile)}
            for k, v in overrides.items():
                if v is not None and k in valid_keys:
                    profile_data[k] = v

        return CandidateProfile(**profile_data)

    @classmethod
    def load_default(
        cls,
        config_path: Path | str | None = None,
        overrides: Optional[Dict[str, Any]] = None,
    ) -> CandidateProfile:
        resolved = cls._resolve_profile_path(config_path)
        if not resolved.is_file():
            raise FileNotFoundError(f"Candidate profile not found: {resolved}")

        cache_key = (resolved, resolved.stat().st_mtime_ns, base_resume_fingerprint(), career_records_fingerprint())
        with cls._lock:
            if cls._cached_profile is not None and cls._cached_key == cache_key and not overrides:
                return replace(
                    cls._cached_profile,
                    verified_facts=list(cls._cached_profile.verified_facts),
                )

            try:
                data = json.loads(resolved.read_text(encoding="utf-8"))
            except Exception as exc:
                raise RuntimeError(f"Failed to parse candidate profile JSON from {resolved}: {exc}") from exc

            profile = cls.load_from_dict(data, overrides)
            if not overrides:
                cls._cached_profile = profile
                cls._cached_key = cache_key
            return replace(profile, verified_facts=list(profile.verified_facts))

    @classmethod
    def clear_cache(cls) -> None:
        with cls._lock:
            cls._cached_profile = None
            cls._cached_key = None


_UNSET_RESOLUTION: Any = object()


@dataclass(frozen=True)
class TargetOpportunity:
    """Target context and recipient brief for outbound messaging."""
    opportunity_id: str
    company_name: str
    role_title: str
    industry: str
    recipient_name: str
    recipient_title: str
    recipient_class: RecipientClass = RecipientClass.HIRING_MANAGER
    relationship_distance: RelationshipDistance = RelationshipDistance.COLD
    strategic_priorities: List[str] = field(default_factory=list)
    briefing_text: str = ""
    research_digest: str = ""
    evidence_items: List[Dict[str, Any]] = field(default_factory=list)
    sealed_resolution: Optional[Dict[str, Any]] = _UNSET_RESOLUTION

    def __post_init__(self) -> None:
        if self.sealed_resolution is _UNSET_RESOLUTION:
            object.__setattr__(self, "sealed_resolution", None)
            object.__setattr__(self, "_explicit_unsealed", False)
        else:
            object.__setattr__(self, "_explicit_unsealed", self.sealed_resolution is None)
        c_name = str(self.company_name or "Target Company").strip()
        recipient_class = parse_recipient_class(self.recipient_class)
        r_name = str(self.recipient_name or DEFAULT_RECIPIENT_TITLES[recipient_class]).strip()
        object.__setattr__(self, "company_name", c_name)
        object.__setattr__(self, "recipient_name", r_name)
        object.__setattr__(self, "recipient_class", recipient_class)
        object.__setattr__(self, "relationship_distance", parse_relationship_distance(self.relationship_distance))


@dataclass
class OutreachMessageDraft:
    """An outreach message draft produced by the pipeline."""
    draft_id: str
    channel: ChannelType
    subject: str
    body: str
    character_count: int = 0
    word_count: int = 0
    grounded_facts_used: List[str] = field(default_factory=list)
    research_metadata: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    signature_block: str = ""
    audience_persona: Optional[AudiencePersona] = None

    def __post_init__(self) -> None:
        if not self.character_count:
            self.character_count = len(self.body)
        if not self.word_count:
            self.word_count = len(self.body.split())


@dataclass
class ValidationResult:
    """Result of running domain validators over an outreach message."""
    is_valid: bool
    hard_gate_passed: bool
    violations: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    scores: Dict[str, float] = field(default_factory=dict)


@dataclass
class AuthoritativeVerdict:
    """Consolidated authoritative verdict across domain validators and judge rubric."""
    passed: bool
    status: str  # "PASSED" or "BLOCKED"
    composite_score: float
    score_band: str  # "EXEMPLARY", "ACCEPTABLE", "FAIL"
    hard_gate_passed: bool
    judge_passed: bool
    violations: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    failure_reasons: List[str] = field(default_factory=list)
    lens_scores: Dict[str, float] = field(default_factory=dict)
    feedback: List[str] = field(default_factory=list)
    remediation_hints: List[str] = field(default_factory=list)
    scores: Dict[str, float] = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        """Duck-typing compatibility with ValidationResult."""
        return self.passed

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "status": self.status,
            "composite_score": self.composite_score,
            "score_band": self.score_band,
            "hard_gate_passed": self.hard_gate_passed,
            "judge_passed": self.judge_passed,
            "is_valid": self.is_valid,
            "violations": list(self.violations),
            "warnings": list(self.warnings),
            "failure_reasons": list(self.failure_reasons),
            "lens_scores": dict(self.lens_scores),
            "feedback": list(self.feedback),
            "remediation_hints": list(self.remediation_hints),
            "scores": dict(self.scores),
        }


@dataclass
class TouchPoint:
    """A single scheduled touch within a multi-touch cadence."""
    touch_number: int
    day_offset: int
    channel: ChannelType
    objective: str
    draft: OutreachMessageDraft


@dataclass
class TouchSequence:
    """A coordinated sequence of touches planned for a target recipient."""
    sequence_id: str
    candidate_id: str
    opportunity_id: str
    touches: List[TouchPoint] = field(default_factory=list)
    sealed_resolution: Optional[Dict[str, Any]] = None
    status: str = "PASSED"
    blocked_touches: List[Dict[str, Any]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

