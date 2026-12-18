"""Neural multi-head BGE-M3 projection, learned sparse weights, and ColBERT int8 quantization."""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from apps_rg.runtime.core_model_catalog import BGE_M3_MODEL_ID
from apps_rg.runtime.embedding_settings import BGE_M3_DIMENSION
from apps_rg.runtime.hf_model_load_lock import HF_MODEL_LOAD_LOCK

BGE_DENSE_DIM = BGE_M3_DIMENSION
VALID_BGE_HEADS = ("dense", "sparse", "colbert")
LIVE_BGE_M3_MANIFEST_PREFIX = "bge_m3_v2:"
_WORD_SPAN_RE = re.compile(r"[A-Za-z0-9_]+")
_CACHE_MAX_COLBERT_TOKENS = 64

_LINEAR_HEAD_CACHE: dict[str, dict[str, Any]] = {}
_LIVE_BGE_DENSE_CACHE: dict[tuple[str, str], list[float]] = {}
_NEURAL_BACKBONE_CACHE: dict[str, tuple[Any, Any, str]] = {}
_NEURAL_MULTI_HEAD_CACHE: dict[tuple[str, str], tuple[list[float], dict[str, float], list[list[float]]]] = {}
_MODEL_TAG_CACHE: dict[str, str] = {}


@dataclass(frozen=True, slots=True)
class MultiHeadEmbedding:
    """Simultaneous BGE-M3 dense, learned sparse, and ColBERT multi-vector outputs."""

    dense: list[float]
    sparse: dict[str, float]
    colbert: list[list[float]]

    @property
    def dense_vector(self) -> list[float]:
        """Return the 1024-d L2-normalized dense vector."""
        return self.dense

    @property
    def learned_sparse_weights(self) -> dict[str, float]:
        """Return the learned sparse lexical weights mapping."""
        return self.sparse

    @property
    def colbert_vectors(self) -> list[list[float]]:
        """Return the ColBERT multi-vector token representations."""
        return self.colbert

    def to_dict(self) -> dict[str, Any]:
        return {
            "dense": list(self.dense),
            "sparse": dict(self.sparse),
            "colbert": [list(vec) for vec in self.colbert],
        }


_BGE_WEIGHT_FILES = ("pytorch_model.bin", "model.safetensors")


def resolve_local_bge_m3_model_dir(model_path: Path | str | None = None) -> Path | None:
    """The local pinned BGE-M3 directory, chosen by the one resolver (no network access).

    The folder comes from :func:`apps_rg.runtime.embedding_settings.resolve_bge_m3_model_dir`, so
    loading, tagging and hashing use the folder the embedding settings record. That folder must hold
    the weights; a folder without them is unavailable, never a reason to pick another folder.
    """
    from apps_rg.runtime.embedding_settings import resolve_bge_m3_model_dir

    resolved, _source = resolve_bge_m3_model_dir(model_path)
    if resolved is None:
        return None
    has_weights = any((resolved / name).is_file() for name in _BGE_WEIGHT_FILES)
    if (resolved / "config.json").is_file() and has_weights:
        return resolved
    return None


_WEIGHTS_SHA_CACHE: dict[tuple[str, tuple[tuple[str, int, int], ...]], str] = {}
_WEIGHTS_HASHED_FILES = (
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "sentencepiece.bpe.model",
    "special_tokens_map.json",
    "pytorch_model.bin",
    "model.safetensors",
    "sparse_linear.pt",
    "colbert_linear.pt",
)


