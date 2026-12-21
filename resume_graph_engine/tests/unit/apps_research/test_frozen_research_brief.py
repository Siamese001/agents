"""B4: one frozen research brief per job, reused on every run of that job (no model call).

Pins the key (job, operator briefing, target company, research code version), the tamper-evident store, the
model-free freeze from a saved producer run (with both judge verdicts), the reuse path (sealed
unchanged; retrieval and both judges skipped, see ``test_frozen_brief_skips_rejudge``), and the handoff
and apps_rg validators accepting a reused generation receipt only through a reuse record that binds
the brief and the run.
"""

from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import apps_research.integrations.apps_rg_handoff as handoff
from apps_research.engines.company_brief import frozen_brief as fb
from apps_research.engines.company_brief.frozen_reuse import frozen_brief_reuse_for_request
from apps_rg.prerequisites.briefing_validator import validate_apps_research_handoff
from tests.unit.apps_research.test_apps_rg_handoff_canonical_exit import (
    _VALID_BRIEF,
    _record,
)
from tests.unit.apps_research.test_frozen_brief_skips_rejudge import judged_producer_run

_JD = "Lead partner solution architecture for Claude.\nOwn the agent platform roadmap."
_OPERATOR = "# Company briefing\nThe company builds agent platforms."
_COMPANY = "Anthropic"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "frozen_store"
    monkeypatch.setenv(fb.FROZEN_BRIEF_DIR_ENV, str(path))
    monkeypatch.delenv(fb.REFRESH_FROZEN_BRIEF_ENV, raising=False)
    return path


def _entry(*, trace_id: str = "trace-source-run") -> dict:
    """A judged v2 entry for the job, frozen (model-free) from a saved producer run of ``trace_id``."""
    with tempfile.TemporaryDirectory() as scratch:
        run = _producer_run(Path(scratch), trace_id=trace_id)
        receipt = fb.freeze_brief_from_producer_run(
            run, operator_briefing_text=_OPERATOR, store_dir=Path(scratch) / "store"
        )
        return json.loads(Path(receipt["entry_path"]).read_text(encoding="utf-8"))


def _key(**overrides) -> str:
    kwargs = {"jd_text": _JD, "operator_briefing_text": _OPERATOR, "target_company": _COMPANY, **overrides}
    return fb.frozen_brief_key(fb.frozen_brief_key_material(**kwargs))


def test_key_is_the_job_not_the_run_layout() -> None:
    base = _key()
    respaced = _key(
        jd_text="  Lead partner  solution architecture for Claude.\r\n\nOwn the agent platform roadmap. ",
        operator_briefing_text=_OPERATOR + "\n",
        target_company="  anthropic, Inc. ",
    )
    other_job = _key(jd_text=_JD + " Travel 20%.")
    other_operator = _key(operator_briefing_text="other")
    other_code = _key(code_version="0" * 64)
    other_company = _key(target_company="Citi")
    assert base == respaced
    assert len({base, other_job, other_operator, other_code, other_company}) == 5


def test_key_needs_the_target_company() -> None:
    with pytest.raises(fb.FrozenBriefError, match="target company"):
        _key(target_company="  ")


def test_entry_round_trips_and_is_tamper_evident(store: Path) -> None:
    entry = _entry()
    path = fb.write_frozen_brief(entry)
    assert path.parent == store
    assert fb.load_frozen_brief(entry["key"]) == entry
    tampered = json.loads(path.read_text(encoding="utf-8"))
    tampered["brief_text"] = tampered["brief_text"] + " Edited."
    path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(fb.FrozenBriefError, match="digest mismatch"):
        fb.load_frozen_brief(entry["key"])


def test_existing_entry_is_kept_unless_replaced(store: Path) -> None:
    first = _entry()
    fb.write_frozen_brief(first)
    second = _entry(trace_id="trace-another-run")
    fb.write_frozen_brief(second)
    assert fb.load_frozen_brief(first["key"])["source_trace_root"] == "trace-source-run"
    fb.write_frozen_brief(second, replace=True)
    assert fb.load_frozen_brief(first["key"])["source_trace_root"] == "trace-another-run"


