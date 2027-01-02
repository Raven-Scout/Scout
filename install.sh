#!/bin/bash
# Scout one-command installer.
#   curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash
# Installs the plugin + engine, then runs `scoutctl setup` (your details, connectors,
# the vault, the schedule). Re-running it on an existing vault upgrades it.
#
# Flags: --check  (verify preconditions only; make no changes)
#        -h, --help  (print the usage below and exit; keep that text in step with this comment)
# Anything else goes to `scoutctl setup`, e.g. headless:
#   curl -fsSL …/install.sh | bash -s -- --yes --name "Alex" --email alex@example.com
# Environment: SCOUT_SKIP_TRY set to any non-empty value (e.g. SCOUT_SKIP_TRY=1) skips the first look
# (`scoutctl try`) the installer runs before setup on a first install: at a terminal, with no arguments,
# no SCOUT_DATA_DIR, no ~/Scout and no Scout engine set up yet. It shows what it found and asks before
# it sends anything to Claude. Set it on bash, not curl:
#   curl -fsSL …/install.sh | SCOUT_SKIP_TRY=1 bash
# SCOUT_NO_RELEASE_CHECK=1 (or DO_NOT_TRACK=1) skips the release check below, which
# downloads one public file from GitHub Releases. Set it on bash, not curl:
#   curl -fsSL …/install.sh | SCOUT_NO_RELEASE_CHECK=1 bash
if [ -z "${BASH_VERSION:-}" ]; then
  echo "run this installer with bash: curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash" >&2
  exit 1
fi
set -euo pipefail

MARKETPLACE="Raven-Scout/Scout"
PLUGIN_ID="scout@scout-plugin"
CHECK_ONLY=0
if [ "${1:-}" = "--check" ]; then CHECK_ONLY=1; shift; fi
# Help comes before every precondition and install step: asking for usage
# must never install anything.
case "${1:-}" in
  -h | --help)
    cat <<'EOF'
Scout one-command installer.
  curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash
Installs the plugin + engine, then runs `scoutctl setup` (your details, connectors,
the vault, the schedule). Re-running it on an existing vault upgrades it.

Flags: --check  (verify preconditions only; make no changes)
       -h, --help  (print this usage and exit)
Anything else goes to `scoutctl setup`, e.g. headless:
  curl -fsSL …/install.sh | bash -s -- --yes --name "Alex" --email alex@example.com
Environment: SCOUT_SKIP_TRY=1 skips the first look (`scoutctl try`) that a first install
runs before setup. Set it on bash, not curl:
  curl -fsSL …/install.sh | SCOUT_SKIP_TRY=1 bash
SCOUT_NO_RELEASE_CHECK=1 (or DO_NOT_TRACK=1) skips the release check,
which downloads one public file from GitHub Releases. Set it on bash, not curl:
  curl -fsSL …/install.sh | SCOUT_NO_RELEASE_CHECK=1 bash
EOF
    exit 0
    ;;
esac

