"""A replay of the owner's own vault: what it leaves out, and what it counts as the run's."""

from __future__ import annotations

import io
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout import jsonl_log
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


def _log(vault: Vault, run_id: str, mode: str = "research", *, add: bool = True, **steps: tuple[float, ...]) -> None:
    """A run's rows: each step's name with when it started and ended, in seconds after T0, and how it ended."""
    rows = []
    for step, (start, *end) in steps.items():
        rows.append((start, {"event": "start", "step": step}))
        if end:
            rows.append((end[0], {"event": "end", "step": step, "status": end[1]}))
    path = vault.root / ".scout-logs/run-events.jsonl"
    kept = path.read_text(encoding="utf-8") if add and path.exists() else ""
    whose = {"run_id": run_id, "mode": mode}
    new = "".join(
        json.dumps({"ts": _iso(T0 + at), **row, **whose}) + "\n" for at, row in sorted(rows, key=lambda r: r[0])
    )
    vault.write(".scout-logs/run-events.jsonl", kept + new)


def _runs(vault: Vault, *runs: tuple[str, float, float, str]) -> None:
    rows = []
    for run_id, start, end, mode in runs:
        rows.append({"ts": _iso(start), "event": "start", "step": "run", "run_id": run_id, "mode": mode})
        rows.append({"ts": _iso(end - 1), "event": "end", "step": "session", "run_id": run_id, "status": "ok"})
        rows.append({"ts": _iso(end), "event": "end", "step": "run", "run_id": run_id, "status": "ok"})
    vault.write(".scout-logs/run-events.jsonl", "".join(json.dumps(r) + "\n" for r in rows))


def test_a_commit_matched_by_its_subject_is_called_a_guess(vault: Vault) -> None:
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: exports", T0 + 90)
    lines = _lines(vault)
    assert (
        " · its commits are a guess · " in lines[0]
        and "a guess: research [08:01]" in lines[-2]
        and "1 commit (a guess)" in lines[-1]
    )


