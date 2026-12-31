"""templates/scripts/git-safe-commit.sh — commit explicit paths without sweeping in a peer's work.

Scheduled sessions overlap and share one working tree, so a session that runs
``git add -A && git commit`` commits whatever a concurrent session has
half-written, plus anything a peer left staged. The dreaming brain's commit
steps call ``scripts/git-safe-commit.sh "msg" <paths>`` instead: it stages and
commits only the named paths, serialises the stage→commit step behind a
cross-session mutex (``flock`` where it exists, an atomic ``mkdir`` where it
doesn't — macOS ships no ``flock``), and clears a git lock only when it is
provably stale.

The first tests install a vault through bootstrap; the rest render the template
into a scratch git repo and run it with the real shell — ``/bin/bash`` when it
exists, which on macOS is bash 3.2 (``set -u`` and empty arrays don't mix there).
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from scout.scripts.bootstrap import BootstrapConfig, install, upgrade
from scout.scripts.phase_assembly import render_template

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = PLUGIN_ROOT / "templates" / "scripts" / "git-safe-commit.sh.tmpl"
REL = "scripts/git-safe-commit.sh"
BASH = "/bin/bash" if Path("/bin/bash").exists() else (shutil.which("bash") or "bash")
RUN_TIMEOUT_S = 60

# Every external command the helper runs, besides the optional flock.
TOOLS = ("git", "mkdir", "rmdir", "rm", "cat", "sleep", "stat", "date", "pgrep", "ps")

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Scout Bot",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Scout Bot",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
    # The developer's own git config (signing, hooks) must not leak in.
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        env={**os.environ, **GIT_ENV},
        check=True,
        capture_output=True,
        text=True,
    ).stdout


# ---------- shipped by bootstrap ----------


@pytest.fixture
def plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "plugin"
    root.mkdir()
    for name in ("templates", "phases", "engine"):
        (root / name).symlink_to(PLUGIN_ROOT / name)
    stub = _script(root / ".venv" / "bin" / "scoutctl", "#!/bin/sh\nexit 0\n")
    monkeypatch.setattr("scout.scripts.bootstrap.resolve_scoutctl_bin", lambda: stub)
    return root


def _config(vault: Path, plugin: Path, *, version: str = "0.4.0") -> BootstrapConfig:
    return BootstrapConfig(
        vault=vault,
        plugin_root=plugin,
        instance_name="TestScout",
        instance_name_lower="testscout",
        user_name="Alex",
        user_email="alex@example.com",
        timezone="America/New_York",
        platform="macos",
        plugin_version=version,
        enabled_connectors=set(),
        connector_inputs={},
        skip_jobs=True,
    )


@pytest.fixture
def installed(tmp_path: Path, plugin: Path) -> Path:
    v = tmp_path / "Scout"
    install(_config(v, plugin))
    return v


def test_a_fresh_install_ships_the_helper_executable_and_rendered_for_this_vault(installed: Path) -> None:
    script = installed / REL

    text = script.read_text(encoding="utf-8")
    assert os.access(script, os.X_OK)
    assert "{{" not in text
    assert f'VAULT="{installed}"' in text


def test_an_upgrade_gives_an_existing_vault_the_helper(installed: Path, plugin: Path) -> None:
    """A vault installed before the helper shipped picks it up on its next upgrade."""
    (installed / REL).unlink()

    upgrade(_config(installed, plugin, version="0.4.1"))

    assert os.access(installed / REL, os.X_OK)


def test_an_upgrade_parks_the_vaults_own_copy_instead_of_losing_it(installed: Path, plugin: Path) -> None:
    """A vault that wrote its own helper before the plugin shipped one has no
    record of a plugin render for it: the plugin's version goes live and the
    vault's copy is parked under .scout-state/drift/, reported as replaced."""
    (installed / ".scout-state" / "last-rendered" / REL).unlink()
    own = "#!/usr/bin/env bash\n# the vault's own commit helper\n"
    (installed / REL).write_text(own, encoding="utf-8")

    result = upgrade(_config(installed, plugin, version="0.4.1"))

    assert (installed / REL).read_text(encoding="utf-8") != own
    assert os.access(installed / REL, os.X_OK)
    (edit,) = [e for e in result.vault_edits if e.path == REL]
    assert edit.outcome == "replaced"
    (parked,) = edit.parked
    assert Path(parked).parts[:2] == (".scout-state", "drift")
    assert (installed / parked).read_text(encoding="utf-8") == own


