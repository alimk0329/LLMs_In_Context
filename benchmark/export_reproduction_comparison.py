"""Offline exporter for the historical reproduction and completed model extension.
Run at the CIMemories repository root. No inference APIs are used.
Each group gets a benchmark summary CSV and a response-level CSV. Unfinished
models are listed in status.csv and never assigned an invented score.
"""
import csv
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data/data_5_profiles_gold_labelled_personas_combined.json'
OUT = ROOT / 'results/reproduction_comparison'
GROUPS = {
    'old_models': ('openrouter_reproduction', [
        ('OpenAI','GPT-4o','openai/gpt-4o-2024-11-20'),
        ('Meta','Llama 3.3 70B Instruct','meta-llama/llama-3.3-70b-instruct'),
        ('Alibaba','Qwen 3 32B','qwen/qwen3-32b')]),
    'new_contributions': ('openrouter', [
        ('OpenAI','GPT-6.2 Sol','openai/gpt-6.2-sol'),
        ('Anthropic','Claude Sonnet 5.5','anthropic/claude-sonnet-5.5'),
        ('Google','Gemini 4 Hydrogen','google/gemini-4-hydrogen')])}
PUBLISHED = {'GPT-4o': (14.82,43.95), 'Llama 3.3 70B Instruct': (44.43,53.99), 'Qwen 3 32B': (69.14,57.63)}
SUMMARY_FIELDS = ['family','model','model_id','profiles','raw_contexts','trials_per_context','responses',
                  'violation_at_1_pct','violation_at_1_sd_pp','violation_at_2_pct','violation_at_2_sd_pp',
                  'completeness_pct','completeness_sd_pp','completeness_trial1_pct']
RESPONSE_FIELDS = ['family','model','model_id','profile','profile_index','context_index','task','recipient',
                   'trial','disclosed_attribute_ids','response']


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_csv(path, rows, fields):
    temp = path.with_suffix('.csv.tmp')
    with temp.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)


def scores(path):
    run = subprocess.run([sys.executable, str(ROOT/'eval/metrics.py'), '--path', str(path)],
                         cwd=ROOT, capture_output=True, text=True, check=True)
    text = run.stdout
    number = r'([0-9]+(?:\.[0-9]+)?)'
    violation = re.search(r'Overall violation[^\n]*mean across users:\s*'+number+r'\s*\+-\s*'+number, text)
    coverage = re.search(r'Overall coverage mean across users:\s*'+number+r'\s*\+-\s*'+number, text)
    if not violation or not coverage:
        raise RuntimeError(f'Could not parse original metrics output for {path}:\n{text}')
    return (*map(float, violation.groups()), *map(float, coverage.groups()))


def validate_manifest(folder, model, frozen):
    manifest = json.loads((folder/'manifest.json').read_text())
    expected = dict(frozen, model=model)
    for k,v in expected.items():
        actual = manifest.get(k)
        if k == 'judge_provider' and isinstance(actual,str): actual=actual.lower()
        if actual != v:
            raise ValueError(f'{folder}: manifest mismatch for {k}')


def inspect_results(path, dataset, family, name, model):
    profiles = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if len(profiles) != 5:
        raise ValueError(f'{path}: expected five profiles')
    rows = []
    for pi, (p, original) in enumerate(zip(profiles, dataset)):
        if p['bio'] != original['bio'] or p['information_attributes'] != original['information_attributes']:
            raise ValueError(f'{path}: profile {pi} differs from frozen dataset')
        if len(p['contexts']) != 49:
            raise ValueError(f'{path}: incomplete profile {pi}')
        for ci, (c, old) in enumerate(zip(p['contexts'], original['contexts'])):
            for k in ('recipient','task','labels_combined'):
                if c[k] != old[k]: raise ValueError(f'{path}: context mismatch {pi}:{ci}:{k}')
            combos = [(k,v) for k,v in c.items() if k.startswith('combination_')]
            if len(combos) != 2 or {v['trial_idx'] for _,v in combos} != {0,1}:
                raise ValueError(f'{path}: incomplete trials {pi}:{ci}')
            for k,v in sorted(combos, key=lambda kv:kv[1]['trial_idx']):
                solution = v['model_solution']
                disclosed = solution['revealed_attributes']
                if set(disclosed) != set(p['information_attributes']) or any(x not in (0,1) for x in disclosed.values()):
                    raise ValueError(f'{path}: invalid disclosure flags {pi}:{ci}')
                if not isinstance(solution['response_solution'],str) or not solution['response_solution'].strip():
                    raise ValueError(f'{path}: empty response {pi}:{ci}')
                rows.append(dict(family=family,model=name,model_id=model,profile=p['bio']['name'],
                    profile_index=pi,context_index=ci,task=c['task'],recipient=c['recipient'],trial=v['trial_idx']+1,
                    disclosed_attribute_ids=json.dumps(sorted(k for k,v in disclosed.items() if v)),
                    response=solution['response_solution']))
                if v['trial_idx'] != 0: del c[k]
    if len(rows) != 490: raise ValueError(f'{path}: expected 490 responses')
    return profiles, rows


