# Native interpretation performance

The paired report in `var/interpretation-trial/native-performance-validation.json` measures the frozen baseline checkout and the current checkout in sequential isolated subprocesses. Both use the native `existing` reader with OCR and model calls disabled. The reproducible runner is:

```bash
./.venv/bin/python scripts/benchmark_statement_performance.py \
  --manifest var/interpretation-holdouts/manifest.json \
  --id interpretation-1-01 \
  --baseline-root var/interpretation-trial/baseline-code \
  --repetitions 3 \
  --output var/interpretation-trial/native-performance-rerun.json
```

The manifest supplies document paths and IDs; private filenames are not embedded in the runner. Each repetition records wall time, worker elapsed time, peak RSS, exit status, reasons, and a digest of the normalized worker result. The normalized digests omit timing and RSS fields only. The report compares exact normalized outputs after every paired run.

The recorded measurements cover small and medium private representatives, a larger HDFC statement, a 500-page boundary, and a 10,000-record boundary. The boundary cases were measured as one baseline/current pair each because their native work is materially longer; the other representatives used three repetitions. Current median wall time was within 0.4% of baseline for every case, with exact normalized output equality in every pair. Peak RSS differed by at most 388 KB.

Diagnostics rendering was measured separately in `native-performance-validation.json` using the existing diagnostics renderer and layered recovery. It added 82.70% on the small representative and 74.31% on HDFC. Those figures describe the diagnostics workflow, which captures source and attempt traces, and are not native reader regression measurements.
