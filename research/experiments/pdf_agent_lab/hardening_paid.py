"""Paid config-first controller: frozen source import, disposable containers, lab registry."""
import argparse
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from pathlib import Path
import os
import time
from unittest.mock import patch

os.environ['PYTHON_DOTENV_DISABLED'] = '1'

from experiments.pdf_agent_lab.common import read_json, write_json, dumps, file_hash, digest
from experiments.pdf_agent_lab.budget import Budget
from experiments.pdf_agent_lab.gateway import Gateway
from experiments.pdf_agent_lab.sandbox import Sandbox
from accounting import config_extraction, recipe_extraction, layout_guidance
from accounting.statement_config import bind_config_recipe
from accounting.statement_recipes import recipe_id
from accounting.local_recovery import decode_candidate
from accounting.local_contract import _valid_local_candidate
from AI import openrouter


class LabStore:
    def __init__(self, path, *, offline=False):
        self.path = path
        self.offline = offline
        self.data = read_json(path) if path.exists() else {'recipes':[],'calls':{}}
    async def find(self,evidence):
        for item in self.data['recipes']:
            try:
                bind_config_recipe(evidence,item['recipe'])
                return deepcopy(item)
            except ValueError:
                pass
        return None
    async def save(self,recipe):
        item={'id':recipe_id(recipe),'recipe':recipe,'status':'candidate'}
        if not any(r['id']==item['id'] for r in self.data['recipes']): self.data['recipes'].append(item)
        write_json(self.path,self.data)
        return item
    @asynccontextmanager
    async def learning(self,evidence):
        yield
    async def call(self,source,stage,generate,record):
        key=source+':'+stage
        if key in self.data['calls']:
            record.update(cached=True)
            return self.data['calls'][key]
        if self.offline:
            raise ValueError('offline_response_cache_miss')
        response=await generate()
        self.data['calls'][key]=response
        write_json(self.path,self.data)
        return response


