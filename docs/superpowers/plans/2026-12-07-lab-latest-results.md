# Lab: where each thread stands, and its latest results — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every Lab thread's page opens with a dated "where it stands" and a feed of its latest results, built by the engine from files sessions already write, and the thread list shows each thread's newest result. A first visit to the Lab tab walks the owner through what the Lab is and how to steer it.

**Architecture:**
- **Engine first.** A new `scout.lab.studies` scans the study notes under `knowledge-base/projects/*/research/`. A new `scout.lab.feed` merges them with the thread's Lab experiments, answered questions and timeline into a dated feed plus a "running now" list. `summary.py` adds both to `lab show --json` and `lab list --json`.
- **The app only draws.** It decodes the new keys and puts two sections at the top of the thread page and one line in the list row. The walkthrough is app copy; its one live fact (whether experiments are on) comes from `lab list`'s existing `switches`. No feed assembly, headline extraction or result counting in Swift; it only formats dates for display.
- **Two releases.** Part 1 (Tasks 1–9) teaches the parser the optional `## Where it stands` heading and ships everything that reads. Part 2 (Tasks 10–11) adds the `lab standing set` writer and the research-run step. Part 2 merges only after a release containing Part 1 is installed in the vault and in every other engine copy on the machine (spec §3, Rollout).

**Tech Stack:** Python 3.12, typer, PyYAML and pytest for the engine; markdown phase files with content tests; SwiftUI and Swift Testing for the app.

**Spec:** `docs/superpowers/specs/2026-12-07-lab-latest-results-design.md`. It builds on `docs/superpowers/specs/2026-11-21-research-lab-design.md`. Read the whole spec first; this plan cites its sections (§1–§7).

## Global Constraints

- **Branches.**
  - Part 1: branch `feat/lab-latest-results`, cut in this worktree (`~/.scout-worktrees/lab-latest-results`) from `design/lab-latest-results` (it carries the spec commit).
  - Part 2: branch `feat/lab-standing-set`, cut from the tip of Part 1. Its PR is a draft with `feat/lab-latest-results` as base until Part 1 merges, and says in its body that it must not merge before Part 1 is released and installed.
- **Session rules.**
  - Never run release scripts. Never use `--no-verify`. Reach `.env*` files only through `envtool`.
  - Never push, merge or open a PR (the controller does). Never force-push. No bare `git stash`.
  - Run affected tests only, never a whole suite. Check that each pytest path or glob is non-empty before running it.
  - Never run anything against `~/Scout`, and never launch the app. Use temp-dir fixture vaults only.
  - Heavy runs (`xcodebuild test`) take the build lock first: `until mkdir ~/.scout-worktrees/.build-lock 2>/dev/null; do sleep 15; done`, and `rmdir` it when done. Never remove a lock you didn't take.
- **Engine commands.** Run them from `plugin/engine` with `PYTHONPATH=<absolute plugin/engine>` and the venv at `plugin/engine/.venv`. If the venv is missing, create it with `uv venv` and `uv pip install -e '.[dev]'`. The gates are `ruff check`, `ruff format --check` and `mypy scout/lab`.
- **App tests.** From `apps/macos`, one suite at a time: `xcodebuild test -project Scout.xcodeproj -scheme Scout -destination 'platform=macOS' -only-testing:ScoutTests/<Suite> CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=""`. Add no new Swift files; extend the existing Lab files.
- **Public repo.** Fixtures, tests and phase text are synthetic: people Alex, Priya and Sam; comment author `alex`; no vault content, no real thread or study names.
- **Contract fixtures are generated, never hand-edited.** From `plugin/engine`: `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/test_lab_contract.py`. Then, from the repo root, `cp` every regenerated `plugin/engine/tests/fixtures/contract/lab-*.json` over its copy in `apps/macos/ScoutTests/Fixtures/` (whichever exist there), in the same commit (root `CLAUDE.md`, Cross-cutting changes).
- **JSON contract is additive.** `SCHEMA_VERSION` stays 1. No existing key changes meaning or type.
- **Read path stays write-free and git-free** (spec, Constraints). `lab list` makes one scan of the research folders per call.
- **Exact values from the spec:**
  - study types: `lab-experiment` (a result), `lab-prereg` (running only); other types in research folders are ignored;
  - date precedence: `completed`, else `date`, else `as_of`;
  - headline at most 200 characters; verdict words `PASS`, `FAIL`, `KILL`, `MIXED`, `INCONCLUSIVE`;
  - feed capped at 50 items; the app shows the newest 8, then "N older";
  - "where it stands": at most 5 non-empty lines and 800 characters;
  - prereg staleness warning after 14 days.
- **Changelog fragments** (`- ` bullets, no headings): Part 1 `plugin/changelog.d/lab-latest-results.added.md` and `apps/macos/changelog.d/lab-latest-results.added.md`; Part 2 `plugin/changelog.d/lab-standing-set.added.md`.

## Rulings made while planning (flag for review)

