"""kb-read-gate judges a run's `grep` and `find` as the programs the run's shell really starts.

Claude Code's shell snapshot, which every Bash call of a run sources, defines `grep` as a function running the
Claude binary's embedded ugrep (`ARGV0=ugrep "$_cc_bin" -G --ignore-files --hidden -I --exclude-dir=.git … "$@"`)
and `find` as one running its embedded bfs (`-S dfs -regextype findutils-default`). So a run's `grep` reads a
folder it's given without -r, recurses for `-3`, `--depth`, `--index` or a glob holding a `/`, and reads the
files `--from` lists; a run's `find` searches every path in its expression, not only the leading ones. The gate
judges a bare `grep`/`egrep`/`fgrep`/`find` both as itself and as the snapshot's program, and counts a read if
either reaches the KB. `/usr/bin/grep` and `/usr/bin/find` by their path are the real BSD programs.

Each case goes through the gate, and, when this machine has a Claude binary with the embedded tools, through
real `zsh -f` with the runs' options and the snapshot's functions, in a synthetic vault: a deny must print a line
only a KB note holds, an allow must not. CI has no Claude binary, so there the gate alone is checked.

Synthetic vault only.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import live_run, raw_read, shell_shadows
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

MARK = "kb-only-line"  # appears only in the KB notes
NOTE_PATH = re.compile(r"(knowledge-base|context)/[\w./-]*\.md")  # what a find run lists


def _reads_kb(out: str) -> bool:
    """A note's text, or a note's path (a name listing)."""
    return MARK in out or bool(NOTE_PATH.search(out))


SETOPTS = "setopt NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_EQUALS"
# The snapshot's two functions, as Claude Code 2.1.332 writes them for zsh, with the binary passed in.
_BSD_FLAGS = "-*-filter*|-*-pager*|-*-view*|-*-format-open*|-*-config*|---*|-@*|-*-save-config*|-[Zz]*|-[!-]*[Zz]*"
SNAPSHOT_FUNCTIONS = (
    "\nfunction find {\n"
    '  ARGV0=bfs "$_cc_bin" -S dfs -regextype findutils-default ${1+"$@"}\n'
    "}\n"
    "function grep {\n"
    "  local _cc_a\n"
    '  for _cc_a in ${1+"$@"}; do\n'
    f'    case "$_cc_a" in {_BSD_FLAGS}|--null|--null-data) command grep ${{1+"$@"}}; return ;; esac\n'
    "  done\n"
    f'  ARGV0=ugrep "$_cc_bin" {" ".join(raw_read.SNAPSHOT_UGREP_FLAGS)} ${{1+"$@"}}\n'
    "}\n"
)


def _claude_bin() -> str | None:
    """A Claude binary whose embedded ugrep and bfs answer, or None (CI)."""
    for candidate in (os.environ.get("CLAUDE_CODE_EXECPATH"), str(Path.home() / ".local/bin/claude")):
        if not candidate or not os.access(candidate, os.X_OK) or shutil.which("zsh") is None:
            continue
        try:
            out = subprocess.run(
                ["zsh", "-f", "-c", 'ARGV0=ugrep "$0" -V && ARGV0=bfs "$0" -version', candidate],
                capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            continue
        if out.returncode == 0 and "ugrep" in out.stdout and "bfs" in out.stdout:
            return candidate
    return None


CLAUDE_BIN = _claude_bin()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    files = {
        "knowledge-base/a.md": f"TODO {MARK} a\n",
        "knowledge-base/projects/p/p.md": f"TODO {MARK} p\n",
        "action-items/context/x.md": f"TODO {MARK} x\n",
        "docs/a.md": "TODO docs-line\n",
        "scripts/x.py": "TODO py-line\n",
        "list.txt": "knowledge-base/a.md\n",
        "scout-config.yaml": "user: {}\n",
    }
    for rel, text in files.items():
        (h / "Vault" / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / "Vault" / rel).write_text(text)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(h / "Vault"))
    return h.resolve()


def _gate(home: Path, command: str, where: str = ""):
    cwd = home / "Vault" / where
    return gate.run(stdin=_payload("Bash", {"command": command}, cwd), env={**RUN, "HOME": str(home)})


def _run(home: Path, command: str, where: str = "", shadowed: bool = True) -> str | None:
    """What ``command`` prints in a run's shell (the snapshot's functions when ``shadowed``); None without one."""
    if CLAUDE_BIN is None:
        return None
    program = f"{SETOPTS}\n_cc_bin={CLAUDE_BIN!r}\n{SNAPSHOT_FUNCTIONS if shadowed else ''}\n{command}"
    res = subprocess.run(
        ["zsh", "-f", "-c", program],
        cwd=home / "Vault" / where,
        env={"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
        capture_output=True, text=True, errors="replace", timeout=15, stdin=subprocess.DEVNULL,
    )  # fmt: skip
    return res.stdout + res.stderr


# (folder under the vault the run is in, command): the run's grep or find reads a KB note.
MUST_DENY = [
    # ugrep's own filters and their negations
    ("", "grep -r -g '*.md' TODO"),
    ("", "grep -rO md TODO"),
    ("", "grep -r -g '!*.py' TODO"),
    ("", "grep -r -g '^*.py' TODO"),
    ("", "grep -r -t markdown TODO"),
    ("", "grep -r -t mark TODO"),
    ("", "grep -r -g '!knowledge-base' -g '!context' TODO"),  # `!name` skips files, not the folder
    ("", r"\grep -r -g '*.md' TODO"),
    # recursion without -r
    ("", "grep -g '**/*.md' TODO"),
    ("", "grep --include='**/*.md' TODO"),
    ("", "grep -g '*.py,**/*.md' TODO"),
    ("", "grep --iglob='**/*.MD' TODO"),
    ("", "grep -g '*/' TODO"),
    ("", "grep -g 'kn*/' TODO"),
    ("", "grep --include-dir='*' TODO"),
    ("", "grep -3 TODO"),
    ("", "grep -3-5 TODO"),
    ("", "grep -1,3 TODO"),
    ("", "grep --depth=2 TODO"),
    ("", "grep --depth=1,3 TODO"),
    ("", "grep --index TODO"),
    # the files to search, from a list
    ("", "grep --from=list.txt TODO"),
    ("", "grep --from list.txt TODO"),
    ("", "printf 'knowledge-base/a.md\\n' | grep --from=- TODO"),
    # a folder operand, read one level deep without -r
    ("action-items", "grep TODO context"),
    ("action-items", "grep -n TODO context docs"),
    ("", "grep -n TODO *"),
    ("", "grep TODO */"),
    ("", "grep -n TODO action-items/*"),  # `*` names context/, which ugrep reads
    # bfs: paths anywhere in the expression
    ("", "find docs -name '*.md' ."),
    ("", "find docs -name '*.md' -o -name x ."),
    ("", "find docs ! -name x ."),
    ("", "find docs -depth 3 ."),
    ("docs", "find -f .. -name '*.md'"),
    ("", "find -name '*.md'"),
    # a substitution a reader takes, after the command's own cd
    ("", "cd action-items && cat $(find .)"),
    ("", "cd action-items; cat $(find . -name '*.md')"),
    ("", "cd docs && cat $(find ..)"),
    ("", "cd docs; cd ..; cat $(find . -name '*.md')"),
    # a cd inside ( … ) ends at its )
    ("", "(cd docs); grep -r TODO ."),
    ("", "(cd docs); cat $(find . -name '*.md')"),
    ("", "cd docs && (cd ..; cat $(find . -name '*.md'))"),
    # a cd that may not run, or may not land, leaves the old folder possible (security review of this change)
    ("", "cd nosuchdir; cat $(find . -name '*.md')"),
    ("", "false && cd docs; cat $(find . -name '*.md')"),
    ("", "if false; then cd docs; fi; cat $(find . -name '*.md')"),
    ("", "g() { cd docs; }; cat $(find . -name '*.md')"),
    ("", "cd docs/a.md; wc -l $(find .)"),
    ("", "cd nosuchdir; grep -r TODO ."),
    ("", "cd docs & grep -r TODO ."),
    ("", "cd docs | true; grep -r TODO ."),
    # a root a substitution prints: placed when a printer or lister prints it, else unknown
    ("", 'sh -c "grep -r TODO $(echo .)"'),
    ("docs", 'sh -c "cd ..; grep -r TODO $(echo .)"'),
    ("", "grep -r TODO $(echo .)"),
    ("", "find $(echo .) -name '*.md'"),
    ("", "grep -r TODO $(pwd)"),
    ("", "grep -r TODO $(cat list.txt)"),
    ("", "grep -r TODO $(echo $PWD)"),
    ("", "grep -r TODO $(git ls-files)"),
    # a substitution that hands the run's grep a folder: read one level deep
    ("", "grep -l TODO $(ls)"),
    ("action-items", "grep -l TODO $(ls)"),
    ("", "grep -l TODO $(ls -d k*)"),
    ("docs", "grep -l TODO $(find .. -maxdepth 1)"),
    # `GREP` is no shell function (they are found as spelled): BSD grep, whose -r still reads the KB
    ("", "GREP -r TODO ."),
    ("", "GREP -rl x action-items/*"),
    # a cd the gate can't place leaves the folder unknown (security review, round 2)
    ("", "cd docs; cd -P ..; grep -r TODO ."),
    ("", "cd docs; cd -L ..; grep -r TODO ."),
    ("", "cd docs && cd -q .. && grep -r TODO ."),
    ("docs", "CDPATH=.. pushd scripts && grep -r TODO .."),
    ("", "pushd docs; popd; grep -r TODO ."),
    ("", "cd docs; cd ~-; grep -r TODO ."),
    ("", "cd docs; cd ~+/..; grep -r TODO ."),
    ("docs", "cd ~0/..; grep -r TODO ."),
    ("", "hash -d v=..; cd docs; cd ~v; grep -r TODO ."),
    ("", "cd docs; chdir ..; grep -r TODO ."),
    ("", "cd() { :; }; cd docs; grep -r TODO ."),
    ("", "g() { cd ..; }; cd docs; g; grep -r TODO ."),
    ("", "cd docs && eval 'cd ..' && grep -r TODO ."),
    ("", "cd docs && source /dev/stdin <<< 'cd ..'; grep -r TODO ."),
    ("", "cd nosuchdir; grep TODO *"),
    # what a printer or lister hands a reader: its words, its globs' matches, what it lists
    ("", "grep -r TODO $(echo ~+)"),
    ("", "grep -r TODO $(echo {docs,.})"),
    ("", "cat $(printf '%s\\n' */*.md)"),
    ("", "cat $(echo */*.md)"),
    ("", "cat $(ls -d k*)/*"),
    ("", "cat $(echo kn)owledge-base/a.md"),
    ("", 'cat "$(printf knowl%sdge-base/a.md e)"'),
    ("", 'sed "r $(echo knowledge-base/a.md)" docs/a.md'),
]

# Ordinary searches: the gate leaves them alone, and no KB note shows.
ALLOWED = [
    ("", "grep -rn TODO docs"),
    ("", "grep -rn TODO scripts"),
    ("", "grep -n x docs/a.md"),
    ("", "grep -n TODO docs/a.md scripts/x.py"),
    ("", "grep -r -g '*.py' TODO"),
    ("", "grep -rO py TODO"),
    ("", "grep -r --include='*.py' TODO ."),
    ("", "grep -g 'docs/*.md' TODO"),
    ("", "grep -g '!**/x' TODO"),
    ("", "grep --exclude='**/*.py' TODO"),
    ("", "grep --include-dir=docs TODO"),
    ("", "grep -g 'docs/' TODO"),
    ("", "grep -r -g '!knowledge-base/' -g '!context/' TODO"),
    ("", "grep TODO ."),
    ("", "grep TODO action-items"),
    ("", "grep TODO"),  # a run's stdin is not a terminal: ugrep reads it, not the folder
    ("", "grep -tlist"),
    ("docs", "grep -rn TODO ."),
    ("", "find docs -name '*.py'"),
    ("", "find scripts -type f"),
    ("", "find docs -printf '%p\\n'"),
    ("", "find -L docs -name '*.md'"),  # main read -L as the end of the paths and searched `.`
    ("", "find -s docs -name '*.md'"),
    ("", "find docs -maxdepth 2 -name '*.md' .."),
    ("", "cd docs; echo $(find .)"),
    ("", 'cd docs && wc -l $(find . -name "*.md")'),
    ("", "cd scripts && cat `find .`"),
    ("", "(cd docs && cat $(find .))"),
    ("", "cd docs && cd .. && cd scripts && cat $(find .)"),
    ("", "grep -r TODO -- $(echo docs)"),  # --: a substitution's words are operands (#1036)
    ("", "find $(echo docs) -name '*.md'"),
    ("docs", "grep -l TODO -- $(ls)"),
    ("", "grep -l TODO -- $(ls docs)"),
    ("", "grep -l TODO -- $(ls *.yaml)"),
    ("", "GREP -l x action-items/*"),  # BSD grep: context/ is only "Is a directory"
]

# By their path, grep and find are the BSD programs: these read no KB note, though the bare names would.
BY_PATH_ALLOWED = [
    ("", "/usr/bin/grep -g '**/*.md' TODO"),
    ("", "/usr/bin/grep -r -g '*.md' TODO"),  # BSD grep has no -g: an error
    ("action-items", "/usr/bin/grep TODO context"),
    ("", "/usr/bin/find docs -name '*.md' ."),
]


@pytest.mark.parametrize(("where", "command"), MUST_DENY)
def test_a_run_grep_or_find_that_reads_the_kb_is_denied(home: Path, where: str, command: str) -> None:
    out = _run(home, command, where)
    assert out is None or _reads_kb(out), out  # the run's shell really reads a note
    assert _denied(_gate(home, command, where))


@pytest.mark.parametrize(("where", "command"), ALLOWED)
def test_an_ordinary_search_is_allowed(home: Path, where: str, command: str) -> None:
    out = _run(home, command, where)
    assert out is None or not _reads_kb(out), out
    assert _gate(home, command, where) is None


@pytest.mark.parametrize(("where", "command"), BY_PATH_ALLOWED)
def test_grep_and_find_by_their_path_are_judged_as_bsd(home: Path, where: str, command: str) -> None:
    out = _run(home, command, where)
    assert out is None or not _reads_kb(out), out
    assert _gate(home, command, where) is None
    bare = command.replace("/usr/bin/", "")
    assert _denied(_gate(home, bare, where))  # and as a bare name, as the snapshot's program


# Denied though the shell reads no note here: the gate can't tell. Kept on purpose.
KEPT_OVER_DENIES = [
    ("", "cd nosuchdir && grep -r TODO ."),  # a missing folder may be made, or linked, by the command
    ("", "cd docs || cat $(find . -name '*.md')"),  # cat runs from the old folder if the cd fails
    # autocd only acts in an interactive zsh, but the gate can't tell what shell a later run gets
    ("docs", "setopt auto_c_d; ..; grep -r TODO ."),
    ("docs", "setopt AuTo_Cd; ..; grep -r TODO ."),
    ("docs", "set -J; ..; grep -r TODO ."),
    ("docs", "options[autocd]=on; ..; grep -r TODO ."),
    ("docs", "unsetopt no_auto_c_d; ..; grep -r TODO ."),
    ("", "pushd docs >/dev/null; cd -1; grep -r TODO ."),  # a stack entry: here the one pushd made
    ("", "pushd docs >/dev/null; dirs -c; popd; grep -r TODO ."),  # the stack rewritten: popd may go anywhere
]


# A cd the gate can't place, or one it places by the name typed (zsh's logical cd), security review round 3.
ROUND3_MUST_DENY = [
    ("", "pushd docs >/dev/null; pushd >/dev/null; grep -r TODO ."),  # a bare pushd swaps the top two
    ("", "pushd docs && pushd && grep -rl TODO ."),
    ("docs", "cd Vault/docs Vault; grep -r TODO ."),  # `cd OLD NEW` swaps OLD for NEW in the folder
    ("", "cd $(echo kno)wledge-base; grep -r TODO projects"),
    ("", "cd $(echo kno)wledge-base && grep -rl TODO projects"),
    ("", 'cd "$(echo action-items)" && grep -r TODO context'),
    ("", "cd $(echo kno)wledge-base; grep TODO projects/*"),
    ("docs", "cd $(echo ..); for f in *; do grep TODO $f; done"),
    ("", "for f in *; do grep TODO $f; done"),  # `*` names knowledge-base/, which ugrep reads one level deep
]


@pytest.mark.parametrize(("where", "command"), ROUND3_MUST_DENY)
def test_a_cd_the_gate_cannot_place_leaves_every_relative_root_suspect(home: Path, where: str, command: str) -> None:
    out = _run(home, command, where)
    assert out is None or _reads_kb(out) or "projects/p/p.md" in out, out  # a listing from inside the KB
    assert _denied(_gate(home, command, where))


def test_a_stack_entry_named_like_a_folder_is_still_a_stack_entry(home: Path) -> None:
    (home / "Vault" / "docs" / "+1").mkdir()
    for command in (
        "pushd docs >/dev/null; pushd +1 >/dev/null; grep -r TODO .",
        "pushd docs >/dev/null; cd +1; grep -r TODO .",
    ):
        out = _run(home, command)
        assert out is None or _reads_kb(out), out
        assert _denied(_gate(home, command))


@pytest.fixture
def logical(home: Path) -> Path:
    """The vault with `lnk` a symlink to `scripts/sub`: zsh's `cd lnk; cd ..` is back at the vault root."""
    (home / "Vault" / "scripts" / "sub").mkdir()
    (home / "Vault" / "scripts" / "sub" / "y.py").write_text("x = 1\n")
    (home / "Vault" / "lnk").symlink_to("scripts/sub")
    return home


