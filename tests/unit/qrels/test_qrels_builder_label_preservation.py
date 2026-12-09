"""Builder label-preservation: live ledger is the source of truth and all 38 Wave 0 human grades survive byte-for-byte."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from ops_scripts.build_qrels_benchmark import (
    _count_ledger_labels,
    _load_prior_human_sources,
    _pin_queue_with_ledger_grades,
    assert_single_surface_queue,
    migrate_verified_human_labels,
)
from tools.audit_qrels_coverage import audit_qrels_coverage

REPO_ROOT = Path(__file__).resolve().parents[3]
QRELS_DIR = REPO_ROOT / "data" / "qrels"
WAVE0_SNAPSHOT_SHA256 = "6a950c2a8496fc8bcd01580a74c0dbec9d91ab415311d4cb95662f23e201c0b0"
WAVE0_SNAPSHOT_PATH = (
    Path.home()
    / ".gemini/antigravity/brain/798d7670-5f98-4fb4-8a94-0b056a3ba3f7"
    / "scratch/ledger_snapshot/resume_qrels_human_label_ledger.v1.json"
)

# Byte-exact manifest of all 38 (query_id, record_id, grade, passage_sha256, failure_tags, canonical_failure_tags)
# from Wave 0 snapshot ledger (SHA256: 6a950c2a8496fc8bcd01580a74c0dbec9d91ab415311d4cb95662f23e201c0b0).
WAVE0_38_HUMAN_GRADES: tuple[tuple[str, str, int, str, str, str], ...] = (
    ('q_t3_05', 'metric_outcome_story:45628bf40944827c', 0, 'f1f754e80f5a7b28ee5f24091eaa02ce672dfde25fa7b21d58f6d48f008db212', 'Wrong Employer+Out-of-Scope Query+Keyword Trap', 'WRONG_ENTITY_OR_SCOPE+OUT_OF_SCOPE_QUERY+KEYWORD_TRAP'),
    ('q_t3_05', 'metric_outcome_story:636bad68da2bad61', 0, '9d98e75f721308f95c131e0a8dd47f0209e811b7bd7244282d9a7a0be1801f25', 'Out-of-Scope Query+Wrong Employer', 'OUT_OF_SCOPE_QUERY+WRONG_ENTITY_OR_SCOPE'),
    ('q_t3_05', 'engagement_episode:fdd84f11beea742a', 2, '0449cb0b3ee295f38d0f80589718896d5970affbb16e9bb09c4dfe1c43a2f10d', 'Missing Proof', 'MISSING_PROOF'),
    ('q_t3_05', 'skill_evidence_cluster:ebaf7ed253b503ae', 0, 'c561fcbcc67a9b424b731272d27a8a8aba07176ce7123bdbeb400f44ec4cb903', 'Wrong Employer+Out-of-Scope Query', 'WRONG_ENTITY_OR_SCOPE+OUT_OF_SCOPE_QUERY'),
    ('q_t2_28', 'skill_evidence_cluster:b42bf2da6aed114a', 0, '8c64387c17847b54be99c98b26188e65468066cc40ef96c298047e0f24a336b5', 'Out-of-Scope Query+Wrong Employer', 'OUT_OF_SCOPE_QUERY+WRONG_ENTITY_OR_SCOPE'),
    ('q_t2_28', 'skill_evidence_cluster:3feb9a9a44585398', 0, '7955ad6cc64471d296a5d12fafbefa125b5f034b989bd958b6ed905bc2d046fc', 'Wrong Employer+Out-of-Scope Query', 'WRONG_ENTITY_OR_SCOPE+OUT_OF_SCOPE_QUERY'),
    ('q_t2_28', 'career_epoch_summary:bf1f13a7464bd48b', 0, '68a8b36b765ffc6955c5cdad89cb58eab6b38687f1cacb05e371d9c19ff825d1', 'Out-of-Scope Query', 'OUT_OF_SCOPE_QUERY'),
    ('q_t2_28', 'engagement_episode:6136445d1f6cc4bb', 2, 'b052c014ef4eda9507eddc7bfe41b27eaea106269ebd4b3563ae7458db380a2b', 'Missing Proof+Missing Scope', 'MISSING_PROOF+MISSING_SCOPE'),
    ('q_t2_07', 'skill_evidence_cluster:9d5615b93108eb1a', 1, '16c42edf98deb2784dc1259bd225bb2f917286c145e9d0f621c49d12a2fb99d0', 'Other Role/Era+Adjacent Work', 'ERA_OR_ROLE_TRANSFER+ADJACENT_SUBTOPIC'),
    ('q_t2_07', 'metric_outcome_story:cf150812d587b15a', 0, 'bce31351e9e3124ffbed62a0de6e8b9fcf91f356f9a18635776dfa0b4609270e', 'Wrong Employer+Out-of-Scope Query', 'WRONG_ENTITY_OR_SCOPE+OUT_OF_SCOPE_QUERY'),
    ('q_t2_07', 'skill_evidence_cluster:b4b243c9e478baa2', 0, 'f50ed9440148748ec324b44abd9f2052e6c9a2639c3b36fd17810a17c55dda4b', 'Out-of-Scope Query+Wrong Employer', 'OUT_OF_SCOPE_QUERY+WRONG_ENTITY_OR_SCOPE'),
    ('q_t2_07', 'engagement_episode:66b22d32aa0665d1', 2, '726111631eeb98637a6388ae6ab3bbf1d184764d9e296b8ec21b749de7edffb5', 'Missing Proof', 'MISSING_PROOF'),
    ('q_t3_10', 'skill_evidence_cluster:087262e46a613107', 0, '8dbd7788ddc2bc50e3a2a88c545f5ef2c537242a78ec16c96dd74ec19936d51f', 'Wrong Employer+Out-of-Scope Query', 'WRONG_ENTITY_OR_SCOPE+OUT_OF_SCOPE_QUERY'),
    ('q_t3_10', 'engagement_episode:ba63c12a08a64d64', 0, '8fe14e1d7a643cdbfec6a31518bbf4860c825181d263ece45959619ef229e4ea', 'Wrong Employer+Out-of-Scope Query', 'WRONG_ENTITY_OR_SCOPE+OUT_OF_SCOPE_QUERY'),
    ('q_t3_10', 'engagement_episode:91d3923348221396', 2, 'c64d733301f742c5df32ead84114fbf2eee86a22b7ecff49cbd66b426e690a57', 'Role/Era Blur+Missing Proof', 'IMPRECISE_BOUNDARY+MISSING_PROOF'),
    ('q_t3_10', 'skill_evidence_cluster:06a4613973fdd0da', 0, 'ee178c11e0a3f5093298b784f90deaee1b9a49746ba1fa800da629f7fdbc9b11', 'Out-of-Scope Query', 'OUT_OF_SCOPE_QUERY'),
    ('q_t1_01a', 'metric_outcome_story:f46b3fb93e92049b', 0, 'bb8d05e93eda223ba89a48e915d4f6d7ab974adb40f9266c50e34e0b11de8141', '', ''),
    ('q_t1_01a', 'engagement_episode:3e9f1221f677d62a', 3, '5a62487783d0a6e9c7fb41876a3234efbc9166394fdeec76ad87c7a7bf8dd6a6', '', ''),
    ('q_t2_02', 'metric_outcome_story:03042d306f49c268', 1, '2632987b3030b894f43d03c5d381bc8d5c9e464ec6e1e27765c1a1ac2c4acbe5', '', ''),
    ('q_t2_02', 'metric_outcome_story:968be53ff74372ad', 1, '7c19b7b140698d3d5094629c63d5d0fd5df253434bd3bf84fd44c2e778b130b0', '', ''),
    ('q_t2_02', 'engagement_episode:1dc6cf482b7719df', 3, '31f492cf21d6a1641571f7c54f2dde487ca405bfd25040f2c395ba12c3721b9e', '', ''),
    ('q_neg_02', 'metric_outcome_story:522919a71e2f783b', 0, '1bc62028fa5ec3e799bad7d015c05973299a0221f10332b5244b9ce7389b465a', 'Out-of-Scope Query', 'OUT_OF_SCOPE_QUERY'),
    ('q_t3_06', 'skill_evidence_cluster:e108ee4198cb565e', 2, '44786f2aaddb258a8d729360716f1b2835b72afbd4ea93cbeab65989dae1e027', 'Missing Scope', 'MISSING_SCOPE'),
    ('q_t3_06', 'skill_evidence_cluster:308835b126f47ba8', 2, '0bfd747975589343edc8dbbeb64708c9cedd9e775110e8016b0ffd07d48d8c41', 'Missing Scope', 'MISSING_SCOPE'),
    ('q_t3_06', 'engagement_episode:7583e11adfcf7654', 3, 'bbb62f32bda87198a997867ede1016e234d4c831bcc47b84057e0e4df98a31a6', '', ''),
    ('q_t3_06', 'skill_evidence_cluster:98b7ab323b6b0a8e', 1, 'afa680cdb40777c6459650178f098187ed39acc71f74b5586941c1386a41bcc3', 'Generic Stub', 'STRUCTURAL_STUB'),
    ('q_t1_02a', 'skill_evidence_cluster:809527813e5c13bc', 1, 'c4053aee7386f084c925657a34a3c8f6fe248e96f1ae713698776c77bdd02907', '', ''),
    ('q_t1_02a', 'metric_outcome_story:24109e79009245f8', 1, 'db28ba20cf5a34743384388dd0edfc585cdaa4694aa2d58ad98f17c269207081', '', ''),
    ('q_t1_02a', 'engagement_episode:b76ea5b09297acc4', 3, '47e780144599ed7358fbb5b1b432050c39b485bd7f43a347dabc2146b40d7fda', '', ''),
    ('q_t3_01', 'skill_evidence_cluster:8306778e88327759', 1, '7b7481f2e7bf5c693fff26504c478eca99fd3e2ce922315588efe1469f290a4f', 'Generic Stub', 'STRUCTURAL_STUB'),
    ('q_t3_01', 'engagement_episode:345aef7d33756e6a', 3, '86300b0ba0442d86f6269b175237f8da764958d84dcb09562162432aac07ff28', '', ''),
    ('q_t1_04a', 'engagement_episode:176d51dc77e00fda', 3, 'b35689b11fcbd88a11ce3b9634eadfba3ff75870a9897fca1970cceb9a972fa4', '', ''),
    ('q_t2_06', 'engagement_episode:caa3cce2e8293b56', 3, 'fd5e4e83754251cfd76a5c0a3fba4617a3dacb2128d3295012eb3bd775ca371f', '', ''),
    ('q_t2_06', 'metric_outcome_story:deb68bac6ccba71c', 1, 'fb27e68e60e2d669184ad3bd0506bd0651e2f4f7b1a4df966fb809c74245e3a5', '', ''),
    ('q_t2_01', 'metric_outcome_story:a1e26f9ed531dedf', 1, 'd34e8f0ba695d928c0c2ce7a52f45eeadc8840b968a68376f07b046063a13c52', 'Generic Stub', 'STRUCTURAL_STUB'),
    ('q_t2_01', 'metric_outcome_story:29db57595e8a2692', 2, 'e3158ad762017218be420970d8e988ff3784e18ed865dcf3e3781ba7f1aadfda', 'Missing Proof+Missing Scope', 'MISSING_PROOF+MISSING_SCOPE'),
    ('q_t2_01', 'metric_outcome_story:f046e8a14df157d0', 1, 'dd677d52b1be624ecb00466e5c5296ef1c073acbf1139ebef267889d901c891f', 'Generic Stub', 'STRUCTURAL_STUB'),
    ('q_t2_11', 'engagement_episode:83fb8872b56b61c1', 2, 'eadc1a63cd5436d4dc663fba8858d053120555bbd07e1651122180c367ffd8ea', 'Missing Proof', 'MISSING_PROOF'),
)


# sha256 of canonical JSON (sorted, compact) of WAVE0_38_HUMAN_GRADES. Recomputed on 12/09/2026 from the live
# primary-checkout Studio ledgers (both files byte-identical, SHA256 == WAVE0_SNAPSHOT_SHA256): pins the manifest
# above to the exact 38 human labels the operator graded, so the manifest itself cannot drift silently.
WAVE0_38_MANIFEST_SHA256 = "8a2cd3e2f1a933977b93d0e8f6c1aea75513c8430e1d6d0881137b4c919c95a7"
HUMAN_LABEL_LEDGERS = ("qrels_human_label_ledger.v1.json", "resume_qrels_human_label_ledger.v1.json")


def _manifest_sha256(rows: object) -> str:
    return hashlib.sha256(json.dumps(sorted(rows), separators=(",", ":")).encode("utf-8")).hexdigest()


# The studio renamed four resume tag labels (same canonical ids). Ledger display tags are mapped back
# to the names recorded in the Wave 0 snapshot so the pinned manifest and its digest stay unchanged.
_PINNED_DISPLAY_ALIASES = {
    "Different Work": "Wrong Employer",
    "Not in Career Record": "Out-of-Scope Query",
    "Unclear Ownership": "Role/Era Blur",
    "Older or Indirect": "Other Role/Era",
}


def _as_pinned_display(tags: str) -> str:
    return "+".join(_PINNED_DISPLAY_ALIASES.get(t, t) for t in str(tags).split("+")) if tags else ""


def _ledger_label_rows(ledger: dict[str, object]) -> list[tuple[str, str, int, str, str, str]]:
    """Every (query_id, record_id, grade, passage_sha256, failure_tags, canonical_failure_tags) across all entries."""
    rows: list[tuple[str, str, int, str, str, str]] = []
    for entry in ledger.get("human_graded_queries") or []:
        if not isinstance(entry, dict):
            continue
        ptexts = entry.get("passage_texts") or {}
        ftags = entry.get("failure_tags") or {}
        ctags = entry.get("canonical_failure_tags") or {}
        for rid, grade in (entry.get("record_grades") or {}).items():
            rows.append(
                (
                    str(entry["query_id"]),
                    str(rid),
                    int(grade),
                    hashlib.sha256(str(ptexts.get(rid, "")).encode("utf-8")).hexdigest(),
                    _as_pinned_display(str(ftags.get(rid, ""))),
                    str(ctags.get(rid, "")),
                )
            )
    return rows


def _human_label_loss(ledger: dict[str, object]) -> tuple[list[tuple[str, ...]], list[tuple[str, str]]]:
    """Return (pinned labels missing from ledger, (query_id, record_id) pairs carrying conflicting grades)."""
    rows = _ledger_label_rows(ledger)
    missing = sorted(set(WAVE0_38_HUMAN_GRADES) - set(rows))
    grades_by_pair: dict[tuple[str, str], set[int]] = {}
    for qid, rid, grade, *_ in rows:
        grades_by_pair.setdefault((qid, rid), set()).add(grade)
    conflicts = sorted(pair for pair, grades in grades_by_pair.items() if len(grades) > 1)
    return missing, conflicts


def test_wave0_manifest_digest_pins_live_studio_labels() -> None:
    assert len({(qid, rid) for qid, rid, *_ in WAVE0_38_HUMAN_GRADES}) == 38
    assert _manifest_sha256(WAVE0_38_HUMAN_GRADES) == WAVE0_38_MANIFEST_SHA256


@pytest.mark.parametrize("ledger_name", HUMAN_LABEL_LEDGERS)
def test_zero_human_label_loss_vs_pinned_live_snapshot(ledger_name: str) -> None:
    ledger = json.loads((QRELS_DIR / ledger_name).read_text(encoding="utf-8"))
    missing, conflicts = _human_label_loss(ledger)
    assert missing == [], f"{ledger_name} lost {len(missing)} pinned human labels: {missing}"
    assert conflicts == [], f"{ledger_name} has conflicting grades for {conflicts}"
    _assert_wave0_38_grades_intact(ledger)

    # Negative controls: a dropped label and a flipped grade must both be detected.
    dropped = json.loads(json.dumps(ledger))
    qid, rid, grade, *_ = WAVE0_38_HUMAN_GRADES[0]
    victim = next(e for e in dropped["human_graded_queries"] if e["query_id"] == qid and rid in e["record_grades"])
    del victim["record_grades"][rid]
    assert (qid, rid) in {(m[0], m[1]) for m in _human_label_loss(dropped)[0]}

    flipped = json.loads(json.dumps(ledger))
    target = next(e for e in flipped["human_graded_queries"] if e["query_id"] == qid and rid in e["record_grades"])
    flipped["human_graded_queries"].append({**target, "record_grades": {rid: (grade + 1) % 4}})
    assert (qid, rid) in _human_label_loss(flipped)[1]


def _write(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


def test_load_prior_sources_prefers_live_resume_ledger(tmp_path: Path) -> None:
    d = tmp_path / "data/qrels"
    live = {"human_graded_queries": [{"query_id": "q1", "record_grades": {"r1": 2, "r2": 1}}]}
    legacy = {"human_graded_queries": [{"query_id": "q1", "record_grades": {"r1": 2}}]}
    _write(d / "resume_qrels_human_label_ledger.v1.json", live)
    _write(d / "qrels_human_label_ledger.v1.json", legacy)
    _write(d / "resume_hitl_qrels_queue.v1.json", [{"query_id": "q1", "candidates": []}])
    ledger, queue = _load_prior_human_sources(tmp_path)
    assert _count_ledger_labels(ledger) == 2
    assert queue and queue[0]["query_id"] == "q1"


def test_pin_queue_stamps_grades_and_quarantine() -> None:
    queue = [{"query_id": "q1", "candidates": [
        {"slot": "A", "record_id": "r1"}, {"slot": "B", "record_id": "r2"}, {"slot": "C", "record_id": "r3"}]}]
    ledger = {"human_graded_queries": [{
        "query_id": "q1", "record_grades": {"r1": 3}, "quarantined_records": {"r2": "x"},
        "failure_tags": {"r1": "Missing Proof+Role/Era Blur"}}]}
    pinned = _pin_queue_with_ledger_grades(queue, ledger)
    c = {x["record_id"]: x for x in pinned[0]["candidates"]}
    assert c["r1"]["relevance_label"] == 3
    assert c["r1"]["failure_tags"] == ["Missing Proof", "Role/Era Blur"]
    assert c["r2"]["relevance_label"] == "Q"
    assert "relevance_label" not in c["r3"]
    assert "relevance_label" not in queue[0]["candidates"][0]  # input not mutated


def _assert_wave0_38_grades_intact(ledger: dict[str, object]) -> None:
    entries = ledger.get("human_graded_queries")
    assert isinstance(entries, list) and entries
    by_qid = {str(e["query_id"]): e for e in entries if isinstance(e, dict) and e.get("query_id")}
    assert len(WAVE0_38_HUMAN_GRADES) == 38

    for qid, rid, exp_grade, exp_psha, exp_ftag, exp_ctag in WAVE0_38_HUMAN_GRADES:
        assert qid in by_qid, f"Missing query_id {qid} in human_graded_queries"
        entry = by_qid[qid]
        grades = entry.get("record_grades") or {}
        ptexts = entry.get("passage_texts") or {}
        ftags = entry.get("failure_tags") or {}
        ctags = entry.get("canonical_failure_tags") or {}
        assert rid in grades, f"Missing record_id {rid} under {qid}"
        assert int(grades[rid]) == exp_grade
        assert rid in ptexts, f"Missing passage_texts[{rid}] under {qid}"
        obs_psha = hashlib.sha256(str(ptexts[rid]).encode("utf-8")).hexdigest()
        assert obs_psha == exp_psha, f"Byte mismatch on passage_texts[({qid}, {rid})]"
        assert _as_pinned_display(str(ftags.get(rid, ""))) == exp_ftag
        assert str(ctags.get(rid, "")) == exp_ctag


def test_wave0_38_human_grades_preserved_byte_for_byte_in_resume_ledger() -> None:
    ledger_path = QRELS_DIR / "resume_qrels_human_label_ledger.v1.json"
    queue_path = QRELS_DIR / "resume_hitl_qrels_queue.v1.json"
    live_ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    live_queue = json.loads(queue_path.read_text(encoding="utf-8"))

    _assert_wave0_38_grades_intact(live_ledger)
    assert int(live_ledger["total_human_passage_labels"]) >= 38

    stats = live_ledger.get("migration_stats")
    if isinstance(stats, dict) and "reused_on_page" in stats and "retained_off_page" in stats:
        off_surf = int(stats.get("retained_off_surface", 0))
        assert int(stats["reused_on_page"]) + int(stats["retained_off_page"]) + off_surf == int(
            stats["migrated_passages"]
        )
        assert off_surf == 31
        if int(live_ledger["total_human_passage_labels"]) == 38:
            assert int(stats["reused_on_page"]) + int(stats["retained_off_page"]) + off_surf == 38

    if WAVE0_SNAPSHOT_PATH.is_file():
        snap_bytes = WAVE0_SNAPSHOT_PATH.read_bytes()
        assert hashlib.sha256(snap_bytes).hexdigest() == WAVE0_SNAPSHOT_SHA256
        snap_ledger = json.loads(snap_bytes.decode("utf-8"))
        by_qid_live = {e["query_id"]: e for e in live_ledger["human_graded_queries"]}
        for snap_entry in snap_ledger["human_graded_queries"]:
            qid = snap_entry["query_id"]
            live_entry = by_qid_live[qid]
            for rid, exp_g in (snap_entry.get("record_grades") or {}).items():
                assert live_entry["record_grades"][rid] == exp_g
                assert live_entry["passage_texts"][rid] == snap_entry["passage_texts"][rid]
                assert _as_pinned_display((live_entry.get("failure_tags") or {}).get(rid) or "") == (
                    (snap_entry.get("failure_tags") or {}).get(rid) or ""
                )
                assert (live_entry.get("canonical_failure_tags") or {}).get(rid) == (
                    snap_entry.get("canonical_failure_tags") or {}
                ).get(rid)

        # Deterministic re-migration witness against fresh ungraded copy of the rebuilt 50-query queue:
        stripped_queue = [
            {
                **q,
                "status": "PENDING_BLIND_GRADING",
                "candidates": [
                    {k: v for k, v in c.items() if k not in ("relevance_label", "failure_tags", "canonical_failure_tags", "label_status")}
                    | {"relevance_label": None}
                    for c in q["candidates"]
                ],
            }
            for q in live_queue
        ]
        _, remig_ledger, remig_stats = migrate_verified_human_labels(
            stripped_queue,
            prior_ledger=snap_ledger,
            project_id="agents-resume",
            corpus_digest=str(live_ledger.get("corpus_digest") or ""),
        )
        assert (
            remig_stats["reused_on_page"]
            + remig_stats["retained_off_page"]
            + remig_stats.get("retained_off_surface", 0)
            == 38
        )
        assert remig_stats["retained_off_surface"] == 31
        assert remig_stats["migrated_passages"] == 38
        _assert_wave0_38_grades_intact(remig_ledger)


def test_resume_queue_surface_isolation_guard_positive_and_negative_witness(tmp_path: Path) -> None:
    import pytest

    resume_queue_path = QRELS_DIR / "resume_hitl_qrels_queue.v1.json"
    resume_pool_path = QRELS_DIR / "resume_qrels_authentic_candidate_pool.v1.json"
    resume_part_path = QRELS_DIR / "resume_qrels_partitions.v1.json"
    resume_qs_path = QRELS_DIR / "resume_qrels_query_set.v1.json"
    resume_sealed_path = QRELS_DIR / "resume_sealed_holdout_qrels.v1.json"
    resume_lock_path = QRELS_DIR / "resume_sealed_holdout_lock.v1.json"

    for fp in (
        resume_queue_path,
        resume_pool_path,
        resume_part_path,
        resume_qs_path,
        resume_sealed_path,
        resume_lock_path,
    ):
        assert fp.is_file(), f"Missing dedicated Resume QRELS artifact: {fp}"

    live_queue = json.loads(resume_queue_path.read_text(encoding="utf-8"))
    assert len(live_queue) == 50
    assert sum(1 for q in live_queue if q["answerable"]) == 45
    assert sum(1 for q in live_queue if not q["answerable"]) == 5

    # Positive witness: 50/50 questions strictly `resume_graph_engine`
    surf_report = assert_single_surface_queue(live_queue, expected_surface="resume_graph_engine")
    assert surf_report["is_isolated"] is True
    assert surf_report["surface_counts"] == {"resume_graph_engine": 50}

    resume_pool = json.loads(resume_pool_path.read_text(encoding="utf-8"))
    resume_qs = json.loads(resume_qs_path.read_text(encoding="utf-8"))
    resume_sealed = json.loads(resume_sealed_path.read_text(encoding="utf-8"))
    assert_single_surface_queue(resume_pool["queries"], expected_surface="resume_graph_engine")
    assert_single_surface_queue(resume_qs["queries"], expected_surface="resume_graph_engine")
    assert_single_surface_queue(resume_sealed["queries"], expected_surface="resume_graph_engine")
    assert resume_sealed["answerable_count"] >= 95
    assert resume_sealed["unanswerable_count"] >= 10

    # Negative witness 1: direct guard rejects injected `outreach_engine` item fail-closed
    contaminated_queue = json.loads(json.dumps(live_queue))
    contaminated_queue[7]["surface"] = "outreach_engine"
    contaminated_queue[7]["query_id"] = "q_injected_outreach"
    with pytest.raises(ValueError, match="QRELS_SURFACE_CONTAMINATION"):
        assert_single_surface_queue(contaminated_queue, expected_surface="resume_graph_engine")

    # Negative witness 2: `audit_qrels_coverage` fails closed on contaminated `resume_hitl_qrels_queue.v1.json`
    bad_queue_file = tmp_path / "resume_hitl_qrels_queue.v1.json"
    bad_queue_file.write_text(json.dumps(contaminated_queue), encoding="utf-8")
    cov_bad = audit_qrels_coverage(
        QRELS_DIR / "qrels_partitions.v1.json",
        QRELS_DIR / "qrels_independent_ground_truth.v1.json",
        QRELS_DIR / "qrels_authentic_candidate_pool.v1.json",
        queue_path=bad_queue_file,
    )
    assert cov_bad["gate_status"] == "FAIL"
    assert any("surface_isolation_violation" in f for f in cov_bad["failures"])
