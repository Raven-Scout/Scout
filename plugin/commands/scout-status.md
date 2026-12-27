---
name: scout-status
description: Show the current state of your Scout installation — config, last runs, KB health, changes waiting for your OK, and wishlist status.
---

# Scout Status Dashboard

You are displaying a status dashboard for the user's Scout installation. Follow each section below in order. Present the final output as a clean, readable dashboard — not as a series of intermediate steps.

---

## Step 1: Locate the Scout Config

Check for `scout-config.yaml` in these locations, in order:

1. The current working directory (`./scout-config.yaml`)
2. `~/Scout/scout-config.yaml`
3. `~/scout/scout-config.yaml`
4. The vault Scout is configured to use, which can be anywhere (`scoutctl kb vault` prints it)

```bash
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$HOME/scout-plugin}"
# Fallback only: a Raven-Scout/Scout monorepo clone at ~/scout-plugin keeps the plugin under plugin/.
if [ -z "${CLAUDE_PLUGIN_ROOT:-}" ] && [ -f "$PLUGIN_ROOT/plugin/.claude-plugin/plugin.json" ]; then PLUGIN_ROOT="$PLUGIN_ROOT/plugin"; fi
SCOUTCTL="$PLUGIN_ROOT/.venv/bin/scoutctl"; [ -x "$SCOUTCTL" ] || SCOUTCTL="$HOME/.local/bin/scoutctl"
VAULT=$("$SCOUTCTL" kb vault 2>/dev/null || true)
for f in "./scout-config.yaml" "$HOME/Scout/scout-config.yaml" "$HOME/scout/scout-config.yaml" ${VAULT:+"$VAULT/scout-config.yaml"}; do
    if [ -f "$f" ]; then echo "FOUND:$f"; break; fi
done
```

**If no config is found:**

Tell the user:

```
No Scout installation found. Open Scout.app, or run `scoutctl setup` in a terminal, to create one.
```

Stop here. Do not proceed with the dashboard.

**If found:** note the path as `SCOUT_CONFIG` and derive `SCOUT_DIR` as its parent directory. Read the config file, then continue.

---

## Step 2: Parse the Config

From the YAML config, extract:

