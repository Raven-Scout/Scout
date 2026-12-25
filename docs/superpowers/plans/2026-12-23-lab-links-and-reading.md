# Lab Links and Reading Implementation Plan (part 1 of 3)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every Lab finding and answer links to the notes behind it, and those notes open inside the Lab with a Back button.

**Architecture:** A new engine module, `scout/lab/refs.py`, is the only place that turns note names into notes and decides what a reader may see. `lab show` uses it to return links; the write commands use it to check sources. The app adds a pure navigation model (`LabReadingStack`) and shows the Knowledge Base's own `KBEditorView` in the Lab's right pane.

**Tech Stack:** Python 3 (typer, pytest) in `plugin/engine`; SwiftUI in `apps/macos`, with the test framework each neighbouring test file uses.

**Spec:** `docs/superpowers/specs/2026-12-23-lab-reading-design.md`, §1, §2, and the `--source` parts of §5. Parts 2 (Progress, §3) and 3 (articles, §4) get their own plans.

## Global Constraints

- JSON changes are additive: `SCHEMA_VERSION` stays 1, and no existing key changes meaning. The one exception is private Evidence rows for partial readers.
- Reading stays free of writes and git. Only `lab sources backfill` reads git.
- The engine decides links. The app formats dates and draws.
- A finding with no known note shows no link. Never guess: an ambiguous name gives no link.
- A note the reader may not see is never named, linked or counted in detail.
- Thread, timeline and experiment files stay readable by the previous engine.
- This repository is public. Fixtures, tests, phase text and commit messages are synthetic: reuse the `summary-drift` fixture and `alex`. Never copy from `~/Scout`.
- Contract fixtures live once, in `plugin/engine/tests/fixtures/contract/`. They are regenerated, never hand-edited or copied to the app.
- Never run `scripts/release.sh`, `release-app.sh`, `sparkle-release.sh` or any other release script. Never pass `--no-verify`. Never use bare `git stash`. Never kill processes by name.
- An implementer never runs `lab sources backfill --apply` against `~/Scout`. The owner's session does that after release.
- Each PR adds changelog fragments (`plugin/changelog.d/`, `apps/macos/changelog.d/`), never a CHANGELOG edit.

**Commands**

- `ENGINE_TEST <paths>`: from `plugin/engine`, `../../scripts/build-lock.py -- nice -n 10 .venv/bin/python -m pytest <paths> -q`
- `APP_TEST <classes>`: from `apps/macos`, `../../scripts/build-lock.py -- nice -n 10 xcodebuild test -scheme Scout -destination 'platform=macOS'` with one `-only-testing:ScoutTests/<class>` per class
- Set up once: `cd plugin/engine && uv venv && uv pip install -e ".[dev,full]"`

**Pull requests.** A: Tasks 1–9, engine and app together, since the root `CLAUDE.md` wants a new command and the app code that calls it in one PR. The app must still work with an old engine. B: Task 10 (research instructions), merged only after an engine with A is installed.

## Review Focus

1. **Two notes share a file name.** A bare link must not open the wrong one: no link in `refs`; `--source` refuses and lists both paths. (Tasks 1, 3)
2. **A Scout reply arrives while its thread page is hidden under an open note.** It stays unread until the page shows again. (Task 8)
3. **The Lab is the first tab opened, so the note index isn't built yet.** The click waits, then opens; it doesn't say the note is missing. (Tasks 7, 8)
4. **A note is renamed or deleted while open in the Lab.** The pane says "This note doesn't exist yet" with Back, never a blank pane. (Task 8)
5. **A half-typed comment on a note when the reader clicks a link or Back.** The text is saved or still there, as in the Knowledge Base. (Task 8)

## Decisions this plan makes

- **Links resolve by file name or path, not by a note's aliases.** That needs file names only, so `lab show` doesn't read the whole knowledge base. An Evidence row linked by alias, or by a name two notes share, has `path: null`; the app shows its name as plain text and opens nothing, unless no note has that name and a vault file outside the notes does (`[[action-items-2026-04-27]]`): that opens in Obsidian. Only a row with no `path` key at all (an older engine) has its name resolved by the app, which doesn't know aliases either: a link in text it can't match says "Couldn't find a note named “X”.", not that the note doesn't exist.
- **For partial readers, an Evidence row that resolves to no note is also left out**, since an alias could name a private one.
- **A run's `refs` also come from its Found line** (wikilinks and plain Evidence names), after the Evidence bullet's.
- **Opening a page already in the stack returns to it**, dropping what was above. The stack stays small and one note never has two live editors.

