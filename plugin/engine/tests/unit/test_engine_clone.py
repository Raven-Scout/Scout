"""The run broker's ``engine_clone`` verb (scout.sandbox.engine_clone): a sandboxed run's clone of Scout's repository
is made for it, from Scout's URL only, with a config holding only what ``git clone`` writes and no hooks.

A local bare repository stands in for GitHub (the owner's ``engine_push.remote_urls``); nothing here touches the
network. The sandbox's rules for the clone are checked against :func:`scout.sandbox.profile.decide` here and against
the kernel in ``tests/integration/test_engine_clone_sandbox.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import cli
from scout.sandbox import broker, engine_clone, engine_push
from scout.sandbox import profile as sbx
from scout.scripts import engine_pointer

NAME = "tidy-wrap"
GIT_ID = {
    "GIT_AUTHOR_NAME": "Alex",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Alex",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
}
# What `git clone` writes into a clone's config, and nothing else (git 2.3x–2.5x; core.symlinks off macOS).
CLONE_KEYS = {
    "core.repositoryformatversion",
    "core.filemode",
    "core.bare",
    "core.logallrefupdates",
    "core.ignorecase",
    "core.precomposeunicode",
    "core.symlinks",
    "remote.origin.url",
    "remote.origin.fetch",
    "branch.main.remote",
    "branch.main.merge",
}


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    env = {**os.environ, **GIT_ID, "GIT_CONFIG_NOSYSTEM": "1"}
    proc = subprocess.run(["git", "-C", str(cwd), *args], env=env, capture_output=True, text=True, check=False)
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {proc.stderr}")
    return proc.stdout


def make_upstream(tmp: Path) -> Path:
    seed = tmp / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    for rel, text in {
        "README.md": "# Scout\n",
        "plugin/engine/scout/wrap.py": "def wrap() -> str:\n    return 'w'\n",
    }.items():
        (seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (seed / rel).write_text(text, encoding="utf-8")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-qm", "seed")
    upstream = tmp / "upstream.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(upstream)], check=True, capture_output=True)
    return upstream


def make_vault(tmp: Path) -> Path:
    vault = tmp / "vault"
    (vault / ".scout-logs").mkdir(parents=True)
    _git(vault, "init", "-q", "-b", "main")
    (vault / ".gitignore").write_text(".scout-logs/\n", encoding="utf-8")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "seed")
    return vault


def owner_config(home: Path, **section: object) -> None:
    owner = broker.owner_dir({"HOME": str(home)})
    owner.mkdir(parents=True, exist_ok=True)
    (owner / broker.CONFIG_NAME).write_text(json.dumps({"engine_push": section}), encoding="utf-8")


@dataclass
class World:
    home: Path
    upstream: Path
    vault: Path

    def env(self, **extra: str) -> dict[str, str]:
        return {**os.environ, "HOME": str(self.home), **extra}

    @property
    def clone(self) -> Path:
        return self.home / ".scout-worktrees" / NAME

    def make(self, name: object = NAME) -> engine_clone.CloneResult:
        return engine_clone.clone(name, env=self.env())


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    home = Path(os.path.realpath(os.environ["HOME"]))
    upstream = make_upstream(tmp_path)
    owner_config(home, remote_urls=[str(upstream)])
    yield World(home, upstream, make_vault(tmp_path))


def _config(repo: Path) -> dict[str, str]:
    out = _git(repo, "config", "--file", str(repo / ".git" / "config"), "--list")
    return dict(line.split("=", 1) for line in out.splitlines())


# -- the clone -----------------------------------------------------------------------------------------------------


def test_the_broker_makes_a_plain_clone_of_scouts_main(world: World) -> None:
    result = world.make()

    assert (result.exit, result.status) == (0, "cloned"), result.line()
    assert result.line().startswith(f"engine clone: made ~/.scout-worktrees/{NAME}")
    config = _config(world.clone)
    assert set(config) <= CLONE_KEYS
    assert config["remote.origin.url"] == str(world.upstream)
    assert config["remote.origin.fetch"] == "+refs/heads/*:refs/remotes/origin/*"
    dotgit = world.clone / ".git"
    assert not (dotgit / "hooks").exists() and not (dotgit / "info").exists()
    assert (dotgit / "HEAD").read_text().strip() == "ref: refs/heads/main"
    assert (world.clone / "plugin" / "engine" / "scout" / "wrap.py").is_file()
    # Nothing is left in the broker's staging folder.
    assert list((broker.owner_dir(world.env()) / "engine-clone").iterdir()) == []


def test_the_clone_branches_commits_and_is_staged_by_the_broker(world: World) -> None:
    started = time.time()
    assert engine_clone.clone(NAME, env=world.env(), not_before=started).exit == 0
    _git(world.clone, "switch", "-q", "-c", f"scout/{NAME}")
    (world.clone / "plugin" / "engine" / "scout" / "wrap.py").write_text("def wrap() -> str:\n    return 'x'\n")
    _git(world.clone, "commit", "-qam", "engine: tidy the wrap")
    before = _git(world.upstream, "for-each-ref")

    staged = engine_push.push(NAME, vault=world.vault, env=world.env(), not_before=started)

    assert staged.status == "staged", staged.line()
    assert [(r["name"], r["sha"]) for r in engine_push.reviews(world.env())] == [(NAME, staged.sha)]
    assert _git(world.upstream, "for-each-ref") == before  # nothing reaches Scout's repository: the owner promotes


def test_a_clone_made_before_this_run_is_refused_for_a_run(world: World) -> None:
    assert world.make().exit == 0
    later = engine_clone.clone(NAME, env=world.env(), not_before=time.time() + 3600)
    assert (later.status, later.check) == ("refused", engine_clone.CHECK_FOLDER), later.line()
    assert "made in this run" in later.reason


def test_an_old_git_is_refused_before_it_clones(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine_push, "git_version", lambda _git: (2, 39, 3))
    result = world.make()
    assert (result.status, result.check) == ("refused", engine_push.CHECK_GIT), result.line()
    assert not world.clone.exists()


def test_a_plain_clone_already_there_is_handed_back(world: World) -> None:
    assert world.make().exit == 0
    (world.clone / "work.txt").write_text("in progress\n")
    again = world.make()
    assert (again.exit, again.status) == (0, "exists"), again.line()
    assert (world.clone / "work.txt").read_text() == "in progress\n"


@pytest.mark.parametrize("kind", ["empty", "files", "repo", "hooked", "file"])
def test_a_folder_there_that_isnt_a_plain_clone_is_refused_and_kept(world: World, kind: str) -> None:
    target = world.clone
    target.parent.mkdir(parents=True)
    if kind == "file":
        target.write_text("mine\n")
    else:
        target.mkdir()
        if kind == "files":
            (target / "notes.md").write_text("mine\n")
        elif kind == "repo":
            _git(target, "init", "-q")
        elif kind == "hooked":
            subprocess.run(["git", "clone", "-q", str(world.upstream), str(target)], check=True, capture_output=True)
            hook = target / ".git" / "hooks" / "post-checkout"
            hook.write_text("#!/bin/sh\n")
    before = sorted(str(p.relative_to(target.parent)) for p in target.parent.rglob("*"))

    result = world.make()

    assert (result.status, result.check) == ("refused", engine_clone.CHECK_FOLDER), result.line()
    assert result.exit == engine_clone.EXIT_REFUSED
    assert sorted(str(p.relative_to(target.parent)) for p in target.parent.rglob("*")) == before


@pytest.mark.parametrize(
    "name",
    [
        "",
        "-x",
        "Tidy",
        "a" * 42,
        "a/b",
        "../x",
        "x y",
        ".x",
        "x.y",
        "x_y",
        "x\n",
        "scout/x",
        "fix-",
        "a--b",
        None,
        ["x"],
        7,
    ],
)
def test_a_name_that_isnt_one_is_refused(world: World, name: object) -> None:
    result = world.make(name)
    assert (result.status, result.check) == ("refused", engine_clone.CHECK_REQUEST), result.line()
    assert not (world.home / ".scout-worktrees").exists()


@pytest.mark.parametrize("name", ["0", "a" * 41, "fix-the-wrap", "v2-3"])
def test_the_names_the_pattern_allows_are_cloned(world: World, name: str) -> None:
    assert world.make(name).status == "cloned"


def test_a_symlinked_worktrees_folder_is_refused(world: World, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (world.home / ".scout-worktrees").symlink_to(elsewhere)
    result = world.make()
    assert (result.status, result.check) == ("refused", engine_clone.CHECK_FOLDER), result.line()
    assert list(elsewhere.iterdir()) == []


def test_a_symlinked_clone_folder_is_refused(world: World, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    world.clone.parent.mkdir()
    world.clone.symlink_to(elsewhere)
    result = world.make()
    assert (result.status, result.check) == ("refused", engine_clone.CHECK_FOLDER), result.line()
    assert list(elsewhere.iterdir()) == []


def test_a_home_reached_through_a_symlink_is_refused(world: World, tmp_path: Path) -> None:
    link = tmp_path / "home-link"
    link.symlink_to(world.home)
    result = engine_clone.clone(NAME, env=world.env(HOME=str(link)))
    assert (result.status, result.check) == ("refused", engine_clone.CHECK_FOLDER), result.line()
    assert not world.clone.exists()


def test_a_name_taken_while_the_clone_is_made_is_never_written_through(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    real = engine_clone._clone

    def racing(git: engine_push.Git, url: str, dest: Path, creds: tuple[str, ...]) -> None:
        real(git, url, dest, creds)
        world.clone.symlink_to(elsewhere)  # the run takes the name mid-clone

    monkeypatch.setattr(engine_clone, "_clone", racing)
    result = world.make()
    assert (result.status, result.check) == ("refused", engine_clone.CHECK_FOLDER), result.line()
    assert world.clone.is_symlink() and list(elsewhere.iterdir()) == []


def test_a_clone_that_fails_leaves_nothing(world: World) -> None:
    owner_config(world.home, remote_urls=[str(world.home / "missing.git")])
    result = world.make()
    assert (result.status, result.check, result.exit) == ("failed", engine_clone.CHECK_SOURCE, 1), result.line()
    assert not world.clone.exists()
    assert list((broker.owner_dir(world.env()) / "engine-clone").iterdir()) == []


def test_a_hook_in_the_upstream_or_the_owners_template_never_reaches_the_clone(world: World) -> None:
    template = world.home / "tmpl" / "hooks"
    template.mkdir(parents=True)
    (template / "post-checkout").write_text('#!/bin/sh\ntouch "$HOME/ran"\n')
    (template / "post-checkout").chmod(0o755)
    (world.home / ".gitconfig").write_text(
        f"[init]\n\ttemplateDir = {template.parent}\n[core]\n\thooksPath = {template}\n"
    )
    assert world.make().status == "cloned"
    assert not (world.clone / ".git" / "hooks").exists()
    assert not (world.home / "ran").exists()
    assert set(_config(world.clone)) <= CLONE_KEYS


# -- the source ----------------------------------------------------------------------------------------------------


def _pointer(home: Path, root: Path) -> None:
    engine_pointer.write_pointer(
        engine_pointer.EnginePointer(
            version="0.0.0", engine_root=str(root), python="/usr/bin/python3", scoutctl="/usr/bin/true",
            vault=str(home / "vault"), managed_by="dev", written_at="2026-11-28T00:00:00Z",
        ),
        home=home,
    )  # fmt: skip


def _checkout(tmp: Path, origin: str, *extra: tuple[str, str]) -> Path:
    root = tmp / "checkout"
    (root / "plugin").mkdir(parents=True)
    _git(root, "init", "-q")
    _git(root, "remote", "add", "origin", origin)
    for key, value in extra:
        _git(root, "config", key, value)
    return root / "plugin"


def _url(env: dict[str, str], limits: engine_push.PushLimits | None = None) -> str:
    return engine_clone.source_url(env, limits or engine_push.PushLimits(), engine_push.Git(engine_push.git_env(env)))


def test_the_canonical_url_without_an_engine_checkout(tmp_path: Path) -> None:
    assert _url({"HOME": str(tmp_path)}) == "https://github.com/Raven-Scout/Scout.git"


def test_the_engine_checkouts_origin_when_it_is_scouts(tmp_path: Path) -> None:
    _pointer(tmp_path, _checkout(tmp_path, "git@github.com:Raven-Scout/Scout.git"))
    assert _url({"HOME": str(tmp_path)}) == "git@github.com:Raven-Scout/Scout.git"


@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com/Raven-Scout/scout-plugin.git",  # redirects, but #817's gate takes only Scout's own
        "https://github.com/example-org/Scout.git",
        "/tmp/elsewhere.git",
        "https://github.com/Raven-Scout/Scout.git/",
    ],
)
def test_another_origin_never_becomes_the_source(tmp_path: Path, origin: str) -> None:
    _pointer(tmp_path, _checkout(tmp_path, origin))
    assert _url({"HOME": str(tmp_path)}) == "https://github.com/Raven-Scout/Scout.git"


@pytest.mark.parametrize("key", ["url.https://example.com/.insteadOf", "url.git@example.com:.pushInsteadOf"])
def test_a_checkout_that_rewrites_urls_is_never_the_source(tmp_path: Path, key: str) -> None:
    _pointer(tmp_path, _checkout(tmp_path, "git@github.com:Raven-Scout/Scout.git", (key, "git@github.com:")))
    assert _url({"HOME": str(tmp_path)}) == "https://github.com/Raven-Scout/Scout.git"


def test_the_owners_stand_in_replaces_scouts_url(tmp_path: Path) -> None:
    limits = engine_push.PushLimits(remote_urls=frozenset({"/b.git", "/a.git"}))
    assert _url({"HOME": str(tmp_path)}, limits) == "/a.git"
    _pointer(tmp_path, _checkout(tmp_path, "/b.git"))
    assert _url({"HOME": str(tmp_path)}, limits) == "/b.git"


# -- the broker, the client and the CLI ----------------------------------------------------------------------------


def test_the_broker_verb_clones_and_records_it(world: World) -> None:
    b = broker.Broker.for_vault(world.vault, world.env(), run_id="scout-broker.abc123")
    reply = b.handle({"v": broker.PROTOCOL, "verb": "engine_clone", "name": NAME})
    assert reply.exit == 0, reply.stderr
    assert reply.stderr.startswith(f"engine clone: made ~/.scout-worktrees/{NAME}")
    rows = [
        json.loads(line)
        for f in sorted((world.vault / ".scout-logs").glob("schedule-events-*.jsonl"))
        for line in f.read_text().splitlines()
    ]
    clones = [r for r in rows if r.get("kind") == engine_clone.EVENT]
    assert [r["payload"] for r in clones] == [
        {"status": "cloned", "check": "", "name": NAME, "run": "scout-broker.abc123"}
    ]
    # The broker's own log too (a run can't write it), apart from engine push's, which health reads as pushes.
    own = engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME
    assert [json.loads(line)["payload"]["status"] for line in own.read_text().splitlines()] == ["cloned"]
    assert not (engine_push.push_dir(world.env()) / engine_push.EVENTS_NAME).exists()


def test_the_broker_holds_a_run_to_its_clones(world: World) -> None:
    owner_config(world.home, remote_urls=[str(world.upstream)], max_per_run=1)
    b = broker.Broker.for_vault(world.vault, world.env())
    assert b.handle({"v": broker.PROTOCOL, "verb": "engine_clone", "name": NAME}).exit == 0
    again = b.handle({"v": broker.PROTOCOL, "verb": "engine_clone", "name": "other"})
    assert again.exit == engine_clone.EXIT_LIMIT and "[limits]" in again.stderr
    assert not (world.home / ".scout-worktrees" / "other").exists()


def test_the_broker_refuses_a_bad_name_as_a_refusal(world: World) -> None:
    b = broker.Broker.for_vault(world.vault, world.env())
    reply = b.handle({"v": broker.PROTOCOL, "verb": "engine_clone", "name": "../x"})
    assert reply.exit == engine_clone.EXIT_REFUSED and "[request]" in reply.stderr


def test_a_scheduled_run_without_a_broker_clones_nothing(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    env = world.env(SCOUT_MODE="dreaming", SCOUT_DATA_DIR=str(world.vault))
    env.pop(broker.ENV_SOCKET, None)
    assert broker.client_engine_clone(NAME, env) == engine_clone.EXIT_NOT_RUN
    assert "engine clone not run" in capsys.readouterr().err
    assert not world.clone.exists()


def test_a_broker_that_doesnt_answer_clones_nothing(world: World, tmp_path: Path) -> None:
    env = world.env(SCOUT_MODE="dreaming", **{broker.ENV_SOCKET: str(tmp_path / "nobody.sock")})
    assert broker.client_engine_clone(NAME, env) == engine_clone.EXIT_NOT_RUN
    assert not world.clone.exists()


def test_the_owners_own_session_clones_here(world: World) -> None:
    env = world.env(SCOUT_DATA_DIR=str(world.vault))
    for key in ("SCOUT_MODE", "SCOUT_READER", broker.ENV_SOCKET):
        env.pop(key, None)
    assert broker.client_engine_clone(NAME, env) == 0
    assert (world.clone / ".git").is_dir()


def test_a_sandboxed_owner_session_clones_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(broker, "_sandboxed", lambda: True)
    env = world.env(SCOUT_DATA_DIR=str(world.vault))
    for key in ("SCOUT_MODE", "SCOUT_READER", broker.ENV_SOCKET):
        env.pop(key, None)
    assert broker.client_engine_clone(NAME, env) == engine_clone.EXIT_NOT_RUN
    assert "this process runs in a sandbox" in capsys.readouterr().err
    assert not world.clone.exists()


def test_an_owner_session_that_cant_write_the_brokers_folder_clones_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no(env: object) -> None:
        raise engine_push.Refusal(engine_push.CHECK_OWNER, "no", exit_code=engine_push.EXIT_NOT_RUN)

    monkeypatch.setattr(engine_push, "owner_probe", no)
    env = world.env(SCOUT_DATA_DIR=str(world.vault))
    for key in ("SCOUT_MODE", "SCOUT_READER", broker.ENV_SOCKET):
        env.pop(key, None)
    assert broker.client_engine_clone(NAME, env) == engine_clone.EXIT_NOT_RUN
    assert not world.clone.exists()


def test_the_cli_refuses_a_name_that_isnt_one(world: World) -> None:
    result = CliRunner().invoke(
        cli.app, ["engine", "clone", "Not A Name"], env=world.env(SCOUT_DATA_DIR=str(world.vault))
    )
    assert result.exit_code == engine_clone.EXIT_REFUSED
    assert "[request]" in result.output


# -- the sandbox's rules for a clone (the model; the kernel agrees in the integration test) ------------------------


def _rules(home: Path) -> list[sbx.Rule]:
    return sbx.engine_clone_rules({"HOME": str(home)})


@pytest.mark.parametrize(
    "rel",
    [
        "plugin/engine/scout/wrap.py",
        "new-folder/new.md",
        ".gitignore",
        ".github/workflows/ci.yml",
        ".git/objects/ab/cdef",
        ".git/objects/ab/tmp_obj_x",
        ".git/objects/pack/pack-1.pack",
        ".git/refs/heads/scout/tidy-wrap",
        ".git/refs/heads/scout/tidy-wrap.lock",
        ".git/logs/HEAD",
        ".git/logs/refs/heads/scout/tidy-wrap",
        ".git/HEAD",
        ".git/HEAD.lock",
        ".git/index",
        ".git/index.lock",
        ".git/COMMIT_EDITMSG",
        ".git/AUTO_MERGE.lock",
        ".git/packed-refs.lock",
        ".git/next-index-123.lock",
    ],
)
def test_the_work_tree_and_what_switch_and_commit_write_are_allowed(tmp_path: Path, rel: str) -> None:
    path = str(tmp_path / ".scout-worktrees" / NAME / rel)
    assert sbx.decide(_rules(tmp_path), path) == "allow"


@pytest.mark.parametrize(
    "rel",
    [
        "",  # the clone itself: no new, moved-in or removed clone
        ".git",
        ".git/config",
        ".git/config.lock",
        ".git/hooks/pre-commit",
        ".git/hooks",
        ".git/info/exclude",
        ".git/info/attributes",
        ".git/info/grafts",
        ".git/objects/info/alternates",
        ".git/objects/info/http-alternates",
        ".git/objects/info",
        ".git/objects",
        ".git/refs",
        ".git/packed-refs",
        ".git/description",
        ".git/shallow",
        ".git/commondir",
        ".git/config.worktree",
        ".git/worktrees/x/gitdir",
        ".git/modules/x/config",
        ".git/FETCH_HEAD",
        ".git/ORIG_HEAD",
        ".git/AUTO_MERGE",
        ".git/next-index-x.lock",
        ".GIT/Config",
        "plugin/.git",
        "plugin/sub/.git/config",
        "plugin/sub/.git/HEAD",
    ],
)
def test_the_clones_git_internals_are_denied(tmp_path: Path, rel: str) -> None:
    path = str(tmp_path / ".scout-worktrees" / NAME / rel).rstrip("/")
    assert sbx.decide(_rules(tmp_path), path) == "deny"


def test_the_folder_of_clones_and_its_entries_are_denied(tmp_path: Path) -> None:
    rules = _rules(tmp_path)
    assert sbx.decide(rules, str(tmp_path / ".scout-worktrees")) == "deny"
    assert sbx.decide(rules, str(tmp_path / ".scout-worktrees" / "stray.txt")) == "deny"
    assert sbx.decide(rules, str(tmp_path / "elsewhere" / ".git" / "HEAD")) == "allow"  # only the clones' rules


def test_the_full_profile_keeps_a_clones_config_and_hooks_denied(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    rules = sbx.build_rules(None, {"HOME": str(home), "PATH": "/usr/bin:/bin"})
    clone = home / ".scout-worktrees" / NAME
    assert sbx.decide(rules, str(clone / ".git" / "config")) == "deny"
    assert sbx.decide(rules, str(clone / ".git" / "hooks" / "pre-push")) == "deny"
    assert sbx.decide(rules, str(clone / ".git" / "objects" / "info" / "alternates")) == "deny"
    assert sbx.decide(rules, str(clone / ".git" / "refs" / "heads" / "scout" / NAME)) == "allow"
    assert sbx.decide(rules, str(clone / "plugin" / "x.py")) == "allow"


# -- the edges -----------------------------------------------------------------------------------------------------


def test_an_existing_clone_says_so(world: World) -> None:
    assert world.make().exit == 0
    assert "is already a plain clone of Scout's" in world.make().line()


def test_a_relative_home_is_refused(world: World) -> None:
    result = engine_clone.clone(NAME, env=world.env(HOME="relative/home"))
    assert (result.status, result.check) == ("refused", engine_clone.CHECK_FOLDER), result.line()


def test_a_worktrees_folder_that_cant_be_made_fails(world: World) -> None:
    world.home.chmod(0o555)
    try:
        result = world.make()
    finally:
        world.home.chmod(0o755)
    assert (result.status, result.check, result.exit) == ("failed", engine_clone.CHECK_FOLDER, 1), result.line()


def test_a_symlink_is_never_opened_as_a_folder(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    with pytest.raises(engine_push.Refusal):
        engine_clone._open_dir(tmp_path / "link", "folder")


def test_a_rename_that_fails_leaves_nothing(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise OSError(18, "cross-device")

    monkeypatch.setattr(engine_clone, "rename_no_replace", refuse)
    result = world.make()
    assert (result.status, result.check, result.exit) == ("failed", engine_clone.CHECK_FOLDER, 1), result.line()
    assert not world.clone.exists()
    assert list((broker.owner_dir(world.env()) / "engine-clone").iterdir()) == []


def test_an_empty_folder_made_while_the_clone_is_made_is_kept_never_replaced(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = engine_clone._clone

    def racing(git: engine_push.Git, url: str, dest: Path, creds: tuple[str, ...]) -> None:
        real(git, url, dest, creds)
        world.clone.mkdir()  # an empty folder: a plain rename would replace it with the clone

    monkeypatch.setattr(engine_clone, "_clone", racing)
    result = world.make()
    assert (result.status, result.check, result.exit) == ("refused", engine_clone.CHECK_FOLDER, 2), result.line()
    assert world.clone.is_dir() and list(world.clone.iterdir()) == []


def test_the_rename_never_replaces_anything(tmp_path: Path) -> None:
    src_dir, dst_dir = tmp_path / "src", tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()
    (src_dir / "repo").mkdir()
    (src_dir / "repo" / "x").write_text("x\n")
    for kind in ("empty folder", "file", "link"):
        target = dst_dir / "name"
        if kind == "empty folder":
            target.mkdir()
        elif kind == "file":
            target.write_text("mine\n")
        else:
            target.symlink_to(tmp_path / "nowhere")
        src_fd, dst_fd = os.open(src_dir, os.O_RDONLY), os.open(dst_dir, os.O_RDONLY)
        try:
            with pytest.raises(FileExistsError):
                engine_clone.rename_no_replace(src_fd, "repo", dst_fd, "name")
        finally:
            os.close(src_fd)
            os.close(dst_fd)
        assert (src_dir / "repo" / "x").is_file(), kind
        if kind == "empty folder":
            target.rmdir()
        else:
            target.unlink()
    src_fd, dst_fd = os.open(src_dir, os.O_RDONLY), os.open(dst_dir, os.O_RDONLY)
    try:
        engine_clone.rename_no_replace(src_fd, "repo", dst_fd, "name")
        with pytest.raises(OSError) as missing:
            engine_clone.rename_no_replace(src_fd, "repo", dst_fd, "other")
    finally:
        os.close(src_fd)
        os.close(dst_fd)
    assert (dst_dir / "name" / "x").read_text() == "x\n"
    assert not isinstance(missing.value, FileExistsError)


@pytest.mark.parametrize("where", ["mkdir", "mkdtemp"])
def test_a_staging_folder_that_cant_be_made_fails_without_a_path(
    world: World, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device", str(world.home / "secret-path"))

    if where == "mkdir":
        monkeypatch.setattr(engine_clone, "_private_dir", boom)
    else:
        monkeypatch.setattr(engine_clone.tempfile, "mkdtemp", boom)
    b = broker.Broker.for_vault(world.vault, world.env())
    reply = b.handle({"v": broker.PROTOCOL, "verb": "engine_clone", "name": NAME})
    assert reply.exit == engine_clone.EXIT_FAILED, reply.stderr
    assert "engine clone failed [folder]" in reply.stderr
    assert "secret-path" not in reply.stderr and str(world.home) not in reply.stderr
    assert not world.clone.exists()
    logged = (engine_push.push_dir(world.env()) / engine_clone.EVENTS_NAME).read_text()
    assert "secret-path" not in logged and '"failed"' in logged


def test_a_staging_folder_that_isnt_the_brokers_fails(world: World, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (broker.owner_dir(world.env()) / "engine-clone").symlink_to(elsewhere)
    result = world.make()
    assert (result.status, result.check, result.exit) == ("failed", engine_clone.CHECK_FOLDER, 1), result.line()
    assert list(elsewhere.iterdir()) == []


def test_an_unwritable_log_never_fails_a_clone(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout import events

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(events, "append_event", boom)
    engine_clone.record(
        world.vault, engine_clone.CloneResult(0, "cloned", name=NAME), run=None, source="test", env=world.env()
    )


def test_an_unreadable_engine_pointer_means_the_canonical_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout import engine_checkout

    def boom(*, home: Path) -> Path:
        raise RuntimeError("bad pointer")

    monkeypatch.setattr(engine_checkout, "live_engine_root", boom)
    assert _url({"HOME": str(tmp_path)}) == "https://github.com/Raven-Scout/Scout.git"


def test_a_checkout_with_a_gitfile_or_no_config_means_the_canonical_url(tmp_path: Path) -> None:
    gitfile = tmp_path / "linked"
    gitfile.mkdir()
    (gitfile / ".git").write_text("gitdir: /elsewhere/.git\n")
    _pointer(tmp_path, gitfile)
    assert _url({"HOME": str(tmp_path)}) == "https://github.com/Raven-Scout/Scout.git"
    bare = tmp_path / "no-config"
    (bare / ".git").mkdir(parents=True)
    _pointer(tmp_path, bare)
    assert _url({"HOME": str(tmp_path)}) == "https://github.com/Raven-Scout/Scout.git"
