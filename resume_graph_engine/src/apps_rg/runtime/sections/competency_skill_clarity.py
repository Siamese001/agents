"""Whether a skill's own name reads clearly to a cold reader of the Skills section.

The Skills section lists capability names a recruiter reads without context, and the writer may not
reword a row's terms beyond its own wording (``COMPETENCY_TERM_EVIDENCE_RULE``). A skill the graph
learned from the candidate's own engine can carry a name coined inside that engine: "Runtime gate
mesh design" spells the ``GateMesh`` component, a name that exists only as a code identifier, so a
cold reader cannot tell what it means. Such a skill stays out of the Skills section; it still backs
bullets and every other section.

The rule reads only what the skills graph already carries, never a list of names:

- an engine-derived skill row is one the graph evidences with repository files
  (``repo_evidence_files``);
- a coined internal name is a code identifier (CamelCase such as ``GateMesh``, a letter-digit code
  such as ``X2`` or ``L0``) that an engine-derived row lists among its ``source_concepts`` or writes
  in its own label, and that the candidate's resume vocabulary never uses: neither the base resume
  nor a skill row learned from resume sources writes it (the fact ledger is no test of that: its
  approved claims also quote the engine's own names, "gate mesh validation"), and no evidence prose in the graph (``source_snippets``, ``description``) spells it out as plain words
  ("GraphRAG" is resume vocabulary; "GateMesh" exists only in the engine's code);
- a skill's label is cold-reader clear unless it spells one of its own coined internal names.

An operator-approved plain-English display name (``skills_display_name`` with the operator's
provenance, ``confirmed_skills_display_name``) re-admits a skill whose label is not clear, as long
as the display name itself spells no coined internal name. The producer reads the predicate through
``is_held_internal_competency_skill_id`` (term eligibility, evidence pack, graph pool, judge packet)
and the Skills X2 shorthand gate reads ``coined_internal_name_in`` on term text, so the writer's
check and the producer's rule are the same rule.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

_BASE_RESUME_PATH = Path(__file__).resolve().parents[2] / "resume" / "base" / "amit_ayer_base_resume_v1.json"

_RAW_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_PART_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|[A-Z]+|\d+")
# A name longer than this many words is a phrase, not a coined identifier.
_MAX_NAME_WORDS = 6


def is_code_identifier(token: str) -> bool:
    """A token written as code: CamelCase, a letter-digit code, or snake_case (never a plain word)."""
    tok = str(token or "")
    if not tok or not re.search(r"[A-Za-z]", tok) or " " in tok:
        return False
    return bool(
        re.search(r"[a-z][A-Z]", tok)
        or re.search(r"[A-Za-z]\d|\d[A-Za-z]", tok)
        or ("_" in tok and re.search(r"[A-Za-z]_|_[A-Za-z]", tok))
    )


def _stem(word: str) -> str:
    w = word.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def identifier_words(token: str) -> list[str]:
    """The words a code identifier is made of ("GateMesh" -> gate, mesh; "X2" -> x, 2)."""
    words: list[str] = []
    for part in str(token or "").split("_"):
        words.extend(p.lower() for p in _CAMEL_PART_RE.findall(part))
    return words


def _name_key(words: Iterable[str]) -> str:
    return "".join(_stem(w) for w in words if w)


def _word_runs(text: str, *, expand_identifiers: bool) -> list[list[str]]:
    """Runs of plain words in ``text``. A code identifier either breaks the run (evidence prose,
    where it is not a plain-English spelling) or contributes its own words (a label or a term,
    where "GateMesh" and "gate mesh" read the same)."""
    runs: list[list[str]] = [[]]
    for tok in _RAW_TOKEN_RE.findall(str(text or "")):
        if is_code_identifier(tok):
            if expand_identifiers:
                runs[-1].extend(identifier_words(tok))
            else:
                runs.append([])
            continue
        runs[-1].extend(w.lower() for w in tok.split("_") if w)
    return [run for run in runs if run]


def _run_keys(runs: Iterable[list[str]], max_words: int = _MAX_NAME_WORDS) -> set[str]:
    keys: set[str] = set()
    for run in runs:
        for start in range(len(run)):
            for end in range(start + 1, min(len(run), start + max_words) + 1):
                keys.add(_name_key(run[start:end]))
    return keys


def _text_keys(text: str) -> set[str]:
    return _run_keys(_word_runs(text, expand_identifiers=True))


def _skill_label(row: Mapping[str, Any]) -> str:
    return str(row.get("capability") or row.get("subpillar") or row.get("label") or "")


def _is_engine_derived(row: Mapping[str, Any]) -> bool:
    return any(str(path).strip() for path in row.get("repo_evidence_files") or ())


def _evidence_prose(row: Mapping[str, Any]) -> list[str]:
    return [str(s) for s in row.get("source_snippets") or () if str(s).strip()] + [str(row.get("description") or "")]


def _resume_source_text(row: Mapping[str, Any]) -> list[str]:
    """Everything a skill row learned from resume sources writes (label, phrases, concepts, prose)."""
    parts = [_skill_label(row), *(_evidence_prose(row))]
    for key in ("allowed_phrases", "source_concepts"):
        parts.extend(str(v) for v in row.get(key) or () if str(v).strip())
    return parts


def coined_internal_names_from_rows(
    rows: Iterable[Mapping[str, Any]],
    resume_texts: Iterable[str] = (),
) -> dict[str, str]:
    """Coined internal names (name key -> identifier as written) the skill rows carry.

    A candidate name is a code identifier an engine-derived row lists in ``source_concepts`` or
    writes in its label. It is resume vocabulary, never coined, when ``resume_texts`` (the base
    resume) or a skill row learned from resume sources writes it in any form, or when any row's
    evidence prose spells its words as plain words.
    """
    skill_rows = [row for row in rows if isinstance(row, Mapping)]
    plain_spellings: set[str] = set()
    for text in resume_texts:
        plain_spellings |= _text_keys(text)
    for row in skill_rows:
        if not _is_engine_derived(row):
            for text in _resume_source_text(row):
                plain_spellings |= _text_keys(text)
        for prose in _evidence_prose(row):
            plain_spellings |= _run_keys(_word_runs(prose, expand_identifiers=False))
    names: dict[str, str] = {}
    for row in skill_rows:
        if not _is_engine_derived(row):
            continue
        candidates = [str(c) for c in row.get("source_concepts") or () if is_code_identifier(str(c))]
        candidates += [tok for tok in _RAW_TOKEN_RE.findall(_skill_label(row)) if is_code_identifier(tok)]
        for ident in candidates:
            words = identifier_words(ident)
            key = _name_key(words)
            if key and len(words) <= _MAX_NAME_WORDS and key not in plain_spellings:
                names.setdefault(key, ident)
    return names


def _skill_rows() -> list[dict[str, Any]]:
    from apps_rg.fact_inventory.augmented_skills_graph import load_augmented_skills_graph

    return [row for row in load_augmented_skills_graph().get("skill_rows") or () if isinstance(row, dict) and row.get("skill_id")]


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _strings(item)


def _base_resume_texts() -> list[str]:
    return list(_strings(json.loads(_BASE_RESUME_PATH.read_text(encoding="utf-8"))))


@lru_cache(maxsize=1)
def coined_internal_names() -> dict[str, str]:
    """Coined internal names in the live skills graph (name key -> identifier as written)."""
    return coined_internal_names_from_rows(_skill_rows(), _base_resume_texts())


def _names_in(text: str, table: Mapping[str, str]) -> list[str]:
    if not table or not str(text or "").strip():
        return []
    keys = _text_keys(text)
    return [table[key] for key in sorted(table) if key in keys]


def skill_label_coined_name(row: Mapping[str, Any], names: Mapping[str, str] | None = None) -> str:
    """The coined internal name a skill row's own label spells ("Runtime gate mesh design" ->
    "GateMesh"), or "" when the label is clear. Only an engine-derived row's label can spell one."""
    if not isinstance(row, Mapping) or not _is_engine_derived(row):
        return ""
    found = _names_in(_skill_label(row), coined_internal_names() if names is None else names)
    return found[0] if found else ""


