"""Every draft a brief run wrote, with what each judge said about it, saved in the run folder.

A blocked brief used to leave only short quotes of the rejected text, so the failure could not be
reproduced without paying for the models again. The log is written after every step (a model answer,
a contract check, a judge verdict), so a run that ends in an exception still leaves its drafts.

One file per engine run, beside the retrieval receipt: ``<run>/apps_research/brief_attempts.json``.
It holds the writer's inputs (job description, research notes, the numbered facts, and the statements left
off that list with the reason for each), each writer prompt and its answer, the draft that was judged, the
evidence the judges were shown, and both judges' receipts. Nothing here is handed to a judge or to the
resume engine.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from apps_research.engines.company_brief.brief_facts import FactSheet

BRIEF_ATTEMPTS_SCHEMA = "apps_research.brief_attempts.v1"
BRIEF_ATTEMPTS_FILENAME = "brief_attempts.json"

_log = logging.getLogger(__name__)


def _sha256(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def brief_attempts_path(run_research_dir: Path) -> Path:
    """The first unused log path in ``run_research_dir``: a second engine run never overwrites the first."""
    path = run_research_dir / BRIEF_ATTEMPTS_FILENAME
    index = 2
    while path.exists():
        path = run_research_dir / f"{Path(BRIEF_ATTEMPTS_FILENAME).stem}_{index}.json"
        index += 1
    return path


class BriefAttemptLog:
    """Drafts and verdicts of one engine run; kept in memory only when no run folder is configured."""

    def __init__(self, path: Path | None, *, company: str) -> None:
        self._path = path
        self._doc: dict[str, Any] = {
            "schema_version": BRIEF_ATTEMPTS_SCHEMA,
            "company": company,
            "started_at_utc": datetime.now(timezone.utc).isoformat(),
            "attempts": [],
        }

    @property
    def path(self) -> Path | None:
        return self._path

    def to_dict(self) -> dict[str, Any]:
        """A detached copy of the log."""
        return json.loads(json.dumps(self._doc, ensure_ascii=False, default=str))

    def _current(self) -> dict[str, Any]:
        if not self._doc["attempts"]:
            self.begin(kind="first_draft")
        return self._doc["attempts"][-1]

    def begin(self, *, kind: str, jd_text: str = "", research_notes: str = "") -> None:
        """Open an attempt: ``first_draft`` or ``judge_repair``. The writer's inputs are stored once."""
        if research_notes and "research_notes" not in self._doc:
            self._doc["jd_text"] = jd_text
            self._doc["research_notes"] = research_notes
        self._doc["attempts"].append(
            {"attempt": len(self._doc["attempts"]) + 1, "kind": kind, "writer_calls": [], "contract_checks": []}
        )
        self._flush()

    def fact_sheet(self, sheet: FactSheet) -> None:
        """The facts the writer may pick from and every statement left out; the same for each attempt."""
        self._doc["facts"] = [fact.as_dict() for fact in sheet.facts]
        self._doc["facts_left_out"] = [item.as_dict() for item in sheet.left_out]
        self._flush()

    def writer_answer(self, *, step: str, prompt: str, raw_text: str) -> None:
        """One writer call: the exact prompt and the untouched answer."""
        self._current()["writer_calls"].append(
            {"step": step, "prompt": prompt, "prompt_sha256": _sha256(prompt), "raw_text": raw_text}
        )
        self._flush()

    def contract_check(self, *, step: str, text: str, violations: tuple[str, ...]) -> None:
        """A draft the brief contract checked, with the rules it broke (empty when it was sealed)."""
        self._current()["contract_checks"].append({"step": step, "text": text, "violations": list(violations)})
        self._flush()

    def handoff_verdict(self, *, draft_text: str, receipt: Mapping[str, Any]) -> None:
        """The draft handed to the judges and the handoff judge's (X2) receipt."""
        current = self._current()
        current["judged_text"] = draft_text
        current["judged_text_sha256"] = _sha256(draft_text)
        current["handoff_judge_x2"] = dict(receipt)
        self._flush()

    def brief_judge_verdict(
        self, *, profile_token: str, judge_payload: Mapping[str, Any], scorecard: Mapping[str, Any]
    ) -> None:
        """The brief judge's (Judge v3) scorecard, check by check, and the evidence it was shown."""
        self._current().setdefault("brief_judge_v3", []).append(
            {"profile": profile_token, "judge_payload": dict(judge_payload), "scorecard": dict(scorecard)}
        )
        self._flush()

    def _flush(self) -> None:
        if self._path is None:
            return
        temporary = self._path.with_name(f".{self._path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(
                json.dumps(self._doc, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
            )
            os.replace(temporary, self._path)
        except OSError as exc:
            # The log is evidence about the brief, never a gate on it.
            _log.warning("[BriefAttemptLog] could not write %s: %s", self._path, exc)


__all__ = ["BRIEF_ATTEMPTS_FILENAME", "BRIEF_ATTEMPTS_SCHEMA", "BriefAttemptLog", "brief_attempts_path"]
