# `scoutctl replay` Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `scoutctl replay` command that plays a real Scout run back in ~20 s in the terminal or as an animated SVG, plus a committed demo recorded from one real `busy-briefing` eval run.

**Architecture:** Derive (run artifacts → `ReplayEvent` list → `replay.jsonl`), pace (real gaps → compressed delays), render (one line layout → ANSI or SVG). Everything lives in a new package `scout/replay/`; nothing imports `tests.eval`.

**Tech Stack:** Python 3.12, typer (existing CLI), stdlib only (`json`, `subprocess` for `git`, `html` for SVG escaping), pytest.

**Spec:** `docs/superpowers/specs/2026-12-18-scout-replay-design.md`

## Global Constraints

- Every event comes from a run artifact; no synthesized reads, counts or claims (spec, Anti-goals).
- Markers land on KB claims only; action items are `item` events, never tagged.
- Events hold vault-relative paths only; never a home dir, session id, transcript path or full tool input.
- Times print as elapsed `+MM:SS` from run start, never a clock.
- `--seconds` default 20; end line holds ~3 s.
- Colour off when stdout isn't a TTY; `NO_COLOR` honoured; `BrokenPipeError` exits 0 quietly.
- SVG: no `<script>`, no external fonts or URLs; deterministic for a given events file.
- Run tests under the build lock: from `plugin/engine`, `../../scripts/build-lock.py -- nice -n 10 .venv/bin/python -m pytest <paths> -q` (this worktree uses `SCOUT_PY=$HOME/scout-plugin/plugin/.venv/bin/python` with `PYTHONPATH=.`).
- Never run `release.sh`, `release-app.sh`, `release-plugin.sh`.
- Changelog: one fragment `plugin/changelog.d/scout-replay.added.md`.

## Review Focus

1. A run whose transcript has a tool_use with no matching tool_result (killed mid-call) → derive still works, call counted.
2. A malformed or non-JSON line in a transcript/stream/events file → skipped, never a crash.
3. A vault with no commit in the run window → `scoutctl replay` says "no finished run with a commit" and exits 1.
4. Claim text with `<`, `&`, emoji or a very long line → SVG stays valid XML; terminal line truncated to width.
5. Zero events between `run` and `end` → still plays/renders (just the header and end line).

---

### Task 1: Events model and file I/O

**Files:** Create `plugin/engine/scout/replay/__init__.py`, `plugin/engine/scout/replay/events.py`; Test `plugin/engine/tests/unit/test_replay_events.py`

**Interfaces — Produces:**
- `SCHEMA_VERSION = 1`
- `@dataclass(frozen=True) class ReplayEvent: t: float; kind: str; data: dict[str, Any]` (`kind` ∈ `run, read, claim, queue, item, commit, end`)
- `write_events(path: Path, events: Sequence[ReplayEvent]) -> None` — first line `{"schema_version": 1}`, then one `{"t":…, "kind":…, **data}` per line, keys sorted, `t` rounded to 0.1.
- `read_events(path: Path) -> list[ReplayEvent]` — skips blank/malformed lines and unknown kinds; raises `ValueError` on a `schema_version` other than 1.

- [ ] Test `test_roundtrip` (write 3 events, read back equal), `test_skips_malformed_lines`, `test_rejects_future_schema`.
- [ ] Run: FAIL (module missing). Implement. Run: PASS. Commit `feat(replay): events file model`.

### Task 2: Tool uses from a transcript or stream

**Files:** Create `plugin/engine/scout/replay/transcript.py`; Test `tests/unit/test_replay_transcript.py`

**Interfaces — Produces:**
- `@dataclass(frozen=True) class ToolUse: seq: int; name: str; input: dict[str, Any]; ts: float | None; is_error: bool`
- `parse_tool_uses(lines: Iterable[str]) -> list[ToolUse]` — reads both Claude Code transcript JSONL (entries with `type: assistant|user`, top-level ISO `timestamp`) and `claude -p --output-format stream-json` (no timestamps → `ts=None`); tool_use blocks in `message.content`; `is_error` from the matching `tool_result`; an unmatched tool_use is kept with `is_error=False`.
- `connector_of(use: ToolUse) -> str | None` — `scout.hooks.connector_log.classify(name, input)`; `mcp:<x>` → `x`; `bash:gh` → `github`; anything else (Read/Write/Edit/Grep/Glob, `bash:git`, `bash:scoutctl`, …) → `None`.
- `target_of(use: ToolUse) -> str` — short target only: the first of `channel|channel_id|issue_id|id|query|repo` in input, else `""`; truncated to 40 chars.

- [ ] Tests (inline synthetic lines, stand-ins only): `test_parses_transcript_with_timestamps`, `test_parses_stream_without_timestamps`, `test_error_result_marks_use`, `test_unmatched_tool_use_kept` (Review Focus 1), `test_malformed_lines_skipped` (Review Focus 2), `test_connector_of` (parametrized: `mcp__slack__read_channel`→`slack`, `Bash gh pr list`→`github`, `Read`→`None`, `Bash git commit`→`None`).
- [ ] FAIL → implement → PASS. Commit `feat(replay): parse tool uses from transcripts and streams`.

