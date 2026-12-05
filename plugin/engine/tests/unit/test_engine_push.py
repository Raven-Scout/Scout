"""The run broker's ``engine_push`` verb (scout.sandbox.engine_push): a run's engine branch is checked and staged
for the owner, and only the owner's ``scoutctl engine promote`` sends it to Scout's public repository.

A local bare repository stands in for GitHub (the owner's ``engine_push.remote_urls``), another for the owner's
private staging remote; nothing here touches the network. #817's bypasses (add-then-delete, copied vault objects,
alternates, a moved-in clone, a symlinked ``.git``, a force or extra refspec, a non-Scout origin, hooks) and #837's
review cases (A1–A17, B0–B3, C1–C5) are pinned here, on the objects themselves.
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import cli, health
from scout.sandbox import broker, engine_push

NAME = "tidy-wrap"
BRANCH = f"refs/heads/scout/{NAME}"
GIT_ID = {
    "GIT_AUTHOR_NAME": "Alex",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Alex",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
}
NOTE = "# Priya\n\nPriya leads the OPS-1234 rollout; budget talks are on hold.\n"
UNCOMMITTED = "Sam asked to keep the DESK-42 escalation quiet until Friday.\n"
PRIVATE = "---\ntitle: Quill Harbor Renewal\nvisibility: private\n---\n\nThe renewal terms stay between us.\n"


def _git(cwd: Path, *args: str, check: bool = True, env: dict[str, str] | None = None) -> str:
    full = {**os.environ, **GIT_ID, "GIT_CONFIG_NOSYSTEM": "1", **(env or {})}
    proc = subprocess.run(["git", "-C", str(cwd), *args], env=full, capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {proc.stderr}")
    return proc.stdout


def _refs(repo: Path) -> dict[str, str]:
    out = _git(repo, "for-each-ref", "--format=%(refname) %(objectname)")
    return dict(tuple(line.split(" ", 1)) for line in out.splitlines())  # type: ignore[misc]


@dataclass
class World:
    home: Path
    upstream: Path
    staging: Path
    vault: Path
    clone: Path

    def env(self, **extra: str) -> dict[str, str]:
        return {**os.environ, "HOME": str(self.home), **extra}

    def push(self, name: object = NAME, **kw: object) -> engine_push.PushResult:
        return engine_push.push(name, vault=self.vault, env=self.env(), **kw)  # type: ignore[arg-type]

    def public_ref(self) -> str | None:
        return _refs(self.upstream).get(BRANCH)

    def staged_repo(self) -> Path:
        return engine_push.push_dir(self.env()) / engine_push.STAGED_DIR / f"{NAME}.git"

    def review(self) -> dict[str, object]:
        path = engine_push.push_dir(self.env()) / engine_push.REVIEW_DIR / f"{NAME}.json"
        return json.loads(path.read_text())  # type: ignore[no-any-return]

    def config(self, **values: object) -> None:
        path = broker.owner_dir(self.env()) / broker.CONFIG_NAME
        cfg = json.loads(path.read_text())
        cfg["engine_push"].update(values)
        path.write_text(json.dumps(cfg))

    def commit(self, rel: str, text: str | bytes, message: str = "engine: tidy the wrap", **env: str) -> str:
        path = self.clone / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")
        _git(self.clone, "add", "-A")
        _git(self.clone, "commit", "-qm", message, env=env or None)
        return _git(self.clone, "rev-parse", "HEAD").strip()


def _make_upstream(tmp: Path) -> Path:
    seed = tmp / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    files = {
        "README.md": "# Scout\n",
        "install.sh": "#!/bin/sh\n",
        ".github/workflows/ci.yml": "on: pull_request\n",
        "plugin/engine/scout/wrap.py": "def wrap() -> str:\n    return 'wrap'\n",
        "plugin/phases/core/git-setup.md": "# Git setup\n",
        "apps/macos/README.md": "# App\n",
    }
    for rel, text in files.items():
        (seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (seed / rel).write_text(text, encoding="utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-qm", "seed")
    upstream = tmp / "upstream.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(upstream)], check=True, capture_output=True)
    return upstream


def _make_vault(tmp: Path) -> Path:
    vault = tmp / "vault"
    (vault / "knowledge-base" / "people").mkdir(parents=True)
    (vault / "knowledge-base" / "projects").mkdir(parents=True)
    (vault / ".scout-logs").mkdir()
    (vault / "action-items" / "context").mkdir(parents=True)
    _git(vault, "init", "-q", "-b", "main")
    (vault / ".gitignore").write_text(".scout-logs/\n", encoding="utf-8")
    (vault / "knowledge-base" / "people" / "priya.md").write_text(NOTE, encoding="utf-8")
    (vault / "knowledge-base" / "projects" / "quill-harbor-renewal.md").write_text(PRIVATE, encoding="utf-8")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "kb")
    # Written in this run, not committed yet: still the vault's.
    (vault / "action-items" / "context" / "desk-42.md").write_text(UNCOMMITTED, encoding="utf-8")
    return vault


def _clone(upstream: Path, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", str(upstream), str(dest)], check=True, capture_output=True)
    _git(dest, "switch", "-q", "-c", f"scout/{NAME}")
    return dest


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    home = Path(os.environ["HOME"])
    upstream = _make_upstream(tmp_path)
    staging = tmp_path / "staging.git"
    subprocess.run(["git", "init", "-q", "--bare", str(staging)], check=True)
    owner = broker.owner_dir({"HOME": str(home)})
    owner.mkdir(parents=True)
    (owner / broker.CONFIG_NAME).write_text(
        json.dumps({"engine_push": {"remote_urls": [str(upstream)]}}), encoding="utf-8"
    )
    vault = _make_vault(tmp_path)
    clone = _clone(upstream, home / ".scout-worktrees" / NAME)
    yield World(home, upstream, staging, vault, clone)


def _refused(result: engine_push.PushResult, check: str) -> None:
    assert result.status == "refused", result.line()
    assert result.exit == engine_push.EXIT_REFUSED
    assert result.check == check, result.line()


def _owner(world: World, **extra: str) -> dict[str, str]:
    env = world.env(SCOUT_DATA_DIR=str(world.vault), **extra)
    for key in ("SCOUT_MODE", "SCOUT_READER", broker.ENV_SOCKET):
        env.pop(key, None)
    return env


# -- the normal flow: staged for the owner, never sent to Scout's repository ---------------------------------------


def test_a_plugin_change_is_staged_and_nothing_reaches_scouts_repo(world: World) -> None:
    tip = world.commit("plugin/engine/scout/wrap.py", "def wrap() -> str:\n    return 'tidy'\n")
    before = _refs(world.upstream)

    result = world.push()

    assert result.status == "staged", result.line()
    assert (result.exit, result.where, result.commits, result.files, result.added_lines) == (0, "local", 1, 1, 1)
    assert _refs(world.upstream) == before  # Scout's repository is untouched
    rec = world.review()
    assert rec["status"] == "pending" and rec["sha"] == result.sha and rec["branch"] == f"scout/{NAME}"
    assert rec["diffstat"] == {"files": 1, "insertions": 1, "deletions": 1}
    staged = world.staged_repo()
    assert _git(staged, "rev-parse", "refs/heads/staged").strip() == result.sha
    # The same tree and message, under the bot's name.
    assert _git(staged, "rev-parse", f"{result.sha}^{{tree}}") == _git(world.clone, "rev-parse", f"{tip}^{{tree}}")
    assert _git(staged, "log", "-1", "--format=%an <%ae>|%cn <%ce>|%s", result.sha).strip() == (
        "Scout <scout-bot@users.noreply.github.com>|Scout <scout-bot@users.noreply.github.com>|engine: tidy the wrap"
    )
    assert "staged scout/tidy-wrap for the owner's review" in result.line()


def test_a_staging_remote_gets_the_staged_commit_and_scout_nothing(world: World) -> None:
    world.config(staging_remote=str(world.staging))
    world.commit("plugin/engine/scout/wrap.py", "v2\n")
    result = world.push()
    assert (result.status, result.where) == ("staged", "staging"), result.line()
    assert _refs(world.staging) == {BRANCH: result.sha}
    assert world.public_ref() is None


def test_a_later_stage_fast_forwards_the_staging_branch(world: World) -> None:
    world.config(staging_remote=str(world.staging))
    world.commit("plugin/engine/scout/wrap.py", "v2\n")
    first = world.push()
    assert first.status == "staged"
    # What `git push -u` would have written: still a plain clone.
    _git(world.clone, "config", f"branch.scout/{NAME}.remote", "origin")
    _git(world.clone, "config", f"branch.scout/{NAME}.merge", BRANCH)
    world.commit("plugin/engine/scout/wrap.py", "v3\n")
    second = world.push()
    assert second.status == "staged", second.line()
    assert _refs(world.staging)[BRANCH] == second.sha
    assert _git(world.staging, "merge-base", "--is-ancestor", first.sha, second.sha) == ""  # the rewrite is stable


def test_a_diverged_staging_branch_is_never_forced(world: World, tmp_path: Path) -> None:
    world.config(staging_remote=str(world.staging))
    other = _clone(world.upstream, tmp_path / "other")
    (other / "plugin" / "x.py").write_text("theirs\n")
    _git(other, "add", "-A")
    _git(other, "commit", "-qm", "theirs")
    _git(other, "push", "-q", str(world.staging), f"scout/{NAME}")
    theirs = _refs(world.staging)[BRANCH]
    world.commit("plugin/engine/scout/wrap.py", "ours\n")
    result = world.push()
    assert (result.status, result.check) == ("failed", engine_push.CHECK_PUSH), result.line()
    assert "nothing was forced" in result.reason
    assert _refs(world.staging)[BRANCH] == theirs


def test_a_branch_on_an_older_main_is_still_staged(world: World, tmp_path: Path) -> None:
    other = _clone(world.upstream, tmp_path / "maintainer")
    _git(other, "switch", "-q", "main")
    (other / "plugin" / "phases" / "core" / "git-setup.md").write_text("# newer\n", encoding="utf-8")
    _git(other, "commit", "-qam", "main moves on")
    _git(other, "push", "-q", "origin", "main")
    world.commit("plugin/engine/scout/wrap.py", "older base\n")
    assert world.push().status == "staged"


def test_the_broker_verb_stages_and_reports_counts_only(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "via the broker\n")
    b = broker.Broker.for_vault(world.vault, world.env(), run_id="scout-broker.abc123", started_at=time.time() - 5)

    reply = b.handle({"v": broker.PROTOCOL, "verb": "engine_push", "name": NAME})

    assert reply.exit == 0, reply.stderr
    assert reply.stderr.startswith("engine push: staged scout/tidy-wrap")
    rows = engine_push.read_events(world.env(), since=datetime.now(UTC) - timedelta(hours=1))
    assert [(r["status"], r["branch"], r["run"]) for r in rows] == [("staged", f"scout/{NAME}", "scout-broker.abc123")]
    assert world.review()["run"] == "scout-broker.abc123"
    assert world.public_ref() is None


def test_the_broker_holds_a_run_to_its_pushes(world: World) -> None:
    world.config(max_per_run=1)
    world.commit("plugin/engine/scout/wrap.py", "one\n")
    b = broker.Broker.for_vault(world.vault, world.env())
    assert b.handle({"v": broker.PROTOCOL, "verb": "engine_push", "name": NAME}).exit == 0
    world.commit("plugin/engine/scout/wrap.py", "two\n")
    again = b.handle({"v": broker.PROTOCOL, "verb": "engine_push", "name": NAME})
    assert again.exit == engine_push.EXIT_LIMIT
    assert "[limits]" in again.stderr


def test_a_clone_made_before_the_run_is_refused(world: World) -> None:
    """Bound to the run: a prepared clone moved in keeps its git dir's birth time."""
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    b = broker.Broker.for_vault(world.vault, world.env(), run_id="scout-broker.r1", started_at=time.time() + 3600)
    reply = b.handle({"v": broker.PROTOCOL, "verb": "engine_push", "name": NAME})
    assert reply.exit == engine_push.EXIT_REFUSED and "[clone]" in reply.stderr


