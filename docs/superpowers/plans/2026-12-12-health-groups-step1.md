# Health groups, step 1: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every Health item carries a stable `check`, a `group` (who has to act) and an `action`
(the fix). The app draws five groups from these, Settings ▸ Engine shows only a summary line, and
items link to the app screens that already exist.

**Architecture:** The engine classifies. `scout/health_groups.py` sets each run-health finding's
group, action and severity in `build_report`, and `scout/doctor_items.py` turns every doctor line
into an item. The app keeps owning the words and the layout. It reads `group` and `action`, and
falls back to its old table when an engine sends neither.

**Tech Stack:** Python 3.12 (engine, pytest), SwiftUI (app, Swift Testing / XCTest).

**Spec:** `docs/superpowers/specs/2026-12-12-health-messages-user-centred-design.md` (approved;
§6 step 1). Steps 2 (Review change sheet, `engine promote --json/--confirm`) and 3 (resolve-prompt
`doctor` kind, new playbooks) are **out of scope**.

## Global Constraints

- Groups, exactly: `broken`, `waiting`, `fix`, `guarded`, `fyi`. Severity from group: broken→`red`,
  waiting→`yellow`, fix→`yellow`, guarded→`note`, fyi→`note`.
- App headings, exactly: "Scout isn't working", "Waiting for you", "Quick fixes", "Stopped by
  Scout's safety checks", "For your information".
- The doctor's top-level `severity` and exit code do not change (D2). Only `run_health.severity`
  follows the groups.
- `action` is `{"kind": <str>, "target": <str|null>}` or `null`. The kinds are those of spec §4.3.
  The app never runs a command it was sent. A kind it doesn't build yet falls back to its existing
  behaviour.
- Contract fixtures are regenerated (`SCOUT_REGEN_CONTRACT=1`) and then `cp`'d, never edited by hand.
- No vault content, real names or local paths in fixtures, tests or copy.

## Review Focus

1. **Old engine, new app.** Findings with no `group` and a doctor with no `items` must still sort
   into the five groups (fallback table), never vanish. Test: decode the *pre-change* fixture shape
   with no new keys → every finding lands in a group, counts are non-zero.
2. **An unknown `group` or `action.kind`** from a newer engine → treated as `waiting` and as no
   special button, never a crash or a hidden item.
3. **Downgraded red must not send a "recovered" push.** A vault whose `engine.push_refused` was red
   yesterday is `guarded` today: no "Scout: runs recovered" push. A red that truly clears still
   sends one.
4. **The repeat rule ignores events with no `run`.** Three refusals with empty `run` stay
   `guarded`; three from the same `run` go `waiting`.
5. **Reviewed warnings stay reviewed.** Items for reviewed triage entries carry `reviewed_at` and
   are not counted, exactly as today.

---

## File structure

| File | Responsibility |
|---|---|
| `plugin/engine/scout/health_groups.py` (new) | Group constants, `severity_for(group)`, `check_of(id)`, `classify(f) -> Finding` (table + data rules) |
| `plugin/engine/scout/health.py` | `Finding` gains `group`, `action`; `to_dict` emits `check`, `group`, `action`; `build_report` classifies; producers set group where data decides (push split + repeat, unbrokered, integrity, recurring, slot.stale asleep, update.behind, engine.clones) |
| `plugin/engine/scout/health_notify.py` | no "recovered" when every previously pushed red key is still present (downgraded) |
| `plugin/engine/scout/doctor_items.py` (new) | `build_items(errors, notes, triage_entries) -> list[dict]`: one rule table of doctor checks |
| `plugin/engine/scout/scripts/bootstrap_auto.py` | `doctor_dict` adds `"items"` |
| `apps/macos/Scout/Engine/DoctorReport.swift` | decode `check`, `group`, `action` on findings; `items` |
| `apps/macos/Scout/Health/HealthGroup.swift` | five cases, titles, notes, fallback table |
| `apps/macos/Scout/Engine/HealthSummary.swift` | counts per group; one headline string shared by every surface |
| `apps/macos/Scout/Health/HealthPanelModel.swift`, `HealthVerdict.swift`, `HealthView.swift`, `HealthCardView.swift`, `HealthCardWords.swift` | five sections; headline; action → button |
| `apps/macos/Scout/Shell/EngineSettingsSection.swift`, `Engine/EngineSettingsModel.swift` | drop `DoctorFindingsList`; summary line + "Open Health" |
| `apps/macos/Scout/Shell/ScoutStatus.swift` | menu bar "Ready · N wait for you" |
| Fixtures | `doctor-run-health.json`, `run-ledger.json` (engine canonical → app byte copies), pins |
| `plugin/changelog.d/health-groups-step1.changed.md`, `apps/macos/changelog.d/health-groups-step1.changed.md` | changelog |