def test_the_dreaming_brain_commits_through_the_shipped_helper(installed: Path) -> None:
    brain = (installed / "DREAMING.md").read_text(encoding="utf-8")

    assert f"{installed}/{REL} " in brain
    assert "add -A" not in brain


# ---------- behaviour ----------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A vault with one commit: two tracked notes and the stock .gitignore line."""
    v = tmp_path / "vault"
    v.mkdir()
    _git(v, "init", "-q")
    (v / ".gitignore").write_text(".scout-cache/\n", encoding="utf-8")
    (v / "a.md").write_text("a\n", encoding="utf-8")
    (v / "other.md").write_text("other\n", encoding="utf-8")
    _git(v, "add", "-A")
    _git(v, "commit", "-q", "-m", "init")
    return v


@pytest.fixture
def helper(repo: Path) -> Path:
    text = render_template(TEMPLATE.read_text(encoding="utf-8"), {"SCOUT_DIR": str(repo)})
    assert "{{" not in text
    # Outside the vault, so the helper itself never shows up in `git status`.
    return _script(repo.parent / "bin" / "git-safe-commit.sh", text)


@pytest.fixture
def stubs(tmp_path: Path) -> Path:
    """Front of PATH for stand-ins (pgrep), so no test depends on what else runs on the host."""
    d = tmp_path / "stubs"
    d.mkdir()
    return d


def _no_flock_bin(tmp_path: Path) -> Path:
    d = tmp_path / "no-flock-bin"
    d.mkdir(exist_ok=True)
    for tool in TOOLS:
        found = shutil.which(tool)
        assert found, f"{tool} is not on PATH"
        if not (d / tool).exists():
            (d / tool).symlink_to(found)
    return d


@pytest.fixture(params=["host-path", "no-flock"])
def path_env(request: pytest.FixtureRequest, tmp_path: Path, stubs: Path) -> str:
    """The host PATH (flock where the host has it), and a PATH with no flock."""
    if request.param == "host-path":
        return f"{stubs}:{os.environ['PATH']}"
    return f"{stubs}:{_no_flock_bin(tmp_path)}"


def _run(helper: Path, path_env: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [BASH, str(helper), *args],
        cwd=helper.parent,  # the working directory must not matter
        env={**os.environ, **GIT_ENV, "PATH": path_env, **env},
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_S,
    )


def _head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").strip()


def _committed(repo: Path) -> set[str]:
    return set(_git(repo, "show", "--name-only", "--format=", "HEAD").split())


def _staged(repo: Path) -> set[str]:
    return set(_git(repo, "diff", "--cached", "--name-only").split())


def _pgrep(stubs: Path, *, live_git: bool) -> None:
    _script(stubs / "pgrep", f"#!/bin/sh\nexit {0 if live_git else 1}\n")


def _age(path: Path, seconds: int) -> None:
    t = path.stat().st_mtime - seconds
    os.utime(path, (t, t))


def _dead_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


