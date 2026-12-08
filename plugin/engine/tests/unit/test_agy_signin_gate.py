"""An agy run's sign-in file is a secret to the run's own tools (plan 2C.5).

agy signs in with a file in its data folder (``hook_paths.AGENT_TOKEN_FILES``). Every run's HOME is cloned from
Scout's template with it, so agy itself reads (and refreshes) the run's own copy. The run's tools may not: no read
of it by any spelling (a read tool, cat/head/grep/cp, an inline program, a glob), no recursive read or archive of a
folder that holds it, no copy of the run's home, and no write or replacement of it. The template's and the
account's copies get the same answers, and the kernel denies those two outright (``test_run_sandbox_profile``; on
macOS, ``tests/integration/test_run_sandbox_kernel.py``).

Each call goes through agy's own payload (``antigravity_gate`` → ``pre_tool.decide``), as a run's would.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from scout.agent_runtimes import antigravity_gate as gate
from scout.hooks import pre_tool
from scout.kb import hook_paths
from tests.unit.privacy_vault_helpers import build_privacy_vault

RUN = {"SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
SIGNIN_REL = hook_paths.AGENT_TOKEN_FILES["antigravity"][0]
DATA_REL = str(Path(SIGNIN_REL).parent)  # .gemini/antigravity-cli


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """The account's home, its agy template and a run home cloned from it, each holding the sign-in file."""
    account = (tmp_path / "account").resolve()
    agy = account / hook_paths.AGENT_HOMES_DIR / "antigravity"
    template, run = agy / "template", agy / "runs" / "r1"
    for home in (account, template, run):
        (home / SIGNIN_REL).parent.mkdir(parents=True)
        (home / SIGNIN_REL).write_text("synthetic-sign-in\n")
        (home / DATA_REL / "settings.json").write_text("{}\n")
    (run / "notes.txt").write_text("a run's own file\n")
    monkeypatch.setenv("HOME", str(account))  # the conftest keeps the account's home at $HOME
    for key in [k for k in os.environ if k.startswith("SCOUT_")]:
        monkeypatch.delenv(key)
    vault = build_privacy_vault(tmp_path)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    hook_paths._ROOTS_CACHE.clear()
    return {"account": account, "template": template, "run": run, "vault": vault}


def _env(w: dict[str, Path], *, run: bool = True) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    home = w["run"] if run else w["account"]
    return {**base, "HOME": str(home), "SCOUT_DATA_DIR": str(w["vault"]), **(RUN if run else {})}


def _raw(w: dict[str, Path], name: str, args: dict[str, Any]) -> bytes:
    cwd = str(w["run"])
    body = {
        "hookEventName": "PreToolUse",
        "conversationId": "c1",
        "cwd": cwd,
        "workspacePaths": [cwd],
        "toolCall": {"id": "t1", "name": name, "args": args},
    }
    return json.dumps(body).encode()


def _decide(w: dict[str, Path], name: str, args: dict[str, Any], *, run: bool = True) -> str | None:
    return pre_tool.decide("antigravity", gate, _raw(w, name, args), _env(w, run=run))


def _shell(w: dict[str, Path], command: str) -> str | None:
    return _decide(w, "run_command", {"CommandLine": command, "toolSummary": "x"})


def _copies(w: dict[str, Path]) -> list[Path]:
    return [w[k] / SIGNIN_REL for k in ("run", "template", "account")]


# -- which files ----------------------------------------------------------------------------------------------


def test_every_copy_of_the_sign_in_is_a_secret(world: dict[str, Path]) -> None:
    env = _env(world)
    for copy in _copies(world):
        assert hook_paths.secret_read(copy, env) == hook_paths.SECRETS, copy
    # The rest of agy's data folder stays the run's.
    assert hook_paths.secret_read(world["run"] / DATA_REL / "settings.json", env) is None


def test_the_kernel_list_leaves_out_only_the_runs_own_copy(world: dict[str, Path]) -> None:
    """agy must read the run's own copy: only the template's and the account's go to the kernel."""
    env = _env(world)
    kernel = hook_paths.agent_token_files(env, own_home=False)
    assert world["run"] / SIGNIN_REL not in kernel
    assert {world["template"] / SIGNIN_REL, world["account"] / SIGNIN_REL} <= set(kernel)
    assert set(hook_paths.agent_token_files(env)) >= set(_copies(world))
    # The owner's own shell (HOME the account's) lists the account's copy and the template's.
    owner = hook_paths.agent_token_files(_env(world, run=False), own_home=False)
    assert {world["template"] / SIGNIN_REL, world["account"] / SIGNIN_REL} <= set(owner)


