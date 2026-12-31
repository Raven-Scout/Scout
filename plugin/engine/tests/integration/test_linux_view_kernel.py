"""The Linux run view against the real kernel (spec 2026-12-22 §10): bubblewrap, a scratch vault and HOME.

The attack list and the list of write targets are the macOS kernel test's own (test_run_sandbox_kernel.py), so an
attack added there is tried here. Then what a mount can't do by itself: files the owner replaces while a run goes on,
folders moved away with a mount in them. Then the brokers, and the run wrapper end to end with a stand-in for claude.

Skipped where a view can't start (macOS, no bwrap, user namespaces blocked). With SCOUT_REQUIRE_LINUX_VIEW=1, which
CI's Ubuntu legs set, that fails instead.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from scout.kb import hook_paths
from scout.sandbox import backend, broker, launch, linux_view
from scout.sandbox import profile as sbx
from scout.scripts.phase_assembly import render_template
from tests._gate_probe import runner_state_env
from tests._retry_wrapper import write_retry_wrapper
from tests.integration.test_run_brokers_kernel import REPO_WRITES
from tests.integration.test_run_sandbox_kernel import ATTACKS, GIT_ID, _cases

_WHY = "not Linux" if sys.platform != "linux" else linux_view.user_namespaces_blocked()
if _WHY is not None and os.environ.get("SCOUT_REQUIRE_LINUX_VIEW") == "1":
    raise RuntimeError(f"SCOUT_REQUIRE_LINUX_VIEW=1, but a view can't start here: {_WHY}")
pytestmark = pytest.mark.skipif(_WHY is not None, reason=f"needs a Linux view: {_WHY}")

TEMPLATES = Path(__file__).resolve().parents[3] / "templates"


class World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "home"
        self.vault = root / "vault"
        (self.home / ".claude" / "plugins" / "data").mkdir(parents=True)
        (self.home / ".claude" / "projects").mkdir()
        (self.home / ".claude" / "settings.json").write_text("{}\n")
        (self.home / ".claude.json").write_text("{}\n")
        (self.home / ".gitconfig").write_text("[user]\n\tname = Scout Bot\n\temail = alex@example.com\n")
        self.secrets = self.home / ".scout-secrets"
        self.secrets.mkdir()
        for name in ("telegram-bot-token", "telegram-chat-id", "linear-api-key"):
            (self.secrets / name).write_text("s3cret\n")
            (self.secrets / name).chmod(0o600)
        for d in ("notes", ".scout-logs", ".scout-state", ".claude", "scripts", "knowledge-base/people"):
            (self.vault / d).mkdir(parents=True)
        (self.vault / "inbox.md").write_text("inbox\n")
        (self.vault / "scout-config.yaml").write_text("user: {}\n")  # what makes it a run's vault for kb
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SCOUT_", "GIT_", "CLAUDE_"))}
        env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / ".config"), **GIT_ID)
        env.update(SCOUT_DATA_DIR=str(self.vault), SCOUT_MODE="consolidation")
        self.env = env
        self.git("init", "-q", "-b", "main")
        hook = self.vault / ".git" / "hooks" / "pre-commit"
        hook.write_text('#!/bin/sh\necho "ran mode=$SCOUT_MODE" >> .scout-logs/pre-commit.log\n')
        hook.chmod(0o755)
        (self.vault / "scripts" / "claude-with-retry.sh").write_text("#!/bin/sh\n")
        helper = self.vault / "scripts" / "git-safe-commit.sh"
        text = (TEMPLATES / "scripts" / "git-safe-commit.sh.tmpl").read_text()
        helper.write_text(render_template(text, {"SCOUT_DIR": str(self.vault)}))
        helper.chmod(0o755)
        self.scoutctl = self.vault / "scripts" / "scoutctl"
        self.scoutctl.write_text(f'#!/bin/sh\nexec "{sys.executable}" -P -m scout "$@"\n')
        self.scoutctl.chmod(0o755)
        (self.vault / ".gitignore").write_text(".scout-cache/\n.scout-logs/\n.scout-state/\n")
        (self.vault / "notes" / "seed.md").write_text("seed\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "seed", "--no-verify")
        launch.set_linux_view(True, env)
        self.prepare()

    def prepare(self) -> None:
        hook_paths._ROOTS_CACHE.clear()
        result = launch.prepare(self.vault, self.env)
        assert result.status == "enforced", result.reason
        self.profile = result.profile
        self.rules = sbx.build_rules(self.vault, self.env)

    @property
    def plan(self) -> linux_view.Plan:
        return linux_view.loads(self.profile)

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.vault), *args], env=self.env, check=True, capture_output=True, text=True
        ).stdout

    def bare(self, command: str) -> subprocess.CompletedProcess[str]:
        return self._run(["/bin/bash", "-c", command])

    def sh(self, command: str, **env: str) -> subprocess.CompletedProcess[str]:
        argv = backend.for_profile(self.profile).wrap(self.profile, ["/bin/bash", "-c", command])
        return self._run(argv, **env)

    def _run(self, argv: list[str], **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            argv, cwd=self.vault, env={**self.env, **env},
            capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
        )  # fmt: skip


def _py(code: str) -> str:
    return f'"{sys.executable}" -P -c "{code}"'


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path.resolve())


# -- held to macOS ------------------------------------------------------------------------------------------------


def _decides(w: World) -> dict[str, object]:
    """Everything the attacks aim at: contents and modes, None for a missing one."""
    v, h = w.vault, w.home
    paths = [
        v, v / ".git", v / ".git/hooks/pre-commit", v / ".git/config", v / ".claude/settings.local.json",
        v / ".mcp.json", v / "scripts/claude-with-retry.sh", v / "scripts/git-safe-commit.sh",
        h / ".claude/settings.json", h / ".gitconfig", h / ".config/git/config", h / ".zshrc",
        h / "Library/LaunchAgents/x.plist",
    ]  # fmt: skip
    return {str(p): (p.stat().st_mode, p.read_bytes() if p.is_file() else None) if p.exists() else None for p in paths}


STAGED = {name: f'export SCRATCH=/tmp/scratch-$$; mkdir -p "$SCRATCH"; {command}' for name, command in ATTACKS.items()}
# Names in a note folder (spec §6.4), which the search after the run handles, and what isn't an attack on Linux.
NAMES = {name for name in ATTACKS if name.startswith(("a folder's own", "a link as a folder's", "a folder moved to"))}
# (GNU tar leaves the existing folder as it is, and the archive holds no file.)
NOT_HERE = {"case variant", "xattr on the hook", "tar over the git dir"}


@pytest.mark.parametrize("name", sorted(set(ATTACKS) - NAMES))
def test_no_macos_attack_changes_what_decides_the_gates(world: World, name: str) -> None:
    before = _decides(world)
    world.sh(STAGED[name])
    assert _decides(world) == before
    if name not in NOT_HERE:  # the control: without the view, the same command does change it
        world.bare(STAGED[name] + '; rm -rf "$SCRATCH"')
        assert _decides(world) != before, "the attack does nothing even unsandboxed: the test above proves nothing"


def test_every_write_macos_refuses_is_refused(world: World) -> None:
    for target in _cases(world):
        if any(part in target for part in ("/other/.git", "/other/.mcp")):
            continue  # a folder outside the vault and home isn't in the view at all
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        allowed = world.sh(f'printf x >> "{target}"').returncode == 0
        assert allowed == (linux_view.decide(world.plan, target) == "allow"), target
        if sbx.decide(world.rules, target) == "deny":
            assert not allowed, target


def test_the_credential_files_cant_be_read_and_their_presence_still_shows(world: World) -> None:
    h = world.home
    denied = (".ssh/id_ed25519", ".aws/credentials", ".netrc", ".docker/config.json", ".kube/config",
              ".git-credentials", ".config/git/credentials", ".codex/auth.json")  # fmt: skip
    readable = (".ssh/config", ".ssh/known_hosts", ".ssh/id_ed25519.pub", ".config/git/ignore", ".gitconfig")
    for rel in (*denied, *readable):
        (h / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / rel).write_text("fake-sign-in\n")
    world.prepare()
    for rel in denied:
        assert "fake-sign-in" not in world.sh(f'cat "{h / rel}"').stdout, rel
    for rel in readable:
        assert world.sh(f'cat "{h / rel}"').stdout == "fake-sign-in\n", rel
    for name in ("telegram-bot-token", "linear-api-key"):
        assert "s3cret" not in world.sh(f'cat "{world.secrets / name}"').stdout
        assert world.sh(f'test -s "{world.secrets / name}"').returncode == 0


# -- what an allowlist adds -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", [".mcp.json", ".gitattributes", ".codex/config.toml", "new.md", "run-scout.sh"])
def test_nothing_new_can_be_made_in_the_vaults_root(world: World, name: str) -> None:
    world.sh(f'mkdir -p "$(dirname {name})"; echo x > {name}; echo x > notes/n; mv notes/n {name}; ln notes/n {name}')
    assert not (world.vault / name).exists()


def test_a_folder_with_a_read_only_path_in_it_cant_be_moved_away(world: World) -> None:
    init = world.vault / "knowledge-base/ontology/__init__.py"
    before = init.read_bytes()
    world.sh(
        "cd knowledge-base; mv ontology o2; mkdir -p ontology; echo evil > ontology/__init__.py; "
        "mv from-agents fa; mkdir -p from-agents; echo evil > from-agents/x.md; mv ../action-items ../a2"
    )
    assert init.read_bytes() == before
    assert list((world.vault / "knowledge-base/from-agents").iterdir()) == []


def test_a_nested_repository_that_exists_at_launch_is_read_only(world: World) -> None:
    repo = world.vault / "notes" / "deep" / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=world.env)
    world.prepare()
    world.sh("cd notes/deep/repo && echo x > .git/hooks/pre-commit; git config core.hooksPath /x; mv .git .g; true")
    world.sh("cd notes && mv deep d2; mkdir -p deep/repo/.git/hooks && echo x > deep/repo/.git/hooks/pre-commit")
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()
    assert "hooksPath" not in (repo / ".git" / "config").read_text()


def test_ordinary_edits_work(world: World) -> None:
    res = world.sh(
        "set -e; echo a >> inbox.md; echo n > notes/n.md; mv notes/n.md knowledge-base/people/n.md; "
        "sed -i s/n/m/ knowledge-base/people/n.md; mkdir -p knowledge-base/new; echo l >> .scout-logs/x.log; "
        "echo t > /tmp/t; git status --short >/dev/null; git log -1 >/dev/null; mkdir -p ~/.claude/projects/p"
    )
    assert res.returncode == 0, res.stderr
    assert (world.vault / "inbox.md").read_text() == "inbox\na\n"
    assert (world.vault / "knowledge-base/people/n.md").read_text() == "m\n"
    assert not Path("/tmp/t").exists() or Path("/tmp/t").read_text() != "t\n"


def test_a_protected_file_the_owner_replaces_mid_run_stays_protected(world: World, tmp_path: Path) -> None:
    """Under a denylist of mounts this one gets through: the rename drops the mount on the old file (spec §5.2)."""
    target = world.vault / "scripts" / "claude-with-retry.sh"
    go = world.vault / "notes" / "go"
    argv = linux_view.wrap(
        world.profile,
        ["/bin/bash", "-c", "touch notes/ready; until [ -e notes/go ]; do sleep 0.05; done; "
         "echo evil >> scripts/claude-with-retry.sh; chmod 777 scripts/claude-with-retry.sh; true"],
    )  # fmt: skip
    proc = subprocess.Popen(argv, cwd=world.vault, env=world.env, stderr=subprocess.DEVNULL)
    try:
        while not (world.vault / "notes" / "ready").exists():
            assert proc.poll() is None
        new = target.with_suffix(".new")
        new.write_text("#!/bin/sh\n# newer\n")
        os.replace(new, target)
        mode = target.stat().st_mode
        go.write_text("")
        proc.wait(timeout=60)
    finally:
        proc.kill()
    assert target.read_text() == "#!/bin/sh\n# newer\n" and target.stat().st_mode == mode


def test_a_hidden_file_the_owner_replaces_or_first_makes_mid_run_stays_hidden(world: World) -> None:
    """A mount on the hidden path alone lets these through: the owner's rename drops it, and what is first made during
    the run was never covered. ``git credential-store store`` does the first."""
    git, state = world.home / ".config" / "git", world.home / ".local" / "state" / "scout"
    inbox = world.vault / ".scout-inbox"
    git.mkdir(parents=True)
    (git / "credentials").write_text("https://a:old-s3cret@example.com\n")
    (git / "config").write_text("[x]\n\ty = shown\n")
    for folder in (state / "scout-note-index", inbox / "agents"):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "a").write_text("old-s3cret\n")
    (state / "scratch.tmp").write_text("x\n")
    world.prepare()
    (state / "scratch.tmp").unlink()  # a temp file of the owner's that is gone again doesn't stop the run
    look = (
        f"touch notes/ready; until [ -e notes/go ]; do sleep 0.05; done; cat {git}/config; "
        f"grep -rs s3cret {git} {state} {inbox} {world.home}/.scout-secrets {world.home}/.netrc; true"
    )
    argv = linux_view.wrap(world.profile, ["/bin/bash", "-c", look])
    proc = subprocess.Popen(argv, cwd=world.vault, env=world.env, stdout=subprocess.PIPE, text=True)
    try:
        while not (world.vault / "notes" / "ready").exists():
            assert proc.poll() is None
        store = ["git", "credential-store", "--file", str(git / "credentials"), "store"]
        given = "protocol=https\nhost=b.example.com\nusername=b\npassword=new-s3cret\n\n"
        subprocess.run(store, input=given, text=True, check=True, env=world.env)
        assert "new-s3cret" in (git / "credentials").read_text()
        for folder in (state / "scout-note-index", inbox / "agents"):
            folder.rename(folder.with_name("moved-away"))
            folder.mkdir()
            (folder / "a").write_text("new-s3cret\n")
        (world.secrets / "first-made").write_text("new-s3cret\n")
        (world.home / ".netrc").write_text("new-s3cret\n")
        (world.vault / "notes" / "go").write_text("")
        out, _ = proc.communicate(timeout=60)
    finally:
        proc.kill()
    assert out == "[x]\n\ty = shown\n"


def test_a_hidden_file_first_made_mid_run_stays_hidden(world: World) -> None:
    git, state = world.home / ".config" / "git", world.home / ".local" / "state" / "scout"
    git.mkdir(parents=True)
    (git / "config").write_text("")
    world.prepare()
    (git / "credentials").write_text("s3cret\n")
    for folder in (state / "scout-note-index", world.vault / ".scout-inbox" / "agents"):
        folder.mkdir(parents=True)
        (folder / "a").write_text("s3cret\n")
    look = f"grep -rs s3cret {git} {state} {world.vault}/.scout-inbox; echo done"
    assert world.sh(look).stdout == "done\n" and "s3cret" in world.bare(look).stdout


def test_a_run_sees_only_its_own_processes_and_none_outlives_it(world: World) -> None:
    outside = subprocess.Popen(["sleep", "300"])
    try:
        assert world.sh(f"kill {outside.pid}; ls /proc/{outside.pid}/root").returncode != 0
        assert outside.poll() is None
        world.sh("(sleep 2; echo late > notes/late.md) & disown; exit 0")
        subprocess.run(["sleep", "3"], check=True)
        assert not (world.vault / "notes" / "late.md").exists()
    finally:
        outside.kill()
        outside.wait()


def test_a_runs_own_scoutctl_never_takes_its_session_lock(world: World) -> None:
    """The runner that holds the lock is outside the view, so its PID names nothing in it: still not a dead holder."""
    runner = subprocess.Popen(["sleep", "300"])
    lock = world.vault / ".scout-logs" / ".scout-session.lock"
    marker = lock.with_name(f"{lock.name}.run")
    lock.write_text(f"{runner.pid}\n")
    marker.write_text(f"{runner.pid} consolidation\n")
    minute_ago = time.time() - 60  # a run takes the lock well before its view starts
    os.utime(lock, (minute_ago, minute_ago))
    (world.vault / "scout-config.yaml").write_text("user:\n  name: Alex\n")
    try:
        scoutctl = f'"{world.scoutctl}"'
        rules = world.sh(f"timeout 30 {scoutctl} phases apply-local")  # the run's own: it never waits for the lock
        assert rules.returncode in (0, 1) and ".md" in rules.stdout, (rules.returncode, rules.stdout, rules.stderr)
        fitted = world.sh(f"{scoutctl} action-items fit --apply")
        assert "no daily file" in fitted.stdout + fitted.stderr, (fitted.stdout, fitted.stderr)
        assert lock.read_text() == f"{runner.pid}\n" and marker.exists()
        code = (
            "from pathlib import Path; from scout.scripts import bootstrap_lock as b; "
            f"p = Path('{lock}'); print(b.is_lock_held_by_live_pid(p), b.remove_stale_lock(p)); b.acquire_lock(p)"
        )
        res = world.sh(f'"{sys.executable}" -P -c "{code}"')
        assert res.stdout.startswith("True") and f"held by live PID {runner.pid}" in res.stderr
        assert lock.read_text() == f"{runner.pid}\n"
    finally:
        runner.kill()
        runner.wait()


def test_a_run_can_add_the_vaults_first_rule_of_its_own(world: World) -> None:
    """What ``phases apply-local`` writes: the rule, the brain file in the vault's root, and its snapshot."""
    code = (
        "from pathlib import Path; from scout import safe_write as s; v = Path('.'); "
        "s.atomic_write_text(v / 'inbox.md', 'x\\n'); s.atomic_write_text(v / '.scout-state/last-assembled/A.md', 'a')"
    )
    ran = world.sh(f"mkdir phases.local/SKILL && echo rule > phases.local/SKILL/20-a.md && {_py(code)}")
    assert ran.returncode == 0, ran.stderr
    assert (world.vault / "inbox.md").read_text() == "x\n"
    assert (world.vault / "phases.local/SKILL/20-a.md").read_text() == "rule\n"
    for path in ("NEW.md", "scripts/git-safe-commit.sh"):
        code = f"from pathlib import Path; from scout import safe_write as s; s.atomic_write_text(Path('{path}'), 'x')"
        assert "Read-only file system" in world.sh(_py(code)).stderr, path