## File Structure

| File | Responsibility |
|---|---|
| Create `plugin/engine/scout/lab/refs.py` | Note names → notes: resolve, title, date, visibility, `refs`, plain names → links |
| Create `plugin/engine/scout/lab/backfill.py` | Match old `research run` entries to notes from git; plan and apply |
| Modify `feed.py`, `summary.py`, `ops.py`, `cli.py`, `lint.py` in `scout/lab/` | Use `refs.py`; new options, commands and warning |
| Modify `plugin/engine/scout/kb/live_run.py` | A run can't apply the backfill |
| Modify `Lab/Models/LabDocuments.swift`, `LabThreadPage.swift`, `LabThreadModel.swift`, `Lab/LabService.swift` | Decode and order the new fields; read `lab uses` |
| Create `Lab/Models/LabReadingStack.swift` | What is open in the Lab's right pane, and where a link goes. Pure |
| Create `Lab/Views/LabReadingPane.swift` | Draws the stack: Back bar, note view, missing state |
| Modify `LabListView.swift`, `LabThreadView.swift`, `LabThreadSections.swift`, `KBEditorView.swift`, `KnowledgeBaseView.swift`, `AppState.swift`, `MainWindowView.swift` | Wiring |

App paths are under `apps/macos/Scout/`, app tests under `apps/macos/ScoutTests/`, engine tests under `plugin/engine/tests/unit/`.

---

### Task 1: Resolve note names in one place

**Files:**
- Create: `plugin/engine/scout/lab/refs.py`
- Test: `test_lab_refs.py`

**Interfaces:**
- Consumes: `scout.kb.wikilinks` (`path_keys_for_md`, `resolve_target`, `is_ambiguous`, `stem_keys`, `split_target`, `WIKILINK_RE`, `frontmatter_head_info`).
- Produces:

```python
@dataclass(frozen=True)
class NoteRef:
    path: str    # vault-relative, "knowledge-base/…/x.md"
    title: str   # the H1, else the file stem
    def as_json(self) -> dict[str, str]: ...            # {"path", "title"}

class Notes:
    def __init__(self, vault: Path, visible: Callable[[str], bool]) -> None: ...
    def resolve(self, target: str) -> str | None: ...   # any note, visible or not; None if missing or ambiguous
    def candidates(self, target: str) -> list[str]: ... # every path the name could mean, sorted
    def ref(self, target: str) -> NoteRef | None: ...   # resolved and visible, else None
    def as_of(self, path: str) -> str | None: ...       # last_verified, else as_of, else None

# {file stem: path} of the thread's visible Evidence notes whose stem contains "-"
def evidence_names(thread: Thread, notes: Notes) -> dict[str, str]: ...
def refs_in(text: str, notes: Notes, names: Mapping[str, str], *, bare: bool = False) -> list[NoteRef]: ...
def link_plain_names(text: str, names: Mapping[str, str]) -> str: ...
```

- [ ] **Step 1: Write the failing tests.** The vault in `tmp_path` has `topics/drift-notes.md` (H1 `Drift, explained`, `last_verified: 2026-11-20`), `topics/cost-notes.md` (H1 `What it costs`), `topics/costs.md`, and `same-name.md` in two folders, all under `knowledge-base/`.