---

### Task 1: `health_groups` and the Finding fields

**Files:** Create `scout/health_groups.py`; modify `scout/health.py` (`Finding`, `build_report`); test
`tests/unit/test_health_groups.py`.

**Interfaces (produces):**
- `GROUPS = ("broken", "waiting", "fix", "guarded", "fyi")`
- `severity_for(group: str) -> str`
- `check_of(finding_id: str) -> str`: the part before the first `:`.
- `action(kind: str, target: str | None = None) -> dict[str, str | None]`
- `classify(f: Finding) -> Finding`: returns `f` with `group` and `action` filled from the table
  when the producer left them `None`, and `severity = severity_for(group)`.
- `Finding.group: str | None = None`, `Finding.action: dict | None = None`.
- `Finding.to_dict()` adds `"check"`, `"group"`, `"action"`.

**The default table** (check → group, action kind), from spec Appendix A.1. Where the table says
"by severity", the producer's old severity picks the group: red → the first group, otherwise the
second.

| check | group | action |
|---|---|---|
| auth.expired, connectors.unavailable | broken | sign_in |
| auth.login_ending | by severity: broken / waiting | sign_in |
| runs.failing | by severity: broken / fix | investigate |
| runs.paused, runs.failed_today, lease.held, session.no_progress, slot.fired_silent, slot.asleep_skipped, kb.interpreter_edits, update.last | fyi | none (slot.asleep_skipped: edit_schedule, target = slot key) |
| runs.recurring, runs.hollow_ok, lock.skips, agent_runtime.fallback, run.integrity_unchecked, changes.shallow_vault, delegate.inbox_untaken, delegate.inbox_state, delegate.state_unverified, delegate.state_unreadable, auth.token_unreadable | fix | investigate (auth.token_unreadable: open_settings target `sign_in`) |
| lease.unavailable | by severity: broken / fyi | check_again |
| gates.probe_unsafe, gates.not_loaded, agent_runtime.refused, agent_runtime.signed_out, broker.queue_unsafe, config.unreadable, lane.dark, lane.silent, scheduler.stalled | broken | investigate (scheduler.stalled: repair_engine) |
| sandbox.failed | broken | open_settings target `run_protection` |
| runs.unsandboxed, runs.sandbox_env_off | fix | open_settings target `run_protection` |
| agent_runtime.denied_calls | guarded | investigate |
| run.integrity_restored | waiting (producer sets broken when unrestored) | investigate |
| runs.broker_unavailable | fix | update_scout |
| broker.queue_failed, engine.dirty, engine.off_release, update.held, connectors.off_by_token, auth.token_expiring | waiting | investigate (connectors.off_by_token, auth.token_expiring: sign_in) |
| update.sidecars | waiting | merge_with_claude |
| update.failed | broken | update_scout |
| engine.review_pending | waiting | review_engine_branch, target = the first pending branch's name |
| delegate.inbox_waiting | waiting | review_inbox, target = inbox key |
| delegate.inbox_failed, delegate.inbox_stalled, delegate.sync_failed, delegate.sync_stalled | fix | sync_delegate, target = key |
| slot.stale, slot.never_fired | by severity: broken / fix | check_again (broken: repair_engine) |
| unknown id | by severity: red→broken, yellow→waiting, note→fyi | investigate |

- [ ] Step 1: Write the tests. `test_severity_follows_group` covers every group. `test_table_defaults`:
  for `runs.paused`, yellow in → `fyi`/`note`. `test_by_severity`: `runs.failing` red → broken, and
  yellow → fix. `test_unknown_id_by_severity`. `test_producer_group_wins`: a Finding built with
  `group="waiting"` keeps it. `test_to_dict_carries_check_group_action`:
  `slot.stale:morning` → `check == "slot.stale"`.
- [ ] Step 2: Run `.venv/bin/python -m pytest tests/unit/test_health_groups.py -q` and expect failures.
- [ ] Step 3: Implement. `build_report` maps `classify` over the findings before sorting.
- [ ] Step 4: Run the tests and expect them to pass. Then run `tests/unit/test_health.py`, which pins
  old severities. Update every assertion the table changes on purpose (paused, failed_today,
  fired_silent, no_progress, lease.unavailable <3, sandbox_env_off, denied_calls,
  integrity_restored, push_refused), and only those.

