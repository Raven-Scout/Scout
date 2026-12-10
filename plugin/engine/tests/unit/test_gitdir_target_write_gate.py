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
import tempfile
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
    # Only this test's folders: not the real account's ~/.scout-worktrees, nor the checkout these tests run from
    # (a linked worktree on a dev machine, whose git dirs linked_git_dirs would otherwise add).
    monkeypatch.setattr(hook_paths, "account_home", lambda: hook_paths.NO_ACCOUNT_HOME)
    monkeypatch.setattr(hook_paths, "_engine_checkout_top", lambda: None)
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
    """~/.scout-worktrees/wt, a linked worktree of ``main``: its git dir and common dir (returned) are elsewhere,
    in a folder whose name says nothing of git, so only the ``.git`` file leads to them."""
    main = _git_dir(tmp_path / "elsewhere" / "main.repo")
    gitdir = main / "worktrees" / "wt"
    gitdir.mkdir(parents=True)
    (gitdir / "HEAD").write_text("ref: refs/heads/wt\n")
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
        # A folder holding one (review of #985, item 1): moved away and made again with a hook planted before
        # the rest is copied back, it is a working repository whose path says nothing of git.
        ("mv {C} /tmp/gone", ".git"),
        ("rm -rf {C}", ".git"),
        ("mv {C}/../code /tmp/gone", ".git"),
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
        "rm -rf {M}/..",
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


@pytest.mark.parametrize(
    "form",
    [
        "rm -rf {C}/repo",  # a whole checkout: its .git goes with it, and a new one is denied by name
        "mv {C}/repo /tmp/gone",
        "rm -rf {C}/notes",
        "mv {C}/notes /tmp/gone",
    ],
)
def test_removing_a_checkout_or_a_plain_folder_passes(vault: Path, code: Path, form: str) -> None:
    assert _bash(vault, form.format(C=code)) is None


def test_a_bare_repository_up_to_three_levels_down_is_found(vault: Path, code: Path) -> None:
    """Review of #985, round 2, item 3: `mv G T/gone` with `G/proj/bare.git` is the same attack one level up. The
    walk goes :data:`hook_paths.BARE_REPO_DEPTH` levels down; deeper is a documented gap."""
    env = dict(os.environ)
    top = code.parent / "outer"
    (top / "a" / "b").mkdir(parents=True)
    (code / "bare.git").rename(top / "a" / "b" / "bare.git")  # three levels below top
    assert hook_paths.removes_protected(top, vault, env) == hook_paths.GIT_DIR
    assert ".git" in _denied(_bash(vault, f"mv {top} /tmp/gone"))
    assert ".git" in _denied(_bash(vault, f"rm -rf {top}/a"))
    (top / "a" / "b" / "c").mkdir()
    (top / "a" / "b" / "bare.git").rename(top / "a" / "b" / "c" / "bare.git")  # four levels: past the walk
    assert hook_paths.removes_protected(top, vault, env) is None
    assert hook_paths.removes_protected(top / "a", vault, env) == hook_paths.GIT_DIR


def test_a_big_folder_of_files_may_still_be_removed(vault: Path, tmp_path: Path) -> None:
    """Review of #985, round 2, item 4: only folders count toward the cap, so a folder of 5000 notes is removed or
    moved as before (a vault's `knowledge-base/meetings`)."""
    big = tmp_path / "meetings"
    big.mkdir()
    for n in range(5000):
        (big / f"{n}.md").write_text("")
    assert hook_paths.removes_protected(big, vault, dict(os.environ)) is None
    assert _bash(vault, f"rm -rf {big}") is None
    assert _bash(vault, f"mv {big} /tmp/gone") is None