```python
NAMES = {"drift-notes": "knowledge-base/topics/drift-notes.md"}

def test_ref_by_stem_path_anchor_and_alias(notes):
    for target in ("drift-notes", "topics/drift-notes", "Drift-Notes.md", "drift-notes#Why", "drift-notes|see"):
        assert notes.ref(target) == NoteRef("knowledge-base/topics/drift-notes.md", "Drift, explained")

def test_ambiguous_and_missing_names_give_nothing(notes):
    assert notes.resolve("same-name") is None and len(notes.candidates("same-name")) == 2
    assert notes.ref("no-such-note") is None

def test_a_hidden_note_resolves_but_has_no_ref(vault):
    notes = Notes(vault, lambda rel: False)
    assert notes.resolve("drift-notes") and notes.ref("drift-notes") is None

def test_as_of_is_the_verified_date(notes):
    assert notes.as_of("knowledge-base/topics/drift-notes.md") == "2026-11-20"
    assert notes.as_of("knowledge-base/topics/cost-notes.md") is None

def test_refs_in_reads_links_and_plain_names_without_duplicates(notes):
    got = refs_in("See [[cost-notes]], drift-notes and [[drift-notes]].", notes, NAMES)
    assert [r.title for r in got] == ["What it costs", "Drift, explained"]

def test_bare_reads_a_comma_list_of_names(notes):
    assert len(refs_in("drift-notes, cost-notes", notes, {}, bare=True)) == 2
    assert refs_in("drift-notes, cost-notes", notes, {}) == []

@pytest.mark.parametrize("text", [
    "`drift-notes`", "[[drift-notes]]", "[x](https://a.example/drift-notes)", "https://a.example/drift-notes",
    "drift-notes-two", "my-drift-notes", "topics/drift-notes.md", "```\ndrift-notes\n```"])
def test_plain_names_leave_code_urls_links_and_longer_words_alone(text):
    assert link_plain_names(text, NAMES) == text

def test_plain_name_becomes_a_link_before_punctuation():
    assert link_plain_names("See drift-notes.", NAMES) == "See [[drift-notes]]."

def test_a_name_without_a_hyphen_is_never_matched(thread_whose_evidence_is_costs, notes):
    assert evidence_names(thread_whose_evidence_is_costs, notes) == {}
```

- [ ] **Step 2: Run** `ENGINE_TEST tests/unit/test_lab_refs.py`. Expected: FAIL, `No module named 'scout.lab.refs'`.
- [ ] **Step 3: Implement `refs.py`.** `Notes` walks `knowledge-base/` once for names (`os.walk`, no symlinks followed, dot-folders skipped) and reads a note only for its title or date, caching each. `refs_in` keeps reading order; with `bare=True` it also treats each comma-separated item outside `[[…]]` as a target. `as_of` returns a value only when it starts with an ISO date, cut to that date.
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(lab): one resolver from note names to notes`.

### Task 2: `lab show` returns links, titles and dates

**Files:**
- Modify: `scout/lab/feed.py` (`FeedItem`, `build`), `scout/lab/summary.py` (`_evidence`, `_question`, `lab_thread`)
- Modify: `test_lab_contract.py` (`_vault` adds the two Evidence notes); regenerate `tests/fixtures/contract/lab-thread.json`
- Test: `test_lab_summary.py`, `test_lab_privacy.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: `FeedItem.refs: tuple[NoteRef, ...] = ()`, in `as_json` as `"refs": [{"path", "title"}]`. `feed.build(…, links: Notes | None = None)`; without `links`, `refs` is empty (`lab list` and `standing_set` call it that way). Evidence rows are `{target, why, line, title, as_of, path}`. New top-level `private_evidence: int`.

- [ ] **Step 1: Write the failing tests.** The vault is the `summary-drift` fixture plus `topics/regeneration-cost-notes.md` (H1 `What a refresh costs`) and `topics/summary-drift-notes.md` (H1 `Why length misleads`, `last_verified: 2026-11-19`). `item(vault, kind, id)` picks one feed item.

```python
def test_run_refs_come_from_the_evidence_bullet(vault):
    [run] = [i for i in lab_thread(vault, SLUG)["feed"] if i["kind"] == "run"]
    assert run["ref"] is None
    assert run["refs"] == [{"path": "knowledge-base/topics/regeneration-cost-notes.md", "title": "What a refresh costs"}]

def test_an_answer_links_its_note(vault):
    assert [r["title"] for r in item(vault, "question", "Q1")["refs"]] == ["Why length misleads"]

def test_an_experiment_refs_its_own_note(vault):
    e1 = item(vault, "experiment", "E1")
    assert [r["path"] for r in e1["refs"]] == [e1["ref"]]

def test_evidence_rows_carry_title_date_and_path(vault):
    row = lab_thread(vault, SLUG)["evidence"][0]
    assert (row["title"], row["as_of"]) == ("Why length misleads", "2026-11-19")
    assert row["path"] == "knowledge-base/topics/summary-drift-notes.md"

def test_a_missing_note_keeps_its_row_for_a_full_reader(vault_without_notes):
    row = lab_thread(vault_without_notes, SLUG)["evidence"][0]
    assert (row["path"], row["title"], row["as_of"]) == (None, None, None)

def test_plain_names_come_back_as_links(vault_with_plain_names):
    # "see summary-drift-notes" written in plain text in each of these places
    doc = lab_thread(vault_with_plain_names, SLUG)
    for text in (doc["understanding"], doc["standing"]["text"], doc["answered"][0]["note"],
                 doc["evidence"][1]["why"], doc["timeline"][0]["bullets"][1]):
        assert "[[summary-drift-notes]]" in text

def test_a_partial_reader_gets_no_link_to_a_private_evidence_note(vault):
    # summary-drift-notes is private; it is in Evidence and in Q1's answer
    doc = lab_thread(vault, SLUG, labels=labels_without("summary-drift-notes"), full=False)
    assert [e["target"] for e in doc["evidence"]] == ["regeneration-cost-notes"]
    assert doc["private_evidence"] == 1
    assert "Why length misleads" not in json.dumps(doc)
    assert all("summary-drift-notes" not in r["path"] for i in doc["feed"] for r in i["refs"])
```

