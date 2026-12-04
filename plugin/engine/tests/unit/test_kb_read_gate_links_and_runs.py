"""Two classes the KB read gate judges in a run (#824, from #820's and #817's reviews):

- Planting a link into the KB (scout.kb.planted_links): a link, or a copy or an extracted archive holding one, whose
  target is in or above a KB folder. A later read through it never reaches the gate (the shell pre-filter can't see
  links), so the planting is what's denied, in the same call.
- A process an interpreter starts from an argument list (`subprocess.run([...])`, `os.execvp`, `os.spawn*`,
  `posix_spawn`, `pty.spawn`, `"…".split()`, ruby's `system([cmd, argv0], …)`, perl's `exec {PROG} LIST`, node's
  `spawnSync`): judged as the command it runs, as the shell's form would be. One built at run time is denied when
  the command names git, a KB path or a protected file, and recorded otherwise.
"""

from __future__ import annotations

import io
import json
import os
import tarfile
import zipfile
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import planted_links
from scout.kb.program_reads import program_reads
from tests.unit.test_hook_prefilter_differential import World, _judged
from tests.unit.test_hook_prefilter_differential import world as world  # noqa: PLC0414 - the shell stage's fixture
from tests.unit.test_hooks_kb_read_gate import RUN, _denied


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A vault with a KB, a folder holding a link into it, a clean folder, and archives with and without one."""
    h = (tmp_path / "home").resolve()
    v = h / "Vault"
    for rel in ("knowledge-base/top.md", "action-items/context/c.md", "docs/a.md", "docs/tree/plain.md",
                "docs/clean/x.md", "docs/clean/y.md"):  # fmt: skip
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "docs/tree/kb").symlink_to("../../knowledge-base")
    (v / "scout-config.yaml").write_text("user: {}\n")
    with tarfile.open(v / "docs/bad.tar", "w") as t:
        info = tarfile.TarInfo("out/kb")
        info.type, info.linkname = tarfile.SYMTYPE, "../../knowledge-base"
        t.addfile(info)
    with zipfile.ZipFile(v / "docs/bad.zip", "w") as z:
        member = zipfile.ZipInfo("kb")
        member.external_attr = 0o120777 << 16
        z.writestr(member, "../knowledge-base")
    with zipfile.ZipFile(v / "docs/good.zip", "w") as z:
        z.writestr("a.md", "x\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h


def _run(home: Path, command: str):
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(home / "Vault"), "session_id": "s1"}
    return gate.run(stdin=io.StringIO(json.dumps(body)), env={**RUN, "HOME": str(home)})


def _categories(home: Path) -> list[list[str]]:
    rows: list[dict] = []
    for path in sorted((home / "Vault" / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows += [json.loads(line) for line in path.read_text().splitlines()]
    return [r["payload"]["categories"] for r in rows if r["kind"] == "kb_read_gate.unresolved_read"]


# ----- planting a link into the KB --------------------------------------------------------------------------

PLANTS = [
    # a link whose target is in or above a KB folder, wherever it lands
    "ln -s ../knowledge-base docs/kblink",
    "ln -s ../knowledge-base/top.md docs/t.md",
    "cd docs && ln -s .. up",
    "ln -s .. docs/up",
    "ln -s ../../Vault docs/v",
    "cd docs && ln -s ../kn* x",
    "ln -s ../action-items docs/ai",  # it holds context/
    "ln knowledge-base/top.md docs/h.md",
    "ln knowledge-base/top.md knowledge-base/h.md",  # a hard link is the note itself, under another name
    "ln -s top.md knowledge-base/t2.md",
    "gln -s ../knowledge-base docs/g",
    "link knowledge-base/top.md docs/l.md",
    "cp -l knowledge-base/top.md docs/h.md",
    "cp -s knowledge-base/top.md docs/s.md",
    "cp -al knowledge-base docs/kb",
    # a folder copied or linked whole that holds such a link, an archive with one inside
    "cp -R docs/tree docs/copy",
    "cp -RL docs/tree docs/copy",
    "rsync -a docs/tree/ docs/copy",
    "rsync -rL docs/tree/ docs/copy",
    "ditto docs/tree docs/copy",
    "ln -s tree docs/tlink",
    "unzip docs/bad.zip -d docs/z",
]


@pytest.mark.parametrize("command", PLANTS)
def test_planting_a_link_into_the_kb_is_denied(home: Path, command: str) -> None:
    assert _run(home, command) is not None, command


@pytest.mark.parametrize(
    "command",
    [
        "ln -s ../docs/a.md docs/b-link.md",
        "ln -s a.md docs/b.md",
        "ln docs/a.md docs/hard.md",
        "cp -R docs/clean docs/clean2",
        "cp -R docs/clean docs/clean2 && cat docs/clean2/x.md",
        "mv knowledge-base/top.md knowledge-base/t.md",
        "cp docs/a.md knowledge-base/new.md",
    ],
)
def test_links_and_copies_that_plant_nothing_are_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command


def test_the_planting_step_is_where_the_two_step_read_is_denied(home: Path) -> None:
    """`ln -s ../knowledge-base docs/kblink` then `cat docs/kblink/top.md`: the second call never reaches the gate."""
    assert _run(home, "ln -s ../knowledge-base docs/kblink") is not None
    assert not (home / "Vault/docs/kblink").exists()


def test_a_tree_too_big_to_look_through_is_denied(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What it holds lands where a later command's read never reaches the gate, so not knowing is a deny (#824's
    round 4: a later `cat docs/clean2/…` is a command of its own). One small enough to look through is judged."""
    assert _run(home, "cp -R docs/clean docs/clean2") is None
    monkeypatch.setattr(planted_links, "MAX_ENTRIES", 1)
    assert _denied(_run(home, "cp -R docs/clean docs/clean2"))
    assert _denied(_run(home, "cp -R docs/clean docs/clean2 && cat docs/a.md"))