def test_a_tree_too_big_to_look_through_is_refused(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #985, round 3, F1: every entry read counts, files too, across all the paths of one call. Past the
    budget the removal is refused well before the hook's timeout, which would allow it."""
    big = tmp_path / "big"
    (big / "sub").mkdir(parents=True)
    for n in range(300):
        (big / f"{n}.md").write_text("")
    monkeypatch.setattr(hook_paths, "MAX_REMOVAL_ENTRIES", 200)
    hook_paths.begin_removal_walks()
    assert hook_paths.removes_protected(big, vault, dict(os.environ)) == hook_paths.TOO_BIG
    reason = _denied(_bash(vault, f"rm -rf {big}"))
    # Round 4, item 2: splitting the command wouldn't help; a narrower path would.
    assert hook_paths.TOO_BIG in reason and "narrower" in reason and "Split it" not in reason


def test_the_walk_checks_the_clock_per_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #985, round 4, item 3: many empty folders read few entries, so the clock is also looked at before
    each folder: past the deadline no further folder is read."""
    for n in range(5):
        (tmp_path / "top" / f"d{n}").mkdir(parents=True)
    hook_paths.begin_removal_walks()
    read: list[str] = []
    real = os.scandir
    monkeypatch.setattr(hook_paths.os, "scandir", lambda p: read.append(p) or real(p))
    assert hook_paths._walk_levels(str(tmp_path / "top"), 0.0) == hook_paths.TOO_BIG
    assert read == []


def test_many_spellings_of_one_big_tree_cost_one_walk(
    vault: Path, code: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #985, round 3, F1: each spelling of one folder resolves to one walk, cached for the call, so
    naming it nine ways costs what naming it once does, and the bare repository beside it is still found."""
    big = tmp_path / "big"
    big.mkdir()
    for n in range(3000):
        (big / f"{n}.md").write_text("")
    monkeypatch.setattr(hook_paths, "MAX_REMOVAL_ENTRIES", 4000)
    names = f"big ./big big/ ./big/ big/. {big} {big}/ {big}/. "
    body = {"tool_name": "Bash", "tool_input": {"command": f"rm -rf {names}"}, "cwd": str(tmp_path)}
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    assert gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN}) is None
    body["tool_input"]["command"] = f"rm -rf {names}{code}"
    assert ".git" in _denied(gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN}))


def test_only_the_walks_own_time_counts(vault: Path, code: Path) -> None:
    """#985's round-3 CI: the seconds are the walks' own, not the hook call's, so a call slow for other reasons (a
    loaded runner, an unknown command word's checks) doesn't refuse a removal it never walked far for."""
    hook_paths.begin_removal_walks()
    hook_paths._WALKS["start"] -= hook_paths.REMOVAL_WALK_SECONDS + 1  # the call began long ago
    assert hook_paths.removes_protected(code / "notes", vault, dict(os.environ)) is None
    assert hook_paths.removes_protected(code, vault, dict(os.environ)) == hook_paths.GIT_DIR