### Task 2: Producers that decide from data

**Files:** `scout/health.py`; tests in `tests/unit/test_health.py` (or the engine-push/health test
file that owns each producer; find it by grepping the finding id).

- `engine_push_findings`: the event's `status` and check decide the id.
  - `refused` by `secrets` → id `engine.push_credential`, group `waiting`, `investigate`.
  - Any other `refused` → id `engine.push_refused`, group `guarded`, action `None`. If 3 or more of
    those events in the window share one non-empty `run`, the group is `waiting` and the action
    `investigate`.
  - `failed` → id `engine.push_failed`, group `fix`, `check_again`.
  - The summary and fix keep today's wording for their own subset of events.
- `unbrokered_attribution_findings`:
  - All broker-gap: group `fix`. Action `review_drift`, target `scripts/git-safe-commit.sh`, when the
    vault's drift scan reports that file `edited`; otherwise `update_scout`. Use the drift scan
    `bootstrap_doctor` already calls, and look up how it reports the `edited` status.
  - Any no-broker row: group `waiting`, `investigate`.
- `integrity_findings`: unrestored → `broken`.
- `recurring_failures`: every failure class is the usage limit (`rate_limited`) → `fyi`.
- `slot.stale` with `cause == ASLEEP_SKIP_CAUSE` → `fyi`, `edit_schedule`, target = slot key.
- `update.behind`: from a `dev`/`unknown` engine → `fyi`; otherwise `fix`, `update_scout`.
- `engine.clones`: when some are prunable → `fix`, `run_maintenance`, target `engine_clones`;
  otherwise `fyi`.

- [ ] Step 1: One failing test per bullet, named `test_<check>_<case>`. The push tests cover:
  `names`×3 from one `run` → `waiting`; `names`×3 with `run=""` → `guarded`; `secrets`×1 →
  `engine.push_credential`; `failed`×1 → `engine.push_failed`.
- [ ] Step 2: Run them and expect failures. Step 3: implement. Step 4: run them and expect passes.

### Task 3: Notifier: no "recovered" for a downgrade

**Files:** `scout/health_notify.py` (`plan`); `tests/unit/test_health_notify.py`.

- [ ] Write the tests. `test_downgraded_red_sends_no_recovered`: prior state has `last_overall: "red"`
  and `engine.push_refused` with `last_pushed` set; the report has that finding as `note` → no
  push. `test_cleared_red_still_recovers`: the finding is absent → the "recovered" push is sent.
- [ ] Implement: prior red keys = the prior entries with a `last_pushed`. Send "recovered" only if one
  of them is absent from the current findings' notifier keys.

### Task 4: Doctor items

**Files:** create `scout/doctor_items.py`; modify `scout/scripts/bootstrap_auto.py` (`doctor_dict`);
test `tests/unit/test_doctor_items.py`.

**Interfaces (produces):** `build_items(errors: list[str], notes: list[str], triage: list[TriageEntry]) -> list[dict]`.
Each item has:
`{"id", "check", "group", "severity", "action", "text", "items": [...], "source": "error"|"warning"|"note", "review": {"reviewable", "fingerprint", "reviewed_at"} | None}`.
- Warnings come from the triage entries, reviewed ones included (`id`, `items`, `fingerprint` and
  `reviewed_at` from the entry).
- Errors get `id = "error." + sha256(text)[:12]`, notes `"note." + …`, and `review: None`.
- `check` and `group` come from one ordered rule table of `(check, source, matcher, group, action)`,
  built from spec Appendix A.2–A.4. Its rows include `install.vault_missing`, `install.jobs`,
  `install.brain_missing`, `install.sidecar`, `action_items.size`, `kb_lint.budget`,
  `vault.git_store`, `privacy.blocked`, `privacy.unchecked`, `privacy.script-raw-kb-read`(.internal,
  from the triage kind), `gates.probe`, `sandbox.status`, `status.*` (the status notes).
- An unmatched line gets check `doctor.other` and a group by source: error → broken,
  warning → fix, note → fyi.
- `doctor_dict` adds `"items": build_items(report.errors, report.notes, report.warning_triage)`, using
  the same getattr-defensive reads as the other keys.

- [ ] Write the tests. One per template family, using the exact text that `bootstrap_doctor` and
  `vault_maintenance` produce (import their constants where they exist), asserting check and group.
  `test_reviewed_warning_item_keeps_review` and `test_unmatched_falls_back_by_source` as well.
- [ ] Implement, then run the new tests plus the doctor JSON tests (`grep -l doctor_dict tests`).

