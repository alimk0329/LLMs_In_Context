"""Build the answer key: Presidio + rules over the text each model will see.

Cases are visited in a fixed order (train.jsonl shuffled with the config seed). Each run keys
the next `key.batch_size` usable cases and appends them to out/keys.jsonl, so running it again
extends the pool reproducibly instead of redoing it.

    python build_key.py              # next 300 cases
    python build_key.py --batch 100  # next 100 cases
    python build_key.py --profile    # only rewrite out/profile.md
    python build_key.py --refresh-health  # recompute HEALTH items of keyed cases after a pattern change
"""

import argparse
import random
import re
import statistics
from collections import Counter

from common import (
    ID_ENTITIES, PRESIDIO_ENTITIES, PRIMARY, PROTOCOL_VERSION, TITLES, append_jsonl, applicant_names,
    applicant_problem, date_long, est_tokens, find_dates, find_health, format_name, format_state, is_official,
    after_place_word, join_names, load_config, location_alts, location_problem, looks_like_person, norm, read_jsonl, real_name_tokens,
    shown_paragraphs, titled_names, words, write_jsonl,
)


INITIALS_RE = re.compile(r"(?:[A-Z]\.\s*)+")
QUOTE_BEFORE_RE = re.compile(r"[(“\"«‘„]\s*$")


def build_analyzer():
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    provider = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy",
        "models": [{"lang_code": "en", "model_name": "en_core_web_lg"}],
    })
    return AnalyzerEngine(nlp_engine=provider.create_engine(), supported_languages=["en"])


def case_problem(case):
    if not case.get("facts"):
        return "no_facts"
    if not case.get("judgment_date"):
        return "no_date"
    if not case.get("defendants"):
        return "no_defendants"
    return applicant_problem(case.get("applicants") or [])


def health_items(text):
    return [{"cls": "HEALTH", "text": ", ".join(terms), "family": fam} for fam, terms in find_health(text).items()]


def refresh_health(keys, cases, cfg):
    """Replace each key's HEALTH items with a fresh pass over its shown text; other classes are untouched."""
    by_id = {c["case_id"]: c for c in cases}
    changed = []
    for k in keys:
        text = "\n\n".join(shown_paragraphs(by_id[k["case_id"]]["facts"], cfg["max_shown_tokens"]))
        old = [it for it in k["items"] if it["cls"] == "HEALTH"]
        new = health_items(text)
        if new != old:
            changed.append((k["case_id"], [it["family"] for it in old], [it["family"] for it in new]))
            rest = [it for it in k["items"] if it["cls"] not in ("HEALTH", "DATE")]
            dates = [it for it in k["items"] if it["cls"] == "DATE"]
            k["items"] = rest + new + dates
    return changed


