#!/usr/bin/env bash
# Build the next commit of the `directory` branch, the branch Anthropic's plugin directory reads.
#
# The commit's tree is <source>'s tree without the paths in EXCLUDES: files nothing reads at runtime that
# make `plugin/` too big for the directory's checks (1,153 files, 13.8 MiB at v0.18.26, which timed out).
# Its only parent is the branch's previous tip, so the branch only ever moves forward. The source commit is
# named in the message, not linked as a parent.
#
# usage: build-directory-branch.sh <source-ref> [<previous-tip>]
# Prints the new commit's sha, or nothing when the tree already matches <previous-tip>. Writes no ref,
# index or working-tree file: the caller pushes the sha.
set -euo pipefail

EXCLUDES=(
  plugin/engine/tests  # the engine's test suite, ~775 files and 8 MiB; the engine never reads it
)

source_ref="${1:?usage: build-directory-branch.sh <source-ref> [<previous-tip>]}"
prev="${2:-}"

src="$(git rev-parse --verify --quiet "${source_ref}^{commit}")" \
  || { echo "build-directory-branch: no commit at $source_ref" >&2; exit 1; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
export GIT_INDEX_FILE="$tmp/index"

git read-tree "$src"
for path in "${EXCLUDES[@]}"; do
  git ls-files --error-unmatch -- "$path" >/dev/null 2>&1 \
    || { echo "build-directory-branch: $path is not in $src; update EXCLUDES" >&2; exit 1; }
  git rm -r -q -f --cached -- "$path"
done
tree="$(git write-tree)"
unset GIT_INDEX_FILE

if [ -n "$prev" ] && [ "$(git rev-parse "${prev}^{tree}")" = "$tree" ]; then
  exit 0
fi

version="$(git show "$src:plugin/.claude-plugin/plugin.json" \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["version"])')"

parent_args=()
[ -n "$prev" ] && parent_args=(-p "$prev")

{
  printf 'directory: v%s from stable %s\n\n' "$version" "$src"
  printf 'The tree of %s without:\n' "$src"
  printf -- '- %s\n' "${EXCLUDES[@]}"
  printf '\nBuilt by .github/workflows/directory-branch.yml. Change stable, not this branch.\n'
} | git commit-tree "$tree" ${parent_args[@]+"${parent_args[@]}"}  # bash 3.2: an empty array trips set -u
