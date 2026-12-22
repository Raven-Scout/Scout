"""In a scheduled run git's configured credential helpers, password prompts and ssh are off and its ordinary push
addresses don't work; outside the run they all still do.

Two layers: the retry wrapper starts each attempt with those git settings; and the run's sandbox refuses separate
helper programs named ``git-credential-*`` (macOS).

No network, no real sign-in: every helper, askpass program and ssh here is a stand-in that writes its name to a file,
and the remote is a local bare repository that an ``insteadOf`` gives an https address.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scout.kb import live_run
from scout.run_progress import is_helper
from scout.sandbox import profile as sbx
from scout.scripts.phase_assembly import render_template
from tests.integration.test_claude_with_retry import RUN_GIT
from tests.integration.test_run_sandbox_kernel import World as SandboxWorld

TEMPLATE = Path(__file__).resolve().parents[3] / "templates" / "scripts" / "claude-with-retry.sh.tmpl"
HOST = "example.invalid"
URL = f"https://{HOST}/bare.git"
FILL = f"printf 'protocol=https\\nhost={HOST}\\n\\n' | git credential fill"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
kernel = pytest.mark.skipif(not sbx.available(), reason="macOS sandbox-exec only")


def _program(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/bash\n{text}", encoding="utf-8")
    path.chmod(0o755)
    return path


class Owner:
    """An owner whose git signs in every way it can: helpers in the system, global and repository configs and one for
    the host alone, three askpass programs and an ssh of their own."""

    def __init__(self, root: Path, git_first: str) -> None:
        self.root = root
        self.home, self.work, self.bare = root / "home", root / "work", root / "bare.git"
        self.used = root / "used.txt"
        self.home.mkdir()
        path = os.environ["PATH"]
        self.env = {
            "PATH": f"{git_first}:{path}" if git_first else path,
            "HOME": str(self.home),
            "TMPDIR": str(root),
            "LANG": "C",
            "GIT_CONFIG_SYSTEM": str(root / "system.gitconfig"),
            "GIT_CONFIG_GLOBAL": str(root / "global.gitconfig"),
        }
        # Apple's git first reads a system file of its own, which names the keychain helper and which GIT_CONFIG_SYSTEM
        # doesn't replace. The empty helper clears it, so no test here starts the real one.
        (root / "system.gitconfig").write_text(
            "[credential]\n\thelper =\n" + self._helper("credential", "system"), encoding="utf-8"
        )
        (root / "global.gitconfig").write_text(
            "[user]\n\tname = Alex\n\temail = alex@example.invalid\n[init]\n\tdefaultBranch = main\n"
            + self._helper("credential", "global")
            + self._helper(f'credential "https://{HOST}"', "host")
            + f"[core]\n\taskPass = {self._recorder('core-askpass')}\n\tsshCommand = {self._recorder('core-ssh')}\n"
            + f'[url "{self.bare}"]\n\tinsteadOf = {URL}\n'
            + f'[url "git@{HOST}:"]\n\tpushInsteadOf = https://{HOST}/by-ssh/\n',
            encoding="utf-8",
        )
        self.git("init", "-q", "--bare", str(self.bare))
        self.git("init", "-q", str(self.work))
        (self.work / "a.md").write_text("x\n", encoding="utf-8")
        self.git("-C", str(self.work), "add", "a.md")
        self.git("-C", str(self.work), "commit", "-qm", "a")
        self.git("-C", str(self.work), "remote", "add", "origin", URL)
        with (self.work / ".git" / "config").open("a", encoding="utf-8") as f:
            f.write(self._helper("credential", "repository"))
        self.env |= {
            "GIT_ASKPASS": self._recorder("git-askpass"),
            "SSH_ASKPASS": self._recorder("ssh-askpass"),
            "GIT_SSH_COMMAND": self._recorder("ssh-command"),
        }

    def _recorder(self, name: str) -> str:
        """A program that notes it was started and gives nothing."""
        return str(_program(self.root / "bin" / name, f'echo {name} >> "{self.used}"\nexit 1\n'))

    def _helper(self, section: str, name: str) -> str:
        return f"[{section}]\n\thelper = {self._recorder(f'helper-{name}')}\n"

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], env=self.env, check=True, capture_output=True, text=True)

    def uses(self) -> set[str]:
        """What was started since the last call."""
        names = set(self.used.read_text(encoding="utf-8").split()) if self.used.exists() else set()
        self.used.unlink(missing_ok=True)
        return names

    def branches(self) -> str:
        return self.git("-C", str(self.bare), "branch").stdout

    def outside(self, script: str) -> subprocess.CompletedProcess[str]:
        """``script`` in the owner's own session."""
        return subprocess.run(
            ["/bin/bash", "-c", script],
            cwd=self.work,
            env={**self.env, "GIT_TERMINAL_PROMPT": "0"},
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )

    def attempt(self, script: str, **extra: str) -> tuple[int, str]:
        """``script`` as what a run's session does, under the wrapper: its exit code and the run log."""
        values = {"SCOUT_DIR": str(self.work), "INSTANCE_NAME": "Scout", "INSTANCE_NAME_LOWER": "scout"}
        text = render_template(TEMPLATE.read_text(encoding="utf-8"), values)
        wrapper = _program(self.root / "wrapper.sh", text)
        session = _program(self.root / "session.sh", f'cd "{self.work}" || exit 9\n{script}\n')
        log = self.root / "run.log"
        log.unlink(missing_ok=True)
        env = {
            **self.env,
            "CLAUDE_CODE_OAUTH_TOKEN": "test-token",  # else the wrapper looks for a stored one
            "SCOUT_NO_CAFFEINATE": "1",
            "SCOUT_RETRY_DISABLE": "1",
            **extra,
        }
        res = subprocess.run(
            [str(wrapper), str(log), str(session), "--name", "r1"],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            stdin=subprocess.DEVNULL,
        )
        return res.returncode, log.read_text(encoding="utf-8") + res.stderr