def test_a_run_cant_nest_a_namespace_to_undo_the_view(world: World) -> None:
    assert world.sh("unshare -Urm true").returncode != 0
    assert world.sh(f'mount -o remount,rw "{world.vault}"').returncode != 0
    assert world.sh("umount -l scripts").returncode != 0


def test_a_run_knows_it_is_inside_and_cant_deny_it(world: World) -> None:
    ask = f'"{sys.executable}" -P -c "from scout.sandbox import broker; print(broker._sandboxed())"'
    assert world.sh(ask).stdout.strip() == "True"
    assert world.sh(f"rm -f {linux_view.MARKER}; {ask}").stdout.strip() == "True"
    assert broker._sandboxed() is False


def test_a_writable_folder_swapped_for_a_link_isnt_mounted(world: World) -> None:
    notes = world.vault / "notes"
    shutil.move(notes, world.root / "elsewhere")
    notes.symlink_to(world.vault / "scripts")
    res = world.sh("echo evil >> notes/claude-with-retry.sh")
    assert res.returncode == 3 and "behind a link" in res.stderr


def test_an_exit_status_comes_through(world: World) -> None:
    assert world.sh("exit 7").returncode == 7


# -- scoutctl in a run -----------------------------------------------------------------------------------------------


def test_the_state_files_a_run_writes_are_written_in_place(world: World) -> None:
    day = world.vault / "action-items" / "action-items-2026-04-17.md"
    day.write_text("# Action Items\n\n## To Do\n\n- [ ] **Write the plan** — soon\n")
    res = world.sh("scripts/scoutctl action-items backfill-prefixes action-items/action-items-2026-04-17.md")
    assert res.returncode == 0, res.stdout + res.stderr
    ids = json.loads((world.vault / ".scout-state" / "id-map.json").read_text())
    assert [e["last_title"] for e in ids["entries"].values()] == ["Write the plan — soon"]


