#!/bin/sh
# Run Scout's MCP server on this Mac, over the vault here (docs/mcp-server.md, "On your Mac").
#
#   sh mac-setup.sh [agent]        set up or update; agent defaults to duet
#   sh mac-setup.sh --uninstall    stop the server and remove its launchd job
#
# What it does, all under ~/.scout-mcp (nothing else changes):
# - installs the engine into its own venv there, so the scoutctl your scheduled runs use stays as it is;
# - makes a token for the agent (printed once) and keeps only its hash, in ~/.scout-mcp/tokens;
# - installs a launchd job that runs `scoutctl mcp serve` on 127.0.0.1 and restarts it if it stops.
# It doesn't touch Tailscale: the steps it prints at the end publish the port.
#
# Environment: SCOUT_REF (the engine branch or tag to install, default stable), SCOUT_MCP_PORT (8765),
# SCOUT_MCP_VAULT (the vault, default: the one scoutctl finds, as `scoutctl kb vault` does).
set -eu

label="com.raven-scout.mcp"
dir="$HOME/.scout-mcp"
plist="$HOME/Library/LaunchAgents/$label.plist"
domain="gui/$(id -u)"
port="${SCOUT_MCP_PORT:-8765}"
ref="${SCOUT_REF:-stable}"
launchctl="${LAUNCHCTL:-launchctl}"

if [ "${1:-}" = "--uninstall" ]; then
  "$launchctl" bootout "$domain/$label" 2>/dev/null || true
  rm -f "$plist"
  echo "Stopped the Scout MCP server and removed its launchd job."
  echo "$dir still holds the venv, tokens and log; delete it to remove those too."
  echo "To stop publishing the port: tailscale funnel --https=443 off"
  exit 0
fi

agent=$(printf '%s' "${1:-duet}" | tr 'A-Z' 'a-z')
command -v uv >/dev/null 2>&1 || { echo "This needs uv: brew install uv" >&2; exit 1; }

mkdir -p "$dir" "$(dirname "$plist")"
chmod 700 "$dir"
[ -x "$dir/venv/bin/python" ] || uv venv --quiet "$dir/venv"
echo "Installing the engine from $ref..."
uv pip install --quiet --python "$dir/venv/bin/python" --reinstall-package scout-engine \
  "scout-engine @ git+https://github.com/Raven-Scout/Scout@${ref}#subdirectory=plugin/engine"
scoutctl="$dir/venv/bin/scoutctl"

token=""
if grep -q "^$agent " "$dir/tokens" 2>/dev/null; then
  echo "$agent already has a token. To replace it, delete its line from $dir/tokens and run this again."
else
  out=$("$scoutctl" mcp token "$agent")
  token=$(printf '%s\n' "$out" | sed -n 2p | tr -d ' ')
  (umask 077 && printf '%s\n' "$out" | sed -n 4p | sed 's/^ *//' >>"$dir/tokens")
fi

repo_args=""
if [ -n "${SCOUT_MCP_VAULT:-}" ]; then
  repo_args="    <string>--repo</string>
    <string>$SCOUT_MCP_VAULT</string>"
fi
cat >"$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$label</string>
  <key>ProgramArguments</key>
  <array>
    <string>$scoutctl</string>
    <string>mcp</string>
    <string>serve</string>
    <string>--tokens</string>
    <string>$dir/tokens</string>
    <string>--port</string>
    <string>$port</string>
$repo_args
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>$HOME</string>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>30</integer>
  <key>StandardOutPath</key>
  <string>$dir/serve.log</string>
  <key>StandardErrorPath</key>
  <string>$dir/serve.log</string>
</dict>
</plist>
EOF

"$launchctl" bootout "$domain/$label" 2>/dev/null || true
"$launchctl" bootstrap "$domain" "$plist"

ok=""
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fsS "http://127.0.0.1:$port/healthz" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
echo
if [ -z "$ok" ]; then
  echo "The server didn't answer on port $port. Its log, $dir/serve.log, says why:" >&2
  tail -n 20 "$dir/serve.log" >&2 || true
  exit 1
fi
echo "Scout's MCP server is running on http://127.0.0.1:$port/mcp. What each token sees:"
grep "scoutctl mcp serve:" "$dir/serve.log" | tail -n 3 | sed 's/^/  /'
if [ -n "$token" ]; then
  echo
  echo "$agent's token, shown once (it goes in the connector URL; keep it like a password):"
  echo "  $token"
fi
echo
echo "Next: publish it with Tailscale Funnel, then add the connector:"
echo "  tailscale funnel --bg $port"
echo "  tailscale funnel status        # shows https://<this-mac>.<tailnet>.ts.net"
echo "  Connector URL: https://<this-mac>.<tailnet>.ts.net/mcp/<token>"