HELPERS = {"helper-system", "helper-global", "helper-host", "helper-repository"}


@pytest.fixture(params=["", "/usr/bin"], ids=["first-git", "system-git"])
def owner(tmp_path: Path, request: pytest.FixtureRequest) -> Owner:
    """Under the PATH's first git and the system's own: on a Mac those are often Homebrew's and Apple's."""
    if request.param and (not Path("/usr/bin/git").exists() or shutil.which("git") == "/usr/bin/git"):
        pytest.skip("one git here")
    return Owner(tmp_path, request.param)


def test_outside_a_run_git_uses_every_one_of_them(owner: Owner) -> None:
    """The control: without the wrapper each stand-in is started, and the push arrives."""
    trace = owner.outside(f"export GIT_TRACE=1; {FILL}").stderr
    assert owner.uses() == HELPERS | {"git-askpass"}
    assert "helper-system" in trace and "osxkeychain" not in trace  # every helper started is a stand-in
    owner.outside(f"unset GIT_ASKPASS; {FILL}")
    assert "core-askpass" in owner.uses()
    owner.outside(f"git ls-remote git@{HOST}:x.git")
    assert owner.uses() == {"ssh-command"}
    owner.outside(f"unset GIT_SSH_COMMAND; git push https://{HOST}/by-ssh/x.git HEAD:refs/heads/x")
    assert owner.uses() == {"core-ssh"}
    assert owner.outside("git push -q origin HEAD:refs/heads/control").returncode == 0
    assert "control" in owner.branches()


def test_in_a_run_every_credential_helper_is_cleared(owner: Owner) -> None:
    code, log = owner.attempt(f"{FILL} && exit 1; exit 0")
    assert code == 0, log
    assert owner.uses() == set()


def test_in_a_run_inherited_command_line_settings_are_dropped(owner: Owner) -> None:
    """git reads GIT_CONFIG_PARAMETERS after the wrapper's settings, so a helper named there would come back."""
    inherited = f"'credential.helper={owner._recorder('helper-inherited')}'"
    owner.outside(f'export GIT_CONFIG_PARAMETERS="{inherited}"; {FILL}')
    assert owner.uses() == HELPERS | {"helper-inherited", "git-askpass"}
    code, log = owner.attempt(
        f'[ -z "${{GIT_CONFIG_PARAMETERS+set}}" ] || exit 2\n{FILL} && exit 1; exit 0', GIT_CONFIG_PARAMETERS=inherited
    )
    assert code == 0, log
    assert owner.uses() == set()


def test_in_a_run_git_starts_no_ssh(owner: Owner) -> None:
    code, log = owner.attempt(
        f"git ls-remote git@{HOST}:x.git && exit 1\n"
        f"git ls-remote ssh://{HOST}/x.git && exit 2\n"
        f"git push https://{HOST}/by-ssh/x.git HEAD:refs/heads/x && exit 3\n"
        "exit 0"
    )
    assert code == 0, log
    assert owner.uses() == set()


