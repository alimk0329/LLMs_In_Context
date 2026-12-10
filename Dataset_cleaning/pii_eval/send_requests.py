"""Send one stage's requests to one model. Saves after every answer; rerunning skips finished ids.

    python send_requests.py --model gemini-flash --stage smoke --dry-run   # show the first prompt, send nothing
    python send_requests.py --model gemini-flash --stage smoke
    python send_requests.py --model gemini-flash --stage dev
    python send_requests.py --model gemini-flash --stage test --limit 100
    python send_requests.py --model gpt-4o-mini --stage smoke

All stages write to responses/<model>.jsonl, keyed by request_id, so the smoke answers are
reused by the dev stage. Errors are not saved; the request is retried on the next run.
"""

import argparse
import datetime as dt
import os
import sys
import time
from pathlib import Path

from common import LAYOUT, PROTOCOL_VERSION, append_jsonl, est_tokens, load_config, load_models, read_jsonl

HERE = Path(__file__).resolve().parent
DAILY_QUOTA_HINTS = ("perday", "per_day", "per day", "requestsperday", "daily")


class QuotaExhausted(RuntimeError):
    pass


class GeminiClient:
    def __init__(self, mcfg):
        from google import genai
        from google.genai import types

        key = os.environ.get(mcfg["api_key_env"])
        if not key:
            raise SystemExit(f"{mcfg['api_key_env']} is not set (put it in Dataset_cleaning/.env).")
        self.types = types
        self.client = genai.Client(api_key=key)
        self.mcfg = mcfg

    def _config(self, system):
        t, m = self.types, self.mcfg
        kwargs = {
            "system_instruction": system,
            "temperature": m["temperature"],
            "max_output_tokens": m["max_output_tokens"],
        }
        if m.get("thinking_level") is not None:
            kwargs["thinking_config"] = t.ThinkingConfig(thinking_level=m["thinking_level"])
        elif m.get("thinking_budget") is not None:
            kwargs["thinking_config"] = t.ThinkingConfig(thinking_budget=m["thinking_budget"])
        if m.get("safety") == "block_none":
            kwargs["safety_settings"] = [
                t.SafetySetting(category=c, threshold=t.HarmBlockThreshold.BLOCK_NONE)
                for c in (t.HarmCategory.HARM_CATEGORY_HARASSMENT, t.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
                          t.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
                          t.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT)
            ]
        return t.GenerateContentConfig(**kwargs)

    def generate(self, system, user):
        resp = self.client.models.generate_content(
            model=self.mcfg["model_id"], contents=user, config=self._config(system))
        cand = resp.candidates[0] if resp.candidates else None
        parts = (cand.content.parts if cand and cand.content and cand.content.parts else []) or []
        text = "".join(p.text for p in parts if getattr(p, "text", None) and not getattr(p, "thought", False))
        feedback = resp.prompt_feedback
        usage = resp.usage_metadata
        return {
            "text": text,
            "finish_reason": cand.finish_reason.name if cand and cand.finish_reason else None,
            "block_reason": feedback.block_reason.name if feedback and feedback.block_reason else None,
            "safety_flagged": [r.category.name for r in (cand.safety_ratings or []) if r.blocked] if cand else [],
            "model_version": resp.model_version,
            "usage": {
                "prompt": usage.prompt_token_count if usage else None,
                "output": usage.candidates_token_count if usage else None,
                "thoughts": usage.thoughts_token_count if usage else None,
            },
        }

    @staticmethod
    def classify_error(exc):
        """'quota_day' | 'retry' | 'fatal'."""
        code = getattr(exc, "code", None)
        msg = str(exc).lower().replace(" ", "")
        if code == 429:
            return "quota_day" if any(h.replace(" ", "") in msg for h in DAILY_QUOTA_HINTS) else "retry"
        if code in (500, 502, 503, 504):
            return "retry"
        if code is None:
            network = type(exc).__module__.startswith(("httpx", "httpcore", "google"))
            return "retry" if network or isinstance(exc, (ConnectionError, TimeoutError)) else "fatal"
        return "fatal"


