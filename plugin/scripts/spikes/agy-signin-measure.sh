#!/bin/bash
# Spike (runtime-agnostic Phase 2C.4, findings §7.4.5): can a per-run HOME be signed in to Antigravity CLI by
# cloning a signed-in template, the way Scout makes each run's home? The owner runs this in Terminal (~5 minutes).
#
#   1. Makes a throwaway template HOME and starts agy there with no arguments, so you sign in interactively
#      (a browser, and maybe a Keychain prompt). Sign in, then QUIT agy without typing a prompt (no model turn).
#   2. Runs `agy -p /usage` (agy answers it itself: no model turn) in the template, as a control, then in an APFS
#      clone of it at another path, as a run home would be. Each is recorded as signed in, signed out or unclear.
#      You're asked whether a Keychain dialog appeared each time.
#   3. Lists the files the sign-in added under the template HOME: paths, sizes and modes only, never contents, and
#      marks names that look like a credential.
#   4. Lists Keychain items that appeared during the sign-in: their service names only (never accounts or secrets).
#   5. Prints a result block to paste back, deletes the throwaway homes, and leaves the Keychain items alone (it
#      prints how to delete them yourself).
#
# It reads nothing of yours and writes only under its throwaway folder (plus whatever agy itself keeps in the
# Keychain). Your own ~/.gemini is never used: every agy call gets HOME set to the throwaway one, and no Gemini or
# Google key from your environment. Note that agy's self-updater may run on a first start in a new HOME, as it
# does in your own use.
#
# usage: agy-signin-measure.sh
# env:   AGY_BIN (default: agy on PATH, else ~/.local/bin/agy), USAGE_TIMEOUT_S (default 30)
set -uo pipefail

agy="${AGY_BIN:-$(command -v agy 2>/dev/null || echo "$HOME/.local/bin/agy")}"
usage_timeout="${USAGE_TIMEOUT_S:-30}"
if [ ! -x "$agy" ]; then
  echo "agy not found at $agy (set AGY_BIN)" >&2
  exit 2
fi
case "$(uname -s)" in
  Darwin) ;;
  *) echo "this spike is for macOS (Keychain, cp -c)" >&2; exit 2 ;;
esac

# Under your home (where Scout's real template lives), never inside ~/.gemini or Scout's folders.
root=$(mktemp -d "$HOME/.scout-agy-signin-spike.XXXXXX") || exit 2
chmod 700 "$root"
template="$root/template"
clone="$root/runs/clone"
mkdir -p "$template" "$root/runs"
scratch=$(mktemp -d) || exit 2
cleanup() { rm -rf "$root" "$scratch"; }
trap cleanup EXIT

# agy with HOME set to $1 and none of your Gemini/Google settings.
agy_in() {
  local home=$1
  shift
  env -u GEMINI_API_KEY -u GOOGLE_API_KEY -u GOOGLE_GEMINI_BASE_URL -u GOOGLE_APPLICATION_CREDENTIALS \
    -u GOOGLE_CLOUD_PROJECT HOME="$home" "$agy" "$@"
}

# Keychain items' service names (no accounts, no secrets; `security dump-keychain` without -d never shows secrets).
keychain_services() {
  security dump-keychain 2>/dev/null | sed -n 's/^ *"svce"<blob>="\(.*\)"$/\1/p' | sort -u
}

# Every file under $1: "<relative path>\t<size> B\tmode <octal>" (never contents).
list_files() {
  (cd "$1" && find . \( -type f -o -type l \) -print0 | xargs -0 stat -f '%N%t%z B%tmode %Lp' 2>/dev/null) \
    | sed 's|^\./||' | sort
}

# `agy -p /usage` in HOME=$1, cut off after $usage_timeout s: prints signed-in / signed-out / unclear (exit N).
usage_state() {
  local out="$scratch/usage.out" rc
  agy_in "$1" -p /usage </dev/null >"$out" 2>&1 &
  local pid=$!
  ( sleep "$usage_timeout"; kill "$pid" 2>/dev/null ) &
  local watcher=$!
  wait "$pid"
  rc=$?
  kill "$watcher" 2>/dev/null
  wait "$watcher" 2>/dev/null
  if grep -Eiq 'please sign in|authentication required|not signed in|not logged in|sign in again|unauthenticated' "$out"; then
    echo "signed-out (exit $rc)"
  elif [ "$rc" -eq 0 ] && grep -Eiq '(limit remaining|quota).*[0-9]{1,3}%' "$out"; then
    echo "signed-in (exit $rc)"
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

echo "agy: $("$agy" --version 2>/dev/null | head -1)"
echo "Throwaway folder: $root (deleted at the end)"
keychain_services > "$scratch/kc.before"

cat <<'EOF'

=== Step 1 of 2: sign in ===
agy starts now with a fresh HOME. Sign in with your main Google account (the AI Pro one): follow the browser
prompt, and allow any Keychain dialog. When agy shows it is signed in, QUIT it (type /quit, or press Ctrl+C twice).
Don't type a prompt: no model turn is needed.
EOF
read -r -p "Press Return to start agy... " _ </dev/tty
agy_in "$template" </dev/tty >/dev/tty 2>&1
signin_rc=$?
signin_kc=$(ask_yn "Did a Keychain dialog appear during sign-in?")

keychain_services > "$scratch/kc.after"
new_services=$(comm -13 "$scratch/kc.before" "$scratch/kc.after")
files=$(list_files "$template")
credlike=$(printf '%s\n' "$files" | grep -Ei 'cred|token|oauth|auth|account|secret|login|session' || true)

echo
echo "=== Step 2 of 2: is it signed in, here and in a clone? (agy -p /usage: no model turn) ==="
template_state=$(usage_state "$template")
template_kc=$(ask_yn "Did a Keychain dialog appear just now (the template's check)?")
/bin/cp -c -R "$template" "$clone" || { echo "cp -c failed" >&2; exit 1; }
clone_state=$(usage_state "$clone")
clone_kc=$(ask_yn "Did a Keychain dialog appear just now (the clone's check)?")

echo
echo "=================== paste everything from here ==================="
echo "agy-signin-measure $(date '+%Y-%m-%d %H:%M %z'), agy $("$agy" --version 2>/dev/null | head -1)"
echo "sign-in: agy exited $signin_rc; Keychain dialog: $signin_kc"
echo "template (same path as the sign-in): $template_state; Keychain dialog: $template_kc"
echo "clone (APFS clone at another path):   $clone_state; Keychain dialog: $clone_kc"
echo "new Keychain services during sign-in (names only):"
if [ -n "$new_services" ]; then printf '%s\n' "$new_services" | sed 's/^/  /'; else echo "  (none)"; fi
echo "files under the template HOME that look like a credential (path, size, mode; no contents):"
if [ -n "$credlike" ]; then printf '%s\n' "$credlike" | sed 's/^/  /'; else echo "  (none)"; fi
echo "all files under the template HOME outside builtin/ (path, size, mode):"
printf '%s\n' "$files" | grep -v '/builtin/' | sed 's/^/  /'
echo "builtin/ files: $(printf '%s\n' "$files" | grep -c '/builtin/')"
echo "=================== to here ==================="
echo
if [ -n "$new_services" ]; then
  echo "The Keychain items above are left in place. To delete one yourself:"
  printf '%s\n' "$new_services" | while IFS= read -r s; do echo "  security delete-generic-password -s '$s'"; done
fi
echo "The throwaway homes under $root are deleted now."