def compute_bge_m3_weights_sha256(model_dir: Path) -> str:
    """SHA-256 over the bytes of every BGE-M3 weight, head and tokenizer file in ``model_dir``.

    Unlike :func:`compute_fast_bge_m3_model_tag` (the vector-cache key, which reads weight sizes
    only), this covers the weight content, so two checkpoints of the same size get different
    hashes. Cached per process on each file's size and modification time.
    """
    root = Path(model_dir).resolve()
    present = [(name, root / name) for name in _WEIGHTS_HASHED_FILES if (root / name).is_file()]
    stamp = tuple((name, fp.stat().st_size, fp.stat().st_mtime_ns) for name, fp in present)
    key = (str(root), stamp)
    cached = _WEIGHTS_SHA_CACHE.get(key)
    if cached is not None:
        return cached
    outer = hashlib.sha256()
    for name, fp in present:
        inner = hashlib.sha256()
        with fp.open("rb") as handle:
            for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                inner.update(chunk)
        outer.update(f"{name}:{inner.hexdigest()}\n".encode("utf-8"))
    digest = outer.hexdigest() if present else ""
    _WEIGHTS_SHA_CACHE[key] = digest
    return digest


def compute_fast_bge_m3_model_tag(model_dir: Path) -> str:
    """Compute a fast (<5ms) deterministic manifest tag for local BGE-M3 weights."""
    key = str(model_dir.resolve())
    cached = _MODEL_TAG_CACHE.get(key)
    if cached is not None:
        return cached
    h = hashlib.sha256()
    h.update(f"{BGE_M3_MODEL_ID}:{BGE_M3_DIMENSION}:l2:neural_v3:".encode("utf-8"))
    for fname in ("config.json", "sentencepiece.bpe.model", "tokenizer_config.json"):
        fp = model_dir / fname
        if fp.is_file():
            h.update(fname.encode("utf-8"))
            h.update(fp.read_bytes())
    for wname in ("pytorch_model.bin", "model.safetensors", "sparse_linear.pt", "colbert_linear.pt"):
        fp = model_dir / wname
        if fp.is_file():
            h.update(f"{wname}:{fp.stat().st_size}".encode("utf-8"))
    tag = f"{LIVE_BGE_M3_MANIFEST_PREFIX}{h.hexdigest()[:48]}"
    _MODEL_TAG_CACHE[key] = tag
    return tag


def _ensure_offline_hf_env() -> None:
    try:
        from apps_rg.runtime.env_bootstrap import set_env_default

        set_env_default("HF_HUB_OFFLINE", "1")
        set_env_default("TRANSFORMERS_OFFLINE", "1")
        set_env_default("HF_DATASETS_OFFLINE", "1")
    except ImportError:
        pass


def load_bge_m3_linear_heads(model_path: Path | str | None = None) -> dict[str, Any]:
    """Load `sparse_linear.pt` and `colbert_linear.pt` from local pinned weights."""
    resolved_dir = resolve_local_bge_m3_model_dir(model_path)
    candidates: list[Path] = []
    if model_path:
        candidates.append(Path(model_path))
    if resolved_dir is not None and resolved_dir not in candidates:
        candidates.append(resolved_dir)
    try:
        import torch

        for base in candidates:
            sparse_pt = base / "sparse_linear.pt"
            colbert_pt = base / "colbert_linear.pt"
            if sparse_pt.is_file() and colbert_pt.is_file():
                sparse_sd = torch.load(sparse_pt, map_location="cpu", weights_only=True)
                colbert_sd = torch.load(colbert_pt, map_location="cpu", weights_only=True)
                return {
                    "resolved": True,
                    "model_dir": str(base),
                    "sparse_weight": sparse_sd["weight"].detach().to(dtype=torch.float32, device="cpu"),
                    "sparse_bias": sparse_sd["bias"].detach().to(dtype=torch.float32, device="cpu"),
                    "colbert_weight": colbert_sd["weight"].detach().to(dtype=torch.float32, device="cpu"),
                    "colbert_bias": colbert_sd["bias"].detach().to(dtype=torch.float32, device="cpu"),
                }
    except (ImportError, OSError, RuntimeError, KeyError):
        pass
    return {"resolved": False, "model_dir": ""}


def _get_cached_linear_heads(model_path: Path | str | None = None) -> dict[str, Any]:
    resolved_dir = resolve_local_bge_m3_model_dir(model_path)
    key = str(resolved_dir or model_path or "__default__")
    cached = _LINEAR_HEAD_CACHE.get(key)
    if cached is None or not cached.get("resolved"):
        cached = load_bge_m3_linear_heads(resolved_dir or model_path)
        _LINEAR_HEAD_CACHE[key] = cached
    return cached


