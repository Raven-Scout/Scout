# The Lab, Plan 4: migration from the research queue

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move an existing vault from the old `knowledge-base/research-queue/` model to the Lab, once, through `scout-update`. The first research run after the upgrade groups the vault's past research into a reviewable batch of proposed threads. Every remaining research-queue reference is retired.

**Architecture:**
- **The upgrade step (deterministic).** A new `scout.lab.migration` module runs inside `bootstrap upgrade`, after `migrate_perfile`. It writes `lab.md` with a "## Before the lab" section that links the old queue, and a marker, `.scout-state/lab-migration.json`. It never calls a model.
- **The grouping run (model work).** The first research run after the upgrade sees `grouping pending` from `scoutctl lab migration status`. That run does no new research. It reads the sources the engine lists (`scoutctl lab migration sources --json`), proposes the batch with `lab propose --migration`, then runs `lab migration finish`.
- **Retirement.** The session-context `research_queue` block, the install seed and the remaining copy references go. The rules that protect the history folder stay, because spec §10 keeps that folder on disk.

**Tech Stack:**
- Python 3.12, typer and pytest for the engine (`scout.lab`, `scout.scripts.bootstrap`, `session_context_kb`, `pre_session_data`, `heartbeat`);
- markdown phase files with content tests;
- Swift and Swift Testing for two small app touches.

**Spec:** `docs/superpowers/specs/2026-11-21-research-lab-design.md`. Read §10 (Migration), §11 (Privacy), §7 (heartbeat, session context) and §6.1 (proposals). The earlier plans live in `docs/superpowers/plans/`: Plan 1 is `2026-11-21-lab-plan-1-format-and-tools.md`, Plan 2 is `2026-11-22-lab-plan-2-research-brain.md` and Plan 3 is `2026-11-28-lab-plan-3-app-tab.md`.

## Global Constraints

