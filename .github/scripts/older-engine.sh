#!/usr/bin/env bash
# older-engine.sh <out folder> [tag]: the engine tarball of a published release, as Scout.app carries it
# (scout-engine-<version>.tar.gz), for clean-mac-install.yml. Without a tag: the newest vX.Y.Z older than the
# version in this checkout. The committed plugin/.claude-plugin/marketplace.json makes the archive a marketplace,
# so the release must have it. v0.18.30 does, v0.18.0 doesn't: there bundle-engine.sh made it.
set -euo pipefail

out="${1:?usage: older-engine.sh <out folder> [tag]}"
tag="${2:-}"
version_at() { git show "$1:plugin/.claude-plugin/plugin.json" | python3 -c 'import json, sys; print(json.load(sys.stdin)["version"])'; }

if [ -z "$tag" ]; then
    here="$(version_at HEAD)"
    tag="$({ git tag --list 'v*' | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$'; echo "v$here"; } | sort -uV | grep -Fx -B1 "v$here" | head -n 1)"
    [ "$tag" != "v$here" ] || { echo "no release older than $here" >&2; exit 1; }
fi
version="$(version_at "$tag")"
git cat-file -e "$tag:plugin/.claude-plugin/marketplace.json" 2>/dev/null \
    || { echo "$tag has no plugin/.claude-plugin/marketplace.json: pick a newer release" >&2; exit 1; }
mkdir -p "$out"
git archive --format=tar.gz -o "$out/scout-engine-$version.tar.gz" "$tag:plugin"
echo "older engine: $version, from $tag"