| Ruling | Decision | Cost if wrong |
|---|---|---|
| **R1** | **Item IDs and titles per kind.** `study`: frontmatter `id`, title the H1. `experiment`: the EID, title the line's title. `question`: the QID, title the question text. `run`: the entry's stamp as ISO (`2026-11-21T01:11`), title the `**Did:**` bullet's first sentence (the tag when there is none). Feed keys are `<kind>:<id>`. | Two timeline entries with one stamp share a key; same-day counting treats them as one. |
| **R2** | **Dates are normalized** to `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM` (seconds and offset dropped; the vault's local clock). A string is read by the first valid `YYYY-MM-DD[ T]HH:MM` it contains, so `started 2026-11-21 10:55` and `raised 2026-11-20` work. Anything else is undated. | An offset-bearing timestamp from another zone sorts by its local wall time. |
| **R3** | **Ties keep source order.** Sort is newest first and stable, over items gathered in the order study, experiment, question, run; undated last. A datetime sorts above a bare date of the same day. | Same-day order may look arbitrary to the owner. |
| **R4** | **A prereg is not "running" once a `lab-experiment` note with its ID in the same thread is `done` or `running`** (the spec says `done`; adding `running` avoids two lines for one study). | — |
| **R5** | **`in_progress` items carry only the five spec keys.** The detached-run detail stays in `lab list`'s `running_detail`; the app doesn't join them in this change. | The page's running line shows no elapsed time for a detached run. |
| **R6** | **A "where it stands" without `standing_as_of`** reads `as_of: null`, and `results_since` counts every dated item. | A hand-written section with no stamp looks maximally stale until rewritten. |
| **R7** | **Standing lint warnings are for `active` threads only.** Closed, paused, proposed and rejected threads aren't nagged. | A paused thread's stale summary goes unflagged. |
| **R8** | **The research run's `lab lint` step ships in Part 1** in `knowledge-integration.md` (Step 3d), not in a separate preflight file: it reaches the session that can fix the gaps, works with any engine copy, and keeps the instruction change to the one file the spec names. The `standing set` step ships in Part 2. | The warnings reach the run at the end of its work, not the start. |
| **R9** | **`standing_covers` is written by a new `writer.set_frontmatter_list`**, as a one-line JSON flow list (valid YAML), because `set_frontmatter` takes scalars only. | — |
| **R10** | **The list row's text is `Latest: <id> — <headline> · <relative day>`**, with the headline as the engine gives it. The app doesn't reword verdict lines (anti-goal: no headline logic in Swift). | The row reads "Pre-registered verdict: KILL (…)" rather than the spec sketch's shorter form. |
| **R11** | **A feed item's `ref` opens in the Knowledge Base by its note name** (the file name without `.md`), as evidence links do. | Two notes with one name across folders open the first match. |

## Review Focus

1. **Hand-edited study notes.** A research note with no frontmatter, invalid YAML, a list for `thread:`, `completed: TBD`, an integer date, or a symlinked file never breaks `lab list` or `lab show`: it is skipped or treated as undated. Tested in Task 2.
2. **Private study notes never leak.** For a reader who isn't full, a study note not labeled `normal` contributes nothing to `feed`, `in_progress` or `latest`, not even its title or ID, and is counted in `private_results`. Tested in Task 4.
3. **Same-day counting.** A summary stamped Dec 7 10:00 that covers a Dec 7 study counts 0 since; a second Dec 7 study added later counts 1; an undated item never counts. Tested in Task 3.
4. **A vault with no `knowledge-base/projects/` folder** (or no research folders) builds the feed from the Lab's own sources, with no error and no empty-folder noise in lint. Tested in Tasks 2 and 3.
5. **Mixed versions.** A front page with no `## Where it stands` parses with no problem (old pages); one with the heading after `## Current understanding` is a heading problem that the write guard refuses. An app decoding a document from an engine without the new keys gets empty defaults. Tested in Tasks 1 and 6.

---

## Part 1 — reads (one release)

### Task 1: The parser accepts an optional `## Where it stands`

**Files:**
- Modify: `plugin/engine/scout/lab/model.py` (`FRONT_HEADINGS`, `Thread`)
- Modify: `plugin/engine/scout/lab/parser.py` (`_check_headings`, `parse_front_page`)
- Test: `plugin/engine/tests/unit/test_lab_parser.py`, `plugin/engine/tests/unit/test_lab_parser_problems.py`

**Interfaces:**
- Produces: `model.FRONT_HEADINGS` with `"Where it stands"` between `"Question"` and `"Current understanding"`; `model.OPTIONAL_FRONT_HEADINGS = ("Where it stands",)`; `Thread.standing: str | None = None` (the section's prose, `None` when the heading is absent, `""` when present and empty).
- Produces: `parser._check_headings(sections, expected, problems, optional: tuple[str, ...] = ()) -> None`.

- [ ] **Step 1: Write the failing tests**

```python
def test_where_it_stands_is_optional(): ...
    # the summary-drift fixture front page as is
    assert thread.standing is None and thread.problems == []

def test_where_it_stands_is_read():
    # same page with "## Where it stands\nLine one.\nLine two.\n" inserted before "## Current understanding"
    assert thread.standing == "Line one.\nLine two." and thread.problems == []

def test_where_it_stands_out_of_order_is_a_heading_problem():
    # heading placed after "## Current understanding"
    assert any("out of order" in p.message for p in thread.problems)
    with pytest.raises(LabError): ops.guard_headings("t", text)
```

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/python -m pytest tests/unit/test_lab_parser.py tests/unit/test_lab_parser_problems.py -k where_it_stands -v`
Expected: FAIL (`Thread` has no `standing`; the heading is "unrecognised").

- [ ] **Step 3: Implement.** A missing optional heading adds no problem; the order check still covers it when present. `parse_front_page` passes `OPTIONAL_FRONT_HEADINGS` and sets `standing`. `writer.new_front_page` is unchanged (new pages don't get the heading).

- [ ] **Step 4: Run the parser, writer and lint tests**

Run: `.venv/bin/python -m pytest tests/unit/test_lab_parser.py tests/unit/test_lab_parser_problems.py tests/unit/test_lab_writer.py tests/unit/test_lab_lint.py -v`
Expected: PASS.

- [ ] **Step 5: Commit** — `feat(lab): front pages may carry an optional '## Where it stands'`

### Task 2: Scan study notes (`scout.lab.studies`)

**Files:**
- Create: `plugin/engine/scout/lab/studies.py`
- Test: `plugin/engine/tests/unit/test_lab_studies.py`

**Interfaces:**
- Produces:

```python
STUDY_TYPE = "lab-experiment"; PREREG_TYPE = "lab-prereg"
VERDICTS = ("PASS", "FAIL", "KILL", "MIXED", "INCONCLUSIVE"); HEADLINE_MAX = 200

@dataclass(frozen=True)
class StudyNote:
    rel: str               # vault-relative posix path
    type: str              # STUDY_TYPE or PREREG_TYPE
    thread: str            # frontmatter `thread` as a string; "" when missing or not a string
    sid: str               # frontmatter `id` as a string; "" when missing
    status: str
    title: str             # H1, else frontmatter `title`, else the file stem
    date: str | None       # iso_moment of completed, else date, else as_of (spec §1)
    since: str | None      # prereg: iso_moment(registered); study: iso_moment(planned)
    headline: str
    verdict: str | None

def scan(vault: Path) -> list[StudyNote]
def iso_moment(value: object) -> str | None
def plain(markdown: str) -> str
def first_sentence(text: str, limit: int = HEADLINE_MAX) -> str
```

- `scan` globs `knowledge-base/projects/*/research/*.md` (one level, sorted), skips symlinks and unreadable files, keeps only the two types, and never raises. Lab experiment notes under `knowledge-base/lab/` also say `type: lab-experiment`; they are outside the glob and are not studies.
- `iso_moment`: `date` → `YYYY-MM-DD`; `datetime` → `YYYY-MM-DDTHH:MM`; a string → the first valid `YYYY-MM-DD` (optionally followed by `[ T]HH:MM`) it contains, normalized the same way, checked with `date.fromisoformat`; anything else → `None` (ruling R2).
- `plain`: `**x**`, `*x*`, `_x_`, `` `x` `` → `x`; `[text](url)` → `text`; `[[target|label]]` → `label`; `[[target]]` → `target`.
- `first_sentence`: cut after the first `.`, `!` or `?` that is followed by whitespace or the end; if the result is longer than `limit`, cut to `limit - 1` characters plus `…`.
- Headline: frontmatter `headline` (a string) through `first_sentence`; else the first non-empty, non-heading body line after the H1, through `plain` then `first_sentence`. Verdict: frontmatter `verdict`, else the headline when it starts with `Pre-registered verdict:`; the first whole word, case-insensitive, from `VERDICTS`, returned uppercase.

- [ ] **Step 1: Write the failing tests** (notes written into `tmp_path/knowledge-base/projects/p/research/`)

```python
@pytest.mark.parametrize("value, expected", [
    (date(2026, 12, 7), "2026-12-07"),
    (datetime(2026, 12, 7, 10, 46, 33), "2026-12-07T10:46"),
    ("2026-12-07T10:46:00+01:00", "2026-12-07T10:46"),
    ("started 2026-11-21 10:55", "2026-11-21T10:55"),
    ("TBD", None), (20261207, None), ("2026-13-45", None), (None, None),
])
def test_iso_moment(value, expected): assert iso_moment(value) == expected

def test_verdict_line_headline():
    # body: "# Does a TTL help?\n\n**Pre-registered verdict: `KILL` (no gain at matched cost).** More."
    assert note.headline == "Pre-registered verdict: KILL (no gain at matched cost)."
    assert note.verdict == "KILL" and note.title == "Does a TTL help?"

def test_plain_links(): assert plain("[the paper](https://x) and [[a|Note A]] and [[b]]") == "the paper and Note A and b"
def test_long_headline_is_cut(): assert len(first_sentence("x" * 300)) == 200 and first_sentence("x" * 300).endswith("…")
def test_frontmatter_headline_and_verdict_win(): ...   # headline: "Short." verdict: mixed → "Short.", "MIXED"
def test_date_precedence(): ...                        # completed > date > as_of; none → None
def test_other_types_are_ignored(): ...                # type: lab-experiment-detail, topic notes, no frontmatter
def test_broken_notes_never_raise(): ...               # invalid YAML, `thread: [a, b]` → thread "", `completed: TBD` → date None, a symlinked .md → skipped
def test_no_projects_folder(): assert scan(tmp_path) == []
```

- [ ] **Step 2: Run to see them fail** — `.venv/bin/python -m pytest tests/unit/test_lab_studies.py -v` → FAIL (module missing).
- [ ] **Step 3: Implement `scout/lab/studies.py`** with the interfaces above (frontmatter via `scout.kb.frontmatter.frontmatter_block` and `yaml.safe_load`, as `parser._split_frontmatter` does).
- [ ] **Step 4: Run** the same command, then `ruff check scout/lab && ruff format --check scout/lab && mypy scout/lab` → PASS / clean.
- [ ] **Step 5: Commit** — `feat(lab): read study notes from project research folders`

### Task 3: Build a thread's feed (`scout.lab.feed`)

**Files:**
- Create: `plugin/engine/scout/lab/feed.py`
- Test: `plugin/engine/tests/unit/test_lab_feed.py`

**Interfaces:**
- Consumes: `studies.StudyNote`, `studies.iso_moment`, `studies.plain`, `studies.first_sentence` (Task 2); `Thread.standing` (Task 1); `parser.parse_experiment`, `paths.experiment_note`.
- Produces:

```python
FEED_LIMIT = 50

@dataclass(frozen=True)
class FeedItem:
    kind: str; id: str; title: str; headline: str; verdict: str | None; date: str | None; ref: str | None
    @property
    def key(self) -> str: ...            # f"{kind}:{id}"
    def as_json(self) -> dict[str, Any]: ...   # the seven keys, spec §2

@dataclass(frozen=True)
class RunningItem:
    kind: str; id: str; title: str; since: str | None; ref: str | None
    def as_json(self) -> dict[str, Any]: ...   # the five keys

@dataclass
class ThreadFeed:
    items: list[FeedItem]        # every item, sorted (ruling R3); callers cap at FEED_LIMIT
    in_progress: list[RunningItem]
    private: int                 # items and running lines left out as not visible

def build(vault: Path, thread: Thread, timeline: list[TimelineEntry], notes: list[StudyNote],
          visible: Callable[[str], bool]) -> ThreadFeed
def standing(thread: Thread, items: list[FeedItem]) -> dict[str, Any] | None
    # None when thread.standing is None; else {"text", "as_of", "results_since"}
def results_since(items: list[FeedItem], as_of: str | None, covers: Collection[str]) -> int
```

- Sources and exclusions exactly as spec §2's table and the paragraph after it. `experiment` date: note frontmatter `finished`, else the line's `when`; headline: the line's note, else the note's `## Result` first sentence. Running study: `kind="study"`, `since` = its `planned`. Registered prereg: `kind="prereg"`, `since` = its `registered` (ruling R4). Running Lab experiment: `kind="experiment"`, `since` = note frontmatter `started`, else the line's `when`. `in_progress` sorted by `since`, newest first, undated last.
- `visible(rel)` is asked for every study note and every Lab experiment note that exists; a `False` drops the item or running line and adds 1 to `private`. Questions and timeline entries are always visible.
- `standing`: `as_of` = `iso_moment(frontmatter["standing_as_of"])`; `covers` = frontmatter `standing_covers` when it is a list of strings, else empty; ruling R6 when `as_of` is None. `results_since` counts dated items whose day is after `as_of`'s day, plus same-day items whose key isn't in `covers`.

- [ ] **Step 1: Write the failing tests.** Copy `tests/fixtures/lab/summary-drift` into a tmp vault (as `test_lab_contract._vault` does) and hand-build `StudyNote`s.

```python
def test_feed_order_and_kinds(vault):
    f = feed.build(vault, thread, timeline, [T1_done_2026_11_21], visible=lambda _r: True)
    assert [i.key for i in f.items] == [
        "run:2026-11-21T01:11", "study:T1", "experiment:E1", "question:Q1"]
    e1 = f.items[2]
    assert (e1.date, e1.headline, e1.ref) == ("2026-11-20", "length rule missed 7 rewrites",
        "knowledge-base/lab/summary-drift/experiments/summary-drift-E1-baseline.md")
    # Q2 (dropped) and the owner "Approved the thread." entry are absent

def test_owner_entry_with_found_is_a_result(): ...       # an owner entry with a **Found:** bullet appears as kind "run"
def test_experiment_tagged_timeline_entry_is_skipped(): ...
def test_notes_for_other_threads_are_ignored(): ...       # thread: "other-thread"
def test_running_now():
    # T2 running (planned 2026-11-21), T3 prereg registered, T5 prereg whose id has a done study → not listed
    assert [(r.kind, r.id, r.since) for r in f.in_progress] == [("study", "T2", "2026-11-21"), ("prereg", "T3", "2026-11-21")]
def test_planned_and_abandoned_studies_are_neither(): ...
def test_invisible_notes_are_counted_not_shown():
    f = feed.build(..., visible=lambda rel: rel != T4.rel)
    assert "study:T4" not in {i.key for i in f.items} and f.private == 1
def test_results_since_same_day():
    items = [study T1 date "2026-12-07", study T2 date "2026-12-07", run "2026-12-06T09:00", undated study T9]
    assert feed.results_since(items, "2026-12-07T10:00", {"study:T1"}) == 1
    assert feed.results_since(items, "2026-12-05T10:00", set()) == 3
    assert feed.results_since(items, None, set()) == 3
def test_no_studies_at_all(): ...                          # notes=[] → the Lab's own items only
```

- [ ] **Step 2: Run to see them fail** — `.venv/bin/python -m pytest tests/unit/test_lab_feed.py -v` → FAIL.
- [ ] **Step 3: Implement `scout/lab/feed.py`.**
- [ ] **Step 4: Run** the tests and the gates → PASS / clean.
- [ ] **Step 5: Commit** — `feat(lab): build each thread's feed of results and running studies`

### Task 4: `lab show` and `lab list` carry the feed (contract change)

**Files:**
- Modify: `plugin/engine/scout/lab/summary.py` (`_summary`, `_broken_summary`, `lab_list`, `lab_thread`, module docstring)
- Create: `plugin/engine/tests/fixtures/lab-projects/drift-studies/research/` — four study notes and one other note (below)
- Modify: `plugin/engine/tests/fixtures/lab/summary-drift/summary-drift.md` (adds `## Where it stands`, `standing_as_of`, `standing_covers`)
- Modify: `plugin/engine/tests/unit/test_lab_contract.py` (`_vault` copies the projects fixture; `SEEN` adds the visible study notes)
- Regenerate: `plugin/engine/tests/fixtures/contract/lab-*.json`, copied over `apps/macos/ScoutTests/Fixtures/lab-*.json`
- Test: `plugin/engine/tests/unit/test_lab_summary.py`, `plugin/engine/tests/unit/test_lab_privacy.py`
- Create: `plugin/changelog.d/lab-latest-results.added.md`

**Interfaces:**
- Consumes: `studies.scan` (Task 2); `feed.build`, `feed.standing`, `feed.FEED_LIMIT` (Task 3).
- Produces (spec §4):
  - `lab show`: `standing` (object or null), `feed` (≤ 50 items), `in_progress`, `private_results`.
  - `lab list`, per thread: `latest` (`{kind, id, headline, verdict, date}` of the first feed item, or null), `in_progress` (an int), `standing_as_of` (string or null), `results_since_standing` (int or null when there is no section). `_broken_summary` sets `null`, `0`, `null`, `null`.
  - `summary._visible(labels: Mapping[str, str] | None, full: bool) -> Callable[[str], bool]` — `True` for a full reader, else `labels.get(rel) == "normal"`.
- `lab_list` calls `studies.scan` once per call and passes the list to every thread.

Fixture notes (synthetic; all `thread: summary-drift`):
- `drift-T1-length-rule.md`: `lab-experiment`, `id: T1`, `status: done`, `completed: 2026-11-21`, body verdict line with `KILL`.
- `drift-T2-cited-hash.md`: `lab-experiment`, `T2`, `status: running`, `planned: 2026-11-21`, frontmatter `headline:`.
- `drift-T3-prereg.md`: `lab-prereg`, `T3`, `status: registered`, `registered: 2026-11-21`.
- `drift-T4-private.md`: `lab-experiment`, `T4`, `status: done`, `completed: 2026-11-22`, `visibility: private`.
- `drift-reading-notes.md`: a topic note (`type: topic`), ignored.

The fixture front page's `## Where it stands` holds two plain lines; `standing_as_of: 2026-11-21T09:00`, `standing_covers: []`.

- [ ] **Step 1: Write the failing tests**

```python
def test_show_carries_feed_and_standing(vault):
    doc = summary.lab_thread(vault, "summary-drift", now=NOW)
    assert doc["standing"]["as_of"] == "2026-11-21T09:00" and doc["standing"]["results_since"] == 3
    assert doc["feed"][0]["id"] == "T4"   # a full reader sees T4 (2026-11-22)
    assert {r["id"] for r in doc["in_progress"]} == {"T2", "T3"} and doc["private_results"] == 0

def test_partial_reader_never_sees_a_private_study(vault):
    labels = {rel: "normal" for rel in SEEN}
    doc = summary.lab_thread(vault, "summary-drift", labels=labels, full=False, now=NOW)
    text = json.dumps(doc) + json.dumps(summary.lab_list(vault, labels, full=False, now=NOW))
    assert "T4" not in text and "drift-T4" not in text and doc["private_results"] == 1
    assert doc["standing"]["results_since"] == 2   # counted over what this reader can see

def test_list_row_latest(vault):
    [row] = summary.lab_list(vault, None, full=True, now=NOW)["threads"]
    assert row["latest"]["id"] == "T4" and row["in_progress"] == 2
    assert row["standing_as_of"] == "2026-11-21T09:00" and row["results_since_standing"] == 3

def test_list_scans_research_folders_once(vault, monkeypatch): ...   # count studies.scan calls == 1 with two threads
def test_feed_is_capped_at_50(vault): ...                            # 60 done studies → len(doc["feed"]) == 50
def test_broken_row_has_the_new_keys(): ...                          # latest None, in_progress 0, standing_as_of None, results_since_standing None
```

(The 3: T4 is dated after the stamp's day; T1 and the 01:11 run share its day and `standing_covers` is empty; E1 and Q1 are older.)

- [ ] **Step 2: Run to see them fail** — `.venv/bin/python -m pytest tests/unit/test_lab_summary.py tests/unit/test_lab_privacy.py -v` → FAIL.
- [ ] **Step 3: Implement** the summary changes and the fixtures; extend the module docstring's visibility paragraph to cover study notes and `private_results`.
- [ ] **Step 4: Regenerate and copy the contract fixtures**

Run (from `plugin/engine`): `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/test_lab_contract.py`, then from the repo root `cp` each regenerated `lab-*.json` over its `apps/macos/ScoutTests/Fixtures/` copy. Then `cmp` each pair.
Expected: the contract test passes without `SCOUT_REGEN_CONTRACT`; every pair is identical.

- [ ] **Step 5: Run** `tests/unit/test_lab_summary.py tests/unit/test_lab_summary_edges.py tests/unit/test_lab_privacy.py tests/unit/test_lab_contract.py tests/unit/test_lab_cli.py` and the gates → PASS / clean.
- [ ] **Step 6: Changelog fragment** `plugin/changelog.d/lab-latest-results.added.md`: one bullet — `lab show --json` and `lab list --json` now carry each thread's latest results, running studies and "where it stands", built from the study notes in project research folders.
- [ ] **Step 7: Commit** (engine, fixtures and app fixture copies together) — `feat(lab): lab show and lab list carry each thread's latest results`

### Task 5: `lab lint` names the gaps, and research runs read it

**Files:**
- Modify: `plugin/engine/scout/lab/lint.py` (new `study_findings`)
- Modify: `plugin/engine/scout/lab/cli.py` (`cli_lint`, no-path branch)
- Modify: `plugin/phases/research/knowledge-integration.md` (Step 3d, one bullet)
- Test: `plugin/engine/tests/unit/test_lab_lint.py`, `plugin/engine/tests/unit/test_lab_cli.py`, `plugin/engine/tests/unit/test_phase_lab_research.py`

**Interfaces:**
- Consumes: `studies.scan`, `feed.build`, `feed.standing` (Tasks 2–3); `ops._threads`.
- Produces: `lint.STUDY_CHECK = "lab-studies"`, `lint.PREREG_STALE_DAYS = 14`, `lint.study_findings(vault: Path, now: datetime) -> list[Finding]` — every finding `blocking=False`. Read as a full reader.

Messages (pin these strings in tests):
- note path, line of `thread:` (or 1): `study note links to thread '<x>', which is not a Lab thread; set thread: to the Lab slug it belongs to` — or, with no `thread:`, `study note names no thread; set thread: to the Lab slug it belongs to`.
- note path: `done study has none of completed, date or as_of; it shows as undated`.
- front page path, active threads only (ruling R7): `'Where it stands' is older than <n> result(s); rewrite it with lab standing set` — or `thread has <n> result(s) but no 'Where it stands'`.
- second note's path: `<type> notes <rel-a> and <rel-b> share id <id> in thread <slug>`.
- prereg path: `registered <n> days ago, no result: finished, abandoned, or still going?` when `since` is more than 14 days before `now`.

`cli_lint` with no PATH appends `study_findings(vault, config.now(vault))` in the existing `<path>:<line>: <check>: <message>` format; with a PATH it doesn't. Warnings never change the exit code.

Phase bullet (Step 3d, after the `timeline add` bullet): `- \`scripts/scoutctl lab lint\`: fix the \`lab-studies\` warnings for the threads you worked, such as a study note whose \`thread:\` names no thread or a done study with no date.`

- [ ] **Step 1: Write the failing tests** — one per message above, plus: `cli lint` with a PATH prints no `lab-studies` line; `cli lint` with no PATH and only warnings exits 0; a vault without `knowledge-base/projects/` gives no `lab-studies` findings; `test_phase_lab_research.py` asserts the bullet's `scripts/scoutctl lab lint` text is in `knowledge-integration.md`.
- [ ] **Step 2: Run to see them fail** — `.venv/bin/python -m pytest tests/unit/test_lab_lint.py tests/unit/test_lab_cli.py tests/unit/test_phase_lab_research.py -v`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same tests plus `tests/unit/test_brain_size_budget.py tests/unit/test_phase_privacy_rule.py tests/unit/test_phase_explicit_path_commits.py` and the gates. If the RESEARCH size pin fails, trim the bullet first; re-pin only if still needed, with a dated comment (2026-12-07, Lab latest results).
- [ ] **Step 5: Commit** — `feat(lab): lab lint names unlinked, undated and stale studies`

### Task 6: The app decodes the new keys

**Files:**
- Modify: `apps/macos/Scout/Lab/Models/LabDocuments.swift`
- Test: `apps/macos/ScoutTests/Lab/LabContractTests.swift`

**Interfaces:**
- Produces:

```swift
struct LabFeedItem: Decodable, Equatable, Sendable { var kind, id, title, headline: String; var verdict, date, ref: String?
    var key: String { "\(kind):\(id)" } }
struct LabRunningItem: Decodable, Equatable, Sendable { var kind, id, title: String; var since, ref: String? }
struct LabStanding: Decodable, Equatable, Sendable { var text: String; var asOf: String?; var resultsSince: Int }   // as_of, results_since
struct LabLatest: Decodable, Equatable, Sendable { var kind, id, headline: String; var verdict, date: String? }
// LabThreadSummary gains: latest: LabLatest?, inProgress: Int (default 0), standingAsOf: String?, resultsSinceStanding: Int?
// LabThreadDocument gains: standing: LabStanding?, feed: [LabFeedItem] (default []), inProgress: [LabRunningItem] (default []), privateResults: Int (default 0)
```

`LabThreadSummary`'s existing `init(from:)` decodes the new keys with `decodeIfPresent`. `LabThreadDocument` gets an `init(from:)` in an extension that does the same for its four new keys and keeps every existing key required. All new structs are `nonisolated` like their neighbours.

- [ ] **Step 1: Write the failing tests:** `listFixtureDecodes` and `threadFixtureDecodes` pin the fixture's new values (`latest.id == "T4"`, `inProgress == 2`, `standing?.asOf == "2026-11-21T09:00"`, `feed.first?.id == "T4"`, `inProgress.map(\.id) == ["T2", "T3"]`); new `aDocumentFromAnOlderEngineDecodesWithDefaults` strips the new keys from both fixtures and decodes `feed == []`, `standing == nil`, `latest == nil`, `inProgress == 0`.
- [ ] **Step 2–4: Run** `-only-testing:ScoutTests/LabContractTests` (under the build lock): FAIL, implement, PASS.
- [ ] **Step 5: Commit** — `feat(app): decode the Lab's latest results and where-it-stands`

### Task 7: The thread page shows "Where it stands" and "Latest results"

**Files:**
- Modify: `apps/macos/Scout/Lab/Models/LabThreadModel.swift`, `apps/macos/Scout/Lab/Models/LabListModel.swift` (shared day helper), `apps/macos/Scout/Lab/Views/LabThreadView.swift`, `apps/macos/Scout/Lab/Views/LabThreadSections.swift`
- Test: `apps/macos/ScoutTests/Lab/LabThreadModelTests.swift`, `apps/macos/ScoutTests/Lab/LabListModelTests.swift`

**Interfaces:**
- Consumes: Task 6's types.
- Produces:
  - `LabListModel.relativeDay(_ iso: String?, now: Date, calendar: Calendar = .current) -> String?` — `nil` for nil or unreadable; else `today`, `yesterday`, `N days ago` (2–13), otherwise `MMM d` (en_US_POSIX). Reads the first 10 characters as a local calendar day.
  - `LabThreadModel.standingLine(_ s: LabStanding, now: Date) -> String` — `written 3 days ago · 2 results since`; `1 result since`; `no results since`; with no `asOf`, `undated · <n> results since`.
  - `LabThreadModel.latestShown = 8`; `LabThreadModel.feedSplit(_ doc: LabThreadDocument) -> (shown: [LabFeedItem], older: [LabFeedItem])`.
  - `LabThreadModel.feedLabel(_ item: LabFeedItem) -> String` — `T3 · <title>` (study, experiment), `Q5 answered · <title>` (question), `Run · <title>` (run).
  - `LabThreadModel.noteName(_ ref: String) -> String` — the file name without `.md` (ruling R11).
  - `LabThreadCopy.standing = "Where it stands"`, `LabThreadCopy.latest = "Latest results"`, `LabThreadCopy.running = "running"`, `LabThreadCopy.undated = "undated"`.
- View: in `page(_:)`, right after the problems block, `standing(doc)` when `doc.standing != nil`, then `latest(doc)` when `feed` or `inProgress` is non-empty. Running lines first with the running marker and `started <MMM d>`; then the shown items (date, label, verdict as a pill, headline); then `LabDisclosure(title: "\(older.count) \(LabThreadCopy.older)")` revealing the rest. An item with a `ref` is a button calling `appState.requestOpenKBNote(LabThreadModel.noteName(ref))`. The rest of the page keeps its order.

- [ ] **Step 1: Write the failing tests** for each function above with a fixed `now` and `Calendar(identifier: .gregorian)` in UTC, including `feedSplit` on 11 items → 8 shown, 3 older, and `standingLine` for 0, 1, 2 and no `asOf`.
- [ ] **Step 2–4: Run** `-only-testing:ScoutTests/LabThreadModelTests` and `-only-testing:ScoutTests/LabListModelTests`: FAIL, implement, PASS.
- [ ] **Step 5: Commit** — `feat(app): thread pages open with where it stands and the latest results`

### Task 8: The list row shows the newest result

**Files:**
- Modify: `apps/macos/Scout/Lab/Models/LabListModel.swift` (`LabRow`, `groups`, `row`), `apps/macos/Scout/Lab/Views/LabListView.swift` (`LabRowView`)
- Test: `apps/macos/ScoutTests/Lab/LabListModelTests.swift`, `apps/macos/ScoutTests/Lab/LabListViewTests.swift`
- Create: `apps/macos/changelog.d/lab-latest-results.added.md`

**Interfaces:**
- Consumes: `LabLatest` (Task 6), `relativeDay` (Task 7).
- Produces: `LabRow.latestLine: String?`; `LabListModel.latestText(_ latest: LabLatest?, now: Date) -> String?` → `Latest: T3b — <headline> · 2 days ago` (ruling R10), and without a date `Latest: T3b — <headline>`; `groups(_:seen:now: Date = Date())`.
- View: the row's third line shows `latestLine`, else today's `"\(progress) · \(lastRunText)"`. ⚗ and 💬 unchanged.

- [ ] **Step 1: Write the failing tests:** `latestText` with and without a date and with nil; a row built from the fixture has `latestLine` starting `Latest: T4 — `; a row with no `latest` has `latestLine == nil`.
- [ ] **Step 2–4: Run** `-only-testing:ScoutTests/LabListModelTests` and `-only-testing:ScoutTests/LabListViewTests`: FAIL, implement, PASS.
- [ ] **Step 5: Changelog fragment** `apps/macos/changelog.d/lab-latest-results.added.md`: one bullet — each Lab thread opens with where it stands and its latest results, and the list shows each thread's newest result.
- [ ] **Step 6: Commit** — `feat(app): the Lab list shows each thread's newest result`

### Task 9: First-visit walkthrough (spec §8)

**Files:**
- Modify: `apps/macos/Scout/Lab/Models/LabDocuments.swift` (decode `switches`), `apps/macos/Scout/Lab/Models/LabListModel.swift` (walkthrough model), `apps/macos/Scout/Lab/Views/LabListView.swift` (right pane, list header)
- Test: `apps/macos/ScoutTests/Lab/LabListModelTests.swift`, `apps/macos/ScoutTests/Lab/LabListViewTests.swift`, `apps/macos/ScoutTests/Lab/LabContractTests.swift`
- Modify: `apps/macos/changelog.d/lab-latest-results.added.md` (one more bullet)

**Interfaces:**
- Produces:

```swift
struct LabSwitches: Decodable, Equatable, Sendable { var experiments, detached, weights, gpu: Bool }
// LabListDocument gains `switches: LabSwitches?` (decodeIfPresent; nil from an engine that doesn't send it)

nonisolated enum LabWalkthroughPart { case thread, proposals, page, comments, experiments }  // which sketch a step draws
nonisolated struct LabWalkthroughStep: Equatable { let title: String; let body: String; let part: LabWalkthroughPart }
nonisolated enum LabWalkthrough {
    static let dismissedKey = "lab.walkthroughDismissed"
    static func steps(experimentsOn: Bool?) -> [LabWalkthroughStep]       // always 5, spec §8's order
    static func showsPanel(selection: String?, dismissed: Bool, threadCount: Int) -> Bool
        // selection == nil && (!dismissed || threadCount == 0)
    static func position(_ index: Int, of count: Int) -> String           // "2 of 5"
}
// LabListCopy gains: howItWorks = "How the Lab works", dontShowAgain = "Don't show again", back = "Back", next = "Next", done = "Done"
```

- Step copy is spec §8's five steps, as written there. Step 5 has three wordings: `experimentsOn == true` (Scout may run small scripts; ⚗ marks a thread with one planned or running), `false` (experiments are off; Scout only reads and writes until the owner turns them on in Scout's run-broker config), `nil` (the `false` wording, since an engine that doesn't report switches doesn't run experiments from the app's point of view).
- View: the right pane shows the panel when `showsPanel` is true, else today's "Choose a thread to read it." with a `howItWorks` link under it. The list header gains the same link. The link clears the selection, sets the step to 0 and shows the panel even when dismissed (a `@State` override that lasts until a thread is chosen or the panel is closed). "Done" (last step) and "Don't show again" set `@AppStorage(LabWalkthrough.dismissedKey)` to true. Each step draws a small static sketch of its `part` from DS pieces; page dots, Back (hidden on step 1) and Next/Done; step changes go through `withMotion` (Reduce Motion). VoiceOver: the panel's label is `"\(position) · \(title)"`.

- [ ] **Step 1: Write the failing tests:** `steps(experimentsOn:)` returns 5 steps with titles `What the Lab is`, `Scout proposes, you approve`, `Read a thread in a minute`, `Steer with comments`, `Experiments`, and step 5's body differs between `true` and `false` and equals `false`'s for `nil`; `showsPanel` truth table (selected thread → false; not dismissed → true; dismissed with 0 threads → true; dismissed with threads → false); `position(1, of: 5) == "2 of 5"`; the list fixture decodes `switches` to the values its JSON holds (read them from the fixture; don't assume), and a list document without `switches` decodes `nil`.
- [ ] **Step 2–4: Run** `-only-testing:ScoutTests/LabListModelTests`, `-only-testing:ScoutTests/LabListViewTests` and `-only-testing:ScoutTests/LabContractTests` (under the build lock): FAIL, implement, PASS.
- [ ] **Step 5: Changelog bullet** in `apps/macos/changelog.d/lab-latest-results.added.md`: the Lab tab explains itself on a first visit, in five short steps you can bring back with "How the Lab works".
- [ ] **Step 6: Commit** — `feat(app): a first-visit walkthrough explains the Lab`

---

## Part 2 — the writer (a later release)

Cut `feat/lab-standing-set` from Part 1's tip before Task 10.

### Task 10: `scoutctl lab standing set`

**Files:**
- Modify: `plugin/engine/scout/lab/writer.py` (`set_standing`, `set_frontmatter_list`)
- Modify: `plugin/engine/scout/lab/ops.py` (`standing_set`)
- Modify: `plugin/engine/scout/lab/cli.py` (`standing_app`, `cli_standing_set`)
- Test: `plugin/engine/tests/unit/test_lab_writer.py`, `plugin/engine/tests/unit/test_lab_ops.py`, `plugin/engine/tests/unit/test_lab_cli.py`

**Interfaces:**
- Consumes: `feed.build`, `studies.scan` (Part 1).
- Produces:
  - `writer.set_standing(text: str, prose: str) -> str` — replaces the section's body, or inserts `## Where it stands` + the prose + a blank line immediately before `## Current understanding`. Refuses with `LabError`: more than 5 non-empty lines → `where it stands has <n> lines; the limit is 5`; over 800 characters (stripped) → `where it stands is <n> characters; the limit is 800`. Uses `_prose` for the other checks. Decorated `@keeps_line_endings`.
  - `writer.set_frontmatter_list(text: str, key: str, values: list[str]) -> str` — writes `key: ["a", "b"]` (JSON flow list), replacing or appending like `set_frontmatter` (ruling R9).
  - `ops.standing_set(vault: Path, slug: str, prose: str, now: datetime | None = None) -> None` — through `_run_mutate` (heading guard, active thread, lab lock). Inside the lock it builds the feed (full reader; timeline read from disk; one `studies.scan`), writes the section, sets `standing_as_of` to the stamp as `YYYY-MM-DDTHH:MM`, and `standing_covers` to the keys of the items dated on the stamp's day.
  - CLI: `scoutctl lab standing set <slug> --file <path>`, help `Replace '## Where it stands' (at most 5 lines, 800 characters).`, prints like `understanding set`.

- [ ] **Step 1: Write the failing tests:** insert on a page without the section (lands between Question and Current understanding, page has no problems after); replace on a page with it; 6 lines and 801 characters refused, page unchanged; frontmatter after `standing_set` at `NOW = 2026-11-21 12:00` on the fixture vault has `standing_as_of: 2026-11-21T12:00` and `standing_covers` equal to the 2026-11-21 keys; a paused thread is refused; the CLI round-trip writes the section; `lab show` afterwards reports `results_since == 0`.
- [ ] **Step 2–4: Run** `.venv/bin/python -m pytest tests/unit/test_lab_writer.py tests/unit/test_lab_ops.py tests/unit/test_lab_cli.py -v`: FAIL, implement, PASS; gates clean.
- [ ] **Step 5: Commit** — `feat(lab): lab standing set writes a thread's where-it-stands`

### Task 11: Research runs keep "where it stands" current

**Files:**
- Modify: `plugin/phases/research/knowledge-integration.md` (Step 3d)
- Test: `plugin/engine/tests/unit/test_phase_lab_research.py`, `plugin/engine/tests/unit/test_brain_size_budget.py`
- Create: `plugin/changelog.d/lab-standing-set.added.md`

- [ ] **Step 1: Write the failing test:** `knowledge-integration.md` names `scripts/scoutctl lab standing set <slug> --file <tmp>`, and that bullet comes right after the `understanding set` bullet.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/unit/test_phase_lab_research.py -v` → FAIL.
- [ ] **Step 3: Add the bullet** after the `understanding set` bullet: `- \`scripts/scoutctl lab standing set <slug> --file <tmp>\`: when this run landed a result or changed the understanding, rewrite Where it stands: three to five plain lines on what the thread now believes, for a reader with a minute (at most 800 characters).`
- [ ] **Step 4: Run** the phase tests plus `test_brain_size_budget.py`, `test_phase_privacy_rule.py`, `test_phase_explicit_path_commits.py` → PASS (same re-pin rule as Task 5).
- [ ] **Step 5: Changelog fragment** `plugin/changelog.d/lab-standing-set.added.md`: one bullet — `scoutctl lab standing set` writes a thread's short "where it stands", and research runs rewrite it when they land a result.
- [ ] **Step 6: Commit** — `feat(research): runs rewrite a thread's where-it-stands when they land a result`

## Not in this plan

Spec §7's one-time vault fix (relinking study notes' `thread:`, re-dating back-filled timeline entries, the first "where it stands" per thread, and the vault-side researcher and coordinator instructions) is vault work, done after Part 2 ships.