- **Branch.**
  - Worktree `~/.scout-worktrees/lab-plan-4`, branch `feat/lab-plan-4`, cut from `feat/lab-plan-3` (draft #849, itself stacked on #831).
  - The PR is a draft, with `feat/lab-plan-3` as its base. Plans 2–4 merge together (ruling P2-c).
- **Session rules:**
  - Never run release scripts. Never use `--no-verify`. Reach `.env*` files only through `envtool`.
  - Never push, merge or open a PR (the controller does).
  - Run affected tests only, never a whole suite.
  - Never run anything against `~/Scout`; use temp-dir fixture vaults only.
- **Engine commands.** Run them from `plugin/engine` with `PYTHONPATH=<absolute plugin/engine>` and the venv at `plugin/engine/.venv`. If the venv is missing, create it with `uv venv` and `uv pip install -e '.[dev]'`. The gates are `ruff check`, `ruff format --check` and `mypy scout/lab scout/sandbox scout/scripts`.
- **App tests.** One suite at a time: `xcodebuild test -project Scout.xcodeproj -scheme Scout -destination 'platform=macOS' -only-testing:ScoutTests/<Suite> CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=""`.
- **Fixtures and phase text are anonymized.** People are Alex, Priya and Sam; the author is `alex`; no vault content. Generated snapshots and contract fixtures are never edited by hand.
- **Phase text style.** It follows Plan 2's:
  - vault-relative paths;
  - `scripts/scoutctl …`;
  - commits with `{{SCOUT_DIR}}/scripts/git-safe-commit.sh` and explicit paths;
  - KB files read through `scripts/scoutctl kb read`.

  `test_phase_privacy_rule.py`, `test_phase_explicit_path_commits.py` and `test_phase_lab_research.py` must keep passing.
- **Every lab write goes through `scout.lab` code** (`ops`, `writer`, under `lab_lock`). The migration never hand-writes a front page.
- **Size.** RESEARCH's token pin in `test_brain_size_budget.py` may be re-pinned once, in Task 4, with a dated comment (2026-11-29, Lab plan 4). Trim first.
- **Changelog fragments:** `plugin/changelog.d/lab-plan-4.changed.md`, `plugin/changelog.d/lab-plan-4.upgrade-notes.md` and `apps/macos/changelog.d/lab-plan-4.changed.md`. Use `- ` bullets with no headings.

## Rulings made while planning (flag for review)

| Ruling | Decision | Cost if wrong |
|---|---|---|
| **P4-a** | **One batch of at most 8 proposals.** The grouping run proposes the whole batch at once, as spec §10.3 asks. `lab propose --migration` bypasses the open-proposal cap (`lab.max_open_proposals`, 5), but only while the marker says `grouping pending`, and only up to **8 migration proposals in total** (engine-enforced, counted in the marker). | The owner sees up to 8 proposals at once. If 5 at a time is better, drop the bypass and let later runs propose the rest. |
| **P4-b** | **Open queue items join the grouping and don't each get a proposal.** An open or in-progress queue item that fits a group is linked as that proposal's Evidence. One that fits no group becomes its own proposal, still within the 8. An out-of-scope item isn't proposed. Every open item stays listed under "Before the lab". This narrows spec §10.2 ("each open item becomes a proposal"), so a vault with many open items doesn't get one proposal per item on top of 6–8 groups. | An open item folded into a group gets no thread of its own until the owner asks. |
| **P4-c** | **The upgrade step doesn't commit**, like `migrate_perfile` and the rest of `bootstrap upgrade`. The grouping run commits `lab.md` together with its proposals. | `lab.md` stays uncommitted until that run. |
| **P4-d** | **The old folder stays, and so do its guards.** `knowledge-base/research-queue/` stays on disk as history (spec §10.1). Its privacy ceiling (`privacy.yaml`), log globs, KB size budget and `kb_pre_filter` skip all stay. Only the code that *reads queue state for runs* and the code that *seeds* the queue go. | Four rules for a folder nobody writes to any more. |
| **P4-e** | **Private items are counted, not named.** "Before the lab" counts private open items and never names them (lab.md has normal visibility). `migration sources --json` gives private sources only to a full reader, and labels each with its `visibility`, so a proposal built from any private source starts private. | — |
| **P4-f** | **No research while the grouping is pending.** While the marker says `grouping pending`, a research run does only the grouping: no comments, experiments, threads or other proposals. That matches spec §10.3, and there are no threads yet anyway. If the run's budget ends early, the marker stays pending, and the next run continues without duplicating proposals. | One more run before research resumes. |
| **P4-g** | **The heartbeat always wants research while the grouping is pending**, whatever the proposal count. | — |
| **P4-h** | **In the app, the KB overview's research-queue tile becomes a Lab tile** linking `knowledge-base/lab/lab.md`, and `KBGraph`'s `.research` group also matches the `lab` folder. It keeps `research-queue` and `review-queue`. | — |
| **P4-i** | Mirroring the maintainer's own `RESEARCH.md` (spec §10.4) and watching the first week (spec §12 step 5) are out of scope. That is vault work for after the merge. | — |

## Review Focus

1. **Running the upgrade twice.** The second run changes nothing: there is one "Before the lab" section, the marker keeps its state, and no file is rewritten. A vault already marked `done` is never migrated again, even if a new queue file appears later. Tested in Task 1.
2. **A fresh vault or one with nothing to migrate.** Without a queue folder and without research-run topic notes, the marker says `done` and no `knowledge-base/lab/` folder is created. `lab migration status` prints `done`. Tested in Task 1.
3. **Private material.**
   - A private open queue item is counted, never named, under "Before the lab".
   - `migration sources --json` hides private sources from a reader who isn't full.
   - A `--migration` proposal built from a private source must pass `--visibility private`. The engine refuses a `--migration` proposal that links a private source as Evidence while it is itself `normal`.

   Tested in Tasks 1 and 2.
4. **A grouping run cut short.** The next run resumes. The engine keeps the 8-proposal total across runs. A second `--migration` proposal with an existing slug is refused. After `finish`, any `--migration` proposal is refused (`the lab migration is finished`). Tested in Task 2.
5. **A vault that already has lab threads before it upgrades** (for example, Plan 2 runs on a dev vault). The migration still writes "Before the lab" without touching those threads. `migration sources` leaves out topic notes that an existing thread already lists as Evidence. Tested in Tasks 1 and 2.

---

### Task 1: The upgrade step: `scout.lab.migration`

**Files:**
- Create: `plugin/engine/scout/lab/migration.py`
- Modify: `plugin/engine/scout/scripts/bootstrap.py`
  - `_stage_migrations` (~:1368) calls `lab_migration.migrate(cfg.vault)` after `migrate_perfile`;
  - remove `knowledge-base/research-queue` from `_CAT1_DIR_LAYOUT` (~:137);
  - remove the `research-queue.md` entry from `_INSTALL_ONLY_TEMPLATES` (~:229-230).
- Delete: `plugin/templates/knowledge-base/research-queue.md.tmpl`
- Modify: `plugin/engine/scout/lab/ops.py`. Add `set_before_the_lab(vault: Path, body: str) -> None`. Under `lab_lock`, it writes or replaces the `## Before the lab` section of `lab.md`, then rebuilds the index through `write_index`.
- Test: `plugin/engine/tests/unit/test_lab_migration.py` (new)
- Modify tests:
  - `test_bootstrap_upgrade.py` (add the lab step);
  - `test_template_manifest.py` (drop the research-queue seed cases at ~:91 and ~:111, and the research-queue dir in ~:117).

**Interfaces:**
- Produces, in `scout.lab.migration`:
  - `MARKER = ".scout-state/lab-migration.json"`.
  - `@dataclass(frozen=True) class MigrationState` with:
    - `state: Literal["grouping-pending", "done"]`;
    - `started: str` (an ISO stamp);
    - `finished: str | None`;
    - `proposals: list[str]` (the slugs made with `--migration`);
    - `queue_items: list[str]` (vault-relative paths of the open items found).
  - `MAX_MIGRATION_PROPOSALS = 8`.
  - `def read_state(vault: Path) -> MigrationState | None`. It returns None when there is no marker, and raises `LabError` on a corrupt one.
  - `def write_state(vault: Path, state: MigrationState) -> None`. It writes the file atomically, holding `lab_lock`.
  - `def open_queue_items(vault: Path) -> list[QueueItem]`, where `QueueItem(path: str, title: str, status: str, visibility: str)`. These are the `knowledge-base/research-queue/*.md` files whose status is in `("open", "in-progress", "in_progress", "")`. The title comes from frontmatter `title`, else the first `# ` heading, else the file stem. Visibility comes from `scout.kb.privacy.own_visibility`.
  - `def research_topic_notes(vault: Path) -> list[str]`: vault-relative `knowledge-base/topics/**.md` paths that are still in the tree and were touched by any commit whose subject matches `^research(?: \[[^\]]*\])?:`. That covers both `research [HH:MM]:` and the older `research:`. Read them with `git log --format=%s%x00 --name-only`, through the engine's existing git helper if one exists. The list is sorted and has no duplicates.
  - `def migrate(vault: Path) -> dict`:
    - With a marker present, it returns `{"migrated": False, "state": <state>}` and writes nothing.
    - Otherwise, when `open_queue_items` or `research_topic_notes` is non-empty, it writes "Before the lab" and the marker `grouping-pending`, and returns `{"migrated": True, "open_items": n, "topic_notes": m}`.
    - Otherwise it writes the marker `done` and nothing else, and returns `{"migrated": False, "state": "done"}`.

**The "Before the lab" body (exact copy).**
- The opening line is `Research before the Lab lived in the research queue, in knowledge-base/research-queue/. Those files stay as history; runs no longer read them.` It is plain text, with no wikilink to `research-queue.md`: that file may not exist, and a dangling link would fail lint.
- Then `Open when the Lab started:`, followed by one line per normal open item, `- [[<file stem>]] — <title>`.
- Then `- <n> private items, not listed.` when n > 0.
- When there are no open items, the list lines are replaced by `No open items.`

- [ ] **Step 1: Write the failing tests** in `test_lab_migration.py`, against temp vaults built in each test. Use synthetic queue items such as `knowledge-base/research-queue/2026-04-02-summary-drift.md` with frontmatter `title: "Summary drift"`, `status: open`, plus one `done` and one `visibility: private`. Commit topic notes with `git` in the temp vault under the subjects `research [01:11]: …` and `consolidation [08:00]: …`.
  - `test_migrate_writes_before_the_lab_and_a_pending_marker`: the exact body (the normal item named, the private one counted, the done one absent), `state == "grouping-pending"`, and `queue_items` listing both open paths.
  - `test_migrate_twice_changes_nothing` (Review Focus 1): the second run gives `{"migrated": False, …}`, and the bytes of `lab.md` and the marker are unchanged.
  - `test_a_done_marker_is_never_migrated_again`: a new open queue file added after `done` changes nothing.
  - `test_nothing_to_migrate_marks_done_and_creates_no_lab_folder` (Review Focus 2).
  - `test_research_topic_notes_are_the_research_runs_own`: a note committed under `research [..]` is listed. One committed only under `consolidation [..]` is not. A deleted note is not.
  - `test_existing_threads_are_kept` (Review Focus 5): a vault that already has an active thread keeps that thread, and `lab.md` lists it plus the new section.
  - `test_a_corrupt_marker_raises`.
- [ ] **Step 2: Write the failing bootstrap tests.**
  - In `test_bootstrap_upgrade.py`, `test_upgrade_runs_the_lab_migration_once`: install, plant queue items, upgrade, check the marker; upgrade again and nothing changes.
  - In `test_template_manifest.py`, `test_install_seeds_no_research_queue`: a fresh install creates neither `knowledge-base/research-queue.md` nor `knowledge-base/research-queue/`.
- [ ] **Step 3: Run them; they fail.**
- [ ] **Step 4: Implement** `migration.py`, `ops.set_before_the_lab` and the bootstrap changes, then delete the template. `migrate_perfile` stays as it is. It turns a legacy `research-queue.md` list into per-file items, which this step then reads. It still runs first.
- [ ] **Step 5: Run the new tests, the existing `test_migrate_perfile*.py`, `test_lab_ops.py`, `test_bootstrap_upgrade.py` and `test_template_manifest.py`.** All pass. Then run the gates.
- [ ] **Step 6: Commit** `feat(lab): scout-update moves a vault onto the Lab (marker + Before the lab)`.

### Task 2: Migration verbs and the `--migration` proposal

**Files:**
- Modify: `plugin/engine/scout/lab/cli.py`. Add a `migration` sub-app with `status`, `sources` and `finish`, and add `--migration` to `propose`.
- Modify: `plugin/engine/scout/lab/ops.py`. `propose(..., migration: bool = False)`.
- Modify: `plugin/engine/scout/lab/migration.py`. Add `sources(vault, labels, full) -> dict` and `finish(vault) -> MigrationState`.
- Test: `plugin/engine/tests/unit/test_lab_migration_cli.py` (new)

**Interfaces:**
- Consumes: Task 1's `MigrationState`, `read_state`, `write_state`, `open_queue_items`, `research_topic_notes` and `MAX_MIGRATION_PROPOSALS`.
- Produces:
  - **`scoutctl lab migration status`** prints exactly one line:
    - `not started` (no marker);
    - `grouping pending: <k> of 8 proposals made`;
    - `done`.

    It exits 0 in every case.
  - **`scoutctl lab migration sources --json [--reader …]`** prints
    `{"schema_version": 1, "state": "...", "queue_items": [{"path","title","status","visibility"}], "topic_notes": [{"path","visibility"}], "already_in_threads": [<paths>]}`.
    - `topic_notes` leaves out every note that an existing thread already lists as Evidence; those go in `already_in_threads` instead.
    - For a reader who isn't full, private entries are left out. The visibility map comes from `cli._labels`.
  - **`scoutctl lab migration finish`** sets `state: done` and `finished`. It prints `ok lab migration finished (<k> proposals)`. When the state isn't `grouping-pending`, it fails with `LabError("the lab migration is not pending")`.
  - **`lab propose … --migration`**:
    - It is refused unless the state is `grouping-pending`, with `the lab migration is finished` or `the lab migration has not started`.
    - It skips the `max_open_proposals` check.
    - It is refused once the marker already lists 8 proposals (`the migration batch is full (8 proposals)`).
    - It appends the slug to `proposals` in the marker, under the same `lab_lock` hold as the write.
    - It is refused when the proposal is `normal` and any `--evidence` target is the file stem of a private source: one listed with `visibility != "normal"` in `sources(vault, None, full=True)`. The message is `a proposal built from private material must be --visibility private`.
    - A plain `propose`, without `--migration`, behaves exactly as before.

- [ ] **Step 1: Write the failing tests** (CLI through `typer.testing.CliRunner`, on temp vaults built by calling Task 1's `migrate`):
  - `test_status_lines`: each of the three states prints its exact line.
  - `test_sources_lists_open_items_and_research_notes`: the exact JSON keys, and a non-full reader gets no private entries (Review Focus 3).
  - `test_sources_leaves_out_notes_already_in_a_thread` (Review Focus 5).
  - `test_migration_proposals_bypass_the_open_cap_up_to_8`:
    - with `max_open_proposals` at 5, six `--migration` proposals succeed;
    - the ninth is refused with the exact message;
    - the marker lists 8 slugs.
  - `test_plain_propose_still_hits_the_cap`.
  - `test_migration_propose_is_refused_after_finish` (Review Focus 4), plus `finish` twice failing with `not pending`.
  - `test_resume_after_a_cut_short_run` (Review Focus 4): 3 proposals, then a new process (a fresh `CliRunner` call) makes 5 more; the 9th is refused, and an existing slug is refused.
  - `test_private_evidence_needs_a_private_proposal` (Review Focus 3).
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the new file plus `test_lab_ops.py`, `test_lab_cli*.py` (whichever exist) and `test_lab_contract.py`. All pass, and the contract fixtures don't change. Then run the gates.
- [ ] **Step 5: Commit** `feat(lab): migration status, sources and finish; --migration proposals`.

### Task 3: Retire the research-queue reads and seeds; the heartbeat

**Files:**
- Modify: `plugin/engine/scout/scripts/session_context_kb.py`. Remove these and their exports:
  - `research_queue()` (~:443-481);
  - `RESEARCH_QUEUE_MAX_BYTES`, `_QUEUE_OPEN` and `_PRIORITY_RANK`, where nothing else uses them;
  - `_trim_queue`;
  - the `("research_queue", …)` entry in `_SECTIONS` (~:554).

  Also update the module docstring.
- Modify: `plugin/engine/scout/scripts/pre_session_data.py`. Remove the `SessionContext.research_queue` field (~:93-95) and its fill (~:531, ~:550-576). `get_kb_sections` returns what is left. Update every caller; grep for `get_kb_sections`.
- Modify: `plugin/engine/scout/scripts/heartbeat.py`. `research_wanted` returns True first when `migration.read_state(vault)` is `grouping-pending` (ruling P4-g). Update its docstring.
- Modify tests:
  - `test_session_context_kb.py`: remove the queue tests (~:263-296), and update the budget and context assertions that name `research_queue` (~:335-347, 382-396, 406, 417, 534-540).
  - `test_lab_summary.py:245`: the key order no longer mentions `research_queue`.
  - `test_heartbeat_run.py:455`: rename it to `test_run_picks_research_on_an_empty_lab`, with the same assertion.
  - `test_heartbeat_config.py` or the research-wanted tests: add `test_research_is_wanted_while_the_grouping_is_pending`. Five open proposals plus a pending marker gives True.
- Leave (ruling P4-d):
  - `privacy.yaml:63`;
  - `privacy.snapshot.json`;
  - the `scout-config.yaml` log_globs and budget for `research-queue`;
  - `kb_pre_filter.SKIP_KB_SUBDIRS`;
  - `migrate_perfile`.

**Interfaces:**
- Consumes: Task 1's `migration.read_state`.
- Produces: `SessionContext` without `research_queue`. The `lab` block is unchanged.

- [ ] **Step 1: Write the failing test:** `test_research_is_wanted_while_the_grouping_is_pending`, plus `test_session_context_has_no_research_queue`, which asserts `"research_queue" not in` the built context dict.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Implement the removals and the heartbeat check.** Then run `grep -rn "research_queue\|research-queue" plugin/engine/scout`. Only the P4-d keeps, `migrate_perfile` and `lab/migration.py` should remain. List each remaining hit in the report, with the reason it stays.
- [ ] **Step 4: Run** `test_session_context_kb.py`, `test_pre_session_data*.py`, `test_heartbeat*.py`, `test_lab_summary.py`, `test_kb_pre_filter*.py` and `test_kb_privacy.py`. All pass. Then run the gates.
- [ ] **Step 5: Commit** `refactor(engine): runs no longer read the research queue`.

### Task 4: The grouping run (research phase), and the remaining copy

**Files:**
- Modify: `plugin/phases/research/research-targets.md`. Add **Step 0: The Lab migration** before Step 1a.
- Modify: `plugin/phases/research/commit-notify.md`. The grouping run's wrap names the proposals and says how many open items went where.
- Modify: `plugin/phases/modes/kb-deep-work.md:23`. The session-context row names `lab` instead of `research_queue`.
- Modify: `plugin/phases/modes/kb-deep-work.md:58`. Triage sends a research idea to the Lab: an owner-style `[for research]` line in `inbox.md`, the route Plan 2 built. It no longer goes to `research-queue/`.
- Modify: `plugin/skills/scout-ask/SKILL.md:97`. Describe the Lab's open questions and proposals instead of the research queue.
- Modify tests:
  - `plugin/engine/tests/unit/test_phase_lab_research.py`, for the new pins;
  - `test_phase_assembly.py:240`, whose negative list stays green;
  - `test_brain_size_budget.py`, one dated re-pin of RESEARCH.

**Step 0 must say all of this:**
- Run `scripts/scoutctl lab migration status` first. On `grouping pending`, this run is the grouping run (ruling P4-f):
  - it does no new research;
  - it runs no experiments;
  - it skips Steps 1a–1f and Phase 2.
- Read `scripts/scoutctl lab migration sources --json`. Read the listed notes through `scripts/scoutctl kb read`.
- Group the topic notes into **6–8 threads**, each with one driving Question and 2–5 starting open questions those notes leave unresolved. Each open queue item either:
  - joins the group it fits, as `--evidence <stem>=<why>`;
  - becomes its own proposal;
  - or is left out as out of scope for this vault.

  At most 8 proposals in all, including any made by an earlier cut-short run. `status` shows how many.
- Propose each with `scripts/scoutctl lab propose --migration …`.
  - A proposal built from any source whose `visibility` isn't `normal` uses `--visibility private`.
  - A note no group takes stays as plain reference.
- Then run `scripts/scoutctl lab migration finish`, and commit `knowledge-base/lab/` with explicit paths: each new thread folder and `knowledge-base/lab/lab.md`.
- If the budget ends first, don't finish. The next run continues: `status` counts what was made, and an existing slug is refused.
- On `not started` or `done`, go on to Step 1a.

- [ ] **Step 1: Write the failing pins** in `test_phase_lab_research.py`:
  - `test_step0_runs_the_migration_check_first`: Step 0 appears before Step 1a, and names `lab migration status`, `grouping pending`, `lab migration sources --json`, `lab propose --migration` and `lab migration finish`.
  - `test_grouping_run_does_no_research`: the text says no new research and no experiments.
  - `test_grouping_batch_is_6_to_8_and_at_most_8`: the strings "6–8" and "At most 8".
  - `test_grouping_privacy`: `--visibility private` appears in Step 0.
  - `test_no_research_queue_left_in_phases_or_skills`: no file under `plugin/phases/` or `plugin/skills/` contains `research-queue` or `research_queue`.
  - The existing command-exists test covers the new verbs, since Task 2 added them.
- [ ] **Step 2: Run them; they fail.**
- [ ] **Step 3: Write the text.** Trim elsewhere in RESEARCH first. Then re-measure, and lower or raise the RESEARCH pin once, with the dated comment.
- [ ] **Step 4: Run** `test_phase_lab_research.py`, `test_phase_assembly.py`, `test_phase_privacy_rule.py`, `test_phase_explicit_path_commits.py` and `test_brain_size_budget.py`. All pass.
- [ ] **Step 5: Commit** `feat(research): the grouping run moves past research into the Lab`.

### Task 5: App touches, changelog, docs

**Files:**
- Modify: `apps/macos/Scout/KnowledgeBase/Views/KBOverviewView.swift:27`. The `research-queue` quick link becomes `("lab", "knowledge-base/lab/lab.md", "Lab", <icon>)`, with the same icon as the sidebar (`flask`). Copy the tuple shape from the existing line.
- Modify: `apps/macos/Scout/KnowledgeBase/Models/KBGraph.swift:33-34`. `.research` also matches the `lab` directory. It keeps `research-queue` and `review-queue`.
- Modify tests: `apps/macos/ScoutTests/KnowledgeBase/KBEntityGroupTests.swift`, around :36 and :60. Add a `knowledge-base/lab/summary-drift/summary-drift.md` case expecting `.research`. Add a KB overview test (or extend the existing one) that the Lab tile targets `knowledge-base/lab/lab.md`.
- Create:
  - `plugin/changelog.d/lab-plan-4.changed.md`:
    - `- **Research runs no longer read the research queue.** The first research run after this update groups past research into up to 8 proposed Lab threads for you to approve or reject; open queue items are folded into them or listed in lab.md under "Before the lab".`
    - `- \`scoutctl lab migration status|sources|finish\` and \`lab propose --migration\` drive that one-time grouping.`
  - `plugin/changelog.d/lab-plan-4.upgrade-notes.md`: `- \`knowledge-base/research-queue/\` stays on disk as history. Nothing writes to it any more, and new vaults no longer get one.`
  - `apps/macos/changelog.d/lab-plan-4.changed.md`: `- The Knowledge Base overview links the Lab instead of the research queue.`
- Modify: `plugin/README.md`, only where it still says new vaults get a research queue. Grep for it.

- [ ] **Step 1: Write the failing Swift tests.**
- [ ] **Step 2: Run** `-only-testing:ScoutTests/KBEntityGroupTests` and the overview suite. They fail.
- [ ] **Step 3: Implement the two Swift edits, the fragments and the README.**
- [ ] **Step 4: Run** the two suites, `ButtonStyleGuardTests`, and `python -m scout.scripts.changelog check`. All pass.
- [ ] **Step 5: Run every engine test file this plan touched, once.**
- [ ] **Step 6: Commit** `feat(app): KB overview links the Lab; changelog for the migration`.
- [ ] **Step 7: Report the PR body's parts:**
  - rulings P4-a–i;
  - each Review Focus item with its covering test names;
  - the remaining research-queue hits and why each stays.
