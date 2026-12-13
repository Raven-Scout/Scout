"""The environment-variable registry matches the code, and the reference page matches the registry (#943).

The first group checks the real plugin tree. The rest pin what the scanner counts as a read, on small trees.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from scout import env_registry as reg
from scout.scripts import env_reference as ref

# --- the real tree ------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def tree() -> ref.Scan:
    return ref.scan()


def _where(result: ref.Scan, names: set[str]) -> str:
    return "\n".join(f"  {name}: {', '.join(sorted(result.files(name)))}" for name in sorted(names))


def test_every_variable_the_code_reads_is_registered(tree: ref.Scan) -> None:
    known = {v.name for v in reg.REGISTRY} | set(reg.EXTERNAL) | set(reg.NOT_ENV)
    missing = tree.names() - known
    assert not missing, (
        "The code reads environment variables scout/env_registry.py doesn't list. Add each to REGISTRY (or "
        "EXTERNAL for a standard or another program's variable, NOT_ENV for a SCOUT_* name that isn't one), then "
        "run `python -m scout.scripts.env_reference` from plugin/engine:\n" + _where(tree, missing)
    )


def test_every_registered_variable_is_still_in_the_code(tree: ref.Scan) -> None:
    stale = {v.name for v in reg.REGISTRY} - tree.names()
    stale |= set(reg.EXTERNAL) - set(tree.reads)
    stale |= set(reg.NOT_ENV) - tree.names()
    assert not stale, f"scout/env_registry.py lists variables nothing under plugin/ reads any more: {sorted(stale)}"


def test_each_entry_says_where_it_is_read(tree: ref.Scan) -> None:
    wrong = [f"{v.name}: {path}" for v in reg.REGISTRY for path in v.where if path not in tree.files(v.name)]
    assert not wrong, f"`where` names a file that doesn't name the variable: {wrong}"
    assert all(v.where for v in reg.REGISTRY)


def test_entries_are_well_formed() -> None:
    names = [v.name for v in reg.REGISTRY]
    assert len(names) == len(set(names)), "a variable is listed twice"
    assert not set(names) & set(reg.EXTERNAL), "a variable is both Scout's and the host's"
    assert not set(names) & set(reg.NOT_ENV)
    for v in reg.REGISTRY:
        assert v.description.strip() and "\n" not in v.description, v.name
        assert v.default.strip(), v.name
        assert v.set_by and set(v.set_by) <= set(reg.SETTERS), f"{v.name}: {v.set_by}"
    for name, text in {**reg.EXTERNAL, **reg.NOT_ENV}.items():
        assert text.strip() and "\n" not in text, name


def test_reads_the_scan_cannot_follow_are_explained(tree: ref.Scan) -> None:
    unexplained = tree.unresolved - set(reg.DYNAMIC_READS)
    assert not unexplained, (
        "These environ reads name their variable in a way the scan can't follow. Use a literal or a module "
        f"constant, or explain them in env_registry.DYNAMIC_READS: {sorted(unexplained)}"
    )
    stale = set(reg.DYNAMIC_READS) - tree.unresolved
    assert not stale, f"DYNAMIC_READS explains reads that are gone: {sorted(stale)}"
    unexplained_prefixes = tree.prefixes - set(reg.DYNAMIC_PREFIXES)
    assert not unexplained_prefixes, (
        "The code builds SCOUT_* names at run time. Spell them out, or explain them in "
        f"env_registry.DYNAMIC_PREFIXES: {sorted(unexplained_prefixes)}"
    )
    assert not set(reg.DYNAMIC_PREFIXES) - tree.prefixes, "DYNAMIC_PREFIXES explains prefixes that are gone"


def test_the_reference_page_is_up_to_date() -> None:
    assert ref.PAGE.is_file(), f"{ref.PAGE} is missing: run `python -m scout.scripts.env_reference`"
    assert ref.PAGE.read_text(encoding="utf-8") == ref.render(), (
        "docs/reference/environment.md is out of date: run `python -m scout.scripts.env_reference` from "
        "plugin/engine and commit it"
    )


def test_the_page_lists_every_variable() -> None:
    page = ref.render()
    for name in [v.name for v in reg.REGISTRY] + list(reg.EXTERNAL):
        assert f"| `{name}` |" in page


# --- the scanner, on small trees ----------------------------------------------------------------------------


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")


def test_python_reads_by_literal_constant_module_and_loop(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "engine/scout/consts.py",
        """
        OTHER_ENV = "SCOUT_CROSS"
        """,
    )
    _write(tmp_path, "engine/scout/sub/__init__.py", "")
    _write(
        tmp_path,
        "engine/scout/sub/mod.py",
        '''
        """Docstrings don't count: SCOUT_IN_DOCSTRING."""
        import os
        from . import nothing
        import scout.consts as aliased
        from os import environ, getenv
        from .. import consts
        from . import sibling
        from .consts_two import ALSO
        NUMBER = 1
        NUMBERS = (1, 2)

        LOCAL_ENV = "SCOUT_LOCAL"
        PAIR = ("SCOUT_PAIR_A", "SCOUT_PAIR_B")

        def f():
            os.environ.get("SCOUT_GET")
            os.getenv("SCOUT_GETENV")
            getenv("PLAIN_GETENV")
            environ["SCOUT_SUBSCRIPT"]
            os.environ.pop("SCOUT_POP", None)
            os.environ.setdefault("HOST_SETDEFAULT", "1")
            if "SCOUT_IN" in os.environ:
                pass
            os.environ.get(LOCAL_ENV)
            os.environ.get(consts.OTHER_ENV)
            os.environ.get(aliased.OTHER_ENV)
            {k: os.environ[k] for k in PAIR if k in os.environ}
            for name in ("SCOUT_LOOP",):
                os.environ.get(name)
            os.environ.get(unknown)
            os.environ.get(sibling.NOT_A_CONSTANT)
            os.environ.get(obj.attr.NAME)
            for n in NUMBERS:
                os.environ.get(n)
            env = dict(os.environ)
            env.get("SCOUT_COPY")
            env["SCOUT_COPY_SUB"]
            env["SCOUT_SET_FOR_CHILD"] = "1"
            "run with $SCOUT_IN_TEXT set"
            os.environ["SCOUT_ASSIGNED"] = "1"
        ''',
    )
    result = ref.scan(tmp_path)
    reads = set(result.reads)
    assert {
        "SCOUT_GET",
        "SCOUT_GETENV",
        "PLAIN_GETENV",
        "SCOUT_SUBSCRIPT",
        "SCOUT_POP",
        "HOST_SETDEFAULT",
        "SCOUT_IN",
        "SCOUT_LOCAL",
        "SCOUT_CROSS",
        "SCOUT_PAIR_A",
        "SCOUT_PAIR_B",
        "SCOUT_LOOP",
        "SCOUT_COPY",
        "SCOUT_COPY_SUB",
        "SCOUT_IN_TEXT",
    } <= reads
    assert "SCOUT_IN_DOCSTRING" not in result.names()
    assert result.mentions["SCOUT_SET_FOR_CHILD"] == {"engine/scout/sub/mod.py"}
    assert result.mentions["SCOUT_ASSIGNED"] == {"engine/scout/sub/mod.py"}
    assert "SCOUT_GET" not in result.mentions  # a name that is read is not also a mention
    assert result.unresolved == {
        ("engine/scout/sub/mod.py", "unknown"),
        ("engine/scout/sub/mod.py", "sibling.NOT_A_CONSTANT"),
        ("engine/scout/sub/mod.py", "obj.attr.NAME"),
        ("engine/scout/sub/mod.py", "n"),
    }
    assert result.files("SCOUT_CROSS") == {"engine/scout/sub/mod.py", "engine/scout/consts.py"}


def test_a_loop_name_resolves_only_inside_its_loop(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "templates/scripts/tool.py",
        """
        import os
        from . import nothing
        for k in ("A_ONE", "A_TWO"):
            print(k)
        os.environ.get(k)
        [os.environ.get(n) for n in frozenset({"SCOUT_SET_LOOP"})]
        {n: os.environ[n] for n in ["SCOUT_DICT_LOOP"]}
        """,
    )
    result = ref.scan(tmp_path)
    assert "A_ONE" not in result.reads
    assert {"SCOUT_SET_LOOP", "SCOUT_DICT_LOOP"} <= set(result.reads)
    assert result.unresolved == {("templates/scripts/tool.py", "k")}


def test_names_built_from_a_prefix_are_reported(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "scripts/build.py",
        """
        def f(key):
            a = f"SCOUT_{key}"
            b = "SCOUT_NOTIFY_" + key
            c = f"echo ${{SCOUT_{key}}}"
            d = f"{key}SCOUT_X"
            e = "SCOUT_FULL" + key
        """,
    )
    result = ref.scan(tmp_path)
    assert result.prefixes == {
        ("scripts/build.py", "SCOUT_"),
        ("scripts/build.py", "SCOUT_NOTIFY_"),
        ("scripts/build.py", "SCOUT_FULL"),
    }


def test_shell_reads_unassigned_and_defaulted_names_only() -> None:
    reads, passed = ref.shell_names(
        textwrap.dedent(
            """
            # a comment naming $SCOUT_IN_COMMENT
            echo "$SCOUT_FROM_ENV ${SCOUT_BRACED} ${#SCOUT_LENGTH}"
            SCOUT_LOCAL=1
            echo "$SCOUT_LOCAL"
            SCOUT_OVERRIDE="${SCOUT_OVERRIDE:-30}"
            : "${SCOUT_ASSIGN_DEFAULT:=5}"
            SCOUT_EMPTY_DEFAULT=""
            echo "${SCOUT_EMPTY_DEFAULT:-}"
            for SCOUT_ITEM in a b; do echo "$SCOUT_ITEM"; done
            read -r SCOUT_LINE < file; echo "$SCOUT_LINE"
            SCOUT_PASSED="a b" SCOUT_ALSO=$(date +%s) some-command
            SCOUT_SUB="$(printf '%s' "x y")"
            SCOUT_CHAIN=1 SCOUT_CHAIN2=2
            export SCOUT_EXPORTED SCOUT_EXPORTED_SET=1
            SCOUT_AFTER_EXPORT=1
            export -n PATH _SCOUT_PRIVATE=1
            [ -n "$x" ] && SCOUT_AFTER_AND=1; echo "$SCOUT_AFTER_AND"
            SCOUT_ESCAPED=a\\ b; echo "$SCOUT_ESCAPED $SCOUT_SUB $SCOUT_CHAIN $SCOUT_CHAIN2"
            SCOUT_QUOTED='a b' SCOUT_GROUP=$(echo 'x)' "y)" "a\\"b" $(z) ${w} (v) \\) ) run-it
            SCOUT_IN_GROUP="${x:-"$(echo "}")"}"; echo "$SCOUT_IN_GROUP"
            python3 - <<'PY'
            import os
            os.environ.get("SCOUT_IN_PYTHON")
            PY
            """
        )
    )
    assert reads == {
        "SCOUT_FROM_ENV",
        "SCOUT_BRACED",
        "SCOUT_LENGTH",
        "SCOUT_OVERRIDE",
        "SCOUT_ASSIGN_DEFAULT",
        "SCOUT_IN_PYTHON",
    }
    assert passed == {
        "SCOUT_PASSED",
        "SCOUT_ALSO",
        "SCOUT_EXPORTED",
        "SCOUT_EXPORTED_SET",
        "SCOUT_QUOTED",
        "SCOUT_GROUP",
    }


def test_an_unclosed_quote_ends_the_word_at_the_end_of_the_text() -> None:
    assert ref.shell_names("SCOUT_OPEN='abc\n") == (set(), set())
    assert ref.shell_names('SCOUT_OPEN2="abc\\\n') == (set(), set())
    assert ref.shell_names("SCOUT_OPEN3=$(abc 'x") == (set(), set())


def test_shell_files_hooks_json_and_prompts_are_scanned(tmp_path: Path) -> None:
    _write(tmp_path, "templates/scripts/a.sh.tmpl", 'echo "$SCOUT_TEMPLATE"\nexport SCOUT_HANDED=1\n')
    _write(tmp_path, "engine/bin/scoutctl", 'exec "$SCOUT_SHIM"\n')
    _write(tmp_path, "phases/core/x.md", "Run `ls $SCOUT_PROMPT`; SCOUT_BARE is prose.\n")
    hooks = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": '[ -n "$SCOUT_HOOK" ]'}]}]}}
    _write(tmp_path, "hooks/hooks.json", json.dumps(hooks))
    result = ref.scan(tmp_path)
    assert result.reads["SCOUT_TEMPLATE"] == {"templates/scripts/a.sh.tmpl"}
    assert result.mentions["SCOUT_HANDED"] == {"templates/scripts/a.sh.tmpl"}
    assert result.reads["SCOUT_SHIM"] == {"engine/bin/scoutctl"}
    assert result.reads["SCOUT_PROMPT"] == {"phases/core/x.md"}
    assert result.reads["SCOUT_HOOK"] == {"hooks/hooks.json"}
    assert "SCOUT_BARE" not in result.names()


def test_an_explained_dynamic_read_reads_the_names_it_can_be(tmp_path: Path) -> None:
    ((path, expr), dynamic), *_ = reg.DYNAMIC_READS.items()
    _write(tmp_path, path, f"import os\nos.environ.get({expr})\n")
    result = ref.scan(tmp_path)
    assert (path, expr) in result.unresolved
    for name in dynamic.names:
        assert path in result.reads[name]


# --- the command --------------------------------------------------------------------------------------------


def test_main_writes_then_checks_the_page(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    page = tmp_path / "out" / "environment.md"
    assert ref.main(["--check", "--page", str(page)]) == 1
    assert "out of date" in capsys.readouterr().err
    assert ref.main(["--page", str(page)]) == 0
    assert page.read_text(encoding="utf-8") == ref.render()
    assert ref.main(["--check", "--page", str(page)]) == 0
    page.write_text("stale\n", encoding="utf-8")
    assert ref.main(["--check", "--page", str(page)]) == 1


def test_main_where_lists_the_files(
    tree: ref.Scan, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ref, "scan", lambda: tree)
    assert ref.main(["--where", "SCOUT_DATA_DIR"]) == 0
    out = capsys.readouterr().out
    assert "reads\tengine/scout/paths.py" in out
    assert ref.main(["--where", "SCOUT_NO_SUCH_VARIABLE"]) == 1
    assert "no file under plugin/ names it" in capsys.readouterr().err


def test_where_marks_names_that_are_only_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = ref.Scan()
    fake.mentions["SCOUT_X"].add("a.py")
    fake.reads["SCOUT_X"].add("b.sh")
    monkeypatch.setattr(ref, "scan", lambda: fake)
    assert ref.main(["--where", "SCOUT_X"]) == 0
    assert capsys.readouterr().out.splitlines() == ["names\ta.py", "reads\tb.sh"]


def test_render_escapes_table_cells(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reg, "REGISTRY", (reg.EnvVar("SCOUT_X", "a | b", "`1`", ("user",), ("a.py", "b.py")),))
    monkeypatch.setattr(reg, "DYNAMIC_PREFIXES", {("c.py", "SCOUT_NOTIFY_"): "the notify fields"})
    page = ref.render()
    assert "| `SCOUT_X` | user | `1` | a \\| b | `a.py`<br>`b.py` |" in page
    assert "| `c.py` | `SCOUT_NOTIFY_…` | the notify fields |" in page