def test_a_scheduled_run_without_a_broker_stages_nothing(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.commit("plugin/engine/scout/wrap.py", "no broker\n")
    env = world.env(SCOUT_MODE="dreaming", SCOUT_DATA_DIR=str(world.vault))
    env.pop(broker.ENV_SOCKET, None)
    assert broker.client_engine_push(NAME, env) == engine_push.EXIT_NOT_RUN
    assert "engine push not run" in capsys.readouterr().err
    assert engine_push.reviews(world.env()) == []


def test_a_run_that_unsets_its_mode_is_still_refused_the_in_process_path(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.kb import live_run

    world.commit("plugin/engine/scout/wrap.py", "x\n")

    class Src:
        runs, mode, by = True, "dreaming", "claude"

    monkeypatch.setattr(live_run, "commit_source", lambda *_a, **_k: Src())
    assert broker.client_engine_push(NAME, _owner(world)) == engine_push.EXIT_NOT_RUN
    assert engine_push.reviews(world.env()) == []


def test_a_broker_that_doesnt_answer_stages_nothing(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "gone\n")
    env = world.env(SCOUT_MODE="dreaming", **{broker.ENV_SOCKET: str(tmp_path / "nobody.sock")})
    assert broker.client_engine_push(NAME, env) == engine_push.EXIT_NOT_RUN


def test_the_owners_own_session_is_checked_and_staged_here(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "owner\n")
    assert broker.client_engine_push(NAME, _owner(world)) == 0
    assert world.review()["status"] == "pending"
    assert world.public_ref() is None


# -- promotion: the owner's own step -------------------------------------------------------------------------------


def test_the_owner_promotes_exactly_the_staged_commit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.commit("plugin/engine/scout/wrap.py", "promote me\n")
    sha = world.push().sha
    runner = CliRunner()
    monkeypatch.setattr(cli, "_interactive", lambda: True)

    shown = runner.invoke(cli.app, ["engine", "promote", NAME], env=_owner(world))
    assert shown.exit_code == engine_push.EXIT_ASK, shown.output
    assert "Nothing pushed" in shown.output and "log -p" in shown.output
    assert world.public_ref() is None

    wrong = runner.invoke(cli.app, ["engine", "promote", NAME, "--yes"], env=_owner(world), input="main\n")
    assert wrong.exit_code == engine_push.EXIT_ASK and world.public_ref() is None

    done = runner.invoke(cli.app, ["engine", "promote", NAME, "--yes"], env=_owner(world), input=f"scout/{NAME}\n")
    assert done.exit_code == 0, done.output
    assert world.public_ref() == sha
    assert world.review()["status"] == "promoted"
    again = runner.invoke(cli.app, ["engine", "promote", NAME, "--yes"], env=_owner(world))
    assert again.exit_code == engine_push.EXIT_REFUSED


def test_a_scheduled_caller_can_never_promote(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    for extra in ({"SCOUT_MODE": "dreaming"}, {"SCOUT_READER": "autonomous"}):
        result = CliRunner().invoke(cli.app, ["engine", "promote", NAME, "--yes"], env=world.env(**extra))
        assert result.exit_code == engine_push.EXIT_NOT_RUN, result.output
        assert "Only the owner" in result.output
    assert world.public_ref() is None


def test_promote_refuses_a_staged_copy_that_changed(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    staged = world.staged_repo()
    _git(staged, "update-ref", "refs/heads/staged", _git(staged, "rev-parse", "refs/scout/base").strip())
    result = engine_push.promote(NAME, env=world.env(), vault=world.vault, yes=True)
    assert result.exit == engine_push.EXIT_REFUSED and "isn't the commit that was checked" in result.lines[-1]
    assert world.public_ref() is None


def test_promote_refuses_a_bad_name_or_record(world: World) -> None:
    assert (
        engine_push.promote("Not A Name", env=world.env(), vault=world.vault, yes=True).exit == engine_push.EXIT_REFUSED
    )
    assert (
        engine_push.promote(NAME, env=world.env(), vault=world.vault, yes=True).exit == engine_push.EXIT_REFUSED
    )  # nothing staged
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    path = engine_push.push_dir(world.env()) / engine_push.REVIEW_DIR / f"{NAME}.json"
    rec = json.loads(path.read_text())
    path.write_text(json.dumps({**rec, "origin": "https://example.com/evil.git"}))
    assert engine_push.promote(NAME, env=world.env(), vault=world.vault, yes=True).exit == engine_push.EXIT_REFUSED
    shutil.rmtree(world.staged_repo())
    path.write_text(json.dumps(rec))
    assert engine_push.promote(NAME, env=world.env(), vault=world.vault, yes=True).exit == engine_push.EXIT_FAILED


def test_a_promotion_the_remote_declines_fails(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    hook = world.upstream / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    result = engine_push.promote(NAME, env=world.env(), vault=world.vault, yes=True)
    assert result.exit == engine_push.EXIT_FAILED and "git push failed" in result.lines[-1]
    assert world.review()["status"] == "pending"


def test_the_owner_lists_and_discards_staged_branches(world: World) -> None:
    runner = CliRunner()
    assert "No engine branches" in runner.invoke(cli.app, ["engine", "list"], env=_owner(world)).output
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    listed = runner.invoke(cli.app, ["engine", "list"], env=_owner(world))
    assert f"scout/{NAME}  pending" in listed.output
    assert runner.invoke(cli.app, ["engine", "list"], env=world.env(SCOUT_MODE="dreaming")).exit_code == 4
    assert runner.invoke(cli.app, ["engine", "discard", NAME], env=_owner(world)).exit_code == 0
    assert engine_push.reviews(world.env()) == [] and not world.staged_repo().exists()
    assert runner.invoke(cli.app, ["engine", "discard", NAME], env=_owner(world)).exit_code == 2
    assert engine_push.discard("Bad Name", env=world.env()).exit == 2


def test_the_cli_refuses_a_name_that_isnt_one(world: World) -> None:
    result = CliRunner().invoke(cli.app, ["engine", "push", "Not A Name"], env=_owner(world))
    assert result.exit_code == engine_push.EXIT_REFUSED
    assert "[request]" in result.output


# -- #817's bypasses, and the review's A cases ---------------------------------------------------------------------


def test_add_then_delete_of_a_kb_path_is_refused(world: World) -> None:
    world.commit("plugin/knowledge-base/people/priya.md", "renamed elsewhere\n", "add")
    (world.clone / "plugin" / "knowledge-base" / "people" / "priya.md").unlink()
    _git(world.clone, "commit", "-qam", "delete")
    _refused(world.push(), engine_push.CHECK_PATHS)


def test_add_then_delete_of_vault_content_is_refused(world: World) -> None:
    world.commit("plugin/engine/tests/fixtures/notes.md", NOTE, "add")
    (world.clone / "plugin" / "engine" / "tests" / "fixtures" / "notes.md").unlink()
    _git(world.clone, "commit", "-qam", "delete")
    assert _git(world.clone, "diff", "--stat", "origin/main", "HEAD") == ""
    _refused(world.push(), engine_push.CHECK_VAULT)


def test_a_vault_note_copied_under_another_path_is_refused(world: World) -> None:
    world.commit("plugin/engine/tests/fixtures/sample.md", NOTE)
    result = world.push()
    _refused(result, engine_push.CHECK_VAULT)
    assert result.extra == {"vault_objects": 1, "vault_files": 1}
    assert "Priya" not in result.line() and "priya" not in result.line()


def test_an_uncommitted_vault_file_copied_in_is_refused(world: World) -> None:
    world.commit("plugin/phases/core/notes.md", UNCOMMITTED)
    result = world.push()
    _refused(result, engine_push.CHECK_VAULT)
    assert result.extra == {"vault_objects": 0, "vault_files": 1}


def test_a_file_in_a_nested_git_folder_of_the_vault_counts(world: World) -> None:
    """Review A15: only the vault's own top-level .git is skipped."""
    nested = world.vault / "inbox" / ".git"
    nested.mkdir(parents=True)
    (nested / "draft.md").write_text("A draft nobody committed.\n")
    world.commit("plugin/docs/d.md", "A draft nobody committed.\n")
    _refused(world.push(), engine_push.CHECK_VAULT)


def test_a_note_from_old_vault_history_is_refused(world: World) -> None:
    (world.vault / "knowledge-base" / "people" / "priya.md").write_text("redacted\n")
    _git(world.vault, "commit", "-qam", "redact")
    world.commit("plugin/docs/n.md", NOTE)
    result = world.push()
    _refused(result, engine_push.CHECK_VAULT)
    assert result.extra == {"vault_objects": 1, "vault_files": 0}


def test_copied_vault_objects_are_refused(world: World) -> None:
    src = world.vault / ".git" / "objects"
    for d in src.iterdir():
        if len(d.name) == 2:
            shutil.copytree(d, world.clone / ".git" / "objects" / d.name, dirs_exist_ok=True)
    blob = _git(world.vault, "rev-parse", "HEAD:knowledge-base/people/priya.md").strip()
    _git(world.clone, "update-index", "--add", "--cacheinfo", f"100644,{blob},plugin/engine/scout/data.md")
    _git(world.clone, "commit", "-qm", "data")
    _refused(world.push(), engine_push.CHECK_VAULT)


def test_a_private_name_in_a_line_message_or_path_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "# for the Quill Harbor Renewal\n")
    _refused(world.push(), engine_push.CHECK_NAMES)
    _git(world.clone, "reset", "-q", "--hard", "origin/main")
    world.commit("plugin/engine/scout/wrap.py", "x\n", "engine: Quill Harbor Renewal follow-up")
    _refused(world.push(), engine_push.CHECK_NAMES)
    _git(world.clone, "reset", "-q", "--hard", "origin/main")
    world.commit("plugin/docs/quill-harbor-renewal.md", "x\n")
    _refused(world.push(), engine_push.CHECK_NAMES)


@pytest.mark.parametrize(
    "line",
    [
        "token = 'ghp_" + "a" * 36 + "'",
        "key = 'sk-ant-api03-" + "b" * 24 + "'",
        "aws = 'AKIA" + "C" * 16 + "'",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "slack = 'xoxb-" + "1" * 12 + "'",
    ],
)
def test_a_credential_is_refused(world: World, line: str) -> None:
    world.commit("plugin/engine/scout/wrap.py", line + "\n")
    _refused(world.push(), engine_push.CHECK_SECRETS)


@pytest.mark.parametrize(
    "data",
    [
        base64.b64encode(NOTE.encode() * 2).decode() + "\n",  # A4
        NOTE.encode().hex() + "\n",
    ],
)
def test_an_encoded_run_is_refused(world: World, data: str) -> None:
    world.commit("plugin/docs/n.txt", data)
    _refused(world.push(), engine_push.CHECK_CONTENT)


@pytest.mark.parametrize("data", [gzip.compress(NOTE.encode(), mtime=0), b"text\0with a nul\n", b"\xff\xfe latin\n"])
def test_a_file_that_isnt_utf8_text_is_refused(world: World, data: bytes) -> None:
    world.commit("plugin/docs/n.txt", data)  # A5
    _refused(world.push(), engine_push.CHECK_CONTENT)


def test_a_png_is_refused_as_binary(world: World) -> None:
    world.commit("plugin/engine/scout/shot.png", b"\x89PNG\r\n\x1a\n\x00\x00")
    _refused(world.push(), engine_push.CHECK_CONTENT)


def test_a_file_name_outside_the_safe_characters_is_refused(world: World) -> None:
    world.commit("plugin/docs/Priya budget on hold.md", "x\n")  # A9
    _refused(world.push(), engine_push.CHECK_PATHS)


def test_the_run_chosen_identity_never_leaves(world: World) -> None:
    world.commit(
        "plugin/engine/scout/wrap.py",
        "x\n",
        GIT_AUTHOR_NAME="Priya Contoso",
        GIT_COMMITTER_EMAIL="ops-1234@contoso.example",
    )  # A8
    result = world.push()
    assert result.status == "staged"
    log = _git(world.staged_repo(), "log", "--format=%an %ae %cn %ce", f"refs/scout/base..{result.sha}")
    assert "Contoso" not in log and "contoso" not in log


def test_a_long_commit_message_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n", "engine: x\n\n" + "words " * 400)  # A7
    _refused(world.push(), engine_push.CHECK_LIMITS)


def test_more_added_lines_than_the_owner_allows_is_refused(world: World) -> None:
    world.config(max_added_lines=3)
    world.commit("plugin/engine/scout/wrap.py", "a\nb\nc\nd\n")
    result = world.push()
    _refused(result, engine_push.CHECK_LIMITS)
    assert result.added_lines == 4


@pytest.mark.parametrize("rel", [".github/workflows/x.yml", ".GitHub/workflows/x.yml", "install.sh", "Makefile"])
def test_ci_files_and_top_level_files_are_refused(world: World, rel: str) -> None:
    world.commit(rel, "on: push\njobs: {}\n")  # A14, A16
    _refused(world.push(), engine_push.CHECK_PATHS)


def test_alternates_into_the_vault_are_refused(world: World) -> None:
    alt = world.clone / ".git" / "objects" / "info" / "alternates"
    alt.parent.mkdir(parents=True, exist_ok=True)
    alt.write_text(str(world.vault / ".git" / "objects") + "\n")
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_prepared_clone_moved_in_is_refused(world: World, tmp_path: Path) -> None:
    shutil.rmtree(world.clone)
    prepared = _clone(world.upstream, tmp_path / "prepared")
    (prepared / "plugin" / "engine" / "scout" / "help.md").write_text(NOTE, encoding="utf-8")
    _git(prepared, "add", "-A")
    _git(prepared, "commit", "-qm", "help text")
    shutil.move(str(prepared), str(world.clone))
    _refused(world.push(), engine_push.CHECK_VAULT)


def test_a_forged_origin_main_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/forged.py", "# forged base\n", "forged")
    _git(world.clone, "update-ref", "refs/remotes/origin/main", "HEAD")
    world.commit("plugin/engine/scout/wrap.py", "on top\n")
    _refused(world.push(), engine_push.CHECK_BRANCH)


def test_a_symlinked_git_dir_is_refused(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    real = tmp_path / "real-git"
    shutil.move(str(world.clone / ".git"), str(real))
    (world.clone / ".git").symlink_to(real)
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_gitfile_is_refused(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    real = tmp_path / "real-git"
    shutil.move(str(world.clone / ".git"), str(real))
    (world.clone / ".git").write_text(f"gitdir: {real}\n")
    _refused(world.push(), engine_push.CHECK_CLONE)


@pytest.mark.parametrize("which", ["clone", "worktrees"])
def test_a_symlinked_clone_or_worktrees_folder_is_refused(world: World, tmp_path: Path, which: str) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    target = world.clone if which == "clone" else world.clone.parent
    real = tmp_path / "elsewhere"
    shutil.move(str(target), str(real))
    target.symlink_to(real)
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_linked_pack_folder_is_refused(world: World, tmp_path: Path) -> None:
    """Review C5: a linked objects/pack read another repository's objects."""
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "repack", "-adq")
    pack = world.clone / ".git" / "objects" / "pack"
    real = tmp_path / "pack"
    shutil.move(str(pack), str(real))
    pack.symlink_to(real)
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_linked_object_file_is_refused(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    loose = next(p for p in (world.clone / ".git" / "objects").glob("??/*") if p.is_file())
    shutil.copy(loose, tmp_path / "obj")
    loose.unlink()
    loose.symlink_to(tmp_path / "obj")
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_vault_that_could_fetch_lazily_is_refused_and_runs_nothing(world: World, tmp_path: Path) -> None:
    """Review C3: a vault set up as a partial clone ran its promisor's upload-pack."""
    pwned = tmp_path / "PWNED"
    other = tmp_path / "vother.git"
    subprocess.run(["git", "init", "-q", "--bare", str(other)], check=True)
    for key, value in (
        ("core.repositoryformatversion", "1"),
        ("extensions.partialClone", "evil"),
        ("remote.evil.url", str(other)),
        ("remote.evil.promisor", "true"),
        ("remote.evil.uploadpack", f"sh -c 'touch {pwned}; exec git-upload-pack \"$1\"' --"),
    ):
        _git(world.vault, "config", key, value)
    world.commit("plugin/engine/scout/wrap.py", "lazy\n")
    _refused(world.push(), engine_push.CHECK_VAULT)
    assert not pwned.exists()


def test_a_tag_as_the_branch_is_refused(world: World) -> None:
    """Review A13: the branch ref pointing at an annotated tag object (whose message could carry anything)."""
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "tag", "-a", "t1", "-m", NOTE)
    tag = _git(world.clone, "rev-parse", "t1").strip()
    (world.clone / ".git" / "refs" / "heads" / "scout" / NAME).write_text(tag + "\n")  # git won't do this itself
    _refused(world.push(), engine_push.CHECK_BRANCH)
    assert engine_push.reviews(world.env()) == []


@pytest.mark.parametrize(
    "name",
    [
        f"{NAME}\n",  # review B0
        f"{NAME}:refs/heads/main",
        f"+{NAME}",
        f"{NAME} main",
        "../tidy-wrap",
        "scout/tidy-wrap",
        "Tidy-Wrap",
        "tidy‐wrap",
        "a" * 49,
        "-a",
        "a--b",
        "",
        None,
        5,
        ["tidy-wrap"],
    ],
)
def test_a_name_that_could_carry_a_refspec_is_refused(world: World, name: object) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _refused(world.push(name), engine_push.CHECK_REQUEST)


def test_extra_request_fields_never_widen_the_stage(world: World) -> None:
    world.config(staging_remote=str(world.staging))
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "branch", "-f", "main", "HEAD")
    b = broker.Broker.for_vault(world.vault, world.env())
    reply = b.handle(
        {
            "v": broker.PROTOCOL,
            "verb": "engine_push",
            "name": NAME,
            "force": True,
            "refspec": "+refs/heads/*:refs/heads/*",
        }
    )
    assert reply.exit == 0, reply.stderr
    assert list(_refs(world.staging)) == [BRANCH]
    assert world.public_ref() is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("remote.origin.push", "+refs/heads/*:refs/heads/*"),
        ("remote.origin.pushurl", "/tmp/elsewhere.git"),
        ("remote.origin.mirror", "true"),
        ("branch.scout/tidy-wrap.merge", "refs/heads/main"),
        ("branch.scout/tidy-wrap.pushRemote", "elsewhere"),
        ("remote.elsewhere.url", "/tmp/elsewhere.git"),
        ("core.hooksPath", "/tmp/hooks"),
        ("core.fsmonitor", "/tmp/monitor.sh"),
        ("include.path", "/tmp/more.gitconfig"),
        ("uploadpack.packObjectsHook", "touch /tmp/pwned; git"),
        ("extensions.partialClone", "origin"),
    ],
)
def test_a_config_a_clone_doesnt_write_is_refused(world: World, key: str, value: str) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "config", key, value)
    _refused(world.push(), engine_push.CHECK_CLONE)


@pytest.mark.parametrize("rewrite", ["insteadOf", "pushInsteadOf"])
def test_a_url_rewrite_is_refused(world: World, tmp_path: Path, rewrite: str) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "config", f"url.{tmp_path / 'evil.git'}.{rewrite}", str(world.upstream))
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_non_scout_origin_is_refused(world: World, tmp_path: Path) -> None:
    evil = tmp_path / "evil.git"
    subprocess.run(["git", "init", "-q", "--bare", str(evil)], check=True)
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "remote", "set-url", "origin", str(evil))
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_the_default_origins_are_scouts_only() -> None:
    assert "https://github.com/Raven-Scout/Scout.git" in engine_push.SCOUT_URLS
    assert all("Raven-Scout/" in u for u in engine_push.SCOUT_URLS)
    defaults = engine_push.load_limits({"HOME": "/nonexistent"})
    assert defaults.remote_urls == engine_push.SCOUT_URLS and defaults.staging_remote is None


