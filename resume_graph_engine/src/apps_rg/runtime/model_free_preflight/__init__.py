"""Model-free preflight: replay every deterministic stage of a resume run against saved runs.

Entry points: ``python -m apps_rg model-free-preflight --run-dir <full_resume_dir> [...]`` and
``runner.preflight_runs``. The stage map lives in ``runner``; the model tripwire in
``transport_guard``.
"""
