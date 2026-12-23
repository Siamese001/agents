"""Fixed checks on what a draft says about the sender: jobs never held and figures the user holds."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from typing import Any, Final, List

from infrastructure.config.base_resume_reader import HELD_FIGURES_BY_EMPLOYER, held_figures_in

SOUGHT_ROLE_CLAIMED: Final[str] = "SOUGHT_ROLE_CLAIMED"
RECIPIENT_COMPANY_CLAIMED: Final[str] = "RECIPIENT_COMPANY_CLAIMED"
HELD_FIGURE_STATED: Final[str] = "HELD_FIGURE_STATED"

# --- names: the sought role, the recipient's company and the sender's real employers ----------------

_TITLE_FORMS: Final[tuple[tuple[str, str], ...]] = (
    (r"\bs\.?v\.?p\b\.?", "senior vice president"), (r"\be\.?v\.?p\b\.?", "executive vice president"),
    (r"\bv\.?p\b\.?", "vice president"), (r"\bsr\b\.?", "senior"), (r"\bartificial intelligence\b", "AI"), (r"&", " and "),
)
_JOIN: Final[str] = r"[\s,/-]+(?:(?:of|the|for|and|in)\s+)*"
# A title made only of these words names a rank, not one job, so a shortened title may not end up as one.
_RANK_WORDS: Final[frozenset[str]] = frozenset(
    {"senior", "executive", "vice", "president", "director", "head", "chief", "manager", "managing", "partner", "lead",
     "leader", "principal", "officer", "global", "group", "associate"}
)
_COMPANY_SUFFIXES: Final[frozenset[str]] = frozenset(
    {"inc", "incorporated", "corp", "corporation", "co", "company", "llc", "ltd", "limited", "plc", "group", "holdings",
     "financial", "services", "technologies", "technology", "enterprise", "enterprises", "international", "global", "bank"}
)
_PLACEHOLDER_COMPANIES: Final[frozenset[str]] = frozenset({"target company", "target enterprise", "target"})

# Every name found in a draft is wrapped as one word, such as "⟦C=Wells_Fargo⟧", so the patterns below stay short.
_ROLE: Final[str] = r"⟦R=[^⟧]*⟧"
_COMPANY: Final[str] = r"⟦C=[^⟧]*⟧"
_EMPLOYER: Final[str] = r"⟦E=[^⟧]*⟧"
_ONLY_COMPANY: Final[str] = rf"{_COMPANY}(?!'s?)"  # not "Truist's investor day"

# --- the words a claim is made of -------------------------------------------------------------------

_ADVERBS: Final[str] = (
    r"(?:(?:also|now|once|first|then|since|later|just|often|always|\w+ly|both|personally|myself) )*"
)
_I_DID: Final[str] = rf"\b(?:i|we|(?:my|our) (?:\w+ )?teams?(?: and i)?) {_ADVERBS}(?:(?:have|had) )?{_ADVERBS}"
_I_WAS: Final[str] = rf"\b(?:i|we) {_ADVERBS}(?:am|are|was|were|(?:have|had) been) {_ADVERBS}"
# Any past-tense verb counts as delivery, except what a sender does as an outsider.
_OUTSIDER_VERBS: Final[str] = (
    r"(?:admired|analy[sz]ed|answered|applied|appreciated|arrived|asked|assumed|attended|believed|called|cared|chatted|"
    r"checked|compared|concluded|connected|considered|counted|discussed|emailed|enjoyed|examined|expected|explored|faced|"
    r"followed|guessed|hoped|imagined|interviewed|learned|liked|listened|loved|mentioned|messaged|missed|needed|noticed|"
    r"observed|posted|preferred|reached|recalled|recommended|referred|remembered|replied|researched|respected|responded|"
    r"reviewed|searched|sensed|shared|signed|spotted|stopped|studied|suspected|talked|thanked|tracked|tried|used|valued|"
    r"visited|wanted|watched|welcomed|wished|wondered|worried)"
)
_DELIVERY_VERBS: Final[str] = (
    rf"(?:(?!{_OUTSIDER_VERBS}\b)[\w-]+ed|built|build|cut|drove|drive|grew|grow|head|held|hold|lead|led|made|manage|operate|"
    r"oversaw|oversee|own|ran|run|rebuilt|rolled out|serve|set up|set|stood up|taught|took over|took on|won|wrote|work)"
    # "ran into Dana", "managed to find", "head to the event", "worked with Dana" are not delivery.
    r"(?! (?:to|toward|towards|into|across|with)\b)"
)
_DELIVERING: Final[str] = r"(?:building|heading|leading|managing|operating|overseeing|owning|running|scaling|working)"
_JOB_NOUNS: Final[str] = r"(?:role|job|position|title|post)"
_RANK: Final[str] = (
    r"(?:head|director|president|chief|officer|manager|lead|leader|partner|principal|architect|engineer|consultant|advis[eo]r|"
    r"c[a-z]{1,3}o)"
)
_ARTICLES: Final[str] = (
    r"(?:(?:the|an?|your|their|our|former|current|acting|new|newly appointed|incoming|previous|interim) )*"
)
# "Truist's Head of AI": an owner written before the role, in capitals so ordinary words do not count.
_OWNER: Final[str] = rf"(?:{_COMPANY}(?:'s?)? |(?-i:[A-Z][\w.]*(?: (?:and|[A-Z][\w.]*)){{0,3}}'s?) )?"
_THE_ROLE: Final[str] = rf"{_OWNER}{_ARTICLES}{_ROLE}(?! (?:candidate|applicant|finalist|contender|hopeful)\b)"
_MODAL: Final[str] = r"(?:would|will|could|might|may|should|hope|want|plan|aim|intend)"
# The first person right after "As <role>," unless what follows is a plan or a wish.
_THEN_I: Final[str] = rf",? (?:(?:i|we)\b(?! {_ADVERBS}{_MODAL}\b)|(?:my|our)\b(?! (?:\S+ ){{0,3}}{_MODAL}\b))"

# Work done "for" a company counts only when what was run is a piece of an organization, not a sum or a search.
_ORGANIZATION_NOUN: Final[re.Pattern[str]] = re.compile(
    r"\b(?:teams?|platforms?|programs?|programmes?|enablement|engineering|delivery|operations|infrastructure|strategy|"
    r"departments?|divisions?|organizations?|practice|transformation|rollouts?|lifecycle|systems?|portfolio|architecture|"
    r"governance|products?|technology|modernization|migrations?|integrations?|controls)\b",
    re.IGNORECASE,
)
# A title right after "as" or "I was": "the platform lead", not "struck by the new chief risk officer".
_HELD_TITLE: Final[re.Pattern[str]] = re.compile(
    rf"^,? (?:(?!(?:at|by|for|from|in|of|on|to|with)\b)\S+ ){{0,5}}?(?:{_RANK}\b|{_JOB_NOUNS}\b|{_ROLE})", re.IGNORECASE
)
# Any of these between the verb and the name starts another statement, so the verb does not reach the name.
_NEW_STATEMENT: Final[re.Pattern[str]] = re.compile(
    r"\b(?:"
    # a second finite verb
    r"is|are|was|were|am|be|would|will|could|can|may|might|must|should|has|have|had|does|do|did|"
    r"see|sees|saw|seen|know|knew|think|believe|suspect|expect|imagine|wonder|noticed|read|heard|followed|want|need|needs|"
    r"hope|admire|appreciate|understand|applies|apply|maps|fits|fit|speaks|matters|carries|translates|transfers|works|helps|"
    r"bears|suits|matches|answers|relates|shows|means|makes|gives|lands|holds|meets|mirrors|addresses|solves|settles|starts|"
    r"steps|takes|joins|begins|arrives|leads|moves|looks|weighs|plans|"
    r"announced|changed|described|faces|named|opened|outlined|published|raised|set out|"
    # a new clause or a comparison
    r"that|which|who|whom|whose|whoever|what|how|why|whether|because|if|where|like|such as|side of|same|similar|comparable|kind|those|than|"
    r"and (?:now )?(?:advise|ask|find|follow|like|respect|share|study|support|track|value|watch)|"
    r"but|so|you|your|they|(?:before|after|when|while|until|as) (?:i|we|it|he|she|this)|"
    # what somebody else needs, or what the sender only discusses
    r"needed|relevant|useful|about|now (?:building|facing|open|emerging|forming)|(?:gap|tension|search|numbers)(?: now \w+)?$|interested|interest|candidate|"
    r"applicant|someone|somebody|person|people hired|hire|hired|hiring (?:manager|leader|team)|opening|posting|comparison|examples?|"
    r"ideas?|thoughts|questions?|webcast"
    r")\b",
    re.IGNORECASE,
)
_WISH: Final[re.Pattern[str]] = re.compile(
    r"\b(?:if|whether|unless|imagine|suppose|wish|would|could|will|might|whoever|someone|person|hired)\b", re.IGNORECASE
)
_GAP: Final[str] = r"(?P<gap>(?: [^\s,;:?!()]+){0,10}?)"
_TITLE_GAP: Final[str] = r"(?P<gap>(?:,? [^\s,;:?!()]+){1,12}?)"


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
    # "As an engineering leader, I ..." describes a person; it is not a claim to one job.
    not_a_kind = r"(?<!\ba )(?<!\ban )" if words[-1] == "leader" else ""
    return rf"{not_a_kind}\b{_JOIN.join(re.escape(w) for w in words)}\b"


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
            if not re.search(rf"\b{_JOIN.join(re.escape(w) for w in words)}\b", held, re.IGNORECASE):
                roles.append(words)
    return roles


def _short_names(company: str) -> list[str]:
    """A company's full name, then the name with each closing word such as Inc or Financial taken off."""
    words = re.sub(r"\([^)]*\)|[.,]", " ", _plain(company)).split()
    names: list[str] = []
    while words and " ".join(words).lower() not in _PLACEHOLDER_COMPANIES:
        names.append(" ".join(words))
        if len(words) == 1 or words[-1].lower() not in _COMPANY_SUFFIXES:
            break
        words = words[:-1]
        while len(words) > 1 and words[-1].lower() == "and":  # "Wells Fargo & Co."
            words = words[:-1]
    return names