def test_shared_store_is_off_under_pytest_without_an_explicit_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(fb.FROZEN_BRIEF_DIR_ENV, raising=False)
    assert fb.load_frozen_brief("a" * 64) is None
    with pytest.raises(fb.FrozenBriefStoreDisabled):
        fb.write_frozen_brief(_entry())


def _producer_run(
    tmp_path: Path,
    *,
    x3_code: str = "X3D_ALLOW_FINISH",
    target_company: str = _COMPANY,
    trace_id: str = "trace-source-run",
) -> Path:
    """A saved producer bundle whose run generated and judged its brief on ``trace_id``."""
    run = judged_producer_run(tmp_path, target_company=target_company)
    if trace_id != "trace-source-run" or x3_code != "X3D_ALLOW_FINISH":
        _rebind_producer_run(run, trace_id=trace_id, x3_code=x3_code)
    return run


def _rebind_producer_run(run: Path, *, trace_id: str, x3_code: str) -> None:
    from tests.unit.apps_research.test_apps_rg_handoff_canonical_exit import _sidecar
    from tests.unit.apps_research.test_frozen_brief_skips_rejudge import _manifest_row

    company_brief = json.loads((run / "company_brief.json").read_text(encoding="utf-8"))
    sidecar = _sidecar(_VALID_BRIEF.strip(), trace_id=trace_id)
    company_brief["fec_run_context"]["company_brief"]["apps_rg_targeting_brief_sidecar"] = sidecar
    (run / "company_brief.json").write_text(json.dumps(company_brief), encoding="utf-8")
    evidence = {"attempts": [sidecar["generation_provider_evidence"], sidecar["x2_judge_receipt"]["provider_evidence"]]}
    (run / "provider_attempt_evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    handoff_doc = json.loads((run / "apps_research_apps_rg_handoff_v2.json").read_text(encoding="utf-8"))
    handoff_doc["identity"]["trace_root"] = trace_id
    handoff_doc["exit_authorization"]["x3_code"] = x3_code
    handoff_doc["artifact_manifest"]["artifacts"] = [
        _manifest_row(run / "company_brief.json"),
        _manifest_row(run / "provider_attempt_evidence.json"),
    ]
    (run / "apps_research_apps_rg_handoff_v2.json").write_text(json.dumps(handoff_doc), encoding="utf-8")


def test_freeze_from_a_saved_producer_run_needs_no_model(store: Path, tmp_path: Path) -> None:
    receipt = fb.freeze_brief_from_producer_run(_producer_run(tmp_path), operator_briefing_text=_OPERATOR)
    assert receipt["written"] is True
    entry = fb.load_frozen_brief(receipt["key"])
    assert entry["brief_text"] == _VALID_BRIEF.strip()
    assert entry["source_trace_root"] == "trace-source-run"
    # The key is the one the producer computes for the same job.
    assert receipt["key"] == _entry()["key"]


def test_freeze_refuses_a_brief_that_does_not_name_the_target_company(store: Path, tmp_path: Path) -> None:
    # W5 re-attack NEW-1: a brief written for one company is never frozen (or sealed) for another.
    with pytest.raises(fb.FrozenBriefError, match="target_company_not_named"):
        fb.freeze_brief_from_producer_run(_producer_run(tmp_path, target_company="Citi"), operator_briefing_text=_OPERATOR)


def _jd_context(company: str = _COMPANY) -> dict:
    return {
        "company_name": company,
        "output_format": "apps_rg_targeting_brief_v1",
        "content": _JD,
        "operator_briefing_text": _OPERATOR,
    }


def test_one_job_description_under_two_companies_never_shares_a_frozen_brief(store: Path) -> None:
    entry = _entry()
    fb.write_frozen_brief(entry)
    reused = frozen_brief_reuse_for_request(topic=_COMPANY, jd_context=_jd_context())
    assert reused is not None and reused.entry == entry
    assert frozen_brief_reuse_for_request(topic="Citi", jd_context=_jd_context("Citi")) is None


def test_freeze_refuses_a_run_that_was_not_exit_authorized(store: Path, tmp_path: Path) -> None:
    with pytest.raises(fb.FrozenBriefError, match="not exit-authorized"):
        fb.freeze_brief_from_producer_run(_producer_run(tmp_path, x3_code="X3_BLOCK"), operator_briefing_text=_OPERATOR)


def test_reuse_returns_the_frozen_text_unchanged_and_records_the_reuse(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = _entry()
    fb.write_frozen_brief(entry)
    reused = frozen_brief_reuse_for_request(topic=_COMPANY, jd_context=_jd_context())
    assert reused is not None
    assert reused.brief_text == entry["brief_text"]
    sidecar = reused.company_brief["apps_rg_targeting_brief_sidecar"]
    assert sidecar["generation_provider_evidence"]["trace_id"] == "trace-source-run"
    assert sidecar["frozen_brief_reuse"]["entry_sha256"] == entry["entry_sha256"]
    assert sidecar["frozen_brief_reuse"]["judges_skipped"] is True

    import apps_research.types.apps_rg_targeting_brief_contract as contract

    def altering_seal(text: str, **_kw):
        return SimpleNamespace(is_sealed=True, company_brief_text=text + " Changed.", violations=())

    monkeypatch.setattr(contract, "seal_targeting_brief", altering_seal)
    with pytest.raises(fb.FrozenBriefError, match="no longer seals unchanged"):
        frozen_brief_reuse_for_request(topic=_COMPANY, jd_context=_jd_context())


def test_refresh_flag_skips_the_frozen_brief(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fb.write_frozen_brief(_entry())
    monkeypatch.setenv(fb.REFRESH_FROZEN_BRIEF_ENV, "1")
    assert frozen_brief_reuse_for_request(topic=_COMPANY, jd_context=_jd_context()) is None


def _reused_record(run_id: str, *, brief_sha256: str | None = None):
    """This run's record reusing a frozen brief: the frozen sidecar (generation and judge receipts of
    the freezing run) plus the judges-skipped reuse record citing them."""
    base = _record(run_id)
    context = copy.deepcopy(base.fec_run_context)
    entry = _entry(trace_id="trace-frozen-source")
    reuse = fb.reuse_record(entry, reused_in_trace_root="")
    if brief_sha256 is not None:
        reuse["brief_sha256"] = brief_sha256
    context["company_brief"]["apps_rg_targeting_brief_sidecar"] = {
        **copy.deepcopy(entry["handoff_sidecar"]),
        "frozen_brief_reuse": reuse,
    }
    return SimpleNamespace(**{**base.__dict__, "fec_run_context": context})


def test_handoff_accepts_a_reused_generation_receipt_only_through_its_reuse_record(tmp_path: Path) -> None:
    run_id = "bridge_rg_frozen_reuse_ok"
    bundle = handoff.persist_apps_rg_targeting_brief_artifacts(
        record=_reused_record(run_id),
        target_company="Anthropic",
        target_role="Manager Applied AI Architecture Partnerships",
        jd_text=_JD,
        runs_root=tmp_path / "runs",
    )
    evidence = json.loads((bundle.run_dir / "provider_attempt_evidence.json").read_text(encoding="utf-8"))
    assert evidence["frozen_brief_reuse"]["reused_in_trace_root"] == evidence["trace_root"]
    assert evidence["frozen_brief_reuse"]["source_trace_root"] == "trace-frozen-source"
    # Both judges were skipped: the judge receipt handed off is the freezing run's, on its trace.
    assert {row["trace_id"] for row in evidence["attempts"]} == {"trace-frozen-source"}
    validation = validate_apps_research_handoff(
        brief_ref=str(bundle.briefing_path),
        jd_ref=_JD,
        require_observed=True,
        require_x1_x3_authorization=True,
        require_canonical_exit=True,
    )
    assert validation.valid, validation.reason


def test_handoff_refuses_a_foreign_generation_receipt_without_a_reuse_record(tmp_path: Path) -> None:
    record = _reused_record("bridge_rg_frozen_reuse_missing")
    record.fec_run_context["company_brief"]["apps_rg_targeting_brief_sidecar"].pop("frozen_brief_reuse")
    with pytest.raises(RuntimeError, match="provider evidence trace does not match"):
        handoff.persist_apps_rg_targeting_brief_artifacts(
            record=record,
            target_company="Anthropic",
            target_role="Manager Applied AI Architecture Partnerships",
            jd_text=_JD,
            runs_root=tmp_path / "runs",
        )


def test_handoff_refuses_a_reuse_record_for_another_brief(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="does not bind this brief and run"):
        handoff.persist_apps_rg_targeting_brief_artifacts(
            record=_reused_record("bridge_rg_frozen_reuse_wrong", brief_sha256="sha256:" + "0" * 64),
            target_company="Anthropic",
            target_role="Manager Applied AI Architecture Partnerships",
            jd_text=_JD,
            runs_root=tmp_path / "runs",
        )


def _saved_apps_rg_run(tmp_path: Path, producer: Path) -> Path:
    run = tmp_path / "saved_run"
    (run / "research").mkdir(parents=True)
    (run / "research_bridge_request.json").write_text(
        json.dumps({"operator_briefing_text": _OPERATOR, "company_name": _COMPANY}), encoding="utf-8"
    )
    (run / "research" / "research_artifact_ref.json").write_text(
        json.dumps({"research_artifact_dir": str(producer)}), encoding="utf-8"
    )
    return run


def test_freeze_command_writes_to_an_explicit_store_and_the_state_reader_finds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps_rg.integrations.frozen_research_brief import (
        freeze_research_brief_from_run_dir,
        research_brief_state_for_run_dir,
    )

    monkeypatch.delenv(fb.FROZEN_BRIEF_DIR_ENV, raising=False)
    run = _saved_apps_rg_run(tmp_path, _producer_run(tmp_path))
    explicit = tmp_path / "explicit_store"
    receipt = freeze_research_brief_from_run_dir(run, store_dir=explicit)
    assert receipt["status"] == "FROZEN"
    key = receipt["frozen_brief"]["key"]
    assert receipt["frozen_brief"]["key_material"]["target_company"] == "anthropic"
    assert (explicit / f"{key}.json").is_file()
    monkeypatch.setenv(fb.FROZEN_BRIEF_DIR_ENV, str(explicit))
    assert receipt["frozen_brief"]["frozen_judge_verdicts"]["brief_judge_v3"]["verdict"] == "PASS"
    state = research_brief_state_for_run_dir(run)
    assert state["key"] == key and state["frozen"] is True


def test_a_v1_reuse_record_still_requires_the_judges_of_its_own_run(tmp_path: Path) -> None:
    """A text-only (v1) reuse record never lets a judge receipt from another run through."""
    record = _reused_record("bridge_rg_frozen_reuse_v1")
    sidecar = record.fec_run_context["company_brief"]["apps_rg_targeting_brief_sidecar"]
    reuse = sidecar["frozen_brief_reuse"]
    sidecar["frozen_brief_reuse"] = {
        key: reuse[key]
        for key in ("key", "entry_sha256", "brief_sha256", "source_trace_root", "reused_in_trace_root", "reused")
    } | {"schema_version": fb.JUDGED_REUSE_SCHEMA_V1}
    with pytest.raises(RuntimeError, match="judge provider evidence trace does not match"):
        handoff.persist_apps_rg_targeting_brief_artifacts(
            record=record,
            target_company="Anthropic",
            target_role="Manager Applied AI Architecture Partnerships",
            jd_text=_JD,
            runs_root=tmp_path / "runs",
        )
