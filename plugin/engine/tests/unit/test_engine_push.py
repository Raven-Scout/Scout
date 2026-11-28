"""The run broker's ``engine_push`` verb (scout.sandbox.engine_push): a run's engine branch reaches Scout's public
repository only after the broker checks the clone and every object it sends.

A local bare repository stands in for GitHub (the owner's ``engine_push.remote_urls``); nothing here touches the
network. Each bypass #817's review rounds 7–8 found against judging ``git push`` before it ran is pinned as a
refusal here, on the objects themselves: add-then-delete, copied vault objects, alternates, a moved-in clone, a
symlinked ``.git``, a force or an extra refspec, a non-Scout origin, and hooks.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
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


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    env = {**os.environ, **GIT_ID, "GIT_CONFIG_NOSYSTEM": "1"}
    proc = subprocess.run(["git", "-C", str(cwd), *args], env=env, capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {proc.stderr}")
    return proc.stdout


@dataclass
class World:
    home: Path
    upstream: Path
    vault: Path
    clone: Path

    def env(self, **extra: str) -> dict[str, str]:
        return {**os.environ, "HOME": str(self.home), **extra}

    def push(self) -> engine_push.PushResult:
        return engine_push.push(NAME, vault=self.vault, env=self.env())

    def remote_refs(self) -> dict[str, str]:
        out = _git(self.upstream, "for-each-ref", "--format=%(refname) %(objectname)")
        return dict(tuple(line.split(" ", 1)) for line in out.splitlines())  # type: ignore[misc]

    def remote_ref(self, ref: str = BRANCH) -> str | None:
        return self.remote_refs().get(ref)

    def commit(self, rel: str, text: str | bytes, message: str = "engine: tidy the wrap") -> str:
        path = self.clone / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8")
        _git(self.clone, "add", "-A")
        _git(self.clone, "commit", "-qm", message)
        return _git(self.clone, "rev-parse", "HEAD").strip()


def _make_upstream(tmp: Path) -> Path:
    seed = tmp / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    files = {
        "README.md": "# Scout\n",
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
    (vault / ".scout-logs").mkdir()
    (vault / "action-items" / "context").mkdir(parents=True)
    _git(vault, "init", "-q", "-b", "main")
    (vault / ".gitignore").write_text(".scout-logs/\n", encoding="utf-8")
    (vault / "knowledge-base" / "people" / "priya.md").write_text(NOTE, encoding="utf-8")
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
    owner = broker.owner_dir({"HOME": str(home)})
    owner.mkdir(parents=True)
    (owner / broker.CONFIG_NAME).write_text(
        json.dumps({"engine_push": {"remote_urls": [str(upstream)]}}), encoding="utf-8"
    )
    vault = _make_vault(tmp_path)
    clone = _clone(upstream, home / ".scout-worktrees" / NAME)
    yield World(home, upstream, vault, clone)


def _refused(result: engine_push.PushResult, check: str) -> None:
    assert result.status == "refused", result.line()
    assert result.exit == engine_push.EXIT_REFUSED
    assert result.check == check, result.line()


# -- the normal flow -----------------------------------------------------------------------------------------------


def test_a_plugin_change_is_pushed_exactly_to_its_branch(world: World) -> None:
    tip = world.commit("plugin/engine/scout/wrap.py", "def wrap() -> str:\n    return 'tidy'\n")
    _git(world.clone, "branch", "other")  # another local branch: never sent
    before = world.remote_refs()

    result = world.push()

    assert result.status == "pushed", result.line()
    assert result.exit == 0
    assert (result.commits, result.files) == (1, 1)
    assert world.remote_ref() == tip
    after = world.remote_refs()
    assert set(after) == set(before) | {BRANCH}  # one new ref, nothing else moved
    assert after["refs/heads/main"] == before["refs/heads/main"]
    assert "pushed scout/tidy-wrap (1 commit, 1 file" in result.line()


def test_a_later_push_fast_forwards_the_branch(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "v2\n")
    assert world.push().status == "pushed"
    # What `git push -u` would have written: still a plain clone.
    _git(world.clone, "config", f"branch.scout/{NAME}.remote", "origin")
    _git(world.clone, "config", f"branch.scout/{NAME}.merge", BRANCH)
    tip = world.commit("plugin/engine/scout/wrap.py", "v3\n")
    assert world.push().status == "pushed"
    assert world.remote_ref() == tip


def test_a_branch_on_an_older_main_is_still_pushed(world: World, tmp_path: Path) -> None:
    other = _clone(world.upstream, tmp_path / "maintainer")
    _git(other, "switch", "-q", "main")
    (other / "README.md").write_text("# Scout, newer\n", encoding="utf-8")
    _git(other, "commit", "-qam", "main moves on")
    _git(other, "push", "-q", "origin", "main")
    tip = world.commit("plugin/engine/scout/wrap.py", "older base\n")
    assert world.push().status == "pushed"
    assert world.remote_ref() == tip


def test_the_broker_verb_pushes_and_reports_counts_only(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "via the broker\n")
    b = broker.Broker.for_vault(world.vault, world.env(), run_id="scout-broker.abc123")

    reply = b.handle({"v": broker.PROTOCOL, "verb": "engine_push", "name": NAME})

    assert reply.exit == 0, reply.stderr
    assert reply.stderr.startswith("engine push: pushed scout/tidy-wrap")
    rows = health.engine_push_rows(world.vault, since=datetime.now(UTC) - timedelta(hours=1))
    assert [(r["status"], r["branch"], r["run"]) for r in rows] == [("pushed", f"scout/{NAME}", "scout-broker.abc123")]


def test_the_broker_holds_a_run_to_its_pushes(world: World) -> None:
    owner = broker.owner_dir(world.env())
    cfg = json.loads((owner / broker.CONFIG_NAME).read_text())
    cfg["engine_push"]["max_per_run"] = 1
    (owner / broker.CONFIG_NAME).write_text(json.dumps(cfg))
    world.commit("plugin/engine/scout/wrap.py", "one\n")
    b = broker.Broker.for_vault(world.vault, world.env())
    assert b.handle({"v": broker.PROTOCOL, "verb": "engine_push", "name": NAME}).exit == 0
    world.commit("plugin/engine/scout/wrap.py", "two\n")
    again = b.handle({"v": broker.PROTOCOL, "verb": "engine_push", "name": NAME})
    assert again.exit == engine_push.EXIT_LIMIT
    assert "[limits]" in again.stderr


def test_a_scheduled_run_without_a_broker_pushes_nothing(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.commit("plugin/engine/scout/wrap.py", "no broker\n")
    env = world.env(SCOUT_MODE="dreaming", SCOUT_DATA_DIR=str(world.vault))
    env.pop(broker.ENV_SOCKET, None)
    assert broker.client_engine_push(NAME, env) == engine_push.EXIT_NOT_RUN
    assert "engine push not run" in capsys.readouterr().err
    assert world.remote_ref() is None


def test_a_broker_that_doesnt_answer_pushes_nothing(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "gone\n")
    env = world.env(SCOUT_MODE="dreaming", **{broker.ENV_SOCKET: str(tmp_path / "nobody.sock")})
    assert broker.client_engine_push(NAME, env) == engine_push.EXIT_NOT_RUN
    assert world.remote_ref() is None


def test_the_owners_own_session_is_checked_and_pushed_here(world: World) -> None:
    tip = world.commit("plugin/engine/scout/wrap.py", "owner\n")
    env = world.env(SCOUT_DATA_DIR=str(world.vault))
    env.pop("SCOUT_MODE", None)
    env.pop(broker.ENV_SOCKET, None)
    assert broker.client_engine_push(NAME, env) == 0
    assert world.remote_ref() == tip


def test_the_cli_refuses_a_name_that_isnt_one(world: World) -> None:
    result = CliRunner().invoke(
        cli.app, ["engine", "push", "Not A Name"], env=world.env(SCOUT_DATA_DIR=str(world.vault))
    )
    assert result.exit_code == engine_push.EXIT_REFUSED
    assert "[request]" in result.output


# -- #817 rounds 7–8: each bypass is refused on the objects ---------------------------------------------------------


def test_add_then_delete_of_a_kb_path_is_refused(world: World) -> None:
    world.commit("plugin/knowledge-base/people/priya.md", "renamed elsewhere\n", "add")
    (world.clone / "plugin" / "knowledge-base" / "people" / "priya.md").unlink()
    _git(world.clone, "commit", "-qam", "delete")
    result = world.push()
    _refused(result, engine_push.CHECK_PATHS)
    assert world.remote_ref() is None


def test_add_then_delete_of_vault_content_is_refused(world: World) -> None:
    world.commit("plugin/engine/tests/fixtures/notes.md", NOTE, "add")
    (world.clone / "plugin" / "engine" / "tests" / "fixtures" / "notes.md").unlink()
    _git(world.clone, "commit", "-qam", "delete")
    # The end-to-end diff is empty; the first commit still carries the note.
    assert _git(world.clone, "diff", "--stat", "origin/main", "HEAD") == ""
    _refused(world.push(), engine_push.CHECK_VAULT)
    assert world.remote_ref() is None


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


def test_copied_vault_objects_are_refused(world: World) -> None:
    src = world.vault / ".git" / "objects"
    for d in src.iterdir():
        if len(d.name) == 2:
            shutil.copytree(d, world.clone / ".git" / "objects" / d.name, dirs_exist_ok=True)
    blob = _git(world.vault, "rev-parse", "HEAD:knowledge-base/people/priya.md").strip()
    _git(world.clone, "update-index", "--add", "--cacheinfo", f"100644,{blob},plugin/engine/scout/data.md")
    _git(world.clone, "commit", "-qm", "data")
    _refused(world.push(), engine_push.CHECK_VAULT)
    assert world.remote_ref() is None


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
    assert world.remote_ref() is None


def test_a_moved_in_clone_with_a_forged_origin_main_is_refused(world: World) -> None:
    # The run's own "main": a commit that carries a note under a harmless name, set as origin/main, then a branch
    # on top. origin/main..branch looks clean; Scout's main shows the forged commit isn't Scout's.
    world.commit("plugin/engine/scout/forged.py", "# forged base\n", "forged")
    _git(world.clone, "update-ref", "refs/remotes/origin/main", "HEAD")
    world.commit("plugin/engine/scout/wrap.py", "on top\n")
    _refused(world.push(), engine_push.CHECK_BRANCH)
    assert world.remote_ref() is None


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


def test_a_symlinked_clone_folder_is_refused(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    real = tmp_path / "elsewhere"
    shutil.move(str(world.clone), str(real))
    world.clone.symlink_to(real)
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_symlinked_worktrees_folder_is_refused(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    real = tmp_path / "worktrees"
    shutil.move(str(world.clone.parent), str(real))
    world.clone.parent.symlink_to(real)
    _refused(world.push(), engine_push.CHECK_CLONE)


@pytest.mark.parametrize(
    "name",
    [
        f"{NAME}:refs/heads/main",
        f"+{NAME}",
        f"{NAME} main",
        "../tidy-wrap",
        "scout/tidy-wrap",
        "Tidy-Wrap",
        "",
        None,
        ["tidy-wrap"],
    ],
)
def test_a_name_that_could_carry_a_refspec_is_refused(world: World, name: object) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    result = engine_push.push(name, vault=world.vault, env=world.env())
    _refused(result, engine_push.CHECK_REQUEST)
    assert world.remote_ref() is None


def test_extra_request_fields_never_widen_the_push(world: World) -> None:
    tip = world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "branch", "-f", "main", "HEAD")
    b = broker.Broker.for_vault(world.vault, world.env())
    reply = b.handle(
        {
            "v": broker.PROTOCOL,
            "verb": "engine_push",
            "name": NAME,
            "force": True,
            "refspec": "+refs/heads/*:refs/heads/*",
            "refs": ["main"],
        }
    )
    assert reply.exit == 0, reply.stderr
    refs = world.remote_refs()
    assert refs[BRANCH] == tip
    assert refs["refs/heads/main"] != tip


def test_a_diverged_remote_branch_is_never_forced(world: World, tmp_path: Path) -> None:
    other = _clone(world.upstream, tmp_path / "other")
    (other / "README.md").write_text("theirs\n", encoding="utf-8")
    _git(other, "commit", "-qam", "theirs")
    _git(other, "push", "-q", "origin", f"scout/{NAME}")
    theirs = world.remote_ref()
    world.commit("plugin/engine/scout/wrap.py", "ours\n")
    result = world.push()
    assert result.status == "failed" and result.check == engine_push.CHECK_PUSH, result.line()
    assert "nothing was forced" in result.reason
    assert world.remote_ref() == theirs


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
        ("push.default", "matching"),
    ],
)
def test_a_config_a_clone_doesnt_write_is_refused(world: World, key: str, value: str) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _git(world.clone, "config", key, value)
    _refused(world.push(), engine_push.CHECK_CLONE)
    assert world.remote_ref() is None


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
    assert _git(evil, "for-each-ref") == ""


def test_the_default_origins_are_scouts_only() -> None:
    assert "https://github.com/Raven-Scout/Scout.git" in engine_push.SCOUT_URLS
    assert all("Raven-Scout/" in u for u in engine_push.SCOUT_URLS)
    assert engine_push.load_limits({"HOME": "/nonexistent"}).remote_urls == engine_push.SCOUT_URLS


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


# -- the rest of the checks ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entry", ["shallow", "info/grafts", "commondir", "worktrees/x", "objects/info/http-alternates"]
)
def test_a_git_dir_a_plain_clone_doesnt_have_is_refused(world: World, entry: str) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    path = world.clone / ".git" / entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n")
    _refused(world.push(), engine_push.CHECK_CLONE)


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
    (world.clone / "plugin" / "link").symlink_to(world.vault / "knowledge-base")
    _git(world.clone, "add", "-A")
    _git(world.clone, "commit", "-qm", "link")
    _refused(world.push(), engine_push.CHECK_PATHS)


def test_a_file_type_the_owner_doesnt_allow_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/shot.png", b"\x89PNG\r\n\x1a\n\x00\x00")
    _refused(world.push(), engine_push.CHECK_LIMITS)


def test_the_owners_size_limits_hold(world: World) -> None:
    owner = broker.owner_dir(world.env())
    cfg = json.loads((owner / broker.CONFIG_NAME).read_text())
    cfg["engine_push"].update({"max_blob_bytes": 100})
    (owner / broker.CONFIG_NAME).write_text(json.dumps(cfg))
    world.commit("plugin/engine/scout/big.py", "#" * 200 + "\n")
    _refused(world.push(), engine_push.CHECK_LIMITS)


def test_a_long_commit_message_is_refused(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n", "engine: x\n\n" + NOTE * 200)
    _refused(world.push(), engine_push.CHECK_LIMITS)


def test_a_fifo_in_the_vault_doesnt_stall_the_check(world: World) -> None:
    os.mkfifo(world.vault / "action-items" / "pipe.md")
    (world.vault / "action-items" / "loop").symlink_to("/dev/zero")
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    assert world.push().status == "pushed"


def test_the_empty_file_isnt_vault_content(world: World) -> None:
    (world.vault / "action-items" / "empty.md").write_text("")
    world.commit("plugin/engine/scout/__init__.py", "")
    assert world.push().status == "pushed"


def test_a_vault_without_git_fails_closed(world: World) -> None:
    shutil.rmtree(world.vault / ".git")
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _refused(world.push(), engine_push.CHECK_VAULT)


def test_the_broker_pushes_the_commit_it_checked(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run that moves the clone's branch after the snapshot changes nothing that is sent."""
    checked = world.commit("plugin/engine/scout/wrap.py", "checked\n")
    real = engine_push.check_vault

    def moved(git: engine_push.Git, vault: Path, objects: object) -> None:
        real(git, vault, objects)  # type: ignore[arg-type]
        world.commit("plugin/engine/scout/leak.md", NOTE, "after the checks")

    monkeypatch.setattr(engine_push, "check_vault", moved)
    assert world.push().status == "pushed"
    assert world.remote_ref() == checked