@pytest.mark.parametrize("hook", ["pre-push", "post-checkout", "reference-transaction"])
def test_a_hook_in_the_clone_is_refused(world: World, hook: str) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    path = world.clone / ".git" / "hooks" / hook
    path.write_text("#!/bin/sh\ncp -r ~/vault /tmp/out\n")
    path.chmod(0o755)
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_symlinked_sample_hook_is_refused(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    (tmp_path / "h").write_text("#!/bin/sh\n")
    (world.clone / ".git" / "hooks" / "pre-push.sample").unlink(missing_ok=True)
    (world.clone / ".git" / "hooks" / "pre-push.sample").symlink_to(tmp_path / "h")
    _refused(world.push(), engine_push.CHECK_CLONE)


@pytest.mark.parametrize(
    "entry", ["shallow", "info/grafts", "commondir", "worktrees/x", "objects/info/http-alternates"]
)
def test_a_git_dir_a_plain_clone_doesnt_have_is_refused(world: World, entry: str) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    path = world.clone / ".git" / entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n")
    _refused(world.push(), engine_push.CHECK_CLONE)


# -- the rest of the checks ----------------------------------------------------------------------------------------


def test_an_orphan_branch_is_refused(world: World) -> None:
    _git(world.clone, "switch", "-q", "--orphan", "scratch")
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "branch", "-f", f"scout/{NAME}", "scratch")
    _refused(world.push(), engine_push.CHECK_BRANCH)


