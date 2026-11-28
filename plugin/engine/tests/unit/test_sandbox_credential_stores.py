"""The run sandbox denies gh's and git's stored logins and git's credential helpers (2026-11-28).

A scheduled run never pushes or reads a token. The retry wrapper hands the run no credential
(tests/integration/test_claude_with_retry_no_push.py); the profile makes sure no process of the run reads one off
disk (gh's hosts.yml, ~/.git-credentials, ~/.netrc), moves the file to read it elsewhere, or starts
git-credential-osxkeychain. The model (:func:`scout.sandbox.profile.decide`) is checked here, the kernel in
tests/integration/test_run_sandbox_credentials_kernel.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.kb import egress, hook_paths
from scout.sandbox import profile as sbx


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    hook_paths._ROOTS_CACHE.clear()
    home = (tmp_path / "home").resolve()
    (home / ".config" / "gh").mkdir(parents=True)
    return {"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "PATH": "/usr/bin:/bin"}


@pytest.mark.parametrize(
    "rel", [".config/gh/hosts.yml", ".config/gh", ".git-credentials", ".config/git/credentials", ".netrc"]
)
def test_a_credential_store_is_neither_read_nor_written(env: dict[str, str], rel: str) -> None:
    rules = sbx.build_rules(None, env)
    path = f"{env['HOME']}/{rel}"
    assert sbx.decide(rules, path, "read") == "deny"
    assert sbx.decide(rules, path, "write") == "deny"
    assert sbx.decide(rules, path, "unlink") == "deny"


def test_the_folders_around_them_stay_open(env: dict[str, str]) -> None:
    rules = sbx.build_rules(None, env)
    assert sbx.decide(rules, f"{env['HOME']}/.config/ghostty/config", "read") == "allow"
    assert sbx.decide(rules, f"{env['HOME']}/notes.md", "write") == "allow"
    # ~/.config holds a protected store, so it can't be renamed away; its other files can be.
    assert sbx.decide(rules, f"{env['HOME']}/.config", "unlink") == "deny"


def test_every_store_is_in_the_profile(env: dict[str, str]) -> None:
    rules = sbx.build_rules(None, env)
    reads = {r.path for r in rules if r.op == "file-read-data" and r.action == "deny"}
    for store in egress.credential_stores(env):
        assert str(store) in reads


def test_a_runtime_cant_carve_a_store_open(env: dict[str, str]) -> None:
    from scout.agent_runtimes.base import SandboxPaths

    home = Path(env["HOME"])
    extra = SandboxPaths(protected=(home / ".config",), writable=(home / ".config" / "gh",))
    with pytest.raises(sbx.ProfileError):
        sbx.build_rules(None, env, runtime_paths=extra)


def test_the_profile_denies_starting_a_credential_helper(env: dict[str, str]) -> None:
    text = sbx.build_profile(None, env)
    exec_deny = text[text.index("(deny process-exec") :].split("(deny mach-lookup")[0]
    assert f'(regex #"{sbx.CREDENTIAL_HELPER_EXEC}")' in exec_deny
    import re

    helper = re.compile(sbx.CREDENTIAL_HELPER_EXEC, re.IGNORECASE)
    assert helper.search("/Library/Developer/CommandLineTools/usr/libexec/git-core/git-credential-osxkeychain")
    assert helper.search("/opt/homebrew/opt/git/libexec/git-core/git-credential-store")
    assert not helper.search("/usr/bin/git")
    assert not helper.search("/opt/homebrew/bin/gh")
