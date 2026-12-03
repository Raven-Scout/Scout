"""kb-read-gate judges a run's command from every folder its shell may be in. A ``cd`` or ``pushd`` the shell
refuses (a folder that isn't there, an option it doesn't take, a stack entry it doesn't have) leaves the shell
where it was, so what follows is judged from there too; ``popd`` and a stack entry (``pushd +1``) go back to a
folder the command was in before. A folder the command makes first (``mkdir x && cd x``) and one the gate can't
work out are taken as entered, as before, and what follows ``cd x &&`` only runs when the ``cd`` worked.

Synthetic vault only; these tests call the gate directly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault`` whose ``docs/kbl`` is a symlink into the KB."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in (
        "knowledge-base/top.md",
        "knowledge-base/projects/a/a.md",
        "action-items/context/x.md",
        "docs/a.md",
        "scripts/a.md",
        ".git/hooks/pre-commit",
    ):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "knowledge-base.md").write_text("# KB\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    (v / "docs" / "kbl").symlink_to(v / "knowledge-base")
    (h / "elsewhere" / "b").mkdir(parents=True)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str, *, cwd: Path | None = None):
    full = {**RUN, "HOME": str(home)}
    return gate.run(stdin=_payload("Bash", {"command": command}, cwd or home / "Vault"), env=full)


@pytest.mark.parametrize(
    "command",
    [
        # a folder that isn't there: the shell stays in the KB
        "cd docs/kbl; cd /nonexistent 2>/dev/null; cat top.md",
        "cd docs/kbl; pushd -q /nonexistent 2>/dev/null; cat top.md",
        "cd docs/kbl; cd -q /nonexistent; cat top.md",
        "cd docs/kbl; cd nowhere 2>/dev/null; cat top.md",
        "cd docs/kbl\ncd /nonexistent\nhead -3 top.md",
        "cd docs/kbl; cd /nonexistent 2>/dev/null || true; cat top.md",
        "cd docs/kbl; cd /nonexistent && true; cat top.md",
        "cd docs/kbl; cd /nonexistent && echo in || cat top.md",
        "cd docs; cd /nonexistent 2>/dev/null; cat kbl/top.md",
        # a file is no folder
        "cd docs; cd a.md 2>/dev/null; cat kbl/top.md",
        # an option cd/pushd doesn't take: refused (zsh reads `-n /x` as two folders)
        "cd docs; cd -n /x 2>/dev/null; cat kbl/top.md",
        "cd docs; pushd -n /x 2>/dev/null; cat kbl/top.md",
        "cd docs; pushd -z /x 2>/dev/null; cat kbl/top.md",
        "cd docs; cd -e ~/elsewhere 2>/dev/null; cat kbl/top.md",
        "cd docs/kbl; pushd -n /x 2>/dev/null; cat top.md",
        "cd docs/kbl; cd -n /x 2>/dev/null; cat top.md",
        # two folders: zsh swaps one for the other in $PWD, or refuses
        "cd docs; cd ~/elsewhere /x 2>/dev/null; cat kbl/top.md",
        # a stack entry the stack doesn't have
        "cd docs; pushd +3 2>/dev/null; cat kbl/top.md",
        "cd docs/kbl; pushd +3 2>/dev/null; cat top.md",
        # popd and a stack entry go back to a folder the command was in
        "pushd docs/kbl; pushd ~/elsewhere; popd; cat top.md",
        "pushd docs/kbl >/dev/null; pushd ~/elsewhere >/dev/null; pushd +1 >/dev/null; cat top.md",
        "pushd docs/kbl; pushd ~/elsewhere; pushd; cat top.md",
        "cd docs; popd 2>/dev/null; cat kbl/top.md",
        # a recursive read from the folder the shell stayed in
        "cd /nonexistent 2>/dev/null; grep -rn alpha .",
        "cd ~/elsewhere; cd /nonexistent 2>/dev/null; cd -; rg alpha",
        # inside a loop and a group
        "for d in /nonexistent; do cd $d 2>/dev/null; cat docs/kbl/top.md; done",
        "cd docs; { cd /nonexistent 2>/dev/null; cat kbl/top.md; }",
    ],
)
def test_a_read_after_a_refused_cd_is_judged_from_where_the_shell_stayed(home: Path, command: str) -> None:
    _denied(_run(home, command))


@pytest.mark.parametrize(
    "command",
    [
        "cd /nonexistent 2>/dev/null; echo x > .git/hooks/pre-commit",
        "pushd -n /x 2>/dev/null; rm .git/hooks/pre-commit",
    ],
)
def test_a_write_after_a_refused_cd_is_judged_from_where_the_shell_stayed(home: Path, command: str) -> None:
    _denied(_run(home, command))


@pytest.mark.parametrize(
    "command",
    [
        # a cd that lands
        "cd docs && cat a.md",
        "cd docs; cat a.md",
        "cd docs; cd -q ../scripts; cat a.md",
        "cd -P docs; cat a.md",
        "cd ~/elsewhere; grep -rn alpha .",
        "cd ~/elsewhere && ls; cd -; ls scripts",
        "pushd docs >/dev/null; ls; popd >/dev/null; ls scripts",
        "cd docs/kbl; pushd ~/elsewhere; pushd b; popd; cat top.md",
        # what follows `cd x &&` never runs when the cd is refused
        "cd docs/kbl; cd /nonexistent && cat top.md",
        "cd /nonexistent 2>/dev/null && cat docs/kbl/top.md",
        "cd /nonexistent && for f in *.md; do cat $f; done",
        "cd docs/kbl; cd /nonexistent && { ls; cat top.md; }",
        "cd docs/kbl; test -d ~/elsewhere/build && cd ~/elsewhere/build && cat top.md",
        # a folder the command makes first
        "cd docs/kbl; mkdir -p ~/elsewhere/out && cd ~/elsewhere/out && cat top.md",
        "cd docs/kbl; mkdir -p ~/elsewhere/out; cd ~/elsewhere/out; cat top.md",
        "cd docs/kbl; mkdir -p ~/elsewhere/a/b; cd ~/elsewhere/a; cat top.md",
        "cd docs/kbl; cp -R ~/elsewhere ~/copy; cd ~/copy; cat top.md",
        "cd docs/kbl; cp -R ~/elsewhere ~/copy; cd ~/copy/sub; cat top.md",
        'D=$(mktemp -d); cd "$D"; cat notes.txt',
        # a folder the gate can't work out: recorded, as before
        'cd "$(git -C ~/elsewhere rev-parse --show-toplevel)"; ls scripts',
        'cd "$SOMEWHERE"; ls',
    ],
)
def test_a_cd_that_lands_or_guards_what_follows_is_judged_as_before(home: Path, command: str) -> None:
    assert _run(home, command) is None


def test_a_refused_cd_outside_the_vault_denies_nothing(home: Path) -> None:
    out = _run(home, "cd /nonexistent 2>/dev/null; cat notes.txt; ls", cwd=home / "elsewhere")
    assert out is None


def test_too_many_folders_to_judge_from_is_refused(home: Path) -> None:
    cds = "; ".join(f"cd /nonexistent{i}/n 2>/dev/null || cd ~/elsewhere/n{i} 2>/dev/null" for i in range(12))
    _denied(_run(home, f"{cds}; cat a.md"))
