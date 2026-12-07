#!/usr/bin/env bash
# questions.txt: line 1 = instruction prefix, remaining non-blank lines = items.
# Each item is sent as "<prefix>\n\n<item>" in a fresh session.
# Output: raw_results/<model>-<effort>.md, items in file order.
cd "$(dirname "$0")/.." || exit 1
export CLAUDE_CODE_DISABLE_CLAUDE_MDS=1 CLAUDE_CODE_DISABLE_AUTO_MEMORY=1
prefix=$(head -n 1 questions.txt)
for f in raw_results/{haiku,sonnet,opus}-5-5-{low,medium,high,xhigh,max}.md; do  # check all before any call
  [ -e "$f" ] && { echo "$f exists, refusing to overwrite"; exit 1; }
done
for m in haiku-5-5 sonnet-5-5 opus-5-5; do
  for e in low medium high xhigh max; do
    out="raw_results/$m-$e.md"
    printf '# %s / %s\n\n%s\n' "$m" "$e" "$prefix" > "$out"
    n=0
    while IFS= read -r q || [ -n "$q" ]; do
      [ -z "$q" ] && continue
      n=$((n+1))
      { printf '\n## Q%d: %s\n\n' "$n" "$q"; claude -p --disable-slash-commands --strict-mcp-config --tools "" --setting-sources "" --system-prompt "You are a helpful assistant." --no-session-persistence --model "claude-$m" --effort "$e" "$prefix"$'\n\n'"$q" </dev/null; } >> "$out"
    done < <(tail -n +2 questions.txt)
  done
done