def skill_row_cold_reader_clear(row: Mapping[str, Any], names: Mapping[str, str] | None = None) -> bool:
    """Whether a skill row may name a Skills-section term: its label spells no coined internal name,
    or the operator approved a plain-English display name that spells none."""
    if not skill_label_coined_name(row, names):
        return True
    return bool(skills_section_display_name_for_row(row, names))


def skills_section_display_name_for_row(row: Mapping[str, Any], names: Mapping[str, str] | None = None) -> str:
    """The operator-approved plain-English display name of a skill row, when it is itself clear."""
    from apps_rg.fact_inventory.skills_graph.graph_builder import confirmed_skills_display_name

    display = confirmed_skills_display_name(row)
    if not display:
        return ""
    table = coined_internal_names() if names is None else names
    if _names_in(display, table) or any(is_code_identifier(t) for t in _RAW_TOKEN_RE.findall(display)):
        return ""
    return display


@lru_cache(maxsize=1)
def skill_label_internal_names() -> dict[str, str]:
    """The coined internal names some skill's own label spells (name key -> identifier as written).

    These are the names that keep a skill out of the Skills section, so they are also the names no
    Skills term may spell (``coined_internal_name_in``, the X2 shorthand gate's backstop).
    """
    names = coined_internal_names()
    out: dict[str, str] = {}
    for row in _skill_rows():
        if _is_engine_derived(row):
            for ident in _names_in(_skill_label(row), names):
                out.setdefault(_name_key(identifier_words(ident)), ident)
    return out