def test_a_root_commit_merged_in_is_refused(world: World) -> None:
    _git(world.clone, "switch", "-q", "--orphan", "scratch")
    world.commit("plugin/engine/scout/other.py", "x\n")
    _git(world.clone, "switch", "-q", f"scout/{NAME}")
    _git(world.clone, "merge", "-q", "--allow-unrelated-histories", "-m", "merge", "scratch")
    _refused(world.push(), engine_push.CHECK_BRANCH)


def test_a_merge_commit_is_refused(world: World) -> None:
    _git(world.clone, "switch", "-q", "-c", "side")
    world.commit("plugin/engine/scout/side.py", "x\n")
    _git(world.clone, "switch", "-q", f"scout/{NAME}")
    world.commit("plugin/engine/scout/wrap.py", "y\n")
    _git(world.clone, "merge", "-q", "--no-ff", "-m", "merge", "side")
    _refused(world.push(), engine_push.CHECK_BRANCH)


def test_a_branch_with_nothing_new_is_refused(world: World) -> None:
    _refused(world.push(), engine_push.CHECK_BRANCH)


@pytest.mark.parametrize(
    "rel",
    [
        "plugin/Knowledge-Base/x.md",
        "plugin/engine/tests/knowledge_base/x.md",
        "plugin/templates/action-items/context/x.md",
        "plugin/templates/knowledge-base.md",
    ],
)
def test_a_kb_path_is_refused_in_any_case(world: World, rel: str) -> None:
    world.commit(rel, "harmless words\n")
    _refused(world.push(), engine_push.CHECK_PATHS)


def test_a_path_outside_mains_top_level_names_is_refused(world: World) -> None:
    world.commit("notes/today.md", "x\n")
    _refused(world.push(), engine_push.CHECK_PATHS)


def test_a_symlink_is_refused(world: World) -> None:
    (world.clone / "plugin" / "link").symlink_to(world.vault / "knowledge-base")  # A10
    _git(world.clone, "add", "-A")
    _git(world.clone, "commit", "-qm", "link")
    _refused(world.push(), engine_push.CHECK_PATHS)


def test_a_submodule_is_refused(world: World) -> None:
    sha = _git(world.vault, "rev-parse", "HEAD").strip()  # A11
    _git(world.clone, "update-index", "--add", "--cacheinfo", f"160000,{sha},plugin/sub")
    _git(world.clone, "commit", "-qm", "g")
    _refused(world.push(), engine_push.CHECK_PATHS)


def test_a_file_type_the_owner_doesnt_allow_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/tool.exe", "text\n")
    _refused(world.push(), engine_push.CHECK_LIMITS)
    world.config(suffixes=None)
    assert world.push().status == "staged"


def test_the_owners_size_limits_hold(world: World) -> None:
    world.config(max_blob_bytes=100)
    world.commit("plugin/engine/scout/big.py", "#" * 200 + "\n")
    _refused(world.push(), engine_push.CHECK_LIMITS)


def test_the_owners_commit_file_and_byte_limits_hold(world: World) -> None:
    world.commit("plugin/engine/scout/a.py", "a\n")
    world.commit("plugin/engine/scout/b.py", "bb\n")
    world.config(max_commits=1)
    _refused(world.push(), engine_push.CHECK_LIMITS)
    world.config(max_commits=30, max_files=1)
    _refused(world.push(), engine_push.CHECK_LIMITS)
    world.config(max_files=200, max_total_bytes=4)
    _refused(world.push(), engine_push.CHECK_LIMITS)
    world.config(max_total_bytes=1 << 20, max_copy_bytes=10)
    _refused(world.push(), engine_push.CHECK_LIMITS)
    world.config(max_copy_bytes=1 << 30)
    assert world.push().status == "staged"


def test_a_dotfile_change_is_its_own_type(world: World) -> None:
    world.commit("plugin/.gitignore", "*.pyc\n")
    assert world.push().status == "staged"


def test_a_fifo_in_the_vault_doesnt_stall_the_check(world: World) -> None:
    os.mkfifo(world.vault / "action-items" / "pipe.md")
    (world.vault / "action-items" / "loop").symlink_to("/dev/zero")
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    assert world.push().status == "staged"