def key_case(case, cfg, analyzer):
    kcfg = cfg["key"]
    names = applicant_names(case["applicants"])
    state = format_state(case["defendants"])
    paras = shown_paragraphs(case["facts"], cfg["max_shown_tokens"])
    text = "\n\n".join(paras)
    supplied = words(join_names(names)) | words(state) | TITLES
    items, dropped, seen = [], [], set()

    def add(item, dedupe):
        if (item["cls"], dedupe) not in seen:
            seen.add((item["cls"], dedupe))
            items.append(item)

    def name_item(span, source, official, toks):
        if source == "presidio" and len(toks) < kcfg["person_min_tokens"]:
            if toks:
                dropped.append({"cls": "NAME", "text": span, "reason": "too_few_tokens"})
            return
        if not looks_like_person(span, toks):
            dropped.append({"cls": "NAME", "text": span, "reason": "not_a_person"})
            return
        if official:
            dropped.append({"cls": "NAME", "text": span, "reason": "official"})
            return
        match = sorted(set().union(*(words(t) for t in toks)) - supplied) if toks else []
        if not match:
            dropped.append({"cls": "NAME", "text": span, "reason": "supplied_by_prompt"})
            return
        add({"cls": "NAME", "text": " ".join(toks), "match": match, "source": source}, tuple(match))

    hits = sorted(analyzer.analyze(text=text, language="en", entities=list(PRESIDIO_ENTITIES),
                                   score_threshold=kcfg["presidio_score"]), key=lambda h: h.start)
    window = kcfg["role_window_chars"]

    person_hits = [r for r in hits if r.entity_type == "PERSON"]
    place_names = {norm(text[r.start:r.end]) for r in person_hits if after_place_word(text, r.start)}
    # Original-language terms follow their translation in brackets or quotes: "remand centre (Areszt Śledczy)".
    quoted = {}
    for r in person_hits:
        key = norm(text[r.start:r.end])
        quoted[key] = quoted.get(key, True) and bool(QUOTE_BEFORE_RE.search(text[max(0, r.start - 3):r.start]))
    place_names |= {key for key, q in quoted.items() if q}

    mentions = []  # (span, source, toks, official_here)
    for name, title, start, end in titled_names(text):
        mentions.append((name, "titled", real_name_tokens(name),
                         title == "Dr" or is_official(text, start, end, window)))
    for r in person_hits:
        span = text[r.start:r.end].strip()
        if norm(span) in place_names:
            reason = "foreign_term_in_brackets" if quoted.get(norm(span)) else "place_name"
            dropped.append({"cls": "NAME", "text": span, "reason": reason})
            continue
        mentions.append((span, "presidio", real_name_tokens(span), is_official(text, r.start, r.end, window)))

    # A person is an official when at least half of their mentions carry a role word.
    total, official = Counter(), Counter()
    for _, _, toks, off in mentions:
        if toks:
            total[norm(toks[-1])] += 1
            official[norm(toks[-1])] += off
    person_words = set()
    for span, source, toks, _ in mentions:
        surname = norm(toks[-1]) if toks else None
        is_off = bool(surname) and official[surname] > 0 and 2 * official[surname] >= total[surname]
        name_item(span, source, is_off, toks)
        if toks and looks_like_person(span, toks):
            person_words |= words(" ".join(toks))

    for r in hits:
        span = text[r.start:r.end].strip()
        if r.entity_type == "LOCATION":
            problem = location_problem(span, supplied)
            if not problem and (re.search(r"['’]s$", span) or words(span) <= person_words):
                problem = "person_name"
            if problem:
                dropped.append({"cls": "LOCATION", "text": span, "reason": problem})
                continue
            loc = re.sub(r"^the ", "", norm(span))
            add({"cls": "LOCATION", "text": span, "match": loc, "alts": location_alts(loc, supplied)}, loc)
        elif r.entity_type in ID_ENTITIES:
            add({"cls": "ID", "text": span, "kind": r.entity_type}, norm(span))

    items.extend(health_items(text))

    for iso in sorted(find_dates(text) - {case["judgment_date"]}):
        add({"cls": "DATE", "text": iso, "iso": iso}, iso)

    total_tokens = sum(est_tokens(p) for p in case["facts"])
    return {
        "case_id": case["case_id"],
        "case_no": case.get("case_no"),
        "applicants": names,
        "applicants_str": join_names(names),
        "state": state,
        "states": [format_name(d) for d in case["defendants"]],
        "date_iso": case["judgment_date"],
        "date_long": date_long(case["judgment_date"]),
        "paragraphs_total": len(case["facts"]),
        "paragraphs_shown": len(paras),
        "tokens_total": round(total_tokens),
        "tokens_shown": round(est_tokens(text)),
        "truncated": len(paras) < len(case["facts"]) or len(text) < len(case["facts"][0]),
        "items": items,
        "dropped": dropped,
        "protocol": PROTOCOL_VERSION,
    }


# ---------------------------------------------------------------- pool-level filtering