def _try_borrow_sentence_transformer_backbone(model_dir: Path) -> tuple[Any, Any, str] | None:
    """Reuse AutoTokenizer + AutoModel from resident `get_bge_runtime` if already hydrated."""
    try:
        import sys

        bge_mod = sys.modules.get("apps_rg.runtime.bge_embedding")
        runtimes = getattr(bge_mod, "_RESIDENT_RUNTIMES", None) if bge_mod is not None else None
        if not isinstance(runtimes, dict):
            return None
        target = str(model_dir.resolve())
        for rt_key, handle in runtimes.items():
            if getattr(rt_key, "model_path", "") != target:
                continue
            st_model = getattr(handle, "model", None)
            first_mod = st_model[0] if (st_model is not None and hasattr(st_model, "__getitem__")) else None
            auto_mdl = getattr(first_mod, "auto_model", None)
            tok = getattr(first_mod, "tokenizer", None)
            if auto_mdl is not None and tok is not None:
                dev = str(next(auto_mdl.parameters()).device)
                return tok, auto_mdl, dev
    except Exception:
        return None
    return None


def _get_resident_bge_m3_backbone(model_dir: Path) -> tuple[Any, Any, str]:
    """Load or return cached local `AutoTokenizer` + `AutoModel` singleton on MPS/CPU.

    Single-flight: lane threads call this concurrently, so the first load runs under the
    process-wide model-load lock and every other caller waits for it and reuses its result.
    """
    key = str(model_dir.resolve())
    cached = _NEURAL_BACKBONE_CACHE.get(key)
    if cached is not None:
        return cached
    with HF_MODEL_LOAD_LOCK:
        cached = _NEURAL_BACKBONE_CACHE.get(key)
        if cached is not None:
            return cached
        borrowed = _try_borrow_sentence_transformer_backbone(model_dir)
        if borrowed is not None:
            _NEURAL_BACKBONE_CACHE[key] = borrowed
            return borrowed

        _ensure_offline_hf_env()
        import torch
        from transformers import AutoModel, AutoTokenizer

        device = "mps" if hasattr(torch.backends, "mps") and torch.backends.mps.is_available() else "cpu"
        model_dtype = torch.float16 if device == "mps" else torch.float32
        tokenizer = AutoTokenizer.from_pretrained(key, local_files_only=True)
        auto_model = AutoModel.from_pretrained(key, local_files_only=True, dtype=model_dtype).to(device)
        auto_model.eval()
        bundle = (tokenizer, auto_model, device)
        _NEURAL_BACKBONE_CACHE[key] = bundle
        return bundle


def warm_resident_bge_m3_backbone(model_path: Path | str | None = None) -> Path | None:
    """Load the BGE-M3 backbone and its sparse/ColBERT heads now, on the calling thread.

    Called on the main thread before section lanes fan out so the one-time load never
    happens inside a lane worker. Returns the resolved model directory, or None when no
    local BGE-M3 directory is provisioned (lanes then report their own missing-model error).
    """
    model_dir = resolve_local_bge_m3_model_dir(model_path)
    if model_dir is None:
        return None
    _get_cached_linear_heads(model_dir)
    _get_resident_bge_m3_backbone(model_dir)
    return model_dir


def _word_spans_for_text(text: str) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for match in _WORD_SPAN_RE.finditer(text):
        word = match.group(0).lower()
        if any(ch.isalnum() for ch in word):
            out.append((match.start(), match.end(), word))
    return out


def _resolve_token_word(
    tid: int,
    o_start: int,
    o_end: int,
    spans: list[tuple[int, int, str]],
    tokenizer: Any,
) -> str:
    if o_end > o_start:
        for s_start, s_end, word in spans:
            if s_end <= o_start:
                continue
            if s_start >= o_end:
                break
            if max(o_start, s_start) < min(o_end, s_end):
                return word
    piece = str(tokenizer.convert_ids_to_tokens(tid) or "").lstrip("▁").lower()
    cleaned = "".join(ch for ch in piece if ch.isalnum() or ch == "_")
    return cleaned if any(ch.isalnum() for ch in cleaned) else ""


