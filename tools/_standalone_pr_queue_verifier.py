"""Auto-synced standalone PR queue v2 Schema 5.0.0 verifier primitives fallback."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

CORE_GOVERNANCE_LINTERS_SHA256 = "3a9888896039a98cb1c59f93fc5da1584e16a373e5455382b13ef8f6a38b1d79"

SCHEMA_VERSION = "5.0.0"

CANONICAL_DISPOSITIONS: tuple[str, ...] = (
    "Promote to Main",
    "Complete In-Flight Work",
    "Salvage Subset & Archive",
    "Hold / Blocked",
    "Decommission (No Value)",
)

ALLOWED_CATEGORIES: tuple[str, ...] = (
    "Live Meeting", "Knowledge Graph", "Ingestion", "Query", "Storage", "Governance",
    "Evaluation", "UI / Design", "Enhancement", "Security", "Testing", "Documentation", "Housekeeping",
)

class QueueVerificationError(ValueError):
    """Canonical fail-closed exception for PR Queue Schema 5.0.0 verification."""

def verify_queue_entry(entry: Mapping[str, Any], *, index: int = 0) -> list[str]:
    """Validate a single Schema 5.0.0 PR queue verdict entry."""
    errors: list[str] = []
    br = str(entry.get("branch") or "").strip()
    if not br:
        errors.append(f"entry[{index}]: missing non-empty 'branch'.")
    cat = str(entry.get("category") or "").strip()
    if cat not in ALLOWED_CATEGORIES:
        errors.append(f"entry[{index}] ({br}): invalid category '{cat}'.")
    disp = str(entry.get("recommended_disposition") or entry.get("disposition") or "").strip()
    if disp not in CANONICAL_DISPOSITIONS:
        errors.append(f"entry[{index}] ({br}): invalid disposition '{disp}'.")
    if disp == "Hold / Blocked" and not str(entry.get("immediate_blocker") or "").strip():
        errors.append(f"entry[{index}] ({br}): 'Hold / Blocked' requires non-empty 'immediate_blocker'.")
    if not str(entry.get("next_action") or "").strip():
        errors.append(f"entry[{index}] ({br}): missing non-empty 'next_action'.")
    prio = entry.get("priority")
    if not isinstance(prio, int) or isinstance(prio, bool) or prio < 1:
        errors.append(f"entry[{index}] ({br}): 'priority' must be a positive integer.")
    return errors

def verify_queue_snapshot_schema_v5(
    snapshot: Mapping[str, Any],
    *,
    raise_on_error: bool = False,
) -> tuple[bool, list[str]]:
    """Verify full PR Queue Snapshot contract under Schema 5.0.0."""
    errors: list[str] = []
    if str(snapshot.get("schema_version") or "").strip() != SCHEMA_VERSION:
        errors.append(f"Expected schema_version '{SCHEMA_VERSION}', got '{snapshot.get('schema_version')}'.")
    entries = snapshot.get("entries")
    if not isinstance(entries, list):
        errors.append("Snapshot 'entries' must be a list.")
        entries = []
    seen_branches: set[str] = set()
    priorities: list[int] = []
    for idx, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            errors.append(f"entry[{idx}]: must be an object.")
            continue
        errors.extend(verify_queue_entry(entry, index=idx))
        br = str(entry.get("branch") or "").strip()
        if br in seen_branches:
            errors.append(f"Duplicate branch '{br}' in queue snapshot.")
        seen_branches.add(br)
        prio = entry.get("priority")
        if isinstance(prio, int) and not isinstance(prio, bool):
            priorities.append(prio)
    if priorities and priorities != list(range(1, len(priorities) + 1)):
        errors.append(f"Priorities must be contiguous 1..{len(priorities)}, got {priorities}.")
    if errors and raise_on_error:
        raise QueueVerificationError("; ".join(errors))
    return len(errors) == 0, errors

def verify_checker_lock_binding(
    records: Sequence[Mapping[str, Any]],
    *,
    repo_id: str,
    branch: str,
    tree_sha: str,
) -> tuple[bool, str]:
    """Verify latest matching `(repo_id, branch, tree_sha)` HITL approval ordered by `recorded_at DESC`."""
    matching = [
        r for r in records
        if str(r.get("repo_id") or "") == repo_id
        and str(r.get("branch") or "") == branch
        and str(r.get("tree_sha") or "") == tree_sha
    ]
    if not matching:
        return False, f"No HITL decision found for ({repo_id}, {branch}, {tree_sha[:12]})."
    matching.sort(key=lambda r: str(r.get("recorded_at") or ""), reverse=True)
    latest = matching[0]
    outcome = str(latest.get("outcome") or "").strip().upper()
    action = str(latest.get("operator_action") or "").strip().upper()
    if outcome in ("APPROVED", "ACCEPTED", "PASS") or action in ("APPROVE", "APPROVED", "MERGE"):
        return True, f"Verified latest approval {latest.get('decision_id')} at {latest.get('recorded_at')}."
    return False, f"Latest decision {latest.get('decision_id')} at {latest.get('recorded_at')} is not approved ({outcome or action})."
