"""Checks on the few words of a targeting brief that its writer writes: advice topics, term meanings, metadata.

Everything else in the brief is a source's own sentence. A topic names work or a subject to stress,
mention, or ask about, so each of its content words must come from the facts it is tied to or from the
job description; inflected forms of those words count. A meaning explains a term a fact uses. Each check
returns problems in plain sentences: the writer is told exactly what to change, and the text is never
changed here.
"""
from __future__ import annotations

import re
from typing import Iterable, Mapping, Sequence

from apps_research.engines.company_brief.source_provenance import plain_dashes
from apps_research.types.apps_rg_targeting_brief_contract import (
    JD_RESTATEMENT_WINDOW_WORDS,
    jd_restatement_phrases,
    normalize_target_company,
)

MAX_TOPIC_WORDS = 16
MAX_MEANING_WORDS = 24
# How a problem says that the writer repeated the JD word for word.
JD_REPETITION_PROBLEM = f"{JD_RESTATEMENT_WINDOW_WORDS} or more words in a row from the JD"

# Joining words that state nothing. Left out on purpose, so a source must use them first: negations
# ("not", "without"), amounts and scope ("all", "two", "only", "more"), order in time ("before",
# "after"), and ability ("can").
_JOINING_WORDS = frozenset(
    """
    a about across against alongside an and are around as at be behind being between by do does for from
    how in inside into is its like of on or over per such that the their through to toward towards under
    via what when where which while who whose with within
    """.split()
)
# Words for what a resume line or a message does, in any inflection. None says anything about the company.
_WORK_WORDS = frozenset(
    """
    approach background build compare concrete create deliver delivery describe design differ direct example
    experience explain handle hands integrate manage measure method outcome past practical practice prior
    project record related relevant result run set show similar skill specific topic use work
    """.split()
)
# Everyday words, in any inflection, that say what kind of thing a term names or what one does with it.
# Left out on purpose: words that judge, count, or compare, and words for customers, data, or results.
_PLAIN_WORDS = frozenset(
    """
    allow answer app ask book business call carry check choose collect company connect do event find
    follow get give group handle help hold job keep kind let list look make name next offer online open out
    part people person place product program provide question read receive reply request run say see sell
    send serve service set share show software store take talk task team tell thing tool track type use
    user way web website work write
    """.split()
)
# Forms that praise, although their root may be a plain word of the sources ("lead"): the form itself
# must stand there.
_PRAISE_FORMS = frozenset({"advanced", "established", "leading", "proven", "recognized", "trusted"})
# A topic names a subject. These words argue, so only a fact that uses them itself allows them.
_CONCLUSION_WORDS = frozenset(
    """
    because hence imply implies implied indicate indicates likely mean means must need needed needs
    probably require required requires should so suggest suggests therefore thus will would
    """.split()
)
_ADDRESS_WORDS = frozenset(
    "applicant applicants candidate candidates he her him his i me my our ours she us we you your yours".split()
)
_IRREGULAR_FORMS = {
    "built": "build", "led": "lead", "sold": "sell", "held": "hold", "ran": "run", "made": "make", "kept": "keep",
    "sent": "send", "wrote": "write", "written": "write", "grew": "grow", "grown": "grow", "used": "use",
    "using": "use", "chose": "choose", "chosen": "choose", "won": "win", "bought": "buy",
}
_ENDINGS = (
    "ations", "ation", "ating", "ments", "ates", "ated", "ment", "ings", "ions", "ate", "ing", "ion", "als",
    "ed", "es", "al", "ly", "s", "e",
)
_MIN_ROOT_CHARS = {"s": 3, "e": 3, "es": 3, "ed": 3, "ing": 3}
_WORD_RE = re.compile(r"[^\W_]+")
_POSSESSIVE_RE = re.compile(r"['\u2019]s\b")
_PLAN_RE = re.compile(
    r"\b(?:targets?|targeted|targeting|aims?|aiming|intends?|intended|plans to|planned|planning to|preparing|"
    r"expects?|expected|proposed|scheduled|slated|goals?|hopes?|upcoming|will)\b",
    re.IGNORECASE,
)
_PHRASE_BREAK_RE = re.compile(r"[.!?;:](?:\s|$)|[\n|\[\]]")
_ACRONYM_RE = re.compile(r"(?<![\w&])[A-Z][A-Z0-9]{1,5}(?![\w&])")
_NAME_WORD_RE = re.compile(r"[A-Z][a-z]{2,}")
# Short forms a business reader knows, quarters and fiscal years, and numerals.
_KNOWN_ACRONYM_RE = re.compile(
    r"AI|API|CEO|CFO|CHRO|CIO|CMO|COO|CTO|EU|EVP|FY\d*|GMT|HR|ID|II|III|IT|IV|PDF|PR|Q[1-4]|SVP|TV|UK|UN|URL|US|USA|VP"
)
# Names a plain meaning needs for laws and public bodies ("a European Union law on ...").
_COMMON_NAME_WORDS = frozenset({"American", "European", "Federal", "Kingdom", "National", "States", "Union", "United"})
_STATE_CODE_RE = re.compile(r", [A-Z]{2}(?![\w])")