- [ ] **Step 2: Run** `ENGINE_TEST tests/unit/test_lab_summary.py tests/unit/test_lab_privacy.py`. Expected: the new tests FAIL on missing keys.
- [ ] **Step 3: Implement.** A `run`'s refs are `refs_in(evidence bullet, bare=True)`, then `refs_in(found)`; a `question`'s are `refs_in(q.note)`. Drop the thread's own front page. The bullet may be written `Evidence:` or `**Evidence:**`. Take headlines from the original text, so link brackets never reach `headline`. `lab_thread` uses one `Notes` and one `evidence_names` map throughout. For a partial reader, a row stays only when it resolves and its label is `normal`.
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Regenerate the contract:** `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/test_lab_contract.py -q`. Check that `git diff` shows only added keys in `lab-thread.json`, and neither `lab-list` file changed.
- [ ] **Step 6: Run** `ENGINE_TEST tests/unit/test_lab_*.py`. Expected: PASS.
- [ ] **Step 7: Commit** `feat(lab): show links each finding, answer and source to its note`.

### Task 3: `--source`, and no private source on a normal thread

**Files:**
- Modify: `scout/lab/ops.py` (`question_answer`, `evidence_add`, `timeline_add`, `propose`), `scout/lab/cli.py` (the matching commands), `scout/lab/lint.py`
- Test: `test_lab_ops.py`, `test_lab_cli.py`, `test_lab_lint.py`

**Interfaces:**
- Consumes: Task 1; `migration._classified(vault, rels) -> dict[str, str]`.
- Produces: `ops.question_answer(vault, slug, qid, note, now=None, *, sources: Sequence[str] = ()) -> list[str]` and `ops.timeline_add(<as now>, *, sources: Sequence[str] = ()) -> list[str]`. Both return the sources not yet in the thread's Evidence. `lint.evidence_findings(vault: Path) -> list[Finding]`, check name `lab-evidence`, never blocking.

- [ ] **Step 1: Write the failing tests:**

```python
def test_timeline_sources_write_the_evidence_bullet(vault):
    ops.timeline_add(vault, SLUG, "research run", "d", "f", "q", now=NOW,
                     sources=["summary-drift-notes", "topics/regeneration-cost-notes.md"])
    assert "- Evidence: [[summary-drift-notes]], [[regeneration-cost-notes]]" in timeline(vault)

def test_answer_sources_end_the_note(vault):
    ops.question_answer(vault, SLUG, "Q5", "Index pages.", now=NOW, sources=["summary-drift-notes"])
    assert "Index pages. Sources: [[summary-drift-notes]]." in front(vault)

def test_an_unlisted_source_is_written_and_returned(vault):
    assert ops.question_answer(vault, SLUG, "Q5", "Yes.", now=NOW, sources=["other-note"]) == ["other-note"]
    assert "[[other-note]]" in front(vault)

@pytest.mark.parametrize("source, words", [
    ("no-such-note", "no note named 'no-such-note'"),
    ("same-name", "'same-name' could be"),                       # the message also lists both paths
    ("private-note", "is private; 'summary-drift' is a normal thread")])
@pytest.mark.parametrize("write", [write_timeline, write_answer])
def test_a_bad_source_refuses_and_writes_nothing(vault, write, source, words):
    before = (front(vault), timeline(vault))
    with pytest.raises(LabError, match=re.escape(words)):
        write(vault, [source])
    assert (front(vault), timeline(vault)) == before

def test_a_private_thread_may_name_a_private_source(private_vault):
    write_timeline(private_vault, ["private-note"])
    assert "[[private-note]]" in timeline(private_vault)

def test_evidence_add_and_propose_refuse_a_private_note_on_a_normal_thread(vault):
    with pytest.raises(LabError, match="is private"):
        ops.evidence_add(vault, SLUG, "private-note", "why")
    with pytest.raises(LabError, match="is private"):
        ops.propose(vault, "new-thread", "T", "Q?", ["Q?"], [("private-note", "why")], now=NOW)

def test_evidence_add_still_takes_a_note_that_does_not_exist_yet(vault):
    ops.evidence_add(vault, SLUG, "fresh-note", "why")
    assert "[[fresh-note]]" in front(vault)

def test_lint_warns_on_a_private_evidence_row_in_a_normal_thread(vault_with_private_row):
    [f] = lint.evidence_findings(vault_with_private_row)
    assert f.check == "lab-evidence" and "private" in f.message
```

  Two CLI tests: `--source` with `--evidence` exits 2 with `use --source or --evidence, not both`; an unlisted source exits 0 and prints on stderr ``other-note isn't in the thread's Evidence; add it with `lab evidence add` ``.

