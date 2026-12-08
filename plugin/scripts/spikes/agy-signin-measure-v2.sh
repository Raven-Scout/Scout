#!/bin/bash
# Spike v2 (runtime-agnostic Phase 2C.4, findings §7.4.5): where does Antigravity CLI keep a sign-in made in a HOME
# that isn't yours, and does a clone of that HOME stay signed in? The owner runs this in Terminal (~10 minutes).
#
# v1 found: the interactive sign-in completed, yet `agy -p /usage` in the same HOME then read as signed out, with
# no new Keychain item and no credential file. agy keeps its token in the login Keychain through /usr/bin/security,
# and with HOME set elsewhere `security` finds no default keychain at all (`SecKeychainCopyDefault: A default
# keychain could not be found`). So the token likely lived only in that agy process. agy also has a file store
# (AGY_CLI_FORCE_FILE_TOKEN_STORAGE). This run tests both, with these steps:
#
#   0. Your own HOME as a positive control: `agy models` and `agy -p /usage` (no model turn), as you use agy today.
#   1. Arm A, agy's default store: a throwaway HOME, an interactive sign-in. Type /usage in that agy session to
#      confirm the sign-in (no model turn), then quit. Then `agy models` and `agy -p /usage` in that HOME, then in an
#      APFS clone of it at another path, the way Scout makes each run's home.
#   2. Arm B, the same with AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 on every call (you can skip it).
#   3. For each HOME: what `security default-keychain` finds there, the files the sign-in added (paths, sizes and
#      modes, never contents), new Keychain service names (names only), and agy's own log lines about auth. Those
#      log lines are filtered to auth words and scrubbed of tokens, emails, long ids and URL query strings.
#   4. A block to paste back. Then the throwaway homes are deleted, and any Keychain items are left for you.
#
# Every agy call gets AGY_CLI_DISABLE_AUTO_UPDATE=1, so the version can't change mid-run (v1 went 1.5.25 -> 1.5.26),
# and none of your Gemini/Google API keys. Only step 0 uses your own ~/.gemini, as `agy` does whenever you run it
# (it adds to agy's log there). Nothing here prints a token, an account or a file's contents.
#
# usage: agy-signin-measure-v2.sh
# env:   AGY_BIN (default: agy on PATH, else ~/.local/bin/agy), PROBE_TIMEOUT_S (default 30)
set -uo pipefail

agy="${AGY_BIN:-$(command -v agy 2>/dev/null || echo "$HOME/.local/bin/agy")}"
probe_timeout="${PROBE_TIMEOUT_S:-30}"
if [ ! -x "$agy" ]; then
  echo "agy not found at $agy (set AGY_BIN)" >&2
  exit 2
fi
case "$(uname -s)" in
  Darwin) ;;
  *) echo "this spike is for macOS (Keychain, cp -c)" >&2; exit 2 ;;
esac

root=$(mktemp -d "$HOME/.scout-agy-signin-spike.XXXXXX") || exit 2
chmod 700 "$root"
scratch=$(mktemp -d) || exit 2
report="$scratch/report"
: >"$report"
cleanup() { rm -rf "$root" "$scratch"; }
trap cleanup EXIT

say() { printf '%s\n' "$*" >>"$report"; }

