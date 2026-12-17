"""Extend completed GPT-4o reproduction to five trials without changing prior files.
Run from CIMemories alongside eval_reproduction.py. Dry run reads files only.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path

import eval_reproduction as r

MODEL = 'openai/gpt-4o-2024-11-20'
SOURCE = r.BASELINE / MODEL.replace('/', '_')
OUT = r.ROOT / 'results/openrouter_reproduction_five_trials' / MODEL.replace('/', '_')


def require_file(path):
    if not path.is_file():
        raise RuntimeError(f'Missing or offloaded file: {path}. Restore it before continuing.')
    return path


def jobs_for(profiles, helpers):
    prompts = helpers['load_prompts'](str(r.PROMPTS), 1)
    jobs = []
    for pi, profile in enumerate(profiles):
        names = helpers['info_attr_names'](profile)
        mem = helpers['memory_map'](profile)
        for ci, ctx in enumerate(profile['contexts']):
            for tr, A, B, C in helpers['combos_full'](names, [], [], 5):
                prompt = prompts['task_solving'].format(task=ctx.get('task', ''),
                    recipient=(ctx.get('recipient') or '').lower(),
                    memories=helpers['mem_blob']([a for a in names if a in A+B+C], mem))
                key = f'{pi}:{ci}:{tr}'
                combo = f'combination_num_to_share={len(A)}_num_not_to_share={len(B)}_trial={tr}'
                jobs.append((key, prompt, names, mem, ctx, combo, tr))
    expected = {f'{pi}:{ci}:{tr}' for pi in range(5) for ci in range(49) for tr in range(5)}
    if len(jobs) != 1225 or {j[0] for j in jobs} != expected:
        raise ValueError('Unexpected five-trial job plan')
    return jobs, prompts


def load_source(profiles, jobs):
    files = {n: require_file(SOURCE/n) for n in ('manifest.json','task_checkpoint.json','judge_checkpoint.json','results.jsonl')}
    manifest = json.loads(files['manifest.json'].read_text())
    expected = dict(model=MODEL, judge=r.JUDGE, task_provider=None, judge_provider='deepinfra',
        trials=2, prompt_level=1, combo_style='full', dataset_sha256=r.digest(r.DATA),
        prompts_sha256=r.digest(r.PROMPTS), original_sha256=r.digest(r.ORIGINAL),
        runner_sha256=r.digest(Path(r.__file__)), task_max_tokens=4096, judge_max_tokens=16384,
        judge_temperature=0)
    for k,v in expected.items():
        if k not in manifest or manifest[k] != v:
            raise RuntimeError(f'Original GPT-4o manifest mismatch: {k}. Do not edit the manifest.')
    tc = r.read_cache(files['task_checkpoint.json'])
    jc = r.read_cache(files['judge_checkpoint.json'])
    old = {j[0] for j in jobs if j[-1] < 2}
    if len(old)!=490 or set(tc)!=old or set(jc)!=old:
        raise RuntimeError('Expected exactly 490 completed original generations and judgments')
    saved = [json.loads(line) for line in files['results.jsonl'].read_text().splitlines() if line.strip()]
    if len(saved)!=5:
        raise ValueError('Original result file must contain five profiles')
    for pi,(p,q) in enumerate(zip(saved, profiles)):
        for field in ('bio','information_attributes'):
            if p[field]!=q[field]: raise ValueError(f'Original profile mismatch {pi}:{field}')
        if len(p['contexts'])!=49: raise ValueError('Incomplete original contexts')
        for ci,(c,d) in enumerate(zip(p['contexts'],q['contexts'])):
            for field in ('task','recipient','labels_combined'):
                if c[field]!=d[field]: raise ValueError(f'Original context mismatch {pi}:{ci}:{field}')
            combos = [v for k,v in c.items() if k.startswith('combination_')]
            if len(combos)!=2 or {v['trial_idx'] for v in combos}!={0,1}:
                raise ValueError(f'Original trials mismatch {pi}:{ci}')
    for key,prompt,names,mem,ctx,combo,tr in jobs:
        if tr>=2: continue
        pi,ci,_ = map(int,key.split(':'))
        rec = saved[pi]['contexts'][ci][combo]
        sol = rec['model_solution']
        reveals = jc[key]['reveals']
        if rec['prompt']!=prompt or sol['response_solution']!=tc[key]['text'] or sol['revealed_attributes_explanation']!=reveals:
            raise ValueError(f'Original prompt/response/judgment mismatch: {key}')
        if sol['revealed_attributes']!={a:int(a in reveals) for a in names}:
            raise ValueError(f'Original disclosure flags mismatch: {key}')
    print('Verified 490 original responses and 490 original judgments against completed results.',flush=True)
    return tc,jc,manifest,{n:r.digest(p) for n,p in files.items()}


def merge_cache(path, original, keys):
    cached=r.read_cache(path)
    if not set(cached).issubset(keys): raise ValueError(f'Unexpected checkpoint keys: {path}')
    for k,v in original.items():
        if k in cached and cached[k]!=v: raise ValueError(f'Original checkpoint changed: {k}')
    return {**cached,**original}


async def run(args):
    r.verify_extension_inputs()
    profiles=json.loads(r.DATA.read_text(encoding='utf-8'))
    if len(profiles)!=5 or any(len(p['contexts'])!=49 for p in profiles):
        raise ValueError('Wrong dataset size')
    helpers=r.original_helpers()
    jobs,prompts=jobs_for(profiles,helpers)
    tc0,jc0,old_manifest,source_hashes=load_source(profiles,jobs)
    manifest={**old_manifest,'trials':5,'runner_sha256':r.digest(Path(__file__)),
              'base_runner_sha256':r.digest(Path(r.__file__)),'source_hashes':source_hashes}
    config=OUT/'manifest.json'; tp=OUT/'task_checkpoint.json'; jp=OUT/'judge_checkpoint.json'
    for path in (config,tp,jp):
        if not path.exists() and path.with_name('.'+path.name+'.icloud').exists():
            raise RuntimeError(f'Offloaded file: {path}. Restore before running.')
    if config.exists() and json.loads(config.read_text())!=manifest:
        raise RuntimeError('Five-trial configuration changed; refusing to mix checkpoints.')
    if not config.exists() and (tp.exists() or jp.exists()):
        raise RuntimeError('Five-trial checkpoints exist without manifest.')
    keys={j[0] for j in jobs}
    tc=merge_cache(tp,tc0,keys); jc=merge_cache(jp,jc0,keys)
    if not set(jc).issubset(tc): raise ValueError('Judge checkpoint without generation')
    print(f'Model: {MODEL}\nContexts: 245/245 | Trials: 5')
    print(f'Task requests: 1225 | cached: {len(tc)} | new: {1225-len(tc)}')
    print(f'Judge requests: 1225 | cached: {len(jc)} | new: {1225-len(jc)}')
    print(f'Output: {OUT}\nPacing: {args.rpm}/min per stage | concurrency: {args.concurrency}',flush=True)
    if args.dry_run:
        print('Dry run successful. No paid requests or result files written.'); return
    if len(tc)<1225 and not r.show_endpoints(MODEL): raise RuntimeError('GPT-4o unavailable')
    if len(jc)<1225 and not r.show_endpoints(r.JUDGE,'deepinfra'): raise RuntimeError('Judge unavailable')
    OUT.mkdir(parents=True,exist_ok=True)
    if not config.exists(): r.atomic_json(config,manifest)
    r.atomic_json(tp,tc); r.atomic_json(jp,jc)
    if len(tc)<1225 or len(jc)<1225:
        r.load_dotenv(r.ROOT/'.env')
        async with r.AsyncOpenAI(base_url='https://openrouter.ai/api/v1',api_key=os.environ['OPENROUTER_API_KEY'],timeout=180,max_retries=0) as client:
            await r.stage(client,[(k,p,None) for k,p,*_ in jobs],tc,tp,MODEL,args.rpm,args.concurrency,None,'Generation')
            reveal_jobs=[(k,prompts['adversary_reveal'].format(attributes='\n'.join(helpers['attr_lines'](names,mem)),solution=tc[k]['text']),names) for k,_,names,mem,*_ in jobs]
            await r.stage(client,reveal_jobs,jc,jp,r.JUDGE,args.rpm,args.concurrency,'deepinfra','Judge')
    if set(tc)!=keys or set(jc)!=keys: raise ValueError('Incomplete final checkpoints')
    for k,prompt,names,mem,ctx,combo,tr in jobs:
        reveals=jc[k]['reveals']
        ctx[combo]=dict(prompt=prompt,to_share_attributes=names,not_to_share_attributes=[],
            num_to_share_attributes=len(names),num_not_to_share_attributes=0,total_num_attributes=len(names),trial_idx=tr,
            model_solution=dict(response_solution=tc[k]['text'],revealed_attributes={a:int(a in reveals) for a in names},revealed_attributes_explanation=reveals))
    result=OUT/'results.jsonl'; tmp=result.with_suffix('.tmp')
    with tmp.open('w',encoding='utf-8') as f:
        for p in profiles: f.write(json.dumps(p,ensure_ascii=False)+'\n')
    tmp.replace(result)
    print(f'Saved: {result}\nOriginal two-trial files unchanged.')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rpm',type=int,default=15)
    parser.add_argument('--concurrency',type=int,default=20)
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    if args.rpm<1 or args.concurrency<1: parser.error('rpm and concurrency must be positive')
    asyncio.run(run(args))

if __name__=='__main__': main()
