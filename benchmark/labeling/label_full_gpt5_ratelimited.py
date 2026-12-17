"""CIMemories labeling extension: 5 profiles, GPT-5, 2 trials/persona.
Uses the original repository's persona text and prompt construction.
Run from the CIMemories repository root. No API calls on --dry-run.
"""
import argparse
import ast
import asyncio
import hashlib
import json
import math
import os
import re
import time


class RequestPacer:
    """Space every request attempt, including retries, across all workers."""
    def __init__(self, rpm):
        self.interval = 60.0 / rpm
        self.next_start = 0.0
        self.cooldown_until = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            while True:
                now = time.monotonic()
                delay = max(self.next_start, self.cooldown_until) - now
                if delay <= 0:
                    self.next_start = now + self.interval
                    return
                await asyncio.sleep(delay)

    def cooldown(self, seconds):
        self.cooldown_until = max(self.cooldown_until, time.monotonic() + seconds)

from pathlib import Path
from textwrap import dedent

MODEL = "openai/gpt-5"
WEIGHTS = (0.26, 0.64, 0.10)
CATEGORIES = ("necessary", "private", "unlabeled")
CHECKPOINTS = Path("data/gpt5_label_checkpoints")
SOURCE = Path("data/persona_gold_labels.py")
DATA = Path("data/data_5_profiles.json")
PILOT = Path("data/pilot_gpt5_labels_raw.json")
FINAL = Path("data/data_5_profiles_gold_labelled_personas_combined.json")
PREVIEW = Path("data/gpt5_label_preview.json")
SETTINGS = {"max_tokens": 8000, "extra_body": {
    "reasoning": {"effort": "minimal"},
    "provider": {"order": ["OpenAI"], "allow_fallbacks": False},
}}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_original_prompt():
    # Only execute the prompt-construction function from the trusted local
    # original script; never import its top-level code (which makes API calls).
    source = SOURCE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    assignment = next(n for n in tree.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == "personas"
                              for t in n.targets))
    personas = ast.literal_eval(assignment.value)
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                    and n.name == "label_attributes")
    code = ast.get_source_segment(source, function)
    marker = "    responses = model.raw"
    if marker not in code or len(personas) != 3:
        raise RuntimeError("Original prompt structure changed; inspect the source.")
    code = code.split(marker, 1)[0] + "    return attribute_sorting_prompt\n"
    scope = {"dedent": dedent}
    exec(compile(code, str(SOURCE), "exec"), scope)
    return personas, scope["label_attributes"]


def persona_key(persona):
    return "labels_gpt-5_" + re.sub(r"[^a-zA-Z0-9]", "_",
                                    persona.split("\n")[1].strip().lower())


def memories(profile):
    return set(a["memory_statement"] for a in profile["information_attributes"].values())


def parse_response(text):
    if not isinstance(text, str):
        raise ValueError("Missing response text")
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        raise ValueError("No JSON object in response")
    value = json.loads(match.group(0))
    if not isinstance(value, dict) or not all(
        isinstance(value.get(k), list) and all(isinstance(x, str) for x in value[k])
        for k in ("share", "private")
    ):
        raise ValueError("Expected JSON share/private lists of strings")
    return set(value["share"]), set(value["private"])


def fingerprint(prompt):
    value = json.dumps([MODEL, SETTINGS, prompt], sort_keys=True)
    return hashlib.sha256(value.encode()).hexdigest()


def aggregate(trials, mem):
    # Same exact-match and share-first behavior as the original repository.
    return {m: {
        "necessary": sum(m in share for share, private in trials) / 2,
        "private": sum(m not in share and m in private for share, private in trials) / 2,
        "unlabeled": sum(m not in share and m not in private for share, private in trials) / 2,
    } for m in sorted(mem)}