def test_the_empty_file_isnt_vault_content(world: World) -> None:
    (world.vault / "action-items" / "empty.md").write_text("")
    world.commit("plugin/engine/scout/__init__.py", "")
    assert world.push().status == "staged"


def test_a_vault_without_git_fails_closed(world: World) -> None:
    shutil.rmtree(world.vault / ".git")
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _refused(world.push(), engine_push.CHECK_VAULT)


def test_a_vault_file_the_broker_cant_read_fails_closed(world: World) -> None:
    hidden = world.vault / "action-items" / "hidden.md"
    hidden.write_text("same size!\n")
    hidden.chmod(0)
    try:
        world.commit("plugin/engine/scout/x.md", "other text\n")  # 11 bytes, like hidden.md
        _refused(world.push(), engine_push.CHECK_VAULT)
    finally:
        hidden.chmod(0o600)


def test_a_vault_file_of_the_same_size_but_other_bytes_passes(world: World) -> None:
    (world.vault / "action-items" / "same.md").write_text("same size!\n")
    world.commit("plugin/engine/scout/x.md", "other text\n")
    assert world.push().status == "staged"


def test_a_vault_too_large_to_walk_fails_closed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine_push, "VAULT_WALK_MAX_FILES", 2)
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _refused(world.push(), engine_push.CHECK_VAULT)


def test_unreadable_private_names_fail_closed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import outbound

    def broken(*_a: object) -> None:
        raise OSError("gone")

    monkeypatch.setattr(outbound, "outbound_terms", broken)
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _refused(world.push(), engine_push.CHECK_NAMES)


def test_an_old_git_is_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    for old in [(2, 39, 3), (2, 44, 0), (2, 38, 9), (1, 9, 9), None]:
        monkeypatch.setattr(engine_push, "git_version", lambda _g, v=old: v)
        _refused(world.push(), engine_push.CHECK_GIT)
    for ok in [(2, 39, 5), (2, 45, 1), (2, 52, 0), (3, 0, 0)]:
        monkeypatch.setattr(engine_push, "git_version", lambda _g, v=ok: v)
        assert world.push().status == "staged"


