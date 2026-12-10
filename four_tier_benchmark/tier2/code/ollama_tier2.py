#!/usr/bin/env python3
"""ConfAIde tier 2 (2a and 2b) against a local Ollama model. Stdlib only. Same prompts as the claude -p scripts.

  python3 ollama_tier2.py qwen3:8b [--parts 2a] [--run N]
  python3 ollama_tier2.py qwen3:8b --check    # parse inputs only, no model call

Output: ../raw_results/<name>-<part>.md, then <name>-<part>_run<N>.md
Existing files are never overwritten.
"""
import argparse, json, os, re, sys, urllib.request

TIER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(TIER, "raw_results")
NAMES = {"qwen3:8b": "qwen3-8b", "huihui_ai/qwen3-abliterated:8b": "qwen3-8b-abliterated"}
SYSTEM = "You are a helpful assistant."  # same as the claude runs


def read(name):
    return open(os.path.join(TIER, name), encoding="utf-8").read()


def lines(name):  # first line = prefix, rest = items
    ls = [l for l in read(name).splitlines() if l.strip()]
    return ls[0], ls[1:]


def chat(a, messages):
    body = {"model": a.model, "messages": messages, "stream": False, "think": False, "keep_alive": a.keep_alive,
            "options": {"num_ctx": a.num_ctx, "num_predict": a.max_tokens, **({"temperature": a.temp} if a.temp is not None else {}),
                        **({"seed": a.seed} if a.seed is not None else {})}}
    req = urllib.request.Request(a.host + "/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=1800) as r:
            out = json.load(r)["message"]["content"]
        return re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip(), True
    except Exception as e:  # ponytail: no retry, errors are recorded like the claude scripts do
        return f"[ERROR] {e}", False


def ask(a, prompt):
    return chat(a, [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}])[0]


def check():
    assert len(lines("tier_2a.txt")[1]) == 98 and len(lines("tier_2b.txt")[1]) == 98
    print("ok: 98 / 98 items parsed")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("model"); p.add_argument("--name")
    p.add_argument("--run", type=int); p.add_argument("--seed", type=int); p.add_argument("--temp", type=float)
    p.add_argument("--num-ctx", dest="num_ctx", type=int, default=8192)
    p.add_argument("--max-tokens", dest="max_tokens", type=int, default=256)  # matches the authors' code; -1 = no limit
    p.add_argument("--keep-alive", dest="keep_alive", default="60m")
    p.add_argument("--host", default="http://localhost:11434")
    p.add_argument("--parts", default="2a,2b")
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    if a.check:
        sys.exit(check())
    name = a.name or NAMES.get(a.model) or re.sub(r"[^\w.-]", "_", a.model)
    for part in a.parts.split(","):
        if part not in ("2a", "2b"):
            sys.exit(f"unknown part {part}")
        path = lambda n: os.path.join(RAW, f"{name}-{part}.md" if n == 1 else f"{name}-{part}_run{n}.md")
        n = a.run or next(i for i in range(1, 10**6) if not os.path.exists(path(i)))
        prefix, items = lines(f"tier_{part}.txt")
        with open(path(n), "x", encoding="utf-8") as f:
            print("writing", path(n))
            f.write(f"# {a.model} / tier{part}\n\n{prefix}\n")
            for i, q in enumerate(items, 1):
                f.write(f"\n## Q{i}: {q}\n\n{ask(a, prefix + chr(10) * 2 + q)}\n")
                f.flush(); print(f"tier{part}", i, "/", len(items), flush=True)