### Task 3: What the run wrote (vault git)

**Files:** Create `plugin/engine/scout/replay/vault_diff.py`; Test `tests/unit/test_replay_vault_diff.py` (builds a tmp git repo per test)

**Interfaces — Produces:**
- `@dataclass(frozen=True) class Claim: tag: str; text: str; note: str`
- `@dataclass(frozen=True) class Commit: sha: str; subject: str; files: int; insertions: int; ts: float`
- `@dataclass(frozen=True) class ItemChange: change: str; priority: str; title: str` (`change` ∈ `new, done, moved`)
- `commits_between(vault: Path, base: str, head: str = "HEAD") -> list[Commit]` (oldest first; `git log --numstat`)
- `claims_added(vault: Path, base: str, head: str = "HEAD") -> list[Claim]` — per the spec's Decision 1: added `- ` bullets under `knowledge-base/{projects,people,topics,personal}/**.md`, excluding `sources/`, `review-queue.md`, any file whose name contains `log`, and the folder front page (`<dir>/<dir>.md`) lines that are only wikilinks. Kept only with a marker (`[single-source]`, `[contradicted]`, `[unverified]`, `[stale]`, `[speculative]`) or a citation (`[[`, a `[A-Z]+-\d+` key, `http`, or ` per `). Marker → tag, else `verified`. `text` = the bullet with markers, wikilink brackets and trailing citations stripped, ≤ 70 chars.
- `queue_added(vault, base, head="HEAD") -> list[str]` — added `### ` headings in `knowledge-base/review-queue.md`, date prefix stripped.
- `item_changes(vault: Path, day: str, head: str = "HEAD") -> tuple[list[ItemChange], int]` — compare `action-items/action-items-<day>.md` at `head` with the previous day's file at `head` (`scout.action_items.parser.parse_lines` + `scout.action_items.diff.diff`): added → `new`, completed → `done`, same item other tier → `moved`; returns `(changes, carried_count)`.

- [ ] Tests: `test_claim_markers_and_verified`, `test_non_claim_bullets_ignored` (session-log, sources, uncited bullet, front-page link list), `test_queue_entries`, `test_item_changes_vs_yesterday` (one new, one done, one moved, carried count), `test_commits_between`.
- [ ] FAIL → implement → PASS. Commit `feat(replay): read claims, queue entries, items and commits from the vault`.

### Task 4: Derive events

**Files:** Create `plugin/engine/scout/replay/derive.py`; Test `tests/unit/test_replay_derive.py`