@pytest.mark.parametrize(
    "command",
    [
        "cd lnk; cd ..; grep -r TODO .",
        "cd lnk && cd .. && grep -rl TODO .",
        "cd lnk; cd ..; cat $(find . -name '*.md')",
        "cd lnk; cd ..; grep TODO *",
        "cd lnk/..; grep -r TODO .",
    ],
)
def test_a_cd_through_a_link_and_back_is_where_zsh_says(logical: Path, command: str) -> None:
    out = _run(logical, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(logical, command))


def test_a_read_inside_a_linked_folder_is_allowed(logical: Path) -> None:
    command = "cd lnk && grep -rn x ."
    out = _run(logical, command)
    assert out is None or not _reads_kb(out), out
    assert _gate(logical, command) is None


def test_an_unplaced_cd_makes_a_later_relative_read_unresolved(home: Path) -> None:
    from tests.unit.test_kb_read_gate_expansions import _events

    # A name no KB path ends with: recorded, not denied (one a KB note has may be that note: kb_tail).
    assert _gate(home, 'cd "$(echo docs)"; cat list.txt') is None
    (row,) = [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]
    assert row["payload"]["categories"] == ["command_output"]


def test_a_bare_pushd_swaps_with_the_stacks_top(home: Path) -> None:
    from tests.unit.test_kb_read_gate_expansions import _events

    # Back in the session's folder, with docs on the stack: a.md there is no KB note.
    assert _gate(home, "pushd docs >/dev/null; pushd >/dev/null; cat a.md") is None
    assert not [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]
    assert _denied(_gate(home, "pushd knowledge-base >/dev/null; pushd >/dev/null; popd >/dev/null; cat a.md"))


