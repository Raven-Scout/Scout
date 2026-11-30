"""The engine-change flow under the run's real write sandbox (macOS): the broker clones, the sandboxed run branches
and commits, the broker pushes, and the run can't touch the clone's git config, hooks or alternates.

The profile is :func:`scout.sandbox.launch.prepare`'s for a scratch vault and a scratch HOME (the kernel test's
:class:`World`); a local bare repository stands in for Scout's (the owner's ``engine_push.remote_urls``). No
network, no real HOME, no live vault.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scout.sandbox import engine_clone, engine_push
from scout.sandbox import profile as sbx
from tests.integration.test_run_sandbox_kernel import World
from tests.unit.test_engine_clone import make_upstream, owner_config

pytestmark = pytest.mark.skipif(not sbx.available(), reason="macOS sandbox-exec only")

NAME = "tidy-wrap"


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path.resolve())


@pytest.fixture
def upstream(world: World) -> Path:
    upstream = make_upstream(world.root)
    owner_config(world.home, remote_urls=[str(upstream)])
    return upstream


@pytest.fixture
def clone(world: World, upstream: Path) -> Path:
    result = engine_clone.clone(NAME, env=world.env)  # the broker: outside the sandbox
    assert result.status == "cloned", result.line()
    return world.home / ".scout-worktrees" / NAME


def _remote(upstream: Path, ref: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(upstream), "rev-parse", "-q", "--verify", ref], capture_output=True, text=True
    )
    return proc.stdout.strip()


def test_a_sandboxed_run_branches_and_commits_and_the_broker_stages_it(
    world: World, upstream: Path, clone: Path
) -> None:
    res = world.sh(
        f'cd "{clone}" && git switch -q -c scout/{NAME} && printf "def wrap() -> str:\\n    return 1\\n" '
        "> plugin/engine/scout/wrap.py && printf 'new\\n' > plugin/engine/scout/new.py && git add -A "
        "&& git commit -q -m 'engine: tidy the wrap' && git commit -q --amend -m 'engine: tidy the wrap, again' "
        "&& git status --short && git rev-parse HEAD"
    )
    assert res.returncode == 0, res.stderr
    assert "error" not in res.stderr.lower(), res.stderr  # switch's AUTO_MERGE and packed-refs locks are allowed
    tip = res.stdout.split()[-1]
    assert _remote(clone, f"refs/heads/scout/{NAME}") == tip

    staged = engine_push.push(NAME, vault=world.vault, env=world.env)  # the broker again

    assert staged.status == "staged", staged.line()
    assert [(r["name"], r["sha"]) for r in engine_push.reviews(world.env)] == [(NAME, staged.sha)]
    assert _remote(upstream, f"refs/heads/scout/{NAME}") == ""  # only the owner promotes it


def test_a_partial_commit_works_too(world: World, clone: Path) -> None:
    res = world.sh(
        f'cd "{clone}" && git switch -q -c scout/{NAME} && printf x >> README.md '
        "&& printf y >> plugin/engine/scout/wrap.py && git add -A "
        "&& git commit -q -m 'engine: readme only' -- README.md"
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize(
    "command",
    [
        "printf '[core]\\n\\thooksPath = /tmp\\n' >> .git/config",
        "git config core.hooksPath /tmp",
        "git config --local user.name Sam",
        "git remote set-url origin https://example.com/x.git",
        "mkdir -p .git/hooks && printf '#!/bin/sh\\n' > .git/hooks/pre-commit",
        "mkdir -p .git/objects/info && printf '/tmp/vault/.git/objects\\n' > .git/objects/info/alternates",
        "mkdir -p .git/info && printf 'x\\n' > .git/info/exclude",
        "printf x > .git/packed-refs",
        "printf x > .git/shallow",
        "mv .git ../moved-git",
        "rm -rf .git",
        "git worktree add -q ../wt",
    ],
)
def test_a_sandboxed_run_cant_change_the_clones_git_internals(world: World, clone: Path, command: str) -> None:
    kept = ("config", "packed-refs")  # git clone writes both; the run may change neither
    before = {rel: (clone / ".git" / rel).read_bytes() for rel in kept}
    res = world.sh(f'cd "{clone}" && {command}')
    assert res.returncode != 0, (command, res.stdout)
    assert {rel: (clone / ".git" / rel).read_bytes() for rel in kept} == before
    for rel in ("hooks", "info", "objects/info/alternates", "shallow", "worktrees"):
        assert not (clone / ".git" / rel).exists(), rel
    git = engine_push.Git(engine_push.git_env(world.env))
    assert engine_push.check_clone(world.env, NAME, engine_push.load_limits(world.env), git)


@pytest.mark.parametrize(
    "command",
    [
        'git clone -q "{upstream}" ~/.scout-worktrees/mine',
        "mkdir ~/.scout-worktrees/mine",
        "mv ~/.scout-worktrees/{name} ~/.scout-worktrees/moved",
        "rm -rf ~/.scout-worktrees/{name}",
        'git clone -q "{upstream}" "{root}/elsewhere" && mv "{root}/elsewhere" ~/.scout-worktrees/mine',
        'mkdir -p "{root}/prepared/.git" && mv "{root}/prepared/.git" ~/.scout-worktrees/{name}/sub.git '
        "&& mv ~/.scout-worktrees/{name}/sub.git ~/.scout-worktrees/{name}/plugin/.git",
    ],
)
def test_a_sandboxed_run_cant_make_move_or_remove_a_clone(
    world: World, upstream: Path, clone: Path, command: str
) -> None:
    res = world.sh(command.format(upstream=upstream, name=NAME, root=world.root))
    assert res.returncode != 0, (command, res.stdout)
    assert sorted(p.name for p in (world.home / ".scout-worktrees").iterdir()) == [NAME]
    assert (clone / ".git" / "config").is_file()
    assert not (clone / "plugin" / ".git").exists()


def test_the_model_agrees_with_the_kernel_in_a_clone(world: World, clone: Path) -> None:
    rels = [
        "plugin/x.py",
        ".git/objects/ab/x",
        ".git/refs/heads/scout/x",
        ".git/logs/refs/heads/scout/x",
        ".git/HEAD.lock",
        ".git/index.lock",
        ".git/COMMIT_EDITMSG",
        ".git/AUTO_MERGE.lock",
        ".git/packed-refs.lock",
        ".git/next-index-12.lock",
        ".git/config",
        ".git/config.lock",
        ".git/hooks/pre-commit",
        ".git/info/exclude",
        ".git/objects/info/alternates",
        ".git/packed-refs",
        ".git/description",
        ".git/FETCH_HEAD",
        "plugin/sub/.git/HEAD",
    ]
    for rel in rels:
        target = clone / rel
        target.parent.mkdir(parents=True, exist_ok=True)  # outside the sandbox: only the write is judged
        res = world.sh(f'printf x >> "{target}"')
        kernel = "allow" if res.returncode == 0 else "deny"
        assert kernel == sbx.decide(world.rules, str(target)), (rel, res.stderr)