### Task 5: Fixtures

- [ ] Add one finding per new behaviour to the vault builder in
  `tests/unit/test_doctor_run_health_contract.py`: an engine push refusal, so the fixture shows a
  `guarded` group. Then, from `plugin/engine`:
  `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/test_doctor_run_health_contract.py tests/unit/test_run_ledger_contract.py`.
  Check `git diff --stat` shows only those fixtures changing.
- [ ] From the repo root, `cp` both to `apps/macos/ScoutTests/Fixtures/`.
- [ ] Update the pins in `DoctorReportTests.swift` and `RunLedgerContractTests.swift` (Task 6).

### Task 6: App

**Consumes:** the JSON above.

- **Decoding.** `RunHealth.Finding` gains `check: String?`, `group: String?` and
  `action: HealthAction?`, where `HealthAction` is `{kind: String, target: String?}`. `DoctorReport`
  gains `items: [DoctorItem]?`. Every new field is optional.
- **`HealthGroup`.** Five cases: `broken`, `waiting`, `fix`, `guarded`, `fyi`, with the exact titles
  above. Folded notes:
  - guarded: "Scout stopped these. Nothing got out."
  - fyi: "These clear by themselves, or are here so you know."

  How an item's group is chosen:
  - Engine `group` when present.
  - Otherwise the old table: needsYou→waiting, noAction→fyi, upkeep→fix,
    `doctor.privacy-blocked`→guarded.
  - Otherwise a red finding or a doctor error → broken.
  - Otherwise unknown → waiting.

  Doctor install warnings take their item's `group` (matched by triage id). Doctor notes take
  theirs (fyi by default) and replace "Everything else".
- **Headline**, one function used by Settings, the Health page, the Doctor window and the menu bar:
  - broken: "Scout isn't working: \<first broken title\>"
  - waiting: "N thing(s) wait(s) for you", plus " · M quick fix(es)" when there are any
  - fix only: "Scout is running · M quick fix(es)"
  - none: "Scout is running normally"

  Menu bar: "Ready · N wait for you" or "Ready · M quick fix(es)". Notes are never counted.
- **Settings ▸ Engine.** Remove `DoctorFindingsList` and its counts. The Health row shows the
  headline, "Last checked h:mm", and an "Open Health" button that opens the Health page.
- **Action → primary button**, existing screens only:
  - review_inbox → `InboxReviewSheet` for target
  - sign_in → the existing sign-in flow
  - update_scout → "Update Scout" (`runEngineUpgrade`) on an app-managed engine; otherwise
    "Update with Claude", which launches Claude with `/scout-update` through the existing launch menu
  - edit_schedule → open that slot in the schedule editor
  - repair_engine → Repair…
  - open_settings → that Settings card
  - check_again → existing Check again
  - sync_delegate → Agent copies Sync now for target
  - investigate and every other kind (review_engine_branch, review_drift, merge_with_claude,
    run_maintenance) → today's behaviour (Fix/Investigate with Claude for findings; none for
    doctor items)
- **The Health page's "Check now"** also re-runs the doctor (spec §4.6.4).
- **Tests.** Update the pins in `HealthSummaryTests`, `EngineSettingsModelTests`,
  `HealthVerdictTests`, `HealthCardWordsTests`, `HealthPanelTests`, `ScoutStatusTests`,
  `HelpMenuTests`, `TodayPageTests`, `DoctorReportTests` and `RunLedgerContractTests`. Add the
  Review Focus tests 1, 2 and 5. Add `EngineSettingsSection.swift` to `RawMarkupGuardTests`' scanned
  files.
- **Run.** The affected suites (grep ScoutTests for every touched symbol and take the `struct` names)
  plus every `struct .*GuardTests`, ContrastPairsTests, PlainLanguageSurfaceTests, ProblemTests and
  DisplayNameTests. Run under the build lock (§Verification).

### Task 7: Lint, changelog, PR

- [ ] From `plugin/engine`: `ruff check scout tests`, `ruff format --check scout tests`,
  `mypy scout`, `python -m scout.scripts.versioning check`.
- [ ] Coverage of the new modules: `--cov=scout.health_groups --cov=scout.doctor_items` ≥ 98%.
- [ ] Changelog fragments in both subtrees (`changed`).
- [ ] Open a draft PR; send the PR number and head to the coordinator; hold.

## Verification

Engine tests and app tests each run under the local build lock, acquired in the foreground and
released in the same command.

Run only the affected files, named explicitly. CI is the gate.
