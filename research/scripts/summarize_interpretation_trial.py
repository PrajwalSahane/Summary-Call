#!/usr/bin/env python3
"""Summarize the frozen interpretation trial outputs without rerunning models."""
from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

FIELDS = ("date", "amount", "direction", "balance", "description", "reference_number", "source_reversal")
FINAL_RUNS = {
    "qwen_fixed_v1": "qwen-fixed-v1.jsonl",
    "spark_fixed_host_v1": "spark-fixed-host-v1.jsonl",
    "oracle_current_final": "oracle-current-final.jsonl",
    "oracle_baseline_final": "oracle-baseline-final.jsonl",
}
ADDITIONAL_RUNS = {
    "historical_baseline_native_120": "baseline-native-slm.jsonl",
    "historical_current_native_120": "current-native-slm.jsonl",
    "fresh_qwen_holdouts_50": "qwen-fresh-holdouts.jsonl",
    "fresh_baseline_holdouts_50": "holdout-native-baseline.jsonl",
}
OPTIONAL_RUNS = {"qwen_corrected_v3": "qwen-corrected-v3.jsonl",
                 "baseline_corrected_v3": "baseline-corrected-v3-final.jsonl"}
GEOMETRY_ENGINES = ('network', 'hybrid', 'docling')


def rows(path: Path):
    with path.open(encoding="utf-8") as handle:
        yield from (json.loads(line) for line in handle if line.strip())


def canonical_transactions(row):
    return [{key: item.get(key) for key in FIELDS} for item in row.get("transactions", [])]


def printed_summary(row):
    return (row.get('summary_evidence') or {}).get('printed_summary', row.get('summary', {}))


def financial_fields_verified(row):
    score = row.get('score') or {}
    count = score.get('candidate_rows', 0)
    return bool(count and all(score.get('field_matches', {}).get(k) == count
                             and score.get('unverified_fields', {}).get(k) == 0
                             for k in ('date', 'amount', 'direction', 'balance')))


def route_counts(items):
    return dict(sorted(Counter(item.get("actual_route") or (
        'local' if item.get('accepted') else 'skipped' if item.get('geometry_error') else 'not_accepted')
        for item in items).items()))


def compare_corpus(root: Path):
    baseline = {item["id"]: item for item in rows(root / "baseline-corpus.jsonl") if item.get("accepted")}
    boundary = {item["id"]: item for item in rows(root / "baseline-boundary-retry.jsonl") if item.get("accepted")}
    baseline.update(boundary)
    current = {item["id"]: item for item in rows(root / "current-corpus-final.jsonl")}
    mismatches = []
    exact_transactions = exact_metadata = exact_summary = 0
    for ident, old in sorted(baseline.items()):
        new = current.get(ident)
        if new is None:
            mismatches.append({"id": ident, "missing_in_current": True})
            continue
        tx = canonical_transactions(old) == canonical_transactions(new)
        meta = old.get("meta") == new.get("meta")
        summary = old.get("summary") == new.get("summary")
        exact_transactions += tx
        exact_metadata += meta
        exact_summary += summary
        if not (tx and meta and summary):
            mismatches.append({"id": ident, "transactions": tx, "metadata": meta, "summary": summary})
    return {
        "baseline_accepted_documents": len(baseline),
        "current_documents": len(current),
        "current_matches": sum(ident in current for ident in baseline),
        "exact_canonical_transaction_matches": exact_transactions,
        "exact_metadata_matches": exact_metadata,
        "exact_summary_matches": exact_summary,
        "mismatches": mismatches,
        "boundary_retry": {
            "documents": len(boundary),
            "ids": sorted(boundary),
            "route_counts": route_counts(boundary.values()),
        },
    }


def run_summary(root: Path, filename: str):
    items = list(rows(root / filename))
    return {
        "documents": len(items),
        "routes": route_counts(items),
        "accepted": sum(bool(item.get("accepted")) for item in items),
        "incorrect_accepted": sum(bool(item.get("wrong_accepted")) for item in items),
        "scorable": sum(bool((item.get("score") or {}).get("scorable")) for item in items),
        "known_incorrect": sum(bool((item.get("score") or {}).get("known_incorrect")) for item in items),
    }