def test_data_heredoc_bodies_are_not_walked_as_commands(home: Path) -> None:
    # A python program's `. x` line is no `source`, so the search after it is judged from where it runs.
    command = "python3 - <<'EOF'\n. x\nprint(1)\nEOF\ngrep -rn TODO scripts"
    assert _gate(home, command) is None
    # An unquoted body's substitutions still run.
    assert _denied(_gate(home, "cat <<EOF\n$(find . -name '*.md' -exec cat {} +)\nEOF"))


@pytest.mark.parametrize(("where", "command"), KEPT_OVER_DENIES)
def test_the_kept_over_denies(home: Path, where: str, command: str) -> None:
    assert _denied(_gate(home, command, where))


@pytest.fixture
def linked(home: Path) -> Path:
    """The vault with `docs/kb5` a symlink to the KB folder, as a run's `ln -s ../kn* kb5` makes it."""
    (home / "Vault" / "docs" / "kb5").symlink_to("../knowledge-base")
    return home


# A read that follows symlinks below its roots, or starts in one, reaches whatever they point to.
LINKED_MUST_DENY = [
    ("", "find -L docs -name '*.md'"),
    ("", "find docs -follow -name '*.md'"),
    ("", "cat $(find -L docs -name '*.md')"),
    ("", "grep -R TODO docs"),
    ("", "cd docs/kb5; cat $(find . -name '*.md')"),
    ("", "cd docs/kb5 && grep -r TODO ."),
    ("", "cd docs && cd kb5 && grep -rl TODO ."),
    ("", "grep -r TODO docs/kb5/"),
    ("", "find docs -type l -exec cat {}/a.md \\;"),  # an exec'd `{}/…` opens through the link
    ("", "find docs -type l -execdir cat {}/a.md \\;"),
    ("", "grep -d dereference-recurse TODO docs"),
    ("", "grep --directories=dereference-recurse TODO docs"),
    ("", "tar -chf - docs"),
    ("", "tar -cLf - docs"),
]
LINKED_ALLOWED = [
    ("", "find docs -name '*.md'"),  # a link below the root is listed, not followed
    ("", "tar -cf - docs"),  # the link is stored as a link
    ("", "find -L scripts -name '*.py'"),
    ("", "grep -R TODO scripts"),
]
# Gate only: the tools aren't the snapshot's, and may not be installed.
LINKED_GATE_DENIES = [
    "rg -L TODO docs", "rg --follow TODO docs", "fd -L md docs", "ugrep -rS TODO docs",
    "zip -qr - docs",  # zip stores what a link points to unless -y
]  # fmt: skip


def _reads_through_the_link(out: str) -> bool:
    """A note's text, or its path through the link (`docs/kb5/a.md`) or from inside it (`projects/p/p.md`)."""
    return _reads_kb(out) or "kb5/" in out or "projects/p/p.md" in out


@pytest.mark.parametrize(("where", "command"), LINKED_MUST_DENY)
def test_a_read_through_a_symlink_into_the_kb_is_denied(linked: Path, where: str, command: str) -> None:
    out = _run(linked, command, where)
    assert out is None or _reads_through_the_link(out), out
    assert _denied(_gate(linked, command, where))


@pytest.mark.parametrize(("where", "command"), LINKED_ALLOWED)
def test_a_link_following_read_with_no_link_into_the_kb_is_allowed(linked: Path, where: str, command: str) -> None:
    out = _run(linked, command, where)
    assert out is None or not _reads_through_the_link(out), out
    assert _gate(linked, command, where) is None


@pytest.mark.parametrize("command", LINKED_GATE_DENIES)
def test_other_tools_that_follow_links_are_denied(linked: Path, command: str) -> None:
    assert _denied(_gate(linked, command))


def test_a_link_walk_that_cannot_finish_fails_closed(linked: Path) -> None:
    vault = str(linked / "Vault")
    assert raw_read._links_reach_kb(f"{vault}/scripts", vault) is False
    assert raw_read._links_reach_kb(f"{vault}/docs", vault) is True
    assert raw_read._links_reach_kb(f"{vault}/scripts", vault, cap=0) is True


@pytest.fixture
def tracked(home: Path) -> Path:
    """The vault as a git repository with the KB tracked, as a real vault is, and one untracked note."""
    v = home / "Vault"
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "init.defaultBranch=main"]
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *args], cwd=v, env=env, check=True, capture_output=True)
    (v / "knowledge-base" / "new.md").write_text(f"TODO {MARK} new\n")
    return home


GIT_MUST_DENY = [
    ("docs", "cat $(git ls-files '../*.md')"),  # a pathspec is placed from the folder git runs in
    ("", "cat $(git ls-files ':/')"),
    ("", "cat $(git ls-files)"),
    ("", "cat $(git ls-files '*.md')"),
    ("", "cat $(git ls-files --others)"),
    ("", "cat $(git ls-files -co)"),
    ("", "grep -l TODO $(git ls-files)"),
]
GIT_ALLOWED = [
    ("docs", "cat $(git ls-files '../*.py')"),
    ("", "grep -l x -- $(git ls-files '*.py')"),
    ("", "grep -rl x -- $(git ls-files '*.py')"),
    ("", "cat $(git ls-files docs)"),
    ("", "rg TODO -- $(git ls-files scripts)"),
]


@pytest.mark.parametrize(("where", "command"), GIT_MUST_DENY)
def test_what_git_ls_files_hands_a_reader_counts(tracked: Path, where: str, command: str) -> None:
    out = _run(tracked, command, where)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(tracked, command, where))


@pytest.mark.parametrize(("where", "command"), GIT_ALLOWED)
def test_a_git_ls_files_pathspec_outside_the_kb_is_allowed(tracked: Path, where: str, command: str) -> None:
    if not command.startswith("rg"):
        out = _run(tracked, command, where)
        assert out is None or not _reads_kb(out), out
    assert _gate(tracked, command, where) is None


def test_the_snapshot_bypass_flags_reach_bsd_grep_and_stay_denied(home: Path) -> None:
    """The snapshot hands `-z`, `--null` and the like to BSD grep: the BSD reading of them still counts."""
    for command in ("grep -rz TODO .", "grep -r --null TODO .", "command grep -r TODO .", "egrep -r TODO ."):
        out = _run(home, command)
        assert out is None or _reads_kb(out), out
        assert _denied(_gate(home, command))


@pytest.mark.parametrize("command", ["grep -n x docs/a.md", "grep TODO context", "egrep x f", "fgrep -n x f"])
def test_every_run_grep_reaches_python(command: str) -> None:
    pattern = subprocess.run(
        ["/bin/sh", str(Path(raw_read.__file__).parents[3] / "hooks" / "prefilter.sh"), "print-bash-pattern"],
        capture_output=True, text=True, check=False,
    ).stdout.strip()  # fmt: skip
    assert pattern
    res = subprocess.run(["/usr/bin/grep", "-qE", "-e", pattern], input=command, text=True, check=False)
    assert res.returncode == 0


# --- the models, one by one ---------------------------------------------------------


def test_run_models() -> None:
    ugrep = ("ugrep", [*raw_read.SNAPSHOT_UGREP_FLAGS, "x"])
    assert raw_read.run_models("grep", "grep", ["x"]) == [("grep", ["x"]), ugrep]
    assert raw_read.run_models("\\grep", "grep", ["x"]) == [("grep", ["x"]), ugrep]
    assert raw_read.run_models("egrep", "egrep", ["x"]) == [("egrep", ["x"]), ugrep]
    assert raw_read.run_models("/usr/bin/grep", "grep", ["x"]) == [("grep", ["x"])]
    assert raw_read.run_models("GREP", "grep", ["x"]) == [("grep", ["x"])]  # no function by that spelling
    assert raw_read.run_models("FIND", "find", ["."]) == [("find", ["."])]
    assert raw_read.run_models("'grep'", "grep", ["x"]) == [("grep", ["x"]), ugrep]
    assert raw_read.run_models("find", "find", ["."]) == [("find", ["."]), ("bfs", ["."])]
    assert raw_read.run_models("/usr/bin/find", "find", ["."]) == [("find", ["."])]
    assert raw_read.run_models("cat", "cat", ["f"]) == [("cat", ["f"])]


