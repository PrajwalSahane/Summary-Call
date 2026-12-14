"""Frozen local replay for reliability hardening. No credentials or provider calls."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter
from pathlib import Path
import json
import time

from .common import read_json, write_json, file_hash
from .sandbox import Sandbox


def replay(root, workers=4):
    manifest = read_json(root/'inventory.json')
    config_path = root.parent/'gemma-all-pdfs-2026-10-03/frozen-config.json'
    config = read_json(config_path)
    write_json(root/'frozen-config.json',config)
    images = {arm:read_json(root/(arm+'-image')/'image.json')['image_id'] for arm in ('baseline','hardened')}
    code = '''import json
from accounting.local_statement import extract_local_statement
from accounting.local_contract import _valid_local_candidate
def extract(pdf):
    candidate = extract_local_statement(pdf.path, library_config=json.loads(CONFIG))
    candidate['validation_only_accepted'] = _valid_local_candidate(candidate)
    return candidate
'''.replace('CONFIG',repr(json.dumps(config)))
    def one(item):
        path=Path(item['path'])
        record={k:item[k] for k in ('id','sha256','page_count','family','provenance','classification','statement_group') if k in item}
        target=root/'replay'/f"{item['id']}.json"
        if target.exists(): return read_json(target)
        if not path.exists(): record['outcome']='missing_source'
        elif file_hash(path)!=item['sha256']: record['outcome']='source_changed'
        elif item['classification']=='scanned': record['outcome']='unsupported_scanned'
        else:
            record['arms']={}
            for arm,image in images.items():
                start=time.monotonic()
                try:
                    output=Sandbox(image).run(path,code=code)
                    candidate=output['result']
                    write_json(root/'replay'/arm/f"{item['id']}.json",output)
                    record['arms'][arm]={'accepted':candidate['validation_only_accepted'],
                        'rows':len(candidate.get('transactions',[])), 'reasons':candidate.get('reasons',[]),
                        'unsupported':bool(candidate.get('unsupported')), 'seconds':output['elapsed_seconds'],
                        'peak_rss_kib':output['peak_rss_kib'], 'exact_extraction':'unscored'}
                except Exception as exc:
                    record['arms'][arm]={'accepted':False,'error':type(exc).__name__,'seconds':time.monotonic()-start}
            record['outcome']='replayed'
        write_json(target,record)
        return record
    results=[]
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for future in as_completed([executor.submit(one,item) for item in manifest['records']]):
            results.append(future.result())
            if len(results)%50==0: print(f'{len(results)}/{len(manifest["records"])}',flush=True)
    summary={'files':manifest['files'],'unique_pdfs':manifest['unique_pdfs'],'outcomes':dict(Counter(r['outcome'] for r in results)),
             'measurement':'Frozen configuration local acceptance only. No summary LLM calls. Unlabelled PDFs are not exact passes.',
             'arms':{arm:dict(Counter('error' if 'error' in r['arms'][arm] else 'unsupported' if r['arms'][arm]['unsupported'] else 'validation_accepted' if r['arms'][arm]['accepted'] else 'needs_review' for r in results if 'arms' in r)) for arm in images}}
    write_json(root/'replay-summary.json',summary)
    print(json.dumps(summary),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--workers',type=int,choices=range(1,5),default=4)
    args=parser.parse_args()
    replay(args.output.resolve(),args.workers)
