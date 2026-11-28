"""claude-with-retry gives each attempt's process no push credential (2026-11-28), and keeps its own processes' env.

A scheduled run never pushes, opens a pull request or reads a token; the run broker pushes engine branches. The
wrapper runs each attempt under an environment with git's credential helpers emptied, no askpass or terminal
prompt, every push URL rewritten to ``scout-run-no-push://``, no GitHub token variable and an empty
``GH_CONFIG_DIR``. Its own processes (here ``scoutctl budget record-attempt``) keep the runner's environment.

No network: the "remote" is a local bare repository that an ``insteadOf`` maps an https URL to, so without the
wrapper the same push lands, and with it the push is refused before any transport starts. The credential store
holds a made-up password in a temp file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = REPO_ROOT / "templates" / "scripts" / "claude-with-retry.sh.tmpl"
URL = "https://example.invalid/bare.git"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _git(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    bare, work, home = tmp_path / "bare.git", tmp_path / "work", tmp_path / "home"
    home.mkdir()
    creds = tmp_path / "creds"
    creds.write_text("https://alex:not-a-real-password@example.invalid\n", encoding="utf-8")
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(
        "[user]\n\tname = Alex\n\temail = alex@example.invalid\n"
        f'[credential]\n\thelper = "store --file={creds}"\n'
        f'[url "{bare}"]\n\tinsteadOf = https://example.invalid/bare.git\n'
        "[init]\n\tdefaultBranch = main\n",
        encoding="utf-8",
    )
    env = _env(home, gitconfig)
    assert _git("init", "-q", "--bare", str(bare), env=env).returncode == 0
    assert _git("init", "-q", str(work), env=env).returncode == 0
    (work / "a.md").write_text("x\n", encoding="utf-8")
    assert _git("add", "a.md", cwd=work, env=env).returncode == 0
    assert _git("commit", "-qm", "a", cwd=work, env=env).returncode == 0
    assert _git("remote", "add", "origin", URL, cwd=work, env=env).returncode == 0
    script = tmp_path / "Scout" / "scripts" / "claude-with-retry.sh"
    script.parent.mkdir(parents=True)
    script.write_text(TEMPLATE.read_text(encoding="utf-8").replace("{{INSTANCE_NAME}}", "Scout"), encoding="utf-8")
    script.chmod(0o755)
    return {"bare": bare, "work": work, "home": home, "gitconfig": gitconfig, "script": script, "tmp": tmp_path}


def _env(home: Path, gitconfig: Path) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "TMPDIR": str(home),
        "GIT_CONFIG_GLOBAL": str(gitconfig),
        "GIT_CONFIG_NOSYSTEM": "1",
        "LANG": "C",
    }


# What the stand-in claude does inside the attempt: report its environment, try a push and a credential fill.
FAKE_CLAUDE = r"""#!/bin/bash
out="$1"
{
  printf 'GH_TOKEN=%s\n' "${GH_TOKEN-unset}"
  printf 'GITHUB_TOKEN=%s\n' "${GITHUB_TOKEN-unset}"
  printf 'GH_ENTERPRISE_TOKEN=%s\n' "${GH_ENTERPRISE_TOKEN-unset}"
  printf 'GH_CONFIG_DIR=%s\n' "${GH_CONFIG_DIR-unset}"
  printf 'GIT_TERMINAL_PROMPT=%s\n' "${GIT_TERMINAL_PROMPT-unset}"
  printf 'GIT_ASKPASS=%s\n' "${GIT_ASKPASS-unset}"
  printf 'SSH_ASKPASS=%s\n' "${SSH_ASKPASS-unset}"
  printf 'helpers=%s\n' "$(git config --get-all credential.helper | tr '\n' ',')"
  printf 'pushinsteadof=%s\n' "$(git config --get-regexp '^url\..*\.pushinsteadof$' | tr '\n' ',')"
  git -C "$WORK" push origin HEAD:refs/heads/from-run >/dev/null 2>"$out.push-err"; printf 'push=%s\n' "$?"
  printf 'protocol=https\nhost=example.invalid\n\n' | git credential fill >"$out.fill" 2>/dev/null
  printf 'fill=%s\n' "$?"
  if [ -d "$GH_CONFIG_DIR" ]; then printf 'gh_config_files=%s\n' "$(ls -A "$GH_CONFIG_DIR" | wc -l | tr -d ' ')"; fi
} > "$out"
exit "${FAKE_EXIT:-0}"
"""

# The wrapper's own scoutctl (it records a failed attempt's spend): what environment it gets.
FAKE_SCOUTCTL = r"""#!/bin/bash
{
  printf 'GH_TOKEN=%s\n' "${GH_TOKEN-unset}"
  printf 'GIT_CONFIG_COUNT=%s\n' "${GIT_CONFIG_COUNT-unset}"
  printf 'pushinsteadof=%s\n' "$(git config --get-regexp '^url\..*\.pushinsteadof$' | tr '\n' ',')"
} > "$SCOUTCTL_OUT"
exit 0
"""


def _fake(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _report(path: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())


def _wrap(world: dict[str, Path], *, fake_exit: int = 0) -> tuple[subprocess.CompletedProcess, dict[str, str], Path]:
    tmp = world["tmp"]
    claude = _fake(tmp / "fake-claude.sh", FAKE_CLAUDE)
    scoutctl = _fake(tmp / "fake-scoutctl.sh", FAKE_SCOUTCTL)
    out = tmp / "attempt.txt"
    env = {
        **_env(world["home"], world["gitconfig"]),
        "WORK": str(world["work"]),
        "FAKE_EXIT": str(fake_exit),
        "SCOUTCTL_OUT": str(tmp / "scoutctl.txt"),
        "SCOUTCTL_BIN": str(scoutctl),
        # Never the real ones: the wrapper reads a stored Claude token from the keychain unless one is set.
        "CLAUDE_CODE_OAUTH_TOKEN": "test-token",
        "GH_TOKEN": "gho_fakefakefake",
        "GITHUB_TOKEN": "ghp_fakefakefake",
        "GH_ENTERPRISE_TOKEN": "fake",
        "SCOUT_NO_CAFFEINATE": "1",
        "SCOUT_RETRY_MAX": "1",
    }
    log = tmp / "run.log"
    proc = subprocess.run(
        [str(world["script"]), str(log), str(claude), str(out), "--name", "r1"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc, _report(out), log


def test_without_the_wrapper_the_push_and_the_fill_work(world: dict[str, Path]) -> None:
    """The setup is real: the push lands in the bare repo and the store hands out the password."""
    env = _env(world["home"], world["gitconfig"])
    assert _git("push", "-q", "origin", "HEAD:refs/heads/control", cwd=world["work"], env=env).returncode == 0
    assert _git("rev-parse", "--verify", "-q", "refs/heads/control", cwd=world["bare"], env=env).returncode == 0
    fill = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=example.invalid\n\n",
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert "password=not-a-real-password" in fill.stdout


def test_an_attempt_cannot_push_or_fill_a_credential(world: dict[str, Path]) -> None:
    proc, seen, log = _wrap(world)
    assert proc.returncode == 0, log.read_text(encoding="utf-8")
    assert seen["push"] != "0"
    assert "scout-run-no-push" in (world["tmp"] / "attempt.txt.push-err").read_text(encoding="utf-8")
    env = _env(world["home"], world["gitconfig"])
    assert _git("rev-parse", "--verify", "-q", "refs/heads/from-run", cwd=world["bare"], env=env).returncode != 0
    assert seen["fill"] != "0"
    assert "not-a-real-password" not in (world["tmp"] / "attempt.txt.fill").read_text(encoding="utf-8")
    # The helper list ends with the empty reset, and every push scheme is rewritten.
    assert seen["helpers"].endswith(",,")
    for scheme in ("https://", "http://", "ssh://", "git://", "git@"):
        assert f"url.scout-run-no-push://.pushinsteadof {scheme}," in seen["pushinsteadof"]


def test_an_attempt_has_no_github_login(world: dict[str, Path]) -> None:
    _proc, seen, _log = _wrap(world)
    assert seen["GH_TOKEN"] == seen["GITHUB_TOKEN"] == seen["GH_ENTERPRISE_TOKEN"] == "unset"
    assert seen["GIT_TERMINAL_PROMPT"] == "0"
    assert seen["GIT_ASKPASS"] == seen["SSH_ASKPASS"] == "/usr/bin/false"
    gh_dir = Path(seen["GH_CONFIG_DIR"])
    assert gh_dir.name.startswith("scout-run-gh.") and seen["gh_config_files"] == "0"
    assert not gh_dir.exists(), "the wrapper removes the attempt's gh folder when it exits"


def test_the_wrappers_own_processes_keep_the_runners_environment(world: dict[str, Path]) -> None:
    """A failed attempt makes the wrapper record its spend with scoutctl: that process is not the run's."""
    proc, _seen, log = _wrap(world, fake_exit=1)
    assert proc.returncode == 1, log.read_text(encoding="utf-8")
    own = _report(world["tmp"] / "scoutctl.txt")
    assert own["GH_TOKEN"] == "gho_fakefakefake"
    assert own["pushinsteadof"] == ""
    assert own["GIT_CONFIG_COUNT"] == "2"  # the wrapper's two upstream settings, nothing of the attempt's


def test_the_attempt_line_runs_under_the_no_push_env() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    attempt = next(line for line in text.splitlines() if '"$CLAUDE_BIN" "$@" >> "$LOG_FILE"' in line)
    assert attempt.lstrip().startswith('"${RUN_ENV[@]}"')
    # The broker starts before RUN_ENV exists, so it never gets it.
    assert text.index("broker serve --vault") < text.index("RUN_ENV=(")
