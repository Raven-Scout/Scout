# Health messages, from the owner's side — design

Status: **approved by the owner on 2026-12-12.** §7 records the answers to the review questions,
and the design below already includes them.

## 1. Why

The owner (Scout's main user) opened Settings ▸ Engine and read:

> 1 problem · 9 warnings · 3 notes — Needs attention

Under it were sentences like "4 engine pushes a run asked for in the last 7 days were refused or
failed (by check: names 3, vault_content 1)…" and "Run /scout-update: an old
scripts/git-safe-commit.sh doesn't name the commits it makes." The verdict: **"I don't understand
any of these problems or warnings."**

The words are only part of it. When you look closely at what each message means, four things go
wrong:

1. **Severity measures the engine's alarm, not the owner's job.** The one red "problem" on that
   screen was a safety check doing its job: the push broker refused a run's branch because it held
   the vault's words. Nothing left the Mac, and there is nothing to do. But red does more than colour
   that row. It turns the panel to "Needs attention", lights the menu-bar status, and makes
   `health notify` send an `action_required` desktop and Telegram push.
2. **Review queues are listed as warnings.** "15 proposals have waited over a week" and "2 engine
   branches wait for your review" are to-do items. Each has an owner-only decision behind it. They
   sit in the same list as broken config.
3. **Every fix is a terminal command, even where the app already has the screen.** The app has a
   working inbox review sheet, a schedule editor with Run late, a Claude sign-in flow and engine
   Repair/Update. None of them is linked from the message that needs it.
4. **Two surfaces tell the story in two voices.** The main window's **Health page** (⌘6) already
   rewrites findings in plain words, groups them ("Needs you", "No action needed", "Upkeep") and has
   buttons. **Settings ▸ Engine**, where the owner looked, prints the engine's raw sentences, literal
   backticks included, with no buttons. Its counts disagree with the Health page: "3 notes" counts
   run-health notes and leaves out the doctor's ten `notes[]` lines.

Some advice is also simply wrong for the owner's setup. One example is
`changes.unbrokered_attribution`, which says "Run /scout-update". On a vault whose
`git-safe-commit.sh` carries the owner's own edit, which upgrades keep on purpose,
`/scout-update` never clears that warning.

## 2. Goals, non-goals, anti-goals

**Goals**
- Each item answers three questions in plain words, in this order: **what happened**, **does it
  matter**, **what do I do**. The last answer may be "nothing".
- Red means one thing: **Scout isn't doing its job, or a safety guarantee may have failed.** Only
  red pushes a notification or says "Needs attention".
- Items that wait on an owner decision sit in their own list, with a button that opens the place
  where the owner makes it.
- Wherever the app has, or can cheaply get, a screen for the fix, a button replaces the terminal
  command. The command stays available under Technical details.
- One Health story. Settings ▸ Engine shows a one-line summary and an "Open Health" button. It
  keeps no list of its own.

**Non-goals**
- Changing what any check detects. This is about classification, wording and actions.
- Rewriting the CLI's text output (`scoutctl bootstrap doctor` stays a developer report).
- The iOS app.

**Anti-goals**: these would count as failure even if everything technically works.
- Hiding a real safety event to make the panel green. A run that tried to push a credential, a
  commit made while the privacy check was down, or a protected file a run changed must stay
  visible and open.
- "Mark reviewed" spreading to protection items. They stay unreviewable, as #453 decided. Only
  their group changes.
- The app making owner-only decisions without the owner. Promote, discard, accept and reject stay
  behind an explicit confirmation, as they are today.

## 3. Approaches considered

| | What | Trade-off |
|---|---|---|
| **A. App only** | Drop the findings list from Settings, re-group in `HealthGroup.table`, add deep links. | Cheap, with no contract change. But the engine still calls a safety stop red, so the menu bar, the sidebar dot, `scoutctl health` exit codes, `/scout-status` and the Telegram push all stay wrong. Doctor lines still have no ids, so the app keeps matching on text (`HealthCardWords.swift:235-244`), which breaks whenever the engine rewords a line. |
| **B. Engine owns everything** | The engine emits plain-word titles, groups and actions. The app renders them verbatim. | One voice everywhere, CLI included. But it throws away the app's tested plain-word tables (`HealthCardWords`, ~200 rows), and the engine becomes the UI copywriter for a SwiftUI app. Large. |
| **C. Engine classifies, app words** *(recommended)* | The engine adds three facts to every item: a stable `check` id, a `group` (who has to act) and an `action` (what the fix is, as a machine verb). It also fixes the severities. The app keeps owning the words and the layout, keyed by `check` instead of by text. | One contract change, additive. The engine decides what it knows best: whether a refusal was a content check or a network failure, and whether the script carries a vault edit. The app keeps its tables and tests. The notifier and CLI get honest severities for free. |

I recommend **C**. B's single voice would mostly help the Telegram push. Under C, red only fires
for real breakage, so the engine's sentence there is acceptable.

## 4. Design

### 4.1 Five groups, and what each means

Every item the owner sees belongs to exactly one group. The engine sets it, because it depends on
facts only the engine has.

| `group` | Panel heading | Means | Severity | Shown |
|---|---|---|---|---|
| `broken` | **Scout isn't working** | Runs aren't happening or are failing, or a safety guarantee may have failed (something may have got through). | red | open, always first |
| `waiting` | **Waiting for you** | Something only the owner can decide, which won't clear by itself: a review queue, a choice, a merge. | yellow | open |
| `fix` | **Quick fixes** | Upkeep with a known fix, usually one button. Today's runs are fine. | yellow | open, after Waiting |
| `guarded` | **Stopped by Scout's safety checks** | A check stopped something, and nothing got out. Listed so the owner knows it happened. | note | folded |
| `fyi` | **For your information** | Clears by itself, or is a status line. | note | folded |

**Severity rule (engine):** `severity` is derived from `group` as above, so the existing
`red/yellow/note` contract keeps its meaning for old readers. It is no longer set per check by hand.
`run_health.severity` follows from it: the worst finding.

*Builder's notes, my calls:*
- The doctor's top-level `severity` and exit code do **not** change. Run health never feeds them,
  and that is deliberate (D2, `bootstrap_doctor.py:66-69`): an expired login must not fail an
  upgrade's post-upgrade check. `items[]` (§5) carries the group for display only.
- The notifier still reads only `health.evaluate` findings (`health_notify.py:405`), and pushes only
  those in `broken`. Doctor items in `broken` (`install.*`, `privacy.unchecked`, …) don't push, as
  today. The app shows them through the sidebar dot and the headline. Making the notifier run the
  doctor on every sweep is out of scope.

**Headline (app):** at most two counts, and never a count of notes:

- any `broken` → red dot, "Scout isn't working: \<first broken title\>"
- else any `waiting` → amber dot, "N things wait for you" (+ " · M quick fixes" if any)
- else any `fix` → grey-amber dot, "Scout is running · M quick fixes"
- else → green dot, "Scout is running normally"

The folded groups show their count in the disclosure ("Stopped by Scout's safety checks (2)"),
never in the headline.

### 4.2 Each item: three lines, then the details

```
<Title: what happened, in the owner's words>
<One line: does it matter — and if nothing to do, say "Nothing to do.">
[Primary button]  [Mark reviewed]?  Technical details ›
```

Technical details holds what is there today: the engine's sentence, the fix as the engine wrote it,
the commands (monospace, with Copy), the files, the log and the check id. Engine text appears
nowhere else, and backticks render as code. Settings ▸ Engine moves under the same rule, so
`RawMarkupGuardTests` gains `EngineSettingsSection.swift`.

### 4.3 Actions instead of terminal commands

The engine sends `action: {kind, target?}`. The app maps `kind` to a button and words it. It never
runs an arbitrary command it was sent. An unknown `kind` falls back to "Investigate with Claude".

| `action.kind` | Button (app) | What it does | Exists today? |
|---|---|---|---|
| `review_inbox` (target: delegate key) | **Review suggestions** | Opens `InboxReviewSheet` for that delegate | Sheet exists; link is new |
| `review_engine_branch` (target: branch name) | **Review change** | New sheet: diffstat, diff and commits, with "Open draft PR" and "Discard" | **New, approved (§7 Q5).** `engine promote --yes` needs a terminal and the branch name typed back (cli.py:623-654), a speed bump before a push to Scout's repository. The sheet keeps that same speed bump: it shows the **whole change** (every commit and the full diff, not only the diffstat), and "Open draft PR" stays disabled until the owner types the branch name back into a field in the sheet. The engine gains `engine promote <name> --json` (the preview the sheet shows) and `--confirm <name>`. `--confirm` is refused unless it equals the branch name, and inside a scheduled run, like `inbox review promote` (cli.py:9125). Discard confirms first, too. |
| `sign_in` | **Sign in to Claude again** | `ClaudeSignInSheet` | Exists |
| `update_scout` | **Update Scout** (app-managed engine) / **Update with Claude** (dev- or plugin-managed) | `runEngineUpgrade()`, or launch Claude with `/scout-update` through `LaunchClaudeMenu` | Both pieces exist; the link is new |
| `review_drift` (target: file) | **Compare my edit** | Launches Claude with a prompt that runs `scoutctl bootstrap drift --diff` (a plain flag that diffs every edited file), looks at the target file, and explains the choice: keep the edit, or take the plugin's version | Resolve-prompt pattern exists; new playbook |
| `merge_with_claude` (target: file) | **Merge with Claude** | Resolve prompt for sidecars and conflict markers | New playbook |
| `edit_schedule` (target: slot) | **Edit schedule** | Opens `SlotEditForm` on that slot, at Run late / Skip | Form exists; deep link is new |
| `repair_engine` | **Repair…** | Existing onboarding / `bootstrap auto` repair | Exists |
| `run_maintenance` (target: `vault`, `engine_clones`, `action_items_fit`) | **Tidy up** / **Clean up** / **Move overflow to backlog** | Runs one allow-listed owner command after a confirmation that shows its dry run: `scoutctl vault maintenance`, `scoutctl engine prune --yes`, `scoutctl action-items fit --apply`. The last one applies once and leaves the owner's `action_items.fit` setting as it is. | **New.** The app calls none of these today; each needs a `--json` result the app can read. |
| `sync_delegate` (target: key) | **Sync now** / **Pull now** | `delegate sync <key>` / `inbox sync` | Sync now exists (`DelegateStatusService.swift:118`); `inbox sync` is a new call for the app |
| `open_settings` (target: section) | **Open Run protection** / **Open Sign-in** | Opens Settings at that card | Exists |
| `check_again` | **Check again** | Re-runs `runs --json` and `bootstrap doctor --json` | Exists |
| `investigate` | **Investigate with Claude** | Resolve prompt for the finding | Exists; doctor lines gain a resolve-prompt kind `doctor <check>` |
| `none` | (no button) | — | — |

Every button that changes something (promote, discard, prune, maintenance, fit) confirms first,
naming what it will change. Nothing here can run inside a scheduled run: these are owner actions,
refused by the existing in-run guards.

### 4.4 The four messages the owner saw: before → after

**Engine pushes refused** (`engine.push_refused`, by `names` and `vault_content`)

- Before (red, **problem**): "4 engine pushes a run asked for in the last 7 days were refused or
  failed (by check: names 3, vault_content 1). A vault_content, names or secrets refusal means the
  branch held the vault's words or a credential." The fix is a paragraph about
  `~/.scout-worktrees/<name>`, `scoutctl engine inspect` and never running git in the clone.
- After (`guarded`, folded): **"Scout stopped 4 changes to its own code from leaving your Mac"**.
  Line: "They contained words from your notes. Nothing was sent. Nothing to do." Under Technical
  details: the checks that refused (names ×3, notes' text ×1), the clone names, and the `inspect`
  command with its warning.
- Split by the event's `status` and check (`engine_push.py:90-101`), into three ids. Notify
  state and resolve prompts are keyed by id.
  - `engine.push_refused`: status `refused` by any check except `secrets`. That covers request,
    clone (hooks, a symlinked `.git`, a foreign origin), branch, paths, content, names,
    vault_content, limits and owner. Group: `guarded`.
    - **Repeat rule (§7 Q1):** 3 or more such refusals in 7 days from the same kind of run make
      the item `waiting` instead. Copy: **"A run keeps trying to send Scout's code with words from
      your notes"**. Line: "Scout stopped it N times this week. Nothing was sent, but look at what
      the run is trying to do." Button: Investigate with Claude.
    - "The same kind of run" means the same **slot** (schedule name). The event's `run` field
      can't be the key: it is the broker's folder name (`scout-broker.XXXXXX`), random for every
      run, so a schedule refused once a day would never repeat. Each engine-push event records
      its run's slot (the `SCOUT_MODE` the runner exports) in a `slot` field, and repeats are
      counted by it.
    - Events that name no slot (older engines, a push the owner asked for) share one "unknown"
      bucket, so 3 of them in 7 days still escalate. Fail toward Waiting, never toward hidden.
    - It is one id either way, so the group depends on the data, as `slot.stale` does.
  - `engine.push_credential`: a `secrets` refusal → `waiting`. Copy: "A run put a credential
    into a change to Scout's own code. Scout stopped it, but look at which run had it." Button:
    Investigate with Claude.
  - `engine.push_failed`: status `failed`, a technical failure in push, remote, git or clone →
    `fix`. Copy: "Scout couldn't send N changes to its own code". Button: Check again.

**Commits the changes map had to guess** (`changes.unbrokered_attribution`, `broker-gap`)

- Before (warning): "5 runs in the last 7 days had the commit broker on, but it couldn't name every
  commit it made, so the changes map worked out which commits were Scout's from git instead (best
  effort). Automatic rollback never acts on those." → "Run /scout-update: an old
  scripts/git-safe-commit.sh doesn't name the commits it makes."
- After (`fix`): **"Undo can't act on 5 runs' changes"**. Line: "A helper script that saves Scout's
  changes is older than this version of Scout, so it doesn't label them. Today's runs are fine."
- The button depends on a fact the engine checks: whether the script carries a vault edit
  (`vault_drift` status `edited`).
  - Not edited → **Update with Claude** (`update_scout`).
  - Edited → **Compare my edit** (`review_drift`), with the line "Your copy has your own changes,
    so updates keep it. Compare it with Scout's version."
- The second form, where some runs committed with **no** broker at all (`health.py:1375-1385`), is
  different. Such a run could write the git dir and hide its own commits, so a guarantee may not
  have held. → `waiting`: "N runs saved changes without Scout's save checker, so some of their
  changes may not be listed. Look at what they changed." Button: Investigate with Claude.

**Delegate suggestions waiting** (`delegate.inbox_waiting`)

- Before (warning): "Delegate inbox \<agent\>: 15 proposals have waited over a week for your review
  (observations and comments)" → "Look at them with: scoutctl inbox review"
- After (`waiting`): **"15 suggestions from \<agent\> have waited over a week"**. Line: "Notes and
  comments another AI agent proposed for your knowledge base. Nothing changes until you accept
  them." Button: **Review suggestions** (opens the existing sheet).

**Engine branches waiting** (`engine.review_pending`)

- Before (warning): "2 engine branches a run made wait for your review: \<branch\> (1 commit, +3
  lines), \<branch\> (1 commit, +2 lines). Nothing reaches Scout's repository until you promote it."
  → "`scoutctl engine promote <name>` shows the branch…"
