"""Measure paired isolated native statement extraction performance."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.benchmark_statements import _manifest_records, _worker


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _normalized(result: dict) -> dict:
    return {key: value for key, value in result.items()
            if key not in {"elapsed_ms", "worker_rss_kb"}}


def _measure(item: dict, baseline_root: Path, current_root: Path, repetitions: int,
             timeout: float, attempt_timeout: float) -> list[dict]:
    measurements = []
    for repetition in range(1, repetitions + 1):
        started = time.perf_counter()
        baseline = _worker(item, timeout, attempt_timeout=attempt_timeout,
                           single_strategy="existing", parser_root=baseline_root)
        baseline_wall = round((time.perf_counter() - started) * 1000, 2)
        started = time.perf_counter()
        current = _worker(item, timeout, attempt_timeout=attempt_timeout,
                          single_strategy="existing", parser_root=current_root)
        current_wall = round((time.perf_counter() - started) * 1000, 2)
        baseline_output = _normalized(baseline)
        current_output = _normalized(current)
        measurements.append({
            "repetition": repetition,
            "baseline": {"wall_ms": baseline_wall, "worker_elapsed_ms": baseline.get("elapsed_ms"),
                          "worker_rss_kb": baseline.get("worker_rss_kb"), "exit_code": baseline.get("exit_code"),
                          "accepted": baseline.get("accepted"), "reasons": baseline.get("reasons", []),
                          "output_sha256": _digest(baseline_output)},
            "current": {"wall_ms": current_wall, "worker_elapsed_ms": current.get("elapsed_ms"),
                        "worker_rss_kb": current.get("worker_rss_kb"), "exit_code": current.get("exit_code"),
                        "accepted": current.get("accepted"), "reasons": current.get("reasons", []),
                        "output_sha256": _digest(current_output)},
            "exact_normalized_output_equal": baseline_output == current_output,
        })
    return measurements


def _summary(measurements: list[dict]) -> dict:
    baseline = [row["baseline"]["wall_ms"] for row in measurements]
    current = [row["current"]["wall_ms"] for row in measurements]
    baseline_rss = [row["baseline"]["worker_rss_kb"] for row in measurements if row["baseline"]["worker_rss_kb"] is not None]
    current_rss = [row["current"]["worker_rss_kb"] for row in measurements if row["current"]["worker_rss_kb"] is not None]
    baseline_median = statistics.median(baseline)
    current_median = statistics.median(current)
    return {"repetitions": len(measurements), "baseline_median_wall_ms": baseline_median,
            "current_median_wall_ms": current_median,
            "current_delta_percent": round((current_median / baseline_median - 1) * 100, 2) if baseline_median else None,
            "baseline_peak_rss_kb": max(baseline_rss, default=None), "current_peak_rss_kb": max(current_rss, default=None),
            "all_exact_normalized_outputs_equal": all(row["exact_normalized_output_equal"] for row in measurements)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True, help="Manifest containing document records")
    parser.add_argument("--id", dest="ids", action="append", help="Record ID; repeat for multiple records")
    parser.add_argument("--ids", dest="group_ids", nargs="+", help="Record IDs supplied as a group")
    parser.add_argument("--baseline-root", type=Path, required=True, help="Frozen baseline checkout")
    parser.add_argument("--output", type=Path, required=True, help="JSON report path")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--attempt-timeout", type=float, default=60)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    requested = set(args.ids or []) | set(args.group_ids or [])
    records = _manifest_records([args.manifest])
    if requested:
        records = [record for record in records if record.get("id") in requested]
    if not records:
        parser.error("no matching records")
    baseline_root = args.baseline_root.resolve()
    output = {"method": "sequential isolated subprocesses; local_statement existing reader; no model or OCR",
              "manifest": str(args.manifest.resolve()), "baseline_root": str(baseline_root),
              "current_root": str(ROOT), "timeout": args.timeout, "attempt_timeout": args.attempt_timeout,
              "cases": {}}
    for record in records:
        path = Path(record["path"])
        item = {"id": record.get("id"), "path": str(path), "available": path.is_file()}
        measurements = _measure(item, baseline_root, ROOT, args.repetitions, args.timeout, args.attempt_timeout)
        output["cases"][record["id"]] = {"path": str(path), "sha256": record.get("sha256"),
                                          "summary": _summary(measurements), "measurements": measurements}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"output": str(args.output), "cases": len(output["cases"]),
                      "all_equal": all(case["summary"]["all_exact_normalized_outputs_equal"]
                                        for case in output["cases"].values())}))


if __name__ == "__main__":
    main()
