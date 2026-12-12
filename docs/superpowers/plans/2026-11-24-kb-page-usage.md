# KB Page Usage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `scoutctl kb usage` reports which sessions read which KB pages and why, and flags sessions that worked on a project without reading its important page.

**Architecture:** A new package `scout/kb/usage/` holds a transcript extractor, an append-only ledger in `.scout-cache/`, a project catalogue and the report. The sessions index build (`scout/sessions/index.py::build_index`) calls one hook after it has classified sessions; the hook runs the extractor over the new bytes of each session's transcript and subagent transcripts, from the extractor's own byte checkpoints, and appends rows to the ledger. The report reads only the ledger and the vault.

**Tech Stack:** Python 3.12, typer CLI (`scout/cli.py`), pytest, ruff, mypy. All commands run from `plugin/engine` with `.venv/bin/python`.

**Spec:** `docs/superpowers/specs/2026-11-24-kb-page-usage-design.md`

**Decision beyond the spec:** the spec left open how the index exposes reads (new `TranscriptInfo` fields or a side output). This plan takes the side output. The extractor keeps its own checkpoint file, `kb-usage.state.json`, and reads the same files during the same build. So the transcript cache version does **not** bump, a failure in usage extraction can never break the sessions index, and backfill reuses the extractor unchanged. The cost is that appended bytes are read twice per build. They are small, and an unchanged file costs one `stat`.

## Global Constraints

