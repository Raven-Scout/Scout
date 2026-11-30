"""kb-read-gate: a globbed path that could name one of Scout's secrets is a secret read, and an extract or ditto
into a folder that is or holds a protected path is denied.

A Bash read of a secret was judged by its literal spelling and by the glob's matches on disk (security re-check of
#831, round 2). A glob whose wildcards sit in or above the secrets folder (``cat ~/.scout-secr*/new-key``) matched
nothing on disk when the file wasn't there yet, and Python's glob reads ``[^x]`` as ``^`` or ``x`` where the shell
reads "not x", so ``cat ~/.scout-secr[^x]ts/key`` matched nothing either. Either spelling read the secret once the
shell expanded it. A glob is now also matched, as a pattern, against every secrets path
(:func:`scout.kb.hook_paths.secret_glob`). The kernel sandbox profile already denied these reads; this is the hook
layer, for runs with the sandbox off or in conflict mode.

The extract half re-checks #842's copy and extract judging against the paths the re-check named.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import hook_paths

RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / ".claude" / "plugins").mkdir(parents=True)
    (h / ".local" / "state" / "scout").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "CLAUDE_CONFIG_DIR", "SCOUT_SECRETS_DIR", BROKER):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", ())
    monkeypatch.setattr(hook_paths, "_ROOTS_CACHE", {})
    return h.resolve()


BROKER = hook_paths.BROKER_ENV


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


def _bash(vault: Path, command: str, **extra: str):
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(vault), "session_id": "s1"}
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    return gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN, **extra})


def _denied(out) -> str:
    assert out is not None, "expected a deny"
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny"
    return spec["permissionDecisionReason"]


# ----- globbed secret reads ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "cat ~/.scout-secr*/new-key",  # nothing on disk to match yet
        "cat ~/.scout-secr?ts/new-key",
        "cat ~/.scout-secre[a-z]s/new-key",
        "cat ~/.scout-secr[^x]ts/anthropic-api-key",  # the shell's "not x"; Python's glob reads `^` or `x`
        "cat ~/.scout-secr[!x]ts/new-key",
        "cat ~/.SCOUT-SECR*/new-key",  # the disk ignores case
        "cat ~/.*/new-key",
        "cat ~/.scout-secr*",  # the folder itself, as its literal spelling is
        "setopt globdots; cat ~/*/new-key",  # a wildcard may match a leading dot now
        "setopt GLOB_DOTS && cat ~/**/new-key",
        "shopt -s dotglob; cat ~/*/new-key",
        "cat ~/*/new-key(D)",
        "head -c 99 ~/.scout-secr*/new-key",
        "cat < ~/.scout-secr*/new-key",
        "cd ~ && cat .scout-secr*/new-key",
        "cat ~/.scout-secr*/telegram-bot-tok*",  # a wildcard below the folder may name any secret
    ],
)
def test_a_glob_that_could_name_a_secret_is_denied(vault: Path, home: Path, command: str) -> None:
    assert "Scout's secrets" in _denied(_bash(vault, command)), command


def test_a_glob_reaching_a_secret_through_a_link_is_denied(vault: Path, home: Path, tmp_path: Path) -> None:
    link = tmp_path / "lnk"
    link.symlink_to(home)
    assert "Scout's secrets" in _denied(_bash(vault, f"cat {link}/.scout-secr*/new-key"))


def test_the_secrets_dir_variable_is_judged_as_a_pattern(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "keys"
    monkeypatch.setenv("SCOUT_SECRETS_DIR", str(custom))
    assert "Scout's secrets" in _denied(_bash(vault, f"cat {tmp_path}/ke*/new-key"))


def test_a_present_secret_matched_by_a_shell_only_bracket_is_denied(vault: Path, secrets: Path) -> None:
    assert "Scout's secrets" in _denied(_bash(vault, "cat ~/.scout-secr[^x]ts/anthropic-api-key"))


def test_with_the_broker_the_telegram_token_glob_is_denied_too(vault: Path, secrets: Path) -> None:
    _denied(_bash(vault, "cat ~/.scout-secr*/telegram-bot-token", **{BROKER: "1"}))


@pytest.mark.parametrize(
    "command",
    [
        "cat ~/.scout-secr*/telegram-bot-token",  # a run's to read without its broker, spelled whole below the folder
        "cat ~/'.scout-secr*'/new-key",  # quoted: a folder named `.scout-secr*`, not a glob
        "cat notes/*.md",
        "cat ~/.claude/plugins/*.json",
        "cat /tmp/*.log",
        "ls ~/.scout-secr*/",  # lists names only
        "cat ~/*/new-key",  # a wildcard doesn't match a leading dot
        "cat ~/**/new-key",  # nor does `**` go into a dot folder
    ],
)
def test_a_glob_that_cant_name_a_secret_passes(vault: Path, secrets: Path, command: str) -> None:
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize(
    ("pattern", "dots", "expected"),
    [
        ("~/.scout-secr*/x", False, True),
        ("~/.scout-secr*", False, True),  # the folder, as its literal spelling is
        ("~/.scout-secr*/telegram-chat-id", False, False),
        ("~/.scout-secr*/telegram-chat-i?", False, True),
        ("~/.scout-secr[^x]ts/x", False, True),
        ("~/.scout-secr[^e]ts/x", False, False),
        ("~/.scout-secr[[:lower:]]ts/x", False, True),
        ("~/.scout-secr[[:upper:]]ts/x", False, True),  # the disk ignores case
        ("~/.scout-secr\\*/x", False, False),  # escaped: a folder named `.scout-secr*`
        ("~/.scout-secret?", False, True),  # the folder itself
        ("~/.scout-secre?", False, False),  # one character: `.scout-secrets` has two more
        ("~/.scout-secrets?/x", False, False),
        ("~/.*/x", False, True),
        ("~/*", False, False),  # no leading dot without GLOB_DOTS
        ("~/*/x", False, False),
        ("~/**/x", False, False),
        ("~/*", True, True),
        ("~/*/x", True, True),
        ("~/**/x", True, True),
        ("~/.^x/y", False, True),  # extendedglob syntax the gate doesn't model: any name
        ("~/^x/y", True, True),
        ("~/^x/y", False, False),  # but no leading dot, as for any wildcard
        ("~/notes/*", True, False),
        ("/tmp/*", True, False),
        ("~/.scout-secrets/x", False, False),  # no wildcard: the literal judge's
        ("~/.scout-secr*/../x", False, False),  # `..` takes the wildcard away: x in the home
    ],
)
def test_secret_glob(home: Path, pattern: str, dots: bool, expected: bool) -> None:
    found = hook_paths.secret_glob(hook_paths._expand(pattern, os.environ), os.environ, dots=dots)
    assert (found == hook_paths.SECRETS) is expected, pattern


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("setopt globdots", True),
        ("setopt NO_GLOB_DOTS", True),  # judged as on: the gate doesn't track option order
        ("shopt -s dotglob", True),
        ("GLOBIGNORE=x", True),
        ("cat *(D)", True),
        ("cat *(.D)", True),
        ("cat notes/*.md", False),
        ("echo $(date)", False),
        ("cat ~/.scout-secr*/x", False),
    ],
)
def test_dot_globbing(command: str, expected: bool) -> None:
    assert hook_paths.dot_globbing(command) is expected


# ----- extracting into protected paths (#842's copy/extract judging) -----------------------------------------

# The re-check's paths that exist on main: Claude Code's settings folder, a repository's hooks folder and the owner
# state folder (~/.local/state/scout, which holds the owner stores). The Lab's weights cache is #831's and is
# judged the same way once it lands (a protected tree, so an extract into it or a folder holding it is denied).
EXTRACT_FORMS = (
    "tar -x -C {D} -f /tmp/a.tar",
    "tar -xf /tmp/a.tar -C {D}",
    "bsdtar -x -f /tmp/a.tar -C {D}",
    "ditto /tmp/src {D}",
    "ditto -x -k /tmp/a.zip {D}",
    "cd {D} && tar -xf /tmp/a.tar",
)
EXTRACT_TARGETS = (
    "~/.claude",
    "~/.claude/",
    "{vault}/.git/hooks",
    "~/.local/state/scout",
    "~/.local/state",
    "~/.local",
)


@pytest.mark.parametrize("form", EXTRACT_FORMS)
@pytest.mark.parametrize("target", EXTRACT_TARGETS)
def test_an_extract_into_a_protected_folder_is_denied(vault: Path, home: Path, form: str, target: str) -> None:
    command = form.format(D=target.format(vault=vault))
    _denied(_bash(vault, command))


@pytest.mark.parametrize("form", EXTRACT_FORMS)
def test_an_extract_into_an_owner_store_is_denied(vault: Path, home: Path, form: str) -> None:
    for name in hook_paths.OWNER_STATE_NAMES:
        command = form.format(D=f"~/.local/state/scout/{name}")
        _denied(_bash(vault, command))


@pytest.mark.parametrize("form", EXTRACT_FORMS)
def test_an_extract_into_an_ordinary_folder_passes(vault: Path, tmp_path: Path, form: str) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    assert _bash(vault, form.format(D=scratch)) is None