- [ ] **Step 2: Run** `ENGINE_TEST tests/unit/test_lab_*.py`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** One helper, `ops._sources(vault, thread, names) -> list[str]`, checks every name before any write and returns link names: the bare stem when unique, else the path without `.md`. `evidence_add` and `propose` refuse on a normal thread when any candidate of the target is private. Refusals repeat a private name only as the caller typed it. `propose`'s migration check stays. Add `evidence_findings` to the vault-wide list in `cli_lint`.
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(lab): findings and answers name their sources`.

### Task 4: `lab uses`

**Files:**
- Modify: `scout/lab/summary.py`, `scout/lab/cli.py`
- Create (generated): `plugin/engine/tests/fixtures/contract/lab-uses.json`
- Modify: root `CLAUDE.md` contract table (the lab row gains `lab-uses.json`), `ContractFixturesTests.swift` (file list)
- Test: `test_lab_summary.py`, `test_lab_contract.py`, `test_lab_cli.py`

**Interfaces:**
- Consumes: Task 1.
- Produces: `summary.lab_uses(vault, labels=None, *, full=True) -> dict[str, Any]`, which is `{"schema_version": 1, "notes": {"<path>": [{"slug", "title"}]}}` with threads ordered by title; `scoutctl lab uses [--json] [--reader R]`. Without `--json`: one line per note, `<path>\t<slug>, <slug>`.

- [ ] **Step 1: Write the failing tests:**
  - `test_uses_lists_threads_by_evidence_note`: a note in two threads lists both, by title;
  - `test_uses_ignores_a_note_only_mentioned_in_an_answer`: its path isn't a key;
  - `test_uses_hides_private_threads_and_notes_from_a_partial_reader`: neither the private thread's slug nor the private note's path is in the JSON;
  - `test_lab_uses_contract`: goes through `_check_or_regen`.
- [ ] **Step 2: Run** `ENGINE_TEST tests/unit/test_lab_summary.py tests/unit/test_lab_contract.py`. Expected: FAIL, no `lab_uses`.
- [ ] **Step 3: Implement**, with `lab_list`'s rule for which threads a reader sees, and one shared `Notes`. Regenerate the fixture.
- [ ] **Step 4: Run** `ENGINE_TEST tests/unit/test_lab_*.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(lab): lab uses says which threads rest on a note`.

### Task 5: Link past findings from git

**Files:**
- Create: `scout/lab/backfill.py`
- Modify: `scout/lab/cli.py` (`sources_app` with `backfill`), `scout/kb/live_run.py:685` (`_lab_owner_verb`)
- Test: `test_lab_backfill.py`, `test_hooks_write_gate.py`

**Interfaces:**
- Consumes: Task 1; `git_io.git(repo, *args, check=False)`; `ops.lab_lock`, `ops._write_files`, `ops.refuse_in_a_run`; `migration._classified`.
- Produces: `Match(slug, stamp, notes: tuple[str, ...], private: int, state: Literal["write", "none", "many"])`; `backfill.plan(vault) -> list[Match]`; `backfill.apply(vault, matches) -> int`, the number of entries written.

- [ ] **Step 1: Write the failing tests**, in a real git repo under `tmp_path` with one commit per run entry:

| Test | Asserts |
|---|---|
| `test_one_to_three_evidence_notes_are_written` | state `write`; the entry's last bullet is `- Evidence: [[a]], [[b]]` |
| `test_none_and_four_or_more_are_left_alone` | states `none`, `many`; file unchanged after `apply` |
| `test_only_notes_in_the_threads_evidence_count` | another changed note isn't in `notes` |
| `test_an_entry_with_an_evidence_bullet_is_never_planned` | for `Evidence:` and `**Evidence:**` |
| `test_only_research_runs_are_planned` | `owner` and `experiment` entries are absent |
| `test_private_notes_are_skipped_and_never_named` | `private == 1`; the name isn't in the command's output |
| `test_the_commit_that_added_the_entry_is_used` | a later commit that moves the entry doesn't change `notes` |
| `test_an_uncommitted_entry_matches_nothing` | state `none` |
| `test_closed_threads_are_filled_too` | the entry is written |
| `test_apply_twice_changes_nothing_the_second_time` | second `apply(plan())` returns 0 |
| `test_plan_alone_writes_nothing` | every file byte-identical |
| `test_an_entry_edited_after_the_plan_is_skipped` | that entry unchanged, the others written |
| `test_a_run_may_not_apply` | `SCOUT_MODE` set: `LabError` |
| `test_the_hook_denies_apply_only` | `_lab_owner_verb` is True with `--apply`, False without |

- [ ] **Step 2: Run** `ENGINE_TEST tests/unit/test_lab_backfill.py`. Expected: FAIL, no module.
- [ ] **Step 3: Implement.** The adding commit is the oldest of `git log --format=%H -S"### <stamp> · research run" -- <timeline>`; its notes come from `git show --name-only --format= <sha>`. The command prints one line per entry (`<slug>  <stamp>  <notes, or why not>`), then `N to write, N with no match, N with too many`, then `Nothing changed. Add --apply to write.`
- [ ] **Step 4: Run the same command, plus** `tests/unit/test_hooks_write_gate.py`. Expected: PASS.
- [ ] **Step 5: Check the whole engine:** `ENGINE_TEST tests/`, then ruff and mypy as CI runs them. Add `plugin/changelog.d/lab-links.added.md`. Expected: all pass.
- [ ] **Step 6: Commit** `feat(lab): backfill sources for past findings`.

### Task 6: The app reads the links

**Files:**
- Modify: `Lab/Models/LabDocuments.swift`, `LabThreadPage.swift`, `LabThreadModel.swift`, `Lab/LabService.swift`
- Test: `Lab/LabContractTests.swift`, `LabThreadModelTests.swift`, `LabServiceTests.swift`

**Interfaces:**
- Consumes: the JSON of Tasks 2 and 4.
- Produces: `struct LabNoteRef { path, title: String }`; `LabFeedItem.refs: [LabNoteRef]?`; `LabEvidence.title`, `.asOf`, `.path: String?`; `LabThreadDocument.privateEvidence: Int` (0 when absent); `LabChangeLine.refs: [LabNoteRef]`; `LabThreadModel.sourcesNewestFirst(_ doc: LabThreadDocument) -> [LabEvidence]`; `struct LabUse { slug, title: String }`; `@Published LabService.uses: [String: [LabUse]]`, read after each successful list read.

- [ ] **Step 1: Write the failing tests:**
  - the regenerated `lab-thread.json` decodes, with the run's one ref;
  - the same JSON without the new keys decodes, with `refs` nil and `privateEvidence` 0;
  - `sourcesNewestFirst` puts the latest `asOf` first and undated last, with ties in page order;
  - a study's `LabChangeLine.refs` leaves out its own note, which its label already links;
  - `uses` decodes from `lab-uses.json`;
  - when `lab uses` exits 2 with `No such command`, `uses` is empty and `availability` stays `.ready`;
  - any other `uses` failure keeps the last good value.
- [ ] **Step 2: Run** `APP_TEST LabContractTests LabThreadModelTests LabServiceTests`. Expected: FAIL (new names don't compile).
- [ ] **Step 3: Implement the types and `LabService.uses`.**
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(app): decode the Lab's note links`.