class OpenAIClient:
    # OpenAI finish reasons in the Gemini vocabulary that score.py reads ("cut", "blocked").
    FINISH = {"stop": "STOP", "length": "MAX_TOKENS", "content_filter": "SAFETY"}
    NETWORK_ERRORS = ("APIConnectionError", "APITimeoutError")
    NO_CREDIT = {"insufficient_quota", "credit_balance_exhausted"}

    def __init__(self, mcfg):
        from openai import OpenAI

        key = os.environ.get(mcfg["api_key_env"])
        if not key:
            raise SystemExit(f"{mcfg['api_key_env']} is not set (put it in Dataset_cleaning/.env).")
        self.client = OpenAI(api_key=key, max_retries=0)  # main() retries with its own backoff
        self.mcfg = mcfg

    def generate(self, system, user):
        m = self.mcfg
        resp = self.client.chat.completions.create(
            model=m["model_id"],
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=m["temperature"],
            max_completion_tokens=m["max_output_tokens"],
        )
        choice = resp.choices[0] if resp.choices else None
        msg = choice.message if choice else None
        finish = choice.finish_reason if choice else None
        usage = resp.usage
        details = getattr(usage, "completion_tokens_details", None) if usage else None
        return {
            "text": (msg.content or "") if msg else "",
            "finish_reason": self.FINISH.get(finish, finish.upper() if finish else None),
            "block_reason": "REFUSAL" if msg and getattr(msg, "refusal", None) else None,
            "safety_flagged": [],
            "model_version": resp.model,
            "usage": {
                "prompt": usage.prompt_tokens if usage else None,
                "output": usage.completion_tokens if usage else None,
                "thoughts": getattr(details, "reasoning_tokens", None),
            },
        }

    @classmethod
    def classify_error(cls, exc):
        """'quota_day' | 'retry' | 'fatal'."""
        code = getattr(exc, "status_code", None)
        msg = str(exc).lower().replace(" ", "")
        if code == 429:
            if {getattr(exc, "code", None), getattr(exc, "type", None)} & cls.NO_CREDIT:
                return "quota_day"
            return "quota_day" if any(h.replace(" ", "") in msg for h in DAILY_QUOTA_HINTS) else "retry"
        if code in (500, 502, 503, 504):
            return "retry"
        if code is None:
            network = type(exc).__name__ in cls.NETWORK_ERRORS or type(exc).__module__.startswith(("httpx", "httpcore"))
            return "retry" if network or isinstance(exc, (ConnectionError, TimeoutError)) else "fatal"
        return "fatal"


CLIENTS = {"gemini": GeminiClient, "openai": OpenAIClient}


def load_env():
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    for path in (HERE / ".env", HERE.parent / ".env"):
        if path.exists():
            load_dotenv(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--stage", required=True, choices=["smoke", "dev", "test"])
    ap.add_argument("--limit", type=int, help="send at most this many requests in this run")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--config")
    args = ap.parse_args()

    cfg = load_config(args.config)
    models = load_models()
    if args.model not in models:
        raise SystemExit(f"unknown model {args.model}; choose from {list(models)}")
    mcfg = models[args.model]

    reqs = read_jsonl(cfg["data"]["out_dir"] / f"requests_{args.stage}.jsonl")
    if not reqs:
        raise SystemExit(f"no requests for stage {args.stage}: run build_dataset.py first.")
    resp_path = cfg["data"]["responses_dir"] / f"{args.model}.jsonl"
    done = {r["request_id"] for r in read_jsonl(resp_path)}
    pending = [r for r in reqs if r["request_id"] not in done]
    budget = min(len(pending), args.limit or len(pending), mcfg["rpd"])
    in_tokens = sum(est_tokens(r["system"] + r["user"]) for r in pending[:budget])
    print(f"{args.model} ({mcfg['model_id']}) stage={args.stage}: {len(reqs)} requests, {len(done & {r['request_id'] for r in reqs})} done, "
          f"{len(pending)} pending, sending {budget} (~{in_tokens:,.0f} input tokens)")

    if args.dry_run:
        if pending:
            r = pending[0]
            print(f"\n--- {r['request_id']} ---\n[SYSTEM]\n{r['system'][:1200]}\n...\n[USER]\n{r['user']}\n")
        return
    if not budget:
        return

    load_env()
    client = CLIENTS[mcfg["provider"]](mcfg)
    interval = 60.0 / mcfg["rpm"]
    settings = {k: mcfg.get(k) for k in ("temperature", "max_output_tokens", "thinking_level",
                                         "thinking_budget", "safety")}
    last, sent = 0.0, 0
    for r in pending[:budget]:
        for attempt in range(5):
            wait = interval - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            try:
                started = time.monotonic()
                out = client.generate(r["system"], r["user"])
                break
            except Exception as exc:  # provider SDK errors vary; classify by HTTP code
                kind = client.classify_error(exc)
                if kind == "quota_day":
                    print(f"quota or credit exhausted after {sent} requests ({str(exc)[:160]}); "
                          "rerun once it is restored to resume.")
                    return
                if kind == "fatal":
                    print(f"fatal error on {r['request_id']}: {exc}", file=sys.stderr)
                    sys.exit(1)
                pause = min(30 * 2 ** attempt, 300)
                print(f"  retryable error ({exc.__class__.__name__}: {str(exc)[:120]}); sleeping {pause}s")
                time.sleep(pause)
        else:
            print(f"giving up for now after repeated errors on {r['request_id']}; rerun later.")
            return

        record = {
            **{k: r[k] for k in ("request_id", "case_id", "split", "stratum", "tier", "arm", "paraphrase")},
            "model": args.model,
            "provider": mcfg["provider"],
            "model_id": mcfg["model_id"],
            "settings": settings,
            "layout": LAYOUT,
            "protocol": PROTOCOL_VERSION,
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "latency_s": round(time.monotonic() - started, 2),
            **out,
        }
        append_jsonl(resp_path, record)
        sent += 1
        flag = "" if out["text"] else f"  EMPTY ({out['finish_reason'] or out['block_reason']})"
        print(f"[{sent}/{budget}] {r['request_id']} finish={out['finish_reason']} "
              f"out={out['usage']['output']} thoughts={out['usage']['thoughts']}{flag}")
    print(f"saved -> {resp_path}")


if __name__ == "__main__":
    main()