- `instance.name` → `INSTANCE_NAME` (what the user calls their Scout; display only, no file or job is named after it)
- `user.name` → `USER_NAME`
- `user.email` → `USER_EMAIL`
- `connectors.enabled` → `CONNECTORS` (the list of enabled connectors; one that isn't listed is off)
- `platform` → `PLATFORM` (`macos` or `linux`)

The run times are not in this file. Read them from the schedule:

```bash
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$HOME/scout-plugin}"
# Fallback only: a Raven-Scout/Scout monorepo clone at ~/scout-plugin keeps the plugin under plugin/.
if [ -z "${CLAUDE_PLUGIN_ROOT:-}" ] && [ -f "$PLUGIN_ROOT/plugin/.claude-plugin/plugin.json" ]; then PLUGIN_ROOT="$PLUGIN_ROOT/plugin"; fi
SCOUTCTL="$PLUGIN_ROOT/.venv/bin/scoutctl"; [ -x "$SCOUTCTL" ] || SCOUTCTL="$HOME/.local/bin/scoutctl"
SCOUT_DATA_DIR="$SCOUT_DIR" "$SCOUTCTL" schedule list || echo "SCHEDULE_UNAVAILABLE"
```

Each line is `key`, `type`, `time`, `weekdays` and what happens to a missed run, separated by tabs. Group the lines by `type` for the Schedule section.

---

## Step 3: Gather Data

Run all of the following data-gathering steps before composing the dashboard output.

### 3a. Last Runs (git log)

```bash
git -C "SCOUT_DIR" log --oneline -10
```

Collect the 10 most recent commit messages for the "Last 10 Runs" listing. Identify the most recent commit that mentions "work" and "meta-review" (case-insensitive match on the commit message): those sessions are interactive and never fire from the scheduler, so git is the only record of them.

The "Last briefing / consolidation / dreaming / research" lines come from `slots[]` in the run-health report (3g) when they can: for each type, take the slot with the newest `last_fire`, and report its `last_fire`, plus its `last_outcome.outcome` and `last_outcome.finished_at` when `last_outcome` is not null. `last_fire` is the newer of the scheduler's dispatch and the last session end, so word it "last ran", never "dispatched". When run health is unavailable (3g), or `slots[]` has no slot of that type, fall back to the most recent commit whose message mentions that type (case-insensitive), as for work sessions.

### 3b. KB Health

```bash
find "SCOUT_DIR/knowledge-base" -type f -name "*.md" | sort
```

Set two kinds of file aside before checking: they are not live notes, and counting them hides the notes that need work. Paths here are relative to `knowledge-base/`, and matching ignores case. The words of a name are its parts split at every character that isn't a letter or a digit (`2026-03-invoice` → `2026`, `03`, `invoice`).
- **Archived:** any file under a folder named exactly `archive` or `archived`, at any depth.
- **Paperwork:** otherwise, a file under a folder named exactly `receipt`, `receipts`, `invoice` or `invoices`, or whose file name (without `.md`) or frontmatter `type:` has one of those four as a word. Under a folder named `personal`, at any depth, the same three checks also take `certificate`, `certificates`, `estimate`, `estimates`, `warranty`, `warranties`, `payslip` and `payslips`. Outside `personal/` those words name live work notes (`tls-certificate-rotation`), so they don't count there. Reports are live notes everywhere.

Count each kind, and don't check its files for staleness. Check every other file as below.

For each file found, read it and take its date from the first of:
- the frontmatter `last_verified:` or `last_updated:` key (the newer of the two)
- a `**Last verified:**` line (older files)
- a `**Last updated:**` line (older files)

Extract the date. Compare it to today's date to determine staleness.

Staleness thresholds (apply per-file based on its content — if no priority signal is obvious, default to medium):

| Priority | Stale after |
|----------|-------------|
| High     | 3 days      |
| Medium   | 7 days      |
| Low      | 14 days     |

Files without any date marker count as "unknown" — flag them separately but do not count them as stale.

### 3c. Changes Waiting for Your OK

Read the changes map:

```bash
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$HOME/scout-plugin}"
# Fallback only: a Raven-Scout/Scout monorepo clone at ~/scout-plugin keeps the plugin under plugin/.
if [ -z "${CLAUDE_PLUGIN_ROOT:-}" ] && [ -f "$PLUGIN_ROOT/plugin/.claude-plugin/plugin.json" ]; then PLUGIN_ROOT="$PLUGIN_ROOT/plugin"; fi
SCOUTCTL="$PLUGIN_ROOT/.venv/bin/scoutctl"; [ -x "$SCOUTCTL" ] || SCOUTCTL="$HOME/.local/bin/scoutctl"
"$SCOUTCTL" changes --json --since 30d || echo "CHANGES_UNAVAILABLE"
```

Scout changes its own instructions directly; only a governance change (one to what Scout may do on its own) waits for the user's OK. From the JSON:

- **Waiting for your OK:** each item in `needs_ok` — its `summary` and its reason (`why_gloss`, else `why`).
- **Suspect:** each change whose `test.suspect` is true and that isn't undone (`test.rolled_back_by` is null) — a test found it may have hurt.

If the output contains `CHANGES_UNAVAILABLE`, report the changes map as unavailable. If an older vault still has `SCOUT_DIR/scout/records/dreaming-proposals.md` (`SCOUT_DIR/dreaming-proposals.md` on a vault that has not moved to layout v2), also count its proposals with status `Approved` that aren't `Applied`: runs still apply those.

### 3d. Wishlist

Read every `*.md` file in `SCOUT_DIR/scout/records/wishlist/` (`SCOUT_DIR/docs/wishlist/` before layout v2; if the directory exists), not its `progress/` folder, which holds each item's progress log. Each file is one item with YAML frontmatter — the `status:` field is the state (`open` | `in-progress` | `done` | `dropped`).

Collect the active items: `status: open` (new) and `status: in-progress`. Exclude `done` and `dropped`.

Count `open` vs `in-progress` so the dashboard can report e.g. "3 new, 2 in progress."

### 3e. Scheduler Health

Scout has two scheduled jobs: `com.scout.schedule-tick`, which starts the runs, and `com.scout.heartbeat`, which watches them. The names are fixed. They do not change with `INSTANCE_NAME`, so never search for the instance's name.

On macOS (`PLATFORM` is `macos`, or `uname` says Darwin):

```bash
launchctl list | awk '$3 == "com.scout.schedule-tick" || $3 == "com.scout.heartbeat"'
```

Each loaded job is a row with its PID (or `-`), last exit code, and label. Exit code `0` means healthy; any other value is a warning. A job with no row is missing.

On Linux, both jobs are lines in the managed block of the user's crontab:

```bash
crontab -l 2>/dev/null | awk '
    /^# >>> scout-managed >>>$/ { in_block = 1; next }
    /^# <<< scout-managed <<<$/ { in_block = 0; next }
    in_block && /scoutctl schedule tick/ { print "schedule-tick" }
    in_block && /scripts\/heartbeat\.sh/ { print "heartbeat" }
'
```

A job whose name isn't printed is missing. Cron keeps no exit codes, and it only runs while its service does, so also check the service:

```bash
pgrep -x cron >/dev/null || pgrep -x crond >/dev/null && echo "CRON_RUNNING" || echo "CRON_NOT_RUNNING"
```

#### Scheduler bin-path validation (macOS)

A loaded plist can still be broken if it points at a non-existent or non-executable scoutctl, or if scoutctl lives under a macOS TCC-protected directory (`~/Documents/`, `~/Desktop/`, `~/Downloads/`). Those failures are invisible to `launchctl list` — the job loads fine but every tick crashes during Python init.

Read the installed schedule-tick plist and extract the scoutctl path it references:

```bash
PLIST="$HOME/Library/LaunchAgents/com.scout.schedule-tick.plist"
if [ -f "$PLIST" ]; then
    SCOUTCTL_BIN=$(/usr/libexec/PlistBuddy -c "Print :ProgramArguments:0" "$PLIST" 2>/dev/null)
    echo "PLIST_SCOUTCTL_BIN=$SCOUTCTL_BIN"
fi
```

Then verify three properties of `SCOUTCTL_BIN`:

1. **Exists** — `[ -e "$SCOUTCTL_BIN" ]`. If not, flag as a broken plist.
2. **Executable** — `[ -x "$SCOUTCTL_BIN" ]`. If not, flag.
3. **Not under a TCC-protected dir** (after resolving symlinks). Resolve with `RESOLVED=$(readlink -f "$SCOUTCTL_BIN" 2>/dev/null || python3 -I -c "import os,sys;print(os.path.realpath(sys.argv[1]))" "$SCOUTCTL_BIN")`. Then check:
   ```bash
   case "$RESOLVED" in
       "$HOME/Documents/"*|"$HOME/Desktop/"*|"$HOME/Downloads/"*) flag ;;
   esac
   ```

Note: `realpath` on macOS BSD coreutils doesn't support `-f`; the Python one-liner is the portable fallback.

#### Scheduler bin-path validation (Linux)

If `PLATFORM` is `linux`, extract the scoutctl path from the user's crontab managed block:

```bash
SCOUTCTL_BIN=$(crontab -l 2>/dev/null | awk '
    /^# >>> scout-managed >>>$/ { in_block = 1; next }
    /^# <<< scout-managed <<<$/ { in_block = 0; next }
    in_block && /scoutctl schedule tick/ { print $6; exit }
')
```

Then check `[ -e "$SCOUTCTL_BIN" ]` and `[ -x "$SCOUTCTL_BIN" ]`. (TCC restrictions are macOS-specific; skip the protected-dir check on Linux.)

### 3f. Update status

Check the installed plugin version against the latest available:

```bash
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$HOME/scout-plugin}"
# Fallback only: a Raven-Scout/Scout monorepo clone at ~/scout-plugin keeps the plugin under plugin/.
if [ -z "${CLAUDE_PLUGIN_ROOT:-}" ] && [ -f "$PLUGIN_ROOT/plugin/.claude-plugin/plugin.json" ]; then PLUGIN_ROOT="$PLUGIN_ROOT/plugin"; fi
# The venv sits in the plugin root for Claude Code and dev checkouts. An engine Scout.app manages lives
# elsewhere (~/.local/state/scout/engine.json names it); the ~/.local/bin/scoutctl shim runs it.
SCOUTCTL="$PLUGIN_ROOT/.venv/bin/scoutctl"; [ -x "$SCOUTCTL" ] || SCOUTCTL="$HOME/.local/bin/scoutctl"
"$SCOUTCTL" self-update check || echo "SELF_UPDATE_UNAVAILABLE"
```

Capture the output. The command prints the installed version, the available version, and whether an update is available (e.g. `up to date (<version>)` or `update available: <installed> -> <available>`). If the command exits non-zero or the output contains `SELF_UPDATE_UNAVAILABLE`, treat the update status as unavailable (network or other error).

Then list vault edits to plugin-owned files (scripts, hooks, runners, `render.py`, `parser.py`):

```bash
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$HOME/scout-plugin}"
# Fallback only: a Raven-Scout/Scout monorepo clone at ~/scout-plugin keeps the plugin under plugin/.
if [ -z "${CLAUDE_PLUGIN_ROOT:-}" ] && [ -f "$PLUGIN_ROOT/plugin/.claude-plugin/plugin.json" ]; then PLUGIN_ROOT="$PLUGIN_ROOT/plugin"; fi
# The venv sits in the plugin root for Claude Code and dev checkouts. An engine Scout.app manages lives
# elsewhere (~/.local/state/scout/engine.json names it); the ~/.local/bin/scoutctl shim runs it.
SCOUTCTL="$PLUGIN_ROOT/.venv/bin/scoutctl"; [ -x "$SCOUTCTL" ] || SCOUTCTL="$HOME/.local/bin/scoutctl"
"$SCOUTCTL" bootstrap drift --json || echo "DRIFT_UNAVAILABLE"
```

Store both results for rendering in the dashboard below.

Then, only when `<SCOUT_DIR>/.scout-state/triggers.yaml` exists and names a `source: telegram` trigger, check the inbound Telegram poller:

```bash
SCOUT_DATA_DIR="$SCOUT_DIR" "$SCOUTCTL" telegram inbound-status --json || echo "INBOUND_STATUS_UNAVAILABLE"
```

Render its `counts`, `last_poll_at` and `last_error` as one `Telegram inbound:` line in the dashboard (a non-null `last_error` gets a ⚠️). Skip the line when the trigger isn't configured.

### 3g. Run health

The runners record how every scheduled run ended in `.scout-logs/run-outcomes.jsonl`, and the scheduler records every fire, both outside Claude, so a run that dies at startup (an expired login) still leaves a trace. `scoutctl health` reads both. The git log in 3a can't show this: a failed run commits nothing.

```bash
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$HOME/scout-plugin}"
# Fallback only: a Raven-Scout/Scout monorepo clone at ~/scout-plugin keeps the plugin under plugin/.
if [ -z "${CLAUDE_PLUGIN_ROOT:-}" ] && [ -f "$PLUGIN_ROOT/plugin/.claude-plugin/plugin.json" ]; then PLUGIN_ROOT="$PLUGIN_ROOT/plugin"; fi
# The venv sits in the plugin root for Claude Code and dev checkouts. An engine Scout.app manages lives
# elsewhere (~/.local/state/scout/engine.json names it); the ~/.local/bin/scoutctl shim runs it.
SCOUTCTL="$PLUGIN_ROOT/.venv/bin/scoutctl"; [ -x "$SCOUTCTL" ] || SCOUTCTL="$HOME/.local/bin/scoutctl"
SCOUT_DATA_DIR="$SCOUT_DIR" "$SCOUTCTL" health --json; echo "exit=$?"
```

Of the output, the first line is the JSON report and the last line is `exit=N`. Exit codes 0 (green), 1 (yellow) and 2 (red) are all normal. Any other exit code, a first line that is not a JSON report, or a report with `"severity": "unknown"` (a vault the command cannot find) means `RUN_HEALTH_UNAVAILABLE`: skip the run-health headline, and take the per-type last-run lines from the commit-message match instead (3a).

The report is `{severity, evaluated_at, last_ok_at, findings[], slots[]}`. Each finding has `id`, `severity` (`yellow`, `red` or `note`), `since`, `summary` and `fix`. Ignore `note` findings everywhere: they are informational and never change the headline. Each slot has `key`, `type`, `last_fire` and `last_outcome` (`{outcome, finished_at, failure_class}` or null). Keep the whole report for Step 4.

### 3h. Brain-file edits (applied rules)

Dreaming runs may edit Scout's own instructions (`scout/brain/SKILL.md`, `DREAMING.md`, `RESEARCH.md`) without asking first, when the change is additive or closes a logged mistake. That is safe only if the user can see what changed. The daily action-items file and the wrap message say it once; this section is the place to look it up later.

Read git:

```bash
git -C "SCOUT_DIR" log --since="7 days ago" --no-merges --date=format:'%Y-%m-%d %H:%M' \
    --pretty=format:'@@%h|%ad|%s' --numstat -- scout/brain/SKILL.md scout/brain/DREAMING.md scout/brain/RESEARCH.md SKILL.md DREAMING.md RESEARCH.md
```

Each commit starts with an `@@<hash>|<date>|<subject>` line, followed by `added<TAB>removed<TAB>file` lines.

Split the commits by subject. A **self-edit** is a commit whose subject starts with a run prefix, optionally after a slot name and a hyphen: `dreaming [`, `research [`, `briefing [`, `consolidation [` or `work [` (so `dreaming [21:0x]: …` and `morning-briefing [08:0x]: …` both count). Every other commit that touched the three files is **other**: plugin upgrades, hand-made grafts, `bootstrap resolve` follow-ups and the owner's own edits. Keep both lists; only the self-edits get rows.

No commits in the window means no brain-file edits in 7 days. A git error means the history is unavailable: say so rather than showing an empty table.

---

## Step 4: Compose and Display the Dashboard

Present the dashboard as follows. Use clean Markdown with headers and lists. Do not show raw shell output — interpret it into human-readable form.

---

```
╔══════════════════════════════════════════════════╗
║           SCOUT STATUS — <INSTANCE_NAME>         ║
╚══════════════════════════════════════════════════╝
```

**Run-health headline (from 3g).** Put this directly under the banner, before anything else. It's the first thing a user whose Scout "went quiet" needs to see. Pick the worst finding (red before yellow) and render it:

- A finding with id `auth.expired`:

  ```
  ❌ <the finding's summary: what was rejected, the failed-run count and last success time>
     Fix: <the finding's fix, as given>
  ```

  Take the fix from the finding; don't substitute `claude auth login`. When a long-lived token is stored (`scoutctl auth setup-token`), the token overrides the login, and the fix names `scoutctl auth setup-token` instead.

- Any other red finding:

  ```
  ⚠️  <summary>
     Fix: <fix>
  ```

- Only yellow findings: one line, `⚠️  <N> run-health warnings — first: <summary of the first>`.

- Green (no yellow or red finding; `note` findings don't count): `✅ Last successful run: <last_ok_at as days ago>` (`today` for 0). When `last_ok_at` is null, show `✅ No runs recorded yet` instead.

### Config

| Field    | Value                                |
|----------|--------------------------------------|
| Instance | `<INSTANCE_NAME>`                    |
| User     | `<USER_NAME>` (`<USER_EMAIL>`)       |
| Dir      | `<SCOUT_DIR>`                        |
| Platform | `<PLATFORM>`                         |

### Connected Services

List every connector in `connectors.enabled`. If the list is empty, show `(none)`:

```
  ✅ Slack
  ✅ Gmail
  ...
```

### Schedule

```
  Briefing:       <times and days>
  Consolidation:  <times and days>
  Dreaming:       <times and days>
  Research:       <times and days>
```

One line per run type in the schedule (Step 2). If it was unavailable, show `Schedule: unavailable`.

---

### Last 10 Runs

Show the 10 most recent git log entries as a simple list (hash + message):

```
  abc1234  briefing [09:03]: ...
  def5678  consolidation [17:00]: ...
  ...
```

Then below the list, highlight:

```
  Last briefing:       <last ran date/time> — <outcome> at <finished_at>
  Last consolidation:  <last ran date/time> — <outcome> at <finished_at>
  Last dreaming:       <last ran date/time> — <outcome> at <finished_at>
  Last research:       <last ran date/time> — <outcome> at <finished_at>
  Last work session:   <commit message and date/time if identifiable>
  Last meta-review:    <commit message and date/time if identifiable>
```

The first four come from `slots[]` (3a, 3g): the newest `last_fire` among the slots of that type. When that slot's `last_outcome` is null, show just `<last ran date/time> — no outcome recorded`. When run health is unavailable or no slot has that type, show the commit-message match instead (`<commit message and date/time>`), as 3a describes. The work-session and meta-review lines come from the git match. If a run type hasn't happened yet (its slot's `last_fire` is null, or nothing matched), show: `(none found)`

---

### KB Health

```
  Live notes:     X
  Up to date:     Y
  Need attention: Z
  Unknown dates:  W
  Not counted:    A archived, P paperwork
```

Leave out the `Not counted` line when both are 0.

If any files need attention, list them:

```
  ⚠️  knowledge-base/people.md  — last updated 12d ago (medium priority, stale after 7d)
  ⚠️  knowledge-base/channels.md — no date marker found
```

If all files are up to date:

```
  ✅ All KB files are fresh.
```

---

### Waiting for Your OK

List each governance change waiting in the Changes tab, and each suspect change:

```
  • Waiting for your OK: Let dreaming retire stale wishlist items — You asked for this
  • Suspect: Shorter morning briefing — A test found it may have hurt
```

Tell the user they can approve, reject or undo these in the Mac app's Changes tab, or with `scoutctl changes approve|reject|undo <id>`.

If none:

```
  Nothing waiting for your OK.
```

---

### Wishlist

If there are active (non-done) wishlist items, list them:

```
  • [in-progress] Sharing the Scout skill with others internally
  • Custom GUI and TUI for working through action items
  • ...
```

If all items are done or the directory is empty or doesn't exist:

```
  Wishlist is clear.
```

---

### Scheduler Health

One line per job (3e). On macOS:

```
  ✅ com.scout.schedule-tick  — idle (last exit: 0)
  ⚠️  com.scout.heartbeat      — last exit: 1  ← check logs
```

On Linux, name the jobs `schedule-tick` and `heartbeat`, and show `✅ … — in crontab`.

If one or both jobs are missing:

```
  ⚠️  Scheduled job missing: <job>. Scout won't run on schedule.
      Fix: scoutctl schedule install-all --force
```

When Scout.app manages the engine (`~/.local/state/scout/engine.json` has `"managed_by": "scout-app"`), add: "or open Scout.app ▸ Settings ▸ Engine ▸ Repair".

If Linux reported `CRON_NOT_RUNNING`:

```
  ⚠️  The cron service isn't running, so no scheduled run can start.
      Fix: start it, e.g. sudo systemctl enable --now cron (crond or cronie on some systems)
```

If the bin-path validation (step 3e sub-checks above) found issues, render one of these blocks immediately under the job lines:

```
  ❌ scoutctl path in plist not executable: /Users/foo/old/.venv/bin/scoutctl
      Fix: scoutctl schedule install-all --force
      (the install command re-derives the canonical path from the loaded
      plugin's venv — no manual override needed)
```

```
  ❌ scoutctl is under ~/Documents (resolved: /Users/foo/Documents/.../scoutctl)
      macOS TCC blocks launchd from reading this directory. Either:
        - Move the plugin out of ~/Documents/, or
        - Grant Full Disk Access to /opt/homebrew/bin/python3.x in
          System Settings → Privacy & Security → Full Disk Access,
      then re-install: scoutctl schedule install-all --force
```

On Linux, swap "in plist" for "in crontab". The fix is the same command.

If bin-path validation passes, no extra output — the job lines alone are enough.

---

### Update status

Using the version info collected in step 3f, display:

```
  Plugin:       <installed-version>  (up to date (<version>) or update available: <installed> -> <available>)
```

If the update check was unavailable (network error or non-zero exit), display:

```
  Plugin:       <installed-version>  (update status: unavailable (couldn't reach marketplace))
```

If an update is available, add: "Run `/scout-update` to apply it."

From the `bootstrap drift --json` output, add one line when `files` is non-empty (skip it when empty). If the command failed (`DRIFT_UNAVAILABLE`), show `Vault edits:  check failed` with its error output rather than hiding it:

```
  Vault edits:  <n> edited · <n> conflict · <n> parked   (scoutctl bootstrap drift)
```

A `conflict` means the user is running their own version of a plugin-owned file while the plugin's update waits under `.scout-state/drift/` — say so, and point at `scoutctl bootstrap drift` for how to resolve it.

---

### Brain-File Edits (last 7 days)

From 3h. One row per self-edit, newest first, at most 10 (say how many were left out). Every row shows the subject, cut to its first clause:

```
  2026-10-25 18:44  a1b2c3d  DREAMING.md +4/-0  dreaming [18:4x]: Step 2a-shrink cuts tables with their header
  2026-10-25 06:48  e4f5a6b  SKILL.md +24/-9 · DREAMING.md +17/-4 · RESEARCH.md +14/-1  dreaming [06:4x]: wrap goes to Telegram
```

Then, when the other list is not empty, one line: `  +N other brain-file commits (upgrades or by hand).`

When at least one self-edit is listed, end with: `These edits may not be in the plugin yet: "$SCOUTCTL" phases backport lists what is owed (read-only).` Resolve `$SCOUTCTL` as in 3f.

If there were no self-edits and no other commits: `  No brain-file edits in the last 7 days.` If there were only other commits, show just the `+N other` line.

---

### Knowledge Graph Health

Check the knowledge graph:

```bash
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$HOME/scout-plugin}"
# Fallback only: a Raven-Scout/Scout monorepo clone at ~/scout-plugin keeps the plugin under plugin/.
if [ -z "${CLAUDE_PLUGIN_ROOT:-}" ] && [ -f "$PLUGIN_ROOT/plugin/.claude-plugin/plugin.json" ]; then PLUGIN_ROOT="$PLUGIN_ROOT/plugin"; fi
SCOUTCTL="$PLUGIN_ROOT/.venv/bin/scoutctl"; [ -x "$SCOUTCTL" ] || SCOUTCTL="$HOME/.local/bin/scoutctl"
SCOUT_DATA_DIR="$SCOUT_DIR" "$SCOUTCTL" kb stats
SCOUT_DATA_DIR="$SCOUT_DIR" "$SCOUTCTL" kb validate
```

`kb validate` exits non-zero when it finds errors and lists them; that is a result, not a failure to run. If both ran, show:

```
  Entities:       X (Y person, Z project, ...)
  Relationships:  N
  Validation:     X errors / No errors
```

If a command couldn't run (no `scoutctl`, or an error instead of a result), show:

```
  Knowledge graph unavailable. Run /scout-update to repair it.
```

---

### Budget Tracking

Check if a usage tracker file exists at `SCOUT_DIR/.scout-logs/usage-tracker.jsonl`. Read
`usage-tracker.1.jsonl` beside it first when there is one: the engine moves the tracker there when it
reaches its size cap (`logs.max_mb`), so the newest rows may be split across the two.

If it exists, parse the last 24 hours of entries and show:

```
  Sessions today:      N (briefing: X, consolidation: Y, dreaming: Z, research: W)
  Estimated spend:     $X.XX (last 24h)
  Last failure:        <time and type, or "none">
  Rate limit events:   N in last 24h
```

If it doesn't exist:

```
  No usage tracking data yet. Cost tracking begins after the first run.
```

---

End the dashboard with a one-line summary:

```
Scout is healthy. / Scout needs attention — Z KB files stale, X changes waiting for your OK.
```

Choose the appropriate variant based on findings. "Needs attention" if any of: KB files stale, governance changes waiting for your OK, suspect changes not yet undone, scheduler entries missing or with non-zero exit codes. Brain-file edits alone never make it "needs attention": they are a record, not a fault.