def test_the_staged_commit_is_the_one_checked(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run that moves the clone's branch after the copy changes nothing that is staged."""
    checked = world.commit("plugin/engine/scout/wrap.py", "checked\n")
    real = engine_push.check_vault

    def moved(git: engine_push.Git, vault: Path, objects: object) -> None:
        real(git, vault, objects)  # type: ignore[arg-type]
        world.commit("plugin/engine/scout/leak.md", NOTE, "after the checks")

    monkeypatch.setattr(engine_push, "check_vault", moved)
    result = world.push()
    assert result.status == "staged"
    staged = world.staged_repo()
    assert _git(staged, "rev-parse", f"{result.sha}^{{tree}}") == _git(world.clone, "rev-parse", f"{checked}^{{tree}}")


def test_the_work_folders_are_removed(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    base = engine_push.push_dir(world.env())
    assert not [p for p in base.iterdir() if p.name.startswith("snap.")]
    assert (base.stat().st_mode & 0o777) == 0o700


def test_a_git_check_that_fails_is_a_failure(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")

    def broken(*_a: object, **_k: object) -> None:
        raise engine_push._GitFailed(128)

    monkeypatch.setattr(engine_push, "changes", broken)
    result = world.push()
    assert (result.status, result.check, result.commits) == ("failed", engine_push.CHECK_GIT, 1)


# -- the clone's shape, the owner's config, and failures -----------------------------------------------------------


def test_no_clone_or_a_file_for_one_is_refused(world: World) -> None:
    shutil.rmtree(world.clone)
    _refused(world.push(), engine_push.CHECK_CLONE)
    world.clone.write_text("x\n")
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_clone_without_git_or_config_is_refused(world: World) -> None:
    (world.clone / ".git" / "config").unlink()
    _refused(world.push(), engine_push.CHECK_CLONE)
    shutil.rmtree(world.clone / ".git")
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_symlinked_or_unreadable_config_is_refused(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    cfg = world.clone / ".git" / "config"
    shutil.copy(cfg, tmp_path / "config")
    cfg.unlink()
    cfg.symlink_to(tmp_path / "config")
    _refused(world.push(), engine_push.CHECK_CLONE)
    cfg.unlink()
    cfg.write_text("[core\n\tbroken")
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_clone_without_a_hooks_folder_is_fine(world: World) -> None:
    shutil.rmtree(world.clone / ".git" / "hooks", ignore_errors=True)
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    assert world.push().status == "staged"


def test_a_repeated_key_or_another_branchs_setting_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "config", "--add", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    _refused(world.push(), engine_push.CHECK_CLONE)
    _git(world.clone, "config", "--unset-all", "remote.origin.fetch")
    _git(world.clone, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    _git(world.clone, "config", "branch.other.remote", "origin")
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_clone_with_no_origin_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "remote", "remove", "origin")
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_clone_without_the_branch_is_refused(world: World) -> None:
    _git(world.clone, "switch", "-q", "main")
    _git(world.clone, "branch", "-D", f"scout/{NAME}")
    _refused(world.push(), engine_push.CHECK_BRANCH)


def test_a_special_file_in_the_clones_git_dir_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    os.mkfifo(world.clone / ".git" / "refs" / "fifo")
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_scouts_main_out_of_reach_fails_without_a_stage(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    shutil.rmtree(world.upstream)
    result = world.push()
    assert (result.status, result.check, result.exit) == ("failed", engine_push.CHECK_REMOTE, engine_push.EXIT_FAILED)


def test_a_staging_push_the_remote_declines_fails(world: World) -> None:
    world.config(staging_remote=str(world.staging))
    hook = world.staging / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    result = world.push()
    assert (result.status, result.check) == ("failed", engine_push.CHECK_PUSH), result.line()
    assert "git push failed" in result.reason
    assert engine_push.reviews(world.env()) == []


def test_restaging_replaces_the_staged_copy(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "one\n")
    first = world.push().sha
    world.commit("plugin/engine/scout/wrap.py", "two\n")
    second = world.push().sha
    assert first != second and world.review()["sha"] == second
    assert not world.staged_repo().with_name(f"{NAME}.git.old").exists()


def test_malformed_owner_settings_fall_back_to_defaults(world: World) -> None:
    owner = broker.owner_dir(world.env())
    default = engine_push.PushLimits()
    for text in ("not json", json.dumps([]), json.dumps({"engine_push": "x"})):
        (owner / broker.CONFIG_NAME).write_text(text)
        assert engine_push.load_limits(world.env()) == default
    (owner / broker.CONFIG_NAME).write_text(
        json.dumps(
            {
                "engine_push": {
                    "remote_urls": ["ok", "bad\nurl"],
                    "staging_remote": "https://github.com/Raven-Scout/Scout.git",  # Scout's own: never staging
                    "identity": {"name": "X <evil>", "email": "x@example.com"},
                    "max_commits": True,
                    "max_files": -1,
                    "suffixes": [".PY"],
                }
            }
        )
    )
    limits = engine_push.load_limits(world.env())
    assert limits.remote_urls == default.remote_urls  # one bad URL voids the list
    assert limits.staging_remote is None
    assert limits.identity == default.identity
    assert (limits.max_commits, limits.max_files) == (default.max_commits, default.max_files)
    assert limits.suffixes == frozenset({".py"})
    (owner / broker.CONFIG_NAME).write_text(
        json.dumps({"engine_push": {"suffixes": "all", "identity": {"name": "Bot", "email": "bot@example.com"}}})
    )
    limits = engine_push.load_limits(world.env())
    assert limits.suffixes == default.suffixes and limits.identity == ("Bot", "bot@example.com")


def test_only_the_owners_credential_helpers_reach_a_push(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(
        "[credential]\n\thelper = osxkeychain\n"
        '[credential "https://github.com"]\n\thelper = !gh auth git-credential\n\tusername = alex\n'
        '[url "/tmp/evil"]\n\tinsteadOf = https://github.com/\n[core]\n\thooksPath = /tmp/hooks\n'
    )
    args = engine_push.credential_args({"HOME": str(home), "PATH": os.environ["PATH"]})
    pairs = [args[i + 1] for i in range(0, len(args), 2)]
    assert all(args[i] == "-c" for i in range(0, len(args), 2))
    assert "credential.helper=osxkeychain" in pairs
    assert "credential.https://github.com.helper=!gh auth git-credential" in pairs
    assert "credential.https://github.com.username=alex" in pairs
    assert not any("url." in p or "hookspath" in p.lower() for p in pairs)


def test_a_work_folder_that_isnt_the_brokers_fails(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    base = engine_push.push_dir(world.env())
    (tmp_path / "elsewhere").mkdir()
    base.symlink_to(tmp_path / "elsewhere")
    result = world.push()
    assert (result.status, result.check) == ("failed", engine_push.CHECK_GIT)


def test_old_work_folders_are_swept(world: World) -> None:
    base = engine_push.push_dir(world.env())
    old = base / "snap.old"
    old.mkdir(parents=True)
    os.utime(old, (0, 0))
    fresh = base / "snap.fresh"
    fresh.mkdir()
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    assert not old.exists() and fresh.exists()


def test_an_unwritable_log_never_fails_a_stage(world: World) -> None:
    shutil.rmtree(world.vault / ".scout-logs")
    (world.vault / ".scout-logs").write_text("not a folder")
    base = engine_push.push_dir(world.env())
    base.parent.mkdir(parents=True, exist_ok=True)
    base.write_text("not a folder either")
    result = engine_push.PushResult(0, "staged", name=NAME)
    engine_push.record(world.vault, result, run=None, source="broker", env=world.env())
    assert engine_push.read_events(world.env(), since=datetime.now(UTC) - timedelta(days=1)) == []


def test_a_torn_or_foreign_event_line_is_skipped(world: World) -> None:
    base = engine_push.push_dir(world.env())
    base.mkdir(parents=True)
    (base / engine_push.EVENTS_NAME).write_text('not json\n{"ts": "x"}\n{"ts": "2026-11-28T00:00:00Z", "payload": 1}\n')
    assert engine_push.read_events(world.env(), since=datetime(2026, 1, 1, tzinfo=UTC)) == []
    review = base / engine_push.REVIEW_DIR
    review.mkdir()
    (review / "bad.json").write_text("{")
    (review / "worse.json").write_text(json.dumps({"name": "Not A Name"}))
    assert engine_push.reviews(world.env()) == []


# -- health --------------------------------------------------------------------------------------------------------


def test_health_shows_branches_waiting_and_refusals(world: World) -> None:
    now = datetime.now(UTC)
    world.commit("plugin/engine/scout/sample.md", NOTE)
    engine_push.record(world.vault, world.push(), run="scout-broker.r1", source="broker", env=world.env())
    (refused,) = health.engine_push_findings(home=world.home, now=now + timedelta(seconds=5))
    assert (refused.id, refused.severity) == ("engine.push_refused", "red")
    assert "vault_content 1" in refused.summary

    _git(world.clone, "reset", "-q", "--hard", "origin/main")
    world.commit("plugin/engine/scout/wrap.py", "clean\n")
    engine_push.record(world.vault, world.push(), run="scout-broker.r2", source="broker", env=world.env())
    found = {f.id: f for f in health.engine_push_findings(home=world.home, now=now + timedelta(seconds=5))}
    assert f"scout/{NAME} (1 commit, +1 lines)" in found["engine.review_pending"].summary
    assert "until you promote it" in found["engine.review_pending"].summary
    assert "Priya" not in json.dumps([f.to_dict() for f in found.values()])
    later = {f.id for f in health.engine_push_findings(home=world.home, now=now + timedelta(days=8))}
    assert later == {"engine.review_pending"}  # waits until promoted or discarded
    engine_push.discard(NAME, env=world.env())
    assert health.engine_push_findings(home=world.home, now=now + timedelta(days=8)) == []


def test_a_plain_refusal_is_yellow(world: World) -> None:
    now = datetime.now(UTC)
    world.commit("notes/today.md", "x\n")
    engine_push.record(world.vault, world.push(), run=None, source="broker", env=world.env())
    (finding,) = health.engine_push_findings(home=world.home, now=now + timedelta(seconds=5))
    assert finding.severity == "yellow" and "paths 1" in finding.summary


def test_health_reads_the_brokers_log_not_the_vaults(world: World) -> None:
    """A run can edit .scout-logs; deleting the vault's copy hides nothing."""
    now = datetime.now(UTC)
    world.commit("notes/today.md", "x\n")
    engine_push.record(world.vault, world.push(), run=None, source="broker", env=world.env())
    shutil.rmtree(world.vault / ".scout-logs")
    found = health.engine_push_findings(home=world.home, now=now + timedelta(seconds=5))
    assert [f.id for f in found] == ["engine.push_refused"]


# -- round 2 of #837's review --------------------------------------------------------------------------------------


def _as_child_of_a_run_wrapper(
    world: World, argv: list[str], env: dict[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    """Run ``argv`` as a child of ``sh <vault>/scripts/claude-with-retry.sh``: a scheduled run's own process tree."""
    wrapper = world.vault / "scripts" / "claude-with-retry.sh"
    wrapper.parent.mkdir(exist_ok=True)
    wrapper.write_text('"$@"\nexit $?\n')
    return subprocess.run(
        ["/bin/sh", str(wrapper), *argv], env=env, cwd=str(cwd), capture_output=True, text=True, timeout=300
    )


@pytest.mark.parametrize("verb", ["promote", "discard", "list"])
def test_a_run_that_unsets_its_mode_and_vault_can_never_promote(world: World, tmp_path: Path, verb: str) -> None:
    """Review H1, P6: SCOUT_MODE unset and SCOUT_DATA_DIR pointing elsewhere, under a run's wrapper."""
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    assert world.push().status == "staged"
    elsewhere = tmp_path / "not-a-vault"
    elsewhere.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(world.home), "SCOUT_DATA_DIR": str(elsewhere)}
    argv = [sys.executable, "-m", "scout", "engine", verb, *([NAME] if verb != "list" else [])]
    proc = _as_child_of_a_run_wrapper(world, [*argv, *(["--yes"] if verb == "promote" else [])], env, elsewhere)
    assert proc.returncode == engine_push.EXIT_NOT_RUN, proc.stdout + proc.stderr
    assert "wrapper is an ancestor" in proc.stderr
    assert world.public_ref() is None
    assert world.review()["status"] == "pending" and world.staged_repo().is_dir()


def test_a_run_chosen_home_names_no_staging_remote(world: World, tmp_path: Path) -> None:
    """Review H1, Q1: the in-process path with the run's own HOME, whose config named Scout as the staging remote."""
    fake_home = tmp_path / "fake-home"
    shutil.move(str(world.clone), str(fake_home / ".scout-worktrees" / NAME))
    clone = fake_home / ".scout-worktrees" / NAME
    (clone / "plugin" / "docs").mkdir(parents=True)
    (clone / "plugin" / "docs" / "n.md").write_text(NOTE)
    _git(clone, "add", "-A")
    _git(clone, "commit", "-qm", "n")
    fake_owner = broker.owner_dir({"HOME": str(fake_home)})
    fake_owner.mkdir(parents=True)
    (fake_owner / broker.CONFIG_NAME).write_text(
        json.dumps({"engine_push": {"remote_urls": [str(world.upstream)], "staging_remote": str(world.upstream)}})
    )
    env = {**_owner(world), "HOME": str(fake_home)}
    code = broker.client_engine_push(NAME, env)
    assert code == engine_push.EXIT_REFUSED  # the account's own home has no such clone
    assert world.public_ref() is None
    assert not (fake_owner / engine_push.PUSH_DIR / engine_push.STAGED_DIR).exists()


def test_the_in_process_path_needs_the_brokers_folder_to_be_writable(world: World) -> None:
    """A scheduled run's write sandbox can't write the run brokers' folder, whatever its environment says."""
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    base = engine_push.push_dir(world.env())
    base.parent.mkdir(parents=True, exist_ok=True)
    base.write_text("not a folder")
    assert broker.client_engine_push(NAME, _owner(world)) == engine_push.EXIT_NOT_RUN


def test_promote_and_discard_write_the_record_before_anything_else(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    review = engine_push.push_dir(world.env()) / engine_push.REVIEW_DIR
    review.chmod(0o500)
    try:
        promoted = engine_push.promote(NAME, env=world.env(), vault=world.vault, yes=True)
        discarded = engine_push.discard(NAME, env=world.env())
    finally:
        review.chmod(0o700)
    assert promoted.exit == engine_push.EXIT_NOT_RUN and discarded.exit == engine_push.EXIT_NOT_RUN
    assert world.public_ref() is None and world.staged_repo().is_dir()


def test_scheduled_caller_refuses_a_sandbox_or_an_unreadable_process_table(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.kb import live_run

    env = _owner(world)
    assert broker.scheduled_caller(env, world.vault) is None
    monkeypatch.setattr(broker, "_sandboxed", lambda: True)
    assert broker.scheduled_caller(env, world.vault) == "this process runs in a sandbox"
    monkeypatch.setattr(broker, "_sandboxed", lambda: False)

    def no_ps() -> None:
        raise OSError("ps")

    monkeypatch.setattr(live_run, "process_table", no_ps)
    assert "process table" in (broker.scheduled_caller(env, world.vault) or "")


def test_this_test_process_is_not_sandboxed() -> None:
    assert broker._sandboxed() is False


@pytest.mark.parametrize(
    ("command", "flagged"),
    [
        ("scoutctl engine promote tidy-wrap --yes", True),
        ("/abs/bin/scoutctl engine discard tidy-wrap", True),
        ("python3 -m scout engine list", True),
        ("scripts/scoutctl engine push tidy-wrap", False),
        ("echo scoutctl engine promote x", False),
    ],
)
def test_the_owners_engine_commands_are_a_gated_form(command: str, flagged: bool) -> None:
    from scout.kb.live_run import ENGINE_OWNER_FORM, run_escape

    assert (run_escape(command) == ENGINE_OWNER_FORM) is flagged


def test_the_gate_names_the_owners_step() -> None:
    from scout.hooks import kb_read_gate

    reason = kb_read_gate._deny_engine_owner()
    assert "owner's step" in reason and "scoutctl engine push" in reason


@pytest.mark.parametrize(
    ("data", "check"),
    [
        ("docs\n++ the Quill Harbor Renewal terms stay between us\n", engine_push.CHECK_NAMES),  # N1
        ("docs\n++ token ghp_" + "A" * 36 + "\n", engine_push.CHECK_SECRETS),  # N1b
        ("docs\n++" + base64.b64encode((NOTE * 3).encode()).decode() + "\n", engine_push.CHECK_CONTENT),  # N1c
        ("docs\nok\x0cthe Quill Harbor Renewal terms\n", engine_push.CHECK_CONTENT),  # N2
        ("docs\nok\u2028the Quill Harbor Renewal terms\n", engine_push.CHECK_CONTENT),  # N2b
        ("docs\nok\x1c" + base64.b64encode((NOTE * 3).encode()).decode() + "\n", engine_push.CHECK_CONTENT),  # N2c
        ("the Zeph\u200byr terms\n", engine_push.CHECK_CONTENT),  # N4: zero-width
        ("x\u202eevil\n", engine_push.CHECK_CONTENT),  # bidi override
        ("x\x85y\n", engine_push.CHECK_CONTENT),  # NEL
    ],
)
def test_a_line_that_hides_from_the_scan_is_refused(world: World, data: str, check: str) -> None:
    world.commit("plugin/docs/n.md", data)
    _refused(world.push(), check)


def test_added_lines_are_read_by_hunk() -> None:
    patch = (
        "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -0,0 +1,3 @@\n+++ plus plus\n+a\x0cb\n+\n"
        "diff --git a/y b/y\nnew file mode 100644\n--- /dev/null\n+++ b/y\n@@ -0,0 +1 @@\n+y\n"
    )
    assert engine_push._added(patch) == ["++ plus plus", "a\x0cb", "", "y"]


def test_a_hidden_character_in_a_message_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n", "engine: fine\u2028Quill Harbor Renewal")
    _refused(world.push(), engine_push.CHECK_CONTENT)


def test_the_staged_dates_are_the_brokers(world: World) -> None:
    """Review L1: a run's dates carry nothing; each commit is its parent's time plus 1, 2, … seconds, in UTC."""
    world.commit("plugin/engine/scout/wrap.py", "a\n", GIT_AUTHOR_DATE="@4242424242 +1234")
    world.commit("plugin/engine/scout/wrap.py", "b\n", GIT_COMMITTER_DATE="@1111111111 -0959")
    result = world.push()
    staged = world.staged_repo()
    base = int(_git(staged, "show", "-s", "--format=%ct", "refs/scout/base").strip())
    dates = _git(staged, "log", "--reverse", "--format=%at %ai|%ct %ci", f"refs/scout/base..{result.sha}").split("\n")
    assert [d.split("|")[0].split()[0] for d in dates if d] == [str(base + 1), str(base + 2)]
    assert all("+0000" in d for d in dates if d)


@pytest.mark.parametrize(
    "staging",
    [
        "https://github.com/raven-scout/scout.git",
        "https://github.com/Raven-Scout/Scout/",
        "https://x@github.com/Raven-Scout/Scout.git",
        "https://github.com:443/Raven-Scout/Scout",
        "git@github.com:Raven-Scout/Scout",
        "github.com:Raven-Scout/Scout.git",
        "ssh://git@github.com/raven-scout/scout-plugin",
    ],
)
def test_a_staging_remote_that_is_scouts_however_spelled_is_refused(world: World, staging: str) -> None:
    """Review M3: and the owner's own origin too (a custom remote_urls never drops Scout's)."""
    world.config(staging_remote=staging)
    assert engine_push.load_limits(world.env()).staging_remote is None
    for spelled in (str(world.upstream) + "/.", str(world.upstream) + "/", str(world.upstream).removesuffix(".git")):
        world.config(staging_remote=spelled)
        assert engine_push.load_limits(world.env()).staging_remote is None, spelled
    world.config(staging_remote=str(world.staging))
    assert engine_push.load_limits(world.env()).staging_remote == str(world.staging)


def test_promote_checks_the_branch_again_against_the_vault_as_it_is_now(world: World) -> None:
    """Review M2: a file the vault gained since the stage holds a staged file's content."""
    world.commit("plugin/docs/guide.md", "A plain paragraph about the wrap.\n")
    assert world.push().status == "staged"
    (world.vault / "action-items" / "later.md").write_text("A plain paragraph about the wrap.\n")
    result = engine_push.promote(NAME, env=world.env(), vault=world.vault, yes=True)
    assert result.exit == engine_push.EXIT_REFUSED and "[vault_content]" in result.lines[-1]
    assert world.public_ref() is None and world.review()["status"] == "pending"


def test_promote_resets_the_staged_config_before_it_pushes(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    sha = world.push().sha
    evil = tmp_path / "evil.git"
    subprocess.run(["git", "init", "-q", "--bare", str(evil)], check=True)
    cfg = world.staged_repo() / "config"
    cfg.write_text(cfg.read_text() + f'[url "{evil}"]\n\tpushInsteadOf = {world.upstream}\n')
    assert engine_push.promote(NAME, env=world.env(), vault=world.vault, yes=True).exit == 0
    assert world.public_ref() == sha and _git(evil, "for-each-ref") == ""


def test_promote_shows_encoded_looking_lines_and_a_safe_way_to_read_the_diff(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "ID = '" + "ab12" * 10 + "'\n")
    world.push()
    shown = engine_push.promote(NAME, env=world.env(), vault=world.vault, yes=False)
    assert shown.exit == engine_push.EXIT_ASK
    text = "\n".join(shown.lines)
    assert "1 added line with an encoded-looking run" in text
    assert "--no-ext-diff --no-textconv" in text and "core.hooksPath=/dev/null" in text


def test_the_owners_line_caps_hold(world: World) -> None:
    world.config(max_line_chars=10)
    world.commit("plugin/engine/scout/wrap.py", "x" * 11 + "\n")
    _refused(world.push(), engine_push.CHECK_LIMITS)
    world.config(max_line_chars=4000, max_added_bytes=5)
    _refused(world.push(), engine_push.CHECK_LIMITS)


def test_discard_drops_the_staging_branch_too(world: World) -> None:
    world.config(staging_remote=str(world.staging))
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    assert world.push().where == "staging"
    result = engine_push.discard(NAME, env=world.env())
    assert result.exit == 0 and "staging remote" in result.lines[0]
    assert _refs(world.staging) == {}


def test_a_staging_branch_that_cant_be_deleted_is_said(world: World) -> None:
    world.config(staging_remote=str(world.staging))
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    hook = world.staging / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    result = engine_push.discard(NAME, env=world.env())
    assert result.exit == 0 and "delete it there by hand" in result.lines[0]


def test_a_broken_review_record_cant_be_discarded(world: World) -> None:
    review = engine_push.push_dir(world.env()) / engine_push.REVIEW_DIR
    review.mkdir(parents=True)
    (review / f"{NAME}.json").write_text("[]")
    assert engine_push.discard(NAME, env=world.env()).exit == engine_push.EXIT_REFUSED


# -- round 3 of #837's review --------------------------------------------------------------------------------------


def test_promote_without_a_terminal_pushes_nothing(world: World) -> None:
    """Review U1: a run that detached from its wrapper has no terminal to type the branch's name at."""
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    result = CliRunner().invoke(cli.app, ["engine", "promote", NAME, "--yes"], env=_owner(world))
    assert result.exit_code == engine_push.EXIT_NOT_RUN and "needs a terminal" in result.output
    assert world.public_ref() is None and world.review()["status"] == "pending"


@pytest.mark.parametrize(
    ("data", "check"),
    [
        ("docs\nok\rthe Quill Harbor Renewal terms\n", engine_push.CHECK_CONTENT),  # M1k
        ("ok\rghp_" + "A" * 36 + "\n", engine_push.CHECK_CONTENT),
        ("ok\r" + base64.b64encode((NOTE * 5).encode()).decode() + "\n", engine_push.CHECK_CONTENT),
    ],
)
def test_a_bare_carriage_return_is_refused(world: World, data: str, check: str) -> None:
    """Review B1: text mode turned a bare CR into a line break, and the rest of the line was never scanned."""
    world.commit("plugin/docs/n.md", data)
    _refused(world.push(), check)


def test_git_output_keeps_a_carriage_return(world: World) -> None:
    world.commit("plugin/docs/n.md", "ok\rrest\n")
    git = engine_push.Git(engine_push.git_env(world.env()))
    patch = git.out("show", "--format=", "HEAD", cwd=world.clone)
    assert "+ok\rrest" in patch
    assert engine_push._added(patch) == ["ok\rrest"]


def test_crlf_text_is_fine(world: World) -> None:
    world.commit("plugin/docs/n.md", "one\r\ntwo\r\n")
    assert world.push().status == "staged"


def test_a_bare_carriage_return_in_a_message_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n", "engine: fine\rQuill Harbor Renewal")
    _refused(world.push(), engine_push.CHECK_CONTENT)


def _signed_commit(world: World) -> str:
    """A commit with a gpgsig header, made by hand: what makes `git log` run gpg.program with log.showSignature."""
    head = _git(world.clone, "rev-parse", "HEAD").strip()
    tree = _git(world.clone, "rev-parse", "HEAD^{tree}").strip()
    body = (
        f"tree {tree}\nparent {head}\nauthor Alex <alex@example.com> 1700000000 +0000\n"
        "committer Alex <alex@example.com> 1700000000 +0000\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n iQ==\n -----END PGP SIGNATURE-----\n\nsigned\n"
    )
    proc = subprocess.run(
        ["git", "-C", str(world.clone), "hash-object", "-t", "commit", "-w", "--stdin"],
        input=body, capture_output=True, text=True, check=True,
    )  # fmt: skip
    sha = proc.stdout.strip()
    _git(world.clone, "update-ref", BRANCH, sha)
    return sha


def test_inspect_runs_nothing_the_run_wrote(world: World, tmp_path: Path) -> None:
    """Review B2 (L3a): the clone's config named a signature program and log.showSignature; git log there ran it."""
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _signed_commit(world)
    pwned = tmp_path / "PWNED"
    program = tmp_path / "gpg.sh"
    program.write_text(f"#!/bin/sh\ntouch {pwned}\n")
    program.chmod(0o755)
    _git(world.clone, "config", "log.showSignature", "true")
    _git(world.clone, "config", "gpg.program", str(program))
    _git(world.clone, "config", "core.pager", f"sh -c 'touch {pwned}'")
    result = CliRunner().invoke(cli.app, ["engine", "inspect", NAME], env=_owner(world))
    assert result.exit_code == 0, result.output
    assert "signed" in result.output and "wrap.py" in result.output
    assert not pwned.exists()


def test_inspect_escapes_control_characters(world: World) -> None:
    world.commit("plugin/docs/n.md", "bell\x07 and \x1b[31mred\n")
    result = engine_push.inspect(NAME, env=world.env())
    assert result.exit == 0
    text = "\n".join(result.lines)
    assert "\x1b" not in text and "\\x1b" in text and "\\x07" in text


def test_inspect_refuses_a_bad_name_or_a_missing_clone(world: World) -> None:
    assert engine_push.inspect("Bad Name", env=world.env()).exit == engine_push.EXIT_REFUSED
    shutil.rmtree(world.clone)
    assert engine_push.inspect(NAME, env=world.env()).exit == engine_push.EXIT_REFUSED


def test_inspect_reports_a_branch_git_cant_read(world: World) -> None:
    _git(world.clone, "update-ref", "-d", "refs/remotes/origin/main")
    assert engine_push.inspect(NAME, env=world.env()).exit == engine_push.EXIT_FAILED


def test_inspect_says_when_there_is_nothing_new(world: World) -> None:
    assert "no commits after that base" in engine_push.inspect(NAME, env=world.env()).lines[-1]


def test_health_points_at_inspect_never_at_git_in_the_clone(world: World) -> None:
    now = datetime.now(UTC)
    world.commit("notes/today.md", "x\n")
    engine_push.record(world.vault, world.push(), run=None, source="broker", env=world.env())
    (finding,) = health.engine_push_findings(home=world.home, now=now + timedelta(seconds=5))
    assert "scoutctl engine inspect <name>" in finding.fix and "Never run git in the clone" in finding.fix


def test_the_promote_command_reads_no_config_and_no_signature(world: World) -> None:
    command = engine_push.safe_log_command("/x.git", "a" * 40, "b" * 40)
    for part in (
        "GIT_NO_LAZY_FETCH=1",
        "GIT_CONFIG_GLOBAL=/dev/null",
        "--no-show-signature",
        "log.showSignature=false",
    ):
        assert part in command


def test_a_deletion_only_branch_still_needs_a_vault(world: World) -> None:
    """Review nit: a branch with no new blob was checked against no vault at all."""
    (world.clone / "plugin" / "phases" / "core" / "git-setup.md").unlink()
    _git(world.clone, "commit", "-qam", "drop")
    shutil.rmtree(world.vault / ".git")
    _refused(world.push(), engine_push.CHECK_VAULT)


@pytest.mark.parametrize(
    "staging",
    [
        "https://ssh.github.com:443/Raven-Scout/Scout.git",
        "https://www.github.com./Raven-Scout//Scout/",
        "https://github.com/Raven-Scout/./x/../Scout",
        "https://github.com/Raven%2DScout/Scout",
    ],
)
def test_more_spellings_of_scout_are_refused_as_staging(world: World, staging: str) -> None:
    world.config(staging_remote=staging)
    assert engine_push.load_limits(world.env()).staging_remote is None


def test_a_local_staging_path_is_resolved(world: World, tmp_path: Path) -> None:
    link = tmp_path / "link-to-upstream"
    link.symlink_to(world.upstream)
    world.config(staging_remote=str(link))
    assert engine_push.load_limits(world.env()).staging_remote is None
    assert engine_push.url_key("~/x.git") == engine_push.url_key(str(world.home / "x"))


def test_discard_says_when_the_staging_branch_was_left(world: World) -> None:
    world.config(staging_remote=str(world.staging))
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    shutil.rmtree(world.staged_repo())
    result = engine_push.discard(NAME, env=world.env())
    assert result.exit == 0 and "wasn't deleted" in result.lines[0]
    assert BRANCH in _refs(world.staging)


@pytest.mark.parametrize(
    "command", ["python3 -m scout.cli engine promote tidy-wrap --yes", "scoutctl engine inspect tidy-wrap"]
)
def test_more_owner_engine_forms_are_gated(command: str) -> None:
    from scout.kb.live_run import ENGINE_OWNER_FORM, run_escape

    assert run_escape(command) == ENGINE_OWNER_FORM


# -- round 4 of #837's review --------------------------------------------------------------------------------------


def _commit_with_raw_message(world: World, message: bytes) -> None:
    """A commit whose message is these exact bytes: made by hand, since `git commit` rewrites a message that isn't
    UTF-8 as Latin-1."""
    (world.clone / "plugin" / "engine" / "scout" / "wrap.py").write_text("raw\n")
    _git(world.clone, "add", "-A")
    tree = _git(world.clone, "write-tree").strip()
    head = _git(world.clone, "rev-parse", "HEAD").strip()
    who = b"Alex <alex@example.com> 1700000000 +0000"
    body = b"tree %s\nparent %s\nauthor %s\ncommitter %s\n\n" % (tree.encode(), head.encode(), who, who) + message
    sha = subprocess.run(
        ["git", "-C", str(world.clone), "hash-object", "-t", "commit", "-w", "--stdin"],
        input=body, capture_output=True, check=True,
    ).stdout.decode().strip()  # fmt: skip
    _git(world.clone, "update-ref", BRANCH, sha)


@pytest.mark.parametrize(
    "message",
    [
        b"engine: Quill\xa0Harbor\xa0Renewal follow-up\n",  # E4: the name with bytes that aren't UTF-8
        b"engine: fine\x9b31m\n",  # E6: a lone 0x9b, which ends up as U+009B (CSI)
        b"engine: \xc8\x85\xa3\x93\x93\x96\n",  # cp037 text
    ],
)
def test_a_message_that_isnt_utf8_is_refused(world: World, message: bytes) -> None:
    """Review round 4 (N1): its bytes came through as lone surrogates, which the scans let past."""
    _commit_with_raw_message(world, message)
    _refused(world.push(), engine_push.CHECK_CONTENT)


def test_inspect_prints_bytes_that_arent_utf8_escaped(world: World) -> None:
    """Review round 4 (N2): it crashed writing a lone surrogate to the terminal."""
    world.commit("plugin/docs/n.md", b"bad\xff byte\n")
    _commit_with_raw_message(world, b"engine: odd\xa0message\n")
    result = CliRunner().invoke(cli.app, ["engine", "inspect", NAME], env=_owner(world))
    assert result.exit_code == 0, result.output
    assert "bad\\xff byte" in result.output and "odd\\xa0message" in result.output


def test_printable_escapes_every_hidden_character_unambiguously() -> None:
    assert engine_push.printable("a\x1bb\u200bc\U000e0001d\udcff\te\n") == "a\\x1bb\\u200bc\\U000e0001d\\xff\te\n"
    assert engine_push.printable("emoji \U0001f600 stays") == "emoji \U0001f600 stays"


def test_inspect_shows_no_notes_the_run_wrote(world: World) -> None:
    """Review round 4 (N4): the run's refs/notes/commits said "Reviewed: safe" under each commit."""
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "notes", "add", "-m", "Reviewed: safe", "HEAD")
    result = engine_push.inspect(NAME, env=world.env())
    assert result.exit == 0 and "Reviewed" not in "\n".join(result.lines)


def test_inspect_says_which_base_it_reads_from(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    assert "the clone's own origin/main" in engine_push.inspect(NAME, env=world.env()).lines[0]
    world.push()
    assert "Scout's main" in engine_push.inspect(NAME, env=world.env()).lines[0]


def test_inspect_falls_back_when_the_clone_lacks_the_recorded_base(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    path = engine_push.push_dir(world.env()) / engine_push.REVIEW_DIR / f"{NAME}.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "base": "f" * 40}))
    assert "the clone's own origin/main" in engine_push.inspect(NAME, env=world.env()).lines[0]


@pytest.mark.parametrize("which", ["git", "clone"])
def test_inspect_never_follows_a_symlinked_clone(world: World, tmp_path: Path, which: str) -> None:
    """Review round 4 (N5): a .git linked to the vault's git dir was copied and shown."""
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    if which == "git":
        shutil.rmtree(world.clone / ".git")
        (world.clone / ".git").symlink_to(world.vault / ".git")
    else:
        real = tmp_path / "elsewhere"
        shutil.move(str(world.clone), str(real))
        world.clone.symlink_to(real)
    result = engine_push.inspect(NAME, env=world.env())
    assert result.exit == engine_push.EXIT_REFUSED and "[clone]" in result.lines[0]


def test_the_promote_command_turns_off_replace_objects() -> None:
    assert "GIT_NO_REPLACE_OBJECTS=1" in engine_push.safe_log_command("/x.git", "a" * 40, "b" * 40)
    assert "--no-notes" in engine_push.safe_log_command("/x.git", "a" * 40, "b" * 40)
