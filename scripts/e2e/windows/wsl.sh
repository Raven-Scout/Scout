#!/bin/bash
# Scout in a fresh Ubuntu under WSL 2. windows-check.yml runs each step as: wsl -d <name> [-u root] -- bash wsl.sh <step> <checkout>
set -euo pipefail
step="$1" repo="$2"
export PATH="$HOME/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
export SCOUT_DATA_DIR="$HOME/Scout"
engine="$HOME/scout-src/plugin/engine"
case "$step" in
  root)  # as root: an ordinary user, systemd, the packages the guide names
    uname -r | grep -q 'microsoft-standard' || { echo "FAIL: this isn't WSL 2: $(uname -r)"; exit 1; }
    useradd -m -s /bin/bash alex
    printf '[boot]\nsystemd=true\n[user]\ndefault=alex\n' >/etc/wsl.conf
    apt-get update -q
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q git curl cron ripgrep bubblewrap python3-venv >/dev/null
    ;;
  install)  # Scout from this checkout, with its cron jobs; `claude` is a stand-in, since no run is started
    [ "$(ps -p 1 -o comm=)" = systemd ] || { echo "FAIL: systemd isn't running"; exit 1; }
    mkdir -p "$HOME/.local/bin" "$HOME/scout-src"
    tar -C "$repo" --exclude=.git -cf - plugin | tar -C "$HOME/scout-src" -xf -
    printf '#!/bin/sh\necho "2.1.358 (Claude Code)"\n' >"$HOME/.local/bin/claude"
    chmod +x "$HOME/.local/bin/claude"
    python3 -m venv "$engine/.venv"
    "$engine/.venv/bin/pip" install -q -e "$engine"
    ln -s "$engine/.venv/bin/scoutctl" "$HOME/.local/bin/scoutctl"
    git config --global user.name Alex
    git config --global user.email alex@example.com
    scoutctl setup --yes --name Alex --email alex@example.com --no-first-run --no-auto-update --vault "$SCOUT_DATA_DIR"
    # The jobs' own line, to see each minute whether cron is alive (Scout's tick runs every five).
    (crontab -l; echo "* * * * * date +\%s >> $HOME/minutes") | crontab -
    { scoutctl bootstrap doctor || true; } | tee "$HOME/doctor"
    if grep -q "cron service isn't running" "$HOME/doctor"; then echo "FAIL: the doctor says cron isn't running"; exit 1; fi
    ;;
  view)
    "$engine/.venv/bin/python" -P "$repo/scripts/e2e/windows/wsl_view.py"
    ;;
  minutes)  # how many minutes cron has seen, and Scout's own tick
    echo "cron minutes: $(wc -l <"$HOME/minutes" 2>/dev/null || echo 0)"
    echo "last: $(tail -1 "$HOME/minutes" 2>/dev/null || echo none), now: $(date +%s)"
    echo "Scout's last tick: $(date -r "$SCOUT_DATA_DIR/.scout-state/schedule-tick-seen.json" 2>/dev/null || echo none)"
    ;;
  *) echo "unknown step: $step"; exit 2 ;;
esac