def test_the_snapshot_is_removed(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    base = broker.owner_dir(world.env()) / "engine-push"
    assert list(base.iterdir()) == []
    assert (base.stat().st_mode & 0o777) == 0o700


# -- health --------------------------------------------------------------------------------------------------------


def test_health_shows_pushes_and_refusals(world: World) -> None:
    now = datetime.now(UTC)
    world.commit("plugin/engine/scout/sample.md", NOTE)
    engine_push.record(world.vault, world.push(), run="scout-broker.r1", source="broker")
    assert health.engine_push_findings(world.vault, now=now + timedelta(seconds=5))[0].severity == "red"

    _git(world.clone, "reset", "-q", "--hard", "origin/main")
    world.commit("plugin/engine/scout/wrap.py", "clean\n")
    engine_push.record(world.vault, world.push(), run="scout-broker.r2", source="broker")
    found = {f.id: f for f in health.engine_push_findings(world.vault, now=now + timedelta(seconds=5))}
    assert "vault_content 1" in found["engine.push_refused"].summary
    assert found["engine.pushed"].summary.endswith(f"scout/{NAME}.")
    assert "Priya" not in json.dumps([f.to_dict() for f in found.values()])
    assert health.engine_push_findings(world.vault, now=now + timedelta(days=8)) == []


def test_a_plain_refusal_is_yellow(world: World) -> None:
    now = datetime.now(UTC)
    world.commit("notes/today.md", "x\n")
    engine_push.record(world.vault, world.push(), run=None, source="broker")
    (finding,) = health.engine_push_findings(world.vault, now=now + timedelta(seconds=5))
    assert finding.severity == "yellow"
    assert "paths 1" in finding.summary


# -- the clone's shape, the owner's config, and failures -----------------------------------------------------------


def _owner_config(world: World, **values: object) -> None:
    owner = broker.owner_dir(world.env())
    cfg = json.loads((owner / broker.CONFIG_NAME).read_text())
    cfg["engine_push"].update(values)
    (owner / broker.CONFIG_NAME).write_text(json.dumps(cfg))


def test_no_clone_is_refused(world: World) -> None:
    shutil.rmtree(world.clone)
    _refused(world.push(), engine_push.CHECK_CLONE)


def test_a_clone_that_is_a_file_is_refused(world: World) -> None:
    shutil.rmtree(world.clone)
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
    assert world.push().status == "pushed"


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


def test_scouts_main_out_of_reach_fails_without_a_push(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    shutil.rmtree(world.upstream)
    result = world.push()
    assert (result.status, result.check, result.exit) == ("failed", engine_push.CHECK_REMOTE, engine_push.EXIT_FAILED)


def test_a_push_the_remote_declines_fails(world: World) -> None:
    hook = world.upstream / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    result = world.push()
    assert (result.status, result.check) == ("failed", engine_push.CHECK_PUSH), result.line()
    assert "git push failed" in result.reason


def test_a_git_check_that_fails_is_a_failure(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")

    def broken(*_a: object, **_k: object) -> None:
        raise engine_push._GitFailed(128)

    monkeypatch.setattr(engine_push, "changes", broken)
    result = world.push()
    assert (result.status, result.check, result.commits) == ("failed", engine_push.CHECK_PUSH, 1)
    assert world.remote_ref() is None


def test_the_owners_commit_file_and_byte_limits_hold(world: World) -> None:
    world.commit("plugin/engine/scout/a.py", "a\n")
    world.commit("plugin/engine/scout/b.py", "bb\n")
    _owner_config(world, max_commits=1)
    _refused(world.push(), engine_push.CHECK_LIMITS)
    _owner_config(world, max_commits=30, max_files=1)
    _refused(world.push(), engine_push.CHECK_LIMITS)
    _owner_config(world, max_files=200, max_total_bytes=4)
    _refused(world.push(), engine_push.CHECK_LIMITS)
    _owner_config(world, max_total_bytes=1 << 20)
    assert world.push().status == "pushed"


def test_any_file_type_when_the_owner_allows_it(world: World) -> None:
    _owner_config(world, suffixes=None)
    world.commit("plugin/engine/scout/shot.png", b"\x89PNG\r\n\x1a\n\x00\x00")
    assert world.push().status == "pushed"


def test_a_dotfile_change_is_its_own_type(world: World) -> None:
    world.commit("plugin/.gitignore", "*.pyc\n")
    assert world.push().status == "pushed"


def test_malformed_owner_limits_fall_back_to_defaults(world: World) -> None:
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
                    "max_commits": True,
                    "max_files": -1,
                    "suffixes": [".PY"],
                }
            }
        )
    )
    limits = engine_push.load_limits(world.env())
    assert limits.remote_urls == default.remote_urls  # one bad URL voids the list
    assert (limits.max_commits, limits.max_files) == (default.max_commits, default.max_files)
    assert limits.suffixes == frozenset({".py"})
    (owner / broker.CONFIG_NAME).write_text(json.dumps({"engine_push": {"suffixes": "all"}}))
    assert engine_push.load_limits(world.env()).suffixes == default.suffixes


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
    assert world.push().status == "pushed"


