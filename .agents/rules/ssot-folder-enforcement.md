---
trigger: model_decision
description: SSOT folder routing for tools, operational scripts, serving helpers, and subsystem packages.
---

# SSOT Folder Routing

> Loads on demand when creating new governance, tooling, or production files.

**Invariant:** Place new governance validators, auditors, and lifecycle dispatchers under `tools/` (repo gates wire in through `.githooks/`; lifecycle hooks run from the core-governance spine since the repo `.agents/hooks.json` was retired), operational smoke scripts under `ops_scripts/`, local serving helpers under `scripts/`, and domain modules inside their owning package root (`agents/`, `apps_eval/`, `apps_model_telemetry/`, `apps_research/`, `outreach_engine/`, `resume_engine/`, `resume_graph_engine/`, `infrastructure/`).

**Cohesive package decomposition (`INV-HOLISTIC-PIPELINE-PLANNING`):** Splitting a large production file into cohesive submodules behind a re-export facade (`INV-BUDGET-FILE-LINES = 0`) or extracting shared domain contracts across coupled upstream/downstream spine dependencies stays inside its owning subsystem package (`Constitutional §31`). Enforced by `tools/verify_commit.py` and `tools/ssot_boundary_auditor.py`.