@pytest.mark.parametrize(
    "command",
    [
        'f(){ cmd=$1; shift; $cmd "$@"; }; f git status',
        'run(){ c=$1; shift; $c "$@"; }; run git status',
        "trap 'rm -f /tmp/scout-x.$$' EXIT",
        "c=$(echo unset); $c -m 'TMP_*'",
        'f(){ "$@[1]" "$@[2]"; }; f cat notes/HEAD',
        "hash c=/bin/cat; c notes/HEAD",
    ],
)
def test_an_unresolved_command_word_in_a_big_folder_stays_allowed(
    vault: Path, code: Path, command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#985's round-3 CI: run where the folder holds more than the walk may read (the CI checkout), these walk only
    what they may remove (`$@`, `TMP_*`, `/tmp/scout-x.N`), never the folder they run in or /tmp."""
    walked: list[str] = []
    real = hook_paths._holds_a_bare_repository
    monkeypatch.setattr(hook_paths, "_holds_a_bare_repository", lambda f: walked.append(f) or real(f))
    monkeypatch.setattr(hook_paths, "MAX_REMOVAL_ENTRIES", 3)  # `code` holds more than that
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(code)}
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    out = gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN})
    reason = "" if out is None else out["hookSpecificOutput"]["permissionDecisionReason"]
    assert hook_paths.TOO_MANY not in reason and hook_paths.TOO_BIG not in reason
    tmp = {os.path.realpath(p) for p in ("/tmp", tempfile.gettempdir())}
    assert not [f for f in walked if os.path.realpath(f) in {str(code), *tmp}]


def test_the_broker_commit_check_does_not_walk(vault: Path, code: Path) -> None:
    """Review of #985, round 3, F4: a commit moves nothing away, so the broker's check leaves the walk out (a
    vault folder with thousands of folders below it is committed as before)."""
    env = dict(os.environ)
    assert hook_paths.removes_protected(code, vault, env) == hook_paths.GIT_DIR
    assert hook_paths.removes_protected(code, vault, env, walk=False) is None


@pytest.mark.parametrize(
    "program",
    [
        "python3 -c \"import os; os.rename('{C}', '/tmp/gone')\"",
        "python3 -c \"import os; os.rename('code', '/tmp/gone')\"",  # a bare name, in the folder it runs in
        "python3 -c \"import shutil; shutil.rmtree('{C}')\"",
        "python3 -c \"import shutil; shutil.move('{C}', '/tmp/gone')\"",
        "python3 -c \"from pathlib import Path; Path('code').rename('/tmp/gone')\"",
        "python3 -c \"from pathlib import Path; Path('{C}').replace('/tmp/gone')\"",
        "node -e \"require('fs').renameSync('{C}', '/tmp/gone')\"",
        # Round 4, 4c: a keyword argument, and a path wrapped in Path(…), are what the call takes too.
        "python3 -c \"import shutil; from pathlib import Path; shutil.rmtree(Path('{C}'))\"",
        "python3 -c \"import os; os.rename(src='{C}', dst='/tmp/gone')\"",
        "node -e \"require('fs').rmSync('code', {{recursive: true}})\"",
        "ruby -e \"File.rename('{C}', '/tmp/gone')\"",
        "ruby -e \"require 'fileutils'; FileUtils.rm_rf('code')\"",
        "perl -e \"rename '{C}', '/tmp/gone'\"",
    ],
)
def test_an_inline_program_that_moves_or_removes_a_folder_holding_one_is_denied(
    vault: Path, code: Path, program: str
) -> None:
    """Review of #985, round 2, item 1: what a program's removing call takes as a literal is judged as removed, as
    `mv`/`rm -rf` of it would be: a bare repository up to three levels below it is found."""
    body = {"tool_name": "Bash", "tool_input": {"command": program.format(C=code)}, "cwd": str(code.parent)}
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    assert ".git" in _denied(gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN}))


@pytest.mark.parametrize(
    "program",
    [
        "python3 -c \"import shutil; shutil.rmtree('{E}')\"",
        "python3 -c \"import os; d = '{E}'; os.rename(d, '/tmp/gone')\"",  # through a variable
        "python3 -c \"import os; d = 'elsewhere'; os.rename(d, 'gone')\"",  # a bare name through one (round 3)
        "python3 -c \"import os, shutil; shutil.rmtree(os.path.join('{T}', 'elsewhere'))\"",
        # Its argv (round 3, F3): python's, node's process.argv, ruby's and perl's ARGV.
        "python3 -c \"import os, sys; os.rename(sys.argv[1], 'gone')\" elsewhere",
        "node -e \"require('fs').renameSync(process.argv[1], 'gone')\" elsewhere",
        "ruby -e \"File.rename(ARGV[0], 'gone')\" elsewhere",
        "perl -e \"rename \\$ARGV[0], 'gone'\" elsewhere",
        # Spelled in another case (round 4, 4a; #818's class): the disk may ignore it, the gate never does.
        "python3 -c \"import shutil; d = '{T}/ELSEWHERE'; shutil.rmtree(d)\"",
        "python3 -c \"import os; os.rename(src='{T}/ELSEWHERE', dst='/tmp/gone')\"",
        "python3 -c \"from pathlib import Path; x = '{T}/ELSEWHERE'; Path(x).rename('/tmp/gone')\"",
        "python3 -c \"import os, sys; os.rename(sys.argv[1], 'gone')\" {T}/ELSEWHERE",
        "node -e \"require('fs').rmSync(process.argv[1], {{recursive: true}})\" {T}/ELSEWHERE",
        "python3 -c \"import shutil; shutil.rmtree('{T}/ElseWhere')\"",
    ],
)
def test_a_program_naming_a_folder_that_holds_a_linked_git_dir_is_denied(
    vault: Path, linked: Path, program: str
) -> None:
    """Review of #985, rounds 3 and 4: a string a removing program names but doesn't take as a literal (a
    variable's value, a join part, an argv word) is denied when a git dir a worktree's `.git` file names is in it,
    however deep."""
    top = linked.parent.parent
    body = {"tool_name": "Bash", "tool_input": {"command": program.format(E=linked.parent, T=top)}, "cwd": str(top)}
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    assert ".git" in _denied(gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN}))


def test_a_removing_calls_literal_finds_a_linked_git_dir_past_the_walk(
    vault: Path, linked: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #985, round 4, 4b: what a call takes as a literal is walked only so deep, but a git dir a `.git`
    file names below it is found at any depth, as when the same folder is named through a variable."""
    monkeypatch.setattr(hook_paths, "BARE_REPO_DEPTH", 1)  # main.repo is two levels below `top`
    top = linked.parent.parent
    assert hook_paths.holds_bare_repository(top) is None
    for program in (
        f"python3 -c \"import shutil; shutil.rmtree('{top}')\"",
        f"python3 -c \"import shutil; d = '{top}'; shutil.rmtree(d)\"",
    ):
        assert ".git" in _denied(_bash(vault, program))


