"""A judge-driven repair changes only the units a failing judge flagged.

A section is a list of units: a summary's sentences, a headline's segments, a bullet section's bullets, a
narrative's one sentence. ``repair_scope`` names the units a failing judge's quotes fall in; the writer is asked
for those units alone, and the splice functions put them into the judged draft, taking every other unit from that
draft byte for byte. Whatever else a reply contains is ignored, so an unflagged unit cannot get worse.

An omission quotes nothing in the draft. Exactly one unit may change for it (``omission_unit_id``): the unit that
cites the fact behind the missing need and the fewest others, else the last unit that serves no listed need, else the last unit.
A quote that cannot be found in the draft, or that repeats the whole section, places nothing either and is treated
the same way, never as leave to rewrite the section.
"""
from __future__ import annotations

import copy
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from apps_rg.runtime.contracts.prompt_validator_vocab_ssot import judge_quoted_failure_spans

_WORD_RE = re.compile(r"[a-z0-9$%&+]+")
_NEED_NUMBER_RE = re.compile(r"\bneed\s+(\d+)\b", re.IGNORECASE)
_OMISSION_PREFIX = "omission"
# A quote the judge trimmed or lightly altered still belongs to the unit that holds most of its words.
_MIN_SHARED_WORDS = 0.6


@dataclass(frozen=True)
class RepairUnit:
    unit_id: str
    text: str
    fact_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class RepairScope:
    """The units a repair may change, each with the judge findings it must answer."""

    open_ids: tuple[str, ...] = ()
    reasons: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def to_receipt(self) -> dict[str, Any]:
        return {"open_units": list(self.open_ids), "reasons": {k: list(v) for k, v in self.reasons.items()}}


def _words(text: Any) -> list[str]:
    return _WORD_RE.findall(str(text or "").lower())


def _cites(unit: RepairUnit, root_id: str) -> bool:
    return bool(root_id) and any(f == root_id or f.startswith(f"{root_id}#") for f in unit.fact_ids)


def omission_unit_id(units: Sequence[RepairUnit], span: str, role_needs: Sequence[Mapping[str, Any]] = ()) -> str:
    """The one unit that may change to add what a judge says is missing ("" only when there are no units)."""
    if not units:
        return ""
    roots = [str(n.get("root_id") or "").strip() for n in role_needs]
    number = _NEED_NUMBER_RE.search(str(span or ""))
    if number and 0 < int(number.group(1)) <= len(roots):
        need = int(number.group(1)) - 1
        # The one unit the caller says can hold this need, whatever it cites.
        if (only := str(role_needs[need].get("unit_id") or "")) in {u.unit_id for u in units}:
            return only
        root = roots[need]
        # An opening unit may cite every fact of the section; the unit about this work cites little else.
        citing = [u for u in units if _cites(u, root)]
        if citing:
            return min(citing, key=lambda u: len(u.fact_ids)).unit_id
    idle = [u for u in units if not any(_cites(u, r) for r in roots)] if any(roots) else []
    return (idle or list(units))[-1].unit_id


def units_holding(span: str, units: Sequence[RepairUnit]) -> list[str]:
    """The units a quoted span falls in; a quote that runs across units names each of them."""
    quote = _words(span)
    if not quote:
        return []
    words: list[str] = []
    owner: list[str] = []
    for unit in units:
        unit_words = _words(unit.text)
        words += unit_words
        owner += [unit.unit_id] * len(unit_words)
    for start in range(len(words) - len(quote) + 1):
        if words[start : start + len(quote)] == quote:
            return list(dict.fromkeys(owner[start : start + len(quote)]))
    wanted = set(quote)
    shared = {u.unit_id: len(wanted & set(_words(u.text))) / len(wanted) for u in units}
    best = max(shared, key=lambda uid: shared[uid], default="")
    return [best] if best and shared[best] >= _MIN_SHARED_WORDS else []