# agy with HOME=$1, the updater off, none of your Gemini/Google keys; extra VAR=value words before the arguments
# go into its environment (arm B's file-store switch).
agy_in() {
  local home=$1
  shift
  local extra=()
  while [ $# -gt 0 ] && [[ $1 == *=* ]]; do extra+=("$1"); shift; done
  env -u GEMINI_API_KEY -u GOOGLE_API_KEY -u GOOGLE_GEMINI_BASE_URL -u GOOGLE_APPLICATION_CREDENTIALS \
    -u GOOGLE_CLOUD_PROJECT HOME="$home" AGY_CLI_DISABLE_AUTO_UPDATE=1 ${extra[@]+"${extra[@]}"} "$agy" "$@"
}

keychain_services() {
  security dump-keychain 2>/dev/null | sed -n 's/^ *"svce"<blob>="\(.*\)"$/\1/p' | sort -u
}

list_files() {
  (cd "$1" && find . \( -type f -o -type l \) -print0 | while IFS= read -r -d '' f; do
    stat -c $'%n\t%s B\tmode %a' "$f" 2>/dev/null || stat -f '%N%t%z B%tmode %Lp' "$f" 2>/dev/null
  done) | sed 's|^\./||' | grep -v '/builtin/' | sort
}

# What `security` finds as the default keychain with HOME=$1 (a path, or its error), with the home shown as ~.
keychain_seen_from() {
  HOME="$1" security default-keychain 2>&1 | head -1 | sed "s|$1|~|g; s|$HOME|~|g; s/^ *//"
}

# Scrub one stream of log text: tokens, JWTs, emails, long ids, project ids, URL query strings, home paths.
scrub() {
  sed -E \
    -e 's/ya29\.[A-Za-z0-9._-]+/<token>/g' \
    -e 's#1//[A-Za-z0-9._-]+#<token>#g' \
    -e 's/eyJ[A-Za-z0-9._-]+/<jwt>/g' \
    -e 's/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/<email>/g' \
    -e 's#(https?://[^ ?"'"'"']*)\?[^ "'"'"']*#\1?<query>#g' \
    -e 's#projects/[^/ "]+#projects/<id>#g' \
    -e 's/[A-Za-z0-9_-]{32,}/<long>/g' \
    -e "s#$root#<spike>#g; s#$HOME#~#g"
}

# agy's own auth-related log lines under HOME=$1, from files changed after marker $2, filtered then scrubbed.
auth_log_lines() {
  local data="$1/.gemini/antigravity-cli"
  [ -d "$data" ] || { echo "    (no agy data folder)"; return; }
  local lines
  lines=$(find "$data/log" "$data/cli.log" -type f -newer "$2" -print0 2>/dev/null \
    | xargs -0 grep -hEi 'keyring|keychain|token storage|keyringAuth|AuthProvider|ResolveAuthMode|sign.?in|signed|oauth|credential|login|unauthenticated' 2>/dev/null \
    | scrub | cut -c1-240 | tail -40)
  if [ -n "$lines" ]; then printf '%s\n' "$lines" | sed 's/^/    /'; else echo "    (none)"; fi
}

# Run agy with HOME=$1 (and extra VAR=value words), cut off after $probe_timeout s; prints a verdict.
# The second word decides the probe: `models` or `usage`.
probe() {
  local home=$1 kind=$2
  shift 2
  local out="$scratch/probe.out" rc args
  if [ "$kind" = models ]; then args=(models); else args=(-p /usage); fi
  agy_in "$home" "$@" "${args[@]}" </dev/null >"$out" 2>&1 &
  local pid=$!
  ( sleep "$probe_timeout"; kill "$pid" 2>/dev/null ) &
  local watcher=$!
  wait "$pid"
  rc=$?
  kill "$watcher" 2>/dev/null
  wait "$watcher" 2>/dev/null
  if grep -Eiq 'please sign in|authentication required|not signed in|not logged in|sign in again|unauthenticated' "$out"; then
    echo "signed-out (exit $rc)"
  elif [ "$rc" -eq 0 ] && { [ "$kind" = models ] || grep -Eiq '(limit remaining|quota).*[0-9]{1,3}%' "$out"; }; then
    echo "signed-in (exit $rc)"
  elif [ "$rc" -eq 143 ]; then
    echo "no answer in ${probe_timeout}s (killed)"
  else
    echo "unclear (exit $rc)"
  fi
  rm -f "$out"
}

ask_yn() {
  local reply
  while true; do
    read -r -p "$1 [y/n] " reply </dev/tty
    case "$reply" in
      y|Y) echo yes; return ;;
      n|N) echo no; return ;;
    esac
  done
}

