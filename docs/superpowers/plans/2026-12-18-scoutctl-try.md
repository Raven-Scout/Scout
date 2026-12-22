# `scoutctl try` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `scoutctl try` mines Claude Code sessions, recent git repos and Markdown notes, prints a ranked sourced list in seconds, then has Claude write a briefing from redacted snippets into a real, setup-finishable `~/Scout`.

**Architecture:** A new package `scout/first_run/` (sources → redact-at-read → rank → optional Claude step → writer), behind a lazily-imported Typer command. Setup learns to finish a folder `try` started via a root marker `.scout-try.json`. Only in-package code, so `uvx --from git+…#subdirectory=plugin/engine scoutctl try` works.

**Tech Stack:** Python 3.11, Typer, PyYAML, `git` and `claude` CLIs via subprocess, pytest.

**Spec:** `docs/superpowers/specs/2026-12-18-scoutctl-try-design.md`

## Global Constraints

- All paths below are relative to `plugin/engine/` unless they start with `plugin/`, `docs/` or are `install.sh`/`README.md`/`PRIVACY.md` (repo root).
- Run tests under the lock: from `plugin/engine`, `../../scripts/build-lock.py -- nice -n 10 .venv/bin/python -m pytest <paths> -q`. Guard globs (no empty paths).
- Public repo: stand-ins only (Alex, `PROJ-1234`, `example-org/<repo>`, `/Users/alex`); planted secrets are obviously fake.
- Tests hermetic: the autouse `_hermetic_env` gives a temp `HOME`; never start a real model (fake `claude` via monkeypatched runner).
- `scoutctl` cold start pinned (`tests/perf/test_startup.py`): `scout.first_run` is imported only inside the command body.
- Nothing in `scout/first_run/` may read `plugin_root`, `plugin/phases` or `plugin/templates`.
- Windows: sessions `--days` default 14; git 30 days; notes 60 days; daily-file evidence 7 days. Caps: ≤20 user prompts/session head, ≤256 KB tail, ≤25 repos, ≤50 TODO lines/repo, ≤2,000 note files, ≤1 MB/note, snippets ≤200 chars, ≤80 items to Claude, daily file ≤5 focus + ≤10 to-do + ≤3 watching.
- Claude: model `sonnet`, `--max-budget-usd 0.50`, timeout 120 s, on the user's login only (`apiKeySource == "none"`).
- Overall local deadline 15 s; a source past it is reported "skipped: timed out".
- Changelog: fragment `plugin/changelog.d/scoutctl-try.added.md`. New env var `SCOUT_SKIP_TRY` in `scout/env_registry.py` + regenerated `docs/reference/environment.md`.
- Never run release/notarize scripts. Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A transcript line that is huge, truncated mid-write, non-UTF-8 or not JSON → that session is skipped or partially read, never a crash (Task 2 test `test_sessions_survive_garbage_lines`).
2. A repo with no commits by the user, a detached HEAD, no default branch, or `git` missing → that repo (or the source) is skipped with a reason (Task 3 test `test_git_skips_odd_repos`).
3. `claude` missing, signed out, on an API key, timing out or replying with prose/invalid ids → one-line notice, local briefing written, exit 0 (Task 6 test `test_claude_failures_fall_back`).
4. Target folder is an installed vault, or non-empty non-Scout, or a symlink → print only, write nothing (Task 7 test `test_write_refuses_foreign_targets`).
5. Zero items found anywhere (fresh Mac) → a short friendly briefing that says what it looked at and points at connectors; no empty sections that break the parser (Task 8 test `test_try_with_nothing_found`).

---

### Task 1: Redaction

**Files:**
- Create: `scout/first_run/__init__.py` (empty docstring module), `scout/first_run/redact.py`
- Test: `tests/unit/test_first_run_redact.py`

**Interfaces:**
- Produces: `redact(text: str, *, home: Path) -> str`; `clip(text: str, limit: int = 200) -> str` (collapse whitespace, cut on a word boundary, append `…`).