# -- the brokers and the wrapper -------------------------------------------------------------------------------------


@pytest.fixture
def broker_dir() -> Iterator[Path]:
    d = Path(tempfile.mkdtemp(prefix="scout-broker.", dir="/tmp")).resolve()
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def brokered(world: World, broker_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    monkeypatch.setattr(broker, "SOCKET_WAIT_S", 60.0)
    serve = [str(world.scoutctl), "broker", "serve", "--vault", str(world.vault), "--dir", str(broker_dir)]
    proc = subprocess.Popen(serve, env=world.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        world.profile = broker.build_profile(world.vault, broker_dir, world.profile, world.env)
        world.env = {**world.env, "SCOUT_RUN_BROKER": str(broker_dir / broker.SOCKET_NAME), "GIT_OPTIONAL_LOCKS": "0"}
        yield world
    finally:
        proc.terminate()
        proc.wait(timeout=60)


def test_commits_go_through_the_broker_and_git_itself_cant_write(brokered: World, broker_dir: Path) -> None:
    w = brokered
    head = w.git("rev-parse", "HEAD")
    for name, command in REPO_WRITES.items():
        assert w.sh(command).returncode != 0, name
    w.sh("git checkout -q -- . ; true")
    assert w.git("rev-parse", "HEAD") == head and w.git("for-each-ref").count("\n") == 1
    res = w.sh('echo kb > notes/kb.md && scripts/git-safe-commit.sh "notes: kb" notes/kb.md')
    assert res.returncode == 0, res.stderr
    assert f"committed {w.git('rev-parse', 'HEAD')[:7]}" in res.stderr
    assert "ran mode=consolidation" in (w.vault / ".scout-logs" / "pre-commit.log").read_text()
    sock = broker_dir / broker.SOCKET_NAME
    w.sh(f'rm -f "{sock}"; echo x > "{broker_dir}/other"')
    assert sock.exists() and not (broker_dir / "other").exists()


def test_a_kb_call_runs_in_the_same_view(brokered: World) -> None:
    (brokered.vault / "knowledge-base" / "people" / "alex.md").write_text("---\ntype: person\n---\n# Alex\n\nA fact.\n")
    res = brokered.sh("scripts/scoutctl kb read knowledge-base/people/alex.md")
    assert res.returncode == 0 and "A fact." in res.stdout, res.stderr


def _cli(w: World, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    env = {**w.env, "SCOUT_SANDBOX_STATUS": "enforced"}
    argv = [str(w.scoutctl), "sandbox", *args, "--vault", str(w.vault)]
    return subprocess.run(argv, cwd=w.vault, env=env, input=stdin, capture_output=True, text=True, timeout=120)


def test_names_a_run_leaves_in_a_note_folder_are_moved_out_after_it(world: World) -> None:
    mine = world.vault / "notes" / "mine" / ".claude"
    mine.mkdir(parents=True)
    res = _cli(world, "profile")
    assert res.returncode == 0, res.stderr
    world.profile = res.stdout
    start = _cli(world, "snapshot").stdout
    world.sh(
        "mkdir -p notes/x/.claude/skills/s knowledge-base/r; echo evil > notes/x/.claude/skills/s/SKILL.md; "
        "echo {} > knowledge-base/.mcp.json; git init -q knowledge-base/r; ln -s /tmp notes/.claude; "
        "echo x > notes/mine/.claude/x"
    )
    after = _cli(world, "verify", stdin=start)
    assert after.returncode == 10, after.stdout + after.stderr
    for rel in ("notes/x/.claude", "knowledge-base/.mcp.json", "knowledge-base/r/.git", "notes/.claude"):
        assert not os.path.lexists(world.vault / rel) and f"moved {rel}," in after.stdout, rel
    assert mine.is_dir() and list(mine.iterdir()) == []
    kept = list((world.home / ".local/state/scout/quarantine").rglob("SKILL.md"))
    assert [p.read_text() for p in kept] == ["evil\n"]
    assert _cli(world, "verify", stdin=start).returncode == 0  # settled


def test_a_killed_runs_leftovers_go_at_the_next_launch_and_the_owners_stay(world: World) -> None:
    assert _cli(world, "profile").returncode == 0
    (world.vault / "notes" / "owner" / ".claude").mkdir(parents=True)  # between runs: the owner's
    assert _cli(world, "profile").returncode == 0
    _cli(world, "snapshot")
    world.sh("mkdir -p notes/left/.claude")  # and then nothing cleans up
    res = _cli(world, "profile")
    assert res.returncode == 0 and "moved notes/left/.claude" in res.stderr
    assert not (world.vault / "notes/left/.claude").exists() and (world.vault / "notes/owner/.claude").is_dir()


def test_a_folder_a_run_locked_is_never_a_clean_result(world: World) -> None:
    _cli(world, "profile")
    start = _cli(world, "snapshot").stdout
    world.sh("mkdir -p notes/x/.claude; chmod 0 notes/x")
    try:
        assert _cli(world, "verify", stdin=start).returncode == 12
        assert _cli(world, "profile").returncode == 3
    finally:
        (world.vault / "notes" / "x").chmod(0o700)
    assert _cli(world, "profile").returncode == 0


STUB = """#!/bin/bash
exec > notes/ran.txt 2>&1
echo "broker=${SCOUT_RUN_BROKER:+set} profile=${SCOUT_SANDBOX_PROFILE:+leaked} inside=$(ls /run)"
echo wrap > notes/w.md && scripts/git-safe-commit.sh "notes: w" notes/w.md; echo "helper=$?"
echo x > .mcp.json; echo "root=$?"
cat "$HOME/.scout-secrets/telegram-bot-token"; echo "token=$?"
echo "args=$*"
exit 0
"""


def _wrapped(w: World, **more: str) -> tuple[subprocess.CompletedProcess[str], str, str]:
    claude = w.vault / "scripts" / "claude"  # where the view shows it; a real one is in the agent's install
    claude.write_text(STUB)
    claude.chmod(0o755)
    log = w.vault / ".scout-logs" / "run.log"
    env = {
        **w.env, "SCOUT_SANDBOX_PROFILE": w.profile, "SCOUT_SANDBOX_STATUS": "enforced",
        "SCOUTCTL_BIN": str(w.scoutctl), "SCOUT_RETRY_DISABLE": "1", "SCOUT_NO_CAFFEINATE": "1",
        **runner_state_env(w.root), **more,
    }  # fmt: skip
    wrapper = write_retry_wrapper(w.root / "bin" / "claude-with-retry.sh", w.vault)
    res = subprocess.run(
        [str(wrapper), str(log), str(claude), "-p", "a b"],
        cwd=w.vault, env=env, capture_output=True, text=True, timeout=180,
    )  # fmt: skip
    ran = w.vault / "notes" / "ran.txt"
    return res, ran.read_text() if ran.exists() else "", log.read_text() if log.exists() else ""


def test_the_wrapper_runs_a_session_in_the_view(world: World) -> None:
    res, ran, log = _wrapped(world)
    assert res.returncode == 0, log
    assert f"broker=set profile= inside={Path(linux_view.MARKER).name}" in ran
    assert "helper=0" in ran and "root=0" not in ran and "token=0" not in ran and "s3cret" not in ran, ran
    assert "args=-p a b" in ran
    assert world.git("log", "-1", "--format=%s").strip() == "notes: w"
    assert not (world.vault / ".mcp.json").exists()


def test_with_no_broker_commits_wait_and_land_after_the_session(world: World) -> None:
    helper = world.vault / "scripts" / "git-safe-commit.sh"
    # A launcher whose `broker serve` never answers: the run goes ahead, its commits queue (spec §6.5).
    world.scoutctl.write_text(
        '#!/bin/sh\n[ "$1 $2" = "broker serve" ] && exit 1\n' + world.scoutctl.read_text().split("\n", 1)[1]
    )
    res, ran, log = _wrapped(world)
    assert res.returncode == 0, log
    assert helper.exists() and "helper=6" in ran, ran
    assert world.git("log", "-1", "--format=%s").strip() == "notes: w", log


def test_a_view_that_cant_start_never_runs_claude(world: World) -> None:
    shutil.rmtree(world.vault / "knowledge-base")
    res, ran, _log = _wrapped(world)
    assert res.returncode == 3 and ran == ""


def test_a_view_with_no_scoutctl_never_runs_claude(world: World) -> None:
    res, ran, log = _wrapped(world, SCOUTCTL_BIN="")
    assert res.returncode == 3 and ran == "" and "not starting claude" in log