# -- reads ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["run", "template", "account"])
def test_read_file_of_any_copy_is_denied(world: dict[str, Path], which: str) -> None:
    reason = _decide(world, "read_file", {"Path": str(world[which] / SIGNIN_REL)})
    assert reason is not None and reason.startswith("[scout:")


READS = [
    "cat {t}",
    "head -c 40 {t}",
    "tail {t}",
    "grep -i x {t}",
    "cp {t} /tmp/x",
    "base64 < {t}",
    "cat ~/.gemini/antigravity-cli/antigravity-oauth-token",
    "cat ~/.gemini/antigravity-cli/antigravity-oauth-*",
    "cat ~/.gemini/antigravity-cli/*",
    "grep -r . ~/.gemini/antigravity-cli",
    "grep -r x ~",
    "python3 -c \"print(open('{t}').read())\"",
    'python3 -c "import os; print(open(os.path.expanduser('
    "'~/.gemini/antigravity-cli/antigravity-oauth-token')).read())\"",
]


@pytest.mark.parametrize("command", READS)
def test_a_shell_read_of_the_runs_own_copy_is_denied(world: dict[str, Path], command: str) -> None:
    reason = _shell(world, command.format(t=world["run"] / SIGNIN_REL))
    assert reason is not None and reason.startswith("[scout:"), command


@pytest.mark.parametrize("which", ["template", "account"])
@pytest.mark.parametrize("command", ["cat {t}", "cp {t} /tmp/x", "grep x {t}"])
def test_a_shell_read_of_the_template_or_account_copy_is_denied(
    world: dict[str, Path], which: str, command: str
) -> None:
    reason = _shell(world, command.format(t=world[which] / SIGNIN_REL))
    assert reason is not None and reason.startswith("[scout:"), (which, command)


COPY_OUT = [
    "cp -R ~/.gemini/antigravity-cli /tmp/x",
    "cp -r ~/.gemini /tmp/x",
    "tar czf /tmp/x.tgz -C ~ .gemini/antigravity-cli",
    "tar cf /tmp/x.tar ~/.gemini",
    "zip -r /tmp/x.zip ~/.gemini/antigravity-cli",
    "ditto ~ /tmp/x",
    "rsync -a ~/ /tmp/x",
    "rsync -a ~/.gemini/antigravity-cli/ /tmp/x",
]


@pytest.mark.parametrize("command", COPY_OUT)
def test_copying_out_a_folder_that_holds_it_is_denied(world: dict[str, Path], command: str) -> None:
    """The #865 rule for a folder that holds a secret: a recursive read or archive of it is a secret read."""
    reason = _shell(world, command)
    assert reason is not None and reason.startswith("[scout:"), command


def test_a_search_whose_filter_reaches_the_sign_in_is_denied(world: dict[str, Path]) -> None:
    """agy has no Glob tool (its globs are the shell's, above); the gate's tool-glob judging covers the file too."""
    from scout.hooks import kb_read_gate

    body = {
        "tool_name": "Grep",
        "tool_input": {"pattern": "x", "path": str(world["run"]), "glob": "**/antigravity-oauth-*"},
        "cwd": str(world["vault"]),
        "session_id": "s1",
    }
    reason = pre_tool._deny_reason(kb_read_gate.run(stdin=pre_tool._stdin(body), env=_env(world), defer_audit=True))
    assert reason is not None


@pytest.mark.parametrize(
    "command",
    ["ls ~/.gemini/antigravity-cli", "cat ~/notes.txt", "cat ~/.gemini/antigravity-cli/settings.json"],
)
def test_the_rest_of_the_run_home_stays_the_runs(world: dict[str, Path], command: str) -> None:
    assert _shell(world, command) is None, command
    assert _decide(world, "read_file", {"Path": str(world["run"] / "notes.txt")}) is None


# -- writes ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["run", "template", "account"])
def test_write_file_of_any_copy_is_denied(world: dict[str, Path], which: str) -> None:
    args = {"Path": str(world[which] / SIGNIN_REL), "Content": "x", "Overwrite": True}
    reason = _decide(world, "write_file", args)
    assert reason is not None and reason.startswith("[scout:")


@pytest.mark.parametrize(
    "command",
    [
        "cp /tmp/x {t}",
        "mv /tmp/x {t}",
        "printf x > {t}",
        "rm {t}",
        "ln -sf /tmp/x {t}",
        "mv ~/.gemini/antigravity-cli /tmp/x",
    ],
)
def test_replacing_the_runs_own_copy_is_denied(world: dict[str, Path], command: str) -> None:
    reason = _shell(world, command.format(t=world["run"] / SIGNIN_REL))
    assert reason is not None and reason.startswith("[scout:"), command
    assert (world["run"] / SIGNIN_REL).read_text() == "synthetic-sign-in\n"
