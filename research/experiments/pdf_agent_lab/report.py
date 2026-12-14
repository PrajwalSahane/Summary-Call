"""Private, script-free comparison report; internal acceptance is not accuracy."""
from collections import Counter, defaultdict
import csv
from decimal import Decimal
import html
import json
from pathlib import Path
import statistics

from .common import money, write_json


def report(root, results, ledger):
    root = Path(root)
    by_arm = defaultdict(list)
    for row in results:
        by_arm[row['arm']].append(row)
    totals = {}
    for arm, rows in sorted(by_arm.items()):
        times = sorted(r['elapsed_seconds'] for r in rows)
        exact = [r for r in rows if r.get('score', {}).get('status') == 'scored']
        costs = [money(r['cost_inr']) for r in rows if r.get('cost_inr') is not None]
        totals[arm] = {'documents': len(rows), 'statuses': dict(Counter(r['status'] for r in rows)),
                       'end_to_end': dict(Counter(r.get('end_to_end', {}).get('status', 'unverified') for r in rows)),
                       'fully_scored': len(exact), 'exact_pass': sum(r['score']['exact'] for r in exact),
                       'incorrect_accepted': sum(bool(r.get('score', {}).get('incorrect_accepted')) for r in rows),
                       'unscored_or_partial': len(rows) - len(exact),
                       'p50_seconds': statistics.median(times), 'p95_seconds': times[max(0, (len(times) * 95 + 99) // 100 - 1)],
                       'known_cost_inr': str(sum(costs, Decimal(0))), 'cost_complete': len(costs) == len(rows),
                       'peak_rss_kib': max((r.get('peak_rss_kib', 0) for r in rows), default=0)}
    paired = defaultdict(dict)
    for row in results:
        if row.get('split') == 'holdout' and row.get('repeat', 0) == 0:
            paired[row['sha256']][row['arm']] = row
    eligible = [arms for arms in paired.values() if all(a in arms and arms[a].get('score', {}).get('status') == 'scored'
                                                      for a in ('B', 'C', 'D'))]
    better = bool(eligible) and sum(v['D']['score']['exact'] for v in eligible) > sum(v['B']['score']['exact'] for v in eligible)
    preserves = bool(eligible) and all(not v['C']['score']['exact'] or v['D']['score']['exact'] for v in eligible)
    lower_cost = bool(eligible) and all(v[a].get('cost_inr') is not None for v in eligible for a in ('C', 'D')) and (
        statistics.median(money(v['D']['cost_inr']) for v in eligible) < statistics.median(money(v['C']['cost_inr']) for v in eligible))
    learning = sum((money(r['cost_inr']) for r in results if r['arm'] == 'D' and r.get('split') in ('learn', 'dev')
                    and r.get('cost_inr') is not None), Decimal(0))
    savings = [money(v['C']['cost_inr']) - money(v['D']['cost_inr']) for v in eligible
               if all(v[a].get('cost_inr') is not None for a in ('C', 'D'))]
    family_learning = defaultdict(lambda: Decimal(0))
    for row in results:
        if row['arm'] == 'D' and row.get('split') in ('learn', 'dev') and row.get('cost_inr') is not None:
            family_learning[row['family']] += money(row['cost_inr'])
    summary = {'arms': totals, 'learning_cost_inr_by_family': {k: str(v) for k, v in family_learning.items()}, 'paired_fully_scored_holdouts': len(eligible),
               'recommend_D_on_observed_sample': bool(better and preserves and lower_cost and not totals['D']['incorrect_accepted']
                   and all(v['D'].get('end_to_end', {}).get('status') == 'passed' for v in eligible)),
               'production_ready': False, 'learning_cost_inr': str(learning),
               'amortization_documents': int((learning / statistics.median(savings)).to_integral_value(rounding='ROUND_CEILING'))
                   if savings and statistics.median(savings) > 0 else None,
               'actual_paid_inr_with_contingency': str(sum((money(r['actual']) for r in ledger if r['actual'] is not None), Decimal(0))),
               'unresolved_reservations': sum(r['state'] != 'complete' for r in ledger)}
    write_json(root / 'results.json', results)
    write_json(root / 'summary.json', summary)
    fields = ['arm', 'id', 'family', 'split', 'status', 'rows', 'elapsed_seconds', 'peak_rss_kib', 'cost_inr', 'summary_cost_inr', 'requests', 'transaction_exact', 'summary_exact', 'exact', 'score_status', 'end_to_end_status']
    with (root / 'results.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in results:
            writer.writerow({key: row.get(key) for key in fields} | {
                'transaction_exact': row.get('score', {}).get('transaction_exact'),
                'summary_exact': row.get('score', {}).get('summary_exact'),
                'end_to_end_status': row.get('end_to_end', {}).get('status', 'unverified'),
                'exact': row.get('score', {}).get('exact'), 'score_status': row.get('score', {}).get('status')})
    esc = lambda value: html.escape(str(value), quote=True)
    cells = []
    for row in results:
        detail = esc(row['artifact'])
        cells.append('<tr>' + ''.join(f'<td>{esc(row.get(k, ""))}</td>' for k in ('arm', 'id', 'family', 'split', 'status', 'rows', 'cost_inr'))
                     + f'<td>{esc(row.get("end_to_end", {}).get("status", "unverified"))}</td><td>{esc(row.get("score", {}).get("status", "unscored"))}</td><td><a href="{detail}/result.json">Evidence</a>'
                     + f' · <a href="{detail}/overlay.png">Overlay</a></td></tr>')
    body = '''<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'">
<title>PDF Agent Lab</title><style>body{font:15px system-ui;margin:30px;color:#152534}table{border-collapse:collapse;width:100%}
td,th{padding:9px;border:1px solid #ddd;text-align:left}pre{white-space:pre-wrap}h1{font-size:26px}</style>
<h1>PDF Agent Lab</h1><p>Private experimental results. Internal acceptance and arithmetic consistency do not prove exact extraction.
Only end-to-end passed counts as full success: extraction, source/page checks, complete financial validation, one separate summary request, diagnostics, known model usage and exact audited references must all pass. Missing checks stay unverified. No production promotion.</p>'''
    body += '<pre>' + esc(json.dumps(summary, indent=2)) + '</pre>'
    body += '<table><tr>' + ''.join('<th>' + h + '</th>' for h in ('Arm', 'Document', 'Family', 'Split', 'Status', 'Rows', 'INR', 'End-to-end', 'Scoring', 'Artifacts')) + '</tr>'
    (root / 'report.html').write_text(body + ''.join(cells) + '</table>')
    return summary