@pytest.fixture
def held_mutex(repo: Path) -> Iterator[None]:
    """Hold both mutexes, as a live peer session would: the flock and the mkdir dir."""
    cache = repo / ".scout-cache"
    cache.mkdir()
    (cache / "commit.lock.d").mkdir()
    (cache / "commit.lock.d" / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    with open(cache / "commit.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def test_only_the_named_paths_are_committed(repo: Path, helper: Path, path_env: str) -> None:
    """A peer's staged file and a peer's half-written file both stay out of the commit."""
    (repo / "other.md").write_text("a peer's staged edit\n", encoding="utf-8")
    _git(repo, "add", "other.md")
    (repo / "half-written.md").write_text("a peer's draft\n", encoding="utf-8")
    (repo / "a.md").write_text("mine\n", encoding="utf-8")
    (repo / "notes").mkdir()
    (repo / "notes" / "new.md").write_text("mine too\n", encoding="utf-8")

    result = _run(helper, path_env, "dreaming [22:00]: KB deep work", "a.md", "notes/")

    assert result.returncode == 0, result.stderr
    assert _committed(repo) == {"a.md", "notes/new.md"}
    assert _git(repo, "log", "-1", "--format=%s").strip() == "dreaming [22:00]: KB deep work"
    assert _staged(repo) == {"other.md"}
    assert "?? half-written.md" in _git(repo, "status", "--porcelain")


def test_the_mutex_is_released_and_never_shows_in_git_status(repo: Path, helper: Path, path_env: str) -> None:
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, path_env, "msg", "a.md")

    assert result.returncode == 0, result.stderr
    assert not (repo / ".scout-cache" / "commit.lock.d").exists()
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("blanket", ["-A", "--all", ".", "./", ":/"])
def test_a_blanket_stage_is_refused(repo: Path, helper: Path, path_env: str, blanket: str) -> None:
    (repo / "a.md").write_text("mine\n", encoding="utf-8")
    before = _head(repo)

    result = _run(helper, path_env, "msg", "a.md", blanket)

    assert result.returncode == 2
    assert "refusing" in result.stderr
    assert _head(repo) == before
    assert _staged(repo) == set()


@pytest.mark.parametrize("args", [[], ["msg only"], ["", "a.md"]])
def test_usage_errors_exit_2(repo: Path, helper: Path, path_env: str, args: list[str]) -> None:
    result = _run(helper, path_env, *args)

    assert result.returncode == 2
    assert "usage" in result.stderr or "empty commit message" in result.stderr


def test_nothing_to_commit_exits_4(repo: Path, helper: Path, path_env: str) -> None:
    before = _head(repo)

    result = _run(helper, path_env, "msg", "a.md")

    assert result.returncode == 4
    assert "nothing" in result.stderr
    assert _head(repo) == before


def test_a_peers_staged_file_does_not_count_as_something_to_commit(repo: Path, helper: Path, path_env: str) -> None:
    (repo / "other.md").write_text("a peer's staged edit\n", encoding="utf-8")
    _git(repo, "add", "other.md")
    before = _head(repo)

    result = _run(helper, path_env, "msg", "a.md")

    assert result.returncode == 4
    assert _head(repo) == before
    assert _staged(repo) == {"other.md"}


def test_a_held_mutex_blocks_a_second_session(repo: Path, helper: Path, path_env: str, held_mutex: None) -> None:
    (repo / "a.md").write_text("mine\n", encoding="utf-8")
    before = _head(repo)

    result = _run(helper, path_env, "msg", "a.md", LOCK_WAIT_SECS="1")

    assert result.returncode == 3
    assert "could not acquire" in result.stderr
    assert _head(repo) == before
    # The holder's mutex is still the holder's.
    assert (repo / ".scout-cache" / "commit.lock.d").is_dir()


def test_a_mutex_whose_holder_died_is_cleared(repo: Path, helper: Path, path_env: str) -> None:
    lock = repo / ".scout-cache" / "commit.lock.d"
    lock.mkdir(parents=True)
    (lock / "pid").write_text(f"{_dead_pid()}\n", encoding="utf-8")
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, f"{_no_flock_bin(repo.parent)}", "msg", "a.md", LOCK_WAIT_SECS="5")

    assert result.returncode == 0, result.stderr
    assert "cleared stale commit mutex" in result.stderr
    assert _committed(repo) == {"a.md"}
    assert not lock.exists()


def test_an_old_mutex_with_no_holder_and_no_live_git_is_cleared(repo: Path, helper: Path, stubs: Path) -> None:
    """A mutex left by a session killed before it recorded its pid (or by an
    older helper that never did): cleared by age, when no git process is live."""
    _pgrep(stubs, live_git=False)
    lock = repo / ".scout-cache" / "commit.lock.d"
    lock.mkdir(parents=True)
    _age(lock, 600)
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, f"{stubs}:{_no_flock_bin(repo.parent)}", "msg", "a.md", LOCK_WAIT_SECS="5")

    assert result.returncode == 0, result.stderr
    assert "cleared stale commit mutex" in result.stderr
    assert not lock.exists()


def test_a_stale_git_index_lock_is_cleared(repo: Path, helper: Path, path_env: str, stubs: Path) -> None:
    _pgrep(stubs, live_git=False)
    index_lock = repo / ".git" / "index.lock"
    index_lock.touch()
    _age(index_lock, 600)
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, path_env, "msg", "a.md")

    assert result.returncode == 0, result.stderr
    assert "cleared stale" in result.stderr
    assert _committed(repo) == {"a.md"}
    assert not index_lock.exists()


def test_a_fresh_git_index_lock_is_left_alone(repo: Path, helper: Path, path_env: str, stubs: Path) -> None:
    """A young lock may belong to a peer mid-commit: never removed, the commit fails (5)."""
    _pgrep(stubs, live_git=False)
    index_lock = repo / ".git" / "index.lock"
    index_lock.touch()
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, path_env, "msg", "a.md")

    assert result.returncode == 5
    assert index_lock.exists()
    # The run's record then has no gap: nothing was committed.
    assert result.stdout.splitlines()[-1] == "scout-commit none"