@pytest.fixture
def scratch_tmp(tmp_path: Path) -> Path:
    """A stand-in for /tmp holding what Claude Code leaves there: ``claude-<uid>/bash-edit-diff/<id>/`` with a
    ``HEAD``, ``objects`` and ``refs``, three levels down, shaped like a git dir no checkout links to."""
    root = tmp_path / "tmproot"
    diff = root / "claude-501" / "bash-edit-diff" / "abc123"
    for name in ("objects", "refs"):
        (diff / name).mkdir(parents=True)
    (diff / "HEAD").write_text("0123abcd\n")
    return root.resolve()


@pytest.mark.parametrize(
    "program",
    [
        "python3 -c \"import os; os.remove(os.path.join('{T}', 'x.json'))\"",
        "python3 -c \"import shutil, tempfile; d = tempfile.mkdtemp(dir='{T}'); shutil.rmtree(d)\"",
        "node -e \"const p = require('path').join('{T}', 'x.json'); require('fs').unlinkSync(p)\"",
        'python3 -c "import os, sys; os.remove(sys.argv[1])" {T}/x.json',
        # A Path built on the base is no removal of it (round 4, re-review 2).
        "python3 -c \"import os; from pathlib import Path; os.remove(Path('{T}') / 'x.json')\"",
        "python3 -c \"import shutil; from pathlib import Path; shutil.rmtree(Path('{T}') / 'scratch')\"",
        "python3 -c \"import os; from pathlib import Path; os.remove(Path('{T}', 'x.json'))\"",
        "python3 -c \"import os; from pathlib import Path; os.remove(Path('{T}').joinpath('x.json'))\"",
        "python3 -c \"import os; os.remove('{T}' + '/x.json')\"",
    ],
)
def test_a_program_naming_tmp_only_as_a_base_passes(vault: Path, linked: Path, scratch_tmp: Path, program: str) -> None:
    """Review of #985, round 4, item 1: a join base or `dir=` isn't what the program removes, so a git-shaped
    scratch folder three levels below it (Claude Code's bash-edit-diff) doesn't refuse it, as main doesn't."""
    assert hook_paths.holds_bare_repository(scratch_tmp) == hook_paths.GIT_DIR  # the walk would find it
    assert _bash(vault, program.format(T=scratch_tmp)) is None


@pytest.mark.parametrize(
    "program",
    [
        "python3 -c \"import os; os.rename('{C}/notes/a.md', '{C}/notes/b.md')\"",
        "python3 -c \"import shutil; shutil.rmtree('{C}/repo')\"",  # a whole checkout, as rm -rf may
        "python3 -c \"print(open('{C}/notes/HEAD').read().replace('a', 'b'))\"",  # str.replace isn't a move
        "node -e \"require('fs').unlinkSync('{C}/notes/HEAD')\"",
        # Round 3, F2: naming the vault's top, or a folder of it, while removing a file in it.
        "python3 -c \"from pathlib import Path; vault = Path('{V}'); (vault / 'x.tmp').unlink()\"",
        "python3 -c \"import os; os.remove(os.path.join('{V}', 'x.tmp'))\"",
        "python3 -c \"import os; print(os.listdir('{V}')); os.remove('{T}/scratch/f')\"",
    ],
)
def test_an_inline_program_that_removes_something_else_passes(
    vault: Path, code: Path, tmp_path: Path, program: str
) -> None:
    assert _bash(vault, program.format(C=code, V=vault, T=tmp_path)) is None