@pytest.mark.parametrize(
    ("by", "mode", "subject", "want"),
    [
        ("broker", "research", "exports", "exact"),
        ("broker", "morning-briefing", "research [08:01]: exports", "none"),  # another run's
        ("broker", "unknown", "research [08:01]: exports", "guess"),
        ("run", "research", "research [08:01]: exports", "guess"),  # git's own window is best effort
        ("run", "research", "my notes", "guess"),  # so is what it says of whose they are
        ("run", "unknown", "research [08:01]: exports", "guess"),
        ("run", "unknown", "my notes", "none"),
        ("run", "morning-briefing", "research [08:01]: exports", "none"),
        ("broker", "unknown", "my notes", "none"),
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
        assert (vault.end()["commits"], vault.end().get("guess", False)) == (1, want == "guess")  # 1 of 1


def test_a_gap_in_the_record_leaves_the_rest_to_a_guess(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    named = vault.commit("research [08:01]: exports", T0 + 80)
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n- Imports do too {CITE}\n")
    vault.commit("research [08:02]: imports", T0 + 90)
    _record(monkeypatch, (named, "research", "broker"))
    assert vault.end()["commits"] == 1
    gap = run_commits.Gap(store.vault_key(vault.root), "b", "research", datetime.fromtimestamp(T0 + 90, UTC))
    _record(monkeypatch, (named, "research", "broker"), gaps=(gap,))
    assert (vault.end()["commits"], vault.end()["guess"]) == (2, 1)
    elsewhere = run_commits.Gap("another vault", "b", "research", datetime.fromtimestamp(T0 + 90, UTC))
    _record(monkeypatch, (named, "research", "broker"), gaps=(elsewhere,))
    assert vault.end()["commits"] == 1


@pytest.mark.parametrize("by", ["run", "broker"])
def test_a_commit_the_record_is_not_sure_of_is_shown_beside_a_sure_one(
    vault: Vault, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    sure = vault.commit("research [08:01]: exports", T0 + 80)
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n- Imports do too {CITE}\n")
    unsure = vault.commit("research [08:02]: imports", T0 + 90)
    _record(monkeypatch, (sure, "research", "broker"), (unsure, "unknown", by))
    first, *_, one, two, last = _lines(vault)
    assert "some of its commits are a guess" in first and "2 commits (1 a guess)" in last
    assert ("a guess" in one, "a guess" in two) == (False, True)


@pytest.mark.parametrize(
    ("mode", "other", "sure"),
    [
        ("research", {"run": (50, 200, "ok")}, False),
        ("research", {"run": (100, 200, "ok")}, True),  # after the commit
        ("research", {"run": (-300, -10, "ok")}, True),
        ("research", {"run": (-600, 89.5, "ok")}, True),
        ("research", {"run": (-600, 90.5, "ok")}, False),  # git keeps whole seconds
        ("morning-briefing", {"run": (50, 200, "ok")}, True),  # the record names the mode
        # killed, or still going: how long it went on is unknown, so the broker's own record stands
        ("research", {"run": (-600,), "lock": (-599, -598, "ok")}, True),
        ("research", {"run": (-600,)}, True),
        ("research", {"run": (-90_000,)}, True),  # that was yesterday
        ("research", {"run": (50,), "lock": (51,)}, True),  # it waits for its turn
        ("research", {"run": (50, 300, "ok"), "lock": (51, 200, "ok")}, True),  # it waited
        ("research", {"run": (50, 300, "skipped_lock"), "lock": (51, 299, "failed")}, True),
    ],
)
def test_another_run_at_work_at_the_time_makes_the_record_a_guess(
    ran: Vault, monkeypatch: pytest.MonkeyPatch, mode: str, other: dict, sure: bool
) -> None:
    _record(monkeypatch, (ran.git("rev-parse", "HEAD"), "research", "broker"))
    _log(ran, "RUN2", mode, **other)
    end = ran.events("RUN1")[-1].data
    assert (end["commits"], "guess" not in end) == (1, sure)


@pytest.mark.parametrize("by", ["run", None])
def test_a_run_with_no_end_makes_a_commit_without_the_brokers_record_a_guess(
    ran: Vault, monkeypatch: pytest.MonkeyPatch, by: str | None
) -> None:
    _record(monkeypatch, *([(ran.git("rev-parse", "HEAD"), "research", by)] if by else []))
    _log(ran, "RUN2", run=(-600,))
    assert ran.events("RUN1")[-1].data["guess"] == 1


def test_a_run_still_going_is_not_picked_by_itself(ran: Vault) -> None:
    first = ran.git("rev-parse", "HEAD")
    ran.write(WIDGETS, f"# Widgets\n- Exports stream later {CITE}\n")
    ran.commit("research [08:10]: later", T0 + 300)
    _log(ran, "RUN2", run=(200,), session=(201,))
    shas = [e.data["sha"] for e in ran.events() if e.kind == "commit"]
    assert len(shas) == 1 and first.startswith(shas[0])
    with pytest.raises(LookupError, match="RUN2 didn't finish"):
        ran.events("RUN2")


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


def test_a_log_that_was_moved_aside_when_full_still_counts(ran: Vault) -> None:
    log = ran.root / ".scout-logs/run-events.jsonl"
    log.rename(jsonl_log.rotated(log))
    assert ran.end()["commits"] == 1
    _log(ran, "RUN2", run=(200, 300, "ok"))  # and the file that took its place
    assert ran.end()["commits"] == 1 and ran.events("RUN2")[-1].data["commits"] == 0


def test_a_session_named_in_a_log_that_was_moved_aside_counts(ran: Vault) -> None:
    log = ran.root / ".scout-logs/session-tokens.jsonl"
    ran.write(".scout-logs/session-tokens.jsonl", json.dumps({"run_id": "RUN1", "session_id": "only"}) + "\n")
    log.rename(jsonl_log.rotated(log))
    _session(ran, "only", _call("1", 10))
    assert _read(ran) == ["PROJ-1"]


SKIPPED = ("skipped_lock", "queued", "skipped_budget", "gates_unsafe_probe_stale", "lease_held")


@pytest.mark.parametrize("status", [*SKIPPED, "failed"])
def test_a_run_that_did_nothing_is_never_shown_with_anothers_work(
    ran: Vault, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """RUN2 started while RUN1 had the vault, and never got it (``failed``: it was killed while it waited)."""
    _record(monkeypatch, (ran.git("rev-parse", "HEAD"), "research", "broker"))
    _log(ran, "RUN2", run=(50, 700, status), lock=(51, *([699, "failed"] if status != "failed" else [])))
    _log(ran, "RUN3", run=(60, 800, status if status != "failed" else "skipped_budget"))  # it never asked for the lock
    assert (ran.events()[0].data["mode"], ran.end()["duration_s"], ran.end()["commits"]) == ("research", 100, 1)
    asked = _lines(ran, "RUN2")
    assert len(asked) == 2 and "guess" not in asked[0]
    assert asked[1].startswith(f" run {status.replace('_', ' ')} · 10m50s · 0 connectors · 0 reads · 0 claims")
    assert asked[1].endswith("0 commits")


@pytest.mark.parametrize("got_it", ["lock", "session"])
def test_a_run_counts_from_when_it_got_the_vault(ran: Vault, got_it: str) -> None:
    """RUN2 waited for RUN1, whose commit has a subject that could be RUN2's."""
    _log(ran, "RUN2", run=(50, 300, "ok"), **{got_it: (51 if got_it == "lock" else 150, 150, "ok")})
    ran.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n- Imports do too {CITE}\n")
    ran.commit("research [08:04]: imports", T0 + 200)
    events = ran.events("RUN2")
    assert [(e.t, e.data["subject"]) for e in events if e.kind == "commit"] == [(50.0, "research [08:04]: imports")]
    assert events[-1].data["duration_s"] == 150


@pytest.mark.parametrize("ended", [True, False])
def test_a_run_that_was_queued_and_started_again_is_two_runs(ran: Vault, ended: bool) -> None:
    """``ended``: the first try's log says how it ended (with no end row, it was killed while it waited)."""
    _log(ran, "RUN1", add=False, run=(-900, *([-300, "queued"] if ended else [])), lock=(-899, -301, "failed"))
    _log(ran, "RUN1", run=(0, 100, "ok"), session=(3, 99, "ok"))
    assert (ran.end()["duration_s"], ran.end()["status"], ran.end()["commits"]) == (97, "ok", 1)


def test_a_damaged_log_is_read_as_far_as_it_goes(ran: Vault) -> None:
    log = ran.root / ".scout-logs/run-events.jsonl"
    rows = log.read_text(encoding="utf-8")
    bad = [{"run_id": ["x"]}, {"ts": "never"}, {"step": 5, "event": {}}]
    start = {"ts": _iso(T0), "event": "start", "step": "run"}
    log.write_text("nonsense\n[]\n" + "".join(json.dumps(start | b) + "\n" for b in bad) + rows, encoding="utf-8")
    assert ran.end()["commits"] == 1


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
    path.write_text("".join(calls) + json.dumps({"type": "assistant", "message": {"content": []}}), encoding="utf-8")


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


def _lines(vault: Vault, run_id: str | None = None) -> list[str]:
    from scout.replay.render import layout

    return ["".join(text for text, _ in layout(e)) for e in vault.events(run_id)]


def _last_line(vault: Vault) -> str:
    return _lines(vault)[-1]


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


def _started(uid: str, tool: str = "Agent", *, refused: bool = False, **result: str) -> str:
    """The main session starts a subagent or a workflow."""
    use = {"type": "tool_use", "id": uid, "name": tool, "input": {}}
    got = {"type": "tool_result", "tool_use_id": uid, "content": "ok", "is_error": refused}
    lines = [
        {"type": "assistant", "timestamp": _iso(T0 + 5), "message": {"content": [use]}},
        {"type": "user", "message": {"content": [got]}, "toolUseResult": result or "x"},
    ]
    return "".join(json.dumps(line) + "\n" for line in lines)


def test_the_subagents_of_a_workflow_count(ran: Vault) -> None:
    _logged(ran, "main")
    folder = "/x/main/subagents/workflows/wf_1"
    _session(ran, "main", _call("1", 10), _started("w", "Workflow", runId="wf_1", transcriptDir=folder))
    _session(ran, "main/subagents/workflows/wf_1/agent-b", _call("2", 20))
    _session(ran, "main/subagents/workflows/wf_1/journal")  # not a transcript
    assert _read(ran) == ["PROJ-1", "PROJ-2"] and "· 1 connector · 2 reads ·" in _last_line(ran)


@pytest.mark.parametrize(
    ("started", "beside", "known"),
    [
        (_started("a", agentId="a1"), ("agent-a1.jsonl",), "all"),
        (_started("a", agentId="a1"), (), "some"),
        (_started("a", agentId="a1"), ("agent-a2.jsonl",), "some"),
        (_started("a", "Skill", agentId="a1"), (), "some"),
        (_started("w", "Workflow", transcriptDir="/x/workflows/wf_1/"), (), "some"),
        (_started("a", "Task"), (), "some"),  # it doesn't say which one it started
        (_started("a", refused=True), (), "all"),  # it started none
        (_call("9", 10), ("agent-a1.meta.json",), "some"),
        (_call("9", 10), ("agent-a1.jsonl", "agent-a1.meta.json"), "all"),
        (_call("9", 10), ("agent-a1.jsonl", "workflows/wf_1/agent-b.meta.json"), "some"),
    ],
)
def test_a_missing_subagent_makes_the_reads_at_least(
    ran: Vault, started: str, beside: tuple[str, ...], known: str
) -> None:
    _logged(ran, "main")
    _session(ran, "main", _call("1", 10), started)
    for name in beside:
        _session(ran, f"main/subagents/{name.removesuffix('.jsonl')}")
        if name.endswith(".json"):
            path = next(ran.root.parent.rglob(f"{Path(name).name}.jsonl"))
            path.rename(path.with_suffix(""))
    assert ran.end().get("reads_known", "all") == known
    assert ("at least" in _last_line(ran)) == (known == "some")


@pytest.mark.parametrize("which", ["main", "main/subagents/agent-a"])
@pytest.mark.parametrize("damage", ["empty", "cut", "no answer", "prompt only"])
def test_a_transcript_that_is_not_all_there_makes_the_reads_at_least(ran: Vault, which: str, damage: str) -> None:
    _logged(ran, "main")
    _session(ran, "main", _call("1", 10))
    _session(ran, "main/subagents/agent-a", _call("2", 20))
    assert "reads_known" not in ran.end()
    path = next(p for p in ran.root.parent.rglob(f"{Path(which).name}.jsonl"))
    text = path.read_text(encoding="utf-8")
    prompt = json.dumps({"type": "user", "message": {"content": "go"}}) + "\n"
    left = {"empty": "", "cut": text[:-9], "no answer": text.split("\n")[0] + "\n", "prompt only": prompt}[damage]
    path.write_text(left, encoding="utf-8")
    assert ran.end()["reads_known"] == "some" and "· at least 1 connector · at least " in _last_line(ran)


def test_an_empty_transcript_alone_tells_nothing(ran: Vault) -> None:
    _logged(ran, "main")
    _session(ran, "main")
    next(ran.root.parent.rglob("main.jsonl")).write_text("", encoding="utf-8")
    assert "what it read is unknown" in _last_line(ran)


def test_what_the_owner_did_in_the_session_after_the_run_does_not_count(ran: Vault) -> None:
    _logged(ran, "main")
    _session(ran, "main", _call("1", 10), _call("2", 101))
    assert _read(ran) == ["PROJ-1"]


def test_a_session_logged_the_day_after_it_started_counts(vault: Vault) -> None:
    late = 15 * 3600 + 3500  # 23:58:20
    _log(vault, "RUN1", add=False, run=(late, late + 600, "ok"))
    vault.write(WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n")
    vault.commit("research [23:59]: exports", T0 + late + 60)
    row = {"run_id": "RUN1", "session_id": "main", "tool": "x"}
    vault.write(".scout-logs/connector-calls-2026-12-19.jsonl", json.dumps(row) + "\n")
    _session(vault, "main", _call("1", late + 300))
    assert _read(vault) == ["PROJ-1"]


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
    # Added and done within the run: shown as done, like an item added already done.
    assert [(e.data["change"], e.data["title"]) for e in vault.events() if e.kind == "item"] == [("done", "Call back")]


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
    vault.write("knowledge-base/projects/Hush/orchid.md", "---\nname: Orchid Clinic\n---\n")
    vault.write("knowledge-base/projects/Hush/other.md", "x\n")
    vault.write(WIDGETS, f"# Widgets\n- LEAK the Orchid Clinic called {CITE}\n- Exports stream now {CITE}\n")
    vault.commit("research [08:01]: notes", T0 + 90)
    folder = vault.root / "knowledge-base/projects/Hush"
    (folder / "orchid.md").unlink()
    folder.rename(folder.with_name("x")).rename(folder.with_name("hush"))  # private by the vault's settings
    assert "LEAK" not in vault.replay() and vault.end()["claims"] == 1


@pytest.mark.parametrize("target", ["/nonexistent/scout-config.yaml", "scout-config.yaml"])
def test_a_config_that_cant_be_opened_stops_the_replay(vault: Vault, target: str) -> None:
    _hushed(vault, "knowledge-base/topics/a.md")
    config = vault.root / "scout-config.yaml"
    config.unlink()
    config.symlink_to(target)
    with pytest.raises(ReplayRefused, match="scout-config.yaml can't be read"):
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


# ----- what is left out, and the lists -----


@pytest.mark.parametrize(
    ("rel", "text", "said"),
    [
        ("knowledge-base/projects/hush/hush.md", f"- Quiet work {CITE}\n", True),
        ("knowledge-base/projects/hush/hush.md", "- Nothing cited, so no claim\n", False),
        (WIDGETS, f"# Widgets\n- Zed Quill joins {CITE}\n", True),
        ("knowledge-base/review-queue.md", "### Is Zed Quill in?\n", True),
        (f"action-items/action-items-{DAY}.md", LIST + "\n## Personal\n\n- [ ] [#BBBB] **Dentist** — x\n", True),
        (f"action-items/action-items-{DAY}.md", LIST, False),
        (WIDGETS, f"# Widgets\n- Exports stream now {CITE}\n", False),
    ],
)
def test_the_last_line_says_when_something_is_left_out(vault: Vault, rel: str, text: str, said: bool) -> None:
    vault.write(rel, text)
    vault.commit("research [08:01]: exports", T0 + 90)
    assert _last_line(vault).endswith(" · some left out") == said
    assert vault.end().get("left_out", False) == said


def test_a_run_past_midnight_is_compared_with_the_lists_it_changed(vault: Vault) -> None:
    late = 15 * 3600 + 3000  # 23:50
    _log(vault, "RUN1", add=False, run=(late, late + 1200, "ok"))
    today, tomorrow = (f"action-items/action-items-2026-12-{d}.md" for d in (18, 19))
    vault.write(today, LIST + "- [ ] [#BBBB] **Second** — y\n")
    vault.commit("consolidation [20:00]: list", T0 + 12 * 3600)
    vault.write(today, LIST.replace("[ ]", "[x]") + "- [ ] [#BBBB] **Second** — y\n")
    vault.commit("research [23:55]: done", T0 + late + 300)
    vault.write(
        tomorrow, "# Action Items\n\n## 🟡 To Do\n\n- [ ] [#BBBB] **Second** — y\n- [ ] [#CCCC] **Third** — z\n"
    )
    vault.commit("research [00:05]: new day", T0 + late + 900)
    changes = [(e.data["change"], e.data["title"]) for e in vault.events() if e.kind == "item"]
    assert sorted(changes) == [("done", "Old one"), ("new", "Third")]
    assert vault.end()["items"] == {"new": 1, "done": 1, "moved": 0, "carried": 1}


# ----- saved replays -----


def test_a_slot_the_owner_named_reads_custom_once_saved(ran: Vault) -> None:
    from scout.replay.saved import saved

    _log(ran, "RUN1", "acme-client-prep", run=(0, 100, "ok"), lock=(1, 2, "ok"), session=(3, 99, "ok"))
    assert ran.events()[0].data["mode"] == "acme-client-prep"  # the terminal form
    assert saved(ran.events())[0].data["mode"] == "custom"
    with pytest.raises(LookupError) as listed:
        derive_own_run(ran.root, "NOPE", names=False)
    assert "RUN1" in str(listed.value) and "custom" in str(listed.value) and "acme" not in str(listed.value)
    with pytest.raises(LookupError, match="acme-client-prep"):
        derive_own_run(ran.root, "NOPE")


def test_a_saved_replay_of_a_real_vault_holds_none_of_its_text(vault: Vault) -> None:
    from scout.replay.render import play, to_svg
    from scout.replay.saved import saved

    p = "zq7planted"
    note = f"knowledge-base/projects/{p}folder/{p}note.md"
    vault.write(note, f"# {p}title\n- {p}claim is 5 {CITE}\n")
    vault.write("knowledge-base/review-queue.md", f"# Review queue\n\n### {p}question\n- [contradicted] {p}why\n")
    vault.write(f"action-items/action-items-{DAY}.md", LIST + f"- [ ] [#BBBB] **{p}item** — {p}detail\n")
    vault.commit(f"research [08:01]: {p}subject", T0 + 90)
    _logged(vault, "main")
    _session(
        vault,
        "main",
        _call("1", 10, id=f"{p.upper()}-1"),
        _call("2", 20, "Bash", command=f"gh pr merge 5 --repo {p}org/{p}repo"),
        _call("3", 30, "mcp__claude_ai_Slack__slack_read_channel", channel_id="C0PLANTED1"),
    )
    events = vault.events()
    shown = "\n".join(to_lines(events))
    for planted in ("claim", "question", "item", "subject", "folder", "org/"):
        assert p + planted in shown, planted  # the terminal form shows them
    out = io.StringIO()
    play(saved(events), seconds=0.0, out=out, color=False, width=None, sleep=lambda _: None)
    for text in ("\n".join(to_lines(saved(events))), to_svg(saved(events)), out.getvalue()):
        assert p not in text.lower() and "PLANTED" not in text
    assert [e.kind for e in saved(events)] == [e.kind for e in events]
