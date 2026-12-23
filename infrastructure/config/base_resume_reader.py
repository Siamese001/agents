"""Read the approved base resume by path, for engines that may not import the resume engine.

The reader follows ``active_base_resume_pointer.json`` to the resume file it names and returns each
job with its bullets. It fails closed: a missing or broken pointer, resume, job or bullet raises
:class:`BaseResumeError`. Nothing here imports ``apps_rg``, ``resume_engine`` or ``outreach_engine``.

Figures the user holds never leave this module. A bullet that states one is dropped from the job it
belongs to, and asking for it by id raises :class:`HeldFigureError`.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Mapping

from infrastructure.types.metric_lexical_primitives import extract_normalized_dollars, normalize_dollar_token

BASE_RESUME_SOURCE_PREFIX: Final[str] = "base_resume:"

_RESUME_SRC_REL: Final[Path] = Path("resume_graph_engine") / "src"
_POINTER_REL: Final[Path] = _RESUME_SRC_REL / "apps_rg" / "resume" / "base" / "active_base_resume_pointer.json"

# The user holds these IBM figures everywhere. Resume-only section holds stay in the resume engine.
HELD_FIGURES_BY_EMPLOYER: Final[dict[str, tuple[str, ...]]] = {"IBM": ("$15M", "30%")}
HELD_BULLET_IDS: Final[frozenset[str]] = frozenset({"bul_ibm_002", "bul_ibm_005"})

# "Production Adoption: Standardized the ..." -> "Standardized the ..."
_LABEL_RE: Final[re.Pattern[str]] = re.compile(r"^[^:.;]{1,120}:\s+(?=\S)")


class BaseResumeError(RuntimeError):
    """The approved base resume is missing, unreadable or does not hold what was asked for."""


class HeldFigureError(BaseResumeError):
    """The bullet states a figure the user holds, so it may not be used."""


@dataclass(frozen=True)
class BaseResumeBullet:
    bullet_id: str
    text: str
    metric: str | None = None
    domain: str = ""

    @property
    def statement(self) -> str:
        """The bullet text without its leading ``Label:``."""
        return _LABEL_RE.sub("", self.text, count=1).strip()

    @property
    def source_reference(self) -> str:
        return f"{BASE_RESUME_SOURCE_PREFIX}{self.bullet_id}"


@dataclass(frozen=True)
class BaseResumeJob:
    job_id: str
    employer: str
    title: str
    start_date: str
    end_date: str
    is_current: bool
    bullets: tuple[BaseResumeBullet, ...] = ()

    @property
    def dates(self) -> str:
        return f"{self.start_date} to {self.end_date}"


@dataclass(frozen=True)
class BaseResume:
    base_resume_id: str
    path: Path
    jobs: tuple[BaseResumeJob, ...]
    held_bullet_ids: frozenset[str] = frozenset()

    @property
    def current_job(self) -> BaseResumeJob:
        return next(job for job in self.jobs if job.is_current)

    def find_bullet(self, bullet_id: str) -> tuple[BaseResumeJob, BaseResumeBullet]:
        """Return the job and bullet for ``bullet_id``; held and unknown ids raise."""
        if bullet_id in self.held_bullet_ids:
            raise HeldFigureError(f"Base resume bullet {bullet_id!r} states a figure the user holds.")
        for job in self.jobs:
            for bullet in job.bullets:
                if bullet.bullet_id == bullet_id:
                    return job, bullet
        raise BaseResumeError(f"Base resume {self.base_resume_id!r} has no bullet {bullet_id!r}.")


_ONES: Final[tuple[str, ...]] = (
    "", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
    "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
)
_TENS: Final[tuple[str, ...]] = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")
_FIGURE_RE: Final[re.Pattern[str]] = re.compile(r"(\$?)(\d{1,2})(M|%)")
_PERCENT_UNIT: Final[str] = r"(?:%|percent(?:age[ -]points?)?\b|per[ -]cent\b|pct\b)"
# "15M customers" counts people, not money.
_NOT_MONEY: Final[str] = (
    r"(?!\+?[ -](?:\w+[ -])?(?:accounts?|calls?|clients?|customers?|devices?|documents?|events?|households?|interactions?|"
    r"lines?|members?|messages?|people|policyholders?|records?|requests?|rows?|tokens?|transactions?|users?)\b)"
)


def _in_words(number: int) -> str:
    """A pattern for a whole number from 1 to 99 written in words."""
    if number < 20:
        return _ONES[number]
    tens, ones = divmod(number, 10)
    return _TENS[tens] + (rf"[ -]?{_ONES[ones]}" if ones else "")


def _plain_text(text: str) -> str:
    """Text with one kind of space, dash and percent sign, so one pattern matches every way of typing a figure."""
    plain = unicodedata.normalize("NFKC", str(text or ""))
    # A long dash with spaces around it separates two statements: "As of June 30 \u2014 12% above plan".
    plain = re.sub(r"\s+[\u2014\u2015]\s+", " ; ", plain)
    return re.sub(r"\s+", " ", re.sub(r"[\u2010-\u2015\u2212]", "-", plain))


# "30+%", "30-plus percent"
_AND_UP: Final[str] = r"(?:\+|[ -]plus)?"
# The upper end of a range: "to 40", "-40", "or nearly 40", "to forty-five".
_RANGE_END: Final[str] = (
    r"(?:[ -](?P<joiner>to|and|or)[ -]| ?- ?)(?:(?:nearly|almost|over|about|around|roughly|up to|more than|as much as|even) )?"
    rf"(?P<end_dollar>\$ ?)?(?:(?P<end>\d{{1,3}}(?:\.\d+)?)|(?P<end_words>(?:{'|'.join(_TENS[2:])})(?:[ -](?:{'|'.join(_ONES[1:10])}))?"
    rf"|{'|'.join(sorted(_ONES[10:], key=len, reverse=True))}))"
)
_MONTH_BEFORE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\b(?:jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec)(?:[a-z]*)\.? |\d[/-])$", re.IGNORECASE
)


@lru_cache(maxsize=64)
def _figure_patterns(figure: str) -> tuple[int, re.Pattern[str], re.Pattern[str]]:
    """The number in a held figure such as ``$15M`` or ``30%``, and how it is written alone and as the low end of a range."""
    parts = _FIGURE_RE.fullmatch(figure)
    if parts is None:
        raise BaseResumeError(f"Held figure {figure!r} is not written as $<number>M or <number>%.")
    number = int(parts.group(2))
    digits = rf"(?<![\d.,]){number}(?:\.0+)?"
    words = rf"(?<!hundred )(?<!hundred and )(?<!hundred-)\b{_in_words(number)}"
    if parts.group(3) == "%":
        alone = rf"(?:{digits}|{words}){_AND_UP}[ -]*{_PERCENT_UNIT}"
        in_range = rf"(?P<low>{digits}|{words}){_AND_UP}{_RANGE_END}{_AND_UP}[ -]*{_PERCENT_UNIT}"
    else:
        # A dollar sign makes any spelling of million count; without one, a lone small "m" may be minutes or metres.
        signed = r"[ -]?(?:mm?|mn|mil|mio|million)\b"
        plain = r"(?:(?-i:[ -]?MM?)|[ -]?mn|[ -]?mil(?:lion)?)"
        alone = (
            rf"(?:\$|\busd) ?{number}(?:\.0+)?{_AND_UP}{signed}"
            rf"|(?:\$ ?|(?<![\d.,])){number},000,000(?![\d,]){_NOT_MONEY}"
            rf"|(?:{digits}{_AND_UP}{plain}|{words}{_AND_UP}[ -]million)\b{_NOT_MONEY}"
        )
        in_range = (
            rf"(?P<dollar>\$ ?|\busd ?)?(?P<low>{digits}|{words}){_AND_UP}{_RANGE_END}{_AND_UP}"
            rf"(?:(?(dollar){signed}|(?!))|{plain}\b{_NOT_MONEY})"
        )
    return number, re.compile(alone, re.IGNORECASE), re.compile(in_range, re.IGNORECASE)


def _number_in_words(words: str) -> int:
    tens, _, ones = words.lower().replace("-", " ").partition(" ")
    return _ONES.index(tens) if tens in _ONES else _TENS.index(tens) * 10 + (_ONES.index(ones) if ones else 0)


def _is_range(match: re.Match[str], number: int, text: str) -> bool:
    """Whether the held number really opens a range: not a date, a count or a fall from one number to a smaller one."""
    end = float(match.group("end")) if match.group("end") else _number_in_words(match.group("end_words"))
    if end <= number or _MONTH_BEFORE_RE.search(text[: match.start()]):
        return False
    between = re.search(r"\bbetween $", text[: match.start()], re.IGNORECASE)
    if "dollar" not in match.re.groupindex:
        # "a team of 30 and 40% of them were new" counts people first.
        counts = match.group("joiner") == "and" and re.search(r"\b(?:of|led|had|hired|managed|with) $", text[: match.start()])
        return not match.group("end_dollar") and (bool(between) or not counts)
    # "a team of 15 to $20M" and "a team of 15 and 20 million in savings" count people first.
    return bool(match.group("dollar") or between or not (match.group("end_dollar") or match.group("joiner") == "and"))


def _states_figure(figure: str, text: str) -> bool:
    number, alone, in_range = _figure_patterns(figure)
    return bool(alone.search(text)) or any(_is_range(m, number, text) for m in in_range.finditer(text))


def held_figures_in(text: str, *, employer: str | None = None) -> tuple[str, ...]:
    """Held figures stated in ``text`` in digits or words. With no employer named, every held figure applies."""
    figures = [
        figure
        for held_employer, held in HELD_FIGURES_BY_EMPLOYER.items()
        if employer is None or held_employer.casefold() == employer.strip().casefold()
        for figure in held
    ]
    raw = _plain_text(text)
    # The shared dollar parser also reads the ends of a range, such as "$10-15m".
    dollars = extract_normalized_dollars(raw)
    found: list[str] = []
    for figure in figures:
        in_dollars = figure.startswith("$") and normalize_dollar_token(figure) in dollars
        if figure not in found and (in_dollars or _states_figure(figure, raw)):
            found.append(figure)
    return tuple(found)


def _read_json(path: Path, what: str) -> Mapping[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BaseResumeError(f"Cannot read the {what} at {path}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise BaseResumeError(f"The {what} at {path} is not a JSON object.")
    return data


def _repo_root(repo_root: Path | None) -> Path:
    return (repo_root or Path(__file__).resolve().parents[2]).resolve()


def active_base_resume_path(repo_root: Path | None = None) -> Path:
    """The resume file named by the active pointer."""
    root = _repo_root(repo_root)
    pointer_path = root / _POINTER_REL
    active = _read_json(pointer_path, "active base resume pointer").get("active_base_resume")
    file_path = str(active.get("file_path") or "").strip() if isinstance(active, Mapping) else ""
    if not file_path:
        raise BaseResumeError(f"The active base resume pointer at {pointer_path} names no file.")
    src_root = (root / _RESUME_SRC_REL).resolve()
    resume_path = (src_root / file_path).resolve()
    if not resume_path.is_relative_to(src_root) or not resume_path.is_file():
        raise BaseResumeError(f"The active base resume pointer names a file that does not exist: {file_path}")
    return resume_path


def _required(row: Mapping[str, Any], key: str, where: str) -> str:
    value = str(row.get(key) or "").strip()
    if not value:
        raise BaseResumeError(f"{where} has no {key!r}.")
    return value


def _parse_job(row: Any, held_ids: set[str]) -> BaseResumeJob:
    if not isinstance(row, Mapping):
        raise BaseResumeError("A base resume job is not a JSON object.")
    where = f"Base resume job {row.get('fact_id')!r}"
    employer = _required(row, "employer", where)
    bullets: list[BaseResumeBullet] = []
    for item in row.get("bullets") or ():
        if not isinstance(item, Mapping):
            raise BaseResumeError(f"{where} holds a bullet that is not a JSON object.")
        bullet = BaseResumeBullet(
            bullet_id=_required(item, "bullet_id", where),
            text=_required(item, "text", f"{where} bullet {item.get('bullet_id')!r}"),
            metric=str(item.get("metric_raw") or "").strip() or None,
            domain=str(item.get("domain") or "").strip(),
        )
        if bullet.bullet_id in HELD_BULLET_IDS or held_figures_in(f"{bullet.text} {bullet.metric or ''}", employer=employer):
            held_ids.add(bullet.bullet_id)
            continue
        bullets.append(bullet)
    return BaseResumeJob(
        job_id=_required(row, "fact_id", where),
        employer=employer,
        title=_required(row, "title", where),
        start_date=_required(row, "start_date", where),
        end_date=_required(row, "end_date", where),
        is_current=row.get("is_current") is True,
        bullets=tuple(bullets),
    )


@lru_cache(maxsize=8)
def _load(path: Path, mtime_ns: int, size: int) -> BaseResume:
    data = _read_json(path, "base resume")
    facts = data.get("facts")
    rows = facts.get("employment") if isinstance(facts, Mapping) else None
    if not isinstance(rows, list) or not rows:
        raise BaseResumeError(f"The base resume at {path} lists no jobs.")
    held_ids: set[str] = set()
    jobs = tuple(_parse_job(row, held_ids) for row in rows)
    if sum(job.is_current for job in jobs) != 1:
        raise BaseResumeError(f"The base resume at {path} must mark exactly one current job.")
    return BaseResume(
        base_resume_id=_required(data, "base_resume_id", f"The base resume at {path}"),
        path=path,
        jobs=jobs,
        held_bullet_ids=frozenset(held_ids),
    )


def base_resume_fingerprint(repo_root: Path | None = None) -> tuple[str, int, int]:
    """Path, modified time and size of the active resume file, for cache keys."""
    path = active_base_resume_path(repo_root)
    stat = path.stat()
    return str(path), stat.st_mtime_ns, stat.st_size


def load_base_resume(repo_root: Path | None = None) -> BaseResume:
    """Load the active base resume; edits to the file or the pointer are picked up on the next call."""
    path, mtime_ns, size = base_resume_fingerprint(repo_root)
    return _load(Path(path), mtime_ns, size)


__all__ = [
    "BASE_RESUME_SOURCE_PREFIX",
    "BaseResume",
    "BaseResumeBullet",
    "BaseResumeError",
    "BaseResumeJob",
    "HELD_BULLET_IDS",
    "HELD_FIGURES_BY_EMPLOYER",
    "HeldFigureError",
    "active_base_resume_path",
    "base_resume_fingerprint",
    "held_figures_in",
    "load_base_resume",
]
