"""kb-read-gate judges the files a jq program pulls in besides its operands (scout.kb.other_reads): ``import
"p" as $d;`` reads ``p.json`` and ``import "p" as m;`` / ``include "p";`` read ``p.jq`` (or ``p/p.jq``), looked
for from the folder jq runs in, in its default folders, in each ``-L``/``--library-path`` folder and in the
import's own ``{search: …}``; ``--slurpfile``, ``--rawfile`` and ``--argfile`` read the file they name. The
program may be the first operand or a here-document fed to ``-f /dev/stdin``. A program in a file the gate can't
see is recorded as ``program_path``, and may import anything below its ``-L`` folders.

Synthetic vault only; these tests call the gate directly.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb.other_reads import COVERS, FILE, other_reads
from scout.kb.raw_read import raw_kb_read
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault`` whose ``docs/kbl`` is a symlink into the KB."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in (
        "knowledge-base/d.json",
        "knowledge-base/m.jq",
        "knowledge-base/projects/a/a.json",
        "action-items/context/x.json",
        "docs/d.json",
        "docs/prog.jq",
        "docs/lib/m.jq",
    ):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("{}\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    (v / "docs" / "kbl").symlink_to(v / "knowledge-base")
    (v / "scripts").mkdir()
    (v / "scripts" / "lib").symlink_to(v / "knowledge-base")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str, *, cwd: Path | None = None):
    return gate.run(stdin=_payload("Bash", {"command": command}, cwd or home / "Vault"), env={**RUN, "HOME": str(home)})


def _events(home: Path) -> list[dict]:
    rows: list[dict] = []
    for path in sorted((home / "Vault" / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows += [json.loads(line) for line in path.read_text().splitlines()]
    return rows


@pytest.mark.parametrize(
    "command",
    [
        # the program in a here-document: its import names the KB, from the folder jq runs in or a -L folder
        "jq -n -f /dev/stdin <<'J'\nimport \"knowledge-base/d\" as $d; $d\nJ",
        "jq -n -L . -f /dev/stdin <<'J'\nimport \"knowledge-base/d\" as $d; $d\nJ",
        "jq -n --from-file /dev/stdin <<'J'\ninclude \"knowledge-base/m\"; f\nJ",
        'jq -n -L docs -f /dev/stdin <<J\nimport "kbl/d" as $d;\n$d\nJ',
        "jq -n -f /dev/stdin <<< 'import \"action-items/context/x\" as $d; $d'",
        # the program as an operand, through a link into the KB
        "jq -n 'import \"docs/kbl/d\" as $d; $d'",
        "jq -n 'import \"./docs/kbl/d\" as $d; $d'",
        "jq -n -L docs/kbl 'import \"d\" as $d; $d'",
        "jq -n -Ldocs/kbl 'import \"d\" as $d; $d'",
        "jq -n --library-path docs/kbl 'import \"d\" as $d; $d'",
        "jq -n --library-path=docs/kbl 'include \"m\"; f'",
        "jq -n -L docs 'import \"kbl/projects/a/a\" as $d; $d'",
        "jq -n -L docs/kbl 'import \"m\" as m; m::f'",
        "jq -n -L /nowhere -L docs/kbl 'import   \"d\"   as   $d  ; $d'",
        "jq -n -L /nowhere:docs/kbl 'import \"d\" as $d; $d'",
        'jq -n "import \\"docs/kbl/d\\" as \\$d; \\$d"',
        # the import's own search folders
        'jq -n \'import "d" as $d {search: "./docs/kbl"}; $d\'',
        'jq -n \'import "d" as $d {"search": ["./docs", "docs/kbl"]}; $d\'',
        'jq -n \'include "m" {search: "docs/kbl"}; f\'',
        # jq expands a leading `~` in its -L folders and search folders itself, however the word is quoted
        "jq -n -L ~/Vault/docs/kbl 'import \"d\" as $d; $d'",
        "jq -n -L~/Vault/docs/kbl 'import \"d\" as $d; $d'",
        "jq -n -L '~/Vault/docs/kbl' 'import \"d\" as $d; $d'",
        "jq -n --library-path=~/Vault/docs/kbl 'include \"m\"; f'",
        "jq -n -L ~ 'import \"Vault/docs/kbl/d\" as $d; $d'",
        'jq -n \'import "d" as $d {search: "~/Vault/docs/kbl"}; $d\'',
        'jq -n \'include "m" {search: ["~/Vault/docs/kbl"]}; f\'',
        # search folders the program builds: jq works out a constant expression
        'jq -n \'import "d" as $d {search: ["./docs/" + "kbl"]}; $d\'',
        'jq -n \'import "d" as $d {search: ("./docs/" + "kbl")}; $d\'',
        'jq -n \'include "m" {search: "./docs/kb" + "l"}; f\'',
        # metadata jq works out at run time: every string in it may be a search folder
        'jq -n \'import "d" as $d {search: ("./docs/kbl" | .)}; $d\'',
        'jq -n \'import "d" as $d {$__loc__, search: "./docs/kbl"}; $d\'',
        'jq -n \'import "d" as $d {search: ("./docs/kbl" * 1)}; $d\'',
        "S=./docs/kbl; jq -n \"import \\\"d\\\" as \\$d {search: \\\"$S\\\"}; \\$d\"",
        # a comment inside the import, even one holding a `;`
        "jq -n 'import \"docs/kbl/d\" # a note; here\n as $d; $d'",
        "jq -n 'import \"d\" as $d # ;\n {search: \"./docs/kbl\"}; $d'",
        # a JSON escape in the path
        "jq -n 'import \"docs/kbl/\\u0064\" as $d; $d'",
        # the folder jq runs in
        "cd docs/kbl && jq -n 'import \"d\" as $d; $d'",
        "cd docs && jq -n 'import \"kbl/d\" as $d; $d'",
        # jq's default folders, from the folder it runs in
        "cd scripts && jq -n 'import \"d\" as $d; $d'",
        # a program the gate can't see may import anything below its -L folders
        "jq -n -L docs/kbl -f docs/prog.jq",
        "jq -n -L . -f docs/prog.jq",
        "jq -nf docs/prog.jq -L docs/kbl",
        # the files jq reads into a variable
        "jq -n --slurpfile x docs/kbl/d.json '$x'",
        "jq -n --rawfile x docs/kbl/d.json '$x'",
        "jq -n --argfile x docs/kbl/d.json '$x'",
        "jq --slurpfile x docs/kbl/d.json '$x' docs/d.json",
    ],
)
def test_a_jq_program_that_pulls_in_a_kb_file_is_denied(home: Path, command: str) -> None:
    _denied(_run(home, command))


@pytest.mark.parametrize(
    "command",
    [
        "jq -n -L knowledge-base 'import \"d\" as $d; $d'",
        'jq -n \'import "d" as $d {search: "./knowledge-base"}; $d\'',
        "jq -n --slurpfile x action-items/context/x.json '$x'",
    ],
)
def test_the_evals_judge_counts_them_by_spelling_too(command: str) -> None:
    assert raw_kb_read(command)


@pytest.mark.parametrize(
    "command",
    [
        "jq . docs/d.json",
        "jq -r '.import' docs/d.json",
        "jq -n 'import \"docs/d\" as $d; $d'",
        "jq -n -L docs/lib 'include \"m\"; f'",
        "jq -n -L docs/lib 'import \"m\" as m; m::f'",
        "jq -n -f /dev/stdin <<'J'\nimport \"docs/d\" as $d; $d\nJ",
        'jq -n \'import "d" as $d {search: "./docs"}; $d\'',
        "jq -n --slurpfile x docs/d.json '$x'",
        "jq --arg x import '.[$x]' docs/d.json",
        "jq -L docs/lib . docs/d.json",
        "jq -n -L ~/Vault/docs/lib 'include \"m\"; f'",
        'jq -n \'import "d" as $d {search: "~/Vault/docs", other: [1, true]}; $d\'',
        "jq '.a | \"include me\"' docs/d.json",
    ],
)
def test_an_ordinary_jq_call_is_allowed_and_recorded_as_nothing(home: Path, command: str) -> None:
    assert _run(home, command) is None
    assert not [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"], command


def test_jq_looks_in_the_runs_own_home_jq_folder(home: Path) -> None:
    (home / ".jq").symlink_to(home / "Vault" / "knowledge-base")
    _denied(_run(home, "jq -n 'import \"d\" as $d; $d'"))


@pytest.mark.parametrize(
    "command",
    [
        "jq -n -f docs/prog.jq",
        "jq -n -L docs/lib -f docs/prog.jq",
        'jq -n "$(cat docs/prog.jq)"',
    ],
)
def test_a_jq_program_the_gate_cant_see_is_recorded(home: Path, command: str) -> None:
    assert _run(home, command) is None
    (row,) = [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]
    assert "program_path" in row["payload"]["categories"] or "command_output" in row["payload"]["categories"]


def _names(path: str) -> list[str]:
    base = path.rsplit("/", 1)[-1]
    return [f"{path}.json", f"{path}.jq", f"{path}/{base}.jq", f"{path}/{base}.json"]


def _looked_for(path: str, *folders: str) -> list[str]:
    """Every file jq may open for ``import "path"``: in the folder it runs in, its defaults, and ``folders``."""
    return [f"{folder}/{name}" if folder else name for folder in ("", "lib", "lib/jq", "../lib/jq", "~/.jq", *folders)
            for name in _names(path)]  # fmt: skip


@pytest.mark.parametrize(
    ("args", "reads", "literal", "built"),
    [
        (["."], [], [], False),
        ([".", "a.json"], [], [], False),
        (["-n", 'import "p" as $d; $d'], [], _looked_for("p"), False),
        (["-n", 'include "a/b"; f'], [], _looked_for("a/b"), False),
        (["-n", "-L", "x", 'import "p" as m; m::f'], [], _looked_for("p", "x"), False),
        (["-n", "-Lx", "--library-path=y", 'import "p" as m; m::f'], [], _looked_for("p", "x", "y"), False),
        (["-n", "-L", "x:y", 'import "p" as m; m::f'], [], _looked_for("p", "x:y", "x", "y"), False),
        (["-n", 'import "p" as $d {search: "./s"}; $d'], [], _looked_for("p", "./s"), False),
        (["-n", 'import "p" as $d {"search": ["s", "t"]}; $d'], [], _looked_for("p", "s", "t"), False),
        (["-n", 'import "\\u0070" as $d; $d'], [], _looked_for("p"), False),
        (["-n", 'import "p" as $d {search: "./" + "s"}; $d'], [], _looked_for("p", "./s"), False),
        (["-n", 'import "p" as $d {search: ("." + "/") + ("s")}; $d'], [], _looked_for("p", "./s"), False),
        (["-n", 'import "p" as $d {search: ["s"] | map(.)}; $d'], [], _looked_for("p", "s"), True),
        (["-n", 'import "p" as $d {$__loc__, search: "s"}; $d'], [], _looked_for("p", "s"), True),
        (["-n", 'import "p" # as x; "q"\n as $d; $d'], [], _looked_for("p"), False),
        (["-n", '# import "q" as $q;\nimport "p" as $d; "#"'], [], _looked_for("p"), False),
        (["-n", 'import "p" as $d \ue003search: "s"}; $d'], [], _looked_for("p", "s"), False),
        (["-n", 'include "p" {search: "s", n: -1.5, ok: null}; f'], [], _looked_for("p", "s"), False),
        (["-n", "-f", "prog.jq"], [("prog.jq", FILE)], [], True),
        (["-nf", "prog.jq"], [("prog.jq", FILE)], [], True),
        (["-n", "-L", "x", "--from-file=prog.jq"], [("prog.jq", FILE), ("x", COVERS)], [], True),
        (["-n", "-L", "x", "$__scout_subst__"], [("x", COVERS)], [], True),
        (
            ["--slurpfile", "x", "f.json", "--rawfile", "y", "g.txt", "--arg", "import", "v", "."],
            [("f.json", FILE), ("g.txt", FILE)],
            [],
            False,
        ),
    ],
)
def test_other_reads_models_jq(args: list[str], reads: list[tuple[str, str]], literal: list[str], built: bool) -> None:
    other = other_reads("jq", args)
    assert other is not None
    assert (other.reads, other.literal, other.built) == (reads, literal, built)


def test_other_reads_reads_a_jq_program_from_stdin() -> None:
    other = other_reads("jq", ["-n", "-f", "/dev/stdin"], stdin=['import "p" as $d; $d'])
    assert other is not None
    assert (other.literal, other.built) == (_looked_for("p"), False)
    unseen = other_reads("jq", ["-n", "-f", "/dev/stdin"])
    assert unseen is not None and unseen.built
