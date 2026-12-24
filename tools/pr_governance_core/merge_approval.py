"""Branch-bound lookup of the human merge approval required by the checker lock.

Reads both ledgers that record a human answer: ``central_hitl_decisions`` (written by the
core-governance AskUserQuestion/ask_question hook) and the legacy ``hitl_decisions`` table.
A record counts only when it names the branch being merged, and the newest such record wins.
Anything but the recommended option or a short plain yes ("yes, merge it") holds the merge and costs one re-ask;
this is how ``OVERRIDDEN`` (another option was picked) and ``ANSWERED`` (typed text, or a pick with a note) are read.
A recommended option that does not approve ("Fix the tests first") holds too, so an older yes never outlives it.
A question the human never answered is neither a yes nor a hold.
"""
from __future__ import annotations

import ast
import contextlib
import datetime as dt
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Optional

from .common import run_git, slugify_branch
from .merge_lock import resolve_git_common_dir

_MERGE_CATEGORIES = ("pr_merge_authorization", "merge_approval", "pr_merge")
_HUMAN_ACTIONS = frozenset({"APPROVED", "HUMAN_SELECTED", "ANSWERED", "OVERRIDDEN"})
_STRICT_ACTIONS = frozenset({"ANSWERED", "OVERRIDDEN"})
_NOT_ANSWERED_RE = re.compile(r"^\s*\[(?:(?:User did not answer|User dismissed)[^\]]*\]?|No preference\])\s*")
_SYNTHETIC_MARKERS = (
    "autonomous_gate",
    "proceed_autonomously",
    "autonomous policy supervisor",
    "stop_hook_auto_proceed",
    "unauthorized autonomous approval",
)
_LABEL_PREFIX_RE = re.compile(
    r"^\W*(?:recommended\W+)?(?:(?:confidence\W+)?(?:high|medium|low)\W*(?:\d+\s*%\)?)?\W+)?(?:recommended\W+)?",
    re.IGNORECASE,
)
_AFFIRMATIVE_RE = re.compile(r"\b(?:merge|approved?|promote|yes|land)\b", re.IGNORECASE)
_CONFIDENCE_TAG_RE = re.compile(r"\W+(?:confidence\W+)?(?:high|medium|low)\W*\d+\s*%\W*$", re.IGNORECASE)
_DECLINE_START_RE = re.compile(
    r"^(?:hold|reject|abort|cancel|defer|decline|keep|leave|stage|wait|no\b|not\b|don'?t|do not)", re.IGNORECASE
)
_DECLINE_ANYWHERE_RE = re.compile(
    r"\b(?:do\s+not|don'?t|without)\s+(?:merg|promot)|\bnot\s+(?:yet|now|merge)\b|"
    r"\b(?:hold|reject|abort|cancel|defer|decline)\s+(?:the\s+)?(?:merge|merging|promotion|pr\b|branch)",
    re.IGNORECASE,
)


def _chosen_answer(prompt: str, selected: str) -> Optional[tuple[str, str]]:
    """Return ``(answer, its option description)``.

    The hook stores the whole tool response, which repeats every offered option, so only the
    ``answers`` entry may be read. An unreadable response, or only a free text reply, returns None (a hold);
    one without any answer reads as empty.
    """
    text = selected.strip()
    if not text.startswith("{"):
        return text, ""
    data: Any = None
    with contextlib.suppress(ValueError, SyntaxError, TypeError):
        data = ast.literal_eval(text)
    if data is None:
        with contextlib.suppress(ValueError):
            data = json.loads(text)
    answers = data.get("answers") if isinstance(data, dict) else None
    if not isinstance(answers, dict):
        return None
    if not answers:
        return None if data.get("response") else ("", "")
    value = answers.get(prompt) if prompt in answers else (next(iter(answers.values())) if len(answers) == 1 else None)
    if value is None:
        return None
    answer = " ".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value)
    description = ""
    for question in data.get("questions") or []:
        for option in (question.get("options") or []) if isinstance(question, dict) else []:
            if isinstance(option, dict) and str(option.get("label")) == answer:
                description = str(option.get("description") or "")
    return answer, description


def _names_branch(text: str, branch: str) -> bool:
    for name in (branch, slugify_branch(branch)):
        if not re.search(r"[/_-]", name):
            continue  # a bare word would match ordinary prose
        if re.search(rf"(?<![A-Za-z0-9_/-]){re.escape(name)}(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])", text, re.IGNORECASE):
            return True
    return False


def _is_decline(answer: str) -> bool:
    body = _LABEL_PREFIX_RE.sub("", answer)
    return bool(_DECLINE_START_RE.search(body) or _DECLINE_ANYWHERE_RE.search(answer))