# The native Claude Code and uv installers both put binaries in ~/.local/bin,
# which a fresh login shell may not have on PATH yet. Setup puts the `scoutctl` command there
# too, so remember whether the user's own PATH has it: if not, the closing text says how to add it.
case ":$PATH:" in *":$HOME/.local/bin:"*) local_bin_on_path=1 ;; *) local_bin_on_path=0 ;; esac
export PATH="$HOME/.local/bin:$PATH"
# Then keep only absolute entries. A relative one (`.`, `./bin`, `node_modules/.bin`, or an empty
# one, which also means the working directory) would let a claude, git, uv or python3 planted in
# whatever folder this runs from stand in for the real one, here and in everything it starts.
# A leading `~` becomes $HOME, as bash's own PATH search reads it.
safe_path=""
IFS=: read -r -a path_entries <<<"$PATH" || true
for path_entry in ${path_entries[@]+"${path_entries[@]}"}; do
  case "$path_entry" in \~ | \~/*) [ -z "${HOME:-}" ] || path_entry="$HOME${path_entry#"~"}" ;; esac
  case "$path_entry" in /*) safe_path="${safe_path:+$safe_path:}$path_entry" ;; esac
done
export PATH="${safe_path:-/usr/bin:/bin}"
unset safe_path path_entries path_entry

have() { command -v "$1" >/dev/null 2>&1; }
fail() { echo "error: $*" >&2; exit 1; }

# Where Claude Code records added marketplaces. Overridable so the check below can
# be exercised against fixture files without touching a real Claude Code config.
KNOWN_MARKETPLACES="${SCOUT_KNOWN_MARKETPLACES:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plugins/known_marketplaces.json}"

# Raven-Scout/Scout is the former Raven-Scout/scout-plugin repo, renamed when the
# app moved in; GitHub redirects the old name, so a `scout-plugin` marketplace
# that still says Raven-Scout/scout-plugin keeps updating and needs nothing. A
# marketplace pointing at any OTHER repo would get a failing `marketplace add`
# (the name is taken) and an `update` that never sees this repo — so detect that
# and print the re-point commands instead of reporting a success that isn't one.
# Never remove the marketplace from here: removing it uninstalls the plugin a
# user's scheduled runs depend on.
# Usage: check_marketplace_source <known_marketplaces.json>
# Returns 0 to continue (no entry, this repo under either name, a local
# directory, or an unreadable file), 1 when the user has to re-point first.
check_marketplace_source() {
  local file="$1" src repo
  local -a py
  [ -f "$file" ] || return 0
  if command -v uv >/dev/null 2>&1; then
    py=(uv run --no-project --quiet python)
  elif command -v python3 >/dev/null 2>&1; then
    py=(python3)
  else
    echo "note: no Python available to read $file; skipping the marketplace-source check." >&2
    return 0
  fi
  # Prints one line: absent | unreadable | github <owner/repo> | directory <path> | other <kind>
  src="$("${py[@]}" -c '
import json, re, sys
try:
    entry = json.load(open(sys.argv[1], encoding="utf-8")).get("scout-plugin")
except Exception:
    print("unreadable")
    sys.exit(0)
if not isinstance(entry, dict):
    print("absent")
    sys.exit(0)
src = entry.get("source") if isinstance(entry.get("source"), dict) else {}
kind = src.get("source")
if kind == "github":
    print("github " + str(src.get("repo", "")))
elif kind == "git":
    m = re.match(r"(?:https://|git@)github\.com[/:]([^/]+/[^/]+?)(?:\.git)?/?$", str(src.get("url", "")))
    print("github " + m.group(1) if m else "other git")
elif kind == "directory":
    print("directory " + str(src.get("path", "")))
else:
    print("other " + str(kind))
' "$file" 2>/dev/null || echo unreadable)"
  case "$src" in
    absent) return 0 ;;
    "github "*)
      repo="${src#github }"
      # GitHub owner/repo names are case-insensitive. raven-scout/scout-plugin is
      # this repo's former name, which GitHub redirects here.
      case "$(printf '%s' "$repo" | tr '[:upper:]' '[:lower:]')" in
        raven-scout/scout | raven-scout/scout-plugin) return 0 ;;
      esac
      cat >&2 <<EOF
error: your Claude Code marketplace "scout-plugin" points at $repo.
       Scout lives in Raven-Scout/Scout, and installing from another repo
       would leave you on a version that doesn't get Scout's updates.
       Re-point it, then re-run this installer:

           claude plugin marketplace remove scout-plugin
           claude plugin marketplace add Raven-Scout/Scout
           claude plugin install scout@scout-plugin

       (The remove uninstalls the plugin until the install line puts it back;
       your vault in ~/Scout is not touched.)
EOF
      return 1 ;;
    "directory "*)
      echo "note: your \"scout-plugin\" marketplace is a local directory (${src#directory }) — using it as is."
      echo "      If that is a pre-monorepo scout-plugin checkout, \`git pull\` it: the repo is now Raven-Scout/Scout"
      echo "      (the old URL redirects), and the pull brings it to the current layout."
      return 0 ;;
    unreadable)
      echo "note: could not read $file; skipping the marketplace-source check." >&2
      return 0 ;;
    *)
      echo "note: your \"scout-plugin\" marketplace has an unrecognised source ($src) — leaving it as is." >&2
      return 0 ;;
  esac
}

# --- preconditions ---
# Git Bash, MSYS2 or Cygwin: bash on Windows itself. Stop before the plugin is installed: the engine can't
# run there, and the plugin's hooks would then run in every Claude Code session on that computer.
case "$(uname -s)" in
  MINGW* | MSYS* | CYGWIN*)
    fail "Scout doesn't run on Windows itself. It can run in WSL 2, Windows' Linux environment.
       Open your WSL terminal and run this installer there. How to set it up:
       https://github.com/Raven-Scout/Scout/blob/main/docs/windows-wsl.md" ;;
esac
# On a fresh Mac, /usr/bin/git and /usr/bin/python3 exist but are stubs that pop
# the Command Line Tools installer when first run — so `command -v git` passes and
# the dialog would interrupt us mid-install. Check the real thing up front.
if [ "$(uname -s)" = "Darwin" ] && ! xcode-select -p >/dev/null 2>&1; then
  [ "$CHECK_ONLY" = 1 ] || xcode-select --install >/dev/null 2>&1 || true
  fail "Apple's Command Line Tools are required (they provide git).
       A system dialog should have opened — click Install, wait for it to finish,
       then re-run this installer."
fi
have claude || fail "Claude Code not found. Install it first: https://docs.claude.com/claude-code
       then run \`claude\` once to sign in, and re-run this installer."
have git    || fail "git is required."
# On Linux the schedule is a crontab block. Say so here: without `crontab`, setup would ask
# every question and then stop halfway through creating the vault. --no-jobs schedules nothing.
no_jobs=0
for arg in "$@"; do [ "$arg" != "--no-jobs" ] || no_jobs=1; done
if [ "$(uname -s)" = "Linux" ] && [ "$no_jobs" = 0 ] && ! have crontab; then
  fail "cron is required: Scout's scheduled runs start from your crontab, and there is no \`crontab\` command.
       Install it, make sure its service is running, then re-run this installer:
         Debian, Ubuntu:  sudo apt install cron
         Fedora, RHEL:    sudo dnf install cronie && sudo systemctl enable --now crond
         Arch:            sudo pacman -S cronie && sudo systemctl enable --now cronie
       To install without scheduled runs, pass --no-jobs."
fi
if ! have uv; then
  echo "uv not found — installing (https://docs.astral.sh/uv)…"
  [ "$CHECK_ONLY" = 1 ] || curl -fsSL https://astral.sh/uv/install.sh | sh
fi

check_marketplace_source "$KNOWN_MARKETPLACES" || exit 1

if [ "$CHECK_ONLY" = 1 ]; then
  echo "preconditions OK (claude, git present; uv $(have uv && echo present || echo 'will-install'))"
  exit 0
fi
have uv || fail "uv install did not land on PATH (expected ~/.local/bin/uv). Open a new terminal and re-run."

# --- plugin + engine ---
echo "Adding the Scout marketplace…"
claude plugin marketplace add "$MARKETPLACE" 2>/dev/null || claude plugin marketplace update scout-plugin
echo "Installing the Scout plugin…"
claude plugin install "$PLUGIN_ID"
# On a re-run, install leaves the old version registered; update switches it. The
# installer installs at user scope, so that is the scope to update.
if ! claude plugin update "$PLUGIN_ID" --scope user >/dev/null 2>&1; then
  echo "warning: could not switch the registered Scout plugin to the new version." >&2
  echo "         Run: claude plugin update $PLUGIN_ID --scope user, then restart Claude Code." >&2
fi

# Resolve the installed plugin root. `claude plugin list --json` has emitted both a
# top-level list and a {"plugins": {...}} map across versions — accept either.
# uv provides the interpreter, so this works with no system Python.
ROOT="$(claude plugin list --json 2>/dev/null | uv run --no-project --quiet python -c '
import json, sys
data = json.load(sys.stdin)
entries = data if isinstance(data, list) else [p for ps in data.get("plugins", {}).values() for p in ps]
paths = [p["installPath"] for p in entries if p.get("id") == sys.argv[1] or "/scout-plugin/" in p.get("installPath", "")]
print(paths[0] if paths else "")
' "$PLUGIN_ID" 2>/dev/null || true)"
# Fallback: the marketplace cache layout (~/.claude/plugins/cache/scout-plugin/scout/<version>).
if [ -z "$ROOT" ]; then
  ROOT="$(ls -d "$HOME"/.claude/plugins/cache/scout-plugin/scout/*/ 2>/dev/null | sort -V | tail -1 || true)"
  ROOT="${ROOT%/}"
