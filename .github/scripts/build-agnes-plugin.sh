#!/usr/bin/env bash
# Build Scout's plugin for Agnes: the folder an Agnes admin registers as a marketplace, for the scheduled
# briefing an agent there writes (plugin/README.md, "Briefings written by Agnes").
#
# usage: build-agnes-plugin.sh <out-dir> [<commit>]
#
# Makes <out-dir>, which must be new or empty, with:
#   .claude-plugin/   marketplace.json (one plugin, source "./") and plugin.json, with the engine's version
#   skills/           from plugin/agnes/skills
#   phases/           from plugin/phases, the text `scoutctl hosted prepare` puts the briefing together from
#   bin/scoutctl.pyz  the engine and its Python packages in one file, for any CPU
#   BUILT_FROM        the commit all of this is from
#
# All of that comes from <commit> (HEAD by default), never from uncommitted files, so BUILT_FROM is always true.
# Only this script, with the names and descriptions it puts in the manifests, is the working copy's.
# Building the same commit twice gives the same files. Needs git, a network, and a Python
# 3.10 or newer with venv: python3, or the one $PYTHON names.
set -euo pipefail

die() { echo "build-agnes-plugin: $*" >&2; exit 1; }

out="${1:?usage: build-agnes-plugin.sh <out-dir> [<commit>]}"
ref="${2:-HEAD}"
python="${PYTHON:-python3}"
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

if [ -e "$out" ] && { [ ! -d "$out" ] || [ -n "$(ls -A "$out")" ]; }; then
  die "$out isn't empty"
fi
# The top folder must be this one: a copy inside someone else's repository would name that one's commit.
commit="$(git -C "$repo" rev-parse --verify --quiet "$ref^{commit}")" \
  && [ -z "$(git -C "$repo" rev-parse --show-prefix)" ] || die "no commit at $ref in $repo"
git -C "$repo" cat-file -e "$commit:plugin/agnes" 2>/dev/null || die "$commit has no plugin/agnes"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/src" "$tmp/out" "$tmp/out/bin" "$tmp/out/.claude-plugin"
git -C "$repo" archive "$commit" -- plugin/agnes plugin/phases plugin/engine/scout plugin/.claude-plugin \
  .github/scripts | tar -xf - -C "$tmp/src"
src="$tmp/src/plugin"
pins="$tmp/src/.github/scripts"

cp -R "$src/agnes/skills" "$tmp/out/skills"
cp -R "$src/phases" "$tmp/out/phases"
printf '%s\n' "$commit" > "$tmp/out/BUILT_FROM"

"$python" - "$src/.claude-plugin/plugin.json" "$tmp/out/.claude-plugin" <<'PY'
import json
import pathlib
import sys

scout = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
about = {
    "name": "scout-on-agnes",
    "version": scout["version"],
    "description": "Scout's daily briefing, written by your own agent on Agnes from the notes you synced there.",
    **{key: scout[key] for key in ("author", "homepage", "repository", "license")},
}
market = {
    "name": "scout-on-agnes",
    "owner": scout["author"],
    "description": "Scout for Agnes",
    "plugins": [{**about, "source": "./"}],
}
for name, content in (("plugin.json", about), ("marketplace.json", market)):
    text = json.dumps(content, indent=2, ensure_ascii=False) + "\n"
    (pathlib.Path(sys.argv[2]) / name).write_text(text, encoding="utf-8")
PY

# Every download is checked against the hashes in the two lists. The packages are always the ones for the same
# Linux and Python, whatever machine builds; without their compiled parts they run on any (PyYAML, MarkupSafe
# and charset-normalizer then use their pure Python code). --no-deps: the list is complete, and pip would work out
# what else is needed for the Python that builds instead.
"$python" -m venv "$tmp/venv"
pip() { "$tmp/venv/bin/python" -m pip --quiet --disable-pip-version-check "$@"; }
pip install --only-binary :all: --require-hashes -r "$pins/agnes-plugin-build-tools.txt"
pip install --only-binary :all: --require-hashes -r "$pins/agnes-plugin-requirements.txt" --target "$tmp/site" \
  --no-deps --no-compile --python-version 3.13 --implementation cp --abi cp313 --abi abi3 --abi none \
  --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64
find "$tmp/site" -name '*.so' -delete
# The packages' own commands aren't needed, and pip's record of them would differ from build to build.
rm -rf "$tmp/site/bin"
sed -i.bak '/^\.\.\/\.\.\/bin\//d' "$tmp"/site/*.dist-info/RECORD
rm "$tmp"/site/*.dist-info/RECORD.bak
cp -R "$src/engine/scout" "$tmp/site/scout"

SOURCE_DATE_EPOCH="$(git -C "$repo" show -s --format=%ct "$commit")" \
  "$tmp/venv/bin/shiv" --site-packages "$tmp/site" --entry-point scout.cli:main --python '/usr/bin/env python3' \
  --compressed --reproducible --output-file "$tmp/out/bin/scoutctl.pyz" >&2
chmod 755 "$tmp/out/bin/scoutctl.pyz"

mkdir -p "$out"
cp -R "$tmp/out/." "$out/"
echo "built $out from $commit"