async def run(root, arm, *, repeat=False, only_ids=(), offline=False, manifest=None):
    budget=Budget(root/'hardening-budget.sqlite',limit_inr=500,usd_inr=100)
    image=read_json(root/(arm+'-image')/'image.json')['image_id']
    sandbox=Sandbox(image)
    target=root/'paid'/arm/('frozen-responses' if offline else 'repeatability' if repeat else manifest.stem if manifest else 'comparison')
    target.mkdir(parents=True,exist_ok=True)
    gateway=Gateway(budget,target,key='offline-never-dispatched' if offline else None)
    if not offline:
        await gateway.capabilities()
    if arm=='baseline' and not repeat and not offline and not (target/'smoke.json').exists():
        await gateway.smoke()
    gateway.phase='repeatability' if repeat else 'comparison'
    store=LabStore(target/'registry.json',offline=offline)
    if offline and not (target/'registry.json').exists():
        store.data['calls'] = read_json(root/'paid'/arm/'comparison'/'registry.json')['calls']
    from experiments.pdf_agent_lab import sandbox as snapshot
    source_hashes = snapshot.snapshot_sources(target/'controller-source')
    controller_path=Path(__file__).resolve()
    controller_relative='experiments/pdf_agent_lab/hardening_paid.py'
    (target/'controller-source'/controller_relative).write_bytes(controller_path.read_bytes())
    source_hashes[controller_relative]=file_hash(controller_path)
    provenance = {'controller_sha256':digest(source_hashes),'source_hashes':source_hashes,'worker_image':image,
        'offline_responses':offline,'model':gateway.model,'provider':gateway.provider}
    import sys
    from importlib.metadata import distributions
    provenance['python'] = sys.version
    provenance['installed_versions'] = {d.metadata['Name']:d.version for d in distributions() if d.metadata.get('Name')}
    write_json(target/'provenance.json',provenance)
    async def attempt(path,strategy,timeout,**kwargs):
        if strategy!='config-evidence': raise ValueError('unexpected_worker_operation')
        code='from accounting.statement_config import inspect_document\ndef extract(pdf):\n    return inspect_document(pdf.path)\n'
        try:
            return (await asyncio.to_thread(sandbox.run,path,code=code))['result']
        except (RuntimeError,TimeoutError):
            return {'accepted':False,'reasons':['local_worker_failed']}
    metrics=[]
    async def configured(path,config,timeout,trace_root):
        code=('import json\nfrom accounting.local_statement import extract_local_statement\n'
              f'def extract(pdf):\n    return extract_local_statement(pdf.path,library_config=json.loads({dumps(config)!r}))\n')
        try:
            execution=await asyncio.to_thread(sandbox.run,path,code=code)
        except (RuntimeError,TimeoutError):
            return {'accepted':False,'reasons':['local_worker_failed']}
        metrics.append(execution['peak_rss_kib'])
        return decode_candidate(dumps(execution['result']))
    cases=read_json(manifest or root/'paid-manifest.json')
    if only_ids: cases=[c for c in cases if c['id'] in only_ids]
    if repeat: cases=[{**c,'repeat':r} for c in cases[:6] for r in range(3)]
    with patch.object(config_extraction,'RecipeStore',lambda *a,**k:store), \
         patch.object(config_extraction,'_run_attempt',attempt), patch.object(config_extraction,'configured',configured), \
         patch.object(config_extraction,'get_settings',lambda:gateway.config), \
         patch.object(recipe_extraction,'get_settings',lambda:gateway.config), \
         patch.object(layout_guidance,'get_settings',lambda:gateway.config), \
         patch.object(openrouter,'request_json',gateway.request):
        for item in cases:
            name=item['id']+('-r'+str(item['repeat']) if repeat else '')
            output=target/(name+'.json')
            if output.exists(): continue
            if repeat: store=LabStore(target/(name+'-registry.json'))
            if file_hash(Path(item['path'])) != item['sha256']:
                raise ValueError('source_hash_changed')
            gateway.owner=arm+':'+name
            start=time.monotonic()
            before=len(budget.records())
            metrics.clear()
            try:
                candidate=await config_extraction.extract(item['path'],1,pool=None)
                record={'id':item['id'],'arm':arm,'repeat':item.get('repeat'),
                        'candidate':candidate,'local_accepted':_valid_local_candidate(candidate)}
                try:
                    from accounting.extraction_review import build, refresh
                    from AI.statement_math_validator import validate_and_autocorrect
                    if not candidate.get('transactions'):
                        raise ImportError('No review draft without safe transactions')
                    tx=deepcopy(candidate.get('transactions',[]))
                    report=validate_and_autocorrect(tx,candidate.get('summary',{}),enable_autocorrect=False)['report']
                    report['review']=build(candidate,item['sha256'])
                    record['review']=refresh(report)
                except ImportError:
                    pass
            except Exception as exc:
                record={'id':item['id'],'arm':arm,'error':type(exc).__name__}
            requests=[r for r in budget.records()[before:] if (target/'requests'/(r['id']+'.json')).exists()]
            for request in requests:
                if request['state'] in ('reserved','unknown'):
                    budget.hold_unknown(request['id'],authorization='Bank Statement Reliability Hardening: new INR 500 ceiling; keep interrupted requests maximum reserved.')
            record.update(source_sha256=item['sha256'],controller_sha256=provenance['controller_sha256'],worker_image=image,offline_responses=offline,seconds=time.monotonic()-start,peak_rss_kib=max(metrics,default=None),budget=requests)
            write_json(output,record)
            print(arm,name,record.get('local_accepted'),len(record.get('candidate',{}).get('transactions',[])),round(record['seconds'],2),flush=True)
    write_json(target/'budget-final.json',budget.records())


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--arm',choices=['baseline','hardened'],required=True)
    parser.add_argument('--repeat',action='store_true')
    parser.add_argument('--offline-responses',action='store_true')
    parser.add_argument('--manifest',type=Path)
    parser.add_argument('--only-id',action='append',default=[])
    args=parser.parse_args()
    asyncio.run(run(args.output.resolve(),args.arm,repeat=args.repeat,only_ids=args.only_id,offline=args.offline_responses,manifest=args.manifest))
