"""Fixed checks on what a draft says about the sender: jobs never held and figures the user holds."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import Any, Final, List

from infrastructure.config.base_resume_reader import HELD_FIGURES_BY_EMPLOYER, held_figures_in

SOUGHT_ROLE_CLAIMED: Final[str] = "SOUGHT_ROLE_CLAIMED"
RECIPIENT_COMPANY_CLAIMED: Final[str] = "RECIPIENT_COMPANY_CLAIMED"
HELD_FIGURE_STATED: Final[str] = "HELD_FIGURE_STATED"

_JOIN: Final[str] = r"[\s,/-]+(?:(?:of|the|for|and|in)\s+)*"
_TITLE_FORMS: Final[tuple[tuple[str, str], ...]] = (
    (r"\bs\.?v\.?p\b\.?", "senior vice president"), (r"\be\.?v\.?p\b\.?", "executive vice president"),
    (r"\bv\.?p\b\.?", "vice president"), (r"\bsr\b\.?", "senior"), (r"\bartificial intelligence\b", "AI"), (r"&", " and "),
)
# A title made only of these words names a rank, not one job, so a shortened title may not end up as one.
_RANK_WORDS: Final[frozenset[str]] = frozenset(
    {"senior", "executive", "vice", "president", "director", "head", "chief", "manager", "managing", "partner", "lead",
     "leader", "principal", "officer", "global", "group", "associate"}
)
_RANK: Final[str] = (
    r"(?:head|director|president|chief|officer|manager|lead|leader|partner|principal|architect|engineer|consultant|advis[eo]r|"
    r"c[a-z]{1,3}o)"
)
_ARTICLES: Final[str] = (
    r"(?:(?:the|an?|your|their|our|former|current|acting|new|newly appointed|incoming|previous|interim)\s+)*"
)
# "As Truist's Head of AI, I ...": an owner written before the role, in capitals so ordinary words do not count.
_OWNER: Final[str] = r"(?-i:[A-Z][\w&.]*(?: [A-Z&][\w&.]*){0,3}'s? )?"
_FIRST_PERSON: Final[str] = r"(?:i|i'(?:m|ve|d|ll)|my|we|we'(?:re|ve|d|ll)|our)"
# Between "I" and "as <role>", these words show that someone else holds the job or that it is only discussed.
_OTHER_HOLDER: Final[frozenset[str]] = frozenset(
    {"whoever", "who", "whom", "someone", "somebody", "person", "people", "leader", "hire", "hired", "hiring", "candidate",
     "search", "next", "would", "could", "will", "might", "if", "what", "how", "whether", "see", "saw", "seen", "read",
     "noticed", "considering", "interested", "interest", "exploring", "opening", "think", "view", "you", "your", "they",
     "he", "she", "wonder", "expect", "imagine"}
)
# "At Truist, I see ..." reads the company from outside; "At Truist, I built ..." claims a job there.
_OUTSIDE_VERBS: Final[frozenset[str]] = frozenset(
    {"see", "saw", "seen", "seeing", "notice", "noticed", "read", "reading", "hear", "heard", "think", "believe", "suspect",
     "expect", "imagine", "assume", "assumed", "wonder", "wondered", "wondering", "understand", "understood", "would",
     "could", "might", "may", "follow", "followed", "following", "want", "wanted", "appreciate", "appreciated", "know",
     "sense", "gather", "gathered", "curious", "interested", "impressed", "struck", "watch", "watched", "watching", "hope",
     "hoped", "looking", "reaching", "writing", "admire", "admired", "learned", "find", "found", "ask", "asked", "value",
     "valued", "reached", "looked", "wish", "guess", "keep", "shared", "share", "compared", "compare", "mentioned"}
)
_AUXILIARY: Final[frozenset[str]] = frozenset(
    {"have", "had", "am", "was", "also", "recently", "been", "currently", "now", "just", "often", "first", "really"}
)
_DID: Final[str] = (
    r"(?:[a-z]+ed|led|built|ran|cut|drove|won|grew|oversaw|wrote|made|took|held|set|lead|run|build|own|manage|head|drive|"
    r"oversee|work|serve)"
)
_NOT_ONE_CLAUSE: Final[frozenset[str]] = frozenset(
    {"that", "which", "what", "how", "whether", "because", "like", "same", "similar", "see", "your", "you", "if", "where",
     "now", "before"}
)
_COMPANY_SUFFIXES: Final[frozenset[str]] = frozenset(
    {"inc", "incorporated", "corp", "corporation", "co", "company", "llc", "ltd", "limited", "plc", "group", "holdings",
     "financial", "services", "technologies", "technology", "enterprise", "enterprises", "international", "global", "bank"}
)
_PLACEHOLDER_COMPANIES: Final[frozenset[str]] = frozenset({"target company", "target enterprise", "target"})


def _plain(text: Any) -> str:
    """One kind of quote, dash and space; short forms of titles spelled out; a blank line kept as a sentence break."""
    out = unicodedata.normalize("NFKC", str(text or "")).replace("\u2019", "'").replace("\u2018", "'")
    out = re.sub(r"[\u2010-\u2015]", "-", out)
    for form, full in _TITLE_FORMS:
        out = re.sub(form, full, out, flags=re.IGNORECASE)
    out = re.sub(r"[ \t]*\n[ \t]*\n\s*", "\x00", out)
    return re.sub(r"\s+", " ", out).replace("\x00", "\n").strip()


def _title_words(title: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", title.lower()) if w not in {"of", "the", "for", "and", "in"}]


def _title_pattern(words: Sequence[str]) -> str:
    return _JOIN.join(re.escape(w) for w in words)


def _sought_roles(titles: Iterable[str], held_titles: Iterable[str]) -> list[list[str]]:
    """Each sought title, and its part before the first comma, bracket or spaced dash, unless the sender held it."""
    held = " | ".join(_plain(t) for t in held_titles if t)
    roles: list[list[str]] = []
    for title in titles:
        plain = _plain(title)
        short = re.split(r"\s*(?:[,(|]|\s-\s)", plain, maxsplit=1)[0]
        for form in (short, plain):
            words = _title_words(form)
            if not words or words in roles or (form is short and form != plain and set(words) <= _RANK_WORDS):
                continue
            if not re.search(rf"\b{_title_pattern(words)}\b", held, re.IGNORECASE):
                roles.append(words)
    return roles


def _company_names(company: str, held_employers: Iterable[str]) -> list[str]:
    """The company's full and short names; none for a stand-in or for an employer the sender did work for."""
    words = re.sub(r"\([^)]*\)|[.,]", " ", _plain(company)).split()
    names: list[str] = []
    while words and " ".join(words).lower() not in _PLACEHOLDER_COMPANIES:
        names.append(" ".join(words))
        if len(words) == 1 or words[-1].lower() not in _COMPANY_SUFFIXES:
            break
        words = words[:-1]
    held = " | ".join(_plain(e).lower() for e in held_employers if e)
    if any(re.search(rf"\b{re.escape(n.lower())}\b", held) for n in names):
        return []
    return names


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z']+", text.lower())