def existing_audit(root: Path):
    items = list(rows(root / "existing-documents-final.jsonl"))
    selected = [item for item in items if item.get("source") == "private" or item.get("id") == "extended-hdfc"]
    details = [{
        "id": item.get("id"), "source": item.get("source"), "family": item.get("family"),
        "accepted": item.get("accepted"), "route": item.get("actual_route"),
        "candidate_rows": (item.get("score") or {}).get("candidate_rows"),
        "printed_summary": printed_summary(item),
        "financial_fields_verified": financial_fields_verified(item),
        "description_and_reference_unverified": all((item.get("score") or {}).get("unverified_fields", {}).get(k, 0) for k in ("description", "reference_number")),
    } for item in selected]
    private = [item for item in selected if item.get("source") == "private" and item.get("accepted")]
    hdfc = next((item for item in selected if item.get("id") == "extended-hdfc"), None)
    prior = {item["id"]: item for item in rows(Path("var/qwen-trial/regressions.jsonl"))} if Path("var/qwen-trial/regressions.jsonl").exists() else {}
    hdfc_prior = prior.get("extended-hdfc")
    hdfc_compare = None
    if hdfc and hdfc_prior:
        hdfc_compare = {
            "canonical_transactions_equal": canonical_transactions(hdfc) == canonical_transactions(hdfc_prior),
            "metadata_equal": hdfc.get("meta") == hdfc_prior.get("meta"),
            "summary_equal": hdfc.get("summary") == hdfc_prior.get("summary"),
            "printed_totals": {k: printed_summary(hdfc).get(k) for k in ("total_debits", "total_credits", "opening_balance", "closing_balance")},
            "normalized_totals": {k: hdfc.get("summary", {}).get(k) for k in ("total_debits", "total_credits", "opening_balance", "closing_balance")},
            "printed_summary_equal": printed_summary(hdfc) == printed_summary(hdfc_prior),
            "reversal_rows_current": sum(bool(item.get('source_reversal')) for item in hdfc.get('transactions', [])),
            "reversal_rows_prior": sum(bool(item.get('source_reversal')) for item in hdfc_prior.get('transactions', [])),
        }
    return {
        "documents": details,
        "private_regression": {
            "documents": len(private),
            "candidate_rows": sum((item.get("score") or {}).get("candidate_rows") or 0 for item in private),
            "prior_report": "Docs/SLM_EXTRACTION_SUMMARY.json: ordered_fields_match_baseline=true, rows=3900",
            "current_rows_match_prior": sum((item.get("score") or {}).get("candidate_rows") or 0 for item in private) == 3900,
            "labels": "private source; financial rows labelled, descriptions/references unverified in this trial",
        },
        "extended_hdfc_reversal": {
            "candidate_rows": (hdfc.get("score") or {}).get("candidate_rows") if hdfc else None,
            "printed_summary": printed_summary(hdfc) if hdfc else None,
            "prior_report": "Docs/SLM_EXTRACTION_SUMMARY.json: ordered_rows_metadata_summaries_match_baseline=true, source_and_normalized_totals_preserved=true",
            "current_rows_match_prior": bool(hdfc and (hdfc.get("score") or {}).get("candidate_rows") == 767),
            "reversal_audit": "signed reversal rows retained; totals are the printed summary fields carried by the authoritative result",
            "prior_jsonl_comparison": hdfc_compare,
        },
    }


def per_document_rows(root: Path):
    files = {**FINAL_RUNS, **ADDITIONAL_RUNS, "historical_current_1021": "current-corpus-final.jsonl", "public_10": "public-results.jsonl", "existing_documents_17": "existing-documents-final.jsonl"}
    files.update({name: filename for name, filename in OPTIONAL_RUNS.items() if (root / filename).exists()})
    output = []
    for run, filename in files.items():
        for item in rows(root / filename):
            score = item.get("score") or {}
            output.append({"section": "document", "name": run, "id": item.get("id"), "documents": 1, "accepted": item.get("accepted"), "route": item.get("actual_route"), "expected_route": item.get("expected_route"), "wrong_route": item.get("wrong_route"), "wrong_accepted": item.get("wrong_accepted"), "candidate_rows": score.get("candidate_rows"), "gold_rows": score.get("gold_rows"), "label_kind": "synthetic" if "synthetic" in str(item.get("source", "")) or item.get("labelled_before_rendering") else "real_or_unverified"})
    return output


