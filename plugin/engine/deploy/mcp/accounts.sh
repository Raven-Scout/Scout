#!/bin/sh
# Host several people's mirrors in one container: docs/hosting.md. Installed in the image as `scout-mcp-accounts`.
#
#   serve           what the container runs: clone every mirror, keep them current, serve them (`accounts` mode)
#   sync            clone or update every mirror once
#   apply           check a new accounts file from standard input, then put it in place of the old one
#   check [SECS]    exit 1 when the accounts file doesn't load or a mirror's last sync is older (default 3600)
#   backup          write what can't be cloned again to standard output, as a .tar.gz
#   restore         read such a backup from standard input into an empty data folder
#
# The data folder (SCOUT_MCP_DATA, default /srv/scout) holds config/accounts.yaml, vaults/<account> and state/.
# The mirrors file (SCOUT_MCP_MIRRORS, default /run/secrets/scout-mirrors) is the only secret: one line per account,
# `<account> <owner>/<mirror> <GitHub token that can only read that repository>`. It is never copied anywhere else.
set -eu
umask 077

data="${SCOUT_MCP_DATA:-/srv/scout}"
mirrors="${SCOUT_MCP_MIRRORS:-/run/secrets/scout-mirrors}"
accounts="$data/config/accounts.yaml"

say() { echo "scout-mcp-accounts: $*" >&2; }
die() { say "$*"; exit 1; }

# git, able to read one repository and to check out no links (a pushed symlink arrives as a small text file). The
# token is in this one command's environment: never an argument, a URL, a .git/config or the server's environment.
git_as() {
  basic=$(printf 'x-access-token:%s' "$1" | base64 | tr -d '\n')
  shift
  GIT_CONFIG_COUNT=2 \
    GIT_CONFIG_KEY_0="http.https://github.com/.extraheader" GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $basic" \
    GIT_CONFIG_KEY_1=core.symlinks GIT_CONFIG_VALUE_1=false \
    GIT_TERMINAL_PROMPT=0 timeout 600 git "$@" 9>&-
}

# Run "$1 <account> <repo> <token>" for every line of the mirrors file; fail if any of them did. A bad line is named
# by its number only: its fields may be in the wrong order, and one of them is a token.
each_mirror() {
  [ -r "$mirrors" ] || { say "can't read $mirrors"; return 1; }
  failed=0 n=0
  while read -r account repo token rest || [ -n "$account" ]; do
    n=$((n + 1))
    case "$account" in '' | '#'*) continue ;; esac
    ok=1
    case "$account" in -* | *[!a-z0-9-]*) ok=0 ;; esac
    case "$repo" in */*/* | /* | */ | *..* | *[!A-Za-z0-9._/-]*) ok=0 ;; */*) ;; *) ok=0 ;; esac
    if [ "$ok" = 0 ] || [ -z "$token" ] || [ -n "$rest" ]; then
      say "line $n of the mirrors file isn't \`<account> <owner>/<mirror> <token>\`"
      failed=1
      continue
    fi
    "$1" "$account" "$repo" "$token" </dev/null || failed=1
  done <"$mirrors"
  [ "$failed" = 0 ]
}

sync_one() {
  vault="$data/vaults/$1" new="$data/vaults/.new-$1" url="https://github.com/$2.git"
  if [ ! -e "$vault" ]; then
    rm -rf "$new"
    git_as "$3" clone --quiet -c core.symlinks=false "$url" "$new" && mv "$new" "$vault" ||
      { say "$1: the clone failed"; return 1; }
  elif [ "$(git -C "$vault" config --local remote.origin.url)" != "$url" ]; then
    say "$1: $vault is a clone of another repository; move it away to clone this one"
    return 1
  else
    # Take whatever the owner's computer last pushed, force-pushes included.
    git_as "$3" -C "$vault" fetch --quiet origin HEAD && git_as "$3" -C "$vault" reset --quiet --hard FETCH_HEAD ||
      { say "$1: the update failed; its last copy is still served"; return 1; }
  fi
  date +%s >"$data/state/$1.synced"
}

sync() {
  mkdir -p "$data/config" "$data/vaults" "$data/state"
  exec 9>"$data/state/sync.lock"
  flock 9 # one sync at a time: the loop's, and one run by hand
  each_mirror sync_one && done=0 || done=1
  exec 9>&-
  return "$done"
}

# Put the accounts file at "$1" in place, once the engine can load it. A rename, so the server never reads half of one.
install_accounts() {
  scoutctl mcp check-accounts "$1" && mv "$1" "$accounts"
}

apply() {
  mkdir -p "$data/config"
  new="$data/config/.accounts.new"
  cat >"$new"
  install_accounts "$new" || { rm -f "$new"; die "not applied: the old accounts file is still in place"; }
  say "applied"
}

age_one() {
  last=$(cat "$data/state/$1.synced" 2>/dev/null || echo 0)
  age=$(($(date +%s) - last))
  if [ "$last" = 0 ]; then
    say "$1: never synced"
  elif [ "$age" -gt "$max_age" ]; then
    say "$1: last synced ${age}s ago"
  else
    echo "  $1: synced ${age}s ago"
    return 0
  fi
  return 1
}

check() {
  max_age="${1:-3600}" bad=0
  scoutctl mcp check-accounts "$accounts" || bad=1
  each_mirror age_one || bad=1
  return "$bad"
}

# The accounts file, each vault's audit log, and which account reads which repository (without the tokens). Not the
# notes: they are clones, and each owner's Scout holds the original.
backup() {
  [ ! -t 1 ] || die "backup writes a .tar.gz to standard output: send it to a file"
  [ -f "$accounts" ] || die "no $accounts to back up"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  mkdir "$tmp/audit"
  cp "$accounts" "$tmp/accounts.yaml"
  date -u +%Y-%m-%dT%H:%M:%SZ >"$tmp/made-at"
  : >"$tmp/mirrors"
  each_mirror list_one >"$tmp/mirrors" || die "no backup written: fix the mirrors file first"
  for vault in "$data"/vaults/*; do
    logs="$vault/.scout-logs"
    if [ -d "$logs" ] && [ ! -L "$logs" ] && [ -f "$logs/kb-reads.jsonl" ] && [ ! -L "$logs/kb-reads.jsonl" ]; then
      cp "$logs/kb-reads.jsonl" "$tmp/audit/${vault##*/}.jsonl"
    fi
  done
  tar -C "$tmp" -czf - accounts.yaml made-at mirrors audit
}
list_one() { echo "$1 $2"; }