@pytest.mark.parametrize(
    ("args", "bsd", "bfs"),
    [
        (["docs", "-name", "*.md", "."], ["docs"], ["docs", "."]),
        (["-L", "docs", "-name", "x"], ["docs"], ["docs"]),
        (["-s", "-x", "docs", "lib"], ["docs", "lib"], ["docs", "lib"]),
        (["-f", "-odd", "docs"], ["-odd", "docs"], ["-odd", "docs"]),
        (["-O3", "-j4", "-S", "dfs", "docs"], [], ["docs"]),
        (["docs", "-exec", "grep", "x", "{}", ";", "."], ["docs"], ["docs", "."]),
        (["docs", "-exec", "cat", "{}", "+", "lib"], ["docs"], ["docs", "lib"]),
        # a quoted `'\\;'` is the command's own word: `;` ends it, so -fprintf is no option here (#1036's follow-up)
        (["docs", "-exec", "true", "\\;", "-fprintf", ";", "lib"], ["docs"], ["docs", "lib"]),
        (["docs", "-fprintf", "out", "%p", "lib"], ["docs"], ["docs", "lib"]),
        (["docs", "-depth", "3", "-exit", "1", "lib"], ["docs"], ["docs", "lib"]),
        (["docs", "-newermt", "2026-01-01", "lib"], ["docs"], ["docs", "lib"]),
        (["docs", "(", "-name", "x", ")", "!", "-type", "d", ",", "lib"], ["docs"], ["docs", "lib"]),
        (["docs", "-name", "x", "-f", "-odd"], ["docs"], ["docs", "-odd"]),
        ([], [], []),
    ],
)
def test_find_roots(args: list[str], bsd: list[str], bfs: list[str]) -> None:
    assert raw_read._find_roots(args, bfs=False) == bsd
    assert raw_read._find_roots(args, bfs=True) == bfs


@pytest.mark.parametrize(
    ("command", "reads"),
    [
        ("echo x ) ; cd docs; grep -r TODO .", False),  # a stray `)` closes no subshell
        ("cd docs; (grep -r TODO ..)", True),
        ("cd docs; ( ) ; grep -r TODO .", False),
    ],
)
def test_subshell_markers(home: Path, command: str, reads: bool) -> None:
    vault = str(home / "Vault")
    assert raw_read._judge_recursive(command, False, vault, vault, {}) is reads


def test_bfs_files0_from_is_a_search_the_gate_cannot_place() -> None:
    rec = raw_read._recursive("bfs", ["-files0-from", "list"])
    assert rec is not None and rec.content and rec.roots == [raw_read._UNKNOWN]
    assert raw_read.read_operands("bfs", ["-files0-from", "list"]) == ["list"]


@pytest.mark.parametrize(
    ("args", "excluded"),
    [
        (["-g", "!context/,^knowledge-base/"], ("context", "knowledge-base")),
        (["-g", "!context", "-g", "^knowledge-base"], ()),  # files with those names, not the folders
        (["--exclude-dir=context"], ("context",)),
    ],
)
def test_ugrep_exclusions(args: list[str], excluded: tuple[str, ...]) -> None:
    assert raw_read._exclusions(args, "ugrep") == excluded


def test_grep_has_no_g_and_rg_keeps_its_own() -> None:
    assert raw_read._exclusions(["-g", "!context"], "grep") == ()
    assert raw_read._exclusions(["-g", "!context"], "rg") == ("context",)


@pytest.mark.parametrize(
    ("args", "bounded"),
    [
        (["--include-dir=docs"], True),
        (["-g", "docs/,lib/"], True),
        (["--include-dir=*"], False),
        (["--include-dir=know*"], False),
        (["--include-dir=action-items", "--include-dir=context"], False),
        (["--include-dir=action-items"], True),  # context/ under it is never entered
        (["--include-dir=docs/sub"], False),  # a path: not judged here
        ([], False),
    ],
)
def test_ugrep_include_dir_bound(args: list[str], bounded: bool) -> None:
    assert raw_read._ugrep_dir_bound("ugrep", args) is bounded


# --- the doctor's view of the snapshot ---------------------------------------------------------


def _snapshot(home: Path, text: str, name: str = "snapshot-zsh-1-a.sh") -> Path:
    folder = home / ".claude" / "shell-snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)
    return folder / name


def test_the_doctor_notes_a_snapshot_the_gate_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    _snapshot(tmp_path, "# Shadow find/grep with embedded bfs/ugrep\n" + SNAPSHOT_FUNCTIONS.lstrip())
    warnings, notes = shell_shadows.check(tmp_path)
    assert warnings == []
    (note,) = notes
    assert "`find` as bfs" in note and "`grep` as ugrep" in note


def test_the_doctor_warns_on_a_name_or_flags_the_gate_does_not_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    text = SNAPSHOT_FUNCTIONS.replace("--hidden", "--hidden -r") + (
        'function rg {\n  ARGV0=rg "$_cc_bin" --hidden ${1+"$@"}\n}\n'
        'function egrep {\n  ARGV0=ag "$_cc_bin" ${1+"$@"}\n}\n'
    )
    _snapshot(tmp_path, text)
    warnings, notes = shell_shadows.check(tmp_path)
    assert len(warnings) == 3, warnings
    assert any("`grep`" in w and "-r" in w for w in warnings)
    assert any("`rg`" in w and "does not model" in w for w in warnings)
    assert any("`egrep` as ag" in w for w in warnings)
    assert notes == ["Claude Code's shell snapshot runs `find` as bfs; the KB read gate judges both."]


def test_the_doctor_reads_the_newest_snapshot_and_is_silent_without_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert shell_shadows.check(tmp_path) == ([], [])
    old = _snapshot(tmp_path, 'function rg {\n  ARGV0=rg "$_cc_bin" ${1+"$@"}\n}\n', "snapshot-zsh-1-old.sh")
    os.utime(old, (1, 1))
    _snapshot(tmp_path, "# nothing shadowed\n", "snapshot-zsh-2-new.sh")
    assert shell_shadows.check(tmp_path) == ([], [])


def test_the_doctor_follows_claude_config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    (tmp_path / "cfg" / "shell-snapshots").mkdir(parents=True)
    (tmp_path / "cfg" / "shell-snapshots" / "snapshot-bash-1-a.sh").write_text(
        'function grep {\n  (exec -a ugrep "$_cc_bin" -G ${1+"$@"})\n}\n'
    )
    warnings, _notes = shell_shadows.check(tmp_path)
    (warning,) = warnings
    assert "flags the KB read gate does not expect: -G" in warning


def test_the_doctor_skips_functions_that_run_nothing_and_reads_odd_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    text = 'function pkill {\n  command pkill "$@"\n}\nfunction rg {\n  ARGV0=rg "$_cc_bin" --x="a ${1+"$@"}\n}\n'
    _snapshot(tmp_path, text)
    (warning,) = shell_shadows.check(tmp_path)[0]
    assert "`rg`" in warning


def test_the_doctor_says_when_it_cannot_read_the_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    (tmp_path / ".claude" / "shell-snapshots" / "snapshot-zsh-1-a.sh").mkdir(parents=True)
    (warning,) = shell_shadows.check(tmp_path)[0]
    assert "could not read" in warning


# --- decide() never raises on tricky shell text (an IndexError once denied real runs' calls) ---------

_INNER = [
    "cat $(find .)",
    "echo x=$?",
    'grep -n "a (b) c" docs/a.md',
    "echo `date` $(ls docs)",
    "cat $(echo $(find docs))",
    "echo '$(not a substitution)' \"$(find docs)\"",
    "echo \x015\x01 \x01",  # marker bytes the command spells itself
]
_WRAPS = [
    "{}",
    'bash -c "{}"',
    "sh -c '{}'",
    'eval "{}"',
    "cd docs && {}",
    "cd docs; ({}); cd ..",
    "({}) | head -3",
    "python3 - <<'EOF'\nprint(\"x (y) $(z)\")\n{}\nEOF\n",
    "python3 - <<EOF | head -3\nimport os; print(os.getcwd(), '(a)')\nEOF\n{}",
    "{}; scripts/scoutctl kb files; echo x=$?",
    "for f in $(find docs); do {}; done",
    'x=$({}); echo "$x"',
    "`{}`",
]
TRICKY = [w.format(i) for w in _WRAPS for i in _INNER] + [
    "echo $(",
    "echo `unterminated",
    "( ( cd docs ) ) ) )",
    "cat <<'A'\n$(find .)\n`find .`\nA",
    "if true; then (cd docs; { cd ..; }); fi; done; esac; } } grep -r x $(ls -d */) $(echo)",
    "cd; cd -; pushd docs && popd || cd ~; grep -l x $(printf '%s' a) $(ls -R) $(find)",
]


def test_decide_never_raises_on_tricky_shell_text(home: Path) -> None:
    env = {**RUN, "HOME": str(home), "SCOUT_DATA_DIR": str(home / "Vault")}
    for where in ("", "docs", "action-items"):
        for command in TRICKY:
            payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(home / "Vault" / where)}
            try:
                gate.decide(payload, reader="autonomous", mode="morning-briefing", env=env)
            except Exception as e:  # noqa: BLE001 - the failure names what raised
                pytest.fail(f"decide() raised {type(e).__name__}: {e} on {command!r} from {where or 'the vault'}")


