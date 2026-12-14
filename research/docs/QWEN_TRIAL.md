# Qwen3.5-4B local extraction trial

## Decision

**Do not replace Spark or enable the assisted production path on these results.**
With the same prompt, source evidence, financial validation and resource limits,
Qwen recovered **34/72 valid synthetic PDFs (47.2%)**, compared with Spark's
**35/72 (48.6%)**. Qwen rescued 13 cases Spark missed but lost 14 that Spark
handled. Both routed all 48 negative cases correctly. There were **zero known
incorrect accepted results in labelled fields**.

On the original held-out positive split, Qwen scored **9/18 (50%)** and Spark
scored **12/18 (66.7%)**. Neither meets the 90% gate. The prompts and parsing
rules were not tuned during this comparison. These are synthetic variations
across 12 fixture families, not 120 independent real-bank layouts or a measured
real-world failure rate.

## Exact extraction by family

Each row has six valid PDFs. The four negative cases per family are counted
separately; successful fallback is not successful extraction.

| Layout family | Spark exact / 6 | Qwen exact / 6 |
|---|---:|---:|
| Unfamiliar heading aliases | 4 | 0 |
| Wrapped headings, original holdout | 0 | 0 |
| Reordered columns, original holdout | 6 | 6 |
| Posting date plus value date | 0 | 6 |
| One amount plus Dr/Cr | 0 | 5 |
| Signed amounts | 0 | 2 |
| Summary before transactions | 6 | 6 |
| Summary in the middle, original holdout | 6 | 3 |
| No running balances | 6 | 6 |
| Sparse running balances | 5 | 0 |
| Changed page margins | 0 | 0 |
| Cross-page continuations | 2 | 0 |
| **Total** | **35 / 72** | **34 / 72** |

All 48 negative PDFs took the expected route: 36 fallbacks and 12 unsupported
rejections. The 12 unsupported cases were rejected before model inference.
"AI" in the result files means a fallback decision; no external extraction
was executed.

The retrospective union of either model's correct results is **48/72 (66.7%)**.
This describes complementary results, not a deployed or validated two-model
pipeline. It is still short of the target.

## Why Qwen failed

The 38 valid PDFs that did not extract fall into these groups:

| Failure | PDFs | Interpretation |
|---|---:|---|
| Valid source IDs assigned to the wrong meanings | 17 | Hints passed the ID-shape checks, but the shared assembler found no valid transactions and failed coverage/printed-total checks. |
| Reused, duplicate or wrong-region heading ownership | 9 | Hints were rejected before financial extraction. |
| Existing metadata conflict guard | 6 | Wrapped-heading cases retain the existing parser false rejection; changing the model did not fix this. |
| Missing heading words | 5 | Incomplete mappings were rejected. |
| Wrong monetary convention | 1 | A signed-amount interpretation remained inconsistent. |

For example, in `slm-aliases-00`, Qwen mapped **Running position** to `date`,
**Booked on** to `description`, and shifted the remaining roles onto the wrong
headings. Spark assigned these correctly. Both received exactly the same
heading text and source IDs. Qwen's candidate was rejected rather than imported.
The full response is retained privately in
`var/qwen-trial/results-traces/1/05-local-slm/guidance.json`.

The next useful engineering work is reducing mistakes in the source-heading
mapping contract and fixing the shared metadata false positives. Replacing
Spark with Qwen alone does not address these problems. Financial checks were
not weakened and transaction values were not corrected to force reconciliation.

## Existing-document checks

Another **17 PDFs** tested existing native extraction and routing, bringing the
Qwen trial to **137 distinct PDFs**:

- Seven private digital statements: **3,900 rows**, unchanged ordered
  transactions, metadata and summaries against the frozen baseline.
- Extended HDFC: **88 pages, 767 rows**, unchanged source reversal evidence,
  printed totals and normalized accounting totals.
- Two public digital samples: **22 labelled rows each**, accepted locally.
- Four scanned samples: retained the AI routing decision.
- Three unsupported international samples: retained actionable rejection.

All 17 followed their expected routes, with **zero model requests**. These
checks establish non-regression, not new model-assisted coverage of real bank
statements. Private text fields without independent labels remain unverified;
agreement with earlier output is not human ground truth.

The entire historical 1,021-case corpus and the 500-page boundary were not rerun
for this model-only trial. Application parser code was unchanged.

## Speed and memory