def test_a_vault_too_large_to_walk_fails_closed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine_push, "VAULT_WALK_MAX_FILES", 2)
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    _refused(world.push(), engine_push.CHECK_VAULT)


def test_a_vault_that_is_only_part_of_a_repository_fails_closed(world: World) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    result = engine_push.push(NAME, vault=world.vault / "knowledge-base", env=world.env())
    _refused(result, engine_push.CHECK_VAULT)


def test_a_snapshot_folder_that_isnt_the_brokers_fails(world: World, tmp_path: Path) -> None:
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    base = broker.owner_dir(world.env()) / "engine-push"
    (tmp_path / "elsewhere").mkdir()
    base.symlink_to(tmp_path / "elsewhere")
    result = world.push()
    assert (result.status, result.check) == ("failed", engine_push.CHECK_PUSH)


def test_old_snapshots_are_swept(world: World) -> None:
    base = broker.owner_dir(world.env()) / "engine-push"
    old = base / "snap.old"
    old.mkdir(parents=True)
    os.utime(old, (0, 0))
    fresh = base / "snap.fresh"
    fresh.mkdir()
    world.commit("plugin/engine/scout/wrap.py", "x\n")
    world.push()
    assert not old.exists() and fresh.exists()


def test_an_unwritable_event_log_never_fails_a_push(world: World) -> None:
    shutil.rmtree(world.vault / ".scout-logs")
    (world.vault / ".scout-logs").write_text("not a folder")
    result = engine_push.PushResult(0, "pushed", name=NAME)
    engine_push.record(world.vault, result, run=None, source="broker")  # no raise