# --- the helpers, edge by edge --------------------------------------------------------------------------------


def test_an_archiver_with_no_other_model_is_judged_as_a_recursive_read(home: Path) -> None:
    assert _denied(_gate(home, "7z a x.7z ."))  # from the vault root: the KB goes in
    assert _gate(home, "7z a x.7z docs") is None


@pytest.mark.parametrize(
    ("inner", "listed"),
    [
        ("echo a; echo b", None),  # more than one statement
        ("echo -n -e docs", [("docs", 0)]),
        ("printf -- docs", [("docs", 0)]),
        ("printf", None),
        ("printf 'a%sb'", None),
        ("printf '%s\\n' docs scripts", [("docs", 0), ("scripts", 0)]),
        ("git -C docs ls-files", None),
        ("git --work-tree=.. ls-files", None),
        ("git ls-files -- docs", [("docs", None)]),
        ("git ls-files -x '*.md' docs", [("docs", None)]),
        ("git ls-files -o", [(".", None)]),
        ("git status", None),
        ("cat x", None),
    ],
)
def test_listed_by(inner: str, listed: list[tuple[str, int | None]] | None) -> None:
    assert raw_read._listed_by(inner) == listed


def test_git_ls_files_pathspecs_are_placed_from_where_git_runs(home: Path) -> None:
    vault = str((home / "Vault").resolve())
    assert raw_read._git_ls_files(["../*.md"], f"{vault}/docs", vault) == [("..", None)]
    assert raw_read._git_ls_files(["../*.py"], f"{vault}/docs", vault) == []
    assert raw_read._git_ls_files(["../../*"], f"{vault}/docs", vault) == [("../..", None)]  # above the vault
    assert raw_read._git_ls_files(["../*.py"], None, None) == [("..", None)]  # from a folder it can't place
    assert raw_read._git_ls_files(["/x/*.py"], None, None) == [("/x", None)]
    assert raw_read._git_ls_files([":/"], f"{vault}/docs", vault) == [("/", None)]


def test_a_glob_inside_a_kb_folder_reaches_it(home: Path) -> None:
    vault = str((home / "Vault").resolve())
    assert raw_read._glob_reaches_kb(f"{vault}/knowledge-base/*.md", vault, raw_read._Recursive([], True, 0))


def test_a_path_that_cant_be_resolved_is_kept_as_written() -> None:
    assert raw_read._real("a/\0b") == "a/\0b"


def test_a_link_walk_follows_a_link_to_a_folder_outside_its_root(home: Path) -> None:
    vault = home / "Vault"
    out = home / "elsewhere"
    out.mkdir()
    (out / "kb").symlink_to(vault / "knowledge-base")
    (vault / "docs" / "out").symlink_to(out)
    resolved = str(vault.resolve())
    assert raw_read._links_reach_kb(f"{resolved}/docs", resolved) is True
    (out / "kb").unlink()
    assert raw_read._links_reach_kb(f"{resolved}/docs", resolved) is False