- [ ] **Step 1: Write the failing tests.** `test_planted_secrets_never_survive`: a parametrized corpus, one fake per shape in the spec (Anthropic `sk-ant-api03-…`, OpenAI `sk-proj-…`, `ghp_`+36, `github_pat_…`, `glpat-…`, `AKIAIOSFODNN7EXAMPLE`, `AIza`+35, `sk_live_…`, `npm_…`, `xoxb-…`, a JWT, a PEM private-key block, `password=hunter2hunter2`, `"api_key": "abc…"`, `https://alex:pw@example.com/x?token=1#f`, a 40-char mixed hex/base64 string); assert the secret substring is absent from `redact(...)`. `test_email_and_home_masked`: `alex@example.com` → `[email]`; `/Users/alex/code/x` with `home=/Users/alex` → `~/code/x`; `/Users/sam/x` → `/Users/<user>/x`. `test_ordinary_text_untouched`: `"fix the TODO in cli.py:812 before Friday"` unchanged; a 40-char lowercase word-ish slug unchanged. `test_clip`: 500-char input → ≤201 chars ending `…`.
- [ ] **Step 2: Run, expect FAIL** (`ModuleNotFoundError: scout.first_run`).
- [ ] **Step 3: Implement** on top of `scout.redact.redact_secrets`; compile patterns at module level; opaque-string rule requires ≥32 chars containing at least two of {digit, upper, lower} and no spaces.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(try): redaction for first-run snippets`.

### Task 2: Item model and the Claude Code sessions source

**Files:**
- Create: `scout/first_run/model.py`, `scout/first_run/sources/__init__.py`, `scout/first_run/sources/sessions.py`
- Test: `tests/unit/test_first_run_sessions.py` (use `tests/unit/sessions_helpers.write_transcript` or raw JSONL lines)

**Interfaces:**
- Produces (`model.py`):
  ```python
  Kind = Literal["session_open", "session_ask", "branch", "todo", "checkbox", "note_line"]
  @dataclass(frozen=True)
  class Item:
      project: str; kind: Kind; text: str; ref: str; at: datetime; path: str
      repeats: int = 1; id: str = ""          # id assigned by mine() (Task 5)
  @dataclass
  class SourceReport:
      name: str; items: list[Item]; counts: dict[str, int]; skipped: str | None = None
  @dataclass(frozen=True)
  class MineContext:
      home: Path; claude_home: Path; vault: Path; now: datetime; days: int; deadline: float  # time.monotonic()
  ```
  All `text`/`ref`/`path` are already redacted (`redact` + `clip`) when an Item is built — the readers are the only code that sees raw text.
- Produces (`sessions.py`): `mine_sessions(ctx: MineContext) -> SourceReport` (name `"sessions"`, counts `sessions`, `projects`); `session_cwds(ctx: MineContext) -> list[Path]` (distinct recorded cwds of in-window sessions, existing dirs only).
- Consumes: `scout.sessions.cli_home.transcript_paths`, `scout.sessions.transcript.read_transcript_head`.

- [ ] **Step 1: Failing tests.** `test_one_item_per_session_from_first_real_prompt`: a transcript whose first user lines are a `<command-name>` wrapper, a `<system-reminder>`, a tool_result block, then `"finish the uvx install path"` → one Item, kind `session_ask`, text that prompt, project = basename of recorded cwd, `ref` starts `session "finish the uvx`. `test_open_question_marks_session_open`: last assistant text ends with `?` → `session_open`. `test_repeats_counted`: three sessions with the same first prompt (case/whitespace differ) → one Item with `repeats == 3`, `at` = newest. `test_window_and_exclusions`: mtime older than `days` skipped; a path under `subagents/` skipped; a session whose cwd is `ctx.vault` or contains `scout-config.yaml` skipped. `test_reads_are_bounded`: a 5 MB transcript (padding lines) is read with ≤ 20 head prompts and the 256 KB tail (assert via a spy on `open`/bytes read, or by placing the only meaningful prompt beyond the head cap and asserting it is not used). `test_sessions_survive_garbage_lines` (Review Focus 1). `test_secret_in_prompt_is_redacted`: a prompt containing `ghp_…` → Item text has no token.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.** Read the head line by line (binary, `json.loads` per line in `try/except`), stop after 20 user string prompts; read the tail with `seek(max(0, size-256*1024))`, discard the first partial line, find the last assistant text block. Prompt filter: user role, string content or text blocks only, strip, ≥15 chars, not starting with `/` or `<`. Normalise for repeats: lowercase, collapse whitespace, first 60 chars.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(try): Claude Code sessions source`.

### Task 3: Git repos source