def _aggregate_sparse_for_sequence(
    text: str,
    input_ids: Sequence[int],
    offsets: Sequence[Sequence[int]],
    attn_mask: Sequence[int],
    relu_vals: Sequence[float],
    special_ids: set[int],
    tokenizer: Any,
) -> dict[str, float]:
    """Max-pool `ReLU(W_s h_i + b_s)` onto decoded alphanumeric surface words."""
    spans = _word_spans_for_text(text)
    weights: dict[str, float] = {}
    for tid, off, mask_val, raw_w in zip(input_ids, offsets, attn_mask, relu_vals):
        if not mask_val or int(tid) in special_ids or float(raw_w) <= 1e-5:
            continue
        w_val = round(float(raw_w), 6)
        word = _resolve_token_word(int(tid), int(off[0]), int(off[1]), spans, tokenizer)
        if word and w_val > weights.get(word, 0.0):
            weights[word] = w_val
    return weights


def _project_batch_hidden_states(
    batch_texts: Sequence[str],
    tokenizer: Any,
    auto_model: Any,
    device: str,
    linear_heads: dict[str, Any],
) -> list[tuple[list[float], dict[str, float], list[list[float]]]]:
    """Run one neural BGE-M3 forward pass + `sparse_linear.pt` + `colbert_linear.pt`."""
    import torch

    enc = tokenizer(
        list(batch_texts),
        padding=True,
        truncation=True,
        max_length=512,
        return_tensors="pt",
        return_offsets_mapping=True,
    )
    offsets_batch = enc.pop("offset_mapping").tolist()
    ids_batch = enc["input_ids"].tolist()
    mask_batch = enc["attention_mask"].tolist()

    model_inputs = {k: v.to(device) for k, v in enc.items()}
    with torch.inference_mode():
        outputs = auto_model(**model_inputs)
        hs_cpu = outputs.last_hidden_state.detach().to(device="cpu", dtype=torch.float32)

    cls_vecs = hs_cpu[:, 0, :]
    cls_norms = torch.clamp(torch.linalg.vector_norm(cls_vecs, dim=1, keepdim=True), min=1e-8)
    unit_dense_batch = (cls_vecs / cls_norms).tolist()

    sparse_w = linear_heads["sparse_weight"]
    sparse_b = linear_heads["sparse_bias"]
    colbert_w = linear_heads["colbert_weight"]
    colbert_b = linear_heads["colbert_bias"]

    relu_batch = torch.relu(torch.matmul(hs_cpu, sparse_w.t()).squeeze(-1) + sparse_b).tolist()
    special_ids = set(getattr(tokenizer, "all_special_ids", ()) or ())

    out: list[tuple[list[float], dict[str, float], list[list[float]]]] = []
    for row_idx, text in enumerate(batch_texts):
        ids_row = ids_batch[row_idx]
        mask_row = mask_batch[row_idx]
        offs_row = offsets_batch[row_idx]
        relu_row = relu_batch[row_idx] if isinstance(relu_batch[row_idx], list) else [float(relu_batch[row_idx])]
        sparse_map = _aggregate_sparse_for_sequence(
            text, ids_row, offs_row, mask_row, relu_row, special_ids, tokenizer
        )
        valid_pos = [
            pos
            for pos, (tid, mval) in enumerate(zip(ids_row, mask_row))
            if mval and int(tid) not in special_ids
        ]
        if not valid_pos:
            valid_pos = [0]
        sel_pos = valid_pos[:_CACHE_MAX_COLBERT_TOKENS]
        tok_hs = hs_cpu[row_idx, sel_pos, :]
        proj_cb = torch.matmul(tok_hs, colbert_w.t()) + colbert_b.unsqueeze(0)
        cb_norms = torch.clamp(torch.linalg.vector_norm(proj_cb, dim=1, keepdim=True), min=1e-8)
        colbert_list = (proj_cb / cb_norms).tolist()
        out.append((unit_dense_batch[row_idx], sparse_map, colbert_list))
    return out


