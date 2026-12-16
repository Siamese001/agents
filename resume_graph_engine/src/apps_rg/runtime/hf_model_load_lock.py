"""One process-wide lock around every local Hugging Face model load.

``transformers`` wraps ``from_pretrained`` in ``init_empty_weights``, which patches
``torch.nn.Module.register_parameter`` for the whole process while a model loads. Two
loads that overlap, on any threads and for any model, see each other's patch: one of
them keeps weights on the meta device and fails with "Cannot copy out of meta tensor".
The first ``import transformers`` is lazy as well, and two threads importing it at once
can fail with "cannot import name 'AutoModel'".

So every apps_rg loader (the resident SentenceTransformer runtime in ``bge_embedding``
and the AutoModel backbone in ``bge_multi_head``) imports and loads under this lock.
A per-key or per-module lock is not enough: the patch is global, so loads of different
models still race. The lock is re-entrant so a loader that triggers another loader on
the same thread cannot deadlock itself.
"""

from __future__ import annotations

import threading

HF_MODEL_LOAD_LOCK = threading.RLock()

__all__ = ["HF_MODEL_LOAD_LOCK"]