def topic_rule() -> str:
    """Writer-facing statement of :func:`advice_topic_problems`."""
    return (
        f"A topic is one noun phrase of at most {MAX_TOPIC_WORDS} words that names work or a subject, without "
        "'stress', 'mention', or 'ask' in front. Take it from the fact as it stands: keep each word attached "
        "to the thing the fact attaches it to (when a fact says a tool checks orders and suggests better "
        "routes, 'better orders' is wrong). Each of its content words must be a word of the facts it is "
        "tied to or of the JD; other forms of the same word count ('approve' for 'approval'). Besides those "
        f"you may use joining words ({', '.join(sorted(_JOINING_WORDS))}) and these work words, in any form: "
        f"{', '.join(sorted(_WORK_WORDS))}. It must share a content word with every fact it is tied to. "
        "Amounts and denials ('all', 'both', 'two', 'only', 'very', 'without') need a fact that uses the same "
        f"word, and so do words that draw a conclusion ({', '.join(sorted(_CONCLUSION_WORDS))}). Never speak "
        "to or about the applicant. When a fact states a target or a plan, no word of the topic may read as "
        "done."
    )


def meaning_rule() -> str:
    """Writer-facing statement of :func:`gloss_problems` and :func:`unexplained_acronyms`."""
    return (
        f"A meaning is one phrase of at most {MAX_MEANING_WORDS} words that a reader from outside the field "
        "understands, so it uses no technical term itself. Give one for every acronym marked 'explain if "
        "shown' whose fact you show, for every product name, and for every technical or legal phrase in a "
        "shown fact, such as 'service mesh' or 'joint tenancy'. The meaning of a name the company gave (a "
        "product, a program, a team) may use only words that stand in the facts or the JD, besides joining "
        f"words and these plain words, in any form: {', '.join(sorted(_PLAIN_WORDS))}. Say what one fact or "
        "the JD says it is, not how good it is, and never join two descriptions into a new one. When only the "
        "JD describes it, use the JD's words in another order. The meaning of any other term says what the "
        "term means in general: no figure, no other name, and nothing about the company."
    )


def _words(text: str) -> list[str]:
    return [word for word in _WORD_RE.findall(_POSSESSIVE_RE.sub("", str(text or "")).casefold()) if word != "s"]


def word_root(word: str) -> str:
    """The part inflected forms of a word share ("escalation" and "escalate"); digits stay as they are."""
    root = _IRREGULAR_FORMS.get(word.casefold(), word.casefold())
    if any(char.isdigit() for char in root):
        return root
    changed = True
    while changed:
        changed = False
        if len(root) > 4 and root.endswith(("ies", "ied")):
            root, changed = f"{root[:-3]}y", True
            continue
        for ending in _ENDINGS:
            kept = len(root) - len(ending)
            if root.endswith(ending) and kept >= _MIN_ROOT_CHARS.get(ending, 4) and not root.endswith("ss"):
                root, changed = root[:kept], True
                break
    return root[:-1] if len(root) > 2 and root[-1] == root[-2] else root


def _roots(texts: Iterable[str]) -> set[str]:
    return {word_root(word) for text in texts for word in _words(text)}


def states_a_plan(statement: str) -> bool:
    """True for a statement of a target, a plan, or something still to come."""
    return _PLAN_RE.search(statement) is not None


def _quoted(words: Iterable[str]) -> str:
    return ", ".join(f'"{word}"' for word in dict.fromkeys(words))


def _phrase_problem(text: str, *, max_words: int) -> str:
    """Why ``text`` is not one short phrase that addresses nobody, or ""."""
    words = _words(text)
    if not words or len(words) > max_words or _PHRASE_BREAK_RE.search(text.strip().rstrip(".")):
        return f"it must be one phrase of 1 to {max_words} words, with no full stop, colon, or line break in it"
    # "US" is a country; "us" is the company talking.
    addressed = [word for word in _words(re.sub(r"\bUS\b", " ", text)) if word in _ADDRESS_WORDS]
    return f"it may not speak to or about the applicant ({_quoted(addressed)})" if addressed else ""


