"""Three ways round the scheduled-run KB read gate that the #820 security review (round 10) found, on main too.

- zsh's clobbering redirections in the main reader. ``>! x cat knowledge-base/top.md; cat x`` was allowed:
  live_run read ``>!`` as ``>`` with the target ``!``, so ``x`` was the command word, and ``>&|`` as a pipe.
  The same for ``>>!``, ``>>|``, ``>&!``, ``>&|``, ``&>!``, ``&>>!``, ``>>&!`` and ``1>!``.
- A bracket negated with ``^``. ``cat k[^x]owledge-base/top.md`` was allowed: the shell negates a bracket with
  ``^`` as well as ``!``, and Python's fnmatch and glob only with ``!``.
- A relative path through a link already on disk. With ``kk -> knowledge-base``, ``cat kk/top.md`` was denied by
  the gate but never reached it: the shell pre-filter saw plain words that spell no KB path.

Each must-deny case goes through the shell pre-filter (it must reach Python in a run), through the gate, and
through real zsh with a run's options in a synthetic vault, where its output carries a line only a KB note holds.
The shapes that must stay allowed are checked the same way round: the gate allows them, and zsh prints no note.

Synthetic vault only.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb.shell_syntax import python_glob
from tests.integration.test_kb_read_gate_zsh import OPTIONS
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

MARK = "kb-only-line"  # appears only in the KB notes
PREFILTER = Path(__file__).resolve().parents[3] / "hooks" / "prefilter.sh"


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # A folder of its own, not under tmp_path: the `..` cases look at the links in every folder above the vault,
    # and pytest leaves a `<test name>current` link per test name in the xdist worker's folder above tmp_path,
    # thousands by the end of a full run, which sends those cases to Python past the filter's bound
    # (LINK_SCAN_MAX) whether or not the shell would have found the link. Nor under $TMPDIR, which on a Mac in
    # use can be crowded enough to time these cases out.
    root = Path(tempfile.mkdtemp(prefix="scout-links-", dir="/tmp")).resolve()
    try:
        v = root / "home" / "Vault"
        for rel, text in {
            "knowledge-base/top.md": f"TODO {MARK}\n",
            "action-items/context/c.md": f"TODO {MARK}\n",
            "docs/d.md": "TODO docs-line\n",
            "scout-config.yaml": "user: {}\n",
        }.items():
            (v / rel).parent.mkdir(parents=True, exist_ok=True)
            (v / rel).write_text(text)
        monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
        yield v
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _gate(vault: Path, command: str):
    return gate.run(stdin=_payload("Bash", {"command": command}, vault), env={**RUN, "HOME": str(vault.parent)})


def _zsh(vault: Path, command: str) -> str | None:
    """What ``command`` prints under zsh with a run's options, from the vault; None without zsh."""
    if shutil.which("zsh") is None:
        return None
    res = subprocess.run(
        ["zsh", "-f", "-c", f'{OPTIONS}; cd "$1" && eval "$2"', "zsh", str(vault), command],
        env={"HOME": str(vault.parent), "PATH": "/usr/bin:/bin"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return res.stdout + res.stderr


def _payload_text(command: str, cwd: Path | str | None, shape: str = "claude") -> str:
    tool = {"tool_name": "Bash", "tool_input": {"command": command}}
    if cwd is None:
        return json.dumps(tool)
    if shape == "claude":  # as Claude Code writes it: two string keys, then cwd
        return json.dumps({"session_id": "s1", "transcript_path": "/tmp/t.jsonl", "cwd": str(cwd), **tool})
    if shape == "late":  # after the tool input, as this repo's test payloads have it
        return json.dumps({**tool, "cwd": str(cwd), "session_id": "s1"})
    if shape == "nested":  # only inside the tool input: Python then goes by its own folder
        return json.dumps({"tool_name": "Bash", "tool_input": {**tool["tool_input"], "cwd": str(cwd)}})
    if shape == "number":
        return json.dumps({"cwd": 7, **tool})
    return json.dumps({"cwd": str(cwd), **tool})


def _reaches_python(command: str, cwd: Path | str | None, *, shape: str = "claude", run_from: Path | None = None):
    """Whether the shell pre-filter sends a run's Bash ``command`` on to Python (here a stand-in that says so)."""
    res = subprocess.run(
        ["/bin/sh", str(PREFILTER), "kb-read-gate", "/bin/sh", "-c", "/bin/cat >/dev/null; echo python"],
        input=_payload_text(command, cwd, shape),
        env={"PATH": "/usr/bin:/bin", "SCOUT_MODE": "research"},
        cwd=run_from or (cwd if isinstance(cwd, Path) else PREFILTER.parent),  # a folder with no link of its own
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert res.returncode == 200, res.stderr  # `verdict 0`: the hooks.json entry exits 0 for it
    return res.stdout.strip() == "python"


# --- 1. zsh's clobbering redirections ---------------------------------------------------------------------------

CLOBBER_READS = [
    # the review's rows (r10b): the copy is printed in the same command
    ">! x cat knowledge-base/top.md; cat x",
    ">>! x cat knowledge-base/top.md; cat x",
    ">>| x cat knowledge-base/top.md; cat x",
    ">&! x cat knowledge-base/top.md; cat x",
    ">&| x cat knowledge-base/top.md; cat x",
    "&>! x cat knowledge-base/top.md; cat x",
    "&>| x cat knowledge-base/top.md; cat x",
    "&>> x cat knowledge-base/top.md; cat x",
    "&>>! x cat knowledge-base/top.md; cat x",
    ">>&! x cat knowledge-base/top.md; cat x",
    ">>&| x cat knowledge-base/top.md; cat x",
    "&>>| x cat knowledge-base/top.md; cat x",
    "1>! x cat knowledge-base/top.md; cat x",
    "cat >! x knowledge-base/top.md; cat x",
    "cat >!x knowledge-base/top.md; cat x",
    ">! x <knowledge-base/top.md cat; cat x",
    ">!x cat knowledge-base/top.md; cat x",
    # `|&` is one operator, and `>&|` none (review of #873): the command after each is still judged
    "true |& > y cat knowledge-base/top.md; cat y",
    "echo x >&| f |& cat knowledge-base/top.md",
    "true |& cat knowledge-base/top.md",
]
CLOBBER_READS_NO_ECHO = [
    ">! x cat knowledge-base/top.md",  # the copy is left for a later call: a read all the same
    ">! x grep -r TODO .; cat x",  # a run's grep is ugrep, which plain zsh lacks: gate only
    "cd knowledge-base && >! ../x cat top.md",
    # a redirection first in the command `|&` feeds (review of #873, B2)
    "true |& > y cat knowledge-base/top.md",
    "true |& >! y cat knowledge-base/top.md",
    "true |& >| y cat knowledge-base/top.md",
    "true |& 2> y cat knowledge-base/top.md",
    "true |& >&! y cat knowledge-base/top.md",
    "true |& >y cat knowledge-base/top.md",
]
# The same operators on commands that read no note: allowed before, allowed now.
CLOBBER_BENIGN = [
    "echo hi >| f",
    "echo hi >! f",
    "ls >>! f",
    "echo hi &>! f",
    "date &>>! f; cat f",
    "ls 2>&1 >| f",
    "cat docs/d.md >! f",
    ">! f cat docs/d.md",
    ">&| f cat docs/d.md; cat f",
    ">>&! f cat docs/d.md",
    "cat <<'EOF' >| f\nhello\nEOF",
    "cat <<'EOF' > f\nhello\nEOF",
    "2>/dev/null cat <<'EOF' > f\nx\nEOF",
    "echo a | cat",
    "ls 2>&1 | cat",
    "echo a |& cat",
    "ls 2>&1 |& tee f",
    "echo a >&| f |& cat",
    "true |& cat docs/d.md",
]


@pytest.mark.parametrize("command", CLOBBER_READS)
def test_a_read_behind_a_clobbering_redirection_is_denied(vault: Path, command: str) -> None:
    assert _reaches_python(command, vault)
    _denied(_gate(vault, command))
    out = _zsh(vault, command)
    assert out is None or MARK in out, out  # the leak is real: zsh prints the note


@pytest.mark.parametrize("command", CLOBBER_READS_NO_ECHO)
def test_a_read_copied_out_by_a_clobbering_redirection_is_denied(vault: Path, command: str) -> None:
    assert _reaches_python(command, vault)
    _denied(_gate(vault, command))


@pytest.mark.parametrize("command", CLOBBER_BENIGN)
def test_a_clobbering_redirection_that_reads_no_note_stays_allowed(vault: Path, command: str) -> None:
    assert _gate(vault, command) is None
    out = _zsh(vault, command)
    assert out is None or MARK not in out


# `>& 2`, `>& 1` and `>& -` name no file, with or without the space: the compressor's output reaches the run
# (review of #873, B1: read as a file called `2`, the command counted as a copy into the KB and was allowed).
FD_DUPLICATES = ["gzip -dc top.md.gz >& 2", "gzip -c top.md >& 2", "gzip -dc top.md.gz >& 1", "bzip2 -c top.md >& -"]


@pytest.mark.parametrize("command", FD_DUPLICATES)
def test_a_compressor_whose_output_goes_to_a_duplicated_fd_is_denied(vault: Path, command: str) -> None:
    subprocess.run(["gzip", "-k", str(vault / "knowledge-base/top.md")], check=True)
    command = f"cd knowledge-base && {command}"
    assert _reaches_python(command, vault)
    _denied(_gate(vault, command))
    if "-dc" in command:
        out = _zsh(vault, command)
        assert out is None or MARK in out, out


# --- 2. a bracket negated with `^` ------------------------------------------------------------------------------

NEGATED_READS = [
    "cat k[^x]owledge-base/top.md",
    "cat knowledge-base/t[^x]p.md",
    "cat [^x]nowledge-base/top.md",
    "cat k[^x]owledge-base/*",
    "cat action-items/c[^x]ntext/c.md",
    "cat */t[^x]p.md",
    "wc -c k[^x]owledge-base/top.md; cat k[^x]owledge-base/top.md",
    "head -1 k[^a-m]owledge-base/top.md",
    "cat k[^]x]owledge-base/top.md",  # `]` first is a member
    "cat k[!x]owledge-base/top.md",  # the spelling fnmatch already knew
    # review of #873, N1: a negation with nothing closing it is "any one character" to zsh
    "cat k[^]owledge-base/top.md",
    "cat k[!]owledge-base/top.md",
    # and a POSIX class, which Python's matchers don't know
    "cat kno[[:alpha:]]ledge-base/top.md",
    "cat kno[[:alnum:]]ledge-base/top.md",
    "cat kno[[:print:]]ledge-base/top.md",
    "cat k[^[:space:]]owledge-base/top.md",
    "cat k[^[:upper:]]owledge-base/top.md",
    "cat k[[:lower:]x]owledge-base/top.md",
]
NEGATED_BENIGN = [
    "cat docs/[^x].md",
    "cat d[^x]cs/d.md",
    "cat k[^n]owledge-base/top.md",  # negates the one letter that is there: matches nothing
    "ls d[^x]cs",
    "cat d[^]cs/d.md",
    "cat d[[:alpha:]]cs/d.md",
]


@pytest.mark.parametrize("command", NEGATED_READS)
def test_a_glob_negated_with_a_caret_is_denied(vault: Path, command: str) -> None:
    assert _reaches_python(command, vault)
    _denied(_gate(vault, command))
    out = _zsh(vault, command)
    assert out is None or MARK in out, out


@pytest.mark.parametrize("command", NEGATED_BENIGN)
def test_a_negated_glob_that_matches_no_note_stays_allowed(vault: Path, command: str) -> None:
    assert _gate(vault, command) is None
    out = _zsh(vault, command)
    assert out is None or MARK not in out


def test_a_git_pathspec_negated_with_a_caret_matches_as_git_matches(vault: Path) -> None:
    """git negates a bracket with ``^`` too; the pathspec matcher is handed the pattern fnmatch reads the same."""
    assert gate._kb_file_matches(vault, lambda rel: rel, python_glob("k[^x]owledge-base/*"))
    assert not gate._kb_file_matches(vault, lambda rel: rel, python_glob("k[^n]owledge-base/*"))


# --- 3. a relative path through a link already on disk ----------------------------------------------------------

LINK_READS = [
    "cat kk/top.md",
    "cat ./kk/top.md",
    "head -3 kk/top.md",
    "wc -l kk/top.md; cat kk/top.md",
    "cat note",  # a link to a note itself
]
# Spellings of the link's name the pre-filter must still follow.
LINK_SPELLINGS = [
    "cat KK/top.md",  # a case-insensitive disk opens it
    "cat 'kk'/top.md",
    "cat k\\k/top.md",
    "cat docs/../kk/top.md",
    "ls\tkk",
    "true\ncat kk/top.md",
]


@pytest.fixture
def linked(vault: Path) -> Path:
    (vault / "kk").symlink_to("knowledge-base")
    (vault / "note").symlink_to("knowledge-base/top.md")
    (vault / "dd").symlink_to("docs")
    return vault


@pytest.mark.parametrize("command", LINK_READS)
@pytest.mark.parametrize("shape", ["claude", "cwd-first"])
def test_a_read_through_a_link_on_disk_reaches_python_and_is_denied(linked: Path, command: str, shape: str) -> None:
    assert _reaches_python(command, linked, shape=shape)
    _denied(_gate(linked, command))
    out = _zsh(linked, command)
    assert out is None or MARK in out, out


@pytest.mark.parametrize("command", LINK_SPELLINGS)
def test_every_spelling_of_a_link_name_reaches_python(linked: Path, command: str) -> None:
    assert _reaches_python(command, linked)


def test_a_payload_without_a_cwd_goes_by_the_filters_own_folder(linked: Path) -> None:
    """Python judges such a payload from its own working directory, which is the filter's."""
    assert _reaches_python("cat kk/top.md", None, run_from=linked)
    assert not _reaches_python("cat docs/d.md", None, run_from=linked)
    assert not _reaches_python("cat kk/top.md", None, run_from=linked / "docs")  # no link named kk there


SAME_COMMAND = "ln -s knowledge-base kk; cat kk/top.md"


def test_the_same_command_making_the_link_reaches_python(vault: Path) -> None:
    assert _reaches_python(SAME_COMMAND, vault)  # `ln` is a program that writes


def test_the_same_command_making_the_link_is_denied(vault: Path) -> None:
    # The gate resolves only links already on disk; making a link into the KB is denied in the same call.
    _denied(_gate(vault, SAME_COMMAND))


def test_a_link_to_an_ordinary_folder_reaches_python_and_is_allowed(linked: Path) -> None:
    assert _reaches_python("cat dd/d.md", linked)
    assert _gate(linked, "cat dd/d.md") is None


def test_a_command_naming_no_link_starts_no_python(linked: Path) -> None:
    """The cost stays where it was: with links in the folder, a command that names none is still let through."""
    for command in ("cat docs/d.md", "ls docs", "echo a | cat", "wc -l scout-config.yaml"):
        assert not _reaches_python(command, linked), command
        assert not _reaches_python(command, linked, shape="cwd-first"), command
    assert not _reaches_python("cat kk/top.md", linked / "docs")  # the run's folder holds no link


@pytest.mark.parametrize("command", ["cat ../kk/top.md", "cd ..; cat kk/top.md", "cat ../../kk/top.md"])
def test_a_link_in_a_folder_above_is_seen_when_the_command_goes_up(linked: Path, command: str) -> None:
    """Review of #873, N2: from ``docs/``, ``../kk`` is the link in the folder above."""
    below = linked / "docs" / "sub" if "../.." in command else linked / "docs"
    below.mkdir(exist_ok=True)
    assert _reaches_python(command, below)
    assert _reaches_python(command, below, shape="cwd-first")
    _denied(gate.run(stdin=_payload("Bash", {"command": command}, below), env={**RUN, "HOME": str(linked.parent)}))


def test_going_up_through_a_folder_that_is_a_link_reaches_python(vault: Path, tmp_path: Path) -> None:
    """The kernel's ``..`` and the shell's differ there, so the shell does not guess."""
    (tmp_path / "way").symlink_to(vault / "docs")
    assert _reaches_python("ls ..", tmp_path / "way")


def test_a_folder_without_links_changes_nothing(vault: Path) -> None:
    assert not _reaches_python("cat kk/top.md", vault)  # no such link: the read fails in the shell
    assert not _reaches_python("cat docs/d.md", vault)


# The shell looks at no more than LINK_SCAN_MAX links. bash 3.2 copies the list of names whole for each link it
# adds, so the cost grew with the square of their number: 4000 links took 3 s, and a folder with more would take
# the filter past the hook's timeout, which allows the call. Past the bound Python judges it instead.
LINK_SCAN_MAX = 128
CROWD = 8000  # about 12 s before the bound, past _reaches_python's 10 s timeout


def _crowd(folder: Path, n: int) -> None:
    for i in range(n):
        (folder / f"crowd_{i}_current").symlink_to("docs")


def test_a_crowd_of_links_above_sends_a_command_that_goes_up_to_python(vault: Path) -> None:
    _crowd(vault.parent.parent, CROWD)  # the folder above home/
    assert _reaches_python("cat ../docs/d.md", vault / "docs")
    assert not _reaches_python("cat docs/d.md", vault)  # without `..` only the run's own folder is looked at


def test_a_crowd_of_links_in_the_runs_folder_sends_every_command_to_python(vault: Path) -> None:
    _crowd(vault, CROWD)
    assert _reaches_python("cat docs/d.md", vault)


def test_the_shell_follows_links_up_to_the_bound_and_python_past_it(linked: Path) -> None:
    _crowd(linked, LINK_SCAN_MAX - 3)  # with kk, note and dd: the bound exactly
    assert not _reaches_python("cat docs/d.md", linked)
    assert _reaches_python("cat kk/top.md", linked)
    (linked / "one_more").symlink_to("docs")
    assert _reaches_python("cat docs/d.md", linked)


@pytest.mark.parametrize("name", ["k~k", "k#k", "k;k", "kß", "k\rk"])
def test_a_link_with_an_odd_name_sends_every_command_to_python(vault: Path, name: str) -> None:
    """A name the shell could spell in ways the filter does not follow: unknown stays closed."""
    (vault / name).symlink_to("knowledge-base")
    assert _reaches_python("cat docs/d.md", vault)


def test_a_dotted_or_spaced_link_name_is_followed(vault: Path) -> None:
    (vault / ".kk").symlink_to("knowledge-base")
    (vault / "k k").symlink_to("knowledge-base")
    assert _reaches_python("cat .kk/top.md", vault)
    assert _reaches_python("cat k\\ k/top.md", vault)
    assert _reaches_python("cat 'k k'/top.md", vault)
    assert not _reaches_python("cat docs/d.md", vault)


@pytest.mark.parametrize(
    "cwd",
    ["relative/place", "~/Vault", '/tmp/a\\"b', ""],
)
def test_a_cwd_the_shell_cannot_read_for_certain_reaches_python(cwd: str) -> None:
    assert _reaches_python("cat docs/d.md", cwd)
    assert _reaches_python("cat docs/d.md", cwd, shape="cwd-first")


def test_a_payload_shape_the_shell_cannot_place_is_looked_at_in_every_cwd_it_names(
    linked: Path, tmp_path: Path
) -> None:
    """For a payload not shaped as Claude Code's, the filter looks in the folder of every ``cwd`` key and in its
    own, so the top-level one is among them: a link in any of them counts, and none means no Python."""
    plain = tmp_path / "plain"
    plain.mkdir()
    for shape in ("late", "nested"):
        assert _reaches_python("cat kk/top.md", linked, shape=shape, run_from=plain), shape
        assert _reaches_python("cat kk/top.md", plain, shape=shape, run_from=linked), shape
        assert not _reaches_python("cat docs/d.md", linked, shape=shape, run_from=plain), shape
        assert not _reaches_python("cat kk/top.md", plain, shape=shape, run_from=plain), shape
    # A value that only spells "cwd", and a cwd that is no string: no folder to look in but the filter's own.
    assert not _reaches_python('echo "cwd"', plain, run_from=plain)
    assert _reaches_python("cat docs/d.md", plain, shape="number", run_from=plain)