- Ledger: `<vault>/.scout-cache/kb-usage.jsonl`, append-only, file mode `0600`, one `O_APPEND` write per line via `scout.safe_write.open_append`. Checkpoints: `<vault>/.scout-cache/kb-usage.state.json`, written with `scout.sessions._atomic.atomic_write_text`.
- Retention: 365 days. Compaction drops older rows and duplicates.
- Dedupe keys: a read is `(session, tool_use_id)` and a work link is `(session, project, how)`. The first row wins.
- Reason: Bash `description`, else the last assistant text before the call, else (subagent) the parent `Agent` call's `description`. One line, at most 200 characters. Otherwise `null`.
- Reads that count: `Read` of a KB note; Bash `kb read|entity|related` whose command names a KB path. Not `Write`/`Edit`/`MultiEdit`, `kb search`, or `kb query`.
- A path counts only if it resolves inside `installed_vault(env)` or the same folder in a worktree of it (`scout.changes.vault.vault_roots`) and `scout.kb.raw_read.is_kb_note_path(rel)` holds. The recorded path is always vault-relative.
- Important page: a project front page `<projects_dir>/<x>/<x>.md` with `priority` `"🔴"` or `"🟡"`, or any page with `important: true`. `important: false` opts a front page out.
- Repo link: the folder name of the session's repo, lowercased with `-`, `_` and spaces treated alike, equals the project's slug, `name` or an alias; or the repo is listed in the project's `repo` field (a string or a list of folder names or `~`-relative paths). `repo: []` turns the name match off. The vault is never a linked repo.
- Session kinds: `run:<mode>` (mode as in `kb-reads.jsonl`'s `scout_mode`) or `owner:<repo folder name>`. Sessions are excluded when their origin cwd is under a temp dir or `~/.scout-worktrees`.
- Readers: `owner` and `autonomous` get the full report, minus pages they can't see (dropped from every count). `elsewhere`, `delegate:*` and `agent:*` get exit 2 and one line.
- `kb usage --json` carries `schema_version: 1` and vault-relative KB paths only. A written path outside the vault is shown as `<repo folder>/<repo-relative path>`.
- Usage-extraction failures never reach `Index.errors` (the app decodes `sessions-index.json`). They go to `BuildStats.kb_usage_errors` and one stderr line.
- Engine total coverage must stay ≥ 98%. Run affected tests only locally; CI runs the full suite.
- Changelog: one fragment, `plugin/changelog.d/kb-page-audit-trail-e5e378.added.md`. Never edit `CHANGELOG.md`.
- Fixtures are anonymized: projects are `atlas`, `beacon` and `cedar`; repos are `atlas-api` and `example-org/<repo>`.

## Review Focus

1. **A transcript rewritten or truncated in place** (a smaller size, or a changed head) is re-read from byte 0 and never double-counted. Test in Task 2, `test_rewritten_file_rereads_from_zero`, plus the dedupe test in Task 3.
2. **Two builds at once** (the app's heartbeat and a run) both append the same rows. The report counts each read once. Test in Task 3, `test_duplicate_rows_count_once`.
3. **The cwd changes mid-session** (each transcript row has its own `cwd`). A relative `Read` resolves against that row's cwd, not the session's first one. Test in Task 2, `test_relative_path_uses_row_cwd`.
4. **A project whose slug matches an unrelated repo**, and the vault repo itself. `repo: []` stops the name match, and a session in the vault never gets a repo link. Tests in Task 5, `test_repo_empty_list_disables_name_match` and `test_vault_is_never_a_linked_repo`.
5. **A huge or malformed line** (a multi-MB tool result, a half-written last line, bad JSON) never aborts the pass. Lines with no tool-use bytes are never decoded. A half-written tail is not consumed. Tests in Task 2, `test_partial_last_line_not_consumed` and `test_bad_json_line_skipped`.

---

### Task 1: Shared transcript path matcher

**Files:**
- Create: `plugin/engine/scout/kb/usage/__init__.py` (empty docstring module)
- Create: `plugin/engine/scout/kb/usage/match.py`
- Modify: `plugin/engine/scout/hooks/front_page_reads.py` (import `KB_CALL_RE` and `vault_rel` from the new module; delete its own `_KB_READ` and `_rel`)
- Test: `plugin/engine/tests/unit/test_kb_usage_match.py`

**Interfaces:**
- Produces:
  - `KB_CALL_RE: re.Pattern[str]`, `\bkb\s+(read|search|entity|query|related)\b`, the pattern `front_page_reads` already uses.
  - `KB_READ_RE: re.Pattern[str]`, `\bkb\s+(read|entity|related)\b`.
  - `vault_rel(raw: object, cwd: Path, roots: Sequence[Path]) -> str | None`: expands `~`, resolves a relative path against `cwd`, and returns the path relative to the first root that contains it (POSIX string), else `None`. With `roots=[vault]` it must equal today's `_rel` (`scout.kb.privacy.normalize_rel`).
  - `command_kb_paths(command: str, cwd: Path, roots: Sequence[Path]) -> list[str]`: for a command matching `KB_READ_RE`, the vault-relative KB note paths it names. Tokens come from `shlex.split`, falling back to `str.split` on `ValueError`. A token after `--repo` sets the base directory for later tokens. Keep a token only when `vault_rel` resolves it and `is_kb_note_path` holds. Order is preserved and duplicates removed.

- [ ] **Step 1: Write the failing tests**

```python
def test_vault_rel_matches_worktree_root(tmp_path):
    vault, tree = tmp_path / "v", tmp_path / "wt"
    (vault / "knowledge-base").mkdir(parents=True); (tree / "knowledge-base").mkdir(parents=True)
    assert vault_rel(str(tree / "knowledge-base/a.md"), tmp_path, [vault, tree]) == "knowledge-base/a.md"

def test_vault_rel_outside_roots_is_none(tmp_path):
    assert vault_rel("/elsewhere/knowledge-base/a.md", tmp_path, [tmp_path / "v"]) is None

def test_command_kb_paths_uses_repo_base(tmp_path):
    vault = tmp_path / "v"; (vault / "knowledge-base/projects/atlas").mkdir(parents=True)
    cmd = f"scoutctl kb read knowledge-base/projects/atlas/atlas.md --repo {vault}"
    assert command_kb_paths(cmd, tmp_path / "other", [vault]) == ["knowledge-base/projects/atlas/atlas.md"]

def test_command_kb_paths_ignores_search():
    assert command_kb_paths("scoutctl kb search atlas --repo ~/v", Path("/"), [Path("/v")]) == []

def test_command_kb_paths_survives_bad_quoting(tmp_path):
    assert command_kb_paths("scoutctl kb read 'knowledge-base/x.md", tmp_path, [tmp_path]) == ["knowledge-base/x.md"]
```

- [ ] **Step 2: Run them and check they fail**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_match.py -q`
Expected: FAIL with `ModuleNotFoundError: scout.kb.usage`.

- [ ] **Step 3: Implement `match.py` and switch `front_page_reads.py` to it**

`front_page_reads` calls `vault_rel(raw, cwd, [vault])` where it called `_rel(vault, raw, cwd)`. Its behaviour must not change.

- [ ] **Step 4: Run the new tests and the hook's existing tests**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_match.py tests/unit/test_hooks_front_page_reads.py -q`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add plugin/engine/scout/kb/usage plugin/engine/scout/hooks/front_page_reads.py plugin/engine/tests/unit/test_kb_usage_match.py
git commit -m "refactor(kb): share the transcript KB path matcher (kb usage, part 1)"
```

---

### Task 2: Extractor — reads and writes from one transcript, from a byte checkpoint

**Files:**
- Create: `plugin/engine/scout/kb/usage/extract.py`
- Test: `plugin/engine/tests/unit/test_kb_usage_extract.py`

**Interfaces:**
- Consumes: `vault_rel`, `command_kb_paths` (Task 1); `scout.kb.raw_read.is_kb_note_path`.
- Produces:
  - `@dataclass(frozen=True) class Read: session: str; tool_use_id: str; page: str; at: str; subagent: bool; reason: str | None`
  - `@dataclass(frozen=True) class Write: session: str; tool_use_id: str; path: str; at: str`. `path` is vault-relative when inside the roots. Otherwise it is absolute; Task 5 makes it repo-relative.
  - `@dataclass(frozen=True) class FileMark: dev: int; ino: int; size: int; mtime_ns: int; offset: int; head_sha1: str; last_text: str | None`
  - `@dataclass(frozen=True) class Extract: reads: list[Read]; writes: list[Write]; mark: FileMark | None` (`None` when the file was unreadable)
  - `extract_file(path: Path, *, session: str, subagent: bool, origin_cwd: Path, roots: Sequence[Path], mark: FileMark | None, fallback_reason: str | None = None) -> Extract`
  - `REASON_MAX = 200`; `reason_line(text: str | None) -> str | None` (first non-blank line, whitespace collapsed, cut at 200 characters)

Rules:
- **Where reading starts.** Resume from `mark.offset` only when `(dev, ino)` match, `size` has grown, and the SHA-1 of the first `min(4096, offset)` bytes equals `mark.head_sha1`. When `(dev, ino, size, mtime_ns)` are unchanged, return no rows and the same mark. In every other case, start from 0. The same identity checks are used in `scout/sessions/transcript.py::_route`/`_tail`, so mirror them.
- **Which lines get decoded.** Only complete lines (up to the last `\n`). A line is decoded only if it contains `"tool_use"` or `"text"`.
- **Which rows count.** Only rows with `type == "assistant"`. A `text` block sets `last_text`. A `tool_use` block becomes a read when it is a `Read` of a KB note, or a `Bash` running `KB_READ_RE`, with one row per page from `command_kb_paths`. It becomes a write when it is `Write`/`Edit`/`MultiEdit`.
- **Which cwd.** Each row's own `cwd` field when present, else `origin_cwd`.
- **The reason.** For Bash, `description`, else `last_text`. For Read, `last_text`. If that is still `None`, use `fallback_reason`. Then `reason_line`.

- [ ] **Step 1: Write the failing tests** (build transcripts with a small helper that writes JSONL rows shaped like `tests/unit/sessions_transcript_cases.py`)

```python
def test_read_of_kb_note_recorded_with_preceding_text(tmp_path): ...
    # assistant text "Checking the atlas page first." then Read <vault>/knowledge-base/projects/atlas/atlas.md
    assert ex.reads == [Read("s1", "tu1", "knowledge-base/projects/atlas/atlas.md", TS, False, "Checking the atlas page first.")]

def test_bash_description_wins_over_text(tmp_path): ...
    assert ex.reads[0].reason == "Read the atlas front page"

def test_read_outside_vault_ignored(tmp_path): ...          # an eval-vault copy of knowledge-base/
    assert ex.reads == []

def test_kb_search_is_not_a_read(tmp_path): ...
    assert ex.reads == []

def test_edit_is_a_write_not_a_read(tmp_path): ...
    assert ex.reads == [] and [w.path for w in ex.writes] == ["knowledge-base/projects/atlas/notes.md"]

def test_relative_path_uses_row_cwd(tmp_path): ...          # row cwd = vault/knowledge-base, Read "projects/atlas/atlas.md"
    assert ex.reads[0].page == "knowledge-base/projects/atlas/atlas.md"

def test_resume_reads_only_appended_rows(tmp_path): ...
    assert len(first.reads) == 1 and len(second.reads) == 1 and second.mark.offset > first.mark.offset

def test_unchanged_file_returns_nothing(tmp_path): ...
    assert again.reads == [] and again.mark == first.mark

def test_rewritten_file_rereads_from_zero(tmp_path): ...    # same size, different head
    assert len(again.reads) == 1

def test_partial_last_line_not_consumed(tmp_path): ...
    assert ex.mark.offset == len(complete_bytes)

def test_bad_json_line_skipped(tmp_path): ...
    assert len(ex.reads) == 1

def test_reason_line_trims_to_200():
    assert len(reason_line("x" * 500)) == 200 and reason_line("a\n\n b ") == "a"

def test_fallback_reason_for_subagent(tmp_path): ...
    assert ex.reads[0].reason == "Survey the atlas notes" and ex.reads[0].subagent
```

- [ ] **Step 2: Run them and check they fail**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_extract.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `extract.py`**

- [ ] **Step 4: Run the tests and check they pass**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_extract.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add plugin/engine/scout/kb/usage/extract.py plugin/engine/tests/unit/test_kb_usage_extract.py
git commit -m "feat(kb): extract KB reads and writes from a transcript (kb usage, part 2)"
```

---

### Task 3: Ledger and checkpoint store

**Files:**
- Create: `plugin/engine/scout/kb/usage/ledger.py`
- Test: `plugin/engine/tests/unit/test_kb_usage_ledger.py`

**Interfaces:**
- Consumes: `Read`, `FileMark` (Task 2).
- Produces:
  - `LEDGER_NAME = "kb-usage.jsonl"`, `STATE_NAME = "kb-usage.state.json"`, `RETENTION = timedelta(days=365)`, `ROW_SCHEMA = 1`
  - `@dataclass(frozen=True) class Work: session: str; project: str; how: Literal["wrote", "repo"]; detail: list[str]; at: str`. `detail` holds the written paths or `[repo folder]`.
  - `@dataclass(frozen=True) class SessionRow: session: str; kind: str`. `kind` is `"run:<mode>"` or `"owner:<repo>"`, written once per session the first time it yields a row.
  - `append_rows(cache_dir: Path, reads: Iterable[Read], works: Iterable[Work], sessions: Iterable[SessionRow]) -> None`. Each row is a JSON object with `"row": "read" | "work" | "session"` and `"v": 1` plus the dataclass fields. Files are created at mode 0600.
  - `@dataclass class Ledger: reads: list[Read]; works: list[Work]; kinds: dict[str, str]; skipped: int`
  - `read_ledger(cache_dir: Path, *, since: datetime | None = None) -> Ledger`: dedupes by the Global Constraints keys, first row wins, keeping only rows with `at >= since`. Unparseable lines are counted in `skipped` and never raise.
  - `compact(cache_dir: Path, *, now: datetime) -> int`: rewrites the ledger atomically without rows older than `RETENTION` or duplicates, keeping every session row that a kept row refers to. Returns the number of rows dropped.
  - `load_marks(cache_dir: Path) -> dict[str, FileMark]` and `save_marks(cache_dir: Path, marks: Mapping[str, FileMark]) -> bool`. Keyed by absolute transcript path. A missing or corrupt file gives `{}`.

- [ ] **Step 1: Write the failing tests**

```python
def test_round_trip(tmp_path): append_rows(...); assert read_ledger(tmp_path).reads == [r1]
def test_duplicate_rows_count_once(tmp_path): append_rows(tmp_path, [r1], [], []); append_rows(tmp_path, [r1], [], []); assert len(read_ledger(tmp_path).reads) == 1
def test_since_filters(tmp_path): ...; assert [r.tool_use_id for r in read_ledger(tmp_path, since=T).reads] == ["new"]
def test_bad_line_counted_not_raised(tmp_path): ...; assert read_ledger(tmp_path).skipped == 1
def test_compact_drops_older_than_a_year(tmp_path): ...; assert compact(tmp_path, now=NOW) == 1
def test_ledger_mode_is_0600(tmp_path): ...; assert stat.S_IMODE((tmp_path / LEDGER_NAME).stat().st_mode) == 0o600
def test_marks_round_trip_and_corrupt_is_empty(tmp_path): ...
```

- [ ] **Step 2: Run them and check they fail**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_ledger.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `ledger.py`** (append with `safe_write.open_append`, one encoded line per `write()`, as `scout/kb/read_log.py` does)

- [ ] **Step 4: Run the tests and check they pass**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_ledger.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add plugin/engine/scout/kb/usage/ledger.py plugin/engine/tests/unit/test_kb_usage_ledger.py
git commit -m "feat(kb): append-only KB usage ledger (kb usage, part 3)"
```

---

### Task 4: Project catalogue, `important` and a list-valued `repo`

**Files:**
- Create: `plugin/engine/scout/kb/usage/catalogue.py`
- Modify: `plugin/engine/scout/kb/schema.yaml`. Add `important` to every entity type's `optional`. Document the `project.repo` field as string-or-list (in a comment, if the schema has no type syntax).
- Modify: `plugin/engine/scout/kb/lint.py`, only if a lint check warns on `important`, on `important` on a non-entity note, or on a list `repo`. Make it not warn.
- Test: `plugin/engine/tests/unit/test_kb_usage_catalogue.py`, plus a case in `tests/unit/test_kb_lint_front_pages.py` that front matter with `important: true` and `repo: [a, b]` lints clean.

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Project: slug: str; front: str; name: str | None; aliases: tuple[str, ...]; repos: tuple[str, ...] | None; important: bool`. `repos` is `None` when the field is absent, `()` for `repo: []`, and the normalized entries otherwise.
  - `@dataclass(frozen=True) class Catalogue: projects: dict[str, Project]; important: frozenset[str]; visible: frozenset[str]`. `important` holds the vault-relative paths of every important page; `visible` holds every path the reader may see.
  - `catalogue(vault: Path, reader: str) -> Catalogue`. It uses `scout.kb.read.visible_files(vault, reader, ["knowledge-base/**/*.md"])` for `visible`, `scout.kb.structure.load_structure_config(vault).projects_dir` for front pages, and the front-matter parser `scoutctl kb` already uses (`scout.kb.frontmatter.frontmatter_block` with `scout.kb.privacy.load_frontmatter_yaml`). Pages the reader can't see are absent from everything.
  - `norm_name(s: str) -> str`: lowercases and maps `-`, `_` and whitespace runs to one `-`.

- [ ] **Step 1: Write the failing tests**

```python
def test_red_and_yellow_front_pages_are_important(vault): assert cat.important == {"knowledge-base/projects/atlas/atlas.md", "knowledge-base/projects/beacon/beacon.md"}
def test_green_front_page_is_not_important(vault): assert "knowledge-base/projects/cedar/cedar.md" not in cat.important
def test_important_true_on_any_note(vault): assert "knowledge-base/projects/cedar/knowledge/runbook.md" in cat.important
def test_important_false_opts_a_front_page_out(vault): ...
def test_repo_string_list_and_empty(vault): assert cat.projects["atlas"].repos == ("atlas-api",) and cat.projects["beacon"].repos == ()
def test_hidden_page_absent_for_autonomous(vault): assert "knowledge-base/projects/beacon/beacon.md" not in catalogue(vault, "autonomous").important
def test_norm_name(): assert norm_name("Atlas_API  v2") == "atlas-api-v2"
```

(`beacon` is marked private, under the policy, in the fixture vault.)

- [ ] **Step 2: Run them and check they fail**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_catalogue.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `catalogue.py` and the schema change**

- [ ] **Step 4: Run the new tests, lint tests and schema tests**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_catalogue.py tests/unit/test_kb_lint_front_pages.py -q && .venv/bin/python -m pytest tests/unit -q -k "schema or ontology"`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add plugin/engine/scout/kb plugin/engine/tests/unit/test_kb_usage_catalogue.py plugin/engine/tests/unit/test_kb_lint_front_pages.py
git commit -m "feat(kb): project catalogue with important pages and repo links (kb usage, part 4)"
```

---

### Task 5: Session kinds and work links

**Files:**
- Create: `plugin/engine/scout/kb/usage/sessions.py`
- Test: `plugin/engine/tests/unit/test_kb_usage_sessions.py`

**Interfaces:**
- Consumes: `Write` (Task 2), `Work` (Task 3), `Project`, `Catalogue`, `norm_name` (Task 4); `scout.hooks.run_context.mode_from_prompt(transcript_path) -> str | None`; `scout.sessions.derive.SCOUT_RUN_TITLE_RE`.
- Produces:
  - `session_kind(*, origin_cwd: str, project_key: str, is_scout_run: bool, title: str | None, transcript: Path, roots: Sequence[Path], home: Path) -> str | None`:
    - `None` (excluded) when `origin_cwd` is under `tempfile.gettempdir()`, `/tmp`, `/private/tmp`, `/private/var/folders` or `home / ".scout-worktrees"`.
    - `"run:<mode>"` when `origin_cwd` is inside a root and either `is_scout_run` is true (the mode is the title's middle part) or `mode_from_prompt(transcript)` returns a mode.
    - Otherwise `"owner:<Path(project_key or origin_cwd).name>"`.
  - `linked_projects(project_key: str, projects: Mapping[str, Project], roots: Sequence[Path], home: Path) -> set[str]`: the slugs whose repo link matches (Global Constraints). Always empty when `project_key` resolves into a root.
  - `work_links(*, session: str, kind: str, project_key: str, first_at: str, writes: Sequence[Write], catalogue: Catalogue, projects_dir: str, roots: Sequence[Path], home: Path, action_item_links: Callable[[str], set[str]]) -> list[Work]`:
    - One `wrote` link per project with a write under `<projects_dir>/<slug>/`, or with a write to an `action-items/context/` file for which `action_item_links(rel)` returns that project's front page. `detail` lists the written paths, and `at` is the earliest of those writes.
    - Plus one `repo` link per `linked_projects` slug, with `detail` set to `[repo folder]` and `at` set to `first_at` (the timestamp of the session's first row; the caller keeps it in the state file).
    - The `kind` parameter is only used to skip repo links for `run:*` sessions (a run's cwd is the vault).
  - `context_links(vault: Path) -> Callable[[str], set[str]]`: memoises, per call, the `[[wikilink]]` targets in an `action-items/context/` file, resolved to front-page paths via `scout.kb.read` name resolution.

- [ ] **Step 1: Write the failing tests**

```python
def test_temp_cwd_excluded(): assert session_kind(origin_cwd="/private/tmp/eval-x", ...) is None
def test_scout_worktrees_excluded(tmp_path): ...
def test_run_by_title(): assert session_kind(..., is_scout_run=True, title="scout-research-20261124-0300", ...) == "run:research"
def test_run_by_prompt(monkeypatch): ...  # mode_from_prompt -> "morning-consolidation"
def test_owner_in_other_repo(): assert session_kind(origin_cwd="/code/atlas-api/sub", project_key="/code/atlas-api", ...) == "owner:atlas-api"
def test_repo_name_matches_slug_or_alias(): assert linked_projects("/code/Atlas_API", {"atlas": P(aliases=("Atlas API",))}, ...) == {"atlas"}
def test_repo_field_list_and_home_relative(): assert linked_projects("/home/u/src/x", {"cedar": P(repos=("~/src/x",))}, ..., home=Path("/home/u")) == {"cedar"}
def test_repo_empty_list_disables_name_match(): assert linked_projects("/code/atlas", {"atlas": P(repos=())}, ...) == set()
def test_vault_is_never_a_linked_repo(): assert linked_projects(str(vault), {"scout": P()}, roots=[vault], ...) == set()
def test_write_under_project_is_work(): assert [w.project for w in links] == ["atlas"] and links[0].how == "wrote"
def test_action_item_context_write_links_project(): ...
def test_one_session_several_projects(): assert {w.project for w in links} == {"atlas", "cedar"}
```

- [ ] **Step 2: Run them and check they fail**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_sessions.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `sessions.py`**

- [ ] **Step 4: Run the tests and check they pass**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_sessions.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add plugin/engine/scout/kb/usage/sessions.py plugin/engine/tests/unit/test_kb_usage_sessions.py
git commit -m "feat(kb): classify sessions and link their work to projects (kb usage, part 5)"
```

---

### Task 6: Fill the ledger from every index build, and backfill

**Files:**
- Create: `plugin/engine/scout/kb/usage/collect.py`
- Modify: `plugin/engine/scout/sessions/index.py::build_index`. After the loop that sets `project_key` and `is_scout_run` (around line 412), call `collect.update_from_index(opts, sessions, stats)` inside `try/except Exception`. On failure: `stats.kb_usage_errors += 1`, one stderr line, and nothing added to `errors`.
- Modify: `plugin/engine/scout/sessions/stats.py`, adding `kb_usage_errors: int = 0` and `kb_usage_rows: int = 0`.
- Test: `plugin/engine/tests/unit/test_kb_usage_collect.py`; extend `tests/unit/test_sessions_index*.py` (or the existing build test) with one case proving a raising collector leaves the index and `errors` unchanged.

**Interfaces:**
- Consumes: Tasks 2–5; `scout.changes.vault.installed_vault`, `vault_roots`; `paths.cache_dir(opts.data_dir)`.
- Produces:
  - `subagent_paths(transcript: Path) -> list[Path]`: `sorted((transcript.parent / transcript.stem / "subagents").glob("*.jsonl"))`.
  - `@dataclass class CollectResult: files_read: int; rows: int; errors: int`
  - `collect(*, vault: Path, sessions: Iterable[SessionSource], marks: dict[str, FileMark], home: Path) -> CollectResult`. `SessionSource` is a frozen dataclass: `session, origin_cwd, project_key, is_scout_run, title, transcript: Path`. For each session whose `session_kind` is not `None`, it runs `extract_file` on the transcript (`subagent=False`) and each subagent path (`subagent=True`, `fallback_reason` = the parent `Agent` call's `description`). The link between parent and subagent: read the subagent file's first row and match its identifying field to the parent's `Agent` tool result. Check which field it is by printing only the top-level keys of one real subagent row with `python -I`; if no link can be made, use the subagent's first user prompt line. It then builds `work_links` and appends read, work and session rows (a session row only the first time a session yields rows; keep a set of sessions in the state file). It updates `marks` in place.
  - `update_from_index(opts: BuildOptions, sessions: Sequence[AgentSession], stats: BuildStats) -> None`. It runs `collect` over the sessions whose `transcript` was looked up this build, then `save_marks`, then `compact` when the ledger is over 5 MB or the last compaction is more than 7 days old (recorded in the state file).
  - `backfill(vault: Path, claude_home: Path, *, since: datetime, home: Path) -> CollectResult`. It walks `claude_home/projects/*/*.jsonl` with `mtime >= since` that `marks` doesn't cover. For transcripts with no desktop record, it builds `SessionSource` from the transcript's first row `cwd`, with `project_key` from `scout.sessions.derive.resolve_project_key`. It never touches `sessions-transcripts.cache.json`.

- [ ] **Step 1: Write the failing tests**

```python
def test_collect_writes_reads_and_work(tmp_path): ...; assert ledger.reads and ledger.works[0].project == "atlas"
def test_collect_twice_adds_nothing(tmp_path): ...; assert second.rows == 0
def test_excluded_session_writes_nothing(tmp_path): ...  # origin_cwd under tmp
def test_subagent_reads_attributed_to_parent(tmp_path): ...; assert {r.session for r in ledger.reads} == {"s1"} and any(r.subagent for r in ledger.reads)
def test_backfill_covers_old_transcripts_once(tmp_path): ...; assert first.rows > 0 and backfill(...).rows == 0
def test_index_build_survives_collector_failure(monkeypatch, tmp_path): ...; assert stats.kb_usage_errors == 1 and index.errors == baseline_errors
def test_unchanged_transcripts_cost_one_stat(tmp_path, monkeypatch): ...  # second collect opens no transcript
```

- [ ] **Step 2: Run them and check they fail**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_collect.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `collect.py` and the `build_index` call**

- [ ] **Step 4: Run the new tests and every sessions test**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_collect.py tests/unit -q -k "sessions or kb_usage"`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add plugin/engine/scout/kb/usage/collect.py plugin/engine/scout/sessions plugin/engine/tests/unit
git commit -m "feat(kb): fill the KB usage ledger from each sessions-index build (kb usage, part 6)"
```

---

### Task 7: The report

**Files:**
- Create: `plugin/engine/scout/kb/usage/report.py`
- Test: `plugin/engine/tests/unit/test_kb_usage_report.py`

**Interfaces:**
- Consumes: `read_ledger`/`Ledger` (Task 3), `catalogue`/`Catalogue` (Task 4).
- Produces:
  - `SCHEMA_VERSION = 1`
  - `usage_report(vault: Path, reader: str, *, since: datetime, now: datetime, page: str | None = None) -> dict`. Keys:
    - `schema_version`, `since`, `now`, `skipped_rows`.
    - `summary`: `{sessions, reads, misses, important_unread}`.
    - `misses`: per project, sorted by count descending: `{project, page, sessions: [{session, kind, at, did: "wrote"|"repo", detail, read_notes: bool}]}`.
    - `important_unread`: a list of page paths.
    - `pages`: per important page, `{page, reads, sessions, last_read, by_kind: {"run": n, "owner": n}}`.
    - With `page`: `page_reads`, newest first, each `{at, session, kind, subagent, reason}`.
  - Every path in it is vault-relative. A `detail` path outside the vault is rewritten to `<repo folder>/<repo-relative>` using `project_key`. Pages the reader can't see are dropped before any count.
  - `render_text(doc: dict) -> list[str]`: the four sections in the spec's order, then `page_reads` when present, as text lines. Formatting is the implementer's call.
- A miss: for each `Work` whose project's front page is in `catalogue.important`, the session has no read of that front page in the whole ledger (not only since `since`: a read before the window still counts). `read_notes` is true when the session read any page under `<projects_dir>/<slug>/knowledge/`.

- [ ] **Step 1: Write the failing tests**

```python
def test_work_without_front_page_read_is_a_miss(...): assert doc["misses"][0]["project"] == "atlas"
def test_read_after_the_work_is_not_a_miss(...): assert doc["misses"] == []
def test_notes_only_is_a_miss_with_read_notes(...): assert doc["misses"][0]["sessions"][0]["read_notes"] is True
def test_green_project_work_is_not_a_miss(...): ...
def test_important_unread_listed(...): assert doc["important_unread"] == ["knowledge-base/projects/beacon/beacon.md"]
def test_hidden_page_dropped_from_counts_for_autonomous(...): assert doc["summary"]["reads"] == visible_reads
def test_page_reads_newest_first_with_reasons(...): assert [r["reason"] for r in doc["page_reads"]] == ["second", "first"]
def test_outside_write_shown_repo_relative(...): assert doc["misses"][0]["sessions"][0]["detail"] == ["atlas-api/src/app.py"]
def test_no_absolute_path_anywhere(...): assert "/" + "Users" not in json.dumps(doc) and str(tmp_path) not in json.dumps(doc)
def test_render_text_section_order(...): assert lines.index(MISSES_HEADING) < lines.index(UNREAD_HEADING) < lines.index(PAGES_HEADING)
```

- [ ] **Step 2: Run them and check they fail**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_report.py -q`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement `report.py`**

- [ ] **Step 4: Run the tests and check they pass**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_report.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add plugin/engine/scout/kb/usage/report.py plugin/engine/tests/unit/test_kb_usage_report.py
git commit -m "feat(kb): KB usage report with misses and unread important pages (kb usage, part 7)"
```

---

### Task 8: `scoutctl kb usage`, the contract fixture and the changelog

**Files:**
- Modify: `plugin/engine/scout/cli.py`, adding `@kb_app.command("usage")` next to `kb files`.
- Create: `plugin/engine/tests/unit/test_kb_usage_cli.py`
- Create: `plugin/engine/tests/unit/test_kb_usage_contract.py` and the generated `plugin/engine/tests/fixtures/contract/kb-usage.json`
- Create: `plugin/changelog.d/kb-page-audit-trail-e5e378.added.md`
- Modify: `plugin/CLAUDE.md`, adding `engine/tests/fixtures/contract/kb-usage.json` (`scoutctl kb usage --json`) to the generated-fixtures sentence, noting that its app copy lands with the first client.

**Interfaces:**
- Consumes: `usage_report`, `render_text` (Task 7); `collect.backfill`, `sessions.index.build_index` via `scout.sessions.index.run(use_gh=False, render=False)` for the refresh (Task 6).
- Produces: `scoutctl kb usage [--since 30d] [--page PATH] [--json] [--no-refresh] [--backfill] [--reader R] [--repo P]`.
  - `--since` takes `<N>d` or an ISO date and defaults to `30d`. Anything else exits 2.
  - It goes through `_kb_run`, so the call is audited. The body raises `UsageError("kb usage is only for the owner's own sessions")` for `elsewhere`, `delegate:*` and `agent:*`, checked before any refresh, which gives exit 2.
  - The refresh runs unless `--no-refresh`. A refresh failure prints one stderr line and the report still runs from the ledger.
  - `--backfill` runs `backfill` with the same `since` before the report, and the text output then starts with a line saying how far back it reached.
  - It returns `Output(data=doc, lines=render_text(doc), labels=[])`.

- [ ] **Step 1: Write the failing tests**

```python
def test_delegate_reader_refused(cli, vault): assert result.exit_code == 2 and "owner's own sessions" in result.stderr
def test_bad_since_exits_2(cli, vault): ...
def test_no_refresh_reads_ledger_only(cli, vault, monkeypatch): ...  # index.run not called
def test_json_has_schema_version(cli, vault): assert json.loads(result.stdout)["schema_version"] == 1
def test_autonomous_call_is_audited(cli, vault): assert last_row(vault)["command"] == "usage"
def test_refresh_failure_still_reports(cli, vault, monkeypatch): assert result.exit_code == 0
```

The contract test builds a fixture vault and ledger in code, then compares `usage_report(...)` with `tests/fixtures/contract/kb-usage.json`. Under `SCOUT_REGEN_CONTRACT=1` it rewrites the file instead, the same way as `tests/unit/test_changes_contract.py`.

- [ ] **Step 2: Run them and check they fail**

Run: `.venv/bin/python -m pytest tests/unit/test_kb_usage_cli.py -q`
Expected: FAIL (no such command).

- [ ] **Step 3: Implement the command, generate the fixture, and write the fragment**

Run: `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/test_kb_usage_contract.py -q`

Fragment content (one bullet):

```markdown
- `scoutctl kb usage` shows which sessions read which knowledge-base pages, and why, and flags sessions that worked on a project without reading its page. Important pages are 🔴/🟡 project front pages plus any page marked `important: true`; a project's `repo` field (now a string or a list) links it to the repos you work on it in. Run `scoutctl kb usage --backfill` once to load your older sessions.
```

- [ ] **Step 4: Run every kb-usage test, lint, mypy and the changelog check**

Run: `.venv/bin/python -m pytest tests/unit -q -k "kb_usage or front_page_reads or sessions" && .venv/bin/ruff check scout tests && .venv/bin/ruff format --check scout tests && .venv/bin/mypy scout && .venv/bin/python -m scout.scripts.changelog check`
Expected: all pass, no errors.

- [ ] **Step 5: Commit**

```bash
git add plugin/engine/scout/cli.py plugin/engine/tests plugin/changelog.d/kb-page-audit-trail-e5e378.added.md plugin/CLAUDE.md
git commit -m "feat(kb): scoutctl kb usage (kb usage, part 8)"
```