def advice_topic_problems(
    topic: str, facts: Mapping[int, str], *, jd_text: str, company_name: str
) -> list[str]:
    """What is wrong with an advice topic tied to ``facts`` (fact number -> its text); empty when nothing is."""
    phrase_problem = _phrase_problem(topic, max_words=MAX_TOPIC_WORDS)
    if phrase_problem:
        return [phrase_problem]
    words = _words(topic)
    if words[0] in {"stress", "mention", "ask"}:
        return [f'it starts with "{words[0]}", which the program already prints']
    problems: list[str] = []
    fact_roots = _roots(facts.values())
    work_roots = _roots(_WORK_WORDS)
    allowed = fact_roots | work_roots | _roots([jd_text, company_name])
    unsupported = [
        word
        for word in words
        if word not in _JOINING_WORDS
        and word_root(word) not in (fact_roots if word in _CONCLUSION_WORDS else allowed)
    ]
    if unsupported:
        problems.append(
            f"{_quoted(unsupported)}: not a word of the facts it is tied to or of the JD, or a word that draws "
            "a conclusion; use the fact's own words"
        )
    fact_words = {word for text in facts.values() for word in _words(text)}
    if any(states_a_plan(text) for text in facts.values()):
        done = [
            word
            for word in words
            if (word.endswith("ed") or word in _IRREGULAR_FORMS)
            and word not in fact_words
            and word not in unsupported
            and not _PLAN_RE.fullmatch(word)
        ]
        if done:
            problems.append(f"{_quoted(done)}: the fact states a target or a plan, and this reads as done")
    subject = {word_root(word) for word in words if word not in _JOINING_WORDS}
    subject -= work_roots | _roots([company_name])
    for number, text in facts.items():
        if not subject & _roots([text]):
            problems.append(f"it shares no word with fact {number}; name what in that fact matters, or untie the fact")
    problems += _restatement_problem(topic, jd_text)
    return problems


def _restatement_problem(text: str, jd_text: str) -> list[str]:
    repeated: list[list[str]] = []
    for phrase in jd_restatement_phrases(text, jd_text):
        words = phrase.split()
        # Two runs one word apart are one longer run.
        if repeated and repeated[-1][-len(words) + 1 :] == words[:-1]:
            repeated[-1].append(words[-1])
        else:
            repeated.append(words)
    if not repeated:
        return []
    return [
        f"{_quoted(' '.join(run) for run in repeated)}: {JD_REPETITION_PROBLEM}; say it in another word order"
    ]


def contains_term(text: str, term: str) -> bool:
    """True when ``term`` stands in ``text`` as whole words, in any letter case."""
    return re.search(rf"(?<!\w){re.escape(term.casefold())}(?!\w)", text.casefold()) is not None


def uses_term(text: str, term: str) -> bool:
    """True when ``text`` uses ``term`` as written, or in the other grammatical number ("control plane" for
    "control planes").

    A term that ends in a lower-case word is a common noun and matches both ways. An acronym only gains an
    "s". Any other name matches as written, so a product called "Teams" is never the word "team".
    """
    term = term.strip()
    if contains_term(text, term):
        return True
    last = re.search(r"[A-Za-z]+$", term)
    if last is None:
        return False
    word, start = last.group(), term[: last.start()]
    if word.isupper() and len(word) > 1:
        forms = [f"{word}s"]
    elif word.islower():
        forms = [f"{word}s", f"{word}es"]
        if word.endswith("y"):
            forms.append(f"{word[:-1]}ies")
        if word.endswith("ies"):
            forms.append(f"{word[:-3]}y")
        if word.endswith("es"):
            forms.append(word[:-2])
        if word.endswith("s") and not word.endswith("ss"):
            forms.append(word[:-1])
    else:
        return False
    return any(contains_term(text, f"{start}{form}") for form in forms)


