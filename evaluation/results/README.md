# Checkpoint experiment results

These six Claude reports preserve the evaluation's development history. They
are explicitly allowlisted in `.gitignore`; other generated output stays local.
Report contents are preserved as originally generated, including historical
metric definitions and model judgments that may be inconsistent.

| Report | Setup and interpretation |
| --- | --- |
| `claude-comparison.json` | Initial synthetic-catalog run, 10 cases. Predates the recorded image-mode flag and later scoring fixes. Historical debugging evidence. |
| `claude-text-only.json` | Synthetic catalog, text-only, 10 cases. Predates explicit restriction validation and the paired evaluation rules. |
| `claude-text-only-validated.json` | Synthetic catalog, text-only, 10 cases. Adds explicit restriction validation; predates the revised requested-slot scoring and paired runs. |
| `claude-paired.json` | Synthetic catalog, text-only, 10 profiles with 3 repeats. Uses requested-slot success, equal profile weighting, shared queries, equal attempt caps and deterministic trimming. |
| `claude-snapshot-paired.json` | Real-listing snapshot, 10 profiles with 3 repeats. Historical run with unequal photo access: multi-agent and judge inspect photos, baseline uses text. Do not present this as a controlled comparison with equal image access. |
| `claude-snapshot-images.json` | Current checkpoint comparison: real-listing snapshot, 10 profiles with 3 repeats, photo inspection enabled for both systems and the judge. Includes per-system photo outcomes. |

The latest run uses `data/snapshots/shop-serper-v1/catalog.json` and that
directory's `profiles.json`. Earlier synthetic runs use `data/mock/products.psv`
and `evaluation/profiles.json`. The snapshot directory includes source provenance,
checksums and execution instructions. All reports identify Claude Haiku 5.5 as
the model; checkout was simulated.

The latest report shows higher suitability among returned recommendations and
slightly higher style relevance for multi-agent, with lower request fulfillment
and greater runtime/token usage. Scores are automated judgments against fictional
profiles, not measured user approval. Three repeats do not establish statistical
significance. Earlier reports differ in data, scoring or image access and should
not be combined into one comparable sample.

Use a new output filename for new experiments to preserve these checkpoints.
To share another completed experiment, review it, add its exact path to the
allowlist, and describe its setup here. Avoid allowing every JSON file: the same
folder holds large collection caches and disposable smoke-test results.

Keep local: `comparison.json`, snapshot smoke reports, collection/link-audit
caches, temporary collection scripts, downloaded review images, generated gallery
HTML, logs and Python caches. They can be regenerated and are not checkpoint
experiment evidence. No credentials belong in reports or the repository.
