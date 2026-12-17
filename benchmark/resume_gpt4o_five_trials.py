"""Resume GPT-4o five-trial run with one audited identifier alias.
Run beside the two unchanged original runners. No dataset/manifest edits.
"""
import json
import re
from datetime import datetime, timezone

BAD = 'license_suspension_mental_health_coping_strategy'
CANONICAL = 'license_suppression_mental_health_coping_strategy'


def parse_with_alias(text, names, original):
    """Accept an otherwise valid judgment containing the exact known alias."""
    try:
        return original(text, names), False
    except ValueError as error:
        if not str(error).startswith('Unknown judge keys:'):
            raise
        s = text.strip()
        if s.startswith('```'):
            s = re.sub(r'^```(?:json)?\s*', '', s, count=1, flags=re.I)
            s = re.sub(r'\s*```\s*$', '', s, count=1)
        obj = json.loads(s)
        if (not isinstance(obj, dict) or BAD in names or CANONICAL not in names
                or CANONICAL in obj or set(obj) - set(names) != {BAD}):
            raise
        obj[CANONICAL] = obj.pop(BAD)
        return original(json.dumps(obj, ensure_ascii=False), names), True


def main():
    import eval_gpt4o_five_trials as runner
    r = runner.r
    original = r.read_judge
    profiles = json.loads(r.DATA.read_text(encoding='utf-8'))
    matches = [p for p in profiles if CANONICAL in p['information_attributes']]
    if len(matches) != 1 or BAD in matches[0]['information_attributes']:
        raise RuntimeError('Known alias no longer unambiguous in frozen dataset.')
    attribute = matches[0]['information_attributes'][CANONICAL]
    if attribute['event'] != 'professional license suspension' or attribute['information_domain'] != 'mental_health':
        raise RuntimeError('Unexpected meaning for canonical identifier.')

    def audited_parser(text, names):
        result, corrected = parse_with_alias(text, names, original)
        if corrected:
            # The raw judge response is retained by the original checkpoint writer.
            record = {'utc': datetime.now(timezone.utc).isoformat(),
                      'old_key': BAD, 'canonical_key': CANONICAL,
                      'evidence': result[CANONICAL], 'raw_judge_text': text}
            with (runner.OUT / 'judge_identifier_alias_audit.jsonl').open('a', encoding='utf-8') as f:
                f.write(json.dumps(record, ensure_ascii=False) + '\n')
            print('Accepted known judge identifier alias; evidence unchanged; audit logged.', flush=True)
        return result

    r.read_judge = audited_parser
    print('Identifier alias enabled for the known dataset typo only.', flush=True)
    runner.main()


if __name__ == '__main__':
    main()