def gloss_problems(term: str, meaning: str, *, source_text: str, jd_text: str, company_name: str) -> list[str]:
    """What is wrong with the plain meaning given for ``term``, a term of a fact the brief prints.

    A meaning in the words of the sources is always allowed. A name of the company's own ("Acme Desk", or
    a capitalized word) means only what the sources say of it, so its meaning is held to those words. An
    acronym or a common noun may be explained from general knowledge, without figures, other names, or
    claims about the company.
    """
    phrase_problem = _phrase_problem(meaning, max_words=MAX_MEANING_WORDS)
    if phrase_problem:
        return [phrase_problem]
    sources = f"{source_text} {jd_text}"
    restated = _restatement_problem(meaning, jd_text)
    allowed = _roots([sources, company_name, *_PLAIN_WORDS])
    praise = _PRAISE_FORMS - set(_words(sources))
    unsupported = [
        word
        for word in _words(meaning)
        if word in praise or (word not in _JOINING_WORDS and word_root(word) not in allowed)
    ]
    if not unsupported:
        return restated
    company = normalize_target_company(company_name)
    if any(_NAME_WORD_RE.fullmatch(word) for word in term.split()) or (
        company and contains_term(" ".join(_words(sources)), f"{company} {' '.join(_words(term))}")
    ):
        return [
            f"{_quoted(unsupported)}: this is a name the sources use, so its meaning may only use words of "
            "the facts or the JD, joining words, and the plain words listed",
            *restated,
        ]
    problems: list[str] = []
    if company and contains_term(" ".join(_words(meaning)), company):
        problems.append(f"it names {company_name}: say what the term means in general, not what the company does")
    known = _COMMON_NAME_WORDS | set(_WORD_RE.findall(sources))
    figures = [word for word in _WORD_RE.findall(meaning) if any(c.isdigit() for c in word) and word not in known]
    names = [
        word
        for word in _WORD_RE.findall(meaning)[1:]
        if word[0].isupper() and word not in known and word[0] not in term and not _KNOWN_ACRONYM_RE.fullmatch(word)
    ]
    if figures or names:
        problems.append(f"{_quoted([*figures, *names])}: a figure or a name no source gives")
    return problems + restated


def _is_spelled_out(acronym: str, statement: str) -> bool:
    """True for "Port Data Exchange (PDX)": the words before the parentheses give the letters in order."""
    at = statement.find(f"({acronym})")
    if at < 0:
        return False
    words = [word.casefold() for word in _WORD_RE.findall(statement[:at])[-len(acronym) - 1 :]]
    for start, word in enumerate(words):
        letters = iter("".join(words[start:]))
        if word[0] == acronym[0].casefold() and all(letter in letters for letter in acronym.casefold()):
            return True
    return False


def acronyms_to_explain(statement: str) -> list[str]:
    """Acronyms of a statement that it does not spell out and a business reader may not know."""
    text = _STATE_CODE_RE.sub(",", statement)
    return [
        acronym
        for acronym in dict.fromkeys(_ACRONYM_RE.findall(text))
        if not _KNOWN_ACRONYM_RE.fullmatch(acronym) and not _is_spelled_out(acronym, statement)
    ]


def unexplained_acronyms(statements: Sequence[str], *, terms: Iterable[str]) -> list[str]:
    """Acronyms of the printed ``statements`` that neither a statement nor a given meaning explains."""
    explained = {acronym for term in terms for acronym in _ACRONYM_RE.findall(term)}
    explained |= {
        acronym
        for statement in statements
        for acronym in _ACRONYM_RE.findall(statement)
        if _is_spelled_out(acronym, statement)
    }
    needed = (acronym for statement in statements for acronym in acronyms_to_explain(statement))
    return [acronym for acronym in dict.fromkeys(needed) if acronym not in explained]


def _comparable(text: str) -> str:
    return plain_dashes(text).casefold()


def metadata_problems(
    *, role_title: str, compensation: str, reports_to: str, jd_text: str, job_title: str
) -> list[str]:
    """What is wrong with the brief's metadata line; every value given must stand in the JD as given.

    ``job_title`` is the title the request names the job by; many job pages state it outside the JD text.
    """
    jd = _comparable(jd_text)
    problems: list[str] = []
    if role_title.strip() and _comparable(role_title) not in f"{jd}\n{_comparable(job_title)}":
        problems.append(f'role_title "{role_title}" is not in the JD; copy the title the JD states or leave it empty')
    if compensation.strip() and _comparable(compensation) not in jd:
        problems.append(f'compensation "{compensation}" is not in the JD; copy it word for word or leave it empty')
    reporting_lines = [
        sentence for sentence in re.split(r"(?<=[.!?;])\s+|\n+", str(jd_text or "")) if "report" in sentence.casefold()
    ]
    if reports_to.strip() and not any(_comparable(reports_to) in _comparable(line) for line in reporting_lines):
        problems.append(
            f'reports_to "{reports_to}" is not in a JD sentence about who the role reports to; '
            "copy it or leave it empty"
        )
    return problems


__all__ = [
    "JD_REPETITION_PROBLEM",
    "MAX_MEANING_WORDS",
    "MAX_TOPIC_WORDS",
    "acronyms_to_explain",
    "advice_topic_problems",
    "contains_term",
    "gloss_problems",
    "meaning_rule",
    "metadata_problems",
    "states_a_plan",
    "topic_rule",
    "unexplained_acronyms",
    "uses_term",
    "word_root",
]
