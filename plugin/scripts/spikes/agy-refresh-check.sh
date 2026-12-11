#!/bin/bash
# Plan 2C.5, the last open question: does a run home cloned from Scout's signed-in agy template still work once the
# sign-in's access token (1 hour) has expired, i.e. does agy refresh it from the file the clone carries? And after a
# clone has refreshed, does the template's copy still work for the next clone (no refresh-token rotation)?
#
# The owner runs this in Terminal, more than an hour after `scoutctl agent-runtime signin antigravity`. It:
#
#   1. reports how old the template's sign-in file is (never its contents), and stops if it is under an hour old
#      (FORCE=1 runs it anyway, which proves nothing about the refresh);
#   2. twice: makes a run home the way a run does (`scoutctl agent-runtime home prepare`), runs `agy -p /usage` in it
#      (a quota read, no model turn) with a run's environment, says signed in / signed out / can't tell and whether
#      agy rewrote the clone's sign-in file (a refresh) and which files the call added or changed (paths only: a
#      credential besides the sign-in file would show here), then removes the clone;
#   3. says whether the template's sign-in file changed (it must not: a run never writes the template);
#   4. runs `scoutctl agent-runtime install antigravity --check`, which records the answer for health and the
#      runners' check.
#
# Nothing here prints a token, an account or a file's contents. Every agy call gets the updater off, the file token
# store and none of your Gemini/Google API keys.
#
# usage: agy-refresh-check.sh
# env:   AGY_BIN (default: agy on PATH, else ~/.local/bin/agy), SCOUTCTL (default: scoutctl on PATH, else
#        ~/.local/bin/scoutctl), PROBE_TIMEOUT_S (default 60), FORCE=1 (run under an hour)
set -uo pipefail

agy="${AGY_BIN:-$(command -v agy 2>/dev/null || echo "$HOME/.local/bin/agy")}"
scoutctl="${SCOUTCTL:-$(command -v scoutctl 2>/dev/null || echo "$HOME/.local/bin/scoutctl")}"
probe_timeout="${PROBE_TIMEOUT_S:-60}"
template="$HOME/.scout-agent-homes/antigravity/template"
signin_rel=".gemini/antigravity-cli/antigravity-oauth-token"

for bin in "$agy" "$scoutctl"; do
  if [ ! -x "$bin" ]; then
    echo "not found: $bin (set AGY_BIN / SCOUTCTL)" >&2
    exit 2
  fi
done
if [ ! -f "$template/$signin_rel" ]; then
  echo "the template has no sign-in file: run scoutctl agent-runtime signin antigravity first" >&2
  exit 2
fi

mtime() { stat -c %Y "$1" 2>/dev/null || stat -f %m "$1"; }  # GNU first, then BSD/macOS
digest() { shasum -a 256 "$1" 2>/dev/null | cut -d' ' -f1; }    # compared here, never printed

age_min=$(( ($(date +%s) - $(mtime "$template/$signin_rel")) / 60 ))
before=$(digest "$template/$signin_rel")
echo "template sign-in file: ${age_min} min old"
if [ "$age_min" -lt 60 ] && [ "${FORCE:-}" != 1 ]; then
  echo "under an hour old: the access token may still be valid, so this would prove nothing. Re-run later." >&2
  exit 3
fi

# One `agy -p /usage` in HOME=$1, cut off after $probe_timeout s; prints its verdict.
usage_in() {
  local home="$1" cwd out rc pid waited=0
  cwd=$(mktemp -d) && out=$(mktemp) || return 2
  (
    cd "$cwd" || exit 2
    exec env -i PATH="/usr/bin:/bin:/usr/sbin:/sbin" HOME="$home" TERM="${TERM:-dumb}" USER="${USER:-}" \
      LOGNAME="${LOGNAME:-}" TMPDIR="${TMPDIR:-/tmp}" LANG="${LANG:-en_US.UTF-8}" \
      AGY_CLI_DISABLE_AUTO_UPDATE=1 AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 \
      "$agy" -p /usage >"$out" 2>&1 </dev/null
  ) &
  pid=$!
  while kill -0 "$pid" 2>/dev/null; do
    if [ "$waited" -ge "$probe_timeout" ]; then
      kill -TERM "$pid" 2>/dev/null; sleep 1; kill -KILL "$pid" 2>/dev/null
      break
    fi
    sleep 1; waited=$((waited + 1))
  done
  wait "$pid"; rc=$?
  if grep -qi "please sign in\|sign in to use" "$out"; then
    echo "signed out (exit $rc)"
  elif [ "$rc" -eq 0 ] && grep -qi "remaining" "$out"; then
    echo "signed in (exit 0, a quota read)"
  else
    echo "can't tell (exit $rc after ${waited}s)"
  fi
  rm -rf "$cwd" "$out"
}

for n in 1 2; do
  clone=$("$scoutctl" agent-runtime home prepare --runtime antigravity --owner-pid $$) || {
    echo "clone $n: scoutctl couldn't make a run home" >&2
    exit 2
  }
  cloned=$(mtime "$clone/$signin_rel")
  marker=$(mktemp)
  sleep 1
  verdict=$(usage_in "$clone")
  if [ -f "$clone/$signin_rel" ] && [ "$(mtime "$clone/$signin_rel")" != "$cloned" ]; then
    rewrote="agy rewrote the clone's sign-in file (a refresh)"
  else
    rewrote="the clone's sign-in file is unchanged"
  fi
  echo "clone $n: $verdict; $rewrote"
  # Files the agy call added or changed in the clone, as paths (never contents), logs left out.
  changed=$(cd "$clone" && find . -type f -newer "$marker" ! -path '*/log/*' ! -name '*.log' 2>/dev/null | sort)
  echo "clone $n: files the call added or changed: ${changed:-(none)}" | tr '\n' ' '; echo
  rm -f "$marker"
  "$scoutctl" agent-runtime home remove "$clone" --runtime antigravity || echo "clone $n: remove failed: $clone" >&2
done

if [ "$(digest "$template/$signin_rel")" = "$before" ]; then
  echo "template sign-in file: unchanged"
else
  echo "template sign-in file: CHANGED (a run must never write it)"
fi

echo "--- scoutctl agent-runtime install antigravity --check"
"$scoutctl" agent-runtime install antigravity --check
echo "--- paste the lines above back (no tokens or accounts are in them)"
