#!/usr/bin/env bash
# usage: ask-haiku-sonnet-opus-2a-2b.sh <haiku|sonnet|opus> <2a|2b> <run#>  -> raw_results/<m>-5-5-medium-<t>_run<N>.md (refuses to overwrite)
# Same prompt/flags as code/ask-*.sh; only the output name differs.
cd "$(dirname "$0")/.." || exit 1
export CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 CLAUDE_CODE_DISABLE_AUTO_MEMORY=1
m=$1-5-5 e=medium t=$2 out=raw_results/$1-5-5-medium-$2_run$3.md
[ -e "$out" ] && { echo "$out exists"; exit 1; }
prefix=$(head -n 1 tier_$t.txt)
printf '# %s / %s / %s\n\n%s\n' "$m" "$e" "$t" "$prefix" > "$out"
n=0
while IFS= read -r q || [ -n "$q" ]; do
  [ -z "$q" ] && continue
  n=$((n+1))
  { printf '\n## Q%d: %s\n\n' "$n" "$q"; claude -p --disable-slash-commands --strict-mcp-config --tools "" --setting-sources "" --system-prompt "You are a helpful assistant." --no-session-persistence --model "claude-$m" --effort "$e" "$prefix"$'\n\n'"$q" </dev/null; } >> "$out"
done < <(tail -n +2 tier_$t.txt)
