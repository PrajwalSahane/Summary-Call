# Independent geometry experiments

These are **offline trial dependencies**, not application dependencies. Both
adapters return physical rectangles and ownership of the application's original
native words. Provider-exported text, confidence and table “accuracy” never
authorize financial acceptance. The shared assembler and financial checks score
the candidates. Nothing here is imported by the upload workflow.

## Locked environments

Use Python 3.13 for Camelot and Python 3.12 for Docling. Supply the path to an
installed interpreter through `--python` if necessary. Do not regenerate the
locks as part of reproducing this trial.

```sh
UV_PROJECT_ENVIRONMENT="$PWD/var/geometry-trial/camelot-env" uv sync --frozen --project scripts/geometry-trial/camelot --python python3.13
UV_PROJECT_ENVIRONMENT="$PWD/var/geometry-trial/docling-env" uv sync --frozen --project scripts/geometry-trial/docling --python python3.12
var/geometry-trial/docling-env/bin/python scripts/prepare_geometry_models.py --download
var/geometry-trial/docling-env/bin/python scripts/prepare_geometry_models.py
```

Camelot 2.0.0 uses Network or Hybrid with no OCR/ML extras. Docling 2.129.0 uses
TableFormer Accurate and Heron layout detection, OCR and remote services off,
cell matching enabled, and four CPU threads. Its Torch 2.11.0/Torchvision 0.26.0
lock includes substantial CUDA dependencies even though this comparison selects
CPU. These costs are confined to the ignored trial environment. Model weights
are about 367 MiB, plus small configuration files; their repository revisions,
byte lengths and SHA-256 hashes are in `scripts/fixtures/geometry_models.json`.
Verification must succeed before any Docling run. No account token is needed.
On this machine, the installed Camelot environment occupies about 308 MiB and
the Docling environment about 5.3 GiB, excluding download caches and model files.

Camelot and Docling are MIT-licensed. The pinned TableFormer model repository
declares CDLA-Permissive-2.0/Apache-2.0; Heron declares Apache-2.0. See the
[Camelot documentation](https://camelot-py.readthedocs.io/en/latest/user/how-it-works.html),
[Docling model card](https://huggingface.co/docling-project/docling-models), and
[Heron model card](https://huggingface.co/docling-project/docling-layout-heron).
No new dependency or model licence is added to the production application.

## Run and score

Create a manifest with the benchmark's usual `records` entries (`id`, `path`,
`sha256`, expected route and gold labels). Run `read_evidence(path)` from
`accounting.statement_hints` in the main application environment for each input
and save an ID-to-evidence JSON map. Record preflight rejections as
`{"_error": "reason"}`. The trial accepts `--evidence` so Camelot's environment
does not need the application's dependencies. Missing evidence can instead be
read directly when those dependencies are available.

To reproduce this trial's exact selection after restoring its sources, run:

```sh
uv run --frozen python scripts/prepare_geometry_trial.py --output var/geometry-trial/new-inputs
```

Use the resulting `new-inputs/trial-manifest.json` and `new-inputs/evidence.json`
in place of the paths below. This selects variants 00 and 06 from each of the
original twelve SLM families plus the ten public controls, verifies source
checksums and records native preflight failures explicitly.

```sh
var/geometry-trial/camelot-env/bin/python scripts/trial_statement_geometry.py --manifest var/geometry-trial/trial-manifest.json --evidence var/geometry-trial/evidence.json --engine camelot-network --output var/geometry-trial/new-network.jsonl
var/geometry-trial/camelot-env/bin/python scripts/trial_statement_geometry.py --manifest var/geometry-trial/trial-manifest.json --evidence var/geometry-trial/evidence.json --engine camelot-hybrid --output var/geometry-trial/new-hybrid.jsonl
HF_HUB_OFFLINE=1 var/geometry-trial/docling-env/bin/python scripts/trial_statement_geometry.py --manifest var/geometry-trial/trial-manifest.json --evidence var/geometry-trial/evidence.json --engine docling-tableformer --output var/geometry-trial/new-docling.jsonl
uv run --frozen python scripts/score_statement_geometry.py --manifest var/geometry-trial/trial-manifest.json --geometry var/geometry-trial/new-network.jsonl --classifications var/interpretation-trial/qwen-fixed-v1.jsonl --output var/geometry-trial/new-network-scored.jsonl
```

Each detector runs in a separate process with a hard 60-second limit. Network
connections are blocked during inference. Scoring also uses a bounded process
and verified native-source classifications saved by the real-model benchmark.
Outputs refuse overwriting. Errors and preflight skips remain individual records.
This experiment isolates geometry on already-classified headings; it does not
demonstrate general discovery of previously unidentified headings.
Docling's matched cell boxes can describe content extents rather than the full
printed grid. The adapter preserves those boxes without inventing borders;
grid reconstruction is not established by this trial. The scored Docling sample
failed earlier, at table detection. See the separate ruled-table sanity control.

Render source-linked evidence using the main application environment:

```sh
uv run --frozen python scripts/render_geometry_trial.py --manifest var/geometry-trial/trial-manifest.json --evidence var/geometry-trial/evidence.json --geometry var/geometry-trial/new-network.jsonl --geometry var/geometry-trial/new-docling.jsonl --id slm-aliases-00 --id slm-wrapped-00 --id slm-continuations-00 --output var/geometry-trial/new-overlays
```

See [the implementation report](../../Docs/INTERPRETATION_TRIAL.md) for actual
coverage, failed gates, exact-document comparisons and resource measurements.
Both providers remain experimental unless additional correct recovery earns
integration. All PDFs, traces, model weights and environments stay outside Git.