**Files:**
- Create: `scout/first_run/sources/git.py`
- Test: `tests/unit/test_first_run_git.py` (real `git` in `tmp_path` repos; `git config user.email alex@example.com`)

**Interfaces:**
- Produces: `mine_git(ctx: MineContext, extra_roots: list[Path]) -> SourceReport` (name `"git"`, counts `repos`, `todos`, `branches`); `discover_repos(ctx, extra_roots) -> list[Path]`.
- Constant: `CODE_DIRS = ("code", "src", "projects", "dev", "Developer", "GitHub", "repos", "work")` under `ctx.home`, depth ≤2.

- [ ] **Step 1: Failing tests.** `test_todo_added_by_user_in_window`: commit adding `# TODO: drop the legacy flag` to `cli.py` line 3 by the user → Item kind `todo`, text `drop the legacy flag`, ref `<repo>/cli.py:3`; a TODO added by another author is not an item; a TODO that existed before the window is not an item. `test_unmerged_branch`: branch `feat/x` 2 commits ahead of `main`, last commit in window → Item kind `branch`, text contains `feat/x` and `2 commits ahead`. `test_repo_discovery`: repos under `~/code/a` and an `extra_roots` cwd inside a repo subdir are found once each (resolved to the toplevel); a repo with no commit by the user in 30 days is dropped; caps (26 repos → 25). `test_git_skips_odd_repos` (Review Focus 2): detached HEAD repo, repo with no `main`/`master`/`origin/HEAD`, and `PATH` without `git` (source `skipped` set, no exception).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** with `subprocess.run([...], timeout=5, capture_output=True, text=True, errors="replace")`. Default branch: `origin/HEAD` symbolic ref, else `main`, else `master`, else skip branches for that repo. TODOs: `git log --since=<days>.days --author=<email> -p -U0 --no-color`, track `+++ b/<file>` and `@@ … +<line>` hunks, regex `\b(TODO|FIXME|XXX|HACK)\b[:\s]*(.*)`. Branches: `git for-each-ref --sort=-committerdate refs/heads --format=…` filtered to window, ahead count via `git rev-list --count <default>..<branch>` > 0. Project = repo dir name.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(try): git repos source`.

### Task 4: Markdown notes source

**Files:**
- Create: `scout/first_run/sources/notes.py`
- Test: `tests/unit/test_first_run_notes.py`

**Interfaces:**
- Produces: `mine_notes(ctx: MineContext, repo_roots: list[Path]) -> SourceReport` (name `"notes"`, counts `roots`, `files`, `items`); `note_roots(ctx, repo_roots) -> list[tuple[str, Path]]` (project name, root).
- Roots: Obsidian vault paths from `ctx.home/Library/Application Support/obsidian/obsidian.json` (`vaults.*.path`), `~/notes`, `~/Notes`, `~/Documents/Notes`, `ctx.claude_home/CLAUDE.md` and `ctx.claude_home/projects/*/memory/*.md` (project `claude-memory`), and `TODO.md`/`IDEAS.md`/`ROADMAP.md`/`BACKLOG.md`/`NEXT.md` at each repo root (project = repo name).

- [ ] **Step 1: Failing tests.** `test_extracts_open_items`: a note with `- [ ] book the dentist`, `- [x] done thing`, `TODO: call Sam`, `Next: ship it`, a `## Next` heading followed by `- draft the post`, and `> [!todo] renew domain` → items for the four open ones + the heading item, none for `[x]`; ref `<vault>/Daily/2026-12-17.md:12` style with the real line number. `test_obsidian_json_roots`: `obsidian.json` listing a vault path → found; malformed JSON → no crash. `test_skips_and_caps`: `archive/`, `.trash/`, `.obsidian/`, `node_modules/`, `templates/` skipped; a file older than 60 days skipped; a 2 MB file skipped; the target vault and any folder containing `scout-config.yaml` never mined.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** with `os.walk` pruning dirnames in place, stop at 2,000 files or the deadline; kinds: box → `checkbox`, everything else → `note_line`; `at` = file mtime.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(try): Markdown notes source`.

### Task 5: Mining orchestration and local ranking

**Files:**
- Create: `scout/first_run/mine.py`, `scout/first_run/rank.py`
- Test: `tests/unit/test_first_run_rank.py`

**Interfaces:**
- Produces (`mine.py`): `@dataclass class MineResult: items: list[Item]; reports: list[SourceReport]; elapsed_s: float`; `mine(ctx: MineContext) -> MineResult` — sessions first, then git (with `session_cwds`) and notes (with git's repo roots) in a 2-thread pool bounded by `ctx.deadline`; a source that raises becomes `skipped="error: <ExcType>"`; ids assigned as `s1…`, `g1…`, `n1…` in ranked order within each source.
- Produces (`rank.py`): `KIND_WEIGHT = {"session_open": 3.0, "branch": 2.0, "session_ask": 1.5, "todo": 1.0, "checkbox": 1.0, "note_line": 0.8}`; `HALF_LIFE_DAYS = 3.0`; `score(item: Item, now: datetime) -> float` = `0.5 ** (age_days / HALF_LIFE_DAYS) * KIND_WEIGHT[kind] * (1 + 0.5 * (repeats - 1))`; `ranked(items, now) -> list[Item]` (score desc, then `at` desc, then `text`); `top_by_project(items, now, projects=6, per_project=3) -> list[tuple[str, list[Item]]]`; `recent(items, now, days=7) -> list[Item]`.

- [ ] **Step 1: Failing tests.** `test_score_orders_by_recency_kind_and_repeats` (fixed `now`; a 1-day-old `session_open` beats a 1-day-old `todo`; repeats 3 beats repeats 1; ties stable). `test_top_by_project_caps` (10 projects × 5 items → 6 × 3, projects ordered by their best item). `test_mine_isolates_failing_source` (monkeypatch `mine_git` to raise → result has sessions + notes items, git report `skipped` starts `error:`). `test_mine_respects_deadline` (a source that sleeps past `deadline` → `skipped == "timed out"`, `mine` returns within deadline + 1 s).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(try): mine sources and rank locally`.

### Task 6: The Claude step

**Files:**
- Modify: `scout/action_items/retitle.py` — `model_argv(model: str, max_budget_usd: str = MAX_BUDGET_USD)` and `_stream_claude(..., timeout_s: float = MODEL_TIMEOUT_S)`; defaults keep retitle's behaviour byte-identical.
- Create: `scout/first_run/claude.py`
- Test: `tests/unit/test_first_run_claude.py`; existing `tests/unit/test_action_items_retitle.py` must stay green.

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class Entry: title: str; body: str; item_ids: tuple[str, ...]
  @dataclass(frozen=True)
  class Briefing:
      focus: list[Entry]; todo: list[Entry]; watching: list[Entry]
      summaries: dict[str, str]        # project -> ≤2 sentences
      by: Literal["claude", "local"]
  def payload(items: list[Item], now: datetime, limit: int = 80) -> list[dict[str, str]]   # id, project, kind, text, age ("2h", "3d")
  def parse_reply(text: str, known_ids: set[str]) -> Briefing                            # ValueError if unusable
  def local_briefing(items: list[Item], now: datetime) -> Briefing                        # from rank.recent + ranked
  def ask(items: list[Item], now: datetime, *, runner=None) -> Briefing                  # raises ClaudeUnavailable(reason)
  class ClaudeUnavailable(Exception): ...
  ```
  `ask` builds argv with `retitle.model_argv("sonnet", max_budget_usd="0.50")`, env `retitle.model_env(os.environ)`, cwd a temp dir, `retitle._stream_claude(..., timeout_s=120)`; `runner` defaults to `_stream_claude` and is the test seam. Missing `claude` binary, `PaidKeyRefused`, non-zero exit, `is_error`, timeout or `ValueError` from `parse_reply` → `ClaudeUnavailable` with a short human reason.
- Caps enforced in `parse_reply` and `local_briefing`: focus ≤5, todo ≤10, watching ≤3; only items from `rank.recent(…, days=7)` are eligible for the daily file (entries citing only older ids are dropped); titles clamped to 80 chars, bodies to 200; unknown ids dropped; an entry with no remaining ids dropped; summaries only for projects present in the items, ≤300 chars.
- The prompt (module constant `PROMPT`) says: you are writing a first briefing from the items below; return only the JSON object of the spec's shape; cite items only by the given ids; never invent facts beyond the items; plain imperative titles.

- [ ] **Step 1: Failing tests.** `test_payload_is_redacted_and_capped` (100 items → 80; each text ≤200; a planted token in an Item would already be redacted — assert payload JSON contains no `ghp_`). `test_parse_reply_validates` (unknown id dropped; entry left empty dropped; 7 focus → 5; prose around the JSON tolerated; pure prose → `ValueError`). `test_local_briefing_caps_and_recency` (items older than 7 days never in focus/todo; counts ≤5/≤10). `test_claude_failures_fall_back` (Review Focus 3): runner raising `FileNotFoundError`, `PaidKeyRefused`, returning code 1, returning `is_error`, returning prose → each raises `ClaudeUnavailable` with a non-empty reason. `test_ask_uses_login_only_argv` (spy runner receives `--max-budget-usd 0.50`, `--model sonnet`, `--tools ""`; env lacks `ANTHROPIC_API_KEY`).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** (retitle signature change first; then `claude.py`).
- [ ] **Step 4: Run new tests and `tests/unit/test_action_items_retitle.py`, expect PASS.**
- [ ] **Step 5: Commit** `feat(try): Claude-written briefing on the user's login, with local fallback`.

### Task 7: Writing the Scout folder

**Files:**
- Create: `scout/first_run/write.py`
- Test: `tests/unit/test_first_run_write.py`

**Interfaces:**
- Produces:
  ```python
  MARKER = ".scout-try.json"
  class TargetState(Enum): NEW, OURS, INSTALLED, FOREIGN
  def target_state(vault: Path) -> TargetState   # NEW: missing/empty (Finder metadata aside); OURS: marker, no scout-config.yaml, no .scout-state; INSTALLED: scout-config.yaml or .scout-state; FOREIGN: anything else, incl. a symlink or non-dir
  @dataclass class WriteResult: written: list[str]; kept_edited: list[str]; removed: list[str]
  def write_vault(vault: Path, briefing: Briefing, items: list[Item], reports: list[SourceReport], *, now: datetime, tz: tzinfo, engine_version: str) -> WriteResult
  def render_daily(briefing, items_by_id, *, day: date, now_local: datetime, tz_label: str, prefixes: Iterator[str]) -> str
  def render_project(name: str, summary: str | None, items: list[Item], *, day: date) -> str
  ```
- Daily file `action-items/action-items-YYYY-MM-DD.md` (local date): `# Action Items — YYYY-MM-DD`, `## 💡 Today's Focus` (focus entries as task lines), `## 🟡 To Do`, `## 🟢 Watching`, `## 🪵 Run notes & connector availability` (one line: `- **YYYY-MM-DD HH:MM %Z** (first look) — N items from your Mac. Connectors: none yet — run scoutctl setup to connect calendar, email, Slack and tickets.`). Empty sections get no placeholder bullets. Task line: `- [ ] [#TAG] **Title** — body · → [[slug]]` then `  - Refs: <ref>; <ref>` (from item ids). Tags from `scout.ids.new_short_prefix(exclude=...)`, one per line, unique within the file.
- Project page `knowledge-base/projects/<slug>/<slug>.md` (slug: lowercase, `[a-z0-9-]`, collision suffix `-2`): YAML frontmatter `name`, `type: project`, `status: active`, `priority: medium`, `repo: <name>` for git-derived projects; sections `## What it is` (summary or "Seen in your recent work; Scout will fill this in once it runs."), `## Open threads` (≤10 items with refs), `## Sources`. `knowledge-base/projects/projects.md` lists `- [[slug]] — <summary first sentence>`. No `index.md`.
- Marker JSON: `schema_version: 1`, `engine_version`, `created_at`, `local_only` (by == "local"), `counts` per source, `files: {rel_path: sha256}`.
- Re-run rules: refuse unless `NEW`/`OURS`; for `OURS`, overwrite a recorded file only if its hash matches, else add to `kept_edited`; delete recorded files not produced this time (older daily file, vanished projects) only if unedited; a file at a path not in the marker is never overwritten (kept_edited).

- [ ] **Step 1: Failing tests.** `test_daily_file_parses_and_has_refs` (write, then `scout.action_items.parser.parse_file` returns exactly focus+todo+watching items, all `[ ]`, tags unique, each with a `Refs:` line; section order matches the spec). `test_project_pages_have_schema_frontmatter` (frontmatter has every `required` field of `project` in `files("scout").joinpath("kb","schema.yaml")`; no `index.md` anywhere). `test_rerun_keeps_edits_and_removes_stale` (run day 1; edit one project page; run day 3 with one project gone → old daily removed, new daily written, edited page kept and reported, vanished unedited page removed, marker updated). `test_write_refuses_foreign_targets` (Review Focus 4): INSTALLED, FOREIGN (a stray file), symlink → `write_vault` raises `TargetRefused` and writes nothing. `test_marker_shape` (keys and sha256s match file bytes).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** with `scout.safe_write.atomic_write_text` for every file.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `feat(try): seed the Scout folder with today's items and project pages`.

### Task 8: The `scoutctl try` command

**Files:**
- Create: `scout/first_run/run.py` (orchestration + terminal rendering)
- Modify: `scout/cli.py` — `@app.command("try")` near `setup_cmd`, all imports inside the body.
- Test: `tests/unit/test_first_run_cli.py`; also run `tests/perf/test_startup.py -p no:xdist` and `tests/unit/test_cli_surface.py` (+ any manifest/command-list test that enumerates commands — update its expected list).

**Interfaces:**
- Consumes: everything above.
- Produces: `run_try(opts: TryOptions, out: TextIO) -> int` with `@dataclass class TryOptions: vault: Path; days: int = 14; local_only: bool = False; dry_run: bool = False; no_write: bool = False; as_json: bool = False; home: Path; claude_home: Path; now: datetime | None = None; ask=claude.ask`.
- CLI flags: `--vault PATH` (default `scout.paths.default_vault()`), `--days N` (1–90), `--local-only`, `--dry-run`, `--no-write`, `--json`. Exit 0 on success and on Claude fallback; 2 on bad flags.
- Behaviour: print the source summary and the local top list (format of the spec's "What the user sees", wording may differ) immediately; `--dry-run` then prints the exact `claude.payload(...)` JSON and stops (no model, no write); otherwise unless `--local-only` call `ask`, on `ClaudeUnavailable` print `Claude step skipped: <reason>. Writing the local briefing.`; then unless `--no-write` call `write_vault` (on `TargetRefused` for INSTALLED print the "you already have Scout; this was a preview" line, for FOREIGN the "pick an empty folder with --vault" line); finally print what was written, edited files kept, and the connector hand-off block (installer one-liner + `scoutctl setup`). `--json` prints one document `{"schema_version": 1, "sources": [...], "top": [...], "briefing_by": ..., "written": [...], "kept_edited": [...], "claude_skipped": str|null}` and nothing else on stdout.

- [ ] **Step 1: Failing tests** (CliRunner + fake home with one transcript, one repo, one note; `ask` faked): `test_try_end_to_end_writes_vault` (exit 0; daily file and a project page exist; stdout has the three source lines and the hand-off line). `test_try_local_only_never_calls_claude`. `test_try_dry_run_prints_payload_writes_nothing` (stdout parses as the payload after the marker line; vault absent afterwards). `test_try_json_is_one_document` (`json.loads(stdout)["schema_version"] == 1`). `test_try_on_installed_vault_is_preview` (vault with `scout-config.yaml` untouched; exit 0). `test_try_with_nothing_found` (Review Focus 5: empty home → exit 0, daily file parses, run-notes line present, output names what was searched). `test_first_run_never_touches_plugin_root`: `ast`-walk every module in `scout/first_run/` and assert no import of `scout.scripts.bootstrap`, `scout.scripts.phase_assembly`, or `scout.engine_checkout`, and no string literal `"phases"` / `"templates"`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run new tests, `tests/unit/test_cli_surface.py`, and `tests/perf/test_startup.py -p no:xdist`; expect PASS.**
- [ ] **Step 5: Commit** `feat(try): scoutctl try`.

### Task 9: Setup finishes a folder `try` started

**Files:**
- Modify: `scout/scripts/bootstrap_auto.py::detect` — after the `install_incomplete` branch and before `_is_legacy_vault`: if `(vault / ".scout-try.json").exists()` and not `_vault_exists(vault)` → `Plan(AutoAction.INSTALL, "finishing the folder scoutctl try started")`.
- Modify: `scout/scripts/bootstrap.py` — add `TRY_MARKER = ".scout-try.json"`; in `install`, `(cfg.vault / TRY_MARKER).unlink(missing_ok=True)` right after `marker.unlink` (before `_stage_git_init`). `bootstrap_auto.detect` uses `TRY_MARKER`. `first_run/write.py` keeps its own `MARKER` (Task 8's test forbids it importing bootstrap); a test asserts the two constants are equal.
- Modify: `scout/setup_wizard.py::run_setup` — when `plan.reason` is that string, `p.say("Found the Scout folder `scoutctl try` started in {vault}; finishing it.")` before `_gather`.
- Test: `tests/unit/test_bootstrap_auto.py`, `tests/unit/test_setup_wizard.py`, a new `tests/unit/test_first_run_setup_handoff.py`.

- [ ] **Step 1: Failing tests.** `test_detect_try_folder_is_install` (marker + try files → INSTALL with that reason; marker + `scout-config.yaml` → UPGRADE; no marker, stray file → REFUSED as today). `test_install_keeps_try_seeds_and_drops_marker` (run `first_run.write.write_vault`, then `bootstrap.install` with the test plugin root fixture the existing install tests use → daily file and project pages byte-identical, `projects/projects.md` is try's, marker gone, `scout-config.yaml` present). `test_setup_says_finishing` (scripted prompter + fake deps whose `plan` returns the try reason → the line is said, `_gather` runs). `test_marker_constants_match`.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the three test files + existing `tests/unit/test_bootstrap*.py` (guard the glob), expect PASS.**
- [ ] **Step 5: Commit** `feat(setup): finish the folder scoutctl try started`.

### Task 10: Installer, env var, docs, changelog

**Files:**
- Modify: `install.sh` — before the final `exec …/scoutctl setup …`: if `SCOUT_SKIP_TRY` is empty, stdin is a TTY (`[ -t 0 ]`), no `--yes` among `"$@"`, and `"$HOME/Scout"` does not exist → `"$ROOT/.venv/bin/scoutctl" try || true` then a blank line.
- Modify: `scout/env_registry.py` (add `SCOUT_SKIP_TRY`, read by `install.sh`), regenerate `docs/reference/environment.md` with `python -m scout.scripts.env_reference`.
- Modify: `README.md` — a "Try it in two minutes" section near the top: the `uvx --from 'git+https://github.com/Raven-Scout/Scout#subdirectory=plugin/engine' scoutctl try` line, what it reads, `--local-only`/`--dry-run`, and that `curl … install.sh | bash` then connects the rest.
- Modify: `PRIVACY.md` — one paragraph (spec §"Privacy policy").
- Create: `plugin/changelog.d/scoutctl-try.added.md` (one `- ` bullet).
- Test: existing installer tests (`grep -rl install.sh tests/` to find them) + `tests/unit/test_env_registry.py` + the changelog check `python -m scout.scripts.changelog check`.

- [ ] **Step 1: Failing test.** In the installer's existing test file, `test_installer_runs_try_before_setup_when_interactive` and `test_installer_skips_try_with_env_or_yes` (follow that file's harness for stubbing `claude`/`uv`/`scoutctl`).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement all file changes above.**
- [ ] **Step 4: Run installer tests, `test_env_registry.py`, changelog check; expect PASS.**
- [ ] **Step 5: Manual verification.** From the worktree root: `uvx --from ./plugin/engine scoutctl try --dry-run` and `uvx --from ./plugin/engine scoutctl try --local-only --no-write` on this Mac; record wall times and source counts for the PR (no private content in the PR — counts and timings only).
- [ ] **Step 6: Commit** `feat(try): installer runs try first; README, PRIVACY, changelog`.

### Task 11: Draft PR

- [ ] **Step 1:** Run the affected suite: `scripts/affected-tests.py origin/main` → run what it prints under the lock (it may print `tests/`; then run `tests/unit -n auto` under the lock).
- [ ] **Step 2:** `git push -u origin feat/scoutctl-try`; `gh pr create --repo Raven-Scout/Scout --draft` with: what `try` does; the measured timings; the privacy section (what is read, what is sent, redaction list, `--dry-run`), flagging the `PRIVACY.md` edit for Jordan's review; **install paths**: (1) shipped uvx-from-git line, (2) PyPI proposal (name check for `scout-engine`, trusted publishing, a `release.sh` step), (3) Homebrew tap proposal with a draft `Formula/scout.rb` (virtualenv formula pinned to the release tarball, `depends_on "python@3.12"`, Claude Code as a documented prerequisite) in a collapsible block; follow-up: Mac app "See what Scout finds" step consuming `--json`. End with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
- [ ] **Step 3:** `mcp__ccd_pr__get_status` / `bind_pr`.
