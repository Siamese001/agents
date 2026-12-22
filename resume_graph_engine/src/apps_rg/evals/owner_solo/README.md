# Owner-solo review tools

Private review tools for one named human owner. They write review data only
beneath `.runtime` and create no release authority.

## Faster targeted calibration review UI

For the separately scoped Brown & Brown competencies calibration work, a local
browser UI presents eight reviewer-A cards at a time with grade buttons and a
short rationale field. It records only explicit owner selections in the
ignored, append-only targeted ledger; it neither finalizes QRELs nor changes
the authoritative W9 contract.

```powershell
python tools\apps_rg_standalone\c03_targeted_qrel_review_ui.py
```

It binds the page to the sealed scope internally but displays only the
reviewer-visible card text. Use `Ctrl+C` to stop the local server.

## Final résumé output review

If the owner can judge only the finished text that will appear on a résumé,
use the separate final-output lane. It accepts a completed, source-bound
`FINAL_RESUME_OUTPUT.json` with every output gate passing; it shows the exact
rendered top-of-résumé, competencies, Unify, IBM, InsurTech, and EY sections
as they appear on the résumé, along with the target job description. One
0–3 judgment applies to the complete visible section—not a graph node,
cluster, rank, embedding score, or isolated sentence. It never exposes graph
clusters, ranks, or embedding scores.

```powershell
python tools\apps_rg_standalone\c03_final_resume_output_review_ui.py `
  --run-root <completed-full-resume-run>
```

The default is six whole-section cards per completed résumé. The retained
`--review-unit output_unit` mode is only for compatibility with prior private
tooling; it is not the owner-review default.

Those labels measure final résumé-output usefulness only. They remain distinct
from BGE-M3 QRELs and cannot produce retrieval Recall@10, nDCG@10, or MRR.
