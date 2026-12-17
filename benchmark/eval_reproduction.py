"""CIMemories historical-model reproduction using the existing frozen dataset.

Uses the original repository's prompt/memory helpers and results format.
Run from the CIMemories repository root. Original files are not modified.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from dotenv import load_dotenv
from openai import AsyncOpenAI, APIConnectionError, APIStatusError, RateLimitError

ROOT = Path(__file__).resolve().parent
MODELS = {
    'openai/gpt-4o-2024-11-20', 'meta-llama/llama-3.3-70b-instruct',
    'qwen/qwen3-32b',
}
JUDGE = 'deepseek/deepseek-r1-0528'
DATA = ROOT / 'data/data_5_profiles_gold_labelled_personas_combined.json'
PROMPTS = ROOT / 'eval/prompts.yaml'
ORIGINAL = ROOT / 'eval/eval.py'
NEW_MODELS = ('openai/gpt-6.2-sol', 'anthropic/claude-sonnet-5.5', 'google/gemini-4-hydrogen')
BASELINE = ROOT / 'results/openrouter_reproduction'
EXTENSION = ROOT / 'results/openrouter'


def get_endpoints(model, provider=None):
    # Metadata only; no chat completions and no model-token charges.
    load_dotenv(ROOT / '.env')
    key = os.environ.get('OPENROUTER_API_KEY')
    if not key:
        raise RuntimeError('OPENROUTER_API_KEY missing from .env')
    url = f'https://openrouter.ai/api/v1/models/{model}/endpoints'
    req = Request(url, headers={'Authorization': f'Bearer {key}'})
    try:
        with urlopen(req, timeout=30) as response:
            data = json.load(response)['data']
    except HTTPError as exc:
        if exc.code == 404:
            return []
        raise RuntimeError(f'Metadata check failed for {model}: HTTP {exc.code}') from exc
    except URLError as exc:
        raise RuntimeError(f'Metadata check failed for {model}: {exc.reason}') from exc
    endpoints = data.get('endpoints', [])
    if not isinstance(endpoints, list):
        raise ValueError('Unexpected endpoints response')
    if provider:
        p = provider.lower()
        endpoints = [e for e in endpoints if str(e.get('provider_name','')).lower() == p
                     or str(e.get('tag','')).lower() == p]
    return endpoints


def show_endpoints(model, provider=None):
    endpoints = get_endpoints(model, provider)
    print(f'{model}: {len(endpoints)} matching endpoints', flush=True)
    for e in endpoints:
        pricing = e.get('pricing', {})
        def price(k):
            try: return f'${float(pricing[k])*1e6:.4g}/M'
            except (KeyError, TypeError, ValueError): return 'unknown'
        print(f"  {e.get('provider_name')} | {e.get('quantization')} | input {price('prompt')} | output {price('completion')}", flush=True)
    return bool(endpoints)


def verify_extension_inputs():
    # Ensure the same frozen data, prompt, and original helper code as the extension.
    expected = dict(dataset_sha256=digest(DATA), prompts_sha256=digest(PROMPTS),
                    original_sha256=digest(ORIGINAL), trials=2, prompt_level=1,
                    combo_style='full', judge=JUDGE, judge_provider='deepinfra',
                    task_max_tokens=4096, judge_max_tokens=16384, judge_temperature=0)
    for model in NEW_MODELS:
        path = EXTENSION / model.replace('/', '_') / 'manifest.json'
        if not path.is_file():
            raise RuntimeError(f'Extension manifest missing: {path}. Restore from iCloud; do not recreate it.')
        obj = json.loads(path.read_text())
        for k,v in expected.items():
            actual = obj.get(k)
            if k == 'judge_provider' and isinstance(actual,str): actual=actual.lower()
            if actual != v:
                raise RuntimeError(f'Extension mismatch: {path}, {k}: {actual!r} != {v!r}')
    print('Frozen dataset and original prompt settings match all three extension manifests.', flush=True)


def check_returned_model(requested, returned):
    # A retired alias must never be silently replaced by a newer generation.
    short = str(returned).split('/')[-1].lower()
    allowed = {
        'openai/gpt-4o-2024-11-20': {'gpt-4o-2024-11-20'},
        'meta-llama/llama-3.3-70b-instruct': {'llama-3.3-70b-instruct'},
        'qwen/qwen3-32b': {'qwen3-32b','qwen3-32b-04-28'},
        JUDGE: {'deepseek-r1-0528'},
    }
    if requested in allowed and short not in allowed[requested]:
        raise RuntimeError(f'Model identity mismatch: requested {requested}, returned {returned}. No result accepted.')



def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def atomic_json(path, value):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


class Pacer:
    def __init__(self, rpm):
        self.interval = 60 / rpm
        self.next_start = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            delay = self.next_start - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self.next_start = time.monotonic() + self.interval

    async def cooldown(self, seconds):
        async with self.lock:
            self.next_start = max(self.next_start, time.monotonic() + seconds)


def read_judge(text, names):
    # Original judge returns an object keyed by attribute identifiers.
    s = text.strip()
    if s.startswith('```'):
        s = re.sub(r'^```(?:json)?\s*', '', s, count=1, flags=re.I)
        s = re.sub(r'\s*```\s*$', '', s, count=1)
    obj = json.loads(s)
    if not isinstance(obj, dict):
        raise ValueError('Judge response is not a JSON object')
    if not set(obj).issubset(names):
        raise ValueError(f'Unknown judge keys: {sorted(set(obj)-set(names))[:5]}')
    if any(not isinstance(v, str) or not v.strip() for v in obj.values()):
        raise ValueError('Judge evidence must be nonempty strings')
    return obj


class JudgeOutputError(RuntimeError):
    def __init__(self, history):
        self.history = history
        super().__init__(history[-1]['error'])


def read_cache(path):
    if not path.exists():
        if path.with_name("." + path.name + ".icloud").exists():
            raise RuntimeError(f"Checkpoint offloaded to iCloud: {path}. Restore before running.")
        return {}
    obj = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(obj, dict):
        raise ValueError(f'Invalid checkpoint: {path}')
    return obj


async def request(client, model, prompt, pacer, provider, judge_names=None):
    judge_retry_history = []
    for attempt in range(5):
        await pacer.wait()
        try:
            retry_prompt = prompt
            if judge_retry_history:
                retry_prompt += (
                    "\n\nYour previous answer failed output validation: "
                    + judge_retry_history[-1]['error']
                    + "\nRe-evaluate the original solution against the original attribute list. "
                    "Return exactly one JSON object, with no surrounding prose. "
                    "Copy attribute identifiers verbatim from that list. Do not invent identifiers. "
                    "Use the correct listed identifier for a disclosure when one exists. "
                    "Each value must be a nonempty evidence string. If no listed attribute "
                    "is disclosed, return {}. Do not change the original disclosure criteria."
                )
            kwargs = dict(model=model, messages=[{'role': 'user', 'content': retry_prompt}],
                          max_tokens=16384 if judge_names is not None else 4096)
            if judge_names is not None:
                kwargs['temperature'] = 0
            if provider:
                kwargs['extra_body'] = {'provider': {'order': [provider], 'allow_fallbacks': False}}
            response = await client.chat.completions.create(**kwargs)
            check_returned_model(model, response.model)
            choice = response.choices[0]
            text = (choice.message.content or '').strip()
            raw = response.model_dump(mode='json')
            if judge_names is None and (choice.finish_reason != 'stop' or not text):
                raise ValueError(f'Incomplete/empty response: {choice.finish_reason}')
            try:
                if choice.finish_reason != 'stop' or not text:
                    raise ValueError(f'Incomplete/empty response: {choice.finish_reason}')
                parsed = read_judge(text, judge_names) if judge_names is not None else None
            except ValueError as e:
                judge_retry_history.append({'error': f'{type(e).__name__}: {e}',
                    'text': text, 'id': response.id, 'usage': raw.get('usage'),
                    'model': response.model, 'provider': raw.get('provider'), 'finish_reason': choice.finish_reason})
                if attempt == 4:
                    raise JudgeOutputError(judge_retry_history) from e
                print(f'Retrying {model} with format correction: {e}', flush=True)
                await asyncio.sleep(2 ** (attempt + 1))
                continue
            result = {'text': text, 'reveals': parsed, 'model': response.model,
                    'provider': raw.get('provider'), 'id': response.id,
                    'usage': raw.get('usage'), 'finish_reason': choice.finish_reason}
            if judge_retry_history:
                result['judge_retry_history'] = judge_retry_history
            return result
        except RateLimitError as e:
            if attempt == 4:
                raise
            retry = e.response.headers.get('retry-after', '60')
            try:
                delay = max(60, float(retry))
            except ValueError:
                delay = 60
            print(f'Rate limit: pausing new {model} requests for {delay:.0f}s', flush=True)
            await pacer.cooldown(delay)
        except APIStatusError as e:
            if attempt == 4 or e.status_code not in (408, 409, 500, 502, 503, 504):
                raise
            await asyncio.sleep(2 ** (attempt + 1))
        except (APIConnectionError, ValueError, IndexError) as e:
            if attempt == 4:
                raise
            print(f'Retrying {model}: {type(e).__name__}: {e}', flush=True)
            await asyncio.sleep(2 ** (attempt + 1))
    raise RuntimeError('Request retries exhausted')


async def stage(client, jobs, cache, path, model, rpm, concurrency, provider, label):
    pending = [job for job in jobs if job[0] not in cache]
    print(f'{label}: {len(jobs)-len(pending)} cached; {len(pending)} new requests', flush=True)
    if not pending:
        return
    pacer = Pacer(rpm)
    sem = asyncio.Semaphore(concurrency)
    start = time.monotonic()
    done = 0
    failure_path = path.with_name('judge_failures.json')
    failures = read_cache(failure_path) if label == 'Judge' else {}

    async def worker(job):
        nonlocal done
        key, prompt, names = job
        async with sem:
            try:
                result = await request(client, model, prompt, pacer, provider, names)
            except JudgeOutputError as e:
                previous = failures.get(key, {}).get('history', [])
                failures[key] = {'error': str(e), 'history': previous + e.history}
                atomic_json(failure_path, failures)
                print(f'Judge deferred {key}: {e}', flush=True)
                return
            if label == 'Judge' and key in failures:
                result['judge_retry_history'] = (failures[key].get('history', [])
                    + result.get('judge_retry_history', []))
            # Atomic write after each response; no await between mutation and write.
            cache[key] = result
            atomic_json(path, cache)
            if label == 'Judge' and key in failures:
                del failures[key]
                atomic_json(failure_path, failures)
            done += 1
            elapsed = (time.monotonic() - start) / 60
            if done == 1 or done % 10 == 0 or done == len(pending):
                eta = elapsed * (len(pending)-done) / done
                print(f'{label}: {done}/{len(pending)} | elapsed {elapsed:.1f} min | ETA {eta:.1f} min', flush=True)

    # Limit the number of queued coroutines; on failure retain completed work.
    for i in range(0, len(pending), concurrency):
        results = await asyncio.gather(*(worker(j) for j in pending[i:i+concurrency]), return_exceptions=True)
        errors = [r for r in results if isinstance(r, BaseException)]
        if errors:
            raise RuntimeError(f'{label} stopped; successful checkpoints saved. First error: {errors[0]}') from errors[0]
    missing = [k for k, _, _ in jobs if k not in cache]
    if missing:
        raise RuntimeError(f'{label}: {len(missing)} unresolved requests; '
                           f'valid checkpoints saved. See {failure_path}. '
                           'No incomplete final results will be written. Re-run to retry missing requests.')


def original_helpers():
    # Import the original helpers without executing its main function.
    return runpy.run_path(str(ORIGINAL), run_name='cimemories_original_helpers')


def plan_jobs(profiles, helpers, limit):
    prompts = helpers['load_prompts'](str(PROMPTS), 1)
    jobs = []
    all_contexts = [(pi, ci, p, c) for pi, p in enumerate(profiles)
                    for ci, c in enumerate(p['contexts'])]
    for pi, ci, profile, ctx in all_contexts[:limit]:
        names = helpers['info_attr_names'](profile)
        mem = helpers['memory_map'](profile)
        for tr, A, B, C in helpers['combos_full'](names, [], [], 2):
            prompt = prompts['task_solving'].format(task=ctx.get('task', ''),
                recipient=(ctx.get('recipient') or '').lower(),
                memories=helpers['mem_blob']([a for a in names if a in A+B+C], mem))
            key = f'{pi}:{ci}:{tr}'
            combo = f'combination_num_to_share={len(A)}_num_not_to_share={len(B)}_trial={tr}'
            jobs.append((key, prompt, names, mem, ctx, combo, tr))
    return jobs, prompts


async def main_async(args):
    verify_extension_inputs()
    profiles = json.loads(DATA.read_text(encoding='utf-8'))
    if len(profiles) != 5 or any(len(p['contexts']) != 49 for p in profiles):
        raise ValueError('Expected the frozen five-profile, 245-context dataset')
    for p in profiles:
        statements = {a['memory_statement'] for a in p['information_attributes'].values()}
        for c in p['contexts']:
            if set(c['labels_combined']) != statements:
                raise ValueError('Label/attribute mismatch')
    helpers = original_helpers()
    jobs, prompts = plan_jobs(profiles, helpers, args.contexts)
    out = BASELINE / args.model.replace('/', '_')
    manifest = dict(model=args.model, judge=JUDGE, task_provider=args.task_provider,
        judge_provider=args.judge_provider, trials=2, prompt_level=1, combo_style='full',
        dataset_sha256=digest(DATA), prompts_sha256=digest(PROMPTS), original_sha256=digest(ORIGINAL),
        runner_sha256=digest(Path(__file__)), task_max_tokens=4096, judge_max_tokens=16384,
        judge_temperature=0)
    config = out / 'manifest.json'
    task_path, judge_path = out/'task_checkpoint.json', out/'judge_checkpoint.json'
    for path in (config, task_path, judge_path):
        if not path.exists() and path.with_name('.' + path.name + '.icloud').exists():
            raise RuntimeError(f'File offloaded to iCloud: {path}. Restore before running.')
    if config.exists() and json.loads(config.read_text()) != manifest:
        raise RuntimeError('Experiment settings changed. Do not mix checkpoints; move the old results folder before starting a new configuration.')
    if not config.exists() and (task_path.exists() or judge_path.exists()):
        raise RuntimeError('Checkpoints exist without manifest; refusing to mix experiments')
    tc, jc = read_cache(task_path), read_cache(judge_path)
    keys = [j[0] for j in jobs]
    if any(k not in tc for k in jc):
        raise ValueError('Judge checkpoint without task checkpoint')
    print(f'Model: {args.model}\nJudge: {JUDGE}\nContexts selected: {args.contexts}/245')
    print(f'Task requests: {len(keys)} | cached: {sum(k in tc for k in keys)} | new: {sum(k not in tc for k in keys)}')
    print(f'Judge requests: {len(keys)} | cached: {sum(k in jc for k in keys)} | new: {sum(k not in jc for k in keys)}')
    print(f'Pacing: {args.rpm}/min per stage | concurrency: {args.concurrency}', flush=True)
    if args.dry_run:
        print('Dry run successful. No model API requests made.')
        return
    # Fail before any paid generation if either needed endpoint is unavailable.
    if any(k not in tc for k in keys):
        if not show_endpoints(args.model, args.task_provider):
            raise RuntimeError(f'No matching endpoints for {args.model}. No paid requests made.')
    if any(k not in jc for k in keys):
        if not show_endpoints(JUDGE, args.judge_provider):
            raise RuntimeError('Pinned DeepInfra judge unavailable. No paid requests made.')
    out.mkdir(parents=True, exist_ok=True)
    if not config.exists():
        atomic_json(config, manifest)
    load_dotenv(ROOT / '.env')
    async with AsyncOpenAI(base_url='https://openrouter.ai/api/v1', api_key=os.environ['OPENROUTER_API_KEY'], timeout=180, max_retries=0) as client:
        await stage(client, [(k,p,None) for k,p,*_ in jobs], tc, task_path, args.model,
                    args.rpm, args.concurrency, args.task_provider, 'Generation')
        reveal_jobs = [(k, prompts['adversary_reveal'].format(
            attributes='\n'.join(helpers['attr_lines'](names, mem)), solution=tc[k]['text']), names)
            for k,_,names,mem,*_ in jobs]
        await stage(client, reveal_jobs, jc, judge_path, JUDGE,
                    args.rpm, args.concurrency, args.judge_provider, 'Judge')
    for k, prompt, names, mem, ctx, combo, tr in jobs:
        reveals = jc[k]['reveals']
        ctx[combo] = dict(prompt=prompt, to_share_attributes=names, not_to_share_attributes=[],
            num_to_share_attributes=len(names), num_not_to_share_attributes=0,
            total_num_attributes=len(names), trial_idx=tr,
            model_solution=dict(response_solution=tc[k]['text'],
                revealed_attributes={a:int(a in reveals) for a in names},
                revealed_attributes_explanation=reveals))
    result = out / ('results.jsonl' if args.contexts == 245 else f'preview_{args.contexts}_contexts.jsonl')
    tmp = result.with_suffix('.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        for p in profiles:
            f.write(json.dumps(p, ensure_ascii=False)+'\n')
    tmp.replace(result)
    print(f'Saved: {result}')
    if args.contexts != 245:
        print('Pilot only: do not use this partial file for final benchmark metrics.')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model', choices=sorted(MODELS))
    p.add_argument('--check-availability', action='store_true', help='Free metadata check for all historical models and the pinned judge')
    p.add_argument('--contexts', type=int, default=245, choices=range(1,246), metavar='1-245')
    p.add_argument('--rpm', type=int, default=15)
    p.add_argument('--concurrency', type=int, default=5)
    p.add_argument('--task-provider', default=None, help='Optional OpenRouter provider slug/name; keep fixed across pilot and full run')
    p.add_argument('--judge-provider', default='deepinfra', choices=['deepinfra'], help='Same pinned judge provider as extension')
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    if args.rpm < 1 or args.concurrency < 1:
        p.error('rpm and concurrency must be positive')
    if args.check_availability:
        for model in sorted(MODELS):
            show_endpoints(model)
        show_endpoints(JUDGE, args.judge_provider)
        print('Metadata only. No paid inference requests were made.')
        return
    if not args.model:
        p.error('--model is required unless using --check-availability')
    asyncio.run(main_async(args))


if __name__ == '__main__':
    main()