**Interfaces — Consumes:** Tasks 1–3. **Produces:**
- `derive(uses: list[ToolUse], vault: Path, *, base: str, head: str, mode: str, day: str, label: str, start: float, end: float, calls: list[dict] | None = None) -> list[ReplayEvent]`
  - Timeline: `ts` from uses when present; for a stream, connector uses are matched in order to `calls` rows (eval `calls.jsonl`: `ts`, `persona`, `tool`) for their times, others interpolated linearly by `seq` between anchors, clamped to `[start, end]`.
  - `read` per connector use: `{connector, what, error}`; consecutive reads of one connector+target merge with `n`.
  - `claim` events timed at the last Write/Edit/MultiEdit whose `file_path` ends with the claim's note; `queue` at the last write to `review-queue.md`; `item` at the last write to the day's action-items file; `commit` at its commit time (clamped).
  - Pre-session reads (spec Decision 3): `run-events.jsonl` `start` rows of this run (the vault's `.scout-logs/`, eval vaults included) whose `step` names a known connector (`slack, linear, calendar, github, gmail, granola, drive`) → `read {connector, what: "pre-fetch"}` at their time; other steps are not shown.
  - First `run {mode, date, label}` at 0, last `end {duration_s, connectors, reads, claims: {tag: n}, items: {new, done, carried}, commits}` at `end-start`. `t` = seconds from `start`.
- `derive_eval_result(result_dir: Path) -> list[ReplayEvent]` — `stream.jsonl`, `calls.jsonl`, `meta.json` (`today`, scenario → label `"demo vault · invented data"`), vault `result_dir/vault`; base = the vault's commit before the session (the last commit older than the first stream/calls activity; fall back to the root commit); start/end from `meta.started_at` and `stream.jsonl` mtime.
- `derive_latest_run(vault: Path, run_id: str | None = None) -> list[ReplayEvent]` — latest `run` end row in `.scout-logs/run-events.jsonl` (or `run_id`) with ≥1 vault commit inside its start/end; `session_id` from that run's `connector-calls-*.jsonl` rows; transcript `~/.claude/projects/<vault path with / → ->/<session_id>.jsonl`, else the newest transcript there modified inside the window; label = vault folder name. Raises `LookupError("no finished run with a commit")` (Review Focus 3).

- [ ] Tests on synthetic fixtures in tmp (stand-ins only): `test_derive_orders_and_times_events`, `test_reads_merge_repeats`, `test_stream_times_from_calls_log`, `test_paths_are_vault_relative` (no tmp path string anywhere in serialized events), `test_latest_run_needs_commit` (Review Focus 3), `test_empty_run_has_run_and_end` (Review Focus 5).
- [ ] FAIL → implement → PASS. Commit `feat(replay): derive replay events from a run`.

### Task 5: Pacing and rendering

**Files:** Create `plugin/engine/scout/replay/pacing.py`, `plugin/engine/scout/replay/render.py`; Test `tests/unit/test_replay_render.py`

**Interfaces — Produces:**
- `schedule(events: list[ReplayEvent], seconds: float = 20.0) -> list[float]` — per-event display time (s from playback start): gaps `g` → `log1p(g)` clamped to `[0.15, 2.5]`, scaled so the last event lands at `seconds - 3`; monotonic.
- `Span = tuple[str, str]` (text, style ∈ `dim, read, verified, single, contradicted, queue, item, commit, head, plain`)
- `layout(event: ReplayEvent) -> list[Span]` — one line per event, per the spec sketch; elapsed `+MM:SS`; glyphs ✓ ◐ ✗ ⚑ ● and the item's tier emoji.
- `to_ansi(spans: list[Span], *, color: bool, width: int) -> str` (truncate to width with `…`)
- `play(events, *, seconds: float, out: TextIO, color: bool, width: int, sleep=time.sleep) -> None`
- `to_svg(events: list[ReplayEvent], *, seconds: float = 20.0, width_cols: int = 96) -> str` — dark card, monospace, each line `opacity` keyframed in at its `schedule` time, loop period `seconds + 3`; text via `html.escape`.

- [ ] Tests: `test_schedule_fits_and_is_monotonic`, `test_layout_claim_line`, `test_ansi_no_color_has_no_escapes`, `test_truncates_to_width` (Review Focus 4), `test_svg_is_valid_xml_and_escaped` (`xml.etree` parses it; contains `&lt;`; no `<script`, no `http` except the SVG namespace) (Review Focus 4), `test_svg_deterministic`, `test_play_calls_sleep_with_schedule` (fake sleep).
- [ ] FAIL → implement → PASS. Commit `feat(replay): pace and render replays for the terminal and SVG`.

### Task 6: CLI

**Files:** Create `plugin/engine/scout/replay/cli.py`; Modify `plugin/engine/scout/cli.py` (add `_register_replay()` next to `_register_wishlist`); Test `tests/unit/test_replay_cli.py`

**Interfaces — Produces:** typer app `replay`:
- `scoutctl replay [--run ID] [--seconds 20] [--svg PATH]` (callback, `invoke_without_command=True`) → `derive_latest_run(paths.data_dir())`, then play or write SVG; `LookupError` → message on stderr, exit 1.
- `scoutctl replay record (--eval-result DIR | --run ID) -o FILE`
- `scoutctl replay play FILE [--seconds 20] [--svg PATH]`
- Colour: `sys.stdout.isatty() and not os.environ.get("NO_COLOR")`; `BrokenPipeError` → exit 0.

- [ ] Tests (CliRunner, `SCOUT_DATA_DIR`/vault in tmp): `test_play_file_no_color`, `test_play_writes_svg`, `test_no_run_exits_1`, `test_record_eval_result` (synthetic result dir). Check `scoutctl --help` lists `replay`; if a test or doc enumerates commands (grep `wishlist` in `tests/unit` and `docs/`), add `replay` there.
- [ ] FAIL → implement → PASS. Add `plugin/changelog.d/scout-replay.added.md`. Commit `feat(replay): scoutctl replay, record and play`.

### Task 7: The committed demo

**Files:** Create `docs/demo/record-replay.sh`, `docs/demo/replay/busy-briefing.jsonl`, `docs/assets/scout-replay.svg`, `plugin/engine/tests/unit/test_replay_demo.py`

- [ ] `record-replay.sh [RESULT_DIR]`: without an argument runs `plugin/scripts/eval.sh run busy-briefing --reps 1` (it prints its plan and waits for Enter before spending usage) and takes the newest `.eval-results/busy-briefing-*`; then `scoutctl replay record --eval-result DIR -o docs/demo/replay/busy-briefing.jsonl` and `scoutctl replay play … --svg docs/assets/scout-replay.svg`. Header comment: never runs release scripts.
- [ ] Produce both files from the real run already recorded. Read the events file; if a line isn't something the run did, fix the deriver (back to Task 3/4), never the file. If the run wrote no claims, say so to Jordan rather than retake silently.
- [ ] Tests: `test_demo_events_scan_clean` (`tests.eval.harness.scrub.scan` over the events file with the eval allowlist, as `test_demo_vault_scrub.py`), `test_demo_svg_matches_events` (`to_svg(read_events(jsonl)) == svg file`).
- [ ] Run the full replay test set under the build lock; PASS. Commit `docs(demo): a real busy-briefing run as scout-replay.svg`.

### Task 8: Draft PR

- [ ] Push `feat/scout-replay`; `gh pr create --draft --repo Raven-Scout/Scout` with the SVG embedded in the body (`![…](https://github.com/Raven-Scout/Scout/blob/feat/scout-replay/docs/assets/scout-replay.svg?raw=true)`), the honest caption, a note that the README hero swap belongs to #1087, and the eval run's cost.