- After (`waiting`): **"Scout wants to change its own code: 2 small changes wait for you"**. Line:
  "Nothing changes until you say yes." Button: **Review change** (new sheet; v1 fallback: Go
  through it with Claude). Each change is one row in the card, with its size.

Every other current message is listed with its after-copy in **Appendix A**.

### 4.5 Mockup

The Health page (main window, ⌘6) after the change, with the owner's current state:

```
┌ Health ───────────────────────────────────────────────────────────────┐
│ ● 2 things wait for you · 1 quick fix                    [Check now]  │
│   Last finished run: <schedule>, today at 8:04 AM                     │
│                                                                       │
│ WAITING FOR YOU                                                       │
│ ┃ Scout wants to change its own code: 2 small changes wait for you    │
│ ┃ Nothing changes until you say yes.                                  │
│ ┃   · <change 1>   1 commit, +3 lines                                 │
│ ┃   · <change 2>   1 commit, +2 lines                                 │
│ ┃ [Review change]                              Technical details ›    │
│                                                                       │
│ ┃ 15 suggestions from <agent> have waited over a week                 │
│ ┃ Nothing changes until you accept them.                              │
│ ┃ [Review suggestions]                         Technical details ›    │
│                                                                       │
│ QUICK FIXES                                                           │
│ ┃ Undo can't act on 5 runs' changes                                   │
│ ┃ Your copy of a helper script has your own changes, so updates      │
│ ┃ keep it. Compare it with Scout's version.                           │
│ ┃ [Compare my edit]                            Technical details ›    │
│                                                                       │
│ ┃ Today's action list is bigger than Scout is built for              │
│ ┃ Scout can move the overflow to your backlog.                        │
│ ┃ [Move overflow to backlog]  [Mark reviewed]  Technical details ›    │
│                                                                       │
│ › Stopped by Scout's safety checks (2)                                │
│ › For your information (7)                                            │
│ › Reviewed (1)                                                        │
│                                                                       │
│ THE LAST TWO WEEKS  ▁▃▅▅▃▆▇▅▃▅▆▇▅▅                     Show every run │
└───────────────────────────────────────────────────────────────────────┘
```

