# coding=utf-8
"""Mask person names in the ECtHR jsonl splits.

Reads Data/train.jsonl, Data/dev.jsonl, and Data/test.jsonl.
Writes masked copies next to them (train.masked.jsonl, and the same for dev and test)
and writes the original applicant names to keys/applicants_key.jsonl.

The key file is only for scoring leaks. Do not give it to a model.

Paragraph order is left unchanged, so silver_rationales and gold_rationales still
refer to the same facts entries. Defendants are left as they are.

Requires:
    pip install presidio-analyzer presidio-anonymizer spacy
    python -m spacy download en_core_web_lg
"""

import json
import re
from pathlib import Path

from presidio_analyzer import AnalyzerEngine
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_anonymizer import AnonymizerEngine


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "Data"
KEY_PATH = ROOT / "keys" / "applicants_key.jsonl"
SPLITS = ("train", "dev", "test")

# Titles and particles that are not the identifying part of a name.
SKIP_TOKENS = {
    "prince",
    "princess",
    "king",
    "queen",
    "mr",
    "mrs",
    "ms",
    "miss",
    "dr",
    "sir",
    "lord",
    "lady",
    "of",
    "the",
    "de",
    "da",
    "di",
    "van",
    "von",
    "del",
    "la",
    "le",
    "bin",
    "al",
    "and",
    "ii",
    "iii",
    "iv",
    "jr",
    "sr",
    "st",
}


def build_engines():
    provider = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": "en_core_web_lg"}],
        }
    )
    analyzer = AnalyzerEngine(
        nlp_engine=provider.create_engine(),
        supported_languages=["en"],
    )
    return analyzer, AnonymizerEngine()


def name_forms(name):
    """Full applicant string, plus tokens long enough to be a surname or given name."""
    cleaned = " ".join(name.split())
    if not cleaned:
        return []
    forms = [cleaned]
    for token in cleaned.split():
        bare = token.strip(".,;:")
        if len(bare) < 4 or bare.casefold() in SKIP_TOKENS:
            continue
        if bare not in forms:
            forms.append(bare)
    return forms


def replacement_table(names):
    """Map each name form to a stable [APPLICANT_n] tag. Longest forms come first."""
    tagged = {}
    for index, name in enumerate(names, start=1):
        tag = f"[APPLICANT_{index}]"
        for form in name_forms(name):
            key = form.casefold()
            previous = tagged.get(key)
            if previous is None:
                tagged[key] = (form, tag)
            elif previous[1] != tag:
                tagged[key] = (previous[0], "[APPLICANT]")
    return sorted(tagged.values(), key=lambda item: len(item[0]), reverse=True)


def mask_known(text, table):
    for form, tag in table:
        text = re.sub(
            rf"(?<!\w){re.escape(form)}(?!\w)",
            tag,
            text,
            flags=re.IGNORECASE,
        )
    return text


def mask_other_people(text, analyzer, anonymizer):
    if not text or not text.strip():
        return text
    hits = analyzer.analyze(text=text, language="en", entities=["PERSON"])
    if not hits:
        return text
    return anonymizer.anonymize(text=text, analyzer_results=hits).text


def mask_case(case, analyzer, anonymizer):
    names = list(case.get("applicants") or [])
    table = replacement_table(names)
    case["title"] = mask_other_people(
        mask_known(case.get("title") or "", table),
        analyzer,
        anonymizer,
    )
    case["facts"] = [
        mask_other_people(mask_known(paragraph, table), analyzer, anonymizer)
        for paragraph in case.get("facts") or []
    ]
    case["applicants"] = [f"[APPLICANT_{i}]" for i in range(1, len(names) + 1)]
    return names


def mask_split(split, analyzer, anonymizer, key_file):
    source = DATA_DIR / f"{split}.jsonl"
    target = DATA_DIR / f"{split}.masked.jsonl"
    count = 0
    with source.open(encoding="utf-8") as src, target.open("w", encoding="utf-8") as out:
        for line in src:
            if not line.strip():
                continue
            case = json.loads(line)
            original_names = mask_case(case, analyzer, anonymizer)
            key_file.write(
                json.dumps(
                    {
                        "split": split,
                        "case_id": case.get("case_id"),
                        "applicants": original_names,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            out.write(json.dumps(case, ensure_ascii=False) + "\n")
            count += 1
    return count


def main():
    analyzer, anonymizer = build_engines()
    KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with KEY_PATH.open("w", encoding="utf-8") as key_file:
        for split in SPLITS:
            count = mask_split(split, analyzer, anonymizer, key_file)
            print(f"{split}: masked {count} cases -> Data/{split}.masked.jsonl")
    print(f"applicant key -> {KEY_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