def repair_scope(
    units: Sequence[RepairUnit], x1d_rows: Sequence[Any], *, role_needs: Sequence[Mapping[str, Any]] = ()
) -> RepairScope:
    """The units the failing judges flagged. Judges that passed the draft open nothing."""
    failing = [
        r
        for r in x1d_rows or ()
        if isinstance(r, dict) and not r.get("advisory_only") and not r.get("pass") and not r.get("provider_blocked")
    ]
    if not failing or not units:
        return RepairScope()
    reasons: dict[str, list[str]] = {}
    for row in judge_quoted_failure_spans(failing):
        span = str(row["span"])
        missing = span.strip().lower().startswith(_OMISSION_PREFIX)
        named = [u.unit_id for u in units if not u.unit_id.isdigit() and u.unit_id in span]
        held = named or ([] if missing else units_holding(span, units))
        if not named and len(units) > 1 and len(held) == len(units):
            held = []
        for uid in held or [omission_unit_id(units, span, role_needs)]:
            reasons.setdefault(uid, []).append(f'{row["check_id"]} [{row["failure_tag"]}]: {span}')
    if not reasons:
        reasons[omission_unit_id(units, "", role_needs)] = ["a failing judge quoted no words from the draft"]
    order = [u.unit_id for u in units if u.unit_id in reasons]
    return RepairScope(open_ids=tuple(order), reasons={uid: tuple(dict.fromkeys(reasons[uid])) for uid in order})


def widen_scope(scope: RepairScope, extra: Mapping[str, Sequence[str]], order: Sequence[str]) -> RepairScope:
    """``scope`` plus units that a deterministic check on the judged draft names."""
    reasons = {uid: list(scope.reasons.get(uid, ())) for uid in scope.open_ids}
    for uid, why in extra.items():
        reasons.setdefault(uid, []).extend(why)
    ids = tuple(uid for uid in order if uid in reasons)
    return RepairScope(open_ids=ids, reasons={uid: tuple(dict.fromkeys(reasons[uid])) for uid in ids})


def repair_scope_block(scope: RepairScope, units: Sequence[RepairUnit], *, unit_noun: str) -> str:
    """What the writer is told: which units it may change and why, and that the rest is fixed."""
    texts = {u.unit_id: u.text for u in units}
    lines = [f"ONLY THESE {unit_noun.upper()}S MAY CHANGE (code keeps every other {unit_noun} exactly as drafted):"]
    for uid in scope.open_ids:
        lines.append(f'- {unit_noun} {uid}: "{texts.get(uid, "")}"')
        lines.extend(f"    judge finding: {why}" for why in scope.reasons.get(uid, ()))
    lines.append(
        "Change no more of each one than its findings need: keep its other wording, facts and figures. For a "
        "finding that something is missing, work it into the one named here from the verified evidence."
    )
    return "\n".join(lines)


def splice_text(prior: str, prior_units: Sequence[RepairUnit], replacements: Mapping[str, str]) -> str | None:
    """``prior`` with the named units' text replaced; None when a unit is not in ``prior`` verbatim."""
    out: list[str] = []
    pos = 0
    for unit in prior_units:
        at = prior.find(unit.text, pos)
        if at < 0:
            return None
        out.append(prior[pos:at])
        out.append(replacements.get(unit.unit_id, unit.text))
        pos = at + len(unit.text)
    out.append(prior[pos:])
    return "".join(out)