restore() {
  [ ! -e "$accounts" ] || die "refused: $accounts exists; restore into an empty data folder"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  mkdir "$tmp/in"
  cat >"$tmp/backup"
  listed=$(tar -tvzf "$tmp/backup") || die "that isn't a backup this script made"
  ! printf '%s\n' "$listed" | grep -q '^[^-d]' || die "refused: the backup holds a link or a special file"
  tar -C "$tmp/in" --no-same-owner --no-same-permissions -xzf "$tmp/backup" || die "the backup can't be unpacked"
  [ -f "$tmp/in/accounts.yaml" ] && [ -f "$tmp/in/made-at" ] || die "that isn't a backup this script made"
  sync || die "stopped: every mirror has to be cloned first. Fix the mirrors file and run restore again"
  for log in "$tmp/in/audit"/*.jsonl; do
    [ -f "$log" ] || continue
    account=${log##*/}
    account=${account%.jsonl}
    logs="$data/vaults/$account/.scout-logs"
    if [ ! -d "$data/vaults/$account" ]; then
      say "$account: has an audit log in the backup but no line in the mirrors file; its log is left out"
    elif [ -L "$logs" ] || [ -e "$logs/kb-reads.jsonl" ]; then
      say "$account: already has an audit log here, which is kept"
    else
      mkdir -p "$logs"
      cp "$log" "$logs/kb-reads.jsonl"
    fi
  done
  new="$data/config/.accounts.new"
  cp "$tmp/in/accounts.yaml" "$new"
  install_accounts "$new" || { rm -f "$new"; die "stopped: the backup's accounts file doesn't load here"; }
  say "restored the backup made at $(cat "$tmp/in/made-at"). A token revoked since then works again: revoke it now"
}

# What the container still lacks before it can serve, or nothing. It waits rather than stopping, so that there is a
# running container to put it right in.
lacks_setup() {
  mkdir -p "$data/config" "$data/vaults" "$data/state" 2>/dev/null && [ -w "$data/state" ] ||
    { echo "$data must belong to uid $(id -u)"; return; }
  [ -r "$mirrors" ] || { echo "a mirrors file at $mirrors that uid $(id -u) can read"; return; }
  [ -f "$accounts" ] || echo "an accounts file (scout-mcp-accounts apply, or restore)"
}
lacks_accounts() { scoutctl mcp check-accounts "$accounts" 2>&1 >/dev/null || true; }

wait_for() {
  said=""
  while need=$("$1") && [ -n "$need" ]; do
    [ "$need" = "$said" ] || say "waiting for: $need"
    said="$need"
    sleep 5
  done
}

serve() {
  wait_for lacks_setup
  # Nothing else runs yet, so a git lock in a clone is one a killed container left behind.
  find "$data/vaults" -path '*/.git/*' -name '*.lock' -type f -delete
  # The clones already on disk are served while they update, so a slow or unreachable GitHub keeps nobody waiting.
  (
    while :; do
      "$0" sync || say "not every mirror synced; the last copies are served"
      sleep "${SCOUT_MIRROR_REFRESH:-600}"
    done
  ) &
  # The engine refuses the whole file for one account it can't load, such as one whose first clone isn't done.
  wait_for lacks_accounts
  exec scoutctl mcp serve --host 0.0.0.0 --port "${PORT:-8080}" --accounts "$accounts"
}

# As root it would leave files the server can't read.
[ "$(id -u)" != 0 ] || die "run this as the server's user, not root (fly ssh console --user scout)"
command="${1:-}"
[ $# = 0 ] || shift
case "$command" in
  serve | sync | apply | check | backup | restore) "$command" "$@" ;;
  *) die "usage: scout-mcp-accounts serve|sync|apply|check [seconds]|backup|restore" ;;
esac