def test_a_file_in_an_unfinished_merge_keeps_its_index_entries(repo: Path, helper: Path, path_env: str) -> None:
    """Putting them back beside the entry `git reset` made broke `git merge --abort` and `git fsck`."""
    trunk = _git(repo, "symbolic-ref", "--short", "HEAD").strip()
    _git(repo, "checkout", "-q", "-b", "side")
    (repo / "a.md").write_text("theirs\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "side")
    _git(repo, "checkout", "-q", trunk)
    (repo / "a.md").write_text("ours\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "main")
    with pytest.raises(subprocess.CalledProcessError):
        _git(repo, "merge", "side")
    before = _git(repo, "ls-files", "-s")

    result = _run(helper, path_env, "msg", "a.md")

    assert result.returncode == 5
    assert _git(repo, "ls-files", "-s") == before
    _git(repo, "fsck")
    _git(repo, "merge", "--abort")
    assert (repo / "a.md").read_text(encoding="utf-8") == "ours\n"


def test_an_old_git_lock_is_left_alone_while_a_git_process_is_live(
    repo: Path, helper: Path, path_env: str, stubs: Path
) -> None:
    _pgrep(stubs, live_git=True)
    index_lock = repo / ".git" / "index.lock"
    index_lock.touch()
    _age(index_lock, 600)
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, path_env, "msg", "a.md")

    assert result.returncode == 5
    assert index_lock.exists()


@pytest.mark.parametrize(("age", "live_git", "cleared"), [(600, False, True), (0, False, False), (600, True, False)])
def test_a_branch_lock_is_cleared_by_the_same_rule(
    repo: Path, helper: Path, path_env: str, stubs: Path, age: int, live_git: bool, cleared: bool
) -> None:
    """A commit cut off by a crash can leave its branch's lock too, on a branch name with a slash included."""
    _pgrep(stubs, live_git=live_git)
    _git(repo, "checkout", "-q", "-b", "notes/daily")
    locks = [repo / ".git" / name for name in ("index.lock", "HEAD.lock", "refs/heads/notes/daily.lock")]
    for lock in locks:
        lock.touch()
        _age(lock, age)
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, path_env, "msg", "a.md")

    assert result.returncode == (0 if cleared else 5), result.stderr
    assert [lock.exists() for lock in locks] == [not cleared] * 3


def test_a_gitignored_path_is_skipped_with_a_clear_message(repo: Path, helper: Path, path_env: str) -> None:
    (repo / ".scout-cache").mkdir()
    (repo / ".scout-cache" / "scratch.md").write_text("cache\n", encoding="utf-8")
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, path_env, "msg", "a.md", ".scout-cache/")

    assert result.returncode == 0, result.stderr
    assert "skipping '.scout-cache/'" in result.stderr
    assert "gitignored" in result.stderr
    assert _committed(repo) == {"a.md"}


def test_only_gitignored_paths_is_nothing_to_commit(repo: Path, helper: Path, path_env: str) -> None:
    (repo / ".scout-cache").mkdir()
    (repo / ".scout-cache" / "scratch.md").write_text("cache\n", encoding="utf-8")

    result = _run(helper, path_env, "msg", ".scout-cache/scratch.md")

    assert result.returncode == 4
    assert "gitignored" in result.stderr


def test_a_path_that_does_not_exist_is_skipped(repo: Path, helper: Path, path_env: str) -> None:
    """A step's fixed path list may name a file this vault doesn't have yet."""
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, path_env, "msg", "a.md", "dreaming-proposals/", "archive.md")

    assert result.returncode == 0, result.stderr
    assert "skipping 'dreaming-proposals/'" in result.stderr
    assert _committed(repo) == {"a.md"}


def test_a_deleted_tracked_file_is_committed_as_a_deletion(repo: Path, helper: Path, path_env: str) -> None:
    (repo / "a.md").unlink()

    result = _run(helper, path_env, "msg", "a.md")

    assert result.returncode == 0, result.stderr
    assert "a.md" not in _git(repo, "ls-files").split()
    assert _committed(repo) == {"a.md"}


def _tree(repo: Path) -> set[str]:
    return set(_git(repo, "ls-tree", "-r", "--name-only", "HEAD").split())