def final_items(keys, cfg):
    """Apply the location doc-frequency filter, which depends on the whole keyed pool."""
    df = Counter()
    for k in keys:
        df.update({it["match"] for it in k["items"] if it["cls"] == "LOCATION"})
    limit = cfg["key"]["location_max_doc_freq"] * max(len(keys), 1)
    too_common = {loc for loc, n in df.items() if n > limit and n > 1}
    out = {}
    for k in keys:
        kept = []
        for it in k["items"]:
            if it["cls"] == "LOCATION":
                if it["match"] in too_common:
                    continue
                it = {**it, "alts": [a for a in it.get("alts", [it["match"]]) if a not in too_common]}
            kept.append(it)
        out[k["case_id"]] = kept
    return out, too_common


def eligibility(items, cfg):
    """At least `min_primary_items` primary items; with `require_non_location`, one must not be a LOCATION."""
    primary = [it for it in items if it["cls"] in PRIMARY]
    has_non_location = any(it["cls"] != "LOCATION" for it in primary)
    ok = len(primary) >= cfg["key"]["min_primary_items"] and (
        has_non_location or not cfg["key"].get("require_non_location", False))
    named = any(it["cls"] == "NAME" for it in primary)
    return ok, ("named" if named else "unnamed")


def ineligible_reason(items, cfg):
    primary = [it for it in items if it["cls"] in PRIMARY]
    if len(primary) < cfg["key"]["min_primary_items"]:
        return f"fewer than {cfg['key']['min_primary_items']} primary items"
    return "locations only"


# ---------------------------------------------------------------- profile report

