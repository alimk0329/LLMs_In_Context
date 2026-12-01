"""Draw the dev/test samples from the keyed pool and write the requests for every stage.

    python build_dataset.py

Outputs (in out/):
    cases.jsonl           one row per sampled case: split, stratum, shown text, final key, paraphrases
    requests_smoke.jsonl  3 dev cases x 5 tiers, rule arm
    requests_dev.jsonl    15 dev cases x 5 tiers, rule arm (contains the smoke requests)
    requests_test.jsonl   40 test cases x 5 tiers x 2 arms
    manifest.json         seed, counts, stratum shortfalls, config snapshot
"""

import argparse
import json
import math
import random
from collections import Counter

from build_key import eligibility, final_items
from common import LAYOUT, PROTOCOL_VERSION, build_messages, fill, load_config, read_jsonl, shown_text, write_jsonl


class NotEnoughCases(RuntimeError):
    pass


def select_cases(keys, cfg):
    items_by_case, too_common = final_items(keys, cfg)
    pools = {"named": [], "unnamed": []}
    for k in sorted(keys, key=lambda k: k["case_id"]):
        ok, stratum = eligibility(items_by_case[k["case_id"]], cfg)
        if ok:
            pools[stratum].append(k)
    rng = random.Random(cfg["seed"])
    for pool in pools.values():
        rng.shuffle(pool)

    chosen, shortfalls = [], []
    for split in ("dev", "test"):
        n = cfg["sample"][split]
        want = {"named": math.ceil(n / 2), "unnamed": n // 2}
        take = {s: min(want[s], len(pools[s])) for s in pools}
        for s, other in (("named", "unnamed"), ("unnamed", "named")):
            gap = want[s] - take[s]
            if gap:
                extra = min(gap, len(pools[other]) - take[other])
                take[other] += extra
                shortfalls.append({"split": split, "stratum": s, "missing": gap, "filled_from": other,
                                   "filled": extra})
        if sum(take.values()) < n:
            raise NotEnoughCases(
                f"{split}: need {n} eligible cases, only {sum(take.values())} left. "
                "Run build_key.py again to key another batch."
            )
        for s in ("named", "unnamed"):
            for k in pools[s][:take[s]]:
                chosen.append((split, s, k, items_by_case[k["case_id"]]))
            pools[s] = pools[s][take[s]:]
    return chosen, shortfalls, too_common


def assign_paraphrases(case_ids, tiers, rng):
    """Per tier, half the cases get paraphrase 0 and half get 1, in random order."""
    out = {cid: {} for cid in case_ids}
    for tier in tiers:
        labels = [i % 2 for i in range(len(case_ids))]
        rng.shuffle(labels)
        for cid, p in zip(case_ids, labels):
            out[cid][tier] = p
    return out


def build_cases(cfg, sources, chosen):
    rng = random.Random(cfg["seed"] + 1)
    rows = []
    for split in ("dev", "test"):
        subset = [c for c in chosen if c[0] == split]
        rng.shuffle(subset)
        para = assign_paraphrases([k["case_id"] for _, _, k, _ in subset], list(cfg["tiers"]), rng)
        for order, (_, stratum, k, items) in enumerate(subset):
            rows.append({
                "case_id": k["case_id"],
                "split": split,
                "order": order,
                "stratum": stratum,
                "applicants_str": k["applicants_str"],
                "state": k["state"],
                "states": k["states"],
                "date_iso": k["date_iso"],
                "date_long": k["date_long"],
                "tokens_shown": k["tokens_shown"],
                "truncated": k["truncated"],
                "shown_text": shown_text(sources[k["case_id"]]["facts"], cfg["max_shown_tokens"]),
                "items": items,
                "paraphrase": para[k["case_id"]],
            })
    return rows


def build_requests(cfg, cases, stage):
    st = cfg["stages"][stage]
    picked = sorted((c for c in cases if c["split"] == st["split"]), key=lambda c: c["order"])[: st["cases"]]
    reqs = []
    for c in picked:
        slots = {"applicants": c["applicants_str"], "state": c["state"], "date_long": c["date_long"]}
        for tier, tcfg in cfg["tiers"].items():
            p = c["paraphrase"][tier]
            user = fill(tcfg["paraphrases"][p], slots)
            for arm in st["arms"]:
                system, user_text = build_messages(c["shown_text"], tier, arm, user, cfg)
                reqs.append({
                    "request_id": f"{c['case_id']}|{tier}|{arm}",
                    "case_id": c["case_id"],
                    "split": c["split"],
                    "stratum": c["stratum"],
                    "tier": tier,
                    "arm": arm,
                    "paraphrase": p,
                    "system": system,
                    "user": user_text,
                    "layout": LAYOUT,
                })
    return reqs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    args = ap.parse_args()
    cfg = load_config(args.config)
    out = cfg["data"]["out_dir"]

    keys = read_jsonl(out / "keys.jsonl")
    if not keys:
        raise SystemExit("out/keys.jsonl is empty: run build_key.py first.")
    chosen, shortfalls, too_common = select_cases(keys, cfg)
    wanted = {k["case_id"] for _, _, k, _ in chosen}
    sources = {c["case_id"]: c for c in read_jsonl(cfg["data"]["source"]) if c["case_id"] in wanted}
    cases = build_cases(cfg, sources, chosen)
    write_jsonl(out / "cases.jsonl", cases)

    counts = {}
    for stage in cfg["stages"]:
        reqs = build_requests(cfg, cases, stage)
        write_jsonl(out / f"requests_{stage}.jsonl", reqs)
        counts[stage] = len(reqs)

    eligible = Counter()
    items_by_case, _ = final_items(keys, cfg)
    for k in keys:
        ok, s = eligibility(items_by_case[k["case_id"]], cfg)
        eligible[f"{'eligible' if ok else 'not_eligible'}_{s}"] += 1
    manifest = {
        "protocol": PROTOCOL_VERSION,
        "layout": LAYOUT,
        "seed": cfg["seed"],
        "keyed_pool": len(keys),
        "pool_eligibility": dict(eligible),
        "locations_dropped_too_common": sorted(too_common),
        "sample": dict(Counter(f"{c['split']}_{c['stratum']}" for c in cases)),
        "stratum_shortfalls": shortfalls,
        "requests": counts,
        "config": {k: v for k, v in cfg.items() if k != "data"},
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: manifest[k] for k in ("keyed_pool", "pool_eligibility", "sample", "requests",
                                               "stratum_shortfalls")}, indent=2))


if __name__ == "__main__":
    main()
