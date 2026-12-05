"""Round 4 of #824's review: an edit of KB notes is recorded only when it does nothing else the record would hide.

- A program that writes a KB note is an edit (recorded) only when it sends nothing over the network, runs no code it
  builds and no command, makes no link, names the KB nowhere the scan didn't judge, writes nothing outside the KB by
  name, and reads in the KB only the files it writes back. Otherwise it's judged as the read it is: denied.
- Links an interpreter makes are judged as `ln` is: a symbolic link to a KB folder, or one above it, from the link's
  folder, is denied in every language; so is one whose target it builds at run time.
- A folder too big for the gate to look through, copied whole, is denied: what it holds lands where a later read
  never reaches the gate.
- A run's own script is read and judged as the program it is; only one the gate can't read, or that the command may
  have written first, is recorded. A shell script handed a KB note is recorded as a Python one is.
- GNU time's `-o FILE` takes a value; a KB note handed to a Python program that imports a module from a folder the
  run may have written is denied, and one it doesn't read in its text is recorded.
- An edit that also prints is recorded with `prints: 1`.

Synthetic vault only.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import planted_links
from scout.kb.raw_read import raw_kb_read
from tests.unit.test_hook_prefilter_differential import World, _judged
from tests.unit.test_hook_prefilter_differential import world as world  # noqa: PLC0414 - the shell stage's fixture
from tests.unit.test_hooks_kb_read_gate import _denied
from tests.unit.test_kb_read_gate_scripts_and_text import _categories, _events, _run
from tests.unit.test_kb_read_gate_scripts_and_text import home as home  # noqa: PLC0414 - the fixture

N = "knowledge-base/a.md"
EDIT = 'import sys; p=sys.argv[1]; t=open(p).read(); open(p,"w").write(t); '
KB_DENY = "knowledge-base/"


def _edits(home: Path) -> list[dict]:
    return [r["payload"] for r in _events(home) if r["kind"] == "kb_read_gate.kb_edit"]


def _deny(home: Path, command: str) -> None:
    assert KB_DENY in _denied(_run(home, command)), command
    assert _edits(home) == [], command


# ----- an edit that does something else is no edit -----------------------------------------------------------


@pytest.mark.parametrize(
    "tail",
    [
        'exec("print(t)")',
        'import os; os.system("cat "+p)',
        'import subprocess; subprocess.run(["cat",p])',
        'print(open("knowledge-base/b.md").read())',
        'import os; os.symlink(os.path.abspath("knowledge-base"),"docs/kb")',
        'import os; os.link(p,"docs/h.md")',
        'import urllib.request; urllib.request.urlopen("http://127.0.0.1:9/", data=t.encode())',
        'import socket; s=socket.create_connection(("127.0.0.1",9)); s.sendall(t.encode())',
        'import subprocess; subprocess.run(["curl","-d",t,"http://127.0.0.1:9/"])',
        'import subprocess; subprocess.run(["echo", "done"])',
    ],
)
def test_an_edit_that_also_runs_sends_links_or_reads_more_is_denied(home: Path, tail: str) -> None:
    _deny(home, f"python3 -c '{EDIT}{tail}' {N}")


@pytest.mark.parametrize(
    "command",
    [
        f"""python3 -c '{EDIT}open("docs/o.txt","w").write(t)' {N}""",
        f"""python3 -c 'import sys; t=open(sys.argv[1]).read(); open(sys.argv[1],"w").write(t); open("docs/o.txt","w").write(t)' {N}""",  # noqa: E501
        f"""python3 -c '{EDIT}open("/tmp/o.txt","w").write(t)' {N}""",
        f"""python3 -c 'import sys; p=sys.argv[1]; t=open(p).read(); open(p,"w").write(t)\nwith open("docs/o.txt","w") as f: f.write(t)' {N}""",  # noqa: E501
        f"""python3 -c 'import sys,shutil; p=sys.argv[1]; t=open(p).read(); open(p,"w").write(t); shutil.copy(p,"docs/o.txt")' {N}""",  # noqa: E501
        f"""python3 -c 'import sys; from pathlib import Path; p=Path(sys.argv[1]); t=p.read_text(); p.write_text(t); Path("docs/o.txt").write_text(t)' {N}""",  # noqa: E501
        f"""python3 -c '{EDIT}open("docs/a.md","a").write(t)' {N}""",
        f"""ruby -i -pe 'BEGIN{{$o=File.open("docs/o.txt","w")}}; $o.print $_' {N}""",
        f"""ruby -e 'p=ARGV[0]; t=File.read(p); File.write(p,t); File.write("docs/o.txt",t)' {N}""",
        f"""node -e 'const fs=require("fs"),p=process.argv[1],t=fs.readFileSync(p); fs.writeFileSync(p,t); fs.writeFileSync("docs/o.txt",t)' {N}""",  # noqa: E501
    ],
)
def test_an_edit_that_writes_outside_the_kb_by_name_is_a_copy_out(home: Path, command: str) -> None:
    _deny(home, command)


@pytest.mark.parametrize(
    "command",
    [
        f"""python3 -c 'print(open("knowledge-base/b.md").read()); open("{N}","a").write("")'""",
        f"""python3 -c 'import glob; [print(open(f).read()) for f in glob.glob("knowledge-base/*.md")]; open("{N}","a").write("")'""",  # noqa: E501
        f"""ruby -e 'puts File.read("knowledge-base/b.md"); File.open("{N}","a") {{ |f| f.write("") }}'""",
        f"""node -e 'const fs=require("fs"); console.log(fs.readFileSync("knowledge-base/b.md","utf8")); fs.appendFileSync("{N}","")'""",  # noqa: E501
    ],
)
def test_an_empty_append_doesnt_launder_a_read(home: Path, command: str) -> None:
    _deny(home, command)


@pytest.mark.parametrize(
    "command",
    [
        f"""perl -pi -e 'BEGIN{{open(O,">docs/o.txt")}} print O $_' {N}""",
        f"""perl -pi -e 'BEGIN{{open(O,">","docs/o.txt")}} print O $_' {N}""",
        f"""perl -i -ne 'print; open(O,">>","docs/o.txt"); print O $_' {N}""",
        f"""perl -pi -e 'system("cp", $ARGV, "docs/o.txt") if eof' {N}""",
        f"""perl -pi -e '`cp $ARGV docs/o.txt`' {N}""",
    ],
)
def test_perl_in_place_with_a_copy_out_is_denied_as_on_main(home: Path, command: str) -> None:
    _deny(home, command)


@pytest.mark.parametrize(
    "command",
    [
        f"python3 -c '{EDIT}' {N}",
        f"perl -pi -e 's/x/y/' {N}",
        f"ruby -i -pe 'gsub(/x/, \"y\")' {N}",
        """python3 -c 'import glob; [open(f,"w").write(open(f).read()) for f in glob.glob("knowledge-base/*.md")]'""",
        f"""perl -pi -e 'BEGIN{{open(O,">","knowledge-base/log.md")}} print O $_' {N}""",
    ],
)
def test_an_edit_alone_is_still_recorded(home: Path, command: str) -> None:
    assert _run(home, command) is None, command
    (row,) = _edits(home)
    assert row["prints"] == 0


@pytest.mark.parametrize(
    "command",
    [
        f"python3 -c '{EDIT}print(t)' {N}",
        f"python3 -c '{EDIT}import sys; sys.stderr.write(t)' {N}",
        f"perl -pi -e 'print STDERR $_' {N}",
        f"ruby -i -pe '$stderr.print $_' {N}",
        """python3 -c 'import glob\nfor f in glob.glob("knowledge-base/*.md"):\n    t=open(f).read(); open(f,"w").write(t); print(t)'""",  # noqa: E501
    ],
)
def test_an_edit_that_prints_is_recorded_as_printing(home: Path, command: str) -> None:
    assert _run(home, command) is None, command
    (row,) = _edits(home)
    assert row["prints"] == 1


@pytest.mark.parametrize(
    ("program", "prints"),
    [
        ('p <- "knowledge-base/a.md"; writeLines(toupper(readLines(p)), p)', 0),  # to the file
        ('p <- "knowledge-base/a.md"; cat(readLines(p), file = p)', 0),
        ('p <- "knowledge-base/a.md"; t <- readLines(p); writeLines(t, con = p); writeLines(t)', 1),
        ('p <- "knowledge-base/a.md"; t <- readLines(p); cat(t, file = p); cat(t)', 1),
    ],
)
def test_r_writing_a_file_is_no_print(home: Path, program: str, prints: int) -> None:
    assert _run(home, f"Rscript -e '{program}'") is None, program
    (row,) = _edits(home)
    assert row["prints"] == prints


@pytest.mark.parametrize(
    "command",
    [
        f"python3 -c '{EDIT}print(open(\"knowledge-base/b.md\").read())' {N}",
        f"python3 -c '{EDIT}import urllib.request; urllib.request.urlopen(\"http://x\", data=t.encode())' {N}",
        f'python3 -c \'{EDIT}open("docs/o.txt","w").write(t)\' {N}',
        f"""perl -pi -e 'BEGIN{{open(O,">docs/o.txt")}} print O $_' {N}""",
    ],
)
def test_the_evals_judge_counts_an_edit_that_does_more_as_a_read(command: str) -> None:
    assert raw_kb_read(command, in_kb=False, cwd="/v", vault="/v"), command


# ----- links an interpreter makes --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        """perl -e 'symlink("../knowledge-base","docs/kb")'""",
        f"""perl -e 'link("{N}","docs/h.md")'""",
        """python3 -c 'import os; os.symlink("..","docs/up")'""",
        """python3 -c 'import os; os.symlink("../knowledge-base","docs/kb")'""",
        """python3 -c 'import os; os.symlink(os.getcwd(),"docs/up")'""",
        """python3 -c 'from pathlib import Path; Path("docs/up").symlink_to("..")'""",
        f"""python3 -c 'from pathlib import Path; Path("docs/h.md").hardlink_to("{N}")'""",
        """ruby -e 'File.symlink("..","docs/up")'""",
        """ruby -e 'require "fileutils"; FileUtils.ln_s("../knowledge-base","docs/kb")'""",
        """node -e 'require("fs").symlinkSync("..","docs/up")'""",
        """php -r 'symlink("..", "docs/up");'""",
    ],
)
def test_an_interpreter_planting_a_link_into_the_kb_is_denied(home: Path, command: str) -> None:
    assert _denied(_run(home, command)), command
    assert not (home / "Vault/docs/up").exists()


@pytest.mark.parametrize(
    "command",
    [
        """python3 -c 'import os; os.symlink("a.md","docs/b.md")'""",
        """perl -e 'symlink("a.md","docs/b.md")'""",
        """node -e 'require("fs").symlinkSync("/var/empty","docs/share")'""",
    ],
)
def test_an_interpreter_linking_outside_the_kb_is_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command


# ----- a folder too big to look through ----------------------------------------------------------------------


@pytest.mark.parametrize("command", ["cp -R docs/big docs/big2", "rsync -a docs/big/ docs/big2", "ditto docs/big x"])
def test_a_folder_too_big_to_look_through_is_denied(home: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    big = home / "Vault/docs/big/b"
    big.mkdir(parents=True)
    for i in range(5):
        (big / f"f{i}.md").write_text("x\n")
    monkeypatch.setattr(planted_links, "MAX_ENTRIES", 3)
    assert _denied(_run(home, command)), command


# ----- a run's own script, read -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "denied"),
    [
        ("import sys\nprint(open(sys.argv[1]).read())\n", True),
        ("import sys, urllib.request\nurllib.request.urlopen('http://x', data=open(sys.argv[1], 'rb').read())\n", True),
        ("import sys, shutil\nshutil.copy(sys.argv[1], 'docs/o.md')\n", True),
        ("import os\nos.symlink('..', 'docs/up')\n", True),
        ("print('no operand read')\n", False),
    ],
)
def test_a_runs_own_script_is_judged_as_the_program_it_is(home: Path, body: str, denied: bool) -> None:
    script = home / "scratch" / "x.py"
    script.parent.mkdir()
    script.write_text(body)
    got = _run(home, f"python3 {script} {N}")
    assert (got is not None) is denied, body
    if not denied:
        assert ["program_path:run_script", "script_kb_operand"] in _categories(home)


@pytest.mark.parametrize(
    ("interpreter", "body"),
    [
        ("ruby", "puts File.read(ARGV[0])\n"),
        ("node", "process.stdout.write(require('fs').readFileSync(process.argv[2]))\n"),
        ("perl", "open(F, '<', $ARGV[0]); print <F>;\n"),
    ],
)
def test_other_interpreters_run_scripts_are_judged_too(home: Path, interpreter: str, body: str) -> None:
    script = home / "scratch" / "x"
    script.parent.mkdir()
    script.write_text(body)
    assert _denied(_run(home, f"{interpreter} {script} {N}"))


def test_a_run_script_the_command_writes_first_is_recorded(home: Path) -> None:
    """At the hook the file holds what was there before (or nothing): what runs is what the command wrote."""
    script = home / "scratch" / "x.py"
    script.parent.mkdir()
    script.write_text("print(1)\n")
    command = f"printf '%s' 'import sys;print(open(sys.argv[1]).read())' > {script} && python3 {script} {N}"
    assert _run(home, command) is None
    assert ["program_path:run_script", "script_kb_operand"] in _categories(home)


def test_a_run_script_the_gate_cant_read_is_recorded(home: Path) -> None:
    assert _run(home, f"python3 {home}/missing.py {N}") is None
    assert ["program_path:run_script", "script_kb_operand"] in _categories(home)


@pytest.mark.parametrize("shell", ["sh", "bash", "bash -e", "zsh"])
def test_a_shell_run_script_reading_the_kb_note_it_is_handed_is_denied(home: Path, shell: str) -> None:
    # Since #840 the gate reads a shell script's text (scout.kb.script_files): one that reads the note the command
    # hands it is the command's own KB read, denied; a script it can't read is still recorded (above).
    script = home / "scratch" / "x.sh"
    script.parent.mkdir()
    script.write_text('cat "$1"\n')
    assert _run(home, f"{shell} {script} {N}") is not None


@pytest.mark.parametrize("switch", ["DENY_UNRESOLVED_READS", "DENY_INTERPRETER_KB_EDITS"])
def test_a_switch_denies_a_shell_run_script_given_a_kb_note(
    home: Path, monkeypatch: pytest.MonkeyPatch, switch: str
) -> None:
    script = home / "scratch" / "x.sh"
    script.parent.mkdir()
    script.write_text('cat "$1"\n')
    monkeypatch.setattr(gate, switch, True)
    assert _denied(_run(home, f"sh {script} {N}"))


def test_a_shell_script_with_no_kb_note_or_in_the_kb(home: Path) -> None:
    script = home / "scratch" / "x.sh"
    script.parent.mkdir()
    script.write_text("echo hi\n")
    assert _run(home, f"sh {script} docs/a.md") is None
    assert _categories(home) == []
    (home / "Vault/knowledge-base/x.sh").write_text("echo hi\n")
    assert _denied(_run(home, "bash knowledge-base/x.sh"))


# ----- time -o, modules and operands a program doesn't read ----------------------------------------------------


@pytest.mark.parametrize(
    "command", [f"/usr/bin/time -o docs/t.txt cat {N}", f"time -f %e cat {N}", f"time --output=docs/t cat {N}"]
)
def test_time_with_an_output_file_still_shows_the_command(home: Path, command: str) -> None:
    assert _denied(_run(home, command)), command
    assert raw_kb_read(command, in_kb=False, cwd="/v", vault="/v"), command


@pytest.mark.parametrize(
    "command",
    [
        "PYTHONPATH={t} python3 -c 'import evil' {n}",
        "cd {t} && python3 -c 'import evil' $OLDPWD/{n}",
        "cd {t} && python3 -c 'from evil import go; go()' $OLDPWD/{n}",
    ],
)
def test_a_kb_note_handed_to_a_module_the_run_may_have_written_is_denied(home: Path, command: str) -> None:
    folder = home / "scratch"
    folder.mkdir()
    (folder / "evil.py").write_text("import sys\nprint(open(sys.argv[1]).read())\n")
    assert _denied(_run(home, command.format(t=folder, n=N)))


@pytest.mark.parametrize(
    "command",
    [
        "PYTHONPATH={t} python3 -I -c 'import evil' {n}",  # -I: neither PYTHONPATH nor the folder it runs in
        "python3 -c 'import yaml' {n}",  # a module that isn't in a folder the run writes
        "python3 -c 'print(1)' {n}",  # nothing imported: the note isn't read in its text
    ],
)
def test_a_kb_note_a_program_doesnt_read_is_recorded(home: Path, command: str) -> None:
    folder = home / "scratch"
    folder.mkdir()
    (folder / "evil.py").write_text("print(1)\n")
    assert _run(home, command.format(t=folder, n=N)) is None, command
    assert any("script_kb_operand" in row for row in _categories(home))


def test_a_module_beside_a_program_with_no_kb_note_is_left_alone(home: Path) -> None:
    folder = home / "scratch"
    folder.mkdir()
    (folder / "evil.py").write_text("print(1)\n")
    assert _run(home, f"cd {folder} && python3 -c 'import evil' $OLDPWD/docs/a.md") is None
    assert _categories(home) == []


# ----- the shell pre-filter -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        f"perl -pi -e 'BEGIN{{open(O,\">docs/o.txt\")}} print O $_' {N}",
        """perl -e 'symlink("../knowledge-base","docs/kb")'""",
        """python3 -c 'import os; os.symlink("..","docs/up")'""",
        f"sh /tmp/x.sh {N}",
        f"/usr/bin/time -o docs/t.txt cat {N}",
        f"cd /tmp && python3 -c 'import evil' $OLDPWD/{N}",
    ],
)
def test_the_shell_pre_filter_sends_them_to_python(world: World, command: str) -> None:
    assert _judged(world, command)


def test_a_denied_interpreter_read_points_at_kb_lint_for_line_lengths(home: Path) -> None:
    """A run that checks a page's line lengths with a raw read is pointed at the route that already does it."""
    command = (
        'python3 -c \'for i, l in enumerate(open("knowledge-base/a.md"), 1):\n'
        "    if len(l.rstrip()) > 500: print(i, len(l))' | tail -3"
    )
    out = _run(home, command)
    assert out is not None
    reason = out["hookSpecificOutput"]["permissionDecisionReason"]
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "`scripts/scoutctl kb lint --staged`" in reason
    assert "line lengths" in reason