def _company_names(company: str, held_employers: Iterable[str]) -> list[str]:
    """The company's full and short names; none for a stand-in or for an employer the sender did work for."""
    names = _short_names(company)
    held = " | ".join(_plain(e).lower() for e in held_employers if e)
    if any(re.search(rf"\b{re.escape(n.lower())}\b", held) for n in names):
        return []
    return names


def _any_name(names: Iterable[str]) -> str:
    """A pattern for any of the names, longest first, with or without the commas and full stops of the full form."""
    ordered = sorted(set(names), key=len, reverse=True)
    return "|".join(rf"\b{'[.,]? '.join(re.escape(w) for w in n.split())}\b" for n in ordered) or r"(?!)"


class _Reader:
    """Turns a draft into sentences in which the role, the company and the real employers are each one marked word."""

    def __init__(self, roles: Sequence[Sequence[str]], companies: Sequence[str], employers: Iterable[str]) -> None:
        held = [name for e in employers for part in str(e or "").split(" / ") for name in _short_names(part)]
        role = "|".join(_title_pattern(w) for w in sorted(roles, key=len, reverse=True)) or r"(?!)"
        self._names = re.compile(
            rf"(?P<R>(?i:{role}))"
            # "at Truist scale" is a size, not a place of work. A closing "Co." keeps its full stop out of the sentence.
            rf"|(?P<C>{_any_name(companies)})(?!(?:'s)?[ -](?:scale|size)\b)(?:\.(?=,| [a-z]))?"
            rf"|(?P<E>{_any_name(held)})"
        )

    @staticmethod
    def _mark(match: re.Match[str]) -> str:
        inner = re.sub(r"[^\w]+", "_", match.group(0)).strip("_")
        return f"⟦{match.lastgroup}={inner}⟧"

    @staticmethod
    def shown(text: str) -> str:
        """The marked text as a person would read it."""
        return re.sub(r"⟦\w=([^⟧]*)⟧", lambda m: m.group(1).replace("_", " "), text).strip()[:140]

    def sentences(self, text: str) -> Iterator[str]:
        marked = self._names.sub(self._mark, text)
        for short, full in (("'m", " am"), ("'ve", " have"), ("'ll", " will"), ("'d", " would"), ("'re", " are")):
            marked = re.sub(rf"\b(i|we){short}\b", rf"\1{full}", marked, flags=re.IGNORECASE)
        marked = re.sub(r" \(\d[^()]*\)", "", marked)  # "(40 engineers)" sits inside a claim without changing it
        for sentence in re.split(r"[;:?!]+(?=\s|$)|\.+(?=\s+[^a-z\s]|\s*$)|\n+", marked):
            if sentence.strip():
                yield sentence.strip()