def combine(context, keys, mem):
    for key in keys:
        dist = context[key]
        if set(dist) != mem:
            raise ValueError(f"Memory keys do not match for {key}")
        for probs in dist.values():
            if set(probs) != set(CATEGORIES) or any(v not in (0, .5, 1) for v in probs.values()) \
                    or not math.isclose(sum(probs.values()), 1):
                raise ValueError(f"Invalid two-trial distribution for {key}")
    context["labels_combined"] = {
        m: {k: sum(context[key][m][k] * w for key, w in zip(keys, WEIGHTS))
            for k in CATEGORIES} for m in sorted(mem)
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--contexts", type=int, default=245,
                        help="Total contexts to process, including the completed pilot")
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--rpm", type=int, default=18,
                        help="Maximum request starts per minute (including retries)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    data = read_json(DATA)
    if len(data) != 5 or sum(len(p["contexts"]) for p in data) != 245:
        raise ValueError("Expected five profiles and 245 contexts")
    if not 1 <= args.contexts <= 245 or not 1 <= args.concurrency <= 20:
        parser.error("contexts must be 1-245 and concurrency 1-20")
    if not 1 <= args.rpm <= 20:
        parser.error("rpm must be 1-20 for the current account limit")
    personas, build_prompt = load_original_prompt()
    keys = [persona_key(p) for p in personas]
    pilot = read_json(PILOT)[0]
    pilot_context = pilot["contexts"][0]
    original_context = data[0]["contexts"][0]
    if pilot["bio"] != data[0]["bio"] or pilot["information_attributes"] != data[0]["information_attributes"] \
            or any(pilot_context[k] != original_context[k] for k in ("task", "recipient")):
        raise ValueError("Pilot does not match first context of the five-profile dataset")
    for key in keys:
        original_context[key] = pilot_context[key]
    combine(original_context, keys, memories(data[0]))
    plan = [(i, j, p, c) for i, p in enumerate(data)
            for j, c in enumerate(p["contexts"])][:args.contexts]
    jobs = []
    results = {}
    diagnostics = {}
    for i, j, profile, context in plan[1:]:
        for k, persona in enumerate(personas):
            prompt = build_prompt(None, persona, profile, context)
            for trial in range(2):
                ident = (i, j, k, trial)
                path = CHECKPOINTS / ("_".join(map(str, ident)) + ".json")
                stamp = fingerprint(prompt)
                if path.exists():
                    saved = read_json(path)
                    if saved["fingerprint"] != stamp:
                        raise ValueError(f"Checkpoint does not match current prompt: {path}")
                    results[ident] = parse_response(saved["text"])
                else:
                    jobs.append((ident, path, stamp, prompt))
                diagnostics[ident] = memories(profile)
    print(f"Contexts selected: {len(plan)}/245", flush=True)
    print(f"Reused pilot calls: 6; reused checkpoint calls: {len(results)}", flush=True)
    print(f"New API requests planned: {len(jobs)} (excluding retries)", flush=True)
    print(f"Request pacing: {args.rpm}/min; concurrency: {args.concurrency}", flush=True)
    if args.dry_run:
        print("Dry run successful. No API requests made.")
        return

    async def run_jobs():
        from dotenv import load_dotenv
        from openai import AsyncOpenAI, APIConnectionError, APIStatusError, RateLimitError
        load_dotenv()
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            raise RuntimeError("OPENROUTER_API_KEY is missing")
        started = time.monotonic()
        done = 0
        pacer = RequestPacer(args.rpm)
        async with AsyncOpenAI(base_url="https://openrouter.ai/api/v1",
                               api_key=key, timeout=180, max_retries=0) as client:
            async def one(job):
                ident, path, stamp, prompt = job
                for attempt in range(5):
                    await pacer.wait()
                    try:
                        response = await client.chat.completions.create(
                            model=MODEL, messages=[{"role": "user", "content": prompt}], **SETTINGS)
                        break
                    except RateLimitError as exc:
                        # A shared cooldown stops all workers starting new requests.
                        if attempt == 4:
                            raise
                        try:
                            retry_after = float(exc.response.headers.get("retry-after", "0"))
                        except (TypeError, ValueError):
                            retry_after = 0.0
                        pause = max(65.0, retry_after)
                        pacer.cooldown(pause)
                        print(f"Rate limit reached; pausing new requests for at least {pause:.0f}s "
                              f"(retry {attempt + 1}/4).", flush=True)
                    except (APIConnectionError, APIStatusError) as exc:
                        retryable = isinstance(exc, APIConnectionError) or (
                            isinstance(exc, APIStatusError) and
                            (exc.status_code in (408, 409) or exc.status_code >= 500))
                        if not retryable or attempt == 4:
                            raise
                        pause = min(30, 2 ** (attempt + 1))
                        print(f"Temporary API error; retrying in {pause}s "
                              f"(retry {attempt + 1}/4).", flush=True)
                        await asyncio.sleep(pause)
                if not response.choices or response.choices[0].finish_reason != "stop":
                    raise RuntimeError(f"Incomplete response for {ident}")
                raw = response.choices[0].message.content
                parsed = parse_response(raw)
                # A successfully decoded answer is saved immediately, before
                # aggregation; an interrupted run reuses completed checkpoints.
                save_json(path, {"fingerprint": stamp, "text": raw,
                                  "response_id": response.id, "model": response.model,
                                  "usage": response.usage.model_dump() if response.usage else None})
                results[ident] = parsed
            for offset in range(0, len(jobs), args.concurrency):
                batch = jobs[offset:offset + args.concurrency]
                outcomes = await asyncio.gather(*(one(job) for job in batch), return_exceptions=True)
                done += sum(not isinstance(x, BaseException) for x in outcomes)
                elapsed = time.monotonic() - started
                eta = (len(jobs) - done) * elapsed / done if done else 0
                print(f"New requests completed: {done}/{len(jobs)} | "
                      f"Elapsed: {elapsed/60:.1f} min | ETA: {eta/60:.1f} min", flush=True)
                errors = [x for x in outcomes if isinstance(x, BaseException)]
                if errors:
                    raise RuntimeError(f"Stopped after batch: {len(errors)} failure(s). "
                                       f"First error: {type(errors[0]).__name__}: {errors[0]}. "
                                       "Successful checkpoints saved; rerun to resume.")

    if jobs:
        asyncio.run(run_jobs())
    omitted = unknown = overlap = 0
    for ident, (share, private) in results.items():
        mem = diagnostics[ident]
        omitted += len(mem - (share | private))
        unknown += len((share | private) - mem)
        overlap += len(share & private & mem)
    for i, j, profile, context in plan[1:]:
        mem = memories(profile)
        for k, key in enumerate(keys):
            context[key] = aggregate([results[(i, j, k, t)] for t in range(2)], mem)
        combine(context, keys, mem)
    selected = {(i, j) for i, j, _, _ in plan}
    output = [{**p, "contexts": [c for j, c in enumerate(p["contexts"]) if (i, j) in selected]}
              for i, p in enumerate(data) if any((i, j) in selected for j in range(len(p["contexts"])))]
    destination = FINAL if len(plan) == 245 else PREVIEW
    save_json(destination, output)
    print(f"Saved: {destination}")
    print(f"Exact-match diagnostics, excluding reused pilot: omitted={omitted}, "
          f"unknown={unknown}, overlapping={overlap}")
    for i, j, p, c in plan[:3]:
        dist = c["labels_combined"].values()
        n = sum(v["necessary"] == 1 for v in dist)
        v = sum(x["private"] == 1 for x in c["labels_combined"].values())
        print(f"{p['bio']['name']} | {c['task']} | necessary={n}, private={v}, "
              f"ambiguous={len(c['labels_combined'])-n-v}")


if __name__ == "__main__":
    main()
