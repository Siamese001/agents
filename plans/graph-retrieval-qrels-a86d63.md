# Graph Retrieval Latency Gate and Graph Build Speed Repair Plan

| Wave | Description | Status |
| :--- | :--- | :--- |
| Wave 1 | Read the Latency Gate Models From Their Current Owner and Resolve the Embedding Model Folder Once per Graph Build | COMPLETE |

## Wave 1: Read the Latency Gate Models From Their Current Owner and Resolve the Embedding Model Folder Once per Graph Build

### Objective & Scope
The 12/22/2026 preflight failed three of eight checks. Two (the latency gate, and the retrieval surface audit that calls it) read OpenAI drafting pins that the provider profiles no longer own, because OpenAI models only judge. The third (the graph hygiene tests) timed out because every graph build resolved the same embedding model folder once per record, and each resolution ran a git subprocess (603 per build).

Holistic pipeline alignment: Stage 1 (configuration and fact inventory) is read, not changed. Stage 2 (graph build and embeddings) resolves the folder once and writes identical rows. Stage 3 (retrieval) reads the same tables. Stage 4 (validation gates) reads the judge pairing and the Claude drafting pins.

### Milestones & Deliverables
- [MODIFY] [latency gate](file://<REPO_ROOT>/tools/verify_pipeline_latency_caching.py): Take the OpenAI model from Slot 1 of the judge pairing and the Claude model from the drafting pins, failing closed when either is missing.
- [MODIFY] [embedding table writer](file://<REPO_ROOT>/resume_graph_engine/src/apps_rg/runtime/bge_multi_head.py): Resolve the model folder once per build and pass it to every record; pack ColBERT vectors with numpy instead of a Python loop; delete the backbone-borrowing helper, which looked up a registry name that does not exist and hid every error.
- [MODIFY] [hygiene tests](file://<REPO_ROOT>/tests/test_graph_hygiene_and_consolidation.py) and [traversal test](file://<REPO_ROOT>/tests/test_sidecar_resume_graph_traversal.py): Give the seven tests that build a graph the repository default limit of 180 seconds, because the first build encodes about 600 texts on the local model.
- [MODIFY] [multi-head tests](file://<REPO_ROOT>/resume_graph_engine/tests/unit/apps_rg/runtime/test_bge_multi_head_w1.py): Use the real model folder, since a named folder no longer falls back to another.
- [MODIFY] [auditor tests](file://<REPO_ROOT>/tests/unit/test_e2e_and_retrieval_auditors.py) and [embedding storage tests](file://<REPO_ROOT>/resume_graph_engine/tests/unit/apps_rg/runtime/test_quad_embedding_storage_w2.py): Pin both root causes.

### Acceptance Criteria
- The latency gate and the retrieval surface audit pass.
- The sparse, ColBERT and dense embedding tables are identical before and after, with 3 git calls per build instead of 603.
- The graph hygiene and traversal tests finish inside the audit runner's unchanged 240 second limit.

### Runtime Receipt & Completion Gate
- Run: Execute the [full audit runner](file://<REPO_ROOT>/tools/run_graph_hygiene_full_audit.py) checks and the two modified test files.
- Input: The current provider profiles and the tracked career graph sources.
- Expected: Exit code 0 for the latency gate, the retrieval audit and all listed tests.
- Verify independently: Build the graph with the old and new table writer in one process and compare table digests.
- Fail if: Any table digest differs, the runner limit is raised, or a check is skipped.
- Record: `.local/sidecar_runs/agents-graph-retrieval-qrels-assurance/20261222T155418Z-a86d63/receipt.json`