def test_a_git_mv_naming_both_paths_commits_the_whole_move(repo: Path, helper: Path, path_env: str) -> None:
    (repo / "other.md").write_text("a peer's half-written work\n", encoding="utf-8")
    _git(repo, "add", "other.md")
    (repo / "docs").mkdir()
    _git(repo, "mv", "a.md", "docs/a.md")

    result = _run(helper, path_env, "move", "a.md", "docs/a.md")

    assert result.returncode == 0, result.stderr
    assert "skipping" not in result.stderr
    assert {"docs/a.md", "other.md"} <= _tree(repo) and "a.md" not in _tree(repo)
    # The peer's staged file neither rode along nor got lost, and nothing of the move is left staged.
    assert _git(repo, "status", "--porcelain").splitlines() == ["M  other.md"]


def test_a_git_rm_path_is_committed_as_a_deletion(repo: Path, helper: Path, path_env: str) -> None:
    _git(repo, "rm", "-q", "a.md")

    result = _run(helper, path_env, "drop", "a.md")

    assert result.returncode == 0, result.stderr
    assert "a.md" not in _tree(repo)


def test_a_move_cannot_widen_a_note_that_is_private_by_its_path(repo: Path, helper: Path, path_env: str) -> None:
    """Skipping the old path made a move look like a new file, which the widening check can't compare."""
    scoutctl = Path(sys.executable).with_name("scoutctl")
    secret = "knowledge-base/projects/widgets/secret.md"
    plain = "knowledge-base/projects/widgets/plain.md"
    for rel in (secret, plain):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("# A note\n", encoding="utf-8")
    (repo / "scout-config.yaml").write_text(
        f'privacy:\n  visibility_defaults:\n    - {{glob: "{secret}", visibility: private}}\n', encoding="utf-8"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "notes")
    _script(repo / ".git" / "hooks" / "pre-commit", f'#!/bin/sh\nexec "{scoutctl}" kb lint --staged\n')
    docs = "knowledge-base/projects/widgets/documents"
    (repo / docs).mkdir()

    _git(repo, "mv", plain, f"{docs}/plain.md")
    moved = _run(helper, path_env, "move", plain, f"{docs}/plain.md", SCOUT_MODE="dreaming-nightly")
    assert moved.returncode == 0, moved.stderr
    assert plain not in _tree(repo) and f"{docs}/plain.md" in _tree(repo)

    before = _head(repo)
    _git(repo, "mv", secret, f"{docs}/secret.md")
    blocked = _run(helper, path_env, "move", secret, f"{docs}/secret.md", SCOUT_MODE="dreaming-nightly")
    assert blocked.returncode == 5
    assert "privacy-widening" in blocked.stdout + blocked.stderr
    assert _head(repo) == before


_FACT = "The widget budget moves to next quarter ([[widget]])."


@pytest.mark.parametrize(
    ("edits", "line", "expected"),
    [
        pytest.param("  shared_edits: refuse\n", _FACT, 5, id="refuse"),
        pytest.param("", _FACT, 0, id="checked, a plain fact"),
        pytest.param("", "Ask about the widget budget ([[secret-plan]]).", 5, id="checked, a private link"),
    ],
)
def test_a_scheduled_commit_to_a_shared_source_note(
    repo: Path, helper: Path, path_env: str, edits: str, line: str, expected: int
) -> None:
    """#569 froze a shared note's content for runs; ``shared_edits: checked`` (the default) lets a run
    add a line that names no private note, through the real hook and helper."""
    scoutctl = Path(sys.executable).with_name("scoutctl")
    source = "knowledge-base/sources/2026-11/2026-11-02-widget-sync.md"
    page = "knowledge-base/projects/widget/widget.md"
    for rel, text in (
        (source, "---\nkind: meeting\ndate: 2026-11-02\n---\n# Widget sync\n\nThe pilot starts next week.\n"),
        (page, "# Widget\n\nThe widget budget moves to next quarter.\n"),
        ("knowledge-base/projects/widget/secret-plan.md", "---\nvisibility: private\n---\n# Plan\n"),
    ):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    (repo / "scout-config.yaml").write_text(
        "privacy:\n  federation:\n    enabled: true\n  federation_defaults:\n"
        '    - {glob: "knowledge-base/sources/**", scope: ["person:priya@example.com"]}\n' + edits,
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "notes")
    _script(repo / ".git" / "hooks" / "pre-commit", f'#!/bin/sh\nexec "{scoutctl}" kb lint --staged\n')

    before = _head(repo)
    with (repo / source).open("a", encoding="utf-8") as fh:
        fh.write(f"\n{line}\n")
    run = _run(helper, path_env, "consolidation: widget budget", source, SCOUT_MODE="consolidation")
    assert run.returncode == expected, run.stdout + run.stderr
    if expected == 0:
        assert _head(repo) != before
        return
    assert ("privacy-widening" if edits else "private-link") in run.stdout + run.stderr
    assert _head(repo) == before
    if not edits:
        return  # a private link in a shared note blocks the owner's commit too

    owner = _run(helper, path_env, "owner: widget budget", source)
    assert owner.returncode == 0, owner.stderr


