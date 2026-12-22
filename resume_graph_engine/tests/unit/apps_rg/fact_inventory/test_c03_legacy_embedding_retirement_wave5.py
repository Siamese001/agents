from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from apps_rg.fact_inventory.c03_legacy_embedding_retirement_wave5 import (
    LegacyEmbeddingRetirementWave5Error,
    frozen_legacy_inventory,
    validate_retirement_contract,
    validate_retirement_marker,
    validate_w5_receipt,
)
from apps_rg.fact_inventory.c03_skill_embedding_builder import (
    SkillEmbeddingBuildError,
    build_assertion_embedding_generation,
)
from apps_rg.runtime.c0.graph_skill_embedding_allocation import (
    GraphSkillEmbeddingAllocationError,
    load_graph_skill_embedding_authority,
    load_legacy_graph_skill_embedding_retirement,
)

ROOT = Path(__file__).resolve().parents[4]
W4_RECEIPT_PATH = ROOT / (
    "artifacts/apps_rg/c03/graph_evidence_cluster_embeddings/"
    "wave4_cluster_registry_receipt.json"
)
CONTRACT_PATH = ROOT / (
    "src/apps_rg/fact_inventory/" "c03_legacy_embedding_retirement_contract.v1.json"
)
MARKER_PATH = ROOT / (
    "artifacts/apps_rg/c03/graph_evidence_cluster_embeddings/"
    "legacy_graph_skill_embedding_retirement.v1.json"
)
W5_RECEIPT_PATH = ROOT / (
    "artifacts/apps_rg/c03/graph_evidence_cluster_embeddings/"
    "wave5_legacy_artifact_retirement_receipt.json"
)
LEGACY_DIR = ROOT / "artifacts/apps_rg/c03/graph_skill_embeddings"


def _load(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def test_w5_contract_marker_and_receipt_are_valid_and_fail_closed() -> None:
    contract = _load(CONTRACT_PATH)
    marker = _load(MARKER_PATH)
    receipt = _load(W5_RECEIPT_PATH)

    validate_retirement_contract(contract)
    validate_retirement_marker(marker)
    validate_w5_receipt(receipt)
    assert marker["status"] == "RETIRED"
    assert marker["retired_lane"] == "one_vector_per_skill_assertion"
    assert marker["retired_artifact_count"] == 13
    assert marker["retired_total_size_bytes"] == 1_531_396
    assert set(marker["runtime_disposition"].values()) == {"FAIL_CLOSED_RETIRED"}
    assert receipt["scope"] == {
        "legacy_artifacts_retired": True,
        "claim_authority_expanded": False,
        "replacement_vectors_generated": False,
        "cluster_embedding_activation_created": False,
        "production_promotion_authorized": False,
    }


def test_w5_deletes_exact_w4_inventory_and_no_other_artifacts() -> None:
    w4_receipt = _load(W4_RECEIPT_PATH)
    marker = _load(MARKER_PATH)
    frozen = frozen_legacy_inventory(w4_receipt)

    assert len(frozen) == 13
    # The commit behind w4_git_blob_sha1 is not in the published history, so compare the rest.
    assert [
        {k: v for k, v in record.items() if k != "w4_git_blob_sha1"} for record in marker["retired_artifacts"]
    ] == list(frozen)
    assert not LEGACY_DIR.exists()
    assert all(not (ROOT / record["path"]).exists() for record in frozen)


def test_w5_runtime_loader_rejects_retired_lane_before_manifest_access(
    tmp_path: Path,
) -> None:
    marker_destination = tmp_path / MARKER_PATH.relative_to(ROOT)
    marker_destination.parent.mkdir(parents=True)
    shutil.copyfile(MARKER_PATH, marker_destination)
    malformed_manifest = tmp_path / (
        "artifacts/apps_rg/c03/graph_skill_embeddings/"
        "graph_skill_embedding_manifest.json"
    )
    malformed_manifest.parent.mkdir(parents=True)
    malformed_manifest.write_text("not-json", encoding="utf-8")

    loaded_marker = load_legacy_graph_skill_embedding_retirement(tmp_path)
    assert loaded_marker is not None
    with pytest.raises(GraphSkillEmbeddingAllocationError, match="lane is retired"):
        load_graph_skill_embedding_authority(tmp_path)


def test_w5_low_level_per_skill_builder_rejects_before_source_or_model_access(
    tmp_path: Path,
) -> None:
    with pytest.raises(SkillEmbeddingBuildError, match="generation is retired"):
        build_assertion_embedding_generation(
            repository_root=ROOT,
            graph_path=tmp_path / "missing-graph.json",
            candidate_fact_path=tmp_path / "missing-facts.json",
            base_resume_path=tmp_path / "missing-resume.json",
            model_path=tmp_path / "missing-model",
            output_dir=tmp_path / "must-not-be-created",
            device="cpu",
        )

    assert not (tmp_path / "must-not-be-created").exists()


def test_w5_marker_validator_rejects_tampering() -> None:
    marker = _load(MARKER_PATH)
    tampered = copy.deepcopy(marker)
    tampered["scope_guards"]["replacement_vectors_generated"] = True

    with pytest.raises(
        LegacyEmbeddingRetirementWave5Error,
        match="scope_guards",
    ):
        validate_retirement_marker(tampered)


def test_w5_receipt_opens_only_cluster_generation_wave() -> None:
    receipt = _load(W5_RECEIPT_PATH)

    assert receipt["wave_exit_gates"] == {
        "node_semantic_hardening": "PASS_W1",
        "edge_assertion_hardening": "PASS_W2",
        "authority_reconciliation": "PASS_W3",
        "cluster_registry_materialization": "PASS_W4",
        "legacy_artifact_retirement": "PASS_W5",
        "cluster_embedding_generation": "OPEN_W6",
        "production_promotion": "NOT_AUTHORIZED",
    }
    assert receipt["next_wave"] == (
        "C03_CLUSTER_EMBEDDING_W6_CLUSTER_VECTOR_GENERATION"
    )