def _is_plain_yes(answer: str, branch: str) -> bool:
    """Closed rule: the whole answer is one or two approving words, then at most this branch, "now" or "into main"."""
    body = _CONFIDENCE_TAG_RE.sub("", _LABEL_PREFIX_RE.sub("", answer))
    yes, gap = _AFFIRMATIVE_RE.pattern, r"[,.:;!]?\s+"
    names = "|".join(map(re.escape, (branch, slugify_branch(branch))))
    tail = rf"(?:it|this(?: branch)?|the branch|{names}|now|(?:in)?to main)"
    plain = re.fullmatch(rf"{yes}(?:{gap}{yes})?(?:{gap}{tail})*[\s.!]*", body, re.IGNORECASE)
    return bool(plain) and "?" not in answer


def _provenance(row: dict[str, Any]) -> dict[str, Any]:
    """What the recorder noted about the answer; a missing or broken entry counts as empty."""
    with contextlib.suppress(ValueError, TypeError):
        data = json.loads(row.get("operator_provenance_json") or "{}")
        if isinstance(data, dict):
            return data
    return {}


def _parse_time(value: str) -> Optional[dt.datetime]:
    with contextlib.suppress(ValueError):
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)
    return None


def _read_rows(db_file: Path, primary_root: Path) -> list[dict[str, Any]]:
    marks = ",".join("?" for _ in _MERGE_CATEGORIES)
    rows: list[dict[str, Any]] = []
    with contextlib.closing(sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True, timeout=5.0)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "hitl_decisions" in tables:
            sql = f"SELECT * FROM hitl_decisions WHERE category IN ({marks})"
            rows += [dict(r) for r in conn.execute(sql, _MERGE_CATEGORIES)]
        if "central_hitl_decisions" in tables:
            # The global rollup holds every repo, and branch names repeat across repos.
            sql = f"SELECT * FROM central_hitl_decisions WHERE category IN ({marks}) AND repo_root = ?"
            rows += [dict(r, _central=True) for r in conn.execute(sql, (*_MERGE_CATEGORIES, str(primary_root)))]
    return rows


def find_branch_merge_approval(repo_root: Path, branch: str, db_files: Iterable[Path]) -> tuple[bool, str]:
    """Return ``(True, decision_id)`` or ``(False, reason)`` for the newest human decision on ``branch``."""
    common = resolve_git_common_dir(repo_root)
    primary_root = common.parent if common.name == ".git" else Path(repo_root).resolve()

    matches: list[tuple[dt.datetime, bool, dict[str, Any]]] = []
    for db_file in db_files:
        if not db_file.is_file():
            continue
        try:
            rows = _read_rows(db_file, primary_root)
        except sqlite3.Error:
            continue
        for row in rows:
            central = bool(row.get("_central"))
            action = str(row.get("operator_action") or "").strip().upper()
            op_class = str(row.get("operator_class") or ("" if central else "human_operator")).strip().lower()
            selected = str(row.get("selected_option") or "")
            prompt = str(row.get("prompt") or "")
            blob = " ".join(
                str(row.get(k) or "")
                for k in ("operator_id", "operator_class", "operator_action", "context_summary", "selected_option")
            ).lower()
            if op_class != "human_operator" or action not in _HUMAN_ACTIONS or any(m in blob for m in _SYNTHETIC_MARKERS):
                continue
            strict = action in _STRICT_ACTIONS
            provenance = _provenance(row)
            noted = strict and bool(str(provenance.get("note") or "").strip())
            chosen = _chosen_answer(prompt, selected)
            unreadable = chosen is None
            shown, description = chosen or ("", "")
            answer = _NOT_ANSWERED_RE.sub("", shown).strip()
            if not (answer or noted or unreadable) and (shown.strip() or not strict):
                continue  # never answered
            picked = str(provenance.get("picked_description") or "")
            text = " ".join((prompt, str(row.get("context_summary") or ""), answer, description, picked))
            if str(row.get("branch") or "") != branch and not _names_branch(text, branch):
                continue
            recorded = _parse_time(str(row.get("recorded_at") or row.get("created_at") or ""))
            if recorded is None:
                continue
            approves = _is_plain_yes(answer, branch) if strict else bool(_AFFIRMATIVE_RE.search(answer))
            declined = noted or not approves or _is_decline(answer)
            matches.append((recorded, declined, row))

    if not matches:
        return False, f"no human merge approval names branch '{branch}'"
    recorded, declined, row = max(matches, key=lambda m: (m[0], m[1]))
    decision_id = str(row.get("decision_id") or "ok")
    if declined:
        return False, f"the newest human merge decision for '{branch}' ({decision_id}) declined the merge"

    # Bind to the approved head: author dates survive a rebase, so only new work makes an approval stale.
    authored = [int(t) for t in run_git(["log", "--format=%at", f"main..{branch}"], cwd=repo_root).split()]
    if authored and recorded.timestamp() < max(authored):
        return False, f"approval {decision_id} is older than the newest commit on '{branch}'"
    if str(row.get("branch") or "") == branch and row.get("tree_sha"):
        tree = run_git(["rev-parse", f"{branch}^{{tree}}"], cwd=repo_root).strip()
        if tree != row["tree_sha"]:
            return False, f"approval {decision_id} was given for a different tree of '{branch}'"
    return True, decision_id