| Measurement | Spark | Qwen |
|---|---:|---:|
| Median assisted-stage time, original 120 cases | 8.48 s | 8.54 s |
| Median on 12 fresh representative control pairs | 8.52 s | 8.70 s |
| First control PDF, end to end | 26.99 s | 58.79 s |

All twelve control pairs had identical sent prompts and source-evidence payloads.
Qwen's first-request increase exceeds 20%, so the same PDF was replayed twice
on the loaded server: **11.06 s and 9.27 s**, with the same rejection result.
The slowdown did not persist in those warm runs. The precise first-request
bottleneck was not profiled; OS and Vulkan shader caches were not cleared.
Fresh Qwen server startup took **9.42 s**. Download time is excluded.

Two-second sampling observed a **3,208 MiB whole-GPU memory peak**, including
other desktop GPU use. The model server's sampled resident-memory peak was
about **2.82 GiB**. This is not a guaranteed memory ceiling. Spark's control
snapshot used 3,163 MiB of whole-GPU memory. CPU extraction-worker high-water
memory is recorded separately and cumulatively in the private result files.
These measurements describe this laptop and pinned Vulkan runtime, not a
production throughput guarantee.

## Reproducible setup

- Model: `Qwen3.5-4B-Q4_K_M`, Unsloth quantization of Qwen's published model.
- Repository: `unsloth/Qwen3.5-4B-GGUF`.
- Revision: `e87f176479d0855a907a41277aca2f8ee7a09523`.
- SHA-256: `00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4`.
- Weight size: **2,740,937,888 bytes**; Apache-2.0 license.
- Runtime: existing pinned llama.cpp `v0.4.1` / `b10964`, Ubuntu Vulkan build.
- Device: RTX 4060 Laptop GPU, 8,188 MiB VRAM; one inference slot.
- Same `source-hints-v7` prompt; temperature 0; thinking disabled.
- Context 8,192; formatted-input cap 6,000 tokens; output cap 1,536 tokens.
- Guidance budget 90 seconds, extraction worker 60 seconds, maximum four model
  requests per document. Existing native attempts still run first.
- Native text and coordinates only: Qwen's vision capability was not exercised.

This is a comparison of the configured Q4 pipeline, not each model's best
possible configuration. Thinking-enabled, higher-precision and CUDA trials
were not performed. Source and model files are hash checked, and each run
records prompt, source, label and parser hashes.

Sources: [Qwen model](https://huggingface.co/Qwen/Qwen3.5-4B),
[pinned quantization](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/tree/e87f176479d0855a907a41277aca2f8ee7a09523).

```bash
uv run --frozen python scripts/trial_qwen_slm.py install
uv run --frozen python scripts/trial_qwen_slm.py start
uv run --frozen python scripts/trial_qwen_slm.py run \
  --manifest var/slm-evaluation/generated/manifest.json \
  --output var/qwen-trial/retest.jsonl
uv run --frozen python scripts/trial_qwen_slm.py stop
```

The run command refuses to overwrite an existing results file. Reconstruct the
120 fixtures with the existing generator if necessary; verify the committed
manifest hashes before comparing results. Do not run Spark's and Qwen's trial
servers simultaneously: both use the same authenticated loopback port 18081.

## Artifacts and checks

- [Per-document comparison](QWEN_TRIAL_RESULTS.csv).
- [Machine-readable summary](QWEN_TRIAL_SUMMARY.json).
- [Trial runner](../scripts/trial_qwen_slm.py).
- [Model pin](../scripts/fixtures/qwen_slm_runtime.json).
- Private weights: `var/qwen-trial/model.gguf`.
- Private full results and model traces: `var/qwen-trial/`.

The real Qwen runtime passed structured-output/concurrent-request checks,
stream cancellation, context limits, unavailable-runtime fallback, deadline
fallback and authentication checks. The runner blocks external network calls
during inference; native workers retain their sanitized environments. No
production database, live Tally or paid OCR/LLM provider was used.

Ruff passed. The full backend suite passed **711 tests** against explicitly
disposable PostgreSQL; after the final runner changes, all **3 focused trial
tests** also passed, including a wrong-direction acceptance detection test.
Frontend lint, all 10 frontend test files and the production build passed.
The disposable database was removed. No application feature flag was enabled,
no deployment occurred and nothing was pushed to Git. The Qwen trial server was
stopped after testing; the checksum-verified weights remain installed.