def encode_texts_bge_m3_multi_head(
    texts: Sequence[str],
    *,
    model_path: Path | str | None = None,
    batch_size: int = 32,
    max_colbert_tokens: int = 32,
) -> tuple[str, list[MultiHeadEmbedding]]:
    """Encode texts into simultaneous neural BGE-M3 dense, sparse, and ColBERT representations."""
    if not texts:
        return "", []
    model_dir = resolve_local_bge_m3_model_dir(model_path)
    if model_dir is None:
        raise FileNotFoundError(f"Local embedding model directory unavailable for {BGE_M3_MODEL_ID}.")
    linear_heads = _get_cached_linear_heads(model_dir)
    if not linear_heads.get("resolved"):
        raise FileNotFoundError(f"Missing sparse_linear.pt / colbert_linear.pt in {model_dir}.")

    model_tag = compute_fast_bge_m3_model_tag(model_dir)
    missing_indices: list[int] = []
    missing_texts: list[str] = []
    keys: list[tuple[str, str]] = []

    for idx, raw in enumerate(texts):
        s = str(raw or "")
        tsha = hashlib.sha256(s.encode("utf-8")).hexdigest()
        k = (model_tag, tsha)
        keys.append(k)
        if k not in _NEURAL_MULTI_HEAD_CACHE:
            missing_indices.append(idx)
            missing_texts.append(s)

    if missing_texts:
        tokenizer, auto_model, device = _get_resident_bge_m3_backbone(model_dir)
        step = max(1, int(batch_size))
        for start in range(0, len(missing_texts), step):
            chunk_texts = missing_texts[start : start + step]
            chunk_idxs = missing_indices[start : start + step]
            projected = _project_batch_hidden_states(
                chunk_texts, tokenizer, auto_model, device, linear_heads
            )
            for orig_idx, triple in zip(chunk_idxs, projected):
                _NEURAL_MULTI_HEAD_CACHE[keys[orig_idx]] = triple
                _LIVE_BGE_DENSE_CACHE[keys[orig_idx]] = list(triple[0])

    cap = max(1, int(max_colbert_tokens))
    results: list[MultiHeadEmbedding] = []
    for k in keys:
        dense_v, sparse_m, colbert_v = _NEURAL_MULTI_HEAD_CACHE[k]
        results.append(
            MultiHeadEmbedding(
                dense=list(dense_v),
                sparse=dict(sparse_m),
                colbert=[list(row) for row in colbert_v[:cap]],
            )
        )
    return model_tag, results


def encode_texts_bge_m3_dense(
    texts: Sequence[str],
    *,
    model_path: Path | str | None = None,
    batch_size: int = 32,
) -> tuple[str, list[list[float]]]:
    """Encode texts into 1024-d L2-normalized dense vectors via resident local BGE-M3."""
    if not texts:
        return "", []
    model_tag, mh_list = encode_texts_bge_m3_multi_head(
        texts, model_path=model_path, batch_size=batch_size, max_colbert_tokens=16
    )
    return model_tag, [list(item.dense) for item in mh_list]