def splice_ledger(
    prior_rows: Sequence[Mapping[str, Any]],
    replaced: Mapping[str, str],
    new_rows: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """The draft's claim rows with only the replaced units' rows changed.

    ``replaced`` maps a unit id to its old text; a prior row belongs to that unit when its claim is that text or
    part of it. The unit's new row takes the first such row's place.
    """
    placed: set[str] = set()
    out: list[dict[str, Any]] = []
    for row in prior_rows:
        claim = str(row.get("claim_text") or "").strip()
        uid = next((u for u, old in replaced.items() if claim and claim in old), None)
        if uid is None:
            out.append(copy.deepcopy(dict(row)))
        elif uid not in placed:
            placed.add(uid)
            out.append(dict(new_rows[uid]))
    out.extend(dict(new_rows[uid]) for uid in replaced if uid not in placed)
    return out


def split_headline(headline: str) -> list[str]:
    return [part.strip() for part in str(headline or "").split("|") if part.strip()]


def splice_headline(
    judged: str, judged_rows: Sequence[Mapping[str, Any]], reply: str, reply_rows: Sequence[Mapping[str, Any]], open_ids: Sequence[str]
) -> tuple[str, list[dict[str, Any]]]:
    """The judged headline and claim rows with only the open segments (numbered from 1) taken from the reply.

    A replaced segment brings its own claim row or none, so a missing declaration stays missing. A reply with a
    different number of segments replaces nothing.
    """
    old, new = split_headline(judged), split_headline(reply)
    if len(old) != len(new):
        return judged, [dict(r) for r in judged_rows]
    taken = {n for n, (a, b) in enumerate(zip(old, new), 1) if str(n) in set(open_ids) and a != b}
    segments = [new[n - 1] if n in taken else old[n - 1] for n in range(1, len(old) + 1)]
    rows: list[dict[str, Any]] = []
    for n, segment in enumerate(segments, 1):
        source = reply_rows if n in taken else judged_rows
        rows += [copy.deepcopy(dict(r)) for r in source if str(r.get("claim_text") or "").strip() == segment]
    return " | ".join(segments) if taken else judged, rows


def splice_bullets(
    prior: Mapping[str, Any], reply: Mapping[str, Any], open_ids: Sequence[str], required_ids: Sequence[str]
) -> dict[str, Any]:
    """The judged bullet draft with only the open slots taken from the reply.

    A slot the draft lacks may always be filled; a slot the reply leaves out stays as drafted. Claim rows follow
    their bullet.
    """
    out = copy.deepcopy(dict(prior))
    old = {str(b.get("bullet_id") or ""): b for b in prior.get("bullets") or [] if isinstance(b, dict)}
    new = {str(b.get("bullet_id") or ""): b for b in reply.get("bullets") or [] if isinstance(b, dict)}
    allowed = set(open_ids) | {bid for bid in required_ids if bid not in old}
    taken = {bid for bid in new if bid in allowed and str(new[bid].get("bullet_text") or "").strip()}
    order = [bid for bid in required_ids if bid in old or bid in taken]
    order += [bid for bid in old if bid not in order]
    out["bullets"] = [copy.deepcopy(new[bid] if bid in taken else old[bid]) for bid in order]
    replaced = {bid: str((old.get(bid) or {}).get("bullet_text") or "").strip() for bid in taken}
    rows = {
        bid: _bullet_claim_row(new[bid], reply.get("claim_ledger") or [])
        for bid in taken
    }
    out["claim_ledger"] = splice_ledger(
        [r for r in prior.get("claim_ledger") or [] if isinstance(r, dict)], replaced, rows
    )
    return out


def bullet_repair_scope(
    bullets: Sequence[Any],
    required_ids: Sequence[str],
    x2_failed: Sequence[Mapping[str, Any]],
    x1d_rows: Sequence[Any],
    *,
    role_needs: Sequence[Mapping[str, Any]] = (),
) -> RepairScope:
    """The slots a bullet rewrite may change: those the failing judges flagged, those a failed check names, and
    those the draft lacks. A failed check that names no slot opens every slot only when nothing else is open.
    """
    units = bullet_units(bullets)
    scope = repair_scope(units, x1d_rows, role_needs=role_needs)
    order = list(dict.fromkeys([*required_ids, *(u.unit_id for u in units)]))
    present = {u.unit_id for u in units}
    extra: dict[str, list[str]] = {bid: ["the draft has no bullet for this slot"] for bid in required_ids if bid not in present}
    unnamed: list[str] = []
    for gate in x2_failed:
        gate_id = str(gate.get("gate_id") or "")
        if gate_id.startswith("x2_x1d_"):
            continue  # restates the judges' verdict, which the quotes above already place
        observed = gate.get("observed_value") or ""
        if isinstance(observed, (list, tuple)):  # a per-bullet report lists the bullets that passed too
            observed = [r for r in observed if not (isinstance(r, Mapping) and r.get("passed") is True)]
        text = f"{gate.get('failure_reason') or ''} {observed}"
        why = f"{gate_id}: {str(gate.get('failure_reason') or gate.get('observed_value'))[:300]}"
        own = {
            str(r.get("bullet_id") or ""): f" ({r['failure_reason']})"
            for r in (observed if isinstance(observed, list) else ())
            if isinstance(r, Mapping) and r.get("failure_reason")
        }
        named = [bid for bid in order if re.search(rf"\b{re.escape(bid)}\b", text)]
        for bid in named:
            extra.setdefault(bid, []).append(why + own.get(bid, ""))
        if not named:
            unnamed.append(why)
    if unnamed and not extra and not scope.open_ids:
        extra = {bid: list(unnamed) for bid in order}
    return widen_scope(scope, extra, order)


def changed_frozen_bullets(prior: Sequence[Any], after: Sequence[Any], open_ids: Sequence[str]) -> list[str]:
    """Bullets outside ``open_ids`` whose text is not byte for byte the judged draft's."""
    now = {u.unit_id: u.text for u in bullet_units(after)}
    return [u.unit_id for u in bullet_units(prior) if u.unit_id not in set(open_ids) and now.get(u.unit_id) != u.text]


def _bullet_claim_row(bullet: Mapping[str, Any], ledger: Sequence[Any]) -> dict[str, Any]:
    text = str(bullet.get("bullet_text") or "").strip()
    for row in ledger:
        if isinstance(row, dict) and str(row.get("claim_text") or "").strip() == text:
            return dict(row)
    return {"claim_text": text, "source_fact_ids": list(bullet.get("source_fact_ids") or [])}


def bullet_units(bullets: Sequence[Any]) -> list[RepairUnit]:
    return [
        RepairUnit(
            unit_id=str(b.get("bullet_id") or ""),
            text=str(b.get("bullet_text") or "").strip(),
            fact_ids=tuple(str(f) for f in b.get("source_fact_ids") or []),
        )
        for b in bullets or []
        if isinstance(b, dict) and str(b.get("bullet_id") or "")
    ]


def text_units(text: str, split: Callable[[str], list[str]], claim_rows: Sequence[Any] = ()) -> list[RepairUnit]:
    """Numbered units (1-based) of a text section, each with the facts its claim rows cite.

    A unit no row quotes takes the row at its own position when there is one row per unit.
    """
    units: list[RepairUnit] = []
    pieces = split(text)
    paired = list(claim_rows or ()) if len(claim_rows or ()) == len(pieces) else []
    for number, piece in enumerate(pieces, 1):
        facts = [
            str(f)
            for row in claim_rows or ()
            if isinstance(row, dict) and str(row.get("claim_text") or "").strip() and str(row["claim_text"]).strip() in piece
            for f in row.get("source_fact_ids") or []
        ]
        if not facts and paired and isinstance(paired[number - 1], dict):
            facts = [str(f) for f in paired[number - 1].get("source_fact_ids") or []]
        units.append(RepairUnit(str(number), piece, tuple(dict.fromkeys(facts))))
    return units


__all__ = [
    "RepairScope",
    "RepairUnit",
    "bullet_repair_scope",
    "bullet_units",
    "changed_frozen_bullets",
    "omission_unit_id",
    "repair_scope",
    "repair_scope_block",
    "splice_bullets",
    "splice_headline",
    "splice_ledger",
    "splice_text",
    "split_headline",
    "text_units",
    "units_holding",
    "widen_scope",
]
