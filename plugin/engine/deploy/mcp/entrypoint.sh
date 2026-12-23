#!/bin/sh
# Clone the delegate mirror, keep it current, and serve it over MCP (docs/mcp-server.md).
#
# Environment (set as secrets, never in fly.toml):
#   SCOUT_MIRROR_REPO   owner/name of the private mirror, e.g. jordanrburger/scout-mirror-claude-duet
#   SCOUT_MIRROR_TOKEN  a GitHub token that can only read that one repository
#   SCOUT_MCP_TOKENS    the `<agent> <sha256>` lines `scoutctl mcp token` printed
# Optional: SCOUT_MIRROR_REFRESH (seconds between pulls, default 600), PORT (default 8080).
#
# `accounts` as the first argument serves several people's mirrors instead, and needs none of these (docs/hosting.md).
set -eu

[ "${1:-}" != accounts ] || exec scout-mcp-accounts serve

: "${SCOUT_MIRROR_REPO:?set SCOUT_MIRROR_REPO to owner/name of the mirror}"
: "${SCOUT_MIRROR_TOKEN:?set SCOUT_MIRROR_TOKEN to a read-only GitHub token for the mirror}"
: "${SCOUT_MCP_TOKENS:?set SCOUT_MCP_TOKENS to the lines scoutctl mcp token printed}"

vault="$HOME/vault"
url="https://github.com/${SCOUT_MIRROR_REPO}.git"

# The token goes in a header from the environment, never in .git/config or a URL on disk.
basic=$(printf 'x-access-token:%s' "$SCOUT_MIRROR_TOKEN" | base64 | tr -d '\n')
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0="http.https://github.com/.extraheader"
export GIT_CONFIG_VALUE_0="AUTHORIZATION: basic ${basic}"
export GIT_TERMINAL_PROMPT=0

rm -rf "$vault"
git clone --quiet --depth 1 "$url" "$vault"

# SCOUT_DATA_DIR and SCOUT_READER=delegate:<id>, from the mirror's own manifest.
env_lines=$(cd "$vault" && scoutctl delegate init --print-env)
eval "$env_lines"

# A read-only replica: take whatever the owner's computer last pushed, force-pushes included.
(
  while sleep "${SCOUT_MIRROR_REFRESH:-600}"; do
    git -C "$vault" fetch --quiet --depth 1 origin \
      && git -C "$vault" reset --quiet --hard FETCH_HEAD \
      || echo "scout-mcp: mirror refresh failed; serving the last copy" >&2
  done
) &

exec scoutctl mcp serve --host 0.0.0.0 --port "${PORT:-8080}" --repo "$vault"