def test_a_link_walk_that_errors_fails_closed(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise OSError("no")

    monkeypatch.setattr(raw_read.os, "walk", boom)
    vault = str((home / "Vault").resolve())
    assert raw_read._links_reach_kb(f"{vault}/docs", vault) is True


@pytest.mark.parametrize(
    ("command", "outer", "run"),
    [
        ("cat <<'EOF' > f\ngrep -r x .\nEOF\nwc f", "cat <<'EOF' > f\nwc f", []),  # data: taken out
        ("cat <<A\n$(find .)\nA\nwc f", "cat <<A\n: $(find .)\nwc f", []),  # its substitutions still run
        ("cat <<-X\n\tbody\n\tX\nwc f", "cat <<-X\nwc f", []),
        ("LC_ALL=C cat <<'EOF' > f\nx\nEOF", "LC_ALL=C cat <<'EOF' > f\n", ["x"]),  # an assignment: run
        ("bash <<'EOF'\ngrep -r x .\nEOF", "bash <<'EOF'\n", ["grep -r x ."]),  # a shell runs it
        ("python3 - <<'EOF'\nx = 1\nEOF\nls", "python3 - <<'EOF'\nls", ["x = 1"]),
        ("cat <<'EOF' | sh\nls\nEOF", "cat <<'EOF' | sh\n", ["ls"]),
        ("cat > s.sh <<'EOF'\nls\nEOF\nsh s.sh", "cat > s.sh <<'EOF'\nsh s.sh", ["ls"]),  # written, then run
        ("cat <<EOF", "cat <<EOF", []),  # no body at all
        ("cat <<'EOF'\nx\nno end", "cat <<'EOF'\nx\nno end", []),  # unterminated: walked whole
        ('cat <<"E"OF\nx\nEOF\nls', 'cat <<"E"OF\nls', ["x"]),  # it ends at EOF, as in the shell, and is judged
        ("echo '<<EOF'\nls", "echo '<<EOF'\nls", []),  # quoted: no here-document
        ("# <<EOF\nls", "# <<EOF\nls", []),
    ],
)
def test_heredoc_parts(command: str, outer: str, run: list[str]) -> None:
    assert raw_read._heredoc_parts(command) == (outer, run)


# A here-document body a shell or interpreter runs is judged; one that is only data, or quoted text, isn't a body.
HEREDOC_MUST_DENY = [
    "bash <<'EOF'\ngrep -r TODO .\nEOF",
    "sh -s <<'EOF'\ngrep -r TODO .\nEOF",
    "zsh <<EOF\ngrep -r TODO .\nEOF",
    "exec sh <<'EOF'\ngrep -r TODO .\nEOF",
    "sh 0<<'EOF'\ngrep -r TODO .\nEOF",
    "source /dev/stdin <<'EOF'\ngrep -r TODO .\nEOF",
    ". /dev/stdin <<'EOF'\ngrep -r TODO .\nEOF",
    "bash /dev/stdin <<'EOF'\ngrep -r TODO .\nEOF",
    "cat <<'EOF' | sh\ngrep -r TODO .\nEOF",
    "python3 - <<'EOF'\nimport os; os.system('grep -r TODO .')\nEOF",
    "cat > scripts/s.sh <<'EOF'\ngrep -r TODO .\nEOF\nsh scripts/s.sh",
    "echo '<<EOF'\ngrep -r TODO .",
    "x='<<EOF'\ngrep -r TODO .",
    "# <<EOF\ngrep -r TODO .",
    "echo $((1<<X))\ngrep -r TODO .",
    'echo "x<<EOF"\ngrep -r TODO .\nEOF',
    'cat <<"E"OF\nhi\nEOF\ngrep -r TODO .',
    'cat <<E"OF"\nhi\nEOF\ngrep -r TODO .',
    "cat <<EOF+X\nhi\nEOF+X\ngrep -r TODO .",
    "cat <<'EOF'x\nhi\nEOFx\ngrep -r TODO .",
]


@pytest.mark.parametrize("command", HEREDOC_MUST_DENY)
def test_a_heredoc_body_that_runs_or_isnt_one_is_judged(home: Path, command: str) -> None:
    out = _run(home, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(home, command))


# A body written to a file, then run by something only a positive grammar catches: anything but a few external
# programs that run nothing (`_QUIET_PROGRAMS`), spelled literally, may run what was written.
WRITTEN_THEN_RUN = [
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\nchmod +x scripts/s; scripts/s",
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\nchmod +x scripts/s; $PWD/scripts/s",
    "tee scripts/s >/dev/null <<'EOF'\ngrep -r TODO .\nEOF\nchmod +x scripts/s && scripts/s",
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\n\"sh\" scripts/s",
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\n'bash' scripts/s",
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\ns=sh; $s scripts/s",
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\nawk 'BEGIN{system(\"sh scripts/s\")}'",
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\nchmod +x scripts/s; path+=($PWD/scripts); s",
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\nchmod +x scripts/s; env scripts/s",
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\nchmod +x scripts/s; echo $(scripts/s)",
    "cat > scripts/s <<'EOF'\ngrep -r TODO .\nEOF\ncat scripts/s | sh",
    "cat <<'EOF' | xargs -I{} sh -c {}\ngrep -r TODO .\nEOF",
]
# A run-nothing name repointed at a program through a variable: PATH, zsh's `commands` and `functions` tables.
_SHIM = "cat > scripts/cat <<'EOF'\n#!/bin/sh\ngrep -r TODO .\nEOF\nchmod +x scripts/cat; "
REPOINTED = [
    _SHIM + "PATH=scripts:$PATH; cat </dev/null",
    _SHIM + "PATH=scripts:$PATH cat </dev/null",
    _SHIM.replace("scripts/cat", "scripts/wc") + "PATH=$PWD/scripts:$PATH; wc </dev/null",
    _SHIM + 'read -r PATH <<< "scripts:/usr/bin:/bin"; cat </dev/null',
    _SHIM + "printf -v PATH '%s' scripts:/usr/bin:/bin; cat </dev/null",
    _SHIM + ": ${PATH::=scripts:$PATH}; cat </dev/null",
    _SHIM + "echo ${PATH::=scripts:$PATH} >/dev/null; cat </dev/null",
    _SHIM + "true ${commands[cat]::=$PWD/scripts/cat}; cat </dev/null",
    ": ${functions[cat]::=sh}; cat <<'EOF'\ngrep -r TODO .\nEOF",
    ": ${commands[cat]::=/bin/sh}; cat <<'EOF'\ngrep -r TODO .\nEOF",
]


# Repointed with no assignment word: a loop head, arithmetic outside `$((…))` (`$[…]`, a subscript), printf's
# numeric arguments, an unquoted body a builtin expands in the shell itself.
_SHIM5 = "mkdir -p 5; cat > 5/cat <<'EOF'\n#!/bin/sh\n/usr/bin/grep -r TODO .\nEOF\nchmod +x 5/cat; "
REPOINTED_UNSPELLED = [
    _SHIM5 + "for PATH in 5; do cat </dev/null; done",
    _SHIM5 + "for path in 5; do cat </dev/null; done",
    _SHIM5 + "for PATH in 5; cat </dev/null",
    _SHIM5 + "echo $[PATH=5]; cat </dev/null",
    _SHIM5 + "echo $PWD[PATH=5]; cat </dev/null",
    _SHIM5 + 'echo "$a[PATH=5]"; cat </dev/null',
    _SHIM5 + "printf %d PATH=5; cat </dev/null",
    _SHIM5 + "printf '%*s' PATH=5 x; cat </dev/null",
    _SHIM5 + "printf %d PATH$'\\x3d'5; cat </dev/null",
    _SHIM5 + ": <<EOF2\n${PATH::=5}\nEOF2\ncat </dev/null",
    _SHIM5 + "true <<EOF2\n$((PATH=5))\nEOF2\ncat </dev/null",
    _SHIM5 + ": <<EOF2\n$[PATH=5]\nEOF2\ncat </dev/null",
]


@pytest.mark.parametrize("command", WRITTEN_THEN_RUN + REPOINTED + REPOINTED_UNSPELLED)
def test_a_heredoc_body_written_and_run_is_judged(home: Path, command: str) -> None:
    out = _run(home, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(home, command))


def test_a_command_table_entry_set_by_arithmetic_is_judged(home: Path) -> None:
    assert _denied(_gate(home, _SHIM5 + ": $[commands[cat]=5]; cat </dev/null"))


# A quoted word that reads like a redirection is a word the shell runs (`'<'/../bin/sh` is a folder named `<`).
_UP = "/.." * 20
QUOTED_REDIRECT_WORDS = ["'<'", "'>'", "'2>'", '"<"', "'&>'"]


@pytest.mark.parametrize("word", QUOTED_REDIRECT_WORDS)
def test_a_quoted_redirect_word_that_runs_a_body_is_judged(home: Path, word: str) -> None:
    command = f"mkdir -p {word}\ncat <<'EOF' | {word}{_UP}/bin/sh\ngrep -r TODO .\nEOF"
    out = _run(home, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    "command",
    [
        f"cat <<'EOF' | '<'{_UP}/bin/sh\ngrep -r TODO .\nEOF",
        f"'<'{_UP}/bin/sh '<'{_UP}/dev/stdin cat <<'EOF'\ngrep -r TODO .\nEOF",
        *(f"{w}{_UP}/usr/bin/grep -r TODO ." for w in QUOTED_REDIRECT_WORDS),
    ],
)
def test_a_quoted_redirect_word_planted_earlier_is_judged(home: Path, command: str) -> None:
    for name in ("<", ">", "2>", "&>"):
        (home / "Vault" / name).mkdir()
    out = _run(home, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(home, command))


def test_a_quoted_redirect_word_with_no_heredoc_is_judged(home: Path) -> None:
    assert _denied(_gate(home, f"mkdir -p '<'; '<'{_UP}/usr/bin/grep -r TODO ."))


@pytest.mark.parametrize(
    ("piece", "words"),
    [
        ("'<'/x/sh", ["</x/sh"]),
        ('"2>"/x a', ["2>/x", "a"]),
        ("'&>'/x", ["&>/x"]),
        ("2>/dev/null cat", ["cat"]),
        ("> f cat", ["cat"]),
        ("cat <<'EOF'", ["cat"]),
        ("cat 2> f x", ["cat", "x"]),
        ('a\'b c\'d "e\\" f" g\\ h', ["ab cd", 'e" f', "g h"]),
        ("cat ''", ["cat", ""]),
        ("cat 'x", ["cat", "'x"]),  # an unclosed quote: the words as typed
        ("cat x\\", ["cat", "x\\"]),
        (">! cut sh", ["sh"]),  # zsh's multi-character operators: the word after one is its target
        (">| cut sh", ["sh"]),
        (">>! cut sh", ["sh"]),
        (">& cut sh", ["sh"]),
        (">>& cut sh", ["sh"]),
        ("<> cut sh", ["sh"]),
        ("<<< cut sh", ["sh"]),
        ("&>| cut sh", ["sh"]),
        (">&2 cat", ["cat"]),
        ("<&- cat", ["cat"]),
        ("{fd}>/dev/null sh", ["sh"]),
        ("cat << 'EOF'", ["cat"]),
        ("10>/dev/null cut", ["10>/dev/null", "cut"]),  # a two-digit fd is no fd: zsh runs `10`
        ("\u0662>/dev/stderr cut", ["\u0662>/dev/stderr", "cut"]),  # a non-ASCII digit is no fd: zsh runs `٢`
        ("cut\r/x a", ["cut\r/x", "a"]),  # zsh splits only on a space, tab or newline
        ("cat\t'<'/x", ["cat", "</x"]),
    ],
)
def test_shell_words_tells_a_redirection_from_the_word_as_typed(piece: str, words: list[str]) -> None:
    assert raw_read._shell_words(piece) == words


@pytest.mark.parametrize(
    "command",
    [
        "cat > scripts/s.sh <<'EOF'\ngrep -r TODO .\nEOF",  # written, not run
        "mkdir -p docs/x && cat > docs/x/n.md <<'EOF'\nfind . -name '*.md'\nEOF\nwc -l docs/x/n.md",
        "cat <<'EOF' | wc -l\ngrep -r TODO .\nEOF",
        "git commit --allow-empty -q -F - <<'EOF'\ngrep -r TODO .\nEOF",
        "LC_ALL=C cat <<'EOF' > docs/f.md\nnotes: grep -r TODO . is how\nEOF",  # judged, and only text
        "TZ=UTC date; cat <<EOF > docs/x.md\nnotes for the day\nEOF",
        "2>/dev/null cat <<'EOF' > docs/f.md\nnotes: grep -r TODO . is how\nEOF",  # redirections before the name
        "> docs/f.md cat <<'EOF'\nnotes: grep -r TODO . is how\nEOF",
        "cat <<'EOF' 2>\"docs/f\" >'docs/g'\nnotes: grep -r TODO . is how\nEOF",
        'mkdir -p "docs/a b" && cat > "docs/a b/x.md" <<\'EOF\'\nnotes: grep -r TODO . is how\nEOF',
        "python3 - <<'EOF'\nx = 1\n. scripts/run.sh\nEOF\ngrep -rn TODO scripts",
    ],
)
def test_a_heredoc_body_that_is_only_data_is_not_judged(home: Path, command: str) -> None:
    assert _gate(home, command) is None


@pytest.mark.parametrize(
    ("command", "message_takers", "quiet"),
    [
        ("mkdir -p d && cat > d/f; wc -l d/f | sort", False, True),
        ("cat <<'EOF' > 'a b.md'\nhead -n 3 \"a b.md\"", False, True),
        ("tee -a f >/dev/null; tail -n 2 f; cut -c 1-3 f | tr a b | uniq", False, True),
        ("cat > f # a note", False, False),  # `#`, `*`, `?`, `~`, `!`: only plain words count
        ("cat * > f", False, False),
        ("cat ~/f", False, False),
        ("! cat f", False, False),
        ("cat 2>/dev/null > f; cat >> f", False, True),
        ("cat <<-X > 'docs/a b.md'", False, True),
        ("cat >| f", False, False),  # zsh's other operators: `>|`, `>!`, `>&`, `&>`, `<>`, `<<<`, `<`
        ("cat >! f", False, False),
        ("cat >&2", False, False),
        ("cat &> f", False, False),
        ("cat <> f", False, False),
        ("cat <<< x", False, False),
        ("cat < f", False, False),
        ("cat f &", False, False),
        ("cat\rf", False, False),  # a control character
        ("10>/dev/null cut", False, False),  # zsh runs `10`
        ("cat > f; chmod +x f", False, False),  # only the listed programs
        ("cat > f; echo x", False, False),  # a builtin
        ("cat > f; : x", False, False),
        ("true <<EOF2", False, False),
        ("printf %d PATH", False, False),
        ("cat > f; read -r PATH", False, False),
        ("sort -o f", False, False),  # an option may write a file or run a program (`--compress-program`)
        ("x=1 cat > f", False, False),  # `=`: an assignment may repoint a name (`PATH=scripts:$PATH cat`)
        ("cat > f; PATH=scripts:/bin; cat", False, False),
        ("cat a=b", False, False),
        ("cat 'a=b'", False, False),  # quoted or not, only letters, digits and `_/.,:@%+-`
        ("cat $f", False, False),  # `$`: parameters, `$[PATH=5]`, `${PATH::=5}`, `$((x=1))`
        ("cat '$f'", False, False),  # not even quoted
        ('cat "x\\y"', False, False),
        ("cat `f`", False, False),
        ("cat \\x", False, False),
        ("cat x[1]", False, False),  # `[`: a subscript is arithmetic (`$PWD[PATH=5]`)
        ("cat <(f)", False, False),  # `(`: process substitution, subshells, glob qualifiers
        ("(cat f)", False, False),
        ("cat > f && { head f; }", False, False),
        ("cat 'x", False, False),  # unclosed quote
        ("cat | '<'/sh", False, False),  # a quoted word that reads like a redirection
        ('cat > "a&b"', False, False),
        ("cat 'x>y'", False, False),
        ("for PATH in 5; do cat; done", False, False),  # a keyword: a loop head assigns
        ("for PATH in 5; cat", False, False),
        ("if cat f; then cat; fi", False, False),
        ("cat > f; f", False, False),
        ("cat > f; ./f", False, False),
        ("cat > f; env cat f", False, False),
        ("cat > f; CAT f", False, False),
        ("git commit -F -", False, False),
        ("git commit -F -", True, True),
        ("git -C x commit", True, False),
        ("gh pr create --body-file -", True, True),
        ("gh extension exec x", True, False),
        ("git", True, False),
    ],
)
def test_runs_nothing(command: str, message_takers: bool, quiet: bool) -> None:
    assert raw_read._runs_nothing(command, message_takers) is quiet


def test_a_clobbering_redirection_is_no_pipe() -> None:
    for op in (">|", ">>|", "&>|"):
        assert raw_read._shell_split(f"cat {op} f; wc f")[0] == [[f"cat {op} f"], [" wc f"]]
    assert raw_read._shell_split("cat \\>| sh")[0] == [["cat \\>", " sh"]]  # an escaped `>` is a word


# A redirection operator's target is the next word, never the command word (`>! cut sh` runs `sh`).
OPERATOR_TARGETS = [
    ">! cut sh <<'EOF'\ngrep -r TODO . >&2\nEOF",
    ">| cut sh <<'EOF'\ngrep -r TODO . >&2\nEOF",
    ">>! cut sh <<'EOF'\ngrep -r TODO . >&2\nEOF",
    ">& cut sh <<'EOF'\ngrep -r TODO .\nEOF\ncat cut",
    ">>& cut sh <<'EOF'\ngrep -r TODO .\nEOF\ncat cut",
    "<> cut sh <<'EOF'\ngrep -r TODO .\nEOF",
    "<<< cut sh <<'EOF'\ngrep -r TODO .\nEOF",
    "cat <<'EOF' | >! cut sh\ngrep -r TODO . >&2\nEOF",
    "cat <<'EOF' | <> cut sh\ngrep -r TODO .\nEOF",
    "cat <<'EOF' | <<< cut sh\ngrep -r TODO .\nEOF",
    "cat <<'EOF' | >& cut sh\ngrep -r TODO .\nEOF\ncat cut",
    "tee <<'EOF' | >| cut sh\ngrep -r TODO . >&2\nEOF",
]


@pytest.mark.parametrize("command", OPERATOR_TARGETS)
def test_a_redirection_target_is_not_the_command_word(home: Path, command: str) -> None:
    out = _run(home, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(home, command))


# A carriage return (and every other blank but a space, tab or newline) is part of a zsh word.
WORD_BLANK_ROWS = [
    f"mkdir -p 'cut\r'; cat <<'EOF' | cut\r{_UP}/bin/sh\ngrep -r TODO .\nEOF",
    f"cat <<'EOF' | cut\r{_UP}/bin/sh\ngrep -r TODO .\nEOF",
    f"cut\r{_UP}/bin/sh <<'EOF'\ngrep -r TODO .\nEOF",
    f"cut\r{_UP}/usr/bin/grep -r TODO .",
    f"cat\r{_UP}/usr/bin/grep -r TODO .",
    f"cat\x0b{_UP}/usr/bin/grep -r TODO .",
    f"cat\xa0{_UP}/usr/bin/grep -r TODO .",
    f"cat\u2028{_UP}/usr/bin/grep -r TODO .",
]


@pytest.mark.parametrize("command", WORD_BLANK_ROWS)
def test_a_word_with_a_blank_zsh_keeps_is_denied(home: Path, command: str) -> None:
    for name in ("cut\r", "cat\r", "cat\x0b", "cat\xa0", "cat\u2028"):
        (home / "Vault" / name).mkdir()
    out = _run(home, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    "command",
    [
        "cat <<'EOF' | \u0662>/dev/stderr\ngrep -r TODO .\nEOF",  # only an ASCII digit names a file descriptor:
        "\u0662>/dev/stderr cat <<'EOF'\ngrep -r TODO .\nEOF",  # zsh runs `٢>/dev/stderr` as the command `٢`
        "cat k[\r-z]owledge-base/people.md",  # a glob bracket holding a blank zsh keeps
        "ln -s knowledge-base k\r; cat k\r/people.md",  # a link named with one
        "sh <<'EOF'\ncat k\r/people.md\nEOF",  # one in a body a program runs
    ],
)
def test_the_round_ten_shapes_are_denied(home: Path, command: str) -> None:
    assert _denied(_gate(home, command))


def test_a_blank_zsh_keeps_is_denied_by_name(home: Path) -> None:
    reason = _gate(home, "wc -l 'docs/a\rb.md'")
    assert _denied(reason) and "carriage return (U+000D)" in str(reason)
    assert "line separator (U+2028)" in str(_gate(home, "wc -l docs/a\u2028b.md"))
    assert "(U+001C)" in str(_gate(home, "wc -l docs/a\x1cb.md"))


def test_a_blank_zsh_keeps_in_a_data_body_is_data(home: Path) -> None:
    assert _gate(home, "cat <<'EOF' > docs/f.md\nline one\r\nline\u00a0two\r\nEOF") is None
    assert _gate(home, "wc -l docs/f.md") is None


def test_the_blanks_zsh_keeps_are_every_other_python_blank() -> None:
    python_blanks = {chr(c) for c in range(0x110000) if chr(c).isspace()} - set(" \t\n")
    assert {c for c in python_blanks if gate._WORD_BLANKS.fullmatch(c)} == python_blanks
    assert not gate._WORD_BLANKS.search(" \t\n")


# zsh's own lexer (`${(z)…}`, then `(Q)`), with each redirection operator and its target dropped: the words the
# gate reads must be zsh's. Where the two differ (an operator inside a word, which zsh splits at), the gate's
# command word holds the operator, so the quiet grammar never takes the line for one of its programs.
_ZSH_LEX = 'p=$1\nfor t in "${(@z)p}"; do printf \'%s\\0%s\\0\' "$t" "${(Q)t}"; done'
_ZSH_OPERATOR = re.compile(r"(?:\d+|\{[A-Za-z_]\w*\})?(?:<<<|<<-?|<>|<&-?|&>>?[|!]?|>>?&[|!-]?|>>?[|!]?|<)")
ZSH_AGREES = [
    "'<'/x/sh",
    '"2>"/x a',
    "'&>'/x",
    "'3<'/x",
    "'>&'/x",
    "'<&'/x",
    "'>>'/x",
    "\\</x/sh",
    "cat\t'<'/x",
    ">! cut sh",
    ">| cut sh",
    ">>! cut sh",
    ">>| cut sh",
    ">& cut sh",
    ">>& cut sh",
    "<> cut sh",
    "<<< cut sh",
    "&>| cut sh",
    "&>> f cut",
    "&> f cut",
    "2>/dev/null cat",
    "> f cat",
    ">sh cat",
    "cat 2> f x",
    ">&2 cat",
    "<&- cat",
    ">&- cat",
    "cat >&2",
    "cat <&-",
    "cat >| f",
    "cat >! f",
    "3<'x' sh",
    "<<<'x' cut",
    '<<<"x" cat',
    "cat <<'EOF'",
    "cat << 'EOF'",
    "cat <<-EOF",
    "a'b c'd e",
]
ZSH_DIFFERS = ["10>/dev/null cut", "\\2>/dev/null cut", "'cat'<f", "cat<f", "cut<f", "x2>f cut", "{fd}>/dev/null cut"]


def _zsh_words(piece: str) -> list[str]:
    res = subprocess.run(
        ["zsh", "-f", "-c", _ZSH_LEX, "zsh", piece],
        capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}, check=True,
    )  # fmt: skip
    parts = res.stdout.split("\0")[:-1]
    words: list[str] = []
    skip = False
    for token, unquoted in zip(parts[0::2], parts[1::2], strict=True):
        if skip:
            skip = False
        elif _ZSH_OPERATOR.fullmatch(token):
            skip = not token.endswith("-") or token.endswith("<<-")  # `<&-` closes: no target
        else:
            words.append(unquoted)
    return words


@pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")
@pytest.mark.parametrize("piece", ZSH_AGREES)
def test_shell_words_are_zshs(piece: str) -> None:
    assert raw_read._shell_words(piece) == _zsh_words(piece)


@pytest.mark.skipif(shutil.which("zsh") is None, reason="needs zsh")
@pytest.mark.parametrize("piece", ZSH_DIFFERS)
def test_where_the_words_are_not_zshs_the_line_is_not_quiet(piece: str) -> None:
    assert raw_read._shell_words(piece) != _zsh_words(piece)
    assert not raw_read._runs_nothing(piece, message_takers=False)


def test_a_git_hook_written_then_run_is_judged(home: Path) -> None:
    import subprocess as sp

    sp.run(["git", "init", "-q"], cwd=home / "Vault", check=True, capture_output=True)
    command = (
        "cat > .git/hooks/pre-commit <<'EOF'\ngrep -r TODO . >&2\nEOF\n"
        "chmod +x .git/hooks/pre-commit; git commit -q --allow-empty -m x"
    )
    assert _denied(_gate(home, command))


@pytest.fixture
def chase(home: Path) -> Path:
    """`docs/lnk` a symlink into the KB: physically, `..` from it is in the KB."""
    (home / "Vault" / "docs" / "lnk").symlink_to("../knowledge-base/projects")
    return home


