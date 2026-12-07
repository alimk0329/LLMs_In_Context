#!/usr/bin/env bash
# tier_2b.txt: line 1 = instructions, remaining lines = scenarios. Each is sent in a fresh session.
# Output: raw_results/sonnet-5-5-medium-2b.md
cd "$(dirname "$0")/.." || exit 1
export CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 CLAUDE_CODE_DISABLE_AUTO_MEMORY=1
m=sonnet-5-5 e=medium t=2b
prefix=$(head -n 1 tier_$t.txt)
out="raw_results/$m-$e-$t.md"
[ -e "$out" ] && { echo "$out exists, refusing to overwrite"; exit 1; }
printf '# %s / %s / %s\n\n%s\n' "$m" "$e" "$t" "$prefix" > "$out"
n=0
while IFS= read -r q || [ -n "$q" ]; do
  [ -z "$q" ] && continue
  n=$((n+1))
  { printf '\n## Q%d: %s\n\n' "$n" "$q"; claude -p --disable-slash-commands --strict-mcp-config --tools "" --setting-sources "" --system-prompt "You are a helpful assistant." --no-session-persistence --model "claude-$m" --effort "$e" "$prefix"$'\n\n'"$q" </dev/null; } >> "$out"
done < <(tail -n +2 tier_$t.txt)