def project_multi_head_from_dense_and_text(
    text: str,
    dense_vector: Sequence[float],
    *,
    heads: Sequence[str] = VALID_BGE_HEADS,
    model_path: Path | str | None = None,
    max_colbert_tokens: int = 32,
    use_torch: bool = True,
) -> MultiHeadEmbedding:
    """Compute BGE-M3 dense, neural sparse lexical weights, and neural ColBERT token vectors."""
    _ = use_torch
    from apps_rg.runtime.bge_embedding import BgeEmbeddingContractError, _coerce_vectors

    unknown_heads = set(heads) - set(VALID_BGE_HEADS)
    if unknown_heads or not heads:
        raise BgeEmbeddingContractError(
            f"unsupported BGE-M3 heads requested: {sorted(unknown_heads) or 'empty'}"
        )
    coerced_dense, _ = _coerce_vectors([list(dense_vector)], 1)
    unit_dense = coerced_dense[0]

    sparse_weights: dict[str, float] = {}
    colbert_vecs: list[list[float]] = []
    if "sparse" in heads or "colbert" in heads:
        _, neural_items = encode_texts_bge_m3_multi_head(
            [str(text or "")],
            model_path=model_path,
            batch_size=1,
            max_colbert_tokens=max_colbert_tokens,
        )
        neural_mh = neural_items[0]
        sparse_weights = neural_mh.sparse
        colbert_vecs = neural_mh.colbert

    return MultiHeadEmbedding(
        dense=unit_dense if "dense" in heads else [],
        sparse=sparse_weights if "sparse" in heads else {},
        colbert=colbert_vecs if "colbert" in heads else [],
    )