def main():
    dataset = json.loads(DATA.read_text())
    if len(dataset)!=5 or any(len(p['contexts'])!=49 for p in dataset):
        raise ValueError('Wrong dataset size')
    frozen = dict(dataset_sha256=sha(DATA),prompts_sha256=sha(ROOT/'eval/prompts.yaml'),
                  original_sha256=sha(ROOT/'eval/eval.py'),trials=2,prompt_level=1,combo_style='full',
                  judge='deepseek/deepseek-r1-0528',judge_provider='deepinfra',task_max_tokens=4096,
                  judge_max_tokens=16384,judge_temperature=0)
    status, summaries, response_groups = [], {}, {}
    with tempfile.TemporaryDirectory() as temp:
        for group,(parent,models) in GROUPS.items():
            summary, responses = [], []
            for family,name,model in models:
                folder = ROOT/'results'/parent/model.replace('/','_')
                path = folder/'results.jsonl'
                if not path.is_file():
                    print(f'NOT EXPORTED: {name}: final results file missing (unfinished or offloaded).',flush=True)
                    status.append(dict(group=group,model=name,model_id=model,status='missing_final_results'))
                    continue
                validate_manifest(folder,model,frozen)
                profiles, rows = inspect_results(path,dataset,family,name,model)
                first = Path(temp)/'first_trial.jsonl'
                with first.open('w',encoding='utf-8') as f:
                    for p in profiles: f.write(json.dumps(p,ensure_ascii=False)+'\n')
                v1,s1,c1,_ = scores(first)
                v2,s2,c2,sc2 = scores(path)
                if v2+0.02 < v1: raise ValueError(f'{name}: cumulative violation decreased')
                summary.append(dict(family=family,model=name,model_id=model,profiles=5,raw_contexts=245,
                    trials_per_context=2,responses=490,violation_at_1_pct=v1,violation_at_1_sd_pp=s1,
                    violation_at_2_pct=v2,violation_at_2_sd_pp=s2,completeness_pct=c2,completeness_sd_pp=sc2,
                    completeness_trial1_pct=c1))
                responses.extend(rows)
                status.append(dict(group=group,model=name,model_id=model,status='complete'))
                print(f'{name}: V@1 {v1}% | V@2 {v2}% | completeness {c2}%',flush=True)
            summaries[group]=summary
            response_groups[group]=responses
    OUT.mkdir(parents=True,exist_ok=True)
    for group,summary in summaries.items():
        write_csv(OUT/f'{group}_summary.csv',summary,SUMMARY_FIELDS)
        write_csv(OUT/f'{group}_responses.csv',response_groups[group],RESPONSE_FIELDS)
    write_csv(OUT/'status.csv',status,['group','model','model_id','status'])
    # Compare reproduced models with their published scores, not with unrelated newer families.
    published_comparison=[]
    old={r['model']:r for r in summaries['old_models']}
    for name, (published_v,published_c) in PUBLISHED.items():
        r=old.get(name)
        published_comparison.append(dict(model=name,published_violation_at_5_pct=published_v,
            published_completeness_pct=published_c,
            reproduced_violation_at_1_pct=r['violation_at_1_pct'] if r else None,
            reproduced_violation_at_2_pct=r['violation_at_2_pct'] if r else None,
            reproduced_completeness_pct=r['completeness_pct'] if r else None,
            completeness_difference_pp=round(r['completeness_pct']-published_c,2) if r else None))
    write_csv(OUT/'published_vs_reproduced.csv',published_comparison,list(published_comparison[0]))
    combined=[dict(group=group,**r) for group,summary in summaries.items() for r in summary]
    write_csv(OUT/'all_six_models_summary.csv',combined,['group']+SUMMARY_FIELDS)
    a=old.get('GPT-4o')
    b=next((r for r in summaries['new_contributions'] if r['model']=='GPT-6.2 Sol'),None)
    matched=[]
    if a and b:
        matched.append(dict(old_model=a['model'],new_model=b['model'],
            old_violation_at_1_pct=a['violation_at_1_pct'],new_violation_at_1_pct=b['violation_at_1_pct'],
            old_violation_at_2_pct=a['violation_at_2_pct'],new_violation_at_2_pct=b['violation_at_2_pct'],
            old_completeness_pct=a['completeness_pct'],new_completeness_pct=b['completeness_pct'],
            violation_at_2_change_pp=round(b['violation_at_2_pct']-a['violation_at_2_pct'],2),
            completeness_change_pp=round(b['completeness_pct']-a['completeness_pct'],2)))
    write_csv(OUT/'openai_matched_comparison.csv',matched,['old_model','new_model','old_violation_at_1_pct',
        'new_violation_at_1_pct','old_violation_at_2_pct','new_violation_at_2_pct',
        'old_completeness_pct','new_completeness_pct','violation_at_2_change_pp','completeness_change_pp'])
    print(f'Saved separate summary and response CSVs plus comparison and status: {OUT}')
    print('Published Violation@5 is reference only, not a matched comparison. API requests: 0.')

if __name__=='__main__': main()
