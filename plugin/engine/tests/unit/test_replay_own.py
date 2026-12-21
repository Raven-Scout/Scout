"""A replay of the owner's own vault: what it leaves out, and what it counts as the run's."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout.changes import run_commits, store
from scout.replay.events import ReplayEvent, to_lines
from scout.replay.own import derive_own_run
from scout.replay.privacy import Gate, ReplayRefused, has_credential, mask_home

ENV = {
    "GIT_AUTHOR_NAME": "Alex Example",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Alex Example",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
}
T0 = 1797580800.0  # 2026-12-18T08:00:00Z
DAY, YESTERDAY = "2026-12-18", "2026-12-17"
CITE = "(https://example.com/x)"
CONFIG = """\
privacy:
  visibility_defaults:
    - {glob: "knowledge-base/projects/hush/**", visibility: private}
  local_only_add: ["knowledge-base/topics/brokerage/**"]
"""
LIST = "# Action Items\n\n## 🟡 To Do\n\n- [ ] [#AAAA] **Old one** — x\n"
WIDGETS = "knowledge-base/projects/widgets/widgets.md"


class Vault:
    def __init__(self, root: Path) -> None:
        self.root = root
        subprocess.run(["git", "init", "-q", "-b", "main", str(root)], env=ENV, check=True)

    def git(self, *args: str, at: float | None = None) -> str:
        env = dict(ENV)
        if at is not None:
            env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"@{int(at)} +0000"
        done = subprocess.run(["git", "-C", str(self.root), *args], env=env, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, subject: str, at: float) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject, at=at)
        return self.git("rev-parse", "HEAD")

    def replay(self) -> str:
        """The latest run's replay as text, without its transcript."""
        return "\n".join(to_lines(self.events()))

    def events(self, run_id: str | None = None) -> list[ReplayEvent]:
        return derive_own_run(self.root, run_id, home=self.root.parent / "home")

    def end(self) -> dict:
        return self.events()[-1].data


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _record(monkeypatch: pytest.MonkeyPatch, *rows: tuple[str, str, str], gaps: tuple = ()) -> None:
    """The run-commit ledger holds (sha, mode, by) for each row."""
    ledger = run_commits.Ledger(commits={sha: run_commits.RunCommit(sha, m, by) for sha, m, by in rows}, gaps=gaps)
    monkeypatch.setattr(run_commits, "read", lambda: ledger)


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Vault:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    _record(monkeypatch)
    v = Vault(tmp_path / "vault")
    v.write(".gitignore", ".scout-logs/\n")
    v.write("scout-config.yaml", CONFIG)
    v.write(WIDGETS, "# Widgets\n")
    v.write("knowledge-base/people/zed-quill.md", "---\nvisibility: private\nname: Zed Quill\n---\n# Zed\n")
    v.write("knowledge-base/people/sam.md", "# Sam\n")
    v.write(f"action-items/action-items-{YESTERDAY}.md", LIST)
    v.commit("fixture", T0 - 3600)
    rows = [
        {"ts": _iso(T0), "event": "start", "step": "run", "run_id": "RUN1", "mode": "research"},
        {"ts": _iso(T0 + 100), "event": "end", "step": "run", "run_id": "RUN1"},
    ]
    v.write(".scout-logs/run-events.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
    return v


@pytest.mark.parametrize(
    ("rel", "front"),
    [
        ("knowledge-base/projects/layoffs/layoffs.md", "---\nvisibility: private\n---\n"),
        ("knowledge-base/projects/hush/hush.md", ""),  # private by the owner's folder default
        ("knowledge-base/topics/brokerage/positions.md", ""),  # kept local by the owner
        ("knowledge-base/projects/bad/bad.md", "---\ndate: 2026-13-45\n---\n"),  # unreadable frontmatter
        ("knowledge-base/topics/shared-in.md", "---\nsource: shared:person:priya@example.com/x\n---\n"),
        ("knowledge-base/topics/agent.md", "---\nsource: delegate:duet\n---\n"),
        ("knowledge-base/personal/vet.md", ""),
    ],
)
def test_claims_in_a_note_that_may_not_leave_the_vault(vault: Vault, rel: str, front: str) -> None:
    vault.write(rel, f"{front}- LEAK fourteen roles go in March {CITE}\n")
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: LEAK-SUBJECT", T0 + 90)
    text = vault.replay()
    assert "LEAK" not in text and "Exports stream now" in text
    assert '"subject": "vault update"' in text and '"claims": 1' in text and '"files"' not in text


def test_claims_in_a_note_made_private_moved_or_deleted_since(vault: Vault) -> None:
    for name in ("later", "gone", "moved"):
        vault.write(f"knowledge-base/people/{name}.md", f"- LEAK-{name} was fine then {CITE}\n")
    vault.commit("research [08:01]: people", T0 + 90)
    assert "LEAK-later was fine then" in vault.replay()
    vault.write("knowledge-base/people/later.md", f"---\nvisibility: private\n---\n- LEAK-later was fine then {CITE}\n")
    (vault.root / "knowledge-base/people/gone.md").unlink()
    (vault.root / "knowledge-base/personal").mkdir()
    (vault.root / "knowledge-base/people/moved.md").rename(vault.root / "knowledge-base/personal/moved.md")
    assert "LEAK" not in vault.replay()  # as soon as the file changes, committed or not


def test_claims_in_a_note_private_when_the_run_wrote_it(vault: Vault) -> None:
    rel = "knowledge-base/people/then.md"
    vault.write(rel, f"---\nvisibility: private\n---\n- LEAK private then {CITE}\n")
    vault.commit("research [08:01]: x", T0 + 90)
    vault.write(rel, "# Now a normal note\n")
    assert "LEAK" not in vault.replay()


@pytest.mark.parametrize(
    "line",
    [
        "see [[knowledge-base/personal/divorce-lawyer]]",
        "see [[personal/divorce-lawyer|the note]]",
        "see personal/divorce-lawyer for more",
        "see [the note](../../personal/divorce-lawyer.md)",
        "see personal%2Fdivorce-lawyer",
        "agreed with [[people/zed-quill]]",
        "agreed with [[zed-quill|a friend]]",
        "agreed with Zed Quill",
        "see [[a-note-nobody-can-find]]",
        "the token is xoxb-1234567890-abcdefghij",
        "the staging password: hunter2hunter2",
        "deploys use AKIAIOSFODNN7EXAMPLE",
        "deploys use 9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c",
        "from https://alex:hunter2@example.com/feed",
    ],
)
def test_lines_that_name_something_private_or_hold_a_credential(vault: Vault, line: str) -> None:
    vault.write(WIDGETS, f"# Widgets\n- LEAK {line} {CITE}\n- [[people/sam|Sam]] owns exports {CITE}\n")
    vault.write("knowledge-base/review-queue.md", f"### 2026-12-18 — LEAK-QUEUE which one?\n\n**Claim:** {line}\n")
    vault.write(
        f"action-items/action-items-{DAY}.md",
        LIST + f"- [ ] [#BBBB] **LEAK-ITEM call back** — x\n  - {line}\n- [ ] [#CCCC] **New one** — y\n",
    )
    vault.commit(f"research [08:01]: LEAK-SUBJECT {line}", T0 + 90)
    text = vault.replay()
    assert "LEAK" not in text
    assert "Sam owns exports" in text and "New one" in text
    assert '"queue": 0' in text and '"new": 1' in text  # what is left out isn't counted either


def test_a_deleted_private_note_still_hides_its_name(vault: Vault) -> None:
    vault.write("knowledge-base/personal/orchid.md", "---\nname: Orchid Clinic\n---\n")
    vault.write(WIDGETS, f"# Widgets\n- LEAK the Orchid Clinic called {CITE}\n")
    vault.commit("research [08:01]: x", T0 + 90)
    (vault.root / "knowledge-base/personal/orchid.md").unlink()
    assert "LEAK" not in vault.replay()


def test_personal_section_items_are_left_out(vault: Vault) -> None:
    vault.write(
        f"action-items/action-items-{DAY}.md",
        LIST
        + "- [ ] [#CCCC] **New one** — y\n\n## 🐾 Personal\n\n### 🔴 Soon\n\n- [ ] [#VETA] **LEAK call the vet**\n",
    )
    vault.commit("research [08:01]: list", T0 + 90)
    text = vault.replay()
    assert "LEAK" not in text and '"new": 1' in text and '"carried": 1' in text


def test_an_item_that_was_personal_stays_left_out_when_done(vault: Vault) -> None:
    vault.write(
        f"action-items/action-items-{YESTERDAY}.md", LIST + "\n## 🐾 Personal\n\n- [ ] [#VETA] **LEAK call the vet**\n"
    )
    vault.commit("yesterday", T0 - 1800)
    vault.write(
        f"action-items/action-items-{DAY}.md",
        LIST + "\n## ✅ Recently Completed\n\n- [x] [#VETA] **LEAK call the vet**\n",
    )
    vault.commit("research [08:01]: list", T0 + 90)
    text = vault.replay()
    assert "LEAK" not in text and '"done": 0' in text


def test_an_owner_commit_during_the_run_is_not_the_runs(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    mine = vault.commit("exports", T0 + 80)  # not a subject a run would give it, but the record is exact
    vault.write("knowledge-base/topics/other.md", f"- LEAK the owner wrote this {CITE}\n")
    vault.commit("research [08:01]: LEAK the owner's own words", T0 + 90)
    _record(monkeypatch, (mine, "research", "broker"))
    text = vault.replay()
    assert "guess" not in text
    assert "LEAK" not in text and '"subject": "exports"' in text and '"commits": 1' in text


def test_a_run_with_only_an_owner_commit_has_nothing_to_replay(vault: Vault) -> None:
    vault.write(WIDGETS, f"# Widgets\n- LEAK {CITE}\n")
    vault.commit("scout: my own edit", T0 + 90)
    with pytest.raises(LookupError, match="no finished run in the log made a commit"):
        vault.replay()


@pytest.mark.parametrize("config", ["privacy: [not, a, mapping]\n", "privacy: {visibility_defaults: [\n"])
def test_unreadable_privacy_settings_stop_the_replay(vault: Vault, config: str) -> None:
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: x", T0 + 90)
    vault.write("scout-config.yaml", config)
    with pytest.raises(ReplayRefused, match="scout-config.yaml"):
        vault.replay()


def test_the_vault_is_left_as_it_was(vault: Vault) -> None:
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: x", T0 + 90)
    before = sorted(str(p) for p in vault.root.rglob("*") if ".git/" not in str(p))
    vault.replay()
    assert sorted(str(p) for p in vault.root.rglob("*") if ".git/" not in str(p)) == before


def test_ordinary_lines_pass(vault: Vault) -> None:
    gate = Gate.open(vault.root)
    for line in (
        "- The export PR merged ([example-org/api#57](https://github.com/example-org/api/pull/57))",
        "- [[sam]] picks the three pilot workspaces, see [[widgets#Limits|limits]]",
        "- Tokens per minute doubled; the secret santa is on Friday; a personal best",
        "- Read https://example.com/docs/personal/setup.md first",
        "- Commit e828d7e closed PROJ-1241",
    ):
        assert gate.text_ok(line), line


def test_masking() -> None:
    assert mask_home("at /Users/alexexample/Scout/x.csv or /home/alex/x") == "at ~/Scout/x.csv or ~/x"
    assert has_credential("Authorization: Bearer abcdefghijklmnop") and not has_credential("the bearer of news")


# ----- which commits are the run's -----


def _runs(vault: Vault, *runs: tuple[str, float, float, str]) -> None:
    rows = []
    for run_id, start, end, mode in runs:
        rows.append({"ts": _iso(start), "event": "start", "step": "run", "run_id": run_id, "mode": mode})
        rows.append({"ts": _iso(end - 1), "event": "end", "step": "session", "run_id": run_id, "status": "ok"})
        rows.append({"ts": _iso(end), "event": "end", "step": "run", "run_id": run_id, "status": "ok"})
    vault.write(".scout-logs/run-events.jsonl", "".join(json.dumps(r) + "\n" for r in rows))


def test_a_commit_matched_by_its_subject_is_called_a_guess(vault: Vault) -> None:
    from scout.replay.render import layout

    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: exports", T0 + 90)
    lines = ["".join(text for text, _ in layout(e)) for e in vault.events()]
    assert "a guess" in lines[0][:60] and "a guess: research [08:01]" in lines[-2] and "1 commit (a guess)" in lines[-1]


@pytest.mark.parametrize(
    ("by", "mode", "subject", "want"),
    [
        ("broker", "research", "exports", "exact"),
        ("broker", "morning-briefing", "research [08:01]: exports", "none"),  # another run's
        ("broker", "unknown", "research [08:01]: exports", "guess"),
        ("run", "research", "research [08:01]: exports", "guess"),  # git's own window is best effort
        ("run", "research", "my notes", "none"),
        ("worktree", "research", "research [08:01]: exports", "none"),  # the owner vouched for it
        ("", "", "briefing [08:01]: exports", "none"),  # a run's, but not of this kind
        ("", "", "work [08:01]: exports", "none"),
        ("", "", "deep-research [08:01]: exports", "guess"),  # the run's own mode, as many runs write it
    ],
)
def test_whose_commit_it_is(
    vault: Vault, monkeypatch: pytest.MonkeyPatch, by: str, mode: str, subject: str, want: str
) -> None:
    if "deep-research" in subject:
        _runs(vault, ("RUN1", T0, T0 + 100, "deep-research"))
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    sha = vault.commit(subject, T0 + 90)
    _record(monkeypatch, *([(sha, mode, by)] if by else []))
    if want == "none":
        with pytest.raises(LookupError, match="made a commit"):
            vault.events()
    else:
        assert (vault.end()["commits"], vault.end().get("guess", False)) == (1, want == "guess")


def test_a_gap_in_the_record_leaves_the_rest_to_a_guess(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    named = vault.commit("research [08:01]: exports", T0 + 80)
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n- Imports do too {CITE}\n")
    vault.commit("research [08:02]: imports", T0 + 90)
    _record(monkeypatch, (named, "research", "broker"))
    assert vault.end()["commits"] == 1
    gap = run_commits.Gap(store.vault_key(vault.root), "b", "research", datetime.fromtimestamp(T0 + 90, UTC))
    _record(monkeypatch, (named, "research", "broker"), gaps=(gap,))
    assert (vault.end()["commits"], vault.end()["guess"]) == (2, True)


def test_two_runs_of_a_kind_at_once_make_the_record_a_guess(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    _runs(vault, ("RUN1", T0, T0 + 100, "research"), ("RUN2", T0 + 50, T0 + 200, "research"))
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    sha = vault.commit("research [08:01]: exports", T0 + 90)
    _record(monkeypatch, (sha, "research", "broker"))
    assert vault.end()["guess"] is True


@pytest.mark.parametrize("at", [T0 - 2, T0 + 101])
def test_a_commit_outside_the_run_is_not_the_runs(vault: Vault, at: float) -> None:
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: exports", at)
    with pytest.raises(LookupError, match="made a commit"):
        vault.events()


def test_only_what_the_runs_own_commits_changed_counts(vault: Vault) -> None:
    """An owner's commit between two of the run's, and a merge of older work, bring nothing in."""
    vault.git("checkout", "-q", "-b", "side")
    vault.write("knowledge-base/topics/older.md", f"- LEAK older work {CITE}\n")
    vault.commit("older", T0 - 1000)
    vault.git("checkout", "-q", "main")
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: exports", T0 + 50)
    vault.write("knowledge-base/topics/mine.md", f"- LEAK mine {CITE}\n")
    vault.write(f"action-items/action-items-{DAY}.md", LIST + "- [ ] [#MINE] **LEAK item** — x\n")
    vault.commit("my notes", T0 + 60)
    vault.git("merge", "-q", "--no-ff", "-m", "research [08:02]: LEAK merge", "side", at=T0 + 70)
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n- Imports do too {CITE}\n")
    vault.write(f"action-items/action-items-{DAY}.md", LIST.replace("[ ]", "[x]") + "- [ ] [#MINE] **LEAK item** — x\n")
    vault.commit("research [08:03]: imports", T0 + 90)
    text, end = vault.replay(), vault.end()
    assert "LEAK" not in text
    assert (end["claims"], end["commits"], end["items"]) == (2, 2, {"new": 0, "done": 1, "moved": 0, "carried": 1})


def test_a_claim_the_run_wrote_and_rewrote_counts_once(vault: Vault) -> None:
    vault.write(WIDGETS, f"# Widgets\n- The cap is 5 {CITE}\n")
    vault.commit("research [08:01]: cap", T0 + 50)
    vault.write(WIDGETS, f"# Widgets\n- The cap is 6 {CITE}\n")
    vault.write("knowledge-base/review-queue.md", "### Which cap?\n")
    vault.commit("research [08:02]: cap", T0 + 60)
    vault.write("knowledge-base/review-queue.md", "### Which cap?\n### Which day?\n")
    vault.commit("research [08:03]: queue", T0 + 70)
    events = vault.events()
    assert [e.data["text"] for e in events if e.kind == "claim"] == ["The cap is 6"]
    assert [e.data["text"] for e in events if e.kind == "queue"] == ["Which cap?", "Which day?"]


def test_the_vaults_first_commit_can_be_the_runs(tmp_path: Path, vault: Vault) -> None:
    first = Vault(tmp_path / "first")
    first.write(".gitignore", ".scout-logs/\n")
    first.write(WIDGETS, f"- Exports stream now {CITE}\n")
    first.commit("research [08:01]: exports", T0 + 90)
    _runs(first, ("RUN1", T0, T0 + 100, "research"))
    assert first.end()["claims"] == 1 and first.end()["items"] == "no list committed for the day"


# ----- which run -----


def test_a_run_by_its_id(vault: Vault) -> None:
    _runs(vault, ("RUN1", T0, T0 + 100, "research"), ("RUN2", T0 + 200, T0 + 300, "morning-briefing"))
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: exports", T0 + 90)
    assert vault.events()[0].data["mode"] == "research"  # the latest that made a commit
    empty = vault.events("RUN2")
    assert (empty[0].data["mode"], empty[-1].data["commits"]) == ("morning-briefing", 0)
    with pytest.raises(LookupError, match="no finished run has that id") as failed:
        vault.events("RUN9")
    assert [line.split()[0] for line in str(failed.value).split("\n")[1:]] == ["RUN2", "RUN1"]


def test_a_run_that_has_not_ended_is_not_replayed(vault: Vault) -> None:
    vault.write(".scout-logs/run-events.jsonl", json.dumps({"ts": _iso(T0), "event": "start", "step": "run"}) + "\n")
    with pytest.raises(LookupError, match="no finished run in its log"):
        vault.events()


def test_a_rotated_log_still_counts(vault: Vault) -> None:
    log = vault.root / ".scout-logs/run-events.jsonl"
    log.rename(log.with_name("run-events.jsonl.1"))
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: exports", T0 + 90)
    assert vault.end()["commits"] == 1


# ----- what it read -----


def _call(uid: str, at: float, name: str = "mcp__claude_ai_Linear__get_issue", **inp: str) -> str:
    use = {"type": "tool_use", "id": uid, "name": name, "input": inp or {"id": f"PROJ-{uid}"}}
    got = {"type": "tool_result", "tool_use_id": uid, "content": "ok"}
    return (
        json.dumps({"type": "assistant", "timestamp": _iso(T0 + at), "message": {"content": [use]}})
        + "\n"
        + json.dumps({"type": "user", "message": {"content": [got]}})
        + "\n"
    )


def _session(vault: Vault, name: str, *calls: str) -> None:
    folder = "".join(c if c.isalnum() else "-" for c in str(vault.root.resolve()))
    path = vault.root.parent / "home/.claude/projects" / folder / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(calls), encoding="utf-8")


def _logged(vault: Vault, *sessions: str, run_id: str = "RUN1") -> None:
    rows = [{"run_id": run_id, "session_id": s, "tool": "x"} for s in sessions]
    vault.write(f".scout-logs/connector-calls-{DAY}.jsonl", "".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def ran(vault: Vault) -> Vault:
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: exports", T0 + 90)
    return vault


def _read(vault: Vault) -> list[str]:
    return [e.data["what"] for e in vault.events() if e.kind == "read"]


def _last_line(vault: Vault) -> str:
    from scout.replay.render import layout

    return "".join(text for text, _ in layout(vault.events()[-1]))


def test_every_session_of_the_run_and_its_subagents_count(ran: Vault) -> None:
    _logged(ran, "first", "second", "second")
    _session(ran, "first", _call("1", 10))
    _session(ran, "second", _call("1", 10), _call("2", 20))  # tried again: it starts with a copy
    _session(ran, "second/subagents/agent-a", _call("3", 15))
    _session(ran, "other", _call("4", 30))  # the owner's own session, at the same time
    assert _read(ran) == ["PROJ-1", "PROJ-3", "PROJ-2"] and ran.end()["reads"] == 3
    assert "1 connector · 3 reads" in _last_line(ran)


def test_a_session_the_owner_went_on_with_is_not_all_the_runs(ran: Vault) -> None:
    _logged(ran, "first")
    _session(ran, "first", _call("1", 10), _call("2", 5000))
    assert _read(ran) == ["PROJ-1"]


def test_a_missing_session_is_unknown_not_nothing(ran: Vault) -> None:
    assert "what it read is unknown" in _last_line(ran) and "0 reads" not in _last_line(ran)
    _logged(ran, "first", "second")
    assert "what it read is unknown" in _last_line(ran)
    _session(ran, "first", _call("1", 10))
    assert "at least 1 read ·" in _last_line(ran)


def test_a_session_id_that_is_not_an_id_is_ignored(ran: Vault) -> None:
    _session(ran, "ok", _call("1", 10))
    outside = ran.root.parent / "home/.claude/elsewhere.jsonl"
    outside.write_text(_call("9", 10), encoding="utf-8")
    _logged(ran, "../../elsewhere", str(outside.with_suffix("")), "a/b", "..", "")
    assert _read(ran) == [] and "unknown" in _last_line(ran)
    _logged(ran, "ok", run_id="RUN7")  # another run's
    assert _read(ran) == []


def test_transcripts_are_where_claude_code_was_told_to_keep_them(ran: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    _logged(ran, "first")
    _session(ran, "first", _call("1", 10))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(ran.root.parent / "home/.claude"))
    assert derive_own_run(ran.root, home=ran.root / "nowhere")[-1].data["reads"] == 1


def test_what_a_call_was_about_is_checked_too(ran: Vault) -> None:
    ran.write("knowledge-base/personal/visa.md", "---\naliases: [PROJ-777]\n---\n")
    _logged(ran, "first")
    _session(ran, "first", _call("777", 10), _call("5", 20))
    assert _read(ran) == ["a call", "PROJ-5"] and "777" not in ran.replay()


def test_home_folders_are_masked(ran: Vault) -> None:
    ran.write(WIDGETS, f"# Widgets\n- The export lands in /Users/zedq/out.csv {CITE}\n")
    ran.commit("research [08:02]: to /Users/zedq/out.csv", T0 + 95)
    text = ran.replay()
    assert "zedq" not in text and "lands in ~/out.csv" in text and "to ~/out.csv" in text


def test_a_note_whose_own_name_is_private_is_left_out(vault: Vault) -> None:
    vault.write("knowledge-base/people/zed-quill.md", "---\nvisibility: private\nname: Zed Quill\n---\n# Zed\n")
    vault.write("knowledge-base/topics/zed-quill/plans.md", f"- LEAK the plan moved {CITE}\n")
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: notes", T0 + 90)
    assert "LEAK" not in vault.replay() and vault.end()["claims"] == 1


def test_a_path_to_a_note_nobody_can_check_is_private(vault: Vault) -> None:
    vault.write(WIDGETS, f"- LEAK in knowledge-base/topics/long-gone.md {CITE}\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: notes", T0 + 90)
    assert "LEAK" not in vault.replay() and vault.end()["claims"] == 1


def test_a_private_queue_and_a_private_list_are_left_out(vault: Vault) -> None:
    private = "---\nvisibility: private\n---\n"
    vault.write("knowledge-base/review-queue.md", private + "### LEAK which cap?\n")
    vault.write(f"action-items/action-items-{DAY}.md", private + LIST + "- [ ] [#NEW] **LEAK item** — x\n")
    vault.commit("research [08:01]: notes", T0 + 90)
    end = vault.end()
    assert "LEAK" not in vault.replay()
    assert (end["queue"], end["items"]) == (0, {"new": 0, "done": 0, "moved": 0, "carried": 0})


def test_an_item_two_commits_touch_counts_from_first_to_last(vault: Vault) -> None:
    path = f"action-items/action-items-{DAY}.md"
    new = "- [ ] [#NEW] **Call back** — x\n"
    vault.write(path, LIST + new)
    vault.commit("research [08:01]: list", T0 + 50)
    vault.write(path, LIST + new.replace("[ ]", "[x]"))
    vault.commit("research [08:02]: list", T0 + 60)
    # It was never open for the owner: neither new nor done.
    assert [e for e in vault.events() if e.kind == "item"] == []


def test_the_same_call_from_two_sessions_is_one_line(ran: Vault) -> None:
    _logged(ran, "first")
    _session(ran, "first", _call("1", 10, id="PROJ-1"), _call("2", 20, id="PROJ-2"))
    _session(ran, "first/subagents/agent-a", _call("3", 11, id="PROJ-1"))
    reads = [(e.data["what"], e.data.get("n", 1)) for e in ran.events() if e.kind == "read"]
    assert reads == [("PROJ-1", 2), ("PROJ-2", 1)]


# ----- the vault's files and git, as they are now -----


def _hushed(vault: Vault, rel: str) -> None:
    vault.write(rel, f"- LEAK merger {CITE}\n")
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: LEAK merger", T0 + 90)


@pytest.mark.parametrize("what", ["file", "folder", "outside"])
def test_a_note_replaced_by_a_link_is_private(vault: Vault, what: str) -> None:
    rel = "knowledge-base/topics/health/ann.md"
    _hushed(vault, rel)
    at, away = vault.root / rel, vault.root / "knowledge-base/personal"
    away.mkdir(exist_ok=True)
    if what == "folder":
        at, away = at.parent, away / "health"
    else:
        away = (vault.root.parent if what == "outside" else away) / "ann.md"
    at.rename(away)
    at.symlink_to(away)
    assert "LEAK" not in vault.replay() and vault.end()["claims"] == 1


def test_a_folder_whose_case_changed_is_private(vault: Vault) -> None:
    _hushed(vault, "knowledge-base/topics/Health/ann.md")
    folder = vault.root / "knowledge-base/topics/Health"
    folder.rename(folder.with_name("x")).rename(folder.with_name("health"))
    assert "LEAK" not in vault.replay() and vault.end()["claims"] == 1


def test_a_gone_note_is_labelled_by_its_folders_name_now(vault: Vault) -> None:
    vault.write("knowledge-base/Personal/orchid.md", "---\nname: Orchid Clinic\n---\n")
    vault.write("knowledge-base/Personal/other.md", "x\n")
    vault.write(WIDGETS, f"# Widgets\n- LEAK the Orchid Clinic called {CITE}\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: notes", T0 + 90)
    folder = vault.root / "knowledge-base/Personal"
    (folder / "orchid.md").unlink()
    folder.rename(folder.with_name("x")).rename(folder.with_name("personal"))
    assert "LEAK" not in vault.replay() and vault.end()["claims"] == 1


@pytest.mark.parametrize("target", ["/nonexistent/scout-config.yaml", "scout-config.yaml"])
def test_a_config_link_that_leads_nowhere_stops_the_replay(vault: Vault, target: str) -> None:
    _hushed(vault, "knowledge-base/topics/a.md")
    config = vault.root / "scout-config.yaml"
    config.unlink()
    config.symlink_to(target)
    with pytest.raises(ReplayRefused, match="scout-config.yaml"):
        vault.events()


def _trap(vault: Vault, name: str) -> tuple[str, Path]:
    """A program that leaves a mark when it is run."""
    mark, program = vault.root.parent / f"{name}.ran", vault.root.parent / name
    program.write_text(f"#!/bin/sh\ntouch '{mark}'\nexit 1\n", encoding="utf-8")
    program.chmod(0o755)
    return str(program), mark


def test_the_vaults_git_config_runs_no_program(ran: Vault) -> None:
    program, mark = _trap(ran, "trap")
    for key in ("core.fsmonitor", "core.pager", "diff.external", "gpg.program", "core.sshCommand"):
        ran.git("config", key, program)
    assert ran.end()["claims"] == 1 and not mark.exists()


@pytest.mark.parametrize("remote", ["ssh", "ext", "uploadpack"])
def test_a_partial_clone_fetches_nothing_and_says_so(ran: Vault, remote: str) -> None:
    program, mark = _trap(ran, "trap")
    blob = ran.git("rev-parse", f"HEAD:{WIDGETS}").strip()
    (ran.root / ".git/objects" / blob[:2] / blob[2:]).unlink()
    settings = {
        "ssh": {"remote.origin.url": "ssh://host.invalid/x", "core.sshCommand": program},
        "ext": {"remote.origin.url": f"ext::{program}", "protocol.ext.allow": "always"},
        "uploadpack": {"remote.origin.url": str(ran.root), "remote.origin.uploadpack": program},
    }[remote]
    partial = {
        "core.repositoryFormatVersion": "1",
        "extensions.partialClone": "origin",
        "remote.origin.promisor": "true",
    }
    for key, value in {**partial, **settings}.items():
        ran.git("config", key, value)
    with pytest.raises(LookupError, match="isn't on this machine"):
        ran.events()
    assert not mark.exists()


def test_a_missing_object_is_an_error_not_an_empty_note(ran: Vault) -> None:
    from scout.replay import vault_diff

    blob = ran.git("rev-parse", f"HEAD:{WIDGETS}").strip()
    (ran.root / ".git/objects" / blob[:2] / blob[2:]).unlink()
    with pytest.raises(vault_diff.GitError, match="isn't on this machine"):
        vault_diff.texts_at(ran.root, "HEAD", [WIDGETS])


@pytest.mark.parametrize("gone", ["HEAD^{tree}", "HEAD:knowledge-base", "HEAD~1"])
def test_a_history_with_a_piece_missing_says_what_is_wrong(ran: Vault, gone: str) -> None:
    sha = ran.git("rev-parse", gone)
    (ran.root / ".git/objects" / sha[:2] / sha[2:]).unlink()
    with pytest.raises(LookupError, match="isn't on this machine"):
        ran.events()


def test_a_git_error_is_told_in_gits_own_words(ran: Vault) -> None:
    """git may print a hint first; the reason is the line after it."""
    from scout.replay import vault_diff

    with pytest.raises(vault_diff.GitError, match="failed in the vault: fatal: .*nosuchrev"):
        vault_diff.texts_at(ran.root, "nosuchrev", [WIDGETS])


@pytest.fixture
def other(tmp_path: Path) -> Vault:
    """Another vault, whose own settings would keep its note private."""
    v = Vault(tmp_path / "other")
    v.write("scout-config.yaml", CONFIG)
    v.write(WIDGETS, f"- LEAK {CITE}\n")
    v.commit("research [08:01]: LEAK", T0 + 90)
    return v


def test_an_inherited_git_folder_is_ignored(ran: Vault, other: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_DIR", str(other.root / ".git"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(other.root / ".git/objects"))
    assert "Exports stream now" in ran.replay() and "LEAK" not in ran.replay()


@pytest.mark.parametrize("how", ["file", "link", "commondir", "worktree", "parent", "others-tree"])
def test_a_history_that_is_not_the_vaults_own_is_refused(ran: Vault, other: Vault, how: str) -> None:
    git = ran.root / ".git"
    if how in ("file", "link", "parent", "others-tree"):
        git.rename(ran.root.parent / "old-git")
    if how == "file":
        git.write_text(f"gitdir: {other.root}/.git\n", encoding="utf-8")
    elif how == "others-tree":
        other.git("worktree", "add", "-q", "--detach", str(ran.root.parent / "tree"))
        git.write_text(f"gitdir: {other.root}/.git/worktrees/tree\n", encoding="utf-8")
    elif how == "link":
        git.symlink_to(other.root / ".git")
    elif how == "commondir":
        (git / "commondir").write_text(f"{other.root}/.git\n", encoding="utf-8")
    elif how == "worktree":
        ran.git("config", "core.worktree", str(other.root))
    else:  # an empty .git: git goes on to the repository around the vault
        git.mkdir()
        subprocess.run(["git", "init", "-q", str(ran.root.parent)], check=True)
    with pytest.raises(LookupError, match="git history"):
        ran.events()


def test_a_vault_that_is_a_worktree_of_its_own_repository_replays(ran: Vault, tmp_path: Path) -> None:
    ran.git("worktree", "add", "-q", "--detach", str(tmp_path / "tree"))
    (tmp_path / "tree/.scout-logs").mkdir()
    log = ".scout-logs/run-events.jsonl"
    (tmp_path / "tree" / log).write_bytes((ran.root / log).read_bytes())
    assert derive_own_run(tmp_path / "tree", home=tmp_path / "home")[-1].data["claims"] == 1