Settings ▸ Engine, where the list used to be:

```
Health    ● 2 things wait for you · 1 quick fix         [Open Health]
          Last checked 9:41
```

The menu bar reads "Ready · 2 wait for you" (amber) instead of "Ready · 9 warnings". It reads
"Scout isn't working" (red) only for `broken`.

### 4.6 Other fixes the inventory turned up

1. **Overlaps become one item.** The doctor emits its own line for seven conditions that run
   health also reports: delegate inbox failed/stalled/untaken, delegate mirror failed/stalled,
   token expiring, sandbox failed, sandbox off by env, gate probe, brain sidecars. Under the shared
   `check` id the engine emits one item, not two.
2. **Status lines leave Health.** These are settings state, not health: "run sandbox: enforced",
   "gate probe passed", "run brokers: on", "Scheduled runs use your interactive Claude login",
   "delegate mirror … last synced", "delegate inbox … last pulled". Each belongs on its own
   Settings card (Run protection, Sign-in, Agent copies). Those cards read their own commands
   (`protection status --json`, `auth status --json`, `delegate status --json`), not the doctor's
   `notes[]`. So the builder checks card by card, and a line leaves Health only once its card
   shows the same fact. No line just vanishes.
3. **"Mark reviewed" stops un-reviewing itself.** Some reviewable warnings fingerprint their own
   text, which holds a number or an age: action-item sizes, run-timeout p90, the sign-in wait age,
   the Lab-migration day count, inbox untaken counts and vault-maintenance bands. Each new number
   brings back a warning the owner already reviewed. For these, the fingerprint moves to `check` +
   items + the condition's level (e.g. "over the hard limit", the maintenance size band), never the
   rendered sentence. *My call:* review ids (`warning_triage.id`) stay exactly as they are, and
   `check` is a new, separate field. So only these text-keyed warnings come back, and only once,
   the first time the new fingerprint is computed. Everything else stays reviewed. No migration.