### Task 7: The reading stack

**Files:**
- Create: `Lab/Models/LabReadingStack.swift` (no SwiftUI import)
- Test: `Lab/LabReadingStackTests.swift`

**Interfaces:**
- Consumes: `KnowledgeBaseService.State`, `KBNoteRequest.outcome(target:state:resolve:)`.
- Produces:

```swift
nonisolated enum LabReadingPage: Hashable, Sendable {
    case thread(String)   // slug
    case note(String)     // vault-relative path
}

nonisolated struct LabReadingStack: Equatable, Sendable {
    private(set) var pages: [LabReadingPage] = []   // above the base: the list's thread, or the findings
    var top: LabReadingPage? { pages.last }
    mutating func open(_ page: LabReadingPage, base: String?)
    mutating func back()
    mutating func clear()
}

nonisolated enum LabLinkRoute: Equatable, Sendable {
    case wait
    case page(LabReadingPage)
    case missing(String)
    static func route(_ target: String, state: KnowledgeBaseService.State,
                      resolve: (String) -> String?) -> LabLinkRoute
    static func threadSlug(ofPath path: String) -> String?   // knowledge-base/lab/<slug>/<slug>.md, else nil
}
```

- [ ] **Step 1: Write the failing tests:**
  - open then back restores the earlier pages; back on an empty stack does nothing;
  - opening `.thread(base)` empties the stack;
  - opening a page already in the stack returns to it and drops those above;
  - a front-page path routes to `.page(.thread("agent-caching"))`; a timeline or experiment path to `.note`;
  - `.idle` and `.loading` give `.wait`; `.loaded` with no match, and `.failed`, give `.missing(target)`;
  - with a real `KBIndex`, a full path ending `.md` and `name#Heading` both resolve.