class SenderClaimsValidator:
    """Fails a draft that gives the sender a job never held, or that states a figure the user holds.

    The writer's instructions and the live judge cover the same ground, but this check depends on neither.
    """

    def validate(
        self,
        body: str | None,
        candidate: Any,
        opportunity: Any = None,
        *,
        subject: str | None = "",
        cited_fact_ids: Iterable[str] = (),
    ) -> tuple[bool, List[str]]:
        facts = list(getattr(candidate, "verified_facts", None) or ())
        texts = [_plain(t) for t in (subject, body) if str(t or "").strip()]
        violations = self._held_figures((subject, body), facts, {str(x) for x in cited_fact_ids})
        roles = _sought_roles(
            [str(getattr(opportunity, "role_title", "") or ""), str(getattr(candidate, "target_title", "") or "")],
            [*(getattr(f, "role_title", "") for f in facts), getattr(candidate, "current_title", "")],
        )
        companies = _company_names(
            str(getattr(opportunity, "company_name", "") or ""),
            [*(getattr(f, "employer", "") for f in facts), getattr(candidate, "current_employer", "")],
        )
        sender = re.escape(_plain(getattr(candidate, "full_name", "") or "\x01"))
        for text in texts:
            hit = self._role_claim(text, roles, sender)
            if hit:
                violations.append(
                    f"{SOUGHT_ROLE_CLAIMED}: '{hit}' presents the role being sought as a job the sender has held. "
                    "Tie past work only to the jobs marked 'job:' in C0."
                )
            hit = self._company_claim(text, companies, sender)
            if hit:
                violations.append(
                    f"{RECIPIENT_COMPANY_CLAIMED}: '{hit}' presents the recipient's company as the sender's employer. "
                    "Tie past work only to the jobs marked 'job:' in C0."
                )
        violations = list(dict.fromkeys(violations))
        return not violations, violations

    @staticmethod
    def _held_figures(texts: Iterable[str | None], facts: Sequence[Any], cited: set[str]) -> list[str]:
        found: list[str] = []
        for text in texts:
            for sentence in re.split(r"(?<=[.!?])\s+|\n+", str(text or "")):
                for figure in held_figures_in(sentence):
                    if not SenderClaimsValidator._belongs_to_another_job(figure, sentence, facts, cited):
                        found.append(
                            f"{HELD_FIGURE_STATED}: the draft states {figure}, a figure that may not be used. "
                            "Leave the figure out, in digits and in words."
                        )
        return found

    @staticmethod
    def _belongs_to_another_job(figure: str, sentence: str, facts: Sequence[Any], cited: set[str]) -> bool:
        """True when a cited fact from an employer without a hold on the figure states it."""
        holders = [e for e, figures in HELD_FIGURES_BY_EMPLOYER.items() if figure in figures]
        if any(re.search(rf"\b{re.escape(e)}\b", sentence, re.IGNORECASE) for e in holders):
            return False
        return any(
            getattr(f, "fact_id", None) in cited
            and str(getattr(f, "employer", "") or "").strip().casefold() not in {"", *(e.casefold() for e in holders)}
            and figure in held_figures_in(f"{getattr(f, 'statement', '')} {getattr(f, 'metric', '') or ''}")
            for f in facts
        )

    @staticmethod
    def _role_claim(text: str, roles: Sequence[Sequence[str]], sender: str) -> str:
        for words in roles:
            # "As an engineering leader, I ..." describes a person; it is not a claim to one job.
            articles = _ARTICLES if words[-1] != "leader" else _ARTICLES.replace("an?|", "")
            role = rf"{_OWNER}{articles}{_title_pattern(words)}\b"
            direct = (
                rf"\bas {role}(?: (?:at|for|with|of|in) [^,.;:?!\n]{{1,60}})?,? {_FIRST_PERSON}\b",
                rf"\b(?:i am|i'm|i was|i've been|i have been)(?: (?:now|currently|previously|also))? {role}",
                rf"\bmy (?:\w+ )?(?:role|job|position|title) (?:is|was) {role}",
                rf"\b(?:i|i've|i have) (?:previously |also )?(?:held|hold) (?:the (?:role|job|position|title) of )?{role}",
                rf"\b(?:having|after|while) (?:serv|work|act)(?:ed|ing) as {role}",
                rf"\b{sender}(?:,| \(| is| was) ?{role}",
            )
            for pattern in direct:
                match = re.search(pattern, text, re.IGNORECASE)
                if match:
                    return match.group(0)[:90]
            for match in re.finditer(rf"\b{_FIRST_PERSON}\b([^,.;:?!\n]{{1,90}}?) as {role}", text, re.IGNORECASE):
                since_last_pronoun = re.split(rf"\b{_FIRST_PERSON}\b", match.group(1), flags=re.IGNORECASE)[-1]
                if not _OTHER_HOLDER & set(_words(since_last_pronoun)):
                    return match.group(0)[:90]
        return ""

    @staticmethod
    def _company_claim(text: str, companies: Sequence[str], sender: str) -> str:
        if not companies:
            return ""
        # "at Truist scale" is a size, not a place of work.
        company = rf"(?-i:{'|'.join(re.escape(c) for c in companies)})\b(?!(?:'s)?[ -](?:scale|size)\b)"
        at = r"(?:at|inside|within|with)"
        direct = (
            rf"\bas [^,.;:?!\n]{{0,60}}\b{_RANK}\b[^,.;:?!\n]{{0,40}} (?:at|of|for|with) {company},? {_FIRST_PERSON}\b",
            rf"\b(?:my|our) (?:(?!in |of |on |about |for |interest|view|note|question)\w+ ){{0,2}}"
            r"(?:work|role|job|time|tenure|years|position|teams?|platform|group|organization|practice|colleagues) "
            rf"(?:here )?(?:at|inside|within) {company}",
            rf"\b(?:my|our) (?:work|role|job) (?:leading|running|building|managing|heading|owning) [^,.;:?!\n]{{1,60}} (?:at|inside|within|for) {company}",
            rf"\b(?:i|we)(?:'ve| have)? (?:ran|run|led|lead|headed|managed|owned|oversaw) (?:(?!that |which |like |how |what )[^\s,.;:?!]+ ){{1,6}}for {company}(?!')",
            rf"\b(?:we|us|here) at {company}",
            rf"\bi(?:'m| am| was|'ve been| have been)(?: currently| now)? at {company}",
            rf"\bi (?:have |had )?(?:joined|left|co-?founded) {company}",
            rf"\bi (?:currently )?work(?:ed)? (?:at|for) {company}",
            rf"\b{sender}, [^.;:?!\n]{{0,60}}\bat {company}",
        )
        for pattern in direct:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return match.group(0)[:90]
        for match in re.finditer(
            rf"\b{at} {company},? (?:i|we|my team|our team)\b((?:'[a-z]+)?(?: [a-z'-]+){{0,4}})", text, re.IGNORECASE
        ):
            verbs = [w for w in _words(match.group(1).replace("'d", " would")) if w not in _AUXILIARY]
            verbs = [w for w in verbs if not w.startswith("'")]
            if verbs and verbs[0] not in _OUTSIDE_VERBS:
                return match.group(0)[:90]
        for match in re.finditer(
            rf"\b(?:i|we)(?: have| had|'ve)? ({_DID})\b((?: [^\s,.;:?!]+){{0,8}}?) (?:at|inside|within) {company}",
            text, re.IGNORECASE,
        ):
            if match.group(1).lower() not in _OUTSIDE_VERBS and not _NOT_ONE_CLAUSE & set(_words(match.group(2))):
                return match.group(0)[:90]
        return ""


__all__ = [
    "HELD_FIGURE_STATED",
    "RECIPIENT_COMPANY_CLAIMED",
    "SOUGHT_ROLE_CLAIMED",
    "SenderClaimsValidator",
]
