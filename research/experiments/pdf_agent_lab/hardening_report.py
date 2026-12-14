"""Rebuild the private hardening comparison from frozen artifacts; no model calls."""
import argparse
from collections import Counter, defaultdict
import csv
from decimal import Decimal
import html
import json
from pathlib import Path
import sqlite3
from statistics import median

from .common import read_json, write_json, dumps, digest
from accounting.local_contract import _valid_local_candidate, safe_draft
from accounting.local_recovery import decode_candidate


def load_case(root, arm, identifier, series='comparison'):
    return read_json(root/'paid'/arm/series/(identifier+'.json'))


def table(rows):
    if not rows:
        return '<p>No observations.</p>'
    keys = list(rows[0])
    cell = lambda value: html.escape(str(value))
    return '<table><thead><tr>'+''.join(f'<th>{cell(k)}</th>' for k in keys)+'</tr></thead><tbody>'+''.join(
        '<tr>'+''.join(f'<td>{cell(row.get(k,""))}</td>' for k in keys)+'</tr>' for row in rows)+'</tbody></table>'


def export_csv(path, rows):
    if rows:
        with path.open('w',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def generate(root):
    inventory=read_json(root/'inventory.json')
    by_id={r['id']:r for r in inventory['records']}
    manifest=read_json(root/'paid-manifest.json')
    summary={'inventory':{k:v for k,v in inventory.items() if k!='records'},
        'classes':dict(Counter(r['classification'] for r in inventory['records'])),
        'provenance':dict(Counter(r.get('provenance','unverified') for r in inventory['records'])),
        'replay':read_json(root/'replay-summary.json'),'recovery':read_json(root/'recovery-counts.json')}
    audited={r['sha256']:r for r in read_json(root/'source-verified-labels.json')}
    rows=[]
    for item in manifest:
        for arm in ('baseline','hardened'):
            record=load_case(root,arm,item['id'])
            c=decode_candidate(dumps(record.get('candidate',{})))
            recipe=c.get('recipe_extraction',{})
            safe=bool(safe_draft(c)) if arm=='hardened' else False
            stages=recipe.get('stages',[])
            rows.append({'id':item['id'],'arm':arm,'pages':by_id[item['id']]['page_count'],
                'provenance':by_id[item['id']].get('provenance','unverified'),
                'family':by_id[item['id']]['family'],'rows':len(c.get('transactions',[])),
                'local_validation_accepted':bool(record.get('local_accepted')),
                'safe_rows_for_review':bool(_valid_local_candidate(c) or _valid_local_candidate(c,for_review=True) or safe),
                'unsupported':bool(c.get('unsupported')),'exact_document':('ambiguous_source_unscored' if audited[item['sha256']]['ambiguities'] else 'failed_source_labels') if item['sha256'] in audited else 'unscored',
                'posting_eligible':bool(record.get('review',{}).get('permission_to_post')) if arm=='hardened' else 'not_measured',
                'reasons':'; '.join(c.get('reasons',[])), 'blockers':'; '.join(recipe.get('blockers',[])),
                'summary_outcomes':dumps({k:v['status'] for k,v in recipe.get('summary_fields',{}).items() if k in ('opening_balance','closing_balance','total_debits','total_credits')}),
                'cache_state':recipe.get('cache_state','unavailable'),
                'summary_calls':sum(s.get('requests',0) or 0 for s in stages if s['phase']=='summary'),
                'learning_calls':sum(s.get('requests',0) or 0 for s in stages if s['phase'].startswith('config-')),
                'seconds':round(record['seconds'],3),'peak_rss_mib':round((record.get('peak_rss_kib') or 0)/1024,2)})
    summary['paired']={arm:{'documents':len(part:=[r for r in rows if r['arm']==arm]),
        'local_accepted':sum(r['local_validation_accepted'] for r in part),
        'safe_rows_for_review':sum(r['safe_rows_for_review'] for r in part),
        'unsupported':sum(r['unsupported'] for r in part),
        'posting_eligible':sum(r['posting_eligible'] is True for r in part) if arm=='hardened' else 'not_measured',
        'median_seconds':median(r['seconds'] for r in part),'max_peak_rss_mib':max(r['peak_rss_mib'] for r in part),
        'configuration_reuse':sum(r['cache_state'].startswith('hit') for r in part)} for arm in ('baseline','hardened')}
    # Every paid request, including adapter reruns and unsuccessful episodes, is counted once.
    with sqlite3.connect(root/'hardening-budget.sqlite') as conn:
        conn.row_factory=sqlite3.Row
        ledger=[dict(r) for r in conn.execute('SELECT * FROM requests')]
    money=lambda value:Decimal(str(value or 0))
    summary['budget']={'requests':len(ledger),'ceiling_inr':500,'usd_inr':100,'contingency':1.10,
        'settled_inr':str(sum((money(r['actual']) for r in ledger),Decimal(0))),
        'held_maximum_inr':str(sum((money(r['reserved']) for r in ledger if r['state']!='complete'),Decimal(0))),
        'states':dict(Counter(r['state'] for r in ledger))}
    costs=defaultdict(lambda:{'requests':0,'inr':Decimal(0),'usd':Decimal(0)})
    for request_path in (root/'paid').glob('*/*/requests/*.json'):
        request=read_json(request_path)
        entry=next((r for r in ledger if r['id']==request_path.stem),None)
        if not entry:
            continue
        schema=request['body'].get('response_format',{}).get('json_schema',{}).get('name')
        kind='learning' if schema=='LibraryConfig' else 'summary' if schema=='StatementStructure' else 'smoke'
        key=f'{request_path.parents[2].name}/{request_path.parents[1].name}/{kind}'
        costs[key]['requests']+=1
        costs[key]['inr']+=money(entry['actual'])
        costs[key]['usd']+=money(json.loads(entry['usage'] or '{}').get('cost'))
    summary['request_costs']={key:{k:str(v) if isinstance(v,Decimal) else v for k,v in value.items()} for key,value in costs.items()}
    repeat=[]
    for item in manifest[:6]:
        runs=[load_case(root,'hardened',item['id']+f'-r{n}','repeatability') for n in range(3)]
        signatures={digest(r['candidate'].get('transactions',[])) for r in runs}
        summaries={digest(r['candidate'].get('recipe_extraction',{}).get('summary_fields',{})) for r in runs}
        repeat.append({'id':item['id'],'episodes':3,'transaction_variants':len(signatures),'summary_outcome_variants':len(summaries),
            'local_acceptances':sum(bool(r.get('local_accepted')) for r in runs),'median_seconds':round(median(r['seconds'] for r in runs),2)})
    summary['repeatability']=repeat
    frozen=[]
    native_rows=lambda value:[{k:v for k,v in row.items() if k!='source_id'} for row in value['candidate'].get('transactions',[])]
    for item in manifest:
        original=load_case(root,'hardened',item['id'])
        replay=load_case(root,'hardened',item['id'],'frozen-responses')
        frozen.append({'id':item['id'],'rows_equal':native_rows(original)==native_rows(replay),
            'acceptance_equal':original.get('local_accepted')==replay.get('local_accepted'),'paid_requests':len(list((root/'paid'/'hardened'/'frozen-responses'/'requests').glob('*.json')))})
    summary['frozen_response_replay']=frozen
    summary['source_checked_examples']=read_json(root/'source-verified-labels.json')
    summary['financial_spot_scores']=read_json(root/'financial-spot-scores.json')
    examples=[]
    for series in ('cost-example','known-cost-example'):
        for p in (root/'paid'/'hardened'/series).glob('*.json'):
            if len(p.stem)!=16: continue
            record=read_json(p);candidate=record['candidate'];stages=candidate['recipe_extraction']['stages']
            examples.append({'series':series,'pages':candidate['page_count'],'rows':len(candidate['transactions']),
                'local_accepted':record['local_accepted'],'seconds':round(record['seconds'],3),
                'peak_rss_mib':round(record['peak_rss_kib']/1024,2),'calls':sum(s['requests'] for s in stages),
                'learning_calls':sum(s['requests'] for s in stages if s['phase'].startswith('config-')),
                'inr':str(sum((money(r['actual']) for r in record['budget']),Decimal(0))),
                'basis':'synthetic mechanics; not representative customer density or bank-statement accuracy'})
    summary['ten_page_examples']=examples
    if (root/'verification.json').exists():
        summary['verification']=read_json(root/'verification.json')
    export_csv(root/'comparison.csv',rows)
    export_csv(root/'repeatability.csv',repeat)
    write_json(root/'comparison-summary.json',summary)
    corpus=[]
    for p in sorted((root/'replay').glob('*.json')):
        r=read_json(p)
        corpus.append({'id':r['id'],'pages':r['page_count'],'classification':r['classification'],
            'outcome':r['outcome'], **{arm:dumps(r.get('arms',{}).get(arm,{})) for arm in ('baseline','hardened')}})
    export_csv(root/'corpus-replay.csv',corpus)
    # Native rectangles are normalized display coordinates, matching the review UI.
    import fitz
    overlays=root/'overlays';overlays.mkdir(exist_ok=True)
    selections=[manifest[0], *[i for i in manifest if i['id'] in ('ab1f9965607e7eea','b2af994b5ad69f65','f64e4bfb540ceafb')]]
    gallery=[]
    for item in selections:
        c=load_case(root,'hardened',item['id'])['candidate']
        with fitz.open(item['path']) as doc:
            for number in ([0,len(doc)-1] if item['id']=='ab1f9965607e7eea' else [0]):
                page=doc[number]
                for row in c.get('transactions',[]):
                    for rect in row.get('source_rects',[]):
                        if rect['page']!=number+1:continue
                        x,y,w,h = (float(rect[key]) for key in ('x','y','w','h'))
                        box=fitz.Rect(x*page.rect.width,y*page.rect.height,(x+w)*page.rect.width,(y+h)*page.rect.height)
                        page.draw_rect(box*page.derotation_matrix,color=(0,.55,.45),width=.7)
                filename=f'{item["id"]}-{number+1}.png'
                page.get_pixmap(matrix=fitz.Matrix(1.3,1.3),alpha=False).save(overlays/filename)
                gallery.append(f'<figure><figcaption>{item["id"]}, page {number+1}. Green = retained row evidence; no boxes = no retained rows. This overlay is not a correctness label.</figcaption><a href="overlays/{filename}"><img loading="lazy" src="overlays/{filename}" alt="Source page and retained transaction regions"></a></figure>')
    arm_table=[{'arm':arm,**values} for arm,values in summary['paired'].items()]
    cost_table=[{'series/stage':k,**v} for k,v in summary['request_costs'].items()]
    doc='''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Bank statement reliability hardening</title><style>
body{font:16px system-ui;line-height:1.5;margin:32px;max-width:1500px;color:#182633}h1{font-size:30px}table{border-collapse:collapse;font-size:13px;max-width:100%;display:block;overflow:auto}th,td{border:1px solid #d5dee5;padding:8px;vertical-align:top}th{background:#eaf1f6;text-align:left}pre{white-space:pre-wrap}img{max-width:700px;width:100%}.notice{padding:20px;background:#fff0c9;border-left:5px solid #a96900}figure{margin:24px 0}a{color:#075f97}</style><h1>Bank statement reliability hardening</h1>
<p class="notice"><b>Controlled source review only. Broad automatic launch is not established.</b> Local validation is not exact extraction. No fresh independent real-bank held-out corpus was available. Private diagnostic report: contains source statement previews.</p>'''
    doc+='<h2>What improved</h2><p>67 additional frozen-replay PDFs retain 1,353 safe rows as blocked drafts. The 30-case paid comparison gains one local acceptance (9 → 10) and preserves the 297-page statement after bounded layout inspection fails. All unresolved issues still block posting.</p>'
    doc+='<h2>Corpus replay</h2>'+table([{'arm':k,**v} for k,v in summary['replay']['arms'].items()])+f'<p>{inventory["files"]} files, {inventory["unique_pdfs"]} unique PDFs. 205 scans excluded. The one error per arm is a 500-page synthetic timeout at the unchanged 60-second worker limit.</p>'
    doc+='<h2>Paired paid comparison</h2>'+table(arm_table)+'<p>Posting eligibility for the baseline was not measured by the new review contract. The hardened arm grants no automatic posting approvals in these 30 cases. Five unsupported currencies are identified explicitly.</p>'
    doc+='<h2>Independent source checks</h2><p>Two fully source-rechecked public synthetic statements: 0/2 exact document passes in either arm, with 30 missing labelled rows. One additional 24-row example has ambiguous/clipped source fields and is excluded from exact-document scoring. Historical private financial spot labels: 93/104 → 104/104 rows match; descriptions and the rest of those PDFs remain unscored. No incorrect automatic acceptance was observed in the scored examples; this small, previously exposed sample cannot establish a held-out error rate.</p>'
    doc+='<h2>Budget and recurring mechanics</h2>'+table([summary['budget']])+table(cost_table)+table(examples)+'<p>The failed ten-page probe is retained in the results and budget. The successful probe contains only 30 synthetic transactions; it does not estimate typical ten-page customer volume. Recurring learning-cost break-even cannot be estimated: this comparison promoted no learned configurations, and its real-bank repeat-use rate is unmeasured.</p>'
    doc+='<h2>Repeatability</h2>'+table(repeat)+'<p>Six difficult development cases, three fresh model episodes each. Frozen-response replay reran all 30 cases without provider access or new spend; native transaction fields and local acceptance were unchanged (review-generated source IDs are excluded from this comparison). Original live requests/outputs and exact worker images remain recorded. The final controller snapshot is authoritative for reproduction; not every early live controller edit had its own snapshot.</p>'
    doc+='<h2>Prioritized remaining failures</h2><ol><li>Summary evidence grouping and model semantic failures still force manual review. Fix with generic evidence rules and regression cases before expanding automatic approval.</li><li>Unrecognized native layouts, clipped source regions and ambiguous text need source review; a second engine reading does not prove correctness.</li><li>Collect independently verified, previously unseen real statements across supported formats. Existing synthetic examples and spot checks are insufficient for launch accuracy claims.</li><li>The 500-page dense synthetic case times out. Preserve the limit and investigate measured parsing cost before changing capacity.</li></ol>'
    doc+='<h2>Application verification</h2><pre>'+html.escape(json.dumps(summary.get('verification',{}),indent=2))+'</pre>'
    doc+='<h2>Per-document details</h2>'+table(rows)+'<h2>Source overlays</h2>'+''.join(gallery)+'<h2>Reproduction artifacts</h2><ul>'+''.join(f'<li><a href="{p}">{p}</a></li>' for p in ('comparison-summary.json','comparison.csv','corpus-replay.csv','repeatability.csv','inventory.json','source-verified-labels.json','financial-spot-scores.json','paid/hardened/frozen-responses/provenance.json','hardened-image/image.json','baseline-image/image.json'))+'</ul></html>'
    (root/'report.html').write_text(doc)
    print(dumps({k:summary[k] for k in ('budget','paired','ten_page_examples')}))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    generate(parser.parse_args().output.resolve())
