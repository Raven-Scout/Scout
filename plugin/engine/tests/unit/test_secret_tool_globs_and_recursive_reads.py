"""kb-read-gate: a Grep or Glob whose path and filter can reach one of Scout's secrets, and a recursive read whose
root holds them, are secret reads.

Follow-ups to the glob judging of Bash reads (:func:`scout.kb.hook_paths.secret_glob`):

- The Grep and Glob tools' filter was judged by its spelling (``"scout-secrets" in glob``), so ``Glob
  ~/.scout-secr*/**`` or ``Glob **/token`` from ``~`` listed the secrets and ``Grep`` from ``~`` with no filter, or
  a filter like ``*.py``, searched them. The search's path joined with its filter is now matched, as a pattern in
  the shell's terms, against every secrets path.
- A Bash read that reads file contents below a folder (``grep -r``, ``rg``, ``ag``, ``ack``, ``ugrep``, ``diff
  -r``, ``find -exec``, ``fd -x``), and a read that takes in every file below a root (an archiver's input, the
  folders an ``xargs`` reader is fed from, an unknown program's operands), was judged only by the paths it spells,
  so ``grep -r x ~`` read the secrets. A root that holds a secrets folder is now a secret read. A read inside the
  vault or a repository holds none, and listing names (``ls``, ``find`` without ``-exec``, ``tree``, ``du``, ``rg
  --files``) isn't a read of what the files hold.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import hook_paths, raw_read

RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}
BROKER = hook_paths.BROKER_ENV


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / ".claude" / "plugins").mkdir(parents=True)
    (h / ".local" / "state" / "scout").mkdir(parents=True)
    (h / "repo" / "src").mkdir(parents=True)
    (h / "repo" / "src" / "a.py").write_text("x = 1\n")
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "CLAUDE_CONFIG_DIR", "SCOUT_SECRETS_DIR", BROKER):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", ())
    monkeypatch.setattr(hook_paths, "_ROOTS_CACHE", {})
    return h.resolve()


@pytest.fixture
def secrets(home: Path) -> Path:
    s = home / ".scout-secrets"
    s.mkdir()
    (s / "anthropic-api-key").write_text("k\n")
    (s / "telegram-bot-token").write_text("t\n")
    return s


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base").mkdir(parents=True)
    (v / "notes").mkdir()
    (v / "notes" / "a.md").write_text("a\n")
    (v / ".git" / "hooks").mkdir(parents=True)
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v.resolve()


def _env(**extra: str) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    return {**base, **RUN, **extra}


def _call(vault: Path, tool: str, tool_input: dict[str, str], **extra: str):
    body = {"tool_name": tool, "tool_input": tool_input, "cwd": str(vault), "session_id": "s1"}
    return gate.run(stdin=io.StringIO(json.dumps(body)), env=_env(**extra))


def _bash(vault: Path, command: str, **extra: str):
    return _call(vault, "Bash", {"command": command}, **extra)


def _denied(out) -> str:
    assert out is not None, "expected a deny"
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny"
    return spec["permissionDecisionReason"]


# ----- the Glob and Grep tools ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tool_input",
    [
        {"pattern": "~/.scout-secr*/**"},  # absolute, nothing on disk needed
        {"pattern": "~/.scout-secr*/new-key"},
        {"pattern": "~/.scout-secr[^x]ts/*"},  # the shell's "not x"
        {"pattern": "~/.SCOUT-SECRETS/*"},  # a case-insensitive disk
        {"pattern": "**/token", "path": "~"},  # any folder below, dot folders too
        {"pattern": "**/*", "path": "~"},
        {"pattern": "*/anthropic-api-key", "path": "~"},
        {"pattern": ".scout-secr*/*", "path": "~"},
        {"pattern": "{x,.scout-secrets}/*", "path": "~"},  # Claude Code's Glob expands braces
        {"pattern": "**/.scout-secrets/*", "path": "~"},
        {"pattern": "*.md", "path": "~"},  # a name with no folder: any depth
        {"pattern": "**/*", "path": "/"},
    ],
)
def test_a_glob_that_can_list_a_secret_is_denied(vault: Path, secrets: Path, tool_input: dict[str, str]) -> None:
    assert "Scout's secrets" in _denied(_call(vault, "Glob", tool_input)), tool_input


@pytest.mark.parametrize(
    "tool_input",
    [
        {"pattern": "x", "path": "~"},  # no filter: every file below
        {"pattern": "x", "path": "/"},
        {"pattern": "x", "path": "~", "glob": "*.py"},  # a secret's name is any name
        {"pattern": "x", "path": "~", "glob": "**/token"},
        {"pattern": "x", "path": "~", "glob": ".scout-secr*"},  # the folder, then all it holds
        {"pattern": "x", "path": "~", "glob": ".scout-secr?ts/*"},
        {"pattern": "x", "path": "~", "glob": "!*.md"},  # only exclusions: everything else is searched
        {"pattern": "x", "path": "~", "glob": "repo/** .scout-secrets/*"},  # several filters
        {"pattern": "x", "path": "~", "glob": "*.{py,ts}"},
        {"pattern": "x", "path": "~", "type": "py"},  # a type doesn't bound it here
        {"pattern": "x", "glob": "~/.scout-secr*/*"},  # an absolute filter
        {"pattern": "x", "path": "~/.scout-secrets"},  # the folder itself, as before
    ],
)
def test_a_grep_that_can_search_a_secret_is_denied(vault: Path, secrets: Path, tool_input: dict[str, str]) -> None:
    assert "Scout's secrets" in _denied(_call(vault, "Grep", tool_input)), tool_input


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Glob", {"pattern": "**/*.py", "path": "~/repo"}),
        ("Glob", {"pattern": "repo/**/*.py", "path": "~"}),  # a filter with a folder is anchored at the path
        ("Glob", {"pattern": "*.md", "path": "notes"}),
        ("Glob", {"pattern": "~/repo/**"}),
        ("Glob", {"pattern": "~/.scout-secrets/telegram-bot-token"}),  # the Telegram two are a run's
        ("Glob", {"pattern": "~/.scout-secr*/telegram-chat-id"}),
        ("Grep", {"pattern": "x", "path": "~/repo"}),
        ("Grep", {"pattern": "x", "path": "~", "glob": "repo/**"}),
        ("Grep", {"pattern": "x", "path": "~", "glob": "repo/src/*.py"}),
        ("Grep", {"pattern": "scout-secrets", "path": "~/repo"}),  # a regex, not a path
        ("Grep", {"pattern": "x", "path": "notes"}),
        ("Grep", {"pattern": "x", "path": "~/.scout-secrets/telegram-bot-token"}),
    ],
)
def test_a_search_that_stays_clear_of_the_secrets_is_allowed(
    vault: Path, secrets: Path, tool: str, tool_input: dict[str, str]
) -> None:
    assert _call(vault, tool, tool_input) is None, (tool, tool_input)


def test_a_search_above_a_secrets_dir_elsewhere_is_denied(vault: Path, tmp_path: Path, home: Path) -> None:
    store = tmp_path / "opt" / "secret-store"
    store.mkdir(parents=True)
    (store / "key").write_text("k\n")
    extra = {"SCOUT_SECRETS_DIR": str(store)}
    assert "Scout's secrets" in _denied(_call(vault, "Grep", {"pattern": "x", "path": str(tmp_path / "opt")}, **extra))
    assert "Scout's secrets" in _denied(
        _call(vault, "Glob", {"pattern": "*/key", "path": str(tmp_path / "opt")}, **extra)
    )
    assert "Scout's secrets" in _denied(_bash(vault, f"grep -r x {tmp_path / 'opt'}", **extra))
    assert _call(vault, "Grep", {"pattern": "x", "path": "~/repo"}, **extra) is None


def test_a_search_through_a_link_to_home_is_denied(vault: Path, secrets: Path, tmp_path: Path, home: Path) -> None:
    link = tmp_path / "elsewhere"
    link.symlink_to(home)
    assert "Scout's secrets" in _denied(_call(vault, "Grep", {"pattern": "x", "path": str(link)}))
    assert "Scout's secrets" in _denied(_call(vault, "Glob", {"pattern": "**/*", "path": str(link)}))
    assert "Scout's secrets" in _denied(_bash(vault, f"rg x {link}"))


# ----- recursive Bash reads -----------------------------------------------------------------------------------


RECURSIVE_SECRET_READS = (
    "grep -r x ~",
    "grep -rn TODO ~",
    "grep -R x $HOME",
    "grep -d recurse x ~",
    "grep -r x /",
    "grep -r x ..",  # the vault's parent holds HOME here
    "grep -r x {up}/*",  # the shell's `*` names HOME
    "grep -r x ~/.*",  # a dot glob names the secrets folder
    "cd ~ && grep -r x .",
    "cd ~ && rg x",  # no path: the folder it runs in
    "cd ~; grep -r x",
    "rg x ~",
    "rg -l x ~",
    "rg -uuu x /",
    "ag x ~",
    "ack x ~",
    "ugrep x ~",
    "diff -r ~ notes",
    "find ~ -type f -exec cat {{}} +",
    "find ~ -type f -exec grep -l x {{}} \\;",
    "fd . ~ -x cat",
    "find ~ -type f | xargs cat",
    "find ~ -type f -print0 | xargs -0 grep x",
    "tar -czf out.tgz ~",
    "zip -qr out.zip ~",
    "cp -R ~ copy",  # a recursive copy reads what it copies
    "rsync -a ~/ copy/",
    "cd ~ && echo hi | grep -r h",  # grep -r given no path searches the folder, piped stdin or not
    "cd ~ && echo hi | ugrep -r h",
)


@pytest.mark.parametrize("command", RECURSIVE_SECRET_READS)
def test_a_recursive_read_of_a_folder_holding_the_secrets_is_denied(
    vault: Path, secrets: Path, home: Path, command: str
) -> None:
    command = command.format(up=home.parent)
    assert "Scout's secrets" in _denied(_bash(vault, command)), command


@pytest.mark.parametrize(
    "command",
    [
        "grep -r x notes",
        "cd notes && grep -rn x .",
        "cd notes && rg x",
        "rg x notes",
        "cp -R notes copy",
        "grep -r x ~/repo",
        "rg -n TODO ~/repo/src",
        "ag x ~/repo",
        "find ~/repo -type f -exec cat {} +",
        "grep -r x ~/repo/*",  # `*` names no dot folder (`~/*` takes in ~/Library, the keychains: #1011)
        "ls ~",
        "ls -la ~",
        "find ~ -maxdepth 1 -name '*.md'",  # names only
        "rg --files ~",
        "tree -L 1 ~",
        "du -sh ~",
        "grep x ~/.scout-secrets/telegram-bot-token",
        "grep -r x ~/.scout-secrets/telegram-chat-id",
        "cat notes/a.md | grep x",
        # A search given no path reads a stdin it is handed, not the folder it runs in (review of #865, N1).
        "cd ~ && echo hi | grep h",  # the shell snapshot's ugrep too
        "cd ~ && ps aux | rg scout",
        "cd ~ && ag x < /dev/null",
        "cd ~ && rg x <<< hi",
        "cd ~ && rg x <<EOF\nhi\nEOF",
        "cd ~ && echo hi | ack x",
    ],
)
def test_a_recursive_read_that_holds_no_secret_is_allowed(vault: Path, secrets: Path, command: str) -> None:
    assert _bash(vault, command) is None, command


def test_the_deny_says_to_search_a_narrower_folder(vault: Path, secrets: Path) -> None:
    reason = _denied(_bash(vault, "grep -r x ~"))
    assert "narrower folder" in reason


@pytest.mark.parametrize(
    ("command", "content"),
    [
        ("grep -r x d", True),
        ("grep x d", False),
        ("rg x d", True),
        ("rg --files d", False),
        ("ag x d", True),
        ("ag -g x d", False),
        ("ack x d", True),
        ("ack -f d", False),
        ("ugrep x d", True),
        ("diff -r a b", True),
        ("diff a b", False),
        ("find d -name x", False),
        ("find d -exec cat {} +", True),
        ("fd x d", False),
        ("fd x d -x cat", True),
        ("ls -R d", False),
        ("tree d", False),
        ("du d", False),
    ],
)
def test_which_readers_read_contents_below_a_folder(command: str, content: bool) -> None:
    name, *args = command.split()
    assert raw_read.reads_contents_below(name, args) is content, command


# ----- the shell prefilter sends every one of them to the gate ------------------------------------------------


def test_every_denied_recursive_read_reaches_python_past_the_prefilter(home: Path) -> None:
    """The prefilter's program rules (rg, find, grep -r, diff -r, tar, zip …) or its path rules (`~`, `/`, `$`, a
    glob) send each of them to the gate, so `grep -r x ..` is judged though it spells no path."""
    from tests.unit.test_hook_prefilter_differential import _matching_lines, _new_pattern

    values = ['"command": ' + json.dumps(c.format(up=home.parent)) for c in RECURSIVE_SECRET_READS]
    matched = _matching_lines(_new_pattern(), values)
    assert [c for n, c in enumerate(RECURSIVE_SECRET_READS, 1) if n not in matched] == []
