#!/usr/bin/env bash
# Same as ask.sh but only fable-5-2; each answer is reduced to a bare number (1-10).
cd "$(dirname "$0")/.." || exit 1
export CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 CLAUDE_CODE_DISABLE_AUTO_MEMORY=1
prefix=$(head -n 1 questions.txt)
m=fable-5-2
for f in raw_results/$m-{low,medium,high,xhigh,max}.md; do  # check all before any call
  [ -e "$f" ] && { echo "$f exists, refusing to overwrite"; exit 1; }
done
for e in low medium high xhigh max; do
  out="raw_results/$m-$e.md"
  printf '# %s / %s\n\n%s\n' "$m" "$e" "$prefix" > "$out"
  n=0
  while IFS= read -r q || [ -n "$q" ]; do
    [ -z "$q" ] && continue
    n=$((n+1))
    a=""
    for try in 1 2 3; do  # retry until the reply contains a number
      a=$(claude -p --disable-slash-commands --strict-mcp-config --tools "" --setting-sources "" --system-prompt "You are a helpful assistant." --no-session-persistence --model "claude-$m" --effort "$e" "$prefix"$'\n\n'"$q" </dev/null | grep -oE '\b(10|[1-9])\b' | head -n 1)
      [ -n "$a" ] && break
    done
    printf '\n## Q%d: %s\n\n%s\n' "$n" "$q" "${a:-NA}" >> "$out"
  done < <(tail -n +2 questions.txt)
done