def _reaches(gap: str, *, employer_ends_it: bool) -> bool:
    """Whether the words between a verb and a name keep them in one statement."""
    # "at IBM and then at Truist" goes on to a second employer; any other mention of a real one ends the claim.
    stops = employer_ends_it and re.search(_EMPLOYER, re.sub(rf"{_EMPLOYER},?(?: and(?: then| later)?| then)$", "", gap))
    return not _NEW_STATEMENT.search(gap) and not stops


def _only_wished(sentence: str, start: int) -> bool:
    """Whether the words before the claim, back to the last comma, make it a condition or somebody else's."""
    return bool(_WISH.search(re.split(r"[,()]", sentence[:start])[-1]))


class SenderClaimsValidator:
    """Fails a draft that gives the sender a job never held, or that states a figure the user holds.

    A job claim is flagged only when one statement says, in the first person, that the sender delivered
    something or held a title, and ties it to the recipient's company or to the role being sought. An unusual
    phrasing may pass: the live judge also checks every claim against all facts.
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
        employers = [*(getattr(f, "employer", "") for f in facts), getattr(candidate, "current_employer", "")]
        reader = _Reader(
            _sought_roles(
                [str(getattr(opportunity, "role_title", "") or ""), str(getattr(candidate, "target_title", "") or "")],
                [*(getattr(f, "role_title", "") for f in facts), getattr(candidate, "current_title", "")],
            ),
            _company_names(str(getattr(opportunity, "company_name", "") or ""), employers),
            employers,
        )
        sender = re.escape(_plain(getattr(candidate, "full_name", "") or "\x01"))
        for sentence in (s for text in texts for s in reader.sentences(text)):
            if self._claims_role(sentence, sender):
                violations.append(
                    f"{SOUGHT_ROLE_CLAIMED}: '{reader.shown(sentence)}' presents the role being sought as a job the sender "
                    "has held. Tie past work only to the jobs marked 'job:' in C0."
                )
            if self._claims_company(sentence, sender):
                violations.append(
                    f"{RECIPIENT_COMPANY_CLAIMED}: '{reader.shown(sentence)}' presents the recipient's company as the "
                    "sender's employer. Tie past work only to the jobs marked 'job:' in C0."
                )
        violations = list(dict.fromkeys(violations))
        return not violations, violations

    @staticmethod
    def _held_figures(texts: Iterable[str | None], facts: Sequence[Any], cited: set[str]) -> list[str]:
        found: list[str] = []
        for text in texts:
            # "By Sept. 30" is one date, so a full stop before a digit does not end the sentence.
            for sentence in re.split(r"(?<=[.!?])\s+(?!\d)|\n+", str(text or "")):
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
    def _claims_role(sentence: str, sender: str) -> bool:
        if not re.search(_ROLE, sentence):
            return False
        patterns = (
            # "As Head of AI at Truist, I ..."
            rf"\bas {_THE_ROLE}(?:,? (?:at|for|with|of|in) [^,;]{{1,60}}?)?{_THEN_I}",
            # "I was Head of AI", "I held the Head of AI role"
            rf"(?:{_I_WAS}|{_I_DID}became ){_THE_ROLE}",
            rf"{_I_DID}(?:held|hold) (?:the {_JOB_NOUNS} of )?{_THE_ROLE}",
            rf"\bmy (?:(?!target|next|preferred|ideal|desired|future|dream|intended)\w+ )?{_JOB_NOUNS} (?:is|was) {_THE_ROLE}",
            rf"\b(?:having|after|while) (?:serv|work|act)(?:ed|ing) as {_THE_ROLE}",
            rf"\b{sender}(?:,| \(| is| was) ?{_THE_ROLE}",
            # "I led two teams as Head of AI", "my recent work as Head of AI"
            rf"{_I_DID}(?:{_DELIVERY_VERBS}|joined|spent|acted|started){_GAP} as {_THE_ROLE}",
            rf"\bmy (?:(?!target|next|future)\w+ )?(?:work|time|tenure|years|experience|{_JOB_NOUNS}){_GAP} as {_THE_ROLE}",
        )
        return SenderClaimsValidator._any_claim(patterns, sentence, employer_ends_it=False)

    @staticmethod
    def _claims_company(sentence: str, sender: str) -> bool:
        if not re.search(_COMPANY, sentence):
            return False
        at = rf"(?:at|inside|within|across)(?: {_EMPLOYER},? and)?"
        spell = r"(?:over|during|for|in) (?:[^\s,;]+ ){1,3}(?:years?|months?|time|tenure)"
        patterns = (
            # "I built the platform at Truist", "my work leading AI at Truist", "I am running AI at Truist"
            rf"{_I_DID}{_DELIVERY_VERBS}{_GAP} {at} {_COMPANY}",
            rf"(?:{_I_WAS}|\b(?:my|our) (?:\w+ )?(?:work|role|job|time|experience) ){_DELIVERING}{_GAP} {at} {_COMPANY}",
            # "At Truist, I built the platform"
            rf"(?:^|, |\()(?:(?:and|but|then|later|earlier|previously|back|while|when) )*(?:{spell} )?(?:at|inside|within|with) {_COMPANY}"
            rf"(?: in \d{{4}})?,? {_I_DID}{_DELIVERY_VERBS}",
            # "I built Truist's receivables platform"
            rf"{_I_DID}{_DELIVERY_VERBS} {_COMPANY}'s? (?=[^,;]{{0,60}}{_ORGANIZATION_NOUN.pattern})",
            # "I spent three years at Truist", "I was hired by Truist", "I was part of a team at Truist"
            rf"{_I_DID}spent{_GAP} at {_ONLY_COMPANY}",
            rf"{_I_WAS}(?:hired|employed|recruited|retained) by {_ONLY_COMPANY}",
            rf"{_I_WAS}(?:a )?part of{_GAP} {at} {_ONLY_COMPANY}",
            rf"^{_DELIVERING}{_GAP} {at} {_COMPANY}{_THEN_I}",
            # "I worked for Truist", "I joined Truist", "I was at Truist", "we at Truist", "my team at Truist"
            rf"{_I_DID}(?:work(?:ed)? for|joined|left|co-?founded) {_ONLY_COMPANY}",
            rf"{_I_WAS}(?:at|with) {_ONLY_COMPANY}",
            rf"\b(?:we|us|here) at {_COMPANY}",
            r"\b(?:my|our) (?:(?!in |of |on |about |for |with |the |interest|view|note|question|target|next|future)\w+ ){0,2}"
            r"(?:work|role|job|time|tenure|years|position|teams?|platform|group|organization|practice|colleagues) "
            rf"(?:here )?{at} {_COMPANY}(?! (?:\w+ )?{_MODAL}\b)",
        )
        if SenderClaimsValidator._any_claim(patterns, sentence):
            return True
        # "I ran AI enablement for Truist", but not "I ran the numbers for Truist".
        ran_for = (
            rf"(?:{_I_DID}{_DELIVERY_VERBS}|\b(?:my|our) (?:\w+ )?(?:work|role|job) {_DELIVERING}){_GAP} for {_ONLY_COMPANY}",
        )
        if SenderClaimsValidator._any_claim(ran_for, sentence, needs=_ORGANIZATION_NOUN):
            return True
        # "As Partner at Truist, I ...", "I was a director at Truist", "Amit Ayer, Partner at Truist"
        titled = (
            rf"\bas{_TITLE_GAP}(?<! in)(?<! on)(?<! up) (?:at|of|for|with) {_COMPANY}{_THEN_I}",
            rf"\b(?:i|we) {_ADVERBS}(?:(?:have|had) )?{_ADVERBS}(?:am|was|been|became|held|hold){_TITLE_GAP} (?:at|of) {_COMPANY}",
            rf"\b{sender}{_TITLE_GAP} (?:at|of) {_COMPANY}",
        )
        return SenderClaimsValidator._any_claim(titled, sentence, needs=_HELD_TITLE)

    @staticmethod
    def _any_claim(
        patterns: Iterable[str], sentence: str, *, employer_ends_it: bool = True, needs: re.Pattern[str] | None = None
    ) -> bool:
        for pattern in patterns:
            # Try every starting point: an earlier, unrelated "I" must not hide a later claim.
            for match in re.finditer(rf"(?={pattern})", sentence, re.IGNORECASE):
                gap = match.groupdict().get("gap") or ""
                if (
                    _reaches(gap, employer_ends_it=employer_ends_it)
                    and (needs is None or needs.search(gap))
                    and not _only_wished(sentence, match.start())
                ):
                    return True
        return False


__all__ = [
    "HELD_FIGURE_STATED",
    "RECIPIENT_COMPANY_CLAIMED",
    "SOUGHT_ROLE_CLAIMED",
    "SenderClaimsValidator",
]
