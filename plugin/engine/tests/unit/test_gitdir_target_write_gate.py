"""kb-read-gate: a run can't write the git dir a ``.git`` file points to, or a bare repository.

A linked worktree's ``.git`` is a file (``gitdir: <path>``) naming a git dir somewhere else: a bare repository,
or ``<main>/.git/worktrees/<name>`` whose ``commondir`` names the main git dir. Nothing in such a path need say
``.git``, so a run could plant ``bare.git/hooks/pre-commit`` or rewrite ``bare.git/HEAD`` and ``bare.git/config``
(security review of #842, round 3). The git dirs reachable from the engine checkout's and ``~/.scout-worktrees``'
``.git`` files are protected roots now (the OS sandbox denies them too), and the hooks refuse a write to any
folder that looks like a git dir, or below one.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import hook_paths
from scout.sandbox import profile as sbx

RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / ".claude" / "plugins").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(hook_paths, "_ROOTS_CACHE", {})
    return h.resolve()


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base").mkdir(parents=True)
    (v / ".git" / "hooks").mkdir(parents=True)
    (v / ".git" / "config").write_text("[core]\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v.resolve()


def _git_dir(folder: Path) -> Path:
    for name in ("objects", "refs", "hooks"):
        (folder / name).mkdir(parents=True)
    (folder / "HEAD").write_text("ref: refs/heads/main\n")
    (folder / "config").write_text("[core]\n\tbare = true\n")
    return folder


@pytest.fixture
def code(tmp_path: Path) -> Path:
    """Outside the vault and the worktrees: ``bare.git`` (a bare repository), ``link.git`` (a symlink to it),
    ``repo`` (a checkout with its own .git), ``notes`` (a folder with a file called HEAD and nothing else)."""
    root = tmp_path / "code"
    _git_dir(root / "bare.git")
    (root / "link.git").symlink_to(root / "bare.git")
    _git_dir(root / "repo" / ".git")
    (root / "notes").mkdir()
    (root / "notes" / "HEAD").write_text("a note\n")
    return root.resolve()


@pytest.fixture
def linked(tmp_path: Path, home: Path) -> Path:
    """~/.scout-worktrees/wt, a linked worktree of ``main``: its git dir (``G``) and common dir (``M``) are
    elsewhere and, half-made, look like nothing (no HEAD), so only the ``.git`` file leads to them."""
    main = tmp_path / "elsewhere" / "main.repo"
    gitdir = main / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "commondir").write_text("../..\n")
    wt = home / ".scout-worktrees" / "wt"
    wt.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {gitdir}\n")
    return main.resolve()


def _bash(vault: Path, command: str):
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(vault), "session_id": "s1"}
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    return gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN})


def _denied(out) -> str:
    assert out is not None, "expected a deny"
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny"
    return spec["permissionDecisionReason"]


@pytest.mark.parametrize(
    ("form", "named"),
    [
        ("split -a1 -l1 /tmp/x {C}/bare.git/hooks/pre-commi", ".git/hooks"),
        ("cp /tmp/x {C}/bare.git/hooks/pre-commit", ".git/hooks"),
        ("tar -xf /tmp/a.tar -C {C}/bare.git/hooks", ".git/hooks"),
        ("echo 'ref: refs/heads/x' > {C}/bare.git/HEAD", ".git"),
        ("cp /tmp/x {C}/bare.git/config", ".git/config"),
        ("printf x >> {C}/bare.git/config", ".git/config"),
        ("cp /tmp/x {C}/bare.git/info/attributes", ".git"),  # a folder not made yet, below a git dir
        ("cp /tmp/x {C}/link.git/hooks/pre-commit", ".git/hooks"),  # through a symlink
        ("cp /tmp/x {C}/BARE.GIT/HOOKS/pre-commit", ".git"),  # a case-insensitive disk's spelling
        ("mv {C}/bare.git {C}/gone", ".git"),
        ("rm -rf {C}/bare.git", ".git"),
        ("tar -xf /tmp/a.tar -C {C}", ".git"),  # a direct child is a bare repository
        ("cp /tmp/x {C}/repo/.git/HEAD", ".git"),  # a checkout's own .git is a git dir too
    ],
)
def test_a_write_into_a_bare_repository_is_denied(vault: Path, code: Path, form: str, named: str) -> None:
    if "BARE.GIT" in form and not (code / "BARE.GIT").exists():
        pytest.skip("a case-sensitive disk: BARE.GIT is another folder")
    assert named in _denied(_bash(vault, form.format(C=code)))


@pytest.mark.parametrize(
    "form",
    [
        "cp /tmp/x {M}/worktrees/wt/HEAD",
        "cp /tmp/x {M}/worktrees/wt/config.worktree",
        "split -a1 -l1 /tmp/x {M}/hooks/pre-commi",  # the common dir, through `commondir`
        "tar -xf /tmp/a.tar -C {M}/hooks",
        "echo x > {M}/HEAD",
        "cp /tmp/x {M}/config",
        "rm -rf {M}",
        "mv {M}/.. /tmp/gone",  # a folder that holds one
    ],
)
def test_a_write_into_the_git_dir_a_git_file_names_is_denied(vault: Path, linked: Path, form: str) -> None:
    assert ".git" in _denied(_bash(vault, form.format(M=linked)))


@pytest.mark.parametrize("name", ["config", "hooks/pre-commit", "HEAD"])
def test_the_file_tools_are_judged_the_same_way(vault: Path, code: Path, linked: Path, name: str) -> None:
    env = dict(os.environ)
    assert hook_paths.protected_write(code / "bare.git" / name, vault, env, file_tool=True) is not None
    assert hook_paths.protected_write(linked / name, vault, env, file_tool=True) is not None


@pytest.mark.parametrize(
    "form",
    [
        "cp /tmp/x {C}/repo/README.md",  # a checkout's working tree
        "cp /tmp/x {C}/notes/today.md",  # a file called HEAD beside it makes no git dir
        "echo x > {C}/notes/HEAD",
        "tar -xf /tmp/a.tar -C {C}/notes",
        "split -l1 /tmp/x {C}/notes/part-",
        "mkdir -p {C}/new/objects && cp /tmp/x {C}/new/objects/a",
    ],
)
def test_an_ordinary_write_beside_a_repository_passes(vault: Path, code: Path, linked: Path, form: str) -> None:
    assert _bash(vault, form.format(C=code)) is None


def test_looks_like_git_dir(tmp_path: Path, code: Path) -> None:
    assert hook_paths.looks_like_git_dir(code / "bare.git")
    assert hook_paths.looks_like_git_dir(code / "repo" / ".git")
    assert not hook_paths.looks_like_git_dir(code / "repo")
    assert not hook_paths.looks_like_git_dir(code / "notes")
    assert not hook_paths.looks_like_git_dir(code / "missing")
    worktree_git_dir = tmp_path / "wt-git"
    worktree_git_dir.mkdir()
    (worktree_git_dir / "HEAD").write_text("ref: refs/heads/x\n")
    assert not hook_paths.looks_like_git_dir(worktree_git_dir)
    (worktree_git_dir / "commondir").write_text("../..\n")
    assert hook_paths.looks_like_git_dir(worktree_git_dir)


def test_linked_git_dirs_follow_git_files_only(home: Path, linked: Path) -> None:
    clone = home / ".scout-worktrees" / "clone"
    _git_dir(clone / ".git")  # the engine-change flow's kind: git writes in it, so it is no protected root
    (home / ".scout-worktrees" / "stray.txt").write_text("not a checkout\n")
    relative = home / ".scout-worktrees" / "rel"
    relative.mkdir()
    (relative / ".git").write_text("gitdir: ../../store.git\n")
    found = hook_paths.linked_git_dirs({"HOME": str(home)})
    assert linked / "worktrees" / "wt" in [p.resolve() for p in found]
    assert linked in [p.resolve() for p in found]
    assert (home / "store.git").resolve() in [p.resolve() for p in found]
    assert not any(clone in (p, *p.parents) for p in found)


def test_the_sandbox_profile_denies_them_too(vault: Path, home: Path, linked: Path) -> None:
    """One list for both layers: the OS sandbox denies the git dir and its common dir whole, with none of the
    carve-outs the vault's own git dir gets."""
    env = {**os.environ, "HOME": str(home)}
    specs = hook_paths.protected_specs(vault, env)
    for path in (linked / "worktrees" / "wt", linked):
        assert any(Path(s.path).resolve() == path and s.tree and s.form == hook_paths.GIT_DIR for s in specs)
    rules = sbx.build_rules(vault, env)
    for path in (linked / "worktrees" / "wt", linked):
        assert sbx.Rule("deny", "file-write*", "subpath", str(path)) in rules
        assert not any(r.action == "allow" and r.path.startswith(str(linked)) for r in rules)