4. **The Health page's "Check now" also re-runs the doctor.** Today it refreshes only `runs --json`.
5. **The ledger/doctor split stays, with one count.** The Health page reads run findings from
   `runs --json` and install items from the doctor. Settings, the menu bar and the Doctor window
   read the same items through `HealthSummary`, so every surface shows the same numbers.
6. **The Doctor window becomes "Technical report".** It stays the raw engine view for diagnostics,
   with a link "See it in plain words on the Health page".

## 5. Contract changes

The run-health and doctor JSON are a cross-subtree contract, so this lands as **one PR touching
both `plugin/` and `apps/macos/`** (root CLAUDE.md, "Cross-cutting changes").

**Engine**
- `health.Finding` gains `check` (the id's family, e.g. `slot.stale`), `group` and `action`.
  These flow into `bootstrap doctor --json` and `runs --json` alike. `severity` is derived from
  `group` (§4.1).
- The doctor's `errors[]`, `warnings[]` and `notes[]` strings stay for one release, for old apps.
  Alongside them, a new `items[]` holds one entry per line:
  `{id, check, group, severity, action, text, items, review: {reviewable, fingerprint, reviewed_at}}`.
  It absorbs `warning_triage` and `warning_groups`, which stay for one release.
  - Every line gets a stable `check`. These are new, e.g. `action_items.size`, `kb_lint.budget`,
    `vault.git_store`, `privacy.blocked`, `install.brain_missing`.
  - The app's text matching (`HealthCardWords.swift:235-244`) is deleted.
- `scoutctl health resolve-prompt` gains the kind `doctor <check>`, so install items get
  "Investigate with Claude" too.
- `engine.push_refused` splits into `engine.push_refused`, `engine.push_credential` and
  `engine.push_failed` (§4.4).
- New: `scoutctl engine promote <name> --json` (preview, with every commit and the full diff) and
  `--confirm <name>` (§7 Q5). These are needed for `review_engine_branch`. The maintenance actions
  need `--json` results from `vault maintenance`, `engine prune` and `action-items fit`.
- `engine.push_refused` gains the repeat rule of §4.4. Its events are counted by slot; each
  engine-push event records its slot.
- `health notify` pushes `broken` only. A finding that moves out of red sends no "recovered" push
  on the release that moves it.

**Fixtures, regenerated never by hand, all in the same commit**
- `doctor-run-health.json`: the vault builder in `test_doctor_run_health_contract.py` gains one
  item per group, a `review_engine_branch` action and a `review_drift` action. The app's byte copy
  is updated, and so are the pins in `DoctorReportTests.swift`.
- `run-ledger.json`: findings carry the new fields. Its byte copy and the pins in
  `RunLedgerContractTests.swift` are updated.
- `resolve-prompt.json`: one `doctor` kind document. Its byte copy and the pins in
  `ResolvePromptContractTests.swift` are updated.

**App compatibility**
- New fields are optional to decode. An engine without `group` falls back to today's
  `HealthGroup.table`, kept for one release and then deleted.
- `HealthGroup` becomes the five groups. Tests pinning strings move with it: `HealthSummaryTests`,
  `EngineSettingsModelTests` (`findingCountsLabel`), `HealthVerdictTests`, `HealthCardWordsTests`,
  `ScoutStatusTests`, `HelpMenuTests`, `TodayPageTests`.

**Changelog:** one fragment in each subtree (`changed`).

## 6. Order of work, after approval

1. Engine: `check`/`group`/`action` on findings, plus `items[]` on the doctor, plus fixtures; app
   decoding, five groups, Settings summary line and links to existing sheets. One PR.
2. Engine: `engine promote --json/--confirm`; app: the Review change sheet. One PR.
3. Resolve-prompt `doctor` kind, plus the new playbooks (`review_drift`, `merge_with_claude`). One PR.

## 7. The owner's decisions (2026-12-12)

1. **Refused pushes:** folded under "Stopped by Scout's safety checks", with nothing to do. A repeat
   (3 or more in 7 days from the same slot) moves up to Waiting for you, as "a run keeps
   trying this" (§4.4).
2. **Integrity restored** (a run changed a protected file and Scout put it back): `waiting`, "look
   at what the run did". Not red. The unrestored case stays `broken`.
3. **Settings ▸ Engine:** a summary line plus "Open Health", with no second list (§4.5).
4. **Headings:** the five as proposed: Scout isn't working / Waiting for you / Quick fixes /
   Stopped by Scout's safety checks / For your information.
5. **Promote from the app:** yes. The Review change sheet shows the whole change and keeps the
   terminal's speed bump: the owner types the branch name back to confirm (§4.3). Step 2 of §6
   ships the promote button.

## 8. Left to the builder

- Exact app copy for each row in Appendix A, within the three-line rule. App titles that exist
  today stay unless the appendix changes them.
- Where each new `check` id is assigned in `bootstrap_doctor.py`, and how the overlaps of §4.6
  are deduplicated.
- Whether `items[]` replaces `warning_triage` on the release after next or later.

---

## Appendix A. Every current message: meaning, group, action

"Today" is the severity and the word the app counts it under now. "After" is the proposed group and
button. Templates are abbreviated; the exact strings are in `scout/health.py` and
`scout/scripts/bootstrap_doctor.py`.

### A.1 Run-health findings (`run_health.findings[]`)

| check | Today | What it means, in plain words | Owner must act? | After: group · title (app) | Action / button | App can do it? |
|---|---|---|---|---|---|---|
| `auth.expired` | red · problem | Runs can't sign in to Claude, so nothing runs. | Yes | broken · "Scheduled runs can't sign in to Claude, so Scout isn't running" | `sign_in` | Yes (exists) |
| `runs.paused` | yellow · warning | Claude usage limit; runs resume at the reset by themselves. | No | fyi · "Runs are paused until \<time\> by a Claude usage limit" | none | — |
| `runs.failing` (1 run) | yellow · warning | The last run failed; the next one often covers it. | Not yet | fix · "The last run failed" | `investigate` | Yes |
| `runs.failing` (2+) | red · problem | Runs keep failing. | Yes | broken · "Scheduled runs keep failing" | `investigate` | Yes |
| `runs.recurring` | yellow | Runs fail on and off (not usage limits). | Probably | fix · "Runs failed N times in two days, on and off" (fyi if every failure was a usage limit) | `investigate` | Yes |
| `runs.failed_today` | yellow | A schedule failed today, and hasn't finished a run since. | Not yet | fyi · "\<schedule\> failed today; its next run usually clears it" | `investigate` | Yes |
| `runs.hollow_ok` | yellow | The last run "succeeded" in under a minute with no work. | Probably | fix · "The last run stopped before doing its work" | `investigate` | Yes |
| `lock.skips` | yellow | Runs skipped because a long session held the vault. | Maybe | fix · "N runs were skipped because another session held Scout's folder" | `investigate` | Yes |
| `lease.unavailable` (<3) | yellow | Agnes didn't grant the writer lease; runs retry. | No | fyi · "Agnes didn't let the last run write; it retries by itself" | `check_again` | Yes |
| `lease.unavailable` (3+) | red | Same, persistently. | Yes | broken · "Runs can't write Scout's folder: Agnes isn't granting access" | `investigate` | Yes |
| `lease.held` | note | Agnes was running that work itself. | No | fyi | none | — |
| `gates.probe_unsafe` / `gates.not_loaded` | red | Privacy hooks can't be proven loaded, so runs are skipped. | Yes | broken · "Runs are on hold: Scout can't confirm its privacy checks load" | `investigate` | Yes |
| `agent_runtime.refused` | red | The runtime a schedule uses isn't allowed; runs skipped. | Yes | broken | `investigate` | Yes |
| `agent_runtime.fallback` | yellow | A schedule's runtime setting is unreadable; it ran on Claude Code. | Yes | fix | `investigate` | Yes |
| `agent_runtime.denied_calls` | yellow | Some tool calls were refused; the run went on without them. | Usually no | guarded · "Scout's checks refused N tool calls in the last run" | `investigate` | Yes |
| `agent_runtime.signed_out` | red | A non-Claude runtime isn't signed in; its runs are refused. | Yes | broken | `investigate` | Yes |
| `sandbox.failed` | red | The write sandbox can't start; runs skipped. | Yes | broken | `open_settings` (Run protection) | Yes (exists) |
| `runs.unsandboxed` | yellow | The last run ran without the write sandbox. | Yes | fix | `open_settings` | Yes |
| `runs.sandbox_env_off` | note | A test switch turned the sandbox off for real runs. | **Yes** (today a note) | fix · "The last run ran without Scout's write sandbox" | `investigate` | Yes |
| `run.integrity_restored` | red | A run changed a protected file; Scout put it back. | Look | waiting · "A run changed one of Scout's protected files; Scout put it back" (§7 decision 2) | `investigate` | Yes |
| `run.integrity_restored` (unrestored) | red | Same, but it couldn't be put back. | Yes | broken | `investigate` | Yes |
| `run.integrity_unchecked` | yellow | The post-run integrity check couldn't run. | Yes | fix | `investigate` | Yes |
| `session.no_progress` | yellow | A stuck run holds the folder; the next run ends it. | No | fyi · "A stuck run is holding Scout's folder; the next run ends it" | none | — |
| `runs.broker_unavailable` | yellow | The last run saved without the commit broker. | Yes | fix | `update_scout` / `review_drift` (as for unbrokered) | Yes |
| `broker.queue_unsafe` | red | Something unexpected is in the broker queue; queued saves stop. | Yes | broken | `investigate` | Yes |
| `broker.queue_failed` | yellow | Queued saves couldn't be applied. | Yes | waiting · "N saves a run queued didn't go through" | `investigate` | Yes |
| `changes.unbrokered_attribution` (broker gap) | yellow | See §4.4. | Yes | fix · "Undo can't act on N runs' changes" | `update_scout` or `review_drift` | Yes |
| `changes.unbrokered_attribution` (no broker) | yellow | Runs saved without the save checker; some changes may be hidden. | Look | waiting | `investigate` | Yes |
| `changes.shallow_vault` | yellow | The vault is a shallow clone, so changes can't be traced. | Yes | fix | `investigate` (+ copy command) | Partly |
| `kb.interpreter_edits` | note | Bookkeeping on a migration. | No | fyi | none | — |
| `runs.refused_calls` (new, #618) | note | How many calls the gate refused in the last week, by kind. | No | guarded | none | — |
| `engine.review_pending` | yellow | See §4.4. | Yes | waiting | `review_engine_branch` | New sheet |
| `engine.push_refused` (any refusal except `secrets`) | **red · problem** | See §4.4. | No | guarded | none (details only) | — |
| `engine.push_refused` (3+ in 7 days from one slot) | red | A run keeps trying to send code holding notes' words. | Look | waiting · "A run keeps trying to send Scout's code with words from your notes" | `investigate` | Yes |
| `engine.push_credential` (new; was `push_refused` by `secrets`) | red | A run had a credential in a branch. | Look | waiting | `investigate` | Yes |
| `engine.push_failed` (new; was `push_refused` with status failed) | yellow | The push failed for a technical reason. | Maybe | fix | `check_again` | Yes |
| `engine.clones` | note | Disk used by runs' clones; pruned by itself. | No | fyi (or fix · "N clones are due to be removed" when some are due) | `run_maintenance` (`engine_clones`) | Yes |
| `engine.dirty` / `engine.off_release` | yellow | The dev engine has edits or isn't on main, so upgrades stop. | Yes | waiting | `investigate` | Yes |
| `delegate.inbox_waiting` | yellow | See §4.4. | Yes | waiting | `review_inbox` | Yes (exists) |
| `delegate.inbox_failed` / `inbox_stalled` | yellow | An agent's suggestions aren't being pulled. | Yes | fix | `investigate` until `inbox sync` exists (Sync now is the mirror's sync and pulls nothing in), then `sync_delegate` | Yes |
| `delegate.inbox_untaken` | yellow | Stray files in an agent's folder; ignored. | Tidy | fix | `investigate` | Yes |
| `delegate.inbox_state` / `state_unverified` / `state_unreadable` | yellow | Scout can't trust its delegate records; nothing syncs. | Yes | fix | `investigate` | Yes |
| `delegate.sync_failed` / `sync_stalled` | yellow | An agent's copy of the notes is behind. | Yes | fix | `sync_delegate` | Yes |
| `config.unreadable` | red | scout-config.yaml doesn't load. | Yes | broken | `investigate` | Yes |
| `connectors.unavailable` | red | Runs got none of the claude.ai connectors. | Yes | broken | `sign_in` | Yes |
| `connectors.off_by_token` | yellow | Token sign-in means no connectors. | Decide | waiting | `sign_in` | Yes |
| `auth.login_ending` | red / yellow | The runs' Claude sign-in ends (or ended). | Yes | broken (ended) / waiting (soon) | `sign_in` | Yes |
| `auth.token_unreadable` | yellow | The token couldn't be read (Keychain locked). | Yes | fix | `open_settings` (Sign-in) | Yes |
| `auth.token_expiring` | yellow | The long-lived token expires soon. | Yes | waiting | `sign_in` (fallback setup) | Yes |
| `slot.never_fired` / `slot.stale` | yellow | A schedule hasn't run when expected. | Check | fix · "\<schedule\> hasn't run since \<when\>" | `check_again` | Yes |
| `slot.stale` (asleep skip) | yellow | It skipped because the Mac was asleep, as set. | No | fyi | `edit_schedule` | Yes (link new) |
| `slot.stale` (all slots) | red | Nothing is running. | Yes | broken | `repair_engine` | Yes |
| `slot.fired_silent` | yellow | A run ended without recording how. | No | fyi | none | — |
| `slot.asleep_skipped` | note | Skipped while asleep, as set. | No | fyi | `edit_schedule` | Yes |
| `scheduler.stalled` | red | The scheduler isn't ticking. | Yes | broken | `repair_engine` | Yes |
| `lane.dark` / `lane.silent` | red | A kind of run has produced nothing for days. | Yes | broken | `investigate` | Yes |
| `update.failed` | red | The update failed. | Yes | broken | `update_scout` | Yes |
| `update.held` | yellow | An update is on hold. | Look | waiting | `investigate` | Yes |
| `update.sidecars` | yellow | An update left files to merge by hand. | Yes | waiting | `merge_with_claude` | New playbook |
| `update.last` | note | Status line. | No | moves to Settings ▸ Updates | — | — |
| `update.behind` | note | A release is available. | Yes | fix | `update_scout` | Yes |

### A.2 Doctor errors (`errors[]`, red today)

| check (new) | Message today (abbreviated) | Plain words | After | Action |
|---|---|---|---|---|
| `install.vault_missing` | vault directory missing / not a directory | Scout's folder isn't there. | broken | `repair_engine` |
| `install.schedule` | missing / invalid schedule.yaml | The schedule file is gone or broken. | broken | `investigate` |
| `install.config` | missing / invalid scout-config.yaml, version stamps missing | The settings file is gone or broken. | broken | `investigate` |
| `install.core_file` | cat-1 file missing/empty | A file every run needs is missing. | broken | `repair_engine` |
| `install.jobs` | launchd/cron job not registered, plist/crontab names a missing scoutctl, plist in a protected folder | The scheduler job isn't installed right. | broken | `repair_engine` |
| `install.claude_bin` | run-scout.sh CLAUDE_BIN isn't executable | Runs can't find Claude Code. | broken | `investigate` |
| `install.runtime_missing` | \<runtime\> isn't installed | A runtime a schedule uses is missing; its runs skip. | broken | `investigate` |

### A.3 Doctor warnings (`warnings[]`, yellow today)

| check (new) | Message today (abbreviated) | Plain words | After | Action |
|---|---|---|---|---|
| `install.brain_missing` | brain file missing (or deleted in a commit) | A run's instructions are missing; it runs without them. | fix | `update_scout` |
| `install.sidecar` | \<file\>.proposed-merge pending; live file has conflict markers; sidecar removed unresolved; parser sidecar | An update needs a hand merge; until then the old version runs. | waiting | `merge_with_claude` |
| `install.runner_backup` | runner backup present | A leftover backup from an old update. | fyi (reviewable) | none |
| `install.drift_conflict` | vault edit conflicts with a plugin update | Your edit and an update clash; yours still runs. | waiting | `review_drift` |
| `install.scout_tz` | scout-tz.sh broken | Dates in runs may be wrong. | fix | `update_scout` / `review_drift` |
| `install.undo_leftovers` | N leftover undo temp files | Harmless leftovers. | fix | `investigate` |
| `install.engine_pointer` | shim dangling, engine pointer ×5, plist unparseable/empty args | The app and scheduler point at different engines. | fix | `repair_engine` |
| `install.job_check_skipped` | launchctl/crontab unavailable | Couldn't check (inside a sandbox). | fyi | none |
| `config.connectors_custom` | connectors.custom.yaml problems | A custom connector is skipped until fixed. | fix | `investigate` |
| `config.wrap_channels` | notify.wrap_channels names no connector | Runs send no wrap message. | fix | `investigate` |
| `config.heartbeat` / `config.vault_maintenance` | bad setting, default used | A setting is ignored. | fix | `investigate` |
| `config.runtime_unresolved` | runs can't resolve their agent runtime | Runs that load it refuse to start. | broken | `investigate` |
| `action_items.size` | action items past its hard limit | Today's list is too big for Scout. | fix | `run_maintenance` (`action_items_fit`) |
| `action_items.duplicates` | [#t1], [#t2] open twice | Two items say the same thing differently. | waiting | `investigate` |
| `kb_lint.budget` / `kb_lint.exclude` / `kb_lint.config` | kb-lint size budget / exclude list / config problems | A size setting needs one line changed. | fix | `investigate` |
| `kb_lint.unreadable` | kb_lint config can't be read | No size check runs. | fix | `investigate` |
| `lab.migration` | Lab migration stuck / can't run | A one-off Lab migration is stuck; research runs keep trying. | fix | `investigate` |
| `lab.unverified_comments` | unverified owner comments in the Lab | Comments that look like yours aren't proven yours, so runs ignore them. | waiting | `investigate` |
| `vault.git_store` | git stopped packing, loose objects, missing worktrees, folder over N MB, weekly maintenance failed | Scout's folder is getting slow or big. | fix | `run_maintenance` (`vault`) |
| `privacy.blocked` | privacy: N blocked outbound checks or denied reads | The privacy check held private notes back from a shared place. | **guarded** | none (details: what was stopped) |
| `privacy.unchecked` | N commits made while the privacy check couldn't run | Saves went unchecked for private links. | **broken** (a guarantee may have failed) | `investigate` |
| `privacy.repo_sync_cache` | repo sync: Agnes's Local-Only list isn't cached / stale | One commit check warns instead of blocking. | fix | `investigate` |
| `privacy.runner_no_reader` | a runner doesn't mark its reads as unattended | A custom runner's reads look like yours. | fix | `investigate` |
| `privacy.script-raw-kb-read` (high) | N vault scripts read the KB directly … can leave the vault | Scripts that may send notes without privacy labels. | waiting | `investigate` (+ Mark reviewed) |
| `privacy.script-raw-kb-read.internal` (low) | … likely stays in the vault | Same, but they can't send anything. | fyi (+ Mark reviewed) | none |
| `limits.ignored` | budget.per_runtime values ignored | A run limit you set isn't in effect; only you can loosen it. | waiting | `investigate` |
| `limits.usage_future_rows` | usage tracker has rows dated in the future | The daily ceiling skips odd rows. | fix | `investigate` |
| `scan.failed` | could not check vault drift / scripts / run limits | A check couldn't run. | fix | `check_again` |
| `gates.probe` (doctor) | gate probe failed | Same as `gates.*` above; merged. | broken | `investigate` |
| `gates.shell_snapshot` | Claude Code's shell snapshot runs … the gate doesn't model | A Claude Code update changed a tool the privacy check watches. | fix | `update_scout` |
| `sandbox.status` (doctor) | run sandbox couldn't check / failed / conflict / env off | Merged with the run-health sandbox items. | as above | `open_settings` |
| `delegate.*` (doctor) | mirror/inbox sync failed, stalled, untaken, tracked copies | Merged with run-health `delegate.*`. Tracked copies: fix, `investigate`. | as above | as above |
| `runs.timeout` | slot X: N runs stopped at the run timeout / p90 above it | Some runs need longer than they're allowed. | waiting (raise the limit?) | `investigate` |
| `runtime.*` | runtime version / modes / template / sign-in problems | A non-Claude runtime can't run its schedules. | fix | `investigate` |
| `auth.token_file_mode` | token file readable by others | Your Claude token's file is too open. | fix | `run_maintenance`-style one-step fix (chmod 600) |
| `auth.wrapper_predates_token` | claude-with-retry.sh predates the token | The stored token is never used. | fix | `update_scout` |
| `process.stale_sign_in` | a sign-in has been waiting N hours | An abandoned sign-in blocks new ones. | fix | `investigate` |

### A.4 Doctor notes (`notes[]`, never counted today)

| Message today | After |
|---|---|
| run sandbox: enforced / not checked here / off / this shell has SCOUT_RUN_SANDBOX | Settings ▸ Run protection card only ("off" stays a `fix` item if the owner didn't choose it) |
| gate probe passed for claude \<version\> | Run protection card only |
| run brokers: on; run broker queue waiting/failed | Run protection card; "failed" merges with `broker.queue_failed` |
| Scheduled runs use your interactive Claude login (…); the last run signed in with … | Sign-in card only |
| delegate mirror/inbox last synced/pulled | Agent copies card only |
| N plugin-owned files carry vault edits that upgrades keep | fyi · "N of Scout's files have your own edits, which updates keep" (`review_drift`) |
| an upgrade replaced N files and parked the old copies | fyi (`review_drift`) |
| kb: N project pages wait for an interactive rebuild | fyi · "N project pages are too big for the nightly pass" (`investigate`) |
| kb search: no ripgrep on the runs' PATH | fix · "Searches are slow: ripgrep isn't installed" (copy `brew install ripgrep`) |
| dreaming fact-check skipped N times | fyi |
| run timeout readiness (p90 vs planned) | fyi (folded) |
| run lengths unreadable / no awake length / runtime check couldn't run / long-running scoutctl process | fyi |
| run health could not be evaluated | broken · "Scout couldn't check how runs are doing" (`investigate`) |