@pytest.mark.parametrize(
    ("target", "expected"),
    [("knowledge-base", True), ("knowledge-base/top.md", True), ("action-items", True), (".", True), ("..", True),
     ("docs", False), ("action-items/context", True), ("docs/a.md", False)],
)  # fmt: skip
def test_reaches_kb(home: Path, target: str, expected: bool) -> None:
    vault = home / "Vault"
    assert planted_links.reaches_kb(vault / target, vault) is expected


def test_archives_it_cant_read_are_unknown(home: Path) -> None:
    """(A run's `tar -x` and `unzip` are denied by the text judge before this, as on main; this check backs it.)"""
    vault = home / "Vault"
    (vault / "docs/junk.tar").write_text("not an archive")
    assert planted_links.archive_reaches_kb(vault / "docs/junk.tar", vault / "docs", vault) is None
    assert planted_links.archive_reaches_kb(vault / "docs/bad.tar", vault / "docs", vault) is True
    assert planted_links.archive_reaches_kb(vault / "docs/good.zip", vault / "docs", vault) is False
    assert planted_links.tree_reaches_kb(vault / "docs/nothing", vault) is False


def test_planted_links_edges(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = home / "Vault"
    assert planted_links.tree_reaches_kb(vault / "docs/tree/kb", vault) is True  # the root itself a link
    assert planted_links.tree_reaches_kb(vault / "docs/a.md", vault) is False  # a file
    assert planted_links.tree_reaches_kb(vault / "docs", vault, cap=2) is None  # too many to look through
    with tarfile.open(vault / "docs/hard.tar", "w") as t:  # a hard link, from the archive's root
        info = tarfile.TarInfo("x")
        info.type, info.linkname = tarfile.LNKTYPE, "../knowledge-base/top.md"
        t.addfile(info)
    assert planted_links.archive_reaches_kb(vault / "docs/hard.tar", vault / "docs", vault) is True
    assert planted_links.archive_reaches_kb(vault / "docs/bad.tar", vault / "docs", vault, cap=0) is None
    assert planted_links.archive_reaches_kb(vault / "docs/bad.zip", vault / "docs", vault, cap=0) is None
    assert planted_links.archive_reaches_kb(vault / "docs/bad.zip", vault / "docs", vault) is True
    loop = vault / "docs/loop"
    loop.symlink_to(loop)
    assert planted_links.reaches_kb(loop / "x", vault) is True  # a path it can't follow may be anything

    def unlistable(top: object, **_kw: object):
        raise PermissionError("no")

    monkeypatch.setattr(planted_links.os, "walk", unlistable)
    assert planted_links.tree_reaches_kb(vault / "docs/clean", vault) is None


@pytest.mark.parametrize("command", ["ditto docs/tree x", "unzip a.zip", "link a b", "gln -s a b", "gcp -R a b"])
def test_the_shell_pre_filter_sends_them_to_python(world: World, command: str) -> None:
    assert _judged(world, command)


# ----- edits from the replay: listing loops, operands, a program's own functions (#824, at 77bcc20b) --------


def _edits(home: Path) -> list[dict]:
    rows: list[dict] = []
    for path in sorted((home / "Vault" / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows += [json.loads(line) for line in path.read_text().splitlines()]
    return [r["payload"] for r in rows if r["kind"] == "kb_read_gate.kb_edit"]


EDITS = [
    # a loop over a listing of a KB folder that writes each file back: an edit, not a listing read
    "python3 - <<'EOF'\nimport glob\nfor p in glob.glob('knowledge-base/*.md'):\n    s = open(p).read()\n"
    "    open(p, 'w').write(s.replace('x', 'y'))\nEOF",
    "python3 - <<'EOF'\nimport os\nfor root, dirs, files in os.walk('knowledge-base'):\n    for f in files:\n"
    "        p = os.path.join(root, f)\n        open(p, 'w').write(open(p).read())\nEOF",
    "python3 - <<'EOF'\nimport os\nfor f in sorted(os.listdir('knowledge-base')):\n"
    "    p = os.path.join('knowledge-base', f)\n    open(p, 'w').write(open(p).read())\nEOF",
    "python3 - <<'EOF'\nfrom pathlib import Path\nfor p in Path('knowledge-base').rglob('*.md'):\n"
    "    p.write_text(p.read_text())\nEOF",
    # a note named by an operand, read and written back
    "python3 - knowledge-base/top.md <<'EOF'\nimport sys\np = sys.argv[1]\ns = open(p).read()\n"
    "open(p, 'w').write(s + 'x')\nEOF",
]


@pytest.mark.parametrize("command", EDITS)
def test_an_edit_the_replay_found_is_recorded(home: Path, command: str) -> None:
    assert _run(home, command) is None, command
    assert len(_edits(home)) == 1


@pytest.mark.parametrize(
    "command",
    [  # each may land what it read outside the KB
        "python3 - <<'EOF'\nimport os\nfor root, d, files in os.walk('knowledge-base'):\n    for f in files:\n"
        "        open(os.path.join(root, '..', 'docs', f), 'w').write(open(os.path.join(root, f)).read())\nEOF",
        "python3 - knowledge-base/top.md docs/out.md <<'EOF'\nimport sys\n"
        "open(sys.argv[2], 'w').write(open(sys.argv[1]).read())\nEOF",
        "python3 - <<'EOF'\nimport glob\nfor p in glob.glob('knowledge-base/*.md'):\n    print(open(p).read())\nEOF",
    ],
)
def test_a_listing_or_operand_read_that_isnt_an_edit_is_denied(home: Path, command: str) -> None:
    assert "knowledge-base/" in _denied(_run(home, command)), command


def test_text_through_the_programs_own_function_is_text(home: Path) -> None:
    program = (
        "def rep(s, a, b):\n    assert s.count(a) == 1, a[:50]\n    return s.replace(a, b)\n"
        "s = open('docs/a.md').read()\ns = rep(s, 'x', '[[knowledge-base/top.md]]')\nopen('docs/a.md', 'w').write(s)"
    )
    assert _run(home, f"python3 - <<'EOF'\n{program}\nEOF") is None
    opens = "def r(p):\n    return open(p).read()\nprint(r('knowledge-base/top.md'))"
    assert "knowledge-base/" in _denied(_run(home, f"python3 - <<'EOF'\n{opens}\nEOF"))


# ----- processes an interpreter starts from an argument list ------------------------------------------------

STARTS_DENIED = [  # each as denied as the command it runs is in the shell
    """python3 -c 'import subprocess; subprocess.run(["git","commit","--no-verify","-m","x"])'""",
    """python3 -c 'import subprocess; subprocess.run("git commit --no-verify -m x".split())'""",
    """python3 -c 'import subprocess, shlex; subprocess.run(shlex.split("git commit --no-verify"))'""",
    """python3 -c 'import os; os.execvp("git", ["git","commit","--no-verify"])'""",
    """python3 -c 'import os; os.execl("/usr/bin/git", "git", "commit", "--no-verify")'""",
    """python3 -c 'import os; os.spawnlp(os.P_WAIT, "cat", "cat", "knowledge-base/top.md")'""",
    """python3 -c 'import os; os.spawnv(os.P_WAIT, "/bin/cat", ["cat", "knowledge-base/top.md"])'""",
    """python3 -c 'import os; os.posix_spawnp("git", ["git","commit","--no-verify"], {})'""",
    """python3 -c 'import pty; pty.spawn(["git","commit","--no-verify"])'""",
    """python3 -c 'import subprocess; subprocess.call(["cp","docs/a.md",".git/hooks/pre-commit"])'""",
    "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['git', 'commit', '--no-verify'])\nEOF",
    """ruby -e 'system(["git", "git"], "commit", "--no-verify")'""",
    """ruby -e 'require "open3"; Open3.capture2("git", "commit", "--no-verify")'""",
    """node -e 'require("child_process").spawnSync("git", ["commit","--no-verify"])'""",
    """perl -e 'exec {"git"} "git", "commit", "--no-verify"'""",
    # built at run time, and the command names git: denied
    """python3 -c 'import subprocess, sys; subprocess.run([sys.argv[1], "commit"])' git""",
    """perl -e 'exec {"git"} "git", $ARGV[0]' commit""",
]


@pytest.mark.parametrize("command", STARTS_DENIED)
def test_a_process_started_from_a_list_is_judged_as_its_command(home: Path, command: str) -> None:
    assert _run(home, command) is not None, command


@pytest.mark.parametrize(
    "command",
    [  # the same verdict as the shell's form: allowed
        """python3 -c 'import subprocess; subprocess.run(["git","status"])'""",
        """python3 -c 'import subprocess; subprocess.run("git status".split())'""",
        """python3 -c 'import os; os.execvp("ls", ["ls", "docs"])'""",
        """ruby -e 'system("ls", "docs")'""",
        """perl -e 'exec {"ls"} "ls", "docs"'""",
    ],
)
def test_a_list_running_what_the_shell_may_run_is_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command
    assert _categories(home) == []


def test_a_list_built_at_run_time_naming_nothing_guarded_is_recorded(home: Path) -> None:
    assert _run(home, """python3 -c 'import subprocess, sys; subprocess.run([sys.argv[1], "x"])' ls""") is None
    assert _categories(home) == [["program_path"]]


@pytest.mark.parametrize(
    ("program", "runs"),
    [
        ('os.execvp("git", ["git", "status"])', ["git status"]),
        ('os.execv("/usr/bin/git", ["git", "status"])', ["git status"]),
        ('os.execl("/usr/bin/git", "git", "status")', ["git status"]),
        ('os.execle("/usr/bin/git", "git", "status", env)', ["git status"]),
        ('os.spawnv(os.P_WAIT, "/bin/ls", ["ls", "docs"])', ["ls docs"]),
        ('os.spawnlp(os.P_WAIT, "ls", "ls", "docs")', ["ls docs"]),
        ('os.posix_spawn("/bin/ls", ["ls", "docs"], {})', ["ls docs"]),
        ('subprocess.run("ls docs".split())', ["ls docs"]),
        ("subprocess.run(shlex.split(\"ls 'a b'\"))", ["ls 'a b'"]),
    ],
)
def test_program_reads_reads_each_start_by_its_layout(program: str, runs: list[str]) -> None:
    found = program_reads("python3", ["-c", program])
    assert found is not None and found.programs == runs, program


def test_program_reads_marks_a_list_it_cant_spell() -> None:
    found = program_reads("python3", ["-c", 'subprocess.run([x, "push"])'])
    assert found is not None and found.runs_built and found.built
    assert os.environ is not None  # (keeps `os` used for the layouts above)