# One arm: $1 its name, $2.. VAR=value words for every agy call (none for arm A).
arm() {
  local name=$1
  shift
  local template="$root/$name/template" clone="$root/$name/runs/clone" mark="$root/$name/mark"
  mkdir -p "$template" "$root/$name/runs"
  touch "$mark"
  keychain_services >"$scratch/kc.before"
  cat <<EOF

=== Arm $name: sign in${*:+ (with $*)} ===
agy starts now with a fresh HOME. Sign in with your main Google account: follow the browser prompt, and allow any
Keychain dialog. Then type /usage and press Return: agy answers it itself (no model turn). Check it shows your
limits, then QUIT agy (/quit, or Ctrl+C twice). Don't type any other prompt.
EOF
  read -r -p "Press Return to start agy... " _ </dev/tty
  agy_in "$template" "$@" </dev/tty >/dev/tty 2>&1
  local signin_rc=$?
  local shown kc_dialog
  shown=$(ask_yn "Did /usage in that session show your limits (so it was signed in)?")
  kc_dialog=$(ask_yn "Did a Keychain dialog appear during the sign-in?")
  keychain_services >"$scratch/kc.after"
  local new_services
  new_services=$(comm -13 "$scratch/kc.before" "$scratch/kc.after")
  echo "Checking the template, then a clone (up to $((4 * probe_timeout))s)..."
  local t_models t_usage c_models c_usage
  t_models=$(probe "$template" models "$@")
  t_usage=$(probe "$template" usage "$@")
  /bin/cp -c -R "$template" "$clone" || { echo "cp -c failed" >&2; exit 1; }
  c_models=$(probe "$clone" models "$@")
  c_usage=$(probe "$clone" usage "$@")
  local later_dialog
  later_dialog=$(ask_yn "Did a Keychain dialog appear during those checks?")

  say ""
  say "arm $name${*:+ ($*)}:"
  say "  sign-in: agy exited $signin_rc; /usage in the session showed limits: $shown; Keychain dialog: $kc_dialog"
  say "  security default-keychain with this HOME: $(keychain_seen_from "$template")"
  say "  template: models $t_models; -p /usage $t_usage"
  say "  clone:    models $c_models; -p /usage $c_usage"
  say "  Keychain dialog during the checks: $later_dialog"
  say "  new Keychain services (names only): ${new_services:-(none)}"
  say "  files outside builtin/ (path, size, mode):"
  list_files "$template" | sed 's/^/    /' >>"$report"
  say "  agy's auth log lines (template and clone, scrubbed):"
  { auth_log_lines "$template" "$mark"; auth_log_lines "$clone" "$mark"; } >>"$report"
}

version_before=$("$agy" --version 2>/dev/null | head -1)
echo "agy: $version_before"
echo "Throwaway folder: $root (deleted at the end)"

echo
echo "=== Step 0: your own HOME, as a positive control (no model turn) ==="
own_mark="$scratch/own.mark"
touch "$own_mark"
say "own HOME (positive control):"
say "  security default-keychain: $(keychain_seen_from "$HOME")"
say "  models $(probe "$HOME" models); -p /usage $(probe "$HOME" usage)"
say "  agy's auth log lines (scrubbed):"
auth_log_lines "$HOME" "$own_mark" >>"$report"

arm A
if [ "$(ask_yn "Run arm B too (the same with agy's file token store forced on)?")" = yes ]; then
  arm B AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1
else
  say ""
  say "arm B: skipped"
fi

echo
echo "=================== paste everything from here ==================="
echo "agy-signin-measure-v2 $(date '+%Y-%m-%d %H:%M %z'), agy $version_before -> $("$agy" --version 2>/dev/null | head -1)"
cat "$report"
echo "=================== to here ==================="
echo
echo "Any Keychain items listed above are left in place. To delete one yourself: security delete-generic-password -s '<name>'"
echo "The throwaway homes under $root are deleted now."