def test_in_a_run_a_push_has_no_address(owner: Owner) -> None:
    pushes = [f"git push {url} HEAD:refs/heads/from-run && exit 1" for url in ("origin", URL)]
    pushes += [f"git push {scheme}{HOST}/x.git HEAD && exit 1" for scheme in ("http://", "ssh://", "git://")]
    code, log = owner.attempt("\n".join([*pushes, f"git push git@{HOST}:x.git HEAD && exit 1", "exit 0"]))
    assert code == 0, log
    assert log.count("scout-run-no-push") >= 6, log
    assert "from-run" not in owner.branches() and owner.uses() == set()


def test_in_a_run_the_git_a_run_does_works(owner: Owner) -> None:
    """Commits, branches and reads, and settings the environment already had, are as before."""
    code, log = owner.attempt(
        "set -e\n"
        "echo y > b.md; git add b.md; git commit -qm b; git switch -qc other\n"
        "git log --oneline > /dev/null; git status --porcelain > /dev/null; git fetch -q origin\n"
        f'[ "$(git remote get-url origin)" = "{owner.bare}" ]\n'
        '[ "$(git config user.name)" = Alex ]\n'
        '[ "$(git config test.kept)" = yes ]\n'
        '[ "$(git config branch.autoSetupMerge)" = false ]\n',
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="test.kept",
        GIT_CONFIG_VALUE_0="yes",
    )
    assert code == 0, log
    assert owner.uses() == set()


def test_what_the_wrapper_runs_outside_the_run_keeps_the_sign_in(owner: Owner) -> None:
    """The run brokers, their drain and the spend record are the wrapper's own processes: git there still reaches the
    owner's helpers, ssh and push address. (Without sandbox-exec the attempt itself can't start; these still do.)"""
    seen = owner.root / "seen"
    seen.mkdir()
    # `broker serve` answers no one here: it does its git and ends. `broker profile` gives back the profile it is fed.
    scoutctl = _program(
        owner.root / "scoutctl",
        f'name="$1-$2"; mkdir -p "{seen}/$name"; cd "{owner.work}" || exit 9\n'
        f'git push -q origin "HEAD:refs/heads/$name" && : > "{seen}/$name/pushed"\n'
        f'git config --get-all credential.helper > "{seen}/$name/helpers"\n'
        f'{{ git config core.sshCommand; echo "$GIT_SSH_COMMAND"; echo "$GIT_ASKPASS"; }} > "{seen}/$name/programs"\n'
        f"{FILL}\n"
        f': > "{seen}/$name/done"\n'
        '[ "$name" != broker-profile ] || echo "(version 1)(allow default)"\n'
        "exit 0\n",
    )
    owner.attempt(
        # The session waits for the broker's part, which the wrapper stops when the session ends.
        f'for _ in $(seq 300); do [ -e "{seen}/broker-serve/done" ] && break; sleep 0.1; done; exit 1',
        SCOUTCTL_BIN=str(scoutctl),
        SCOUT_SANDBOX_PROFILE="(version 1)(allow default)",
        SCOUT_SANDBOX_STATUS="enforced",
    )
    expected = {"broker-profile", "broker-drain", "budget-record-attempt"}
    if sbx.available():
        expected.add("broker-serve")  # elsewhere the session never starts, so the broker may be stopped first
    assert expected <= {p.name for p in seen.iterdir()}
    bins = owner.root / "bin"
    for name in expected:
        # An empty helper clears those before it: what counts is what follows the last one, the stand-in system file's.
        helpers = (seen / name / "helpers").read_text(encoding="utf-8").splitlines()
        assert helpers[helpers.index("") + 1 :] == [
            str(bins / f"helper-{which}") for which in ("system", "global", "repository")
        ], name
        assert (seen / name / "programs").read_text(encoding="utf-8").splitlines() == [
            str(bins / which) for which in ("core-ssh", "ssh-command", "git-askpass")
        ], name
        assert (seen / name / "pushed").exists() and name in owner.branches(), name
    assert HELPERS <= owner.uses()


# -- finding a run by its command line -----------------------------------------------------------------------------

STARTERS = ["caffeinate -i -m -s ", "systemd-inhibit --what=idle:sleep --why=Scout run ", ""]