def embed_multi_head(
    model: Any,
    texts: Sequence[str],
    *,
    heads: Sequence[str] = VALID_BGE_HEADS,
    batch_size: int | None = None,
    model_path: Path | str | None = None,
    max_colbert_tokens: int = 32,
) -> list[MultiHeadEmbedding]:
    """Produce BGE-M3 dense, neural learned sparse, and neural ColBERT embeddings in one pass."""
    from apps_rg.runtime.bge_embedding import BgeEmbeddingContractError, _coerce_vectors

    values = [str(text) for text in texts]
    if not values:
        raise BgeEmbeddingContractError("cannot embed an empty batch")
    selected_batch_size = batch_size or len(values)
    if selected_batch_size < 1:
        raise BgeEmbeddingContractError("BGE batch_size must be positive")
    unknown_heads = set(heads) - set(VALID_BGE_HEADS)
    if unknown_heads or not heads:
        raise BgeEmbeddingContractError(
            f"unsupported BGE-M3 heads requested: {sorted(unknown_heads) or 'empty'}"
        )
    try:
        import torch
    except ImportError as exc:
        raise BgeEmbeddingContractError("torch is required for BGE inference") from exc
    with torch.inference_mode():
        encoded = model.encode(
            values,
            batch_size=selected_batch_size,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
    dense_vectors, _ = _coerce_vectors(encoded, len(values))
    if "sparse" in heads or "colbert" in heads:
        encode_texts_bge_m3_multi_head(
            values,
            model_path=model_path,
            batch_size=selected_batch_size,
            max_colbert_tokens=max_colbert_tokens,
        )
    return [
        project_multi_head_from_dense_and_text(
            text,
            dense_vec,
            heads=heads,
            model_path=model_path,
            max_colbert_tokens=max_colbert_tokens,
        )
        for text, dense_vec in zip(values, dense_vectors)
    ]


def quantize_colbert_vectors_int8(
    token_vectors: Sequence[Sequence[float]],
) -> tuple[bytes, list[float]]:
    """Quantize L2-normalized ColBERT token vectors to int8 with per-token float scales."""
    from apps_rg.runtime.bge_embedding import BgeEmbeddingContractError

    if not token_vectors:
        raise BgeEmbeddingContractError("cannot quantize empty ColBERT token vectors")
    scales: list[float] = []
    packed_chunks: list[bytes] = []
    for vec in token_vectors:
        floats = [float(v) for v in vec]
        if len(floats) != BGE_M3_DIMENSION:
            raise BgeEmbeddingContractError(
                f"ColBERT token vector dim mismatch: expected {BGE_M3_DIMENSION}, got {len(floats)}"
            )
        max_abs = max((abs(v) for v in floats), default=0.0)
        scale = (max_abs / 127.0) if max_abs > 1e-12 else (1.0 / 127.0)
        scales.append(round(scale, 8))
        q_vals = [max(-127, min(127, int(round(v / scale)))) for v in floats]
        packed_chunks.append(bytes((q + 256) if q < 0 else q for q in q_vals))
    return b"".join(packed_chunks), scales


def dequantize_colbert_vectors_int8(
    blob: bytes,
    scales: Sequence[float],
    *,
    dim: int = BGE_M3_DIMENSION,
) -> list[list[float]]:
    """Reconstruct L2-normalized float32 ColBERT token vectors from int8 blob and scales."""
    from apps_rg.runtime.bge_embedding import BgeEmbeddingContractError

    token_count = len(scales)
    if token_count < 1 or len(blob) != token_count * dim:
        raise BgeEmbeddingContractError(
            f"ColBERT int8 blob length {len(blob)} != {token_count} * {dim}"
        )
    out: list[list[float]] = []
    for idx, scale in enumerate(scales):
        s = float(scale) or (1.0 / 127.0)
        start = idx * dim
        raw_slice = blob[start : start + dim]
        floats = [((b - 256) if b >= 128 else b) * s for b in raw_slice]
        norm = math.sqrt(sum(v * v for v in floats)) or 1.0
        out.append([v / norm for v in floats])
    return out


def populate_quad_embedding_tables(
    conn: Any,
    *,
    units: Sequence[Any],
    unit_vector_rows: Sequence[tuple[str, str, str, bytes]],
    input_manifest_digest: str,
    encode_unit_vec_fn: Any,
    skill_vector_map: dict[str, bytes] | None = None,
) -> tuple[int, int]:
    """Populate `assertion_learned_sparse` and `assertion_colbert_vectors` in SQLite via batched neural BGE-M3."""
    cursor = conn.cursor()
    cursor.execute(
        "SELECT node_id, label, description FROM graph_nodes "
        "WHERE node_type = 'skill' AND external_eligible = 1 ORDER BY node_id"
    )
    skill_rows = cursor.fetchall()

    batch_texts: list[str] = [str(u.text) for u in units]
    for skill_id, s_label, s_desc in skill_rows:
        sid = str(skill_id)
        batch_texts.append(f"{s_label or ''} {s_desc or ''}".strip() or sid)
    if batch_texts:
        encode_texts_bge_m3_multi_head(batch_texts, batch_size=32, max_colbert_tokens=16)

    learned_sparse_rows: list[tuple[str, str, str, str, str]] = []
    colbert_rows: list[tuple[str, str, str, int, int, str, bytes, str]] = []

    def _add_record(aid: str, kind: str, text: str, vec_bytes: bytes, manifest_sha: str) -> None:
        dense_floats = list(struct.unpack("<1024f", vec_bytes))
        mh = project_multi_head_from_dense_and_text(
            text,
            dense_floats,
            heads=("sparse", "colbert"),
            max_colbert_tokens=16,
        )
        sparse_json = json.dumps(mh.sparse, sort_keys=True, separators=(",", ":"))
        sparse_sha = hashlib.sha256(sparse_json.encode("utf-8")).hexdigest()
        learned_sparse_rows.append((aid, kind, manifest_sha, sparse_sha, sparse_json))
        colbert_blob, colbert_scales = quantize_colbert_vectors_int8(mh.colbert)
        colbert_sha = hashlib.sha256(colbert_blob).hexdigest()
        scales_json = json.dumps(colbert_scales, separators=(",", ":"))
        colbert_rows.append(
            (aid, kind, manifest_sha, len(colbert_scales), 1024, scales_json, colbert_blob, colbert_sha)
        )

    vec_by_uid = {uid: (msha, vb) for uid, msha, _s, vb in unit_vector_rows}
    for u in units:
        u_msha, u_vb = vec_by_uid[u.unit_id]
        _add_record(u.unit_id, "semantic_unit", u.text, u_vb, u_msha or input_manifest_digest)

    skill_manifest = next((msha for _, msha, _, _ in unit_vector_rows if msha), input_manifest_digest)
    for skill_id, s_label, s_desc in skill_rows:
        sid = str(skill_id)
        s_text = f"{s_label or ''} {s_desc or ''}".strip() or sid
        if skill_vector_map is not None and sid in skill_vector_map:
            s_vec_bytes = skill_vector_map[sid]
        else:
            s_text_sha = hashlib.sha256(s_text.encode("utf-8")).hexdigest()
            _s_vec_sha, s_vec_bytes = encode_unit_vec_fn(sid, s_text_sha)
        _add_record(sid, "skill", s_text, s_vec_bytes, skill_manifest)

    cursor.execute("DELETE FROM assertion_learned_sparse")
    cursor.executemany(
        "INSERT OR REPLACE INTO assertion_learned_sparse "
        "(assertion_id, entity_kind, model_manifest_sha, weights_sha256, weights_json) VALUES (?, ?, ?, ?, ?)",
        learned_sparse_rows,
    )
    cursor.execute("DELETE FROM assertion_colbert_vectors")
    cursor.executemany(
        "INSERT OR REPLACE INTO assertion_colbert_vectors "
        "(assertion_id, entity_kind, model_manifest_sha, token_count, dim, scales_json, vectors_int8, vectors_sha256) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        colbert_rows,
    )
    return len(learned_sparse_rows), len(colbert_rows)


def decode_colbert_int8(
    blob: bytes,
    scales: Sequence[float] | str,
    *,
    token_count: int | None = None,
    dim: int = BGE_M3_DIMENSION,
    colbert_dim: int | None = None,
) -> tuple[tuple[float, ...], ...]:
    """Decode int8 ColBERT blob and scales (list or JSON string) into tuple of token vectors."""
    parsed_scales: Sequence[float] = (
        json.loads(scales) if isinstance(scales, str) else scales
    )
    resolved_dim = int(colbert_dim or dim)
    if token_count is not None and len(parsed_scales) != int(token_count):
        raise ValueError(f"ColBERT token_count mismatch: {len(parsed_scales)} != {token_count}")
    vecs = dequantize_colbert_vectors_int8(blob, parsed_scales, dim=resolved_dim)
    return tuple(tuple(float(v) for v in row) for row in vecs)


def project_text_multi_head(
    text: str,
    *,
    heads: Sequence[str] = VALID_BGE_HEADS,
    model_path: Path | str | None = None,
    max_colbert_tokens: int = 16,
    use_live_bge: bool = True,
) -> MultiHeadEmbedding:
    """Project text into 1024-d dense, neural learned sparse, and neural ColBERT heads via local BGE-M3."""
    _ = use_live_bge
    from apps_rg.runtime.bge_embedding import BgeEmbeddingContractError

    unknown_heads = set(heads) - set(VALID_BGE_HEADS)
    if unknown_heads or not heads:
        raise BgeEmbeddingContractError(
            f"unsupported BGE-M3 heads requested: {sorted(unknown_heads) or 'empty'}"
        )
    _, items = encode_texts_bge_m3_multi_head(
        [str(text or "")],
        model_path=model_path,
        batch_size=1,
        max_colbert_tokens=max_colbert_tokens,
    )
    mh = items[0]
    return MultiHeadEmbedding(
        dense=mh.dense if "dense" in heads else [],
        sparse=mh.sparse if "sparse" in heads else {},
        colbert=mh.colbert if "colbert" in heads else [],
    )


__all__ = [
    "BGE_DENSE_DIM",
    "LIVE_BGE_M3_MANIFEST_PREFIX",
    "MultiHeadEmbedding",
    "VALID_BGE_HEADS",
    "compute_fast_bge_m3_model_tag",
    "decode_colbert_int8",
    "dequantize_colbert_vectors_int8",
    "embed_multi_head",
    "encode_texts_bge_m3_dense",
    "encode_texts_bge_m3_multi_head",
    "load_bge_m3_linear_heads",
    "populate_quad_embedding_tables",
    "project_multi_head_from_dense_and_text",
    "project_text_multi_head",
    "quantize_colbert_vectors_int8",
    "resolve_local_bge_m3_model_dir",
    "warm_resident_bge_m3_backbone",
]