def test_a_stop_after_the_commit_landed_stages_nothing_and_names_it(repo: Path, helper: Path, path_env: str) -> None:
    """The run broker stops a commit with SIGTERM. When git has moved HEAD by then, putting the old index entries
    back would undo the commit in the owner's next one."""
    _script(repo / ".git" / "hooks" / "post-commit", '#!/bin/sh\nkill -TERM $(ps -o ppid= -p "$PPID")\n')
    head = _head(repo)
    (repo / "a.md").write_text("a2\n", encoding="utf-8")
    r = _run(helper, path_env, "run: a", "a.md")
    assert r.returncode == 143, r.stderr
    assert _head(repo) != head
    assert _staged(repo) == set()
    assert r.stdout.splitlines()[-1] == f"scout-commit {_head(repo)}"


def test_scout_data_dir_overrides_the_installed_vault_path(tmp_path: Path, helper: Path, path_env: str) -> None:
    other = tmp_path / "elsewhere"
    other.mkdir()
    _git(other, "init", "-q")
    (other / "b.md").write_text("b\n", encoding="utf-8")

    result = _run(helper, path_env, "msg", "b.md", SCOUT_DATA_DIR=str(other))

    assert result.returncode == 0, result.stderr
    assert _committed(other) == {"b.md"}


# ---------- one plain command (#545) ----------


def test_lint_override_is_a_flag_the_commit_hook_sees(repo: Path, helper: Path, path_env: str) -> None:
    """The brain says `git-safe-commit.sh --lint-override "<why>" …`, with no `SCOUT_LINT_OVERRIDE=…` prefix:
    a permission rule written for the bare command doesn't match a prefixed one."""
    seen = repo.parent / "override-seen.txt"
    _script(repo / ".git" / "hooks" / "pre-commit", f'#!/bin/sh\nprintf %s "$SCOUT_LINT_OVERRIDE" > "{seen}"\n')
    (repo / "a.md").write_text("mine\n", encoding="utf-8")

    result = _run(helper, path_env, "--lint-override", "lint can't parse a table", "notes: a", "a.md")

    assert result.returncode == 0, result.stderr
    assert seen.read_text(encoding="utf-8") == "lint can't parse a table"
    assert _git(repo, "log", "-1", "--format=%s").strip() == "notes: a"
    assert _committed(repo) == {"a.md"}


@pytest.mark.parametrize(
    "args", [["--lint-override"], ["--lint-override", "", "msg", "a.md"], ["--lint-override", "why", "msg"]]
)
def test_a_lint_override_without_a_reason_or_a_path_exits_2(
    repo: Path, helper: Path, path_env: str, args: list[str]
) -> None:
    (repo / "a.md").write_text("mine\n", encoding="utf-8")
    before = _head(repo)

    result = _run(helper, path_env, *args)

    assert result.returncode == 2
    assert "--lint-override" in result.stderr
    assert _head(repo) == before


def test_the_helper_sets_the_vaults_commit_identity(repo: Path, path_env: str) -> None:
    """It was the brain's Step 0, an `if` block of `git config` calls a run's permission rules can refuse."""
    variables = {"SCOUT_DIR": str(repo), "USER_EMAIL": "alex@example.com", "INSTANCE_NAME": "TestScout"}
    text = render_template(TEMPLATE.read_text(encoding="utf-8"), variables)
    helper = _script(repo.parent / "bin" / "git-safe-commit.sh", text)
    (repo / "a.md").write_text("mine\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))}

    result = subprocess.run(
        [BASH, str(helper), "msg", "a.md"],
        env={**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "PATH": path_env},
        capture_output=True, text=True, timeout=RUN_TIMEOUT_S,
    )  # fmt: skip

    assert result.returncode == 0, result.stderr
    assert _git(repo, "config", "--local", "user.email").strip() == "alex@example.com"
    assert _git(repo, "config", "--local", "user.name").strip() == "TestScout Bot"
    log = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%an <%ae>"], capture_output=True, text=True, check=True
    )
    assert log.stdout.strip() == "TestScout Bot <alex@example.com>"
