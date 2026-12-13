"""The one vault resolver (#946): ``paths.resolve_vault`` and ``paths.default_vault``.

Each precedence step on tmp dirs, the callers that now go through it, and a guard that fails when a second
hard-coded ``~/Scout`` fallback appears anywhere in the engine package.
"""

from __future__ import annotations

import ast
import importlib
import re
import shlex
from pathlib import Path

import pytest

from scout import paths
from scout.scripts.engine_pointer import EnginePointer, pointer_path, write_pointer

ENGINE = Path(paths.__file__).resolve().parent


def _vault(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    (p / paths.VAULT_MARKER).write_text("plugin: {}\n", encoding="utf-8")
    return p


def _pointer(home: Path, vault: str) -> None:
    write_pointer(
        EnginePointer(
            version="0.0.0",
            engine_root="/e",
            python="/e/python",
            scoutctl="/e/scoutctl",
            vault=vault,
            managed_by="dev",
            written_at="2026-01-01T00:00:00Z",
        ),
        home=home,
    )


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    home = tmp_path / "home"
    home.mkdir()
    return {
        "home": home,
        "explicit": tmp_path / "explicit",
        "env": _vault(tmp_path / "env-vault"),
        "cwd": _vault(tmp_path / "cwd-vault"),
        "pointed": _vault(tmp_path / "pointed"),
        "elsewhere": tmp_path / "elsewhere",
    }


# ----- precedence ---------------------------------------------------------------------------------------------------


def test_default_vault_is_scout_under_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert paths.default_vault(tmp_path) == tmp_path / "Scout"
    assert paths.default_vault(str(tmp_path)) == tmp_path / "Scout"
    monkeypatch.setenv("HOME", str(tmp_path / "h"))
    assert paths.default_vault() == tmp_path / "h" / "Scout"


def test_explicit_wins_over_everything(world: dict[str, Path]) -> None:
    _pointer(world["home"], str(world["pointed"]))
    env = {"SCOUT_DATA_DIR": str(world["env"])}
    got = paths.resolve_vault(world["explicit"], env=env, cwd=world["cwd"], pointer=True, home=world["home"])
    assert (got.value, got.source, got.raw) == (world["explicit"], "explicit", str(world["explicit"]))


def test_env_wins_over_cwd_pointer_and_default(world: dict[str, Path]) -> None:
    _pointer(world["home"], str(world["pointed"]))
    raw = str(world["env"]) + "/"
    got = paths.resolve_vault(env={"SCOUT_DATA_DIR": raw}, cwd=world["cwd"], pointer=True, home=world["home"])
    assert (got.value, got.source, got.raw) == (world["env"], "env", raw)


def test_an_empty_env_value_is_no_value(world: dict[str, Path]) -> None:
    got = paths.resolve_vault(env={"SCOUT_DATA_DIR": ""}, cwd=world["cwd"] / "sub", home=world["home"])
    assert got.source == "cwd"


def test_cwd_walks_up_to_the_vault_around_it(world: dict[str, Path]) -> None:
    deep = world["cwd"] / "knowledge-base" / "projects"
    deep.mkdir(parents=True)
    got = paths.resolve_vault(env={}, cwd=deep, pointer=True, home=world["home"])
    assert (got.value, got.source) == (world["cwd"].resolve(), "cwd")


def test_cwd_defaults_to_the_process_cwd(world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(world["cwd"])
    assert paths.resolve_vault(env={}, home=world["home"]).source == "cwd"
    monkeypatch.setattr(paths, "_cwd", lambda: None)  # a deleted working directory
    assert paths.resolve_vault(env={}, home=world["home"]).source == "default"


def test_walk_up_false_never_reads_the_cwd(world: dict[str, Path]) -> None:
    got = paths.resolve_vault(env={}, cwd=world["cwd"], walk_up=False, home=world["home"])
    assert (got.value, got.source) == (world["home"] / "Scout", "default")


def test_pointer_is_used_only_when_asked(world: dict[str, Path]) -> None:
    _pointer(world["home"], str(world["pointed"]))
    out = paths.resolve_vault(env={}, cwd=world["elsewhere"], home=world["home"])
    assert out.source == "default"
    got = paths.resolve_vault(env={}, cwd=world["elsewhere"], pointer=True, home=world["home"])
    assert (got.value, got.source, got.raw) == (world["pointed"], "pointer", str(world["pointed"]))


@pytest.mark.parametrize("body", ["{not json", '{"schema_version": 99}'])
def test_an_unreadable_pointer_counts_as_none(world: dict[str, Path], body: str) -> None:
    pointer_path(world["home"]).parent.mkdir(parents=True)
    pointer_path(world["home"]).write_text(body, encoding="utf-8")
    got = paths.resolve_vault(env={}, walk_up=False, pointer=True, home=world["home"])
    assert (got.value, got.source) == (world["home"] / "Scout", "default")


def test_a_pointer_without_a_vault_counts_as_none(world: dict[str, Path]) -> None:
    _pointer(world["home"], "")
    assert paths.resolve_vault(env={}, walk_up=False, pointer=True, home=world["home"]).source == "default"


def test_a_given_home_never_asks_for_the_real_one(world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    def no_home() -> Path:
        raise RuntimeError("no home")

    monkeypatch.setattr(Path, "home", staticmethod(no_home))
    got = paths.resolve_vault(env={}, walk_up=False, pointer=True, home=world["home"])
    assert (got.value, got.source) == (world["home"] / "Scout", "default")
    with pytest.raises(RuntimeError):
        paths.resolve_vault(env={}, walk_up=False, pointer=True)


def test_env_defaults_to_os_environ(world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(world["env"]))
    assert paths.resolve_vault(cwd=world["cwd"]).source == "env"


def test_data_dir_keeps_its_precedence(world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(world["home"]))
    monkeypatch.delenv("SCOUT_DATA_DIR", raising=False)
    _pointer(world["home"], str(world["pointed"]))  # data_dir never follows the pointer
    assert paths.data_dir(cwd=world["elsewhere"]) == (world["home"] / "Scout").resolve()
    assert paths.data_dir(cwd=world["cwd"]) == world["cwd"].resolve()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(world["env"]))
    assert paths.data_dir(cwd=world["cwd"]) == world["env"].resolve()
    assert paths.data_dir(world["explicit"], cwd=world["cwd"]) == world["explicit"].resolve()


# ----- callers -------------------------------------------------------------------------------------------------------


def test_installed_vault_follows_env_then_pointer_then_default(world: dict[str, Path]) -> None:
    from scout.changes.vault import installed_vault

    home = {"HOME": str(world["home"])}
    assert installed_vault(home) == (world["home"] / "Scout").resolve()
    _pointer(world["home"], str(world["pointed"]))
    assert installed_vault(home) == world["pointed"].resolve()
    assert installed_vault({**home, "SCOUT_DATA_DIR": str(world["env"])}) == world["env"].resolve()


def test_locate_vault_judges_what_the_resolver_picked(world: dict[str, Path]) -> None:
    from scout.kb.locate import locate_vault

    home = {"HOME": str(world["home"])}
    assert locate_vault(home, world["cwd"]).source == "none"  # never the cwd's vault
    _vault(world["home"] / "Scout")
    assert locate_vault(home, None).source == "default"
    _pointer(world["home"], str(world["pointed"]))
    assert locate_vault(home, None).vault == world["pointed"].resolve()
    loc = locate_vault({**home, "SCOUT_DATA_DIR": "relative/vault"}, None)
    assert loc.vault is None and "relative/vault" in loc.reason


def test_installers_default_to_the_default_vault(tmp_path: Path) -> None:
    from scout.scripts import install_heartbeat_plist, install_schedule_plist

    for mod in (install_heartbeat_plist, install_schedule_plist):
        target = mod.install_plist(home=tmp_path, agents_dir=tmp_path / "agents", force=True)
        assert str(tmp_path / "Scout") in target.read_text(encoding="utf-8")


def test_tui_spawns_in_the_resolved_vault(tmp_path: Path) -> None:
    from scout.tui.spawn_cmd import build_terminal_applescript

    folder = tmp_path / "my vault"
    _cmd, script = build_terminal_applescript(title="t", prompt="p", vault=folder)
    assert f"cd {shlex.quote(str(folder))} &&" in script and "~/Scout" not in script


def test_tui_spawn_defaults_to_data_dir(world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.tui.spawn_cmd import build_terminal_applescript

    monkeypatch.setenv("SCOUT_DATA_DIR", str(world["env"]))
    _cmd, script = build_terminal_applescript(title="t", prompt="p")
    assert str(world["env"].resolve()) in script


def test_tui_config_follows_scout_data_dir(world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    import scout.tui.config as tui_config

    monkeypatch.setenv("SCOUT_DATA_DIR", str(world["env"]))
    try:
        reloaded = importlib.reload(tui_config)
        assert reloaded.SCOUT_DIR == world["env"].resolve()
        assert reloaded.ACTION_ITEMS_DIR == world["env"].resolve() / "action-items"
    finally:
        monkeypatch.delenv("SCOUT_DATA_DIR")
        importlib.reload(tui_config)


# ----- the single-fallback guard -------------------------------------------------------------------------------------

# A hard-coded vault in a command string, not a path: (file, the string's start), with why, until it is fixed.
_KNOWN_COMMAND_STRINGS = {
    # The "Launch Claude" chip copies a command the owner pastes into a shell; the HTML has no vault to name.
    ("scout/action_items/render.py", 'cd ~/Scout && claude "Help me make progress on this action item: '),
}
_SCOUT = "Scout"
_NAME = "DEFAULT_DATA_DIR_NAME"
_HOME = r"(?:~|\$HOME|\$\{HOME\})/Scout"
# A path that is the default vault (``"~/Scout/..."``), or a shell command that goes there (``cd ~/Scout``). A message
# or help text that only mentions the default ("default: ~/Scout") is not a fallback.
_HOME_SCOUT = re.compile(rf"^{_HOME}(?:/|$)|\bcd\s+{_HOME}\b")
# The tail of a path built by string: ``f"{home}/Scout"``, ``expanduser("~") + "/Scout/x"``.
_SLASH_SCOUT = re.compile(r"^/Scout(?![\w.-])")
_PATH_CALLS = {"joinpath", "join", "Path", "PurePath", "PosixPath", "PurePosixPath"}


def _docstrings(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                out.add(id(first.value))
    return out


def _names_the_default(node: ast.AST) -> bool:
    """``"Scout"``, a path starting ``"Scout/"``, or ``DEFAULT_DATA_DIR_NAME``: a path segment that is the default."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and (node.value == _SCOUT or node.value.startswith(_SCOUT + "/"))
    if isinstance(node, ast.Name):
        return node.id == _NAME
    return isinstance(node, ast.Attribute) and node.attr == _NAME


def _allowed(rel: str, text: str, allow: set[tuple[str, str]]) -> bool:
    return any(rel == f and text.startswith(start) for f, start in allow)


def hard_coded_fallbacks(source: str, rel: str, allow: set[tuple[str, str]] = _KNOWN_COMMAND_STRINGS) -> list[str]:
    """Each place ``source`` spells the default vault itself, as ``rel:line: what``."""
    tree = ast.parse(source)
    docs = _docstrings(tree)
    skip: set[int] = set()
    if rel == "scout/paths.py":
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "default_vault":
                skip |= {id(n) for n in ast.walk(node)}
    hits: list[str] = []
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and _names_the_default(node.right):
            hits.append(f"{rel}:{line}: <path> / {ast.unparse(node.right)}")
        elif (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Add)
            and isinstance(node.right, ast.Constant)
            and isinstance(node.right.value, str)
            and _SLASH_SCOUT.search(node.right.value)
        ):
            hits.append(f"{rel}:{line}: <str> + {node.right.value!r}")
        elif isinstance(node, ast.Call) and isinstance(node.func, (ast.Attribute, ast.Name)):
            fname = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
            if fname in _PATH_CALLS and any(_names_the_default(a) for a in node.args):
                hits.append(f"{rel}:{line}: {fname}(..., {_SCOUT!r})")
        elif isinstance(node, ast.JoinedStr):
            for before, part in zip(node.values, node.values[1:], strict=False):
                if (
                    isinstance(before, ast.FormattedValue)
                    and isinstance(part, ast.Constant)
                    and isinstance(part.value, str)
                    and _SLASH_SCOUT.search(part.value)
                ):
                    hits.append(f"{rel}:{line}: f-string {{...}}{part.value[:40]!r}")
        elif isinstance(node, (ast.Name, ast.Attribute)) and _names_the_default(node) and rel != "scout/paths.py":
            hits.append(f"{rel}:{line}: {_NAME} outside scout.paths")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docs
            and _HOME_SCOUT.search(node.value.strip())
            and not _allowed(rel, node.value, allow)
        ):
            hits.append(f"{rel}:{line}: string {node.value[:60]!r}")
    return hits


def test_the_guard_catches_each_spelling() -> None:
    cases = {
        'v = Path.home() / "Scout"': 1,
        'v = Path.home() / "Scout/knowledge-base"': 1,
        "v = home / paths.DEFAULT_DATA_DIR_NAME": 2,  # the division and the name outside scout.paths
        'v = os.path.join(home, "Scout")': 1,
        'v = Path.home().joinpath("Scout")': 1,
        'v = Path(home, "Scout")': 1,
        'v = pathlib.PurePosixPath(home, "Scout/action-items")': 1,
        'v = Path("~/Scout").expanduser()': 1,
        'v = f"{home}/Scout"': 1,
        'v = f"{Path.home()}/Scout/knowledge-base"': 1,
        'v = os.path.expanduser("~") + "/Scout"': 1,
        'cmd = f"cd ~/Scout && {x}"': 1,
        'cmd = "cd $HOME/Scout/knowledge-base"': 1,
        'help = "Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."': 0,
        'def f():\n    """Writes to ~/Scout."""\n': 0,
        'name = "Scout"': 0,
        'repos = ("Scout", "scout-plugin")': 0,
        'v = f"{home}/Scouting"': 0,
        'v = base + "/Scout-app"': 0,
        'v = Path(home, "Scouts")': 0,
    }
    for source, n in cases.items():
        assert len(hard_coded_fallbacks(source, "scout/x.py")) == n, source


def test_the_allowlist_names_one_string_not_a_file() -> None:
    (rel, start), *_ = _KNOWN_COMMAND_STRINGS
    assert hard_coded_fallbacks(f"c = {start + 'x'!r}", rel) == []
    assert len(hard_coded_fallbacks('c = "cd ~/Scout && ls"', rel)) == 1  # another string in the same file


def test_default_vault_is_the_only_hard_coded_fallback() -> None:
    hits: list[str] = []
    files = sorted(ENGINE.rglob("*.py"))
    assert len(files) > 100
    for f in files:
        rel = f.relative_to(ENGINE.parent).as_posix()
        hits += hard_coded_fallbacks(f.read_text(encoding="utf-8"), rel)
    assert not hits, (
        "a hard-coded ~/Scout: resolve the vault with scout.paths.resolve_vault/default_vault\n" + "\n".join(hits)
    )


def test_the_allowlist_is_still_needed() -> None:
    for rel, start in _KNOWN_COMMAND_STRINGS:
        hits = hard_coded_fallbacks((ENGINE.parent / rel).read_text(encoding="utf-8"), rel, allow=set())
        assert any(start[:40] in h for h in hits), f"{rel} is fixed: drop it from the list"