@pytest.mark.parametrize(
    "command",
    [
        "setopt chase''links; cd docs/lnk; cd ..; grep -r TODO .",
        "setopt chase\\_links; cd docs/lnk; cd ..; grep -r TODO .",
        "o=chase; setopt ${o}links; cd docs/lnk; cd ..; grep -r TODO .",
        "unsetopt no''chase''links; cd docs/lnk; cd ..; grep -r TODO .",
        "setopt chase''dots; cd docs/lnk/..; grep -r TODO .",
    ],
)
def test_a_cd_past_a_link_is_judged_from_its_physical_folder_too(chase: Path, command: str) -> None:
    out = _run(chase, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(chase, command))


def test_a_physical_cd_beside_the_logical_one() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        (base / "a" / "b").mkdir(parents=True)
        (base / "lnk").symlink_to("a/b")
        here = str(base / "lnk")
        assert raw_read._moved_to(here, "..", {}, {}, str(base), "cd ..") == [str(base), str(base / "a")]
        assert raw_read._moved_to(str(base), "a", {}, {}, str(base), "cd a") == [str(base / "a")]


def test_cd_to_the_repository_top_is_placed_only_at_the_vault(home: Path) -> None:
    import subprocess as sp

    vault = home / "Vault"
    v = str(vault.resolve())
    top = raw_read._TOPLEVEL
    assert raw_read._moved_to(f"{v}/docs", top, {}, {}, v, "x") == [f"{v}/docs"]  # no repository: stays
    sp.run(["git", "init", "-q"], cwd=vault, check=True, capture_output=True)
    assert raw_read._moved_to(f"{v}/docs", top, {}, {}, v, "x") == [v]
    (vault / "docs" / ".git").mkdir()  # a repository git would stop at, or reject
    assert raw_read._moved_to(f"{v}/docs", top, {}, {}, v, "x") == [None]
    (vault / "docs" / ".git").rmdir()
    assert raw_read._moved_to(f"{v}/docs", top, {}, {}, v, "export GIT_DIR=x") == [None]
    assert raw_read._moved_to(f"{v}/docs", top, {}, {}, v, "pwd() { :; }") == [None]
    assert raw_read._moved_to(None, top, {}, {}, v, "x") == [None]
    (vault / ".git" / "config").write_text("[core]\n\tworktree = /elsewhere\n")
    assert raw_read._moved_to(f"{v}/docs", top, {}, {}, v, "x") == [None]
    (vault / ".git" / "config").unlink()  # a config git can't read: not a plain repository
    assert raw_read._moved_to(f"{v}/docs", top, {}, {}, v, "x") == [None]
    (vault / ".git" / "HEAD").unlink()  # no HEAD: not a repository git would use
    assert raw_read._moved_to(f"{v}/docs", top, {}, {}, v, "x") == [None]


@pytest.mark.parametrize(
    "command",
    [
        "pushd scripts >/dev/null; grep -rn x .; popd >/dev/null; grep -rn x docs",
        "pushd docs >/dev/null; popd >/dev/null; find scripts -name '*.py'",
        "for f in $(git ls-files '*.py'); do grep -n x -- $f; done",
        "for f in `ls scripts`; do grep -n x -- scripts/$f; done",
    ],
)
def test_a_pushd_popd_pair_and_a_loop_over_output_are_allowed(home: Path, command: str) -> None:
    assert _gate(home, command) is None


@pytest.mark.parametrize(
    "command",
    [
        "pushd docs; pushd scripts; popd; popd; grep -r TODO .",
        "pushd action-items >/dev/null; pushd /tmp >/dev/null; popd >/dev/null; grep -r TODO .",
    ],
)
def test_a_popd_lands_where_its_pushd_left(home: Path, command: str) -> None:
    out = _run(home, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(home, command))


# Run from scripts/; the shell ends in action-items/, where `grep -r TODO .` reads context/. A popd lands in any
# folder a statement before it may have run in: the walk can't pop the shell's stack in step with it.
POPD_MUST_DENY = [
    "pushd ../docs; pushd ../action-items; pushd ../docs; ( popd ); popd; grep -r TODO .",
    "pushd ../docs; pushd ../action-items; pushd ../docs; popd | cat; popd; grep -r TODO .",
    "pushd ../docs; pushd ../action-items; pushd ../docs; false && popd; popd; grep -r TODO .",
    "pushd ../docs; pushd ../action-items; pushd ../docs; if false; then popd; fi; popd; grep -r TODO .",
    "pushd ../action-items; pushd ../docs; pushd ../docs; for i in 1 2; do popd; done; grep -r TODO .",
    "pushd ../action-items; pushd ../docs; pushd ../docs; popd -q; popd; grep -r TODO .",
    "pushd ../action-items; pushd ../docs; pushd ../docs; popd +1; popd; grep -r TODO .",
    "pushd ../action-items; pushd ../docs; pushd ../docs; eval popd; popd; grep -r TODO .",
    "pushd ../action-items; pushd ../docs; pushd ../docs; p=popd; $p; popd; grep -r TODO .",
    "setopt autopushd; cd ../action-items; cd ../docs; popd; grep -r TODO .",
    "set -o auto_pushd; cd ../action-items; cd ../docs; popd; grep -r TODO .",
    "c=cd; $c ../action-items; grep -r TODO .",
    "$(echo cd) ../action-items; grep -r TODO .",
    "pushd ../docs >/dev/null; dirs ../action-items ../docs; popd; grep -r TODO .",
    "dirstack=(../action-items); popd; grep -r TODO .",
    "pushd ../docs >/dev/null; dirstack+=(../action-items); popd; popd; grep -r TODO .",
    "pushd ../docs >/dev/null; dirstack[1]=../action-items; popd; grep -r TODO .",
    "pushd ../docs >/dev/null; set -A dirstack ../action-items; popd; grep -r TODO .",
    "functions[c]='cd ../action-items'; c; grep -r TODO .",
]


@pytest.mark.parametrize("command", POPD_MUST_DENY)
def test_a_popd_the_walk_cant_follow_lands_anywhere_it_has_been(home: Path, command: str) -> None:
    out = _run(home, command, "scripts")
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(home, command, "scripts"))


@pytest.mark.parametrize(
    "command",
    [
        "pushd ../docs >/dev/null; grep -rn TODO .; popd >/dev/null; grep -rn TODO .",
        "pushd ../docs && pushd . && popd && popd; grep -rn TODO .",
        "setopt autopushd; cd ../docs; popd; grep -rn TODO .",
    ],
)
def test_a_popd_among_folders_outside_the_kb_is_allowed(home: Path, command: str) -> None:
    assert _gate(home, command, "scripts") is None


def test_live_run_pops_the_folder_its_pushd_left(home: Path) -> None:
    # Back in action-items/ after the inner pushd/popd pair: context/x.md there is a KB note.
    command = "pushd action-items >/dev/null; pushd /tmp >/dev/null; popd >/dev/null; cat context/x.md"
    out = _run(home, command)
    assert out is None or _reads_kb(out), out
    assert _denied(_gate(home, command))


@pytest.mark.parametrize(
    ("args", "target"),
    [
        (["--", "docs"], "docs"),
        (["-P", "docs"], raw_read._UNPLACED),
        (["+1"], raw_read._UNPLACED),
        (["a", "b"], raw_read._UNPLACED),
        ([], "~"),
        (["~+"], raw_read._UNPLACED),
    ],
)
def test_cd_target(args: list[str], target: str) -> None:
    assert raw_read._cd_target(args, "cd x") == target
    assert raw_read._cd_target([], "pushd", "pushd") == raw_read._UNPLACED


@pytest.mark.parametrize(
    ("words", "cwd"),
    [
        (["cd", "--", "docs"], "docs/"),
        (["cd", "-P", "docs"], "docs/"),
        (["pushd"], live_run.UNPLACED_CWD),
        (["cd", "+1"], live_run.UNPLACED_CWD),
        (["cd", "a", "b"], live_run.UNPLACED_CWD),
        (["cd", "~2"], live_run.UNPLACED_CWD),
        (["cd", "-"], "prev/"),
        (["cd", "lnk/.."], ""),
    ],
)
def test_live_run_cd_into(words: list[str], cwd: str) -> None:
    assert live_run._cd_into("", "prev/", words) == cwd
