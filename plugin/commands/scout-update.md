---
name: scout-update
description: Upgrade an existing Scout vault to the current plugin version. Idempotent — re-runs converge to the same state. For a first-time install, run the one-line installer in a terminal (curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash).
---

# Scout Update

You are the Scout updater. This command upgrades an existing vault against the current plugin templates without clobbering vault customizations. It runs an 8-stage pipeline (pre-flight → migrations → plugin-owned files, keeping the vault's edits to them → `.gitignore` merge → cat-4 3-way merge → job lifecycle → version stamp → doctor).

This command is for **existing vaults only**. If no vault exists, refuse and tell the user to run the one-line installer in a terminal: `curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash`.

---

## Locating scoutctl — canonical resolver

Every shell block in this command runs in a **fresh process**, so variables set in one block do not carry into the next. Each block that needs the plugin root must re-resolve it at its top using the canonical resolver snippet below.

**Canonical resolver** (copy verbatim into every block that needs `$NEW_ROOT` / `$SCOUTCTL`):

```bash
NEW_ROOT=""
if [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin"           # legacy single-repo scout-plugin clone
elif [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin/plugin"    # Raven-Scout/Scout monorepo clone: plugin under plugin/
fi
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(claude plugin list --json 2>/dev/null \
  | python3 -I -c 'import sys,json;d=json.load(sys.stdin);e=d if isinstance(d,list) else [p for ps in d.get("plugins",{}).values() for p in ps];print(next((p["installPath"] for p in e if p.get("id")=="scout@scout-plugin"),""))' 2>/dev/null)"
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(ls -d "$HOME"/.claude/plugins/cache/scout-plugin/scout/*/ 2>/dev/null | sort -V | tail -1)"
NEW_ROOT="${NEW_ROOT%/}"
[ -n "$NEW_ROOT" ] || { echo "PLUGIN_ROOT_NOT_FOUND"; exit 1; }
SCOUTCTL="$NEW_ROOT/.venv/bin/scoutctl"
```

This prefers a maintainer git checkout at `~/scout-plugin` — a legacy single-repo `scout-plugin` clone (`.claude-plugin/plugin.json` at its root) is the plugin root itself; a `Raven-Scout/Scout` monorepo clone (`plugin/.claude-plugin/plugin.json`) has its plugin root at `~/scout-plugin/plugin`; a `.git` alone is not enough — then the `scout@scout-plugin` entry of `claude plugin list --json` (which has emitted both a flat list and a `{"plugins": {...}}` map — the snippet accepts either), then the newest version directory in the marketplace cache. It never yields an empty root: if all three miss it prints `PLUGIN_ROOT_NOT_FOUND` and stops — tell the user the plugin isn't installed and to re-run the installer. **Do NOT use `${CLAUDE_PLUGIN_ROOT:-$HOME/scout-plugin}` in any block** — after Step 0.5 refreshes the plugin, `$CLAUDE_PLUGIN_ROOT` may still point at the pre-refresh path.

Use `"$SCOUTCTL"` in every subsequent invocation.

---

## Step 0.1: Stop if Scout.app manages this engine

Run this before anything else — otherwise Step 0.5 would refresh Claude Code's copy of the plugin and Step 2 would re-point the scheduled jobs, the `scoutctl` shim and the engine pointer at it:

```bash
grep -q '"managed_by": "scout-app"' "$HOME/.local/state/scout/engine.json" 2>/dev/null && echo "APP_MANAGED"
```

- If output is `APP_MANAGED`: tell the user "This Scout engine is managed by Scout.app, which updates it together with the app. Please update Scout.app instead." Stop here.

---

## Step 0.2: Stop if the marketplace points at a repo other than Scout's

Scout's plugin lives in `Raven-Scout/Scout` under `plugin/`. That repo is the former `Raven-Scout/scout-plugin`, renamed when the app moved in; GitHub redirects the old name, so a marketplace that still says `Raven-Scout/scout-plugin` is fine. A `scout-plugin` marketplace pointing at any other repo makes Step 0.5's refresh "succeed" while pulling nothing of Scout's, so the vault would be upgraded against the wrong templates. Check before refreshing:

```bash
python3 -I - "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plugins/known_marketplaces.json" <<'EOF'
import json, os, re, sys
try:
    entry = json.load(open(sys.argv[1], encoding="utf-8")).get("scout-plugin")
except Exception:
    entry = None
src = entry.get("source") if isinstance(entry, dict) else None
src = src if isinstance(src, dict) else {}
kind, repo = src.get("source"), None
if kind == "github":
    repo = str(src.get("repo", ""))
elif kind == "git":
    m = re.match(r"(?:https://|git@)github\.com[/:]([^/]+/[^/]+?)(?:\.git)?/?$", str(src.get("url", "")))
    repo = m.group(1) if m else None
path = str(src.get("path", "")) if kind == "directory" else ""
if repo is not None and repo.lower() not in ("raven-scout/scout", "raven-scout/scout-plugin"):
    print("MARKETPLACE_ARCHIVED:" + repo)  # raven-scout/scout-plugin is this repo's former, redirected name
elif path and os.path.isfile(os.path.join(path, ".claude-plugin", "plugin.json")):
    print("LEGACY_CHECKOUT:" + path)  # pre-monorepo layout: plugin.json at the checkout root
else:
    print("MARKETPLACE_OK")
EOF
```

- `MARKETPLACE_OK`: continue.
- `MARKETPLACE_ARCHIVED:<repo>`: tell the user "Your `scout-plugin` marketplace points at `<repo>`. Scout lives in `Raven-Scout/Scout`, so updating from there would leave you on a version that doesn't get Scout's updates. Re-point it in a terminal (removing the marketplace uninstalls the plugin until the install line puts it back; your vault in `~/Scout` is not touched), then re-run `/scout-update`:" then show:
  ```
  claude plugin marketplace remove scout-plugin
  claude plugin marketplace add Raven-Scout/Scout
  claude plugin install scout@scout-plugin
  ```
  Stop here. Do **not** run these commands yourself: the remove uninstalls the very plugin this command is running from.
- `LEGACY_CHECKOUT:<path>`: tell the user, once, "Your `scout-plugin` marketplace is a local checkout at `<path>` with the pre-monorepo layout. The repo is now `Raven-Scout/Scout` (its old URL redirects), with the plugin under `plugin/`; to move to it, run `git -C <path> pull --ff-only`, then `claude plugin marketplace update scout-plugin` and `claude plugin update scout@scout-plugin` (this command only refreshes a checkout at `~/scout-plugin` itself)." Then continue — a local checkout is the user's own choice.

---

## Step 0.5: Refresh the plugin (Surface A) before upgrading the vault (Surface B)

This command updates **both** surfaces — the plugin first, then the vault against the freshly-refreshed plugin. That order matters: upgrading the vault against a stale plugin would apply old templates and miss engine fixes that landed since the last `claude plugin install`.

Pull the latest plugin code:

```bash
bash <<'EOF'
set -e
# Same rule as the resolver: a legacy scout-plugin clone or a Raven-Scout/Scout
# monorepo clone at ~/scout-plugin (both pulled at the clone root).
if [ -e "$HOME/scout-plugin/.git" ] && { [ -f "$HOME/scout-plugin/.claude-plugin/plugin.json" ] \
     || [ -f "$HOME/scout-plugin/plugin/.claude-plugin/plugin.json" ]; }; then
  git -C "$HOME/scout-plugin" pull --ff-only && echo "PULLED_DIRECTORY:$HOME/scout-plugin"
else
  claude plugin marketplace update scout-plugin || true
  claude plugin install scout@scout-plugin || true
  # On an existing install, install only unpacks the new cache and keeps the old version
  # registered, so the resolver below would hand back the old plugin. update switches it,
  # once for every scope Scout is installed in (update alone only touches user scope).
  SCOPES="$(claude plugin list --json 2>/dev/null \
    | python3 -I -c 'import sys,json;d=json.load(sys.stdin);e=d if isinstance(d,list) else [p for ps in d.get("plugins",{}).values() for p in ps];print(" ".join(sorted({p.get("scope") or "user" for p in e if p.get("id")=="scout@scout-plugin"})) or "user")' \
    || echo user)"
  for scope in $SCOPES; do
    claude plugin update scout@scout-plugin --scope "$scope" || echo "PLUGIN_UPDATE_FAILED:$scope"
  done
  echo "REFRESHED_MARKETPLACE"
fi
EOF
```

If the output contains `PLUGIN_UPDATE_FAILED:<scope>`, **stop here**. Tell the user: "The Scout plugin could not be switched to the refreshed version in `<scope>` scope, so this upgrade would run against the old templates. Run `claude plugin update scout@scout-plugin --scope <scope>`, restart Claude Code, then run `/scout-update` again." Do not continue to the steps below.

Resolve the plugin root that the rest of this upgrade runs from. **Use this resolved `$NEW_ROOT` as the plugin root for every step below.** Because each shell block runs in a fresh process, re-resolve it at the top of each block that needs it using the canonical resolver (do NOT fall back to `$CLAUDE_PLUGIN_ROOT`, which may point at the pre-refresh plugin):

```bash
NEW_ROOT=""
if [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin"           # legacy single-repo scout-plugin clone
elif [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin/plugin"    # Raven-Scout/Scout monorepo clone: plugin under plugin/
fi
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(claude plugin list --json 2>/dev/null \
  | python3 -I -c 'import sys,json;d=json.load(sys.stdin);e=d if isinstance(d,list) else [p for ps in d.get("plugins",{}).values() for p in ps];print(next((p["installPath"] for p in e if p.get("id")=="scout@scout-plugin"),""))' 2>/dev/null)"
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(ls -d "$HOME"/.claude/plugins/cache/scout-plugin/scout/*/ 2>/dev/null | sort -V | tail -1)"
NEW_ROOT="${NEW_ROOT%/}"
[ -n "$NEW_ROOT" ] || { echo "PLUGIN_ROOT_NOT_FOUND"; exit 1; }
echo "Upgrading vault against plugin root: $NEW_ROOT"
# Builds the venv when it is missing; when it is there, installs in place any dependency the engine
# declares that it lacks or holds in a version the engine no longer accepts (an editable venv never
# picks one up from a `git pull`), keeping the rest.
/bin/bash "$NEW_ROOT/scripts/install-venv.sh" --if-stale \
  || echo "ENGINE_PACKAGES_NOT_UPDATED: couldn't update the engine's packages (offline?); continuing with the existing venv. Delegate note edits may stay refused until \`/bin/bash $NEW_ROOT/scripts/install-venv.sh --if-stale\` succeeds."
SCOUTCTL="$NEW_ROOT/.venv/bin/scoutctl"
```

If the output contains `ENGINE_PACKAGES_NOT_UPDATED`, tell the user that line in plain words (the engine's packages couldn't be updated, so agents' note edits may stay refused until that command succeeds), then continue: Step 0 still refuses if the venv is missing.

---

## Step 0: Pre-flight (refuse if no vault, no venv, or mismatched venv; note pending sidecars)

Run:

```bash
bash <<'EOF'
set -e
NEW_ROOT=""
if [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin"           # legacy single-repo scout-plugin clone
elif [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin/plugin"    # Raven-Scout/Scout monorepo clone: plugin under plugin/
fi
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(claude plugin list --json 2>/dev/null \
  | python3 -I -c 'import sys,json;d=json.load(sys.stdin);e=d if isinstance(d,list) else [p for ps in d.get("plugins",{}).values() for p in ps];print(next((p["installPath"] for p in e if p.get("id")=="scout@scout-plugin"),""))' 2>/dev/null)"
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(ls -d "$HOME"/.claude/plugins/cache/scout-plugin/scout/*/ 2>/dev/null | sort -V | tail -1)"
NEW_ROOT="${NEW_ROOT%/}"
[ -n "$NEW_ROOT" ] || { echo "PLUGIN_ROOT_NOT_FOUND"; exit 1; }
SCOUTCTL="$NEW_ROOT/.venv/bin/scoutctl"

test -f "$HOME/Scout/.scout-state/install-incomplete" && { echo "INSTALL_INCOMPLETE"; exit 0; }
test -f "$HOME/Scout/scout-config.yaml" || { echo "NO_VAULT"; exit 0; }
# A parser.py sidecar can only be one an older engine left behind (current
# upgrades park parser.py conflicts instead); it still makes the upgrade refuse.
test -e "$HOME/Scout/knowledge-base/ontology/parser.py.proposed-merge" && { echo "BLOCKING_SIDECAR"; exit 0; }
# Pending brain-file sidecars don't block the upgrade (it skips just those
# files), but the user should hear about them before it runs.
for f in "$HOME/Scout/"{SKILL,DREAMING,RESEARCH,RESPOND}.md.proposed-merge "$HOME/Scout/scout/brain/"{SKILL,DREAMING,RESEARCH,RESPOND}.md.proposed-merge; do
    if [ -e "$f" ]; then echo "PENDING_SIDECAR:$(basename "$f")"; fi
done
test -x "$SCOUTCTL" || { echo "VENV_MISSING:$NEW_ROOT"; exit 0; }
# Layout v2 (spec 2026-11-26 §4.12): what the move would do, if the vault hasn't moved yet.
if "$SCOUTCTL" vault --help >/dev/null 2>&1; then
    SCOUT_DATA_DIR="$HOME/Scout" "$SCOUTCTL" vault migrate --plan --json > "$HOME/Scout/.scout-cache/layout-plan.json" 2>/dev/null \
        && python3 -I -c 'import json,sys;d=json.load(open(sys.argv[1]));print("LAYOUT_DONE" if d["layout_version"]==2 else "LAYOUT_MOVE:%d|%d|%s" % (d["summary"]["moved"], d["summary"]["identity_notes"], d.get("would_defer") or ""))' "$HOME/Scout/.scout-cache/layout-plan.json" || true
fi

# Verify the venv is editable-installed FROM this plugin checkout.
# Otherwise we'd run the upgrade against the OTHER tree's templates.
PYTHON="$(dirname "$SCOUTCTL")/python"
INSTALLED=$("$PYTHON" -c "import scout, os; print(os.path.realpath(os.path.dirname(os.path.dirname(scout.__file__))))" 2>/dev/null)
EXPECTED=$(cd "$NEW_ROOT/engine" 2>/dev/null && pwd -P)
if [ -n "$INSTALLED" ] && [ -n "$EXPECTED" ] && [ "$INSTALLED" != "$EXPECTED" ]; then
    echo "VENV_MISMATCH:$INSTALLED|$EXPECTED"
    exit 0
fi
echo "READY"
EOF
```

- `INSTALL_INCOMPLETE`: "The Scout install at `~/Scout/` was interrupted before it finished, so there is nothing to upgrade yet. Run the one-line installer in a terminal to finish it: `curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash` — it resumes the interrupted install rather than starting over." Stop here (`bootstrap upgrade` refuses a vault in this state).
- `NO_VAULT`: "No Scout vault found at `~/Scout/`. For a fresh install, run the one-line installer in a terminal: `curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash` (safe to re-run)."
- `BLOCKING_SIDECAR`: "`knowledge-base/ontology/parser.py.proposed-merge` was left by an older engine, and it blocks the upgrade. The vault's `parser.py` is the one running, so either merge the sidecar into it (remove the conflict markers `<<<<<<<`, `=======`, `>>>>>>>`, then `mv knowledge-base/ontology/parser.py.proposed-merge knowledge-base/ontology/parser.py`), or delete the sidecar: the upgrade then retries the merge itself and parks any conflict under `.scout-state/drift/` without blocking. Then re-run `/scout-update`."
- `PENDING_SIDECAR:<file>` (zero or more lines): informational, not a refusal. Tell the user: "`<file>` from an earlier upgrade is still unresolved. This upgrade will leave `<file without .proposed-merge>` exactly as it is and update everything else; resolve the sidecar (see Step 3) and the next upgrade picks the file up again." Then act on the line that follows, `READY` or one of the refusals below.
- `VENV_MISSING:<plugin-root>`: "Engine venv missing at `<plugin-root>/.venv/`. Install it with:" then show:
  ```
  /bin/bash "$NEW_ROOT/scripts/install-venv.sh"
  ```
  Then re-run `/scout-update`.
- `VENV_MISMATCH:<installed>|<expected>`: "The venv at `$NEW_ROOT/.venv/` is editable-installed from `<installed>`, but this plugin is loaded from `<expected>`. Running the upgrade now would apply the OTHER tree's templates, not the ones in this checkout. Re-install the venv pinned to this plugin source:" then show:
  ```
  /bin/bash "$NEW_ROOT/scripts/install-venv.sh"
  ```
  Then re-run `/scout-update`.
- `LAYOUT_MOVE:<moved>|<identity notes>|<reason>` (when the vault is still on the old layout): this version reorganises the vault (layout v2: Scout's machinery under `scout/`, its records under `scout/records/`, input under `inbox/`, meetings and one folder per space inside `knowledge-base/`). Remember the counts for Step 1. If `<reason>` is not empty the move would wait; act on it now:
  - a pending brain sidecar: resolve it first (Step 3 explains how; `"$SCOUTCTL" bootstrap resolve <file>`), then re-run `/scout-update`. The move never runs while one is pending, so the new phases can reach the brain skills.
  - a waiting run, a merge or rebase in progress, an old Claude Code plugin, a file already at a target path: tell the user the reason as given and how to clear it; the upgrade itself would stop before changing anything.
  The full plan is in `~/Scout/.scout-cache/layout-plan.json` (paths only). Its `prefix_hints` say when files in `knowledge-base/personal/` share a prefix that could be its own space (for example `11 files are named svj-*`): offer to add that space to `spaces:` in `scout-config.yaml` (`- key: svj` with `visibility: private`) before the move, and re-run the plan.
- `LAYOUT_DONE`: the vault is on layout v2 already.
- `READY`: continue.

---

## Step 1: Show what's about to happen

Read the current and target plugin versions:

```bash
NEW_ROOT=""
if [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin"           # legacy single-repo scout-plugin clone
elif [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin/plugin"    # Raven-Scout/Scout monorepo clone: plugin under plugin/
fi
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(claude plugin list --json 2>/dev/null \
  | python3 -I -c 'import sys,json;d=json.load(sys.stdin);e=d if isinstance(d,list) else [p for ps in d.get("plugins",{}).values() for p in ps];print(next((p["installPath"] for p in e if p.get("id")=="scout@scout-plugin"),""))' 2>/dev/null)"
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(ls -d "$HOME"/.claude/plugins/cache/scout-plugin/scout/*/ 2>/dev/null | sort -V | tail -1)"
NEW_ROOT="${NEW_ROOT%/}"
[ -n "$NEW_ROOT" ] || { echo "PLUGIN_ROOT_NOT_FOUND"; exit 1; }
SCOUTCTL="$NEW_ROOT/.venv/bin/scoutctl"
"$SCOUTCTL" version
grep -m1 '"version"' "$NEW_ROOT/.claude-plugin/plugin.json"
grep version_at_last_update ~/Scout/scout-config.yaml || true
```

Tell the user: "Plugin version: `<plugin>`. Vault was last updated against version `<vault>`. About to apply Plan 8 upgrade pipeline. Proceed? (yes/no)"

When Step 0 printed `LAYOUT_MOVE`, say before asking: "This version reorganises your vault: `<moved>` files move, `<identity notes>` people and organizations get an identity note, and the files that name old paths get path updates. The plan is in `.scout-cache/layout-plan.json`. Uncommitted edits to tracked files go into a checkpoint commit first (`Scout: checkpoint before the layout move`); untracked files are never added." Ask for a yes to both the upgrade and the checkpoint commit, and wait for it.

If user declines, stop.

---

## Step 2: Run `scoutctl bootstrap upgrade`

A maintainer git checkout records itself as `dev`; the marketplace install as `claude-code`:

```bash
NEW_ROOT=""
if [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin"           # legacy single-repo scout-plugin clone
elif [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin/plugin"    # Raven-Scout/Scout monorepo clone: plugin under plugin/
fi
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(claude plugin list --json 2>/dev/null \
  | python3 -I -c 'import sys,json;d=json.load(sys.stdin);e=d if isinstance(d,list) else [p for ps in d.get("plugins",{}).values() for p in ps];print(next((p["installPath"] for p in e if p.get("id")=="scout@scout-plugin"),""))' 2>/dev/null)"
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(ls -d "$HOME"/.claude/plugins/cache/scout-plugin/scout/*/ 2>/dev/null | sort -V | tail -1)"
NEW_ROOT="${NEW_ROOT%/}"
[ -n "$NEW_ROOT" ] || { echo "PLUGIN_ROOT_NOT_FOUND"; exit 1; }
SCOUTCTL="$NEW_ROOT/.venv/bin/scoutctl"
case "$NEW_ROOT" in
  "$HOME/scout-plugin" | "$HOME/scout-plugin/plugin") "$SCOUTCTL" bootstrap upgrade --managed-by dev ;;
  *) "$SCOUTCTL" bootstrap upgrade --managed-by claude-code ;;
esac
```

Capture exit code (0 = green, 1 = yellow, 2 = red) and stdout/stderr.

---

## Step 3: Report

- If exit 0: "Upgrade complete. Doctor: green. New version recorded."
- If exit 1: list every `warning:` line, then explain the brain-file rows:
  - `conflict (sidecar): X.md.proposed-merge` — this upgrade wrote a sidecar and left `X.md` running unchanged. If the sidecar has conflict markers (`<<<<<<<`, `=======`, `>>>>>>>`), the vault and the plugin changed the same lines. If it has no markers, it's the plugin's full version, proposed because the vault's `X.md` wasn't written by the plugin (for example, a vault migrated with `migrate-legacy`); adopting it replaces the vault's version, so review the diff first.
  - `skipped (sidecar pending): X.md.proposed-merge` — a sidecar from an earlier upgrade is still there, so this upgrade left `X.md` alone and updated everything else. There's no need to re-run `/scout-update` straight away: once it's resolved, the next upgrade merges `X.md` against whatever plugin version is current then.
  - `held (conflict markers): X.md` — the running `X.md` still has `<<<<<<<` / `>>>>>>>` lines (usually a conflict sidecar moved into place before the merge was finished), so this upgrade left it alone. Help the user remove the markers, then run `"$SCOUTCTL" bootstrap resolve X.md` if a sidecar was behind it.

  To resolve a sidecar, first make `X.md` the version the user wants. For a sidecar with conflict markers that can be `mv X.md.proposed-merge X.md` and removing the markers, since the merge already holds the vault's version. For a sidecar without markers (the plugin's whole version), don't `mv` it unless the user wants to replace their brain with the plugin's: review `diff X.md X.md.proposed-merge` and copy in the parts they want. Then run `"$SCOUTCTL" bootstrap resolve X.md`. That records the plugin's version as the merge base, so later edits to `X.md` (a dreaming run applying a proposal, say) merge cleanly with the next plugin change, and it removes the sidecar. It refuses while conflict markers remain. Deleting the sidecar without `resolve` means "decide later": the next upgrade proposes the same change again.
- If exit 2: list every `error:` line. Suggest `scoutctl bootstrap doctor` for a clean read of the current state.

Then report every `vault edit <outcome>: <file> — …` line. These are the vault's own edits to plugin-owned files (scripts, hooks, runners, `render.py`, `parser.py`, `scout/kb-page-standard.md`); none of them blocks a later upgrade:

- `kept` / `merged`: the edit survived (merged into the plugin's update where both changed). Mention that `scoutctl bootstrap drift --patch` turns it into a plugin PR — the plugin repo is public, so the user reviews every added line for personal details first. Not for `parser.py` or `scout/kb-page-standard.md`: the vault grows or tailors them on purpose, so their edits are vault content and `--patch` leaves them out.
- `conflict`: the edit and the plugin's update overlap, or (if the line says "could not merge") git could not run. The user's version is still running; the update is parked at `.scout-state/drift/<file>.plugin` with a conflict-marked draft at `<file>.merge`.
  - To keep both: merge by hand into `<file>`, then run `scoutctl bootstrap drift --resolve <file>`. It refuses until the update's lines are in the file.
  - To take the plugin's version: `cp .scout-state/drift/<file>.plugin <file>`.
  - To keep only the user's version: `--resolve <file> --drop-update`. Confirm this with the user first: it drops the plugin's fix.
  - A `parser.py` or `scout/kb-page-standard.md` conflict with no recorded base ("no record of the last render") can't be checked, so plain `--resolve` refuses it; after merging by hand, settle it with `--resolve <file> --drop-update`. For the page standard this is the usual case on a vault that wrote its own before the plugin shipped one: compare it with `.scout-state/drift/docs/kb-page-standard.md.plugin`, take what the user wants, then settle it.
- `error`: the file couldn't be read or written (permissions, a locked file). It was left untouched and everything else upgraded. Report the reason shown.
- `replaced` (with a `backup:` path): this was the vault's first upgrade with no record of the last render, and the file matched no release, so the plugin's version was installed and the vault's copy parked at `.scout-state/drift/<file>.vault`. `scoutctl bootstrap drift --diff` shows what the copy had; dismiss it with `scoutctl bootstrap drift --resolve <file>`, or copy it back over `<file>` to keep its edit (later upgrades then protect it).

If a `backup: .scout-state/drift/X.md.vault` line appears for a brain file (`SKILL.md`, `DREAMING.md`, `RESEARCH.md`), tell the user that the plugin's change was merged into `X.md` on the strength of its assembly header alone (a vault last upgraded before Scout recorded which snapshots it wrote), so the copy from before the merge was parked there. This happens at most once per file. Compare with `diff .scout-state/drift/X.md.vault X.md`, then dismiss it with `scoutctl bootstrap drift --resolve X.md`.

- `~/Scout/connectors.custom.yaml` (custom connectors) and
  `~/Scout/connector-probes.local.yaml` (custom probes) are user files, never
  templated, so upgrades leave them untouched — and every upgrade re-renders the
  custom connectors' sections from the current templates.

  That means a new tool never reaches a `restrict_tools` allowlist on its own. Run `"$SCOUTCTL" connectors custom list`. If a connector reads Agnes and has `restrict_tools: true`, tell the user: *colleagues can share notes with you through Agnes. Your Scout can read them only if this connector lists the three read-only tools for it; what it reads stays private to you.* Ask first, and on a yes run `"$SCOUTCTL" connectors custom allow-shared-notes '<key>'` (`SCOUTCTL` as set in the block above). Also tell them the connector must sign in with their Agnes personal access token: Agnes doesn't offer shared notes to a connector signed in through its OAuth flow (`/mcp`). Skip this step if nothing is restricted or the user says no; ask again on a later update only if they raise it.

## Step 3a: The layout move

When the output has a `layout v2: N files moved; report <path>` line, tell the user the move is done in two commits (renames, then content), that `<path>` lists what moved, the references that may not resolve, the scripts to check by hand and other work trees still on the old layout, and that open Claude Code sessions in the vault should be restarted (they still hold the old paths; until the next upgrade, links at the old entry points keep their tool calls working). The way back is in the upgrade notes: `git revert` the two commits, then `scoutctl bootstrap upgrade` on the release before layout v2.

When the upgrade printed `deferred: … the layout move is deferred: <reason>`, nothing was changed: report the reason and how to clear it, as in Step 0.

### Step 3a-2: The space review

Right after a move (or later, when the user asks), offer the space review: most notes were filed in the default space by rule, and some belong elsewhere. On a yes:

1. Run `"$SCOUTCTL" vault space-candidates --json`. Each candidate has a path, its signals (`domain:<space>`, `family-relationship`, `links-mostly:<space>`) and a suggested space.
2. For each one, read the note with `"$SCOUTCTL" kb read <path>` and propose a space, a reason and a confidence. Ask the user row by row; never move one they didn't approve.
3. For each approved row run `"$SCOUTCTL" vault move <path> --space <key>`. It moves the note (or meeting series), rewrites links to it, updates a role note's `space:` and its identity's `spaces:`, and commits.

## Step 3b: Per-note privacy — legacy markers and local-only trading paths

First tell the user, in one paragraph: any note can carry `visibility: normal` or `visibility: private` in its frontmatter. A private note is seen only by them and their own scheduled runs: its content, title and links can reach owner-only places (the vault, the app, their private Telegram chat), never Slack, connector writes, queries or anyone else's agent. Notes in a private space (`knowledge-base/personal/` and any space registered with `visibility: private`) and files under `.scout-inbox/` are private by default, with no line needed (`visibility: normal` on one of them opts it out). `federation_scope` is reserved for sharing with other people's agents later; it grants nothing yet. `scoutctl kb policy` shows the effective policy, including the paths that never leave this computer.

Then read the migration report. It never changes anything:

```bash
NEW_ROOT=""
if [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin"           # legacy single-repo scout-plugin clone
elif [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin/plugin"    # Raven-Scout/Scout monorepo clone: plugin under plugin/
fi
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(claude plugin list --json 2>/dev/null \
  | python3 -I -c 'import sys,json;d=json.load(sys.stdin);e=d if isinstance(d,list) else [p for ps in d.get("plugins",{}).values() for p in ps];print(next((p["installPath"] for p in e if p.get("id")=="scout@scout-plugin"),""))' 2>/dev/null)"
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(ls -d "$HOME"/.claude/plugins/cache/scout-plugin/scout/*/ 2>/dev/null | sort -V | tail -1)"
NEW_ROOT="${NEW_ROOT%/}"
[ -n "$NEW_ROOT" ] || { echo "PLUGIN_ROOT_NOT_FOUND"; exit 1; }
SCOUTCTL="$NEW_ROOT/.venv/bin/scoutctl"
"$SCOUTCTL" bootstrap privacy-migrate --json
```

It has three lists. Skip any that is empty; if all are, say "No privacy migration needed."

- `visibility_values`: notes whose `visibility:` line holds something other than `normal`/`private` (`PRIVATE while drafting`, `secret`). They already count as private. Ask the user about **each note separately** ("`<path>` has a non-standard `visibility:` value and is treated as private. Rewrite it to `visibility: private`?"). Only for a yes, run `"$SCOUTCTL" bootstrap privacy-migrate --set-private '<path>'`; it changes that one line and nothing else. A `refused:` line names why (a value over several lines, say): tell the user to edit that line by hand. Never offer to rewrite a value to `normal`, and never add a `visibility:` line to a note that has none.
- `private_links`: shared files (`drafts/`, anything meant to leave) that link or name a private note, by line number. Read the lines to the user by number only and suggest removing the reference, or adding `%%privacy:allow <slug>%%` on that line when it is meant. Don't edit these files yourself.
- `local_only_proposals`: folders, and files at the vault's root, that look like trading or brokerage data (`trading/**`, `TRADING.md`). Local-only paths never leave this computer: no sync, no cloud run reads them. Ask about **each path separately** ("Keep `<path>` on this computer only?"). Only for a yes, run `"$SCOUTCTL" bootstrap privacy-migrate --local-only '<path>'`; it appends to `scout-config.yaml → privacy.local_only_add` and keeps every comment. For a no, run `"$SCOUTCTL" bootstrap privacy-migrate --decline-local-only '<path>'`, so the next update doesn't ask again; it only records the answer in `privacy.local_only_declined` and shares nothing. If the user isn't sure, write nothing: the next update asks again. The user can add any other path the same way.

When the user has answered every note and path above (or all three lists were empty), run `"$SCOUTCTL" bootstrap privacy-migrate --accept` to record their consent, which hosts such as Agnes check before linking the vault.

Run these writes only while the user is here answering. A scheduled run, the app or a self-update gets this report on stderr from `bootstrap upgrade` and changes nothing; `--set-private`, `--local-only` and `--decline-local-only` refuse them.

## Step 3c: Wrap channels (Slack and Telegram)

Read `~/Scout/scout-config.yaml`. Skip this step unless `connectors.enabled` lists both `slack` and `telegram`.

- If there is no `notify.wrap_channels`, tell the user once: every run's wrap notification now goes to both channels, a Slack DM (non-private items only) and their private Telegram chat. In 0.18.3, Telegram replaced the Slack DM instead. Ask whether to keep both, or to send the wrap only to Telegram (as in 0.18.3) or only to Slack. For a one-channel answer, add this block with the Edit tool, keeping everything else in the file, and then run Step 2's `bootstrap upgrade` again so the brain files drop the other channel's section:

  ```yaml
  notify:
    wrap_channels: [telegram]   # or [slack]
  ```

- If `notify.wrap_channels` is set, say which channels get the wrap and move on.

If Step 2's upgrade failed with a `notify.wrap_channels` error, the value is misspelt or empty. Only `slack` and `telegram` are accepted. Fix it with the user, then re-run the upgrade.

## Step 4: Offer the tools Scout doesn't read yet

```bash
NEW_ROOT=""
if [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin"           # legacy single-repo scout-plugin clone
elif [ -e "$HOME/scout-plugin/.git" ] && [ -f "$HOME/scout-plugin/plugin/.claude-plugin/plugin.json" ]; then
  NEW_ROOT="$HOME/scout-plugin/plugin"    # Raven-Scout/Scout monorepo clone: plugin under plugin/
fi
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(claude plugin list --json 2>/dev/null \
  | python3 -I -c 'import sys,json;d=json.load(sys.stdin);e=d if isinstance(d,list) else [p for ps in d.get("plugins",{}).values() for p in ps];print(next((p["installPath"] for p in e if p.get("id")=="scout@scout-plugin"),""))' 2>/dev/null)"
[ -n "$NEW_ROOT" ] || NEW_ROOT="$(ls -d "$HOME"/.claude/plugins/cache/scout-plugin/scout/*/ 2>/dev/null | sort -V | tail -1)"
NEW_ROOT="${NEW_ROOT%/}"
[ -n "$NEW_ROOT" ] || { echo "PLUGIN_ROOT_NOT_FOUND"; exit 1; }
SCOUTCTL="$NEW_ROOT/.venv/bin/scoutctl"
"$SCOUTCTL" connectors uncovered --json || true
```

For each entry in `servers`, say once: "You also have <name> connected — run `/scout-connect <name>` to have Scout read it." Skip this when `servers` is empty or `error` is set.