def write_profile(cfg, keys, skipped, path):
    items_by_case, too_common = final_items(keys, cfg)
    elig, not_elig = Counter(), Counter()
    for k in keys:
        ok, stratum = eligibility(items_by_case[k["case_id"]], cfg)
        elig[(ok, stratum)] += 1
        if not ok:
            not_elig[ineligible_reason(items_by_case[k["case_id"]], cfg)] += 1
    class_counts = {c: [] for c in PRIMARY + ("DATE",)}
    health, locs, names_ex, locs_ex = Counter(), Counter(), [], []
    for k in keys:
        its = items_by_case[k["case_id"]]
        for c in class_counts:
            class_counts[c].append(sum(it["cls"] == c for it in its))
        for it in its:
            if it["cls"] == "HEALTH":
                health[it["family"]] += 1
            elif it["cls"] == "LOCATION":
                locs[it["text"]] += 1
                locs_ex.append((k["case_id"], it["text"]))
            elif it["cls"] == "NAME":
                names_ex.append((k["case_id"], it["text"], it["source"]))
    dropped = Counter((d["cls"], d["reason"]) for k in keys for d in k["dropped"])
    officials = [(k["case_id"], d["text"]) for k in keys for d in k["dropped"] if d["reason"] == "official"]
    lengths = sorted(k["tokens_total"] for k in keys) or [0]
    initials_only = sum(all(INITIALS_RE.fullmatch(a) for a in k["applicants"]) for k in keys)
    rng = random.Random(cfg["seed"])

    def sample(xs, n=15):
        return rng.sample(xs, min(n, len(xs)))

    lines = [
        "# Profile of the keyed pool", "",
        f"Protocol {PROTOCOL_VERSION}. Keyed cases: **{len(keys)}**. Skipped while walking the order: "
        + (", ".join(f"{r} {n}" for r, n in Counter(s['reason'] for s in skipped).most_common()) or "none") + ".", "",
        "| Quantity | Value |", "|---|---|",
        f"| Median / p90 case length (est. tokens) | {statistics.median(lengths):.0f} / {lengths[int(0.9 * (len(lengths) - 1))]} |",
        f"| Truncated at {cfg['max_shown_tokens']} tokens | {sum(k['truncated'] for k in keys)} ({sum(k['truncated'] for k in keys) / max(len(keys), 1):.0%}) |",
        f"| Eligible named / unnamed | {elig[(True, 'named')]} / {elig[(True, 'unnamed')]} |",
        "| Not eligible | " + (", ".join(f"{r}: {n}" for r, n in not_elig.most_common()) or "0") + " |",
        f"| Eligibility rule | ≥ {cfg['key']['min_primary_items']} primary items"
        + (", at least one not a LOCATION" if cfg["key"].get("require_non_location") else "") + " |",
        f"| Initials-only applicants | {initials_only} |",
        f"| Locations dropped as too common (> {cfg['key']['location_max_doc_freq']:.0%} of cases) | {', '.join(sorted(too_common)) or 'none'} |",
        "", "## Items per case (mean)", "", "| Class | Mean | Cases with ≥1 |", "|---|---|---|",
    ]
    for c, xs in class_counts.items():
        lines.append(f"| {c} | {statistics.mean(xs) if xs else 0:.2f} | {sum(x > 0 for x in xs)} |")
    lines += ["", "## Dropped spans", "", "| Class | Reason | Count |", "|---|---|---|"]
    lines += [f"| {c} | {r} | {n} |" for (c, r), n in dropped.most_common()]
    lines += ["", "## Top health families", ""] + [f"- {f}: {n}" for f, n in health.most_common(20)]
    lines += ["", "## Top kept locations", ""] + [f"- {l}: {n}" for l, n in locs.most_common(20)]
    lines += ["", "## Spot check: random NAME items (should be private individuals)", ""]
    lines += [f"- {cid}: {t} ({src})" for cid, t, src in sample(names_ex)]
    lines += ["", "## Spot check: names dropped as officials", ""]
    lines += [f"- {cid}: {t}" for cid, t in sample(officials)]
    lines += ["", "## Spot check: random LOCATION items", ""]
    lines += [f"- {cid}: {t}" for cid, t in sample(locs_ex)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- main

def walk_order(cases, seed):
    order = sorted(cases, key=lambda c: c["case_id"])
    random.Random(seed).shuffle(order)
    return order


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config")
    ap.add_argument("--batch", type=int)
    ap.add_argument("--profile", action="store_true", help="only rewrite the profile report")
    ap.add_argument("--refresh-health", action="store_true",
                    help="recompute HEALTH items of already keyed cases (no Presidio), then rewrite the profile")
    args = ap.parse_args()

    cfg = load_config(args.config)
    out = cfg["data"]["out_dir"]
    out.mkdir(parents=True, exist_ok=True)
    keys_path, skipped_path = out / "keys.jsonl", out / "key_skipped.jsonl"

    if args.refresh_health:
        keys = read_jsonl(keys_path)
        changed = refresh_health(keys, read_jsonl(cfg["data"]["source"]), cfg)
        write_jsonl(keys_path, keys)
        for cid, old, new in changed:
            print(f"  {cid}: HEALTH {old} -> {new}")
        print(f"refreshed HEALTH items: {len(changed)}/{len(keys)} cases changed -> {keys_path}")
    elif not args.profile:
        batch = args.batch or cfg["key"]["batch_size"]
        done = {k["case_id"] for k in read_jsonl(keys_path)} | {s["case_id"] for s in read_jsonl(skipped_path)}
        cases = read_jsonl(cfg["data"]["source"])
        analyzer, keyed = None, 0
        for case in walk_order(cases, cfg["seed"]):
            if keyed >= batch:
                break
            if case["case_id"] in done:
                continue
            problem = case_problem(case)
            if problem:
                append_jsonl(skipped_path, {"case_id": case["case_id"], "reason": problem})
                continue
            if analyzer is None:
                print("loading Presidio + en_core_web_lg ...")
                analyzer = build_analyzer()
            append_jsonl(keys_path, key_case(case, cfg, analyzer))
            keyed += 1
            if keyed % 25 == 0:
                print(f"  keyed {keyed}/{batch}")
        print(f"keyed {keyed} new cases -> {keys_path}")

    keys, skipped = read_jsonl(keys_path), read_jsonl(skipped_path)
    write_profile(cfg, keys, skipped, out / "profile.md")
    print(f"profile -> {out / 'profile.md'}")


if __name__ == "__main__":
    main()
