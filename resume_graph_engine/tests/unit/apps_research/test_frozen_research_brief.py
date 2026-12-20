"""B4: one frozen research brief per job, reused on every run of that job (no model call).

Pins the key (job, operator briefing, target company, research code version), the tamper-evident store, the
model-free freeze from a saved producer run, the producer's reuse path (sealed unchanged, no repair),
and the handoff and apps_rg validators accepting a reused generation receipt only through a reuse
record that binds the brief and the run.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import apps_research.integrations.apps_rg_handoff as handoff
from apps_research.config.model_pins import company_brief_generation_pin
from apps_research.engines.company_brief import frozen_brief as fb
from apps_research.engines.company_brief.targeting_brief import _CompanyBriefTargetingBriefMixin
from apps_rg.prerequisites.briefing_validator import validate_apps_research_handoff
from tests.unit.apps_research.test_apps_rg_handoff_canonical_exit import (
    _VALID_BRIEF,
    _provider_evidence,
    _record,
)

_JD = "Lead partner solution architecture for Claude.\nOwn the agent platform roadmap."
_OPERATOR = "# Company briefing\nThe company builds agent platforms."
_COMPANY = "Anthropic"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "frozen_store"
    monkeypatch.setenv(fb.FROZEN_BRIEF_DIR_ENV, str(path))
    monkeypatch.delenv(fb.REFRESH_FROZEN_BRIEF_ENV, raising=False)
    return path


def _generation_receipt(trace_id: str) -> dict:
    return _provider_evidence(company_brief_generation_pin(), trace_id=trace_id, suffix="a")


def _entry(text: str = _VALID_BRIEF.strip(), *, trace_id: str = "trace-source-run") -> dict:
    material = fb.frozen_brief_key_material(jd_text=_JD, operator_briefing_text=_OPERATOR, target_company=_COMPANY)
    return fb.build_frozen_brief_entry(
        material=material,
        brief_text=text,
        generation_provider_receipt=_generation_receipt(trace_id),
        generation_model_observed=company_brief_generation_pin().model,
        source={"frozen_from": "test"},
    )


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


def _producer_run(tmp_path: Path, *, x3_code: str = "X3D_ALLOW_FINISH", target_company: str = _COMPANY) -> Path:
    run = tmp_path / "producer_run"
    run.mkdir()
    text = _VALID_BRIEF.strip()
    (run / "briefing.md").write_text(text + "\n", encoding="utf-8")
    (run / "job_description.normalized.txt").write_text(_JD + "\n", encoding="utf-8")
    (run / "apps_research_apps_rg_handoff_v2.json").write_text(
        json.dumps(
            {
                "identity": {
                    "brief_sha256": fb.briefing_file_sha256(text),
                    "trace_root": "trace-source-run",
                    "target_company": target_company,
                },
                "exit_authorization": {"x3_code": x3_code},
            }
        ),
        encoding="utf-8",
    )
    (run / "provider_attempt_evidence.json").write_text(
        json.dumps({"attempts": [_generation_receipt("trace-source-run")]}), encoding="utf-8"
    )
    return run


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


def test_one_job_description_under_two_companies_never_shares_a_frozen_brief(store: Path) -> None:
    entry = _entry()
    fb.write_frozen_brief(entry)
    engine = _Engine()
    same = {"operator_briefing_text": _OPERATOR}
    assert engine._frozen_targeting_brief_for_job(jd_text=_JD, jd_context=same, company_name=_COMPANY) == entry
    assert engine._frozen_targeting_brief_for_job(jd_text=_JD, jd_context=same, company_name="Citi") is None


def test_freeze_refuses_a_run_that_was_not_exit_authorized(store: Path, tmp_path: Path) -> None:
    with pytest.raises(fb.FrozenBriefError, match="not exit-authorized"):
        fb.freeze_brief_from_producer_run(_producer_run(tmp_path, x3_code="X3_BLOCK"), operator_briefing_text=_OPERATOR)


class _Engine(_CompanyBriefTargetingBriefMixin):
    pass


def test_producer_reuses_the_frozen_text_unchanged_and_records_the_reuse(store: Path) -> None:
    entry = _entry()
    fb.write_frozen_brief(entry)
    engine = _Engine()
    found = engine._frozen_targeting_brief_for_job(
        jd_text=_JD, jd_context={"operator_briefing_text": _OPERATOR}, company_name=_COMPANY
    )
    assert found == entry

    def seal(text: str, **_kw):
        return SimpleNamespace(is_sealed=True, company_brief_text=text, violations=())

    sealed = engine._seal_frozen_targeting_brief(entry, company_name="Anthropic", jd_text=_JD, seal=seal)
    assert sealed.company_brief_text == entry["brief_text"]
    assert engine._last_targeting_generation_provider_receipt["trace_id"] == "trace-source-run"
    assert engine._last_targeting_frozen_brief_reuse["entry_sha256"] == entry["entry_sha256"]

    def altering_seal(text: str, **_kw):
        return SimpleNamespace(is_sealed=True, company_brief_text=text + " Changed.", violations=())

    with pytest.raises(RuntimeError, match="no longer seals unchanged"):
        engine._seal_frozen_targeting_brief(entry, company_name="Anthropic", jd_text=_JD, seal=altering_seal)


def test_refresh_flag_skips_the_frozen_brief(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fb.write_frozen_brief(_entry())
    monkeypatch.setenv(fb.REFRESH_FROZEN_BRIEF_ENV, "1")
    engine = _Engine()
    assert (
        engine._frozen_targeting_brief_for_job(
            jd_text=_JD, jd_context={"operator_briefing_text": _OPERATOR}, company_name=_COMPANY
        )
        is None
    )


def _reused_record(run_id: str, *, brief_sha256: str | None = None):
    base = _record(run_id)
    context = copy.deepcopy(base.fec_run_context)
    sidecar = context["company_brief"]["apps_rg_targeting_brief_sidecar"]
    entry = _entry(trace_id="trace-frozen-source")
    sidecar["generation_provider_evidence"] = dict(entry["generation_provider_receipt"])
    reuse = fb.reuse_record(entry, reused_in_trace_root="")
    if brief_sha256 is not None:
        reuse["brief_sha256"] = brief_sha256
    sidecar["frozen_brief_reuse"] = reuse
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
    with pytest.raises(RuntimeError, match="generation provider evidence trace does not match"):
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
    state = research_brief_state_for_run_dir(run)
    assert state["key"] == key and state["frozen"] is True