fi
[ -n "$ROOT" ] && [ -f "$ROOT/scripts/install-venv.sh" ] \
  || fail "the Scout plugin installed, but its folder could not be located.
       Run \`claude plugin list\` to confirm it is installed, then re-run this installer."

echo "Setting up the engine (one-time, ~1 minute)…"
bash "$ROOT/scripts/install-venv.sh" \
  || fail "engine setup failed (see the output above). Retry with:
       bash \"$ROOT/scripts/install-venv.sh\""
"$ROOT/.venv/bin/scoutctl" --help >/dev/null 2>&1 \
  || fail "engine installed but scoutctl does not run. Retry with:
       bash \"$ROOT/scripts/install-venv.sh\""

# --- release check ---
# Download the latest release's scout-release.json and compare its version with the plugin just
# installed, so a marketplace that hasn't caught up shows here rather than as a silently old Scout.
# GitHub counts downloads of each release file; that public total is how the project counts
# installer runs (PRIVACY.md, "The installer's version check"). It is a plain GET of a public
# file: -q ignores ~/.curlrc, so no user agent, header, cookie or retry setting from it rides
# along, and there is no query string. Proxies set in the environment (https_proxy, …) still
# apply. Best effort: one try, 5 seconds at most, and a failure never stops the install.
# SCOUT_NO_RELEASE_CHECK=1 or DO_NOT_TRACK=1 skips it.
release_check() {
  local url="${SCOUT_RELEASE_MANIFEST_URL:-https://github.com/$MARKETPLACE/releases/latest/download/scout-release.json}"
  local manifest verdict installed latest
  [ -z "${SCOUT_NO_RELEASE_CHECK:-}" ] || return 0
  case "${DO_NOT_TRACK:-}" in 1 | true | yes) return 0 ;; esac
  have curl || return 0
  manifest="$(curl -q -fsSL --proto-redir =https --connect-timeout 3 --max-time 5 --max-filesize 65536 \
    "$url" 2>/dev/null)" || {
    echo "note: could not reach GitHub Releases to check for a newer Scout; continuing."
    return 0
  }
  # Prints "<current|behind|ahead> <installed> <latest>", or nothing when either side is unreadable.
  # Only plain version strings get through, so nothing from the network reaches the terminal as is.
  verdict="$(printf '%s' "$manifest" | uv run --no-project --quiet python -I -c '
import json, re, sys
try:
    latest = json.load(sys.stdin).get("version")
    installed = json.load(open(sys.argv[1], encoding="utf-8")).get("version")
except Exception:
    sys.exit(0)
release = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})")
plugin = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})(?:-[0-9A-Za-z.]{1,40})?")
if not (isinstance(latest, str) and release.fullmatch(latest)):
    sys.exit(0)
if not (isinstance(installed, str) and plugin.fullmatch(installed)):
    sys.exit(0)
have = tuple(map(int, plugin.fullmatch(installed).groups()))
want = tuple(map(int, release.fullmatch(latest).groups()))
print("behind" if want > have else "ahead" if have > want else "current", installed, latest)
' "$ROOT/.claude-plugin/plugin.json" 2>/dev/null || true)"
  read -r verdict installed latest <<<"$verdict" || true
  case "$verdict" in
    current) echo "Scout $installed is the latest release." ;;
    behind)
      cat >&2 <<EOF
warning: this installed Scout $installed, but the latest release is $latest.
         The plugin marketplace can take a few minutes to catch up with a new release.
         Setup continues with $installed. To move to $latest later, run /scout-update
         in Claude Code, or re-run this installer.
EOF
      ;;
    # ahead: a release candidate or a local checkout newer than the latest release. Nothing to say.
  esac
}
release_check

echo
echo "✅ Scout plugin + engine installed."
if [ "$(uname -s)" = "Darwin" ]; then
  echo "   Prefer a Mac app? Download Scout.app from https://raven-scout.github.io/Scout/ — it adopts this install."
fi
if [ "$local_bin_on_path" = 0 ] && [ "$no_jobs" = 0 ]; then
  echo "   Setup adds a \`scoutctl\` command in ~/.local/bin, which isn't on your PATH. To run it by name,"
  echo "   add this line to your shell's startup file (~/.zshrc or ~/.bashrc) and open a new terminal:"
  echo "     export PATH=\"\$HOME/.local/bin:\$PATH\""
fi
echo

# --- first look ---
# A first run with a person at the keyboard and no vault yet shows what Scout finds on this machine
# before it asks any questions. `scoutctl try` needs no connectors and never stops the install.
# "A person is there" is judged as setup judges it: under `curl | bash` stdin is the pipe, so test that
# stdout is a terminal and that the controlling terminal (SCOUT_TTY_DEVICE, default /dev/tty; a test seam)
# can really be opened. SCOUT_SKIP_TRY (any non-empty value) skips it. So does any argument: they are
# setup's (--yes, --vault, a typo), and setup should answer them first. So does a vault named by
# SCOUT_DATA_DIR, a ~/Scout of any kind, or an engine already set up here (engine.json; its vault can be
# anywhere): try only seeds a ~/Scout that doesn't exist. An engine older than `try` skips it too.
# try's stdin is the terminal, never the piped script: it asks there before it sends anything to Claude,
# and Enter, end of input or Ctrl-C all mean nothing is sent.
# The trap covers the moments before try can answer Ctrl-C itself (its Python is still starting): without
# it, that Ctrl-C would end this script too, and setup would never run. Setup gets the default back.
run_try=1
trap 'run_try=0' INT
[ "$#" = 0 ] || run_try=0
[ -z "${SCOUT_SKIP_TRY:-}" ] || run_try=0
[ -z "${SCOUT_DATA_DIR:-}" ] || run_try=0
[ -t 1 ] || run_try=0
{ : <"${SCOUT_TTY_DEVICE:-/dev/tty}"; } 2>/dev/null || run_try=0
for existing in "$HOME/Scout" "$HOME/.local/state/scout/engine.json"; do
  if [ -e "$existing" ] || [ -L "$existing" ]; then run_try=0; fi
done
if [ "$run_try" = 1 ] && "$ROOT/.venv/bin/scoutctl" try --help </dev/null >/dev/null 2>&1; then
  echo "First, a look at what's already on this computer. Nothing is sent to Claude unless you say yes."
  echo "Ctrl-C skips it. To install without it:"
  echo "  curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | SCOUT_SKIP_TRY=1 bash"
  echo
  [ "$run_try" = 0 ] || "$ROOT/.venv/bin/scoutctl" try --from-installer <"${SCOUT_TTY_DEVICE:-/dev/tty}" || true
  echo
fi
trap - INT

exec "$ROOT/.venv/bin/scoutctl" setup --managed-by install.sh "$@"