- [ ] **Step 2: Run** `APP_TEST LabReadingStackTests`. Expected: FAIL (doesn't compile).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(app): the Lab's reading stack`.

### Task 8: Notes open inside the Lab

**Files:**
- Create: `Lab/Views/LabReadingPane.swift`
- Modify: `LabListView.swift` (`detailColumn`, row actions), `LabThreadView.swift`, `LabThreadSections.swift` (`LabChangeRow`, `LabSourceRow`), `Shell/MainWindowView.swift:198`, `Shell/AppState.swift:1260`, `KnowledgeBase/Views/KnowledgeBaseView.swift`
- Test: `Lab/LabListViewTests.swift`, new `Lab/LabReadingPaneTests.swift`, `Shell/PageLayoutTests.swift` (new environment objects)

**Interfaces:**
- Consumes: Tasks 6 and 7.
- Produces: `LabReadingPane`; `AppState.requestKBConnections(_ path: String)` with `@Published var pendingKBConnections: String?`; `LabThreadView(…, isShown: Bool = true)`. New `LabListCopy` words: `openInKB = "Open in Knowledge Base"`, `noteMissing = "This note doesn't exist yet"`, `read = "Read:"`. `back` exists.

- [ ] **Step 1: Write the failing tests:**
  - a change row with two refs shows both titles after `Read:`, each opening its own path; with none, no `Read:`;
  - a source row shows its title and date, or `LabThreadModel.sourceName(target)` when `title` is nil;
  - inside the Lab, `openKBNote` pushes a page and leaves `appState.requestedSidebar` nil;
  - a target no note answers to shows `noteNotFound` and leaves the stack as it was;
  - a target clicked while the index loads opens once the state is `.loaded` (Review Focus 3);
  - choosing a thread clears the stack, even the thread already chosen;
  - Open in Knowledge Base sets `pendingKBNote` and `requestedSidebar == .knowledgeBase`; Connections sets `pendingKBConnections`;
  - a thread page with `isShown: false` that reloads doesn't call `markLabSeen`; when `isShown` turns true, it does (Review Focus 2);
  - a note whose file is gone shows `noteMissing` with Back (Review Focus 4);
  - text typed in a note's comment box survives opening another note and coming Back (Review Focus 5).
- [ ] **Step 2: Run** `APP_TEST LabListViewTests LabReadingPaneTests PageLayoutTests`. Expected: FAIL.
- [ ] **Step 3: Implement the pane.** Every page from the base up stays mounted in a `ZStack` keyed by page, which keeps its scroll position. Pages below the top get `.opacity(0)`, `.allowsHitTesting(false)`, `.accessibilityHidden(true)` and `.disabled(true)`, so their keyboard shortcuts don't fire. The bar reads `‹ Back`, then `<thread title> › <note title>`, then Open in Knowledge Base. Back uses `AppShortcut.labStepBack` (⌘[). The walkthrough also uses it, but shows only when the stack is empty: opening the walkthrough clears the stack.
- [ ] **Step 4: Wire it.**
  - `MainWindowView` and `PageLayoutTests` give `LabListView` the `knowledgeBaseService`, `knowledgeBaseWriterBox` and privacy service.
  - `LabListView` calls `knowledgeBaseService.load()` on appear, and sets both `\.openKBNote` and `\.kbWikilinkHandler` for its whole subtree, so every link takes one route.
  - `LabThreadView` uses `openKBNote` wherever it called `appState.requestOpenKBNote`.
  - In the pane, `KBEditorView` gets `onOverview:` back, `onOpenLab: nil`, `onNavigate:` the same route, `onConnections: appState.requestKBConnections`.
- [ ] **Step 5: Run the same command, plus** `KBLabReadOnlyWriterTests` and `KBInlineEditDraftTests`. Expected: PASS.
- [ ] **Step 6: Commit** `feat(app): read a finding's notes inside the Lab`.

### Task 9: "Used in the Lab" on notes

**Files:**
- Modify: `KnowledgeBase/Views/KBEditorView.swift:458` (`trust`), `KnowledgeBaseView.swift`, `Lab/Views/LabReadingPane.swift`, `Lab/Views/LabListView.swift`, `Shell/AppState.swift`, `Shell/MainWindowView.swift`
- Test: `KnowledgeBase/KBTrustLineTests.swift`, `Lab/LabListViewTests.swift`

**Interfaces:**
- Consumes: `LabService.uses` (Task 6); the reading stack (Task 7).
- Produces: `KBEditorView(…, labUses: [LabUse] = [], onOpenLabThread: ((String) -> Void)? = nil)`; `AppState.requestOpenLabThread(_ slug: String)` with `@Published var pendingLabThread: String?`.

- [ ] **Step 1: Write the failing tests:**
  - two uses show `Used in the Lab:` and two thread names in the given order; none shows no line;
  - the line shows even when the trust line is otherwise empty;
  - `requestOpenLabThread` sets `requestedSidebar == .lab`; `LabListView` then selects the thread, opens its collapsed group, clears the stack and clears the request;
  - inside the Lab, the same name pushes `.thread(slug)`.
- [ ] **Step 2: Run** `APP_TEST KBTrustLineTests LabListViewTests`. Expected: FAIL.
- [ ] **Step 3: Implement**, passing `labService.uses[node.relativePath] ?? []` in both the Knowledge Base and the Lab.
- [ ] **Step 4: Run the same command.** Expected: PASS.
- [ ] **Step 5: Try it in the built app**, on a throwaway vault made from the test fixtures, never `~/Scout`: finding → note → note → Back → Back with scroll kept; ⌘[; a private note's lock; light and dark. Keep a screenshot of each for the PR.
- [ ] **Step 6: Run the whole app suite** (no `-only-testing`) under the build lock. Add `apps/macos/changelog.d/lab-reading.added.md`. Expected: all pass.
- [ ] **Step 7: Commit** `feat(app): a note says which Lab threads use it`.

### Task 10: Research runs name their sources (PR B, after A is installed)

**Files:**
- Modify: `plugin/phases/research/knowledge-integration.md:29-32`
- Test: `test_phase_lab_research.py`, `test_brain_size_budget.py`

**Interfaces:**
- Consumes: `--source` from Task 3.

- [ ] **Step 1: Write the failing test** `test_findings_and_answers_name_their_sources`: the flattened text contains `lab question answer <slug> <QID> --note "…" --source <note>`, `--questions "…" --source <note>` and `Write note names as [[links]] everywhere`.
- [ ] **Step 2: Run** `ENGINE_TEST tests/unit/test_phase_lab_research.py`. Expected: FAIL.
- [ ] **Step 3: Edit the bullets.** Move the `lab evidence add` bullet above `lab question answer`, so sources are listed first, and add: "Pass `--source <note>` once for each topic note the finding or answer rests on; leave it out when there is none. Write note names as [[links]] everywhere."
- [ ] **Step 4: Run** `ENGINE_TEST tests/unit/test_phase_lab_research.py tests/unit/test_brain_size_budget.py`. Expected: PASS. If the size budget fails, shorten these bullets; don't raise the budget.
- [ ] **Step 5: Commit** `docs(research): name the notes behind each finding`, with a `plugin/changelog.d` fragment.

## After release (the owner's session)

Run `scoutctl lab sources backfill` on the vault and go through the plan with the owner. On their yes, run it with `--apply` and commit in the vault. Expect about 46 of the 61 past entries to gain links.