@pytest.mark.parametrize("starter", STARTERS, ids=["caffeinate", "systemd-inhibit", "env"])
def test_a_run_is_found_the_same_with_the_git_settings_in_its_command_line(tmp_path: Path, starter: str) -> None:
    """The program that holds the sleep assertion shows its whole command line, these settings included, for as long
    as the session runs; ``env`` shows them until it becomes the session."""
    session = f"/opt/claude --name scout-research-1 -p --max-budget-usd 5 --add-dir {tmp_path}"
    git_writer = re.search(
        r"^GIT_WRITER_RE='(.+)'$", (TEMPLATE.parent / "git-safe-commit.sh.tmpl").read_text(encoding="utf-8"), re.M
    )
    assert git_writer
    assert re.search(git_writer[1], "/usr/bin/git commit -qm x")  # the control
    for command in (f"{starter}{session}", f"{starter}{RUN_GIT} {session}"):
        table = {7: live_run.Proc(7, 1, "S", command, 5)}
        assert live_run.run_processes(tmp_path, table, holder=None) == {7}, command
        assert not is_helper(command), command
        assert not re.search(git_writer[1], command), command
    other = {7: live_run.Proc(7, 1, "S", f"{starter}{RUN_GIT} /bin/sleep 5 {tmp_path}", 5)}
    assert live_run.run_processes(tmp_path, other, holder=None) == set()  # the settings alone are no run


# -- the sandbox ---------------------------------------------------------------------------------------------------


@pytest.fixture
def world(tmp_path: Path) -> SandboxWorld:
    return SandboxWorld(tmp_path.resolve())


HELPER_FOLDERS = (
    "/Applications/Xcode*.app/Contents/Developer/usr/libexec/git-core",
    "/Library/Developer/CommandLineTools/usr/libexec/git-core",
    "/opt/homebrew/opt/git/libexec/git-core",
    "/opt/homebrew/Cellar/git/*/libexec/git-core",
    "/usr/local/opt/git/libexec/git-core",
    "/usr/local/Cellar/git/*/libexec/git-core",
    "/opt/homebrew/bin",
    "/usr/local/bin",
)


def _installed_helpers() -> list[Path]:
    """The credential helpers installed on this Mac as programs of their own."""
    found = [p for folder in HELPER_FOLDERS for p in Path("/").glob(f"{folder[1:]}/git-credential-*")]
    return [p for p in found if p.resolve().name.startswith("git-credential-")]


@kernel
def test_no_installed_credential_helper_starts_in_the_sandbox(world: SandboxWorld) -> None:
    helpers = _installed_helpers()
    if not helpers:
        pytest.skip("no git credential helper is installed here")
    for helper in helpers:
        res = world.sh(f'"{helper}"')  # no action named, so one that did start would only print its usage
        assert res.returncode == 126 and "Operation not permitted" in res.stderr, (helper, res)


@kernel
def test_a_credential_helper_is_refused_by_name_through_a_link_and_in_any_case(world: SandboxWorld) -> None:
    bins = world.root / "bin"
    helper = _program(bins / "git-credential-standin", "echo started\n")
    ordinary = _program(bins / "git-something-else", "echo started\n")
    (bins / "other-name").symlink_to(helper)
    (world.root / "linked").symlink_to(bins)
    for path in (helper, bins / "other-name", world.root / "linked" / helper.name, bins / helper.name.upper()):
        res = world.sh(f'"{path}" get')
        assert res.returncode != 0 and "started" not in res.stdout, path
    assert world.sh(f'"{ordinary}"').stdout == "started\n"


@kernel
def test_git_in_the_sandbox_gets_nothing_from_a_configured_helper(world: SandboxWorld) -> None:
    """The sandbox's part alone, with no wrapper: git finds the helper on its PATH and can't start it."""
    helper = _program(world.root / "bin" / "git-credential-standin", "echo username=alex; echo password=made-up\n")
    env = {
        "PATH": f"{helper.parent}:{world.env['PATH']}",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/usr/bin/false",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "",  # this Mac's own helpers: the stand-in is the only one started
        "GIT_CONFIG_KEY_1": "credential.helper",
        "GIT_CONFIG_VALUE_1": "standin",
    }
    outside = subprocess.run(
        ["/bin/bash", "-c", FILL], cwd=world.vault, env={**world.env, **env}, capture_output=True, text=True, timeout=60
    )
    assert "password=made-up" in outside.stdout
    inside = world.sh(FILL, env=env)
    assert inside.returncode != 0 and "made-up" not in inside.stdout + inside.stderr