def per_attempt_rows(root: Path):
    names = {"current_corpus_final": "current-corpus-final.jsonl", "spark_fixed_host_v1": "spark-fixed-host-v1.jsonl", "qwen_fixed_v1": "qwen-fixed-v1.jsonl"}
    names.update({name: filename for name, filename in OPTIONAL_RUNS.items() if (root / filename).exists()})
    output = []
    for run, filename in names.items():
        for item in rows(root / filename):
            for index, attempt in enumerate(item.get("attempts") or []):
                output.append({"run": run, "id": item.get("id"), "attempt": index,
                               "strategy": attempt.get("strategy"), "status": attempt.get("status"),
                               "reasons": ";".join(attempt.get("reasons") or []),
                               "elapsed_seconds": attempt.get("elapsed_seconds"),
                               "slm_requests": (item.get("slm_usage") or {}).get("requests")})
    return output


def geometry_measurements(root: Path):
    for engine in GEOMETRY_ENGINES:
        scored = root / f'{engine}-scored-final.jsonl'
        measured = root / f'{engine}-bounded.jsonl'
        if not scored.exists() or not measured.exists():
            continue
        timings = {r['id']: r for r in rows(measured)}
        for item in rows(scored):
            timing = timings[item['id']]
            score = item.get('score') or {}
            yield {'engine': engine, 'id': item['id'], 'family': item.get('family'),
                   'expected_route': item.get('expected_route'), 'accepted': item.get('accepted'),
                   'incorrect_accepted': item.get('wrong_accepted'), 'candidate_rows': score.get('candidate_rows'),
                   'gold_rows': score.get('gold_rows'), 'unverified_fields': json.dumps(score.get('unverified_fields', {})),
                   'detector_ms': timing.get('elapsed_ms'), 'process_ms': timing.get('process_elapsed_ms'),
                   'worker_rss_kib': timing.get('child_rss_kb'), 'assembler_ms': item.get('assembler_ms'),
                   'geometry_error': timing.get('error'), 'reasons': ';'.join(item.get('reasons') or [])}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("var/interpretation-trial"))
    parser.add_argument("--csv", type=Path, default=Path("Docs/INTERPRETATION_TRIAL_RESULTS.csv"))
    parser.add_argument("--summary", type=Path, default=Path("Docs/INTERPRETATION_TRIAL_SUMMARY.json"))
    args = parser.parse_args()
    corpus = compare_corpus(args.root)
    geometry_root = Path("var/geometry-trial")
    geometry_runs = {name: run_summary(geometry_root, filename) for name, filename in {
        "hybrid_scored_final": "hybrid-scored-final.jsonl",
        "network_scored_final": "network-scored-final.jsonl",
        "docling_scored_final": "docling-scored-final.jsonl",
    }.items() if (geometry_root / filename).exists()}
    summary = {
        "scope": "frozen baseline accepted documents plus boundary retry; final named 120-document runs",
        "labels": {"synthetic": "generated labelled fixtures", "real": "source-labelled documents", "unverified": "printed fields or labels not independently verified"},
        "corpus_comparison": corpus,
        "existing_documents": existing_audit(args.root),
        "final_runs": {name: run_summary(args.root, filename) for name, filename in FINAL_RUNS.items()},
        "additional_runs": {name: run_summary(args.root, filename) for name, filename in ADDITIONAL_RUNS.items()},
        "historical_current_1021": run_summary(args.root, "current-corpus-final.jsonl"),
        "optional_runs": {name: run_summary(args.root, filename) for name, filename in OPTIONAL_RUNS.items() if (args.root / filename).exists()},
        "geometry_scored_runs": geometry_runs,
        "excluded": ["spark-fixed-v1.jsonl (stale invalid sandbox Spark)", "oracle-current.jsonl", "oracle-baseline.jsonl (non-final)",
                     "baseline-corrected-v3.jsonl (manifest copy resolved outside PDF directory; unavailable inputs)"],
    }
    args.summary.parent.mkdir(parents=True, exist_ok=True)
    args.summary.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    fields = ["section", "name", "id", "documents", "accepted", "local", "ai", "reject", "route", "expected_route", "wrong_route", "wrong_accepted", "candidate_rows", "gold_rows", "exact_transactions", "exact_metadata", "exact_summary", "label_kind", "notes"]
    args.csv.parent.mkdir(parents=True, exist_ok=True)
    with args.csv.open("w", newline="", encoding="utf-8") as handle:
        out = csv.DictWriter(handle, fieldnames=fields); out.writeheader()
        c = corpus
        out.writerow({"section": "corpus", "name": "baseline_accepted_vs_current", "documents": c["baseline_accepted_documents"], "accepted": c["current_matches"], "exact_transactions": c["exact_canonical_transaction_matches"], "exact_metadata": c["exact_metadata_matches"], "exact_summary": c["exact_summary_matches"], "notes": f"mismatches={len(c['mismatches'])}"})
        out.writerow({"section": "boundary_retry", "name": "baseline-boundary-retry", "documents": c["boundary_retry"]["documents"], "notes": "reported separately; synthetic"})
        for name, result in summary["final_runs"].items():
            out.writerow({"section": "final_run", "name": name, "documents": result["documents"], "accepted": result["accepted"], "local": result["routes"].get("local", 0), "ai": result["routes"].get("ai", 0), "reject": result["routes"].get("reject", 0), "notes": f"incorrect_accepted={result['incorrect_accepted']}"})
        for name, result in summary["additional_runs"].items():
            out.writerow({"section": "additional_run", "name": name, "documents": result["documents"], "accepted": result["accepted"], "local": result["routes"].get("local", 0), "ai": result["routes"].get("ai", 0), "reject": result["routes"].get("reject", 0), "notes": f"incorrect_accepted={result['incorrect_accepted']}"})
        for name, result in summary["optional_runs"].items():
            out.writerow({"section": "corrected_regression", "name": name, "documents": result["documents"], "accepted": result["accepted"], "local": result["routes"].get("local", 0), "ai": result["routes"].get("ai", 0), "reject": result["routes"].get("reject", 0), "notes": f"incorrect_accepted={result['incorrect_accepted']}; not blind evaluation"})
        for name, result in geometry_runs.items():
            out.writerow({"section": "geometry", "name": name, "documents": result["documents"], "accepted": result["accepted"], "notes": f"incorrect_accepted={result['incorrect_accepted']}; includes preflight skips"})
            for item in rows(geometry_root / (name.replace('_', '-') + '.jsonl')):
                score = item.get('score') or {}
                out.writerow({'section': 'geometry_document', 'name': name, 'id': item['id'], 'documents': 1,
                              'accepted': item.get('accepted'), 'expected_route': item.get('expected_route'),
                              'wrong_accepted': item.get('wrong_accepted'), 'candidate_rows': score.get('candidate_rows'),
                              'gold_rows': score.get('gold_rows'), 'notes': ';'.join(item.get('reasons') or [])})
        result = summary["historical_current_1021"]
        out.writerow({"section": "historical_run", "name": "current-corpus-1021", "documents": result["documents"], "accepted": result["accepted"], "local": result["routes"].get("local", 0), "ai": result["routes"].get("ai", 0), "reject": result["routes"].get("reject", 0), "notes": f"incorrect_accepted={result['incorrect_accepted']}"})
        for item in summary["existing_documents"]["documents"]:
            out.writerow({"section": "existing_document", "name": item["id"], "documents": 1, "accepted": item["accepted"], "local": int(item["route"] == "local"), "notes": f"rows={item['candidate_rows']}; financial_fields_verified={item['financial_fields_verified']}; descriptions_and_references_unverified={item['description_and_reference_unverified']}"})
        for item in per_document_rows(args.root):
            out.writerow(item)
    attempts_path = args.csv.with_name("INTERPRETATION_ATTEMPTS.csv")
    with attempts_path.open("w", newline="", encoding="utf-8") as handle:
        attempt_out = csv.DictWriter(handle, fieldnames=["run", "id", "attempt", "strategy", "status", "reasons", "elapsed_seconds", "slm_requests"])
        attempt_out.writeheader(); attempt_out.writerows(per_attempt_rows(args.root))
    geometry_rows = list(geometry_measurements(geometry_root))
    if geometry_rows:
        with args.csv.with_name('INTERPRETATION_GEOMETRY.csv').open('w', newline='', encoding='utf-8') as handle:
            writer = csv.DictWriter(handle, fieldnames=list(geometry_rows[0]))
            writer.writeheader(); writer.writerows(geometry_rows)
    print(json.dumps({"summary": str(args.summary), "csv": str(args.csv), "baseline_accepted": corpus["baseline_accepted_documents"], "mismatches": len(corpus["mismatches"])}, indent=2))


if __name__ == "__main__":
    main()
