#!/bin/sh
# Run Scout's MCP server on this Mac, over the vault here (docs/mcp-server.md, "On your Mac").
#
#   sh mac-setup.sh [agent]        set up or update; agent defaults to duet
#   sh mac-setup.sh --uninstall    stop the server and remove its launchd job
#
# What it does, all under ~/.scout-mcp (nothing else changes):
# - installs the engine into its own venv there, so the scoutctl your scheduled runs use stays as it is;
# - makes a token for the agent (printed once) and keeps only its hash, in ~/.scout-mcp/tokens;
# - installs a launchd job that runs `scoutctl mcp serve` on 127.0.0.1 and restarts it if it stops;
# - with SCOUT_MCP_INBOX, clones the agent's inbox there, so the agent can propose changes for you to review.
# It doesn't touch Tailscale: the steps it prints at the end publish the port.
#
# Environment: SCOUT_REF (the engine branch or tag to install, default stable), SCOUT_MCP_PORT (8765),
# SCOUT_MCP_VAULT (the vault, default: the one scoutctl finds, as `scoutctl kb vault` does),
# SCOUT_MCP_INBOX (owner/name of the agent's inbox repository; link it and make its key first, as the
# script says if they're missing).
set -eu

label="com.raven-scout.mcp"
dir="$HOME/.scout-mcp"
plist="$HOME/Library/LaunchAgents/$label.plist"
domain="gui/$(id -u)"
port="${SCOUT_MCP_PORT:-8765}"
ref="${SCOUT_REF:-stable}"
launchctl="${LAUNCHCTL:-launchctl}"
# A value written into the launchd plist, escaped for XML (a path may hold & or <).
xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

if [ "${1:-}" = "--uninstall" ]; then
  "$launchctl" bootout "$domain/$label" 2>/dev/null || true
  rm -f "$plist"
  # The engine-version record `bootstrap doctor` reads (#946): with no server, it must not outlive it.
  rm -f "$HOME/.local/state/scout/mcp-server-$port.json"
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

inbox_args=""
inbox_repo="${SCOUT_MCP_INBOX:-}"
if [ -n "$inbox_repo" ]; then
  key=""
  for k in "$HOME/.scout-secrets/delegate-mirrors/"*-"$agent".inbox; do
    [ -f "$k" ] && [ -f "$k.known_hosts" ] || continue
    if [ -n "$key" ]; then  # one per vault: two means two vaults linked this agent, and which is meant is unclear
      echo "Two inbox keys for $agent on this Mac: $key and $k. Remove the one no vault uses, then run this again." >&2
      exit 1
    fi
    key="$k"
  done
  if [ -z "$key" ]; then
    echo "No inbox key for $agent on this Mac yet. With the scoutctl your scheduled runs use, run:" >&2
    echo "  scoutctl delegate inbox $agent --create-repo $inbox_repo   # once: a private repo for its proposals" >&2
    echo "  scoutctl delegate key $agent --inbox                       # the key that pushes to it" >&2
    echo "then run this again with SCOUT_MCP_INBOX=$inbox_repo." >&2
    exit 1
  fi
  case "$key$dir" in *"'"*)  # they are quoted with ' below
    echo "A path here holds a ' ($key, $dir); move it, then run this again." >&2
    exit 1 ;;
  esac
  ssh_cmd="ssh -i '$key' -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile='$key.known_hosts'"
  clone="$dir/inbox-$agent"
  if [ ! -d "$clone/.git" ]; then
    echo "Cloning $inbox_repo into $clone..."
    GIT_SSH_COMMAND="$ssh_cmd" git clone --quiet "git@github.com:$inbox_repo.git" "$clone"
  fi
  git -C "$clone" config core.sshCommand "$ssh_cmd"
  inbox_args="    <string>--inbox</string>
    <string>$agent=$(xml "$clone")</string>"
elif [ -d "$dir/inbox-$agent/.git" ]; then
  # set up before: keep proposing from it
  inbox_args="    <string>--inbox</string>
    <string>$agent=$(xml "$dir/inbox-$agent")</string>"
fi

repo_args=""
if [ -n "${SCOUT_MCP_VAULT:-}" ]; then
  repo_args="    <string>--repo</string>
    <string>$(xml "$SCOUT_MCP_VAULT")</string>"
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
    <string>$(xml "$scoutctl")</string>
    <string>mcp</string>
    <string>serve</string>
    <string>--tokens</string>
    <string>$(xml "$dir/tokens")</string>
    <string>--port</string>
    <string>$port</string>
$repo_args
$inbox_args
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>$(xml "$HOME")</string>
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
  <string>$(xml "$dir/serve.log")</string>
  <key>StandardErrorPath</key>
  <string>$(xml "$dir/serve.log")</string>
</dict>
</plist>
EOF

# launchd can refuse the new job ("Bootstrap failed: 5: Input/output error") while the old server is still
# shutting down, which it gives 20 seconds, so keep trying a little longer than that.
load_job() {
  "$launchctl" bootout "$domain/$label" 2>/dev/null || true
  tries=1
  until why="$("$launchctl" bootstrap "$domain" "$plist" 2>&1)"; do
    if [ "$tries" -ge 30 ]; then
      echo "launchd didn't start the server, so it is stopped now: $why" >&2
      echo "Start it with: launchctl bootstrap $domain \"$plist\"" >&2
      return 1
    fi
    tries=$((tries + 1))
    sleep 1
  done
}
load_job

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
if [ -n "$inbox_args" ]; then
  echo "$agent can propose changes. Take and review them with this engine, which knows every kind it proposes:"
  echo "  $scoutctl inbox pull && $scoutctl inbox review"
fi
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