@pytest.mark.parametrize("target", ["{C}/bare.git", "{C}/bare.git/hooks", "{C}", "{V}/.git"])
def test_trash_is_a_remover(vault: Path, code: Path, target: str) -> None:
    """Review of #985, round 2, item 2: macOS `/usr/bin/trash` moves what it's given to the Trash."""
    for form in ("trash {T}", "/usr/bin/trash -v {T}"):
        assert _denied(_bash(vault, form.format(T=target.format(C=code, V=vault))))
    assert _bash(vault, f"trash {code}/notes/HEAD") is None


def test_the_deny_names_any_folder_shaped_like_a_git_dir(vault: Path, code: Path) -> None:
    """Review of #985, nit 4: a refusal outside the vault doesn't call the folder the vault's."""
    reason = _denied(_bash(vault, f"cp /tmp/x {code}/bare.git/HEAD"))
    assert "vault's git folder" not in reason
    assert "shaped like one" in reason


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
    _git_dir(home / "store.git")
    found = hook_paths.linked_git_dirs({"HOME": str(home)})
    assert linked / "worktrees" / "wt" in [p.resolve() for p in found]
    assert linked in [p.resolve() for p in found]
    assert (home / "store.git").resolve() in [p.resolve() for p in found]
    assert not any(clone in (p, *p.parents) for p in found)


def test_each_linked_git_dir_is_listed_once(home: Path, linked: Path) -> None:
    """A `commondir` of `../..` spells the common dir a different way from each worktree: one entry each
    (review of #985, item 6)."""
    for name in ("wt2", "wt3"):
        gitdir = linked / "worktrees" / name
        gitdir.mkdir()
        (gitdir / "HEAD").write_text("ref: refs/heads/x\n")
        (gitdir / "commondir").write_text("../..\n")
        wt = home / ".scout-worktrees" / name
        wt.mkdir()
        (wt / ".git").write_text(f"gitdir: {gitdir}\n")
    found = hook_paths.linked_git_dirs({"HOME": str(home)})
    assert len(found) == len({os.path.realpath(p) for p in found}) == 4  # wt, wt2, wt3 and their common dir
    assert all(".." not in p.parts for p in found)


@pytest.mark.parametrize("names", ["home", "vault", "above", "missing", "not-a-git-dir"])
def test_a_git_file_naming_a_broad_or_odd_folder_adds_nothing(
    tmp_path: Path, home: Path, vault: Path, names: str
) -> None:
    """A stale or hand-made `.git` file must not make a whole home, the vault or a folder above them a protected
    tree on both layers (review of #985, item 3): only a folder shaped like a git dir counts, and never one that
    is or holds the vault or a home."""
    target = {
        "home": home,
        "vault": vault,
        "above": tmp_path,
        "missing": tmp_path / "gone.git",
        "not-a-git-dir": tmp_path / "notes",
    }[names]
    if names in ("home", "vault", "above"):  # shaped like a git dir, so only where it sits keeps it out
        for name in ("objects", "refs"):
            (target / name).mkdir(exist_ok=True)
        (target / "HEAD").write_text("ref: refs/heads/main\n")
    if names == "not-a-git-dir":
        target.mkdir()
    wt = home / ".scout-worktrees" / "stale"
    wt.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {target}\n")
    env = {**os.environ, "HOME": str(home)}
    assert hook_paths.linked_git_dirs(env, vault) == []
    assert not any(
        Path(s.path).resolve() == target.resolve() and s.tree for s in hook_paths.protected_specs(vault, env)
    )
    if names in ("missing", "not-a-git-dir"):
        # The shape cases stay refused by the hook's own shape check of the target's folders, which no `.git` file
        # decides; this case is only about what a `.git` file adds to the protected roots.
        assert _bash(vault, f"echo x > {vault / 'knowledge-base' / 'today.md'}") is None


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