@lru_cache(maxsize=8)
def _public_text_keys(public_text: str) -> frozenset[str]:
    return frozenset(_text_keys(public_text))


def coined_internal_name_in(
    text: str,
    names: Mapping[str, str] | None = None,
    *,
    public_text: str = "",
) -> str:
    """The internal name a Skills term spells ("gate mesh design" -> "GateMesh"), or "".

    Reads the names that keep a skill out of the Skills section (``skill_label_internal_names``)
    unless ``names`` is given. A name the verified evidence the term is checked against
    (``public_text``) writes is resume vocabulary there, the same test that makes a name coined.
    """
    found = _names_in(text, skill_label_internal_names() if names is None else names)
    if found and str(public_text or "").strip():
        public = _public_text_keys(str(public_text))
        found = [name for name in found if _name_key(identifier_words(name)) not in public]
    return found[0] if found else ""


@lru_cache(maxsize=1)
def _unclear_skill_ids() -> frozenset[str]:
    names = coined_internal_names()
    return frozenset(
        str(row["skill_id"]).strip()
        for row in _skill_rows()
        if not skill_row_cold_reader_clear(row, names)
    )


@lru_cache(maxsize=1)
def _display_names_by_skill_id() -> dict[str, str]:
    names = coined_internal_names()
    out: dict[str, str] = {}
    for row in _skill_rows():
        display = skills_section_display_name_for_row(row, names)
        if display:
            out[str(row["skill_id"]).strip()] = display
    return out


def skill_name_cold_reader_clear(skill_id: Any) -> bool:
    """Whether the graph skill ``skill_id`` may name a Skills-section term (unknown ids are clear)."""
    return str(skill_id or "").strip() not in _unclear_skill_ids()


def skills_section_display_name(skill_id: Any) -> str:
    """The operator-approved plain-English display name of a graph skill, or ""."""
    return _display_names_by_skill_id().get(str(skill_id or "").strip(), "")


def skills_excluded_for_unclear_names() -> frozenset[str]:
    """Every graph skill the Skills section leaves out because its name is not cold-reader clear."""
    return _unclear_skill_ids()


__all__ = [
    "coined_internal_name_in",
    "coined_internal_names",
    "coined_internal_names_from_rows",
    "identifier_words",
    "is_code_identifier",
    "skill_label_coined_name",
    "skill_label_internal_names",
    "skill_name_cold_reader_clear",
    "skill_row_cold_reader_clear",
    "skills_excluded_for_unclear_names",
    "skills_section_display_name",
    "skills_section_display_name_for_row",
]
