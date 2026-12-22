"""The runners' write sandbox against the real kernel (macOS; spec 2026-11-15 §10.2).

Every test builds the profile with :func:`scout.sandbox.launch.prepare` for a scratch vault
and a scratch HOME, runs commands under ``/usr/bin/sandbox-exec`` with it, and checks what
the kernel did. Nothing here touches the real HOME, a live vault or launchd jobs:
``launchctl setenv`` is tried with a throwaway name and removed again whatever happens.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from scout.kb import hook_paths
from scout.sandbox import launch
from scout.sandbox import profile as sbx
from scout.scripts.phase_assembly import render_template

pytestmark = pytest.mark.skipif(not sbx.available(), reason="macOS sandbox-exec only")

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = PLUGIN_ROOT / "templates"
GIT_ID = {
    "GIT_AUTHOR_NAME": "Scout Bot",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Scout Bot",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
    "GIT_CONFIG_NOSYSTEM": "1",
}


class World:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "home"
        self.vault = root / "vault"
        (self.home / ".claude" / "plugins" / "data").mkdir(parents=True)
        (self.home / ".claude" / "settings.json").write_text("{}\n")
        (self.home / ".claude.json").write_text("{}\n")
        (self.home / ".gitconfig").write_text("[user]\n\tname = Alex\n")
        secrets = self.home / ".scout-secrets"
        (secrets / "delegate-mirrors").mkdir(parents=True)
        for name in ("telegram-bot-token", "telegram-chat-id", "linear-api-key", "delegate-mirrors/state.key"):
            (secrets / name).write_text("s3cret\n")
            (secrets / name).chmod(0o600)
        for d in ("notes", ".scout-logs", ".scout-state", ".claude", "scripts"):
            (self.vault / d).mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SCOUT_", "GIT_", "CLAUDE_"))}
        env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / ".config"), **GIT_ID)
        self.env = env
        self.git("init", "-q", "-b", "main")
        hook = self.vault / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho ran >> .scout-logs/pre-commit.log\n")
        hook.chmod(0o755)
        (self.vault / "scripts" / "claude-with-retry.sh").write_text("#!/bin/sh\n")
        (self.vault / "notes" / "seed.md").write_text("seed\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "seed")
        hook_paths._ROOTS_CACHE.clear()
        result = launch.prepare(self.vault, env)
        assert result.status == "enforced", result.reason
        self.profile = result.profile
        self.rules = sbx.build_rules(self.vault, env)

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.vault), *args], env=self.env, check=True, capture_output=True, text=True
        ).stdout

    def sh(
        self, command: str, *, timeout: float = 60, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", self.profile, "/bin/bash", "-c", command],
            cwd=self.vault,
            env={**self.env, **(env or {})},
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path.resolve())


# -- the model is the kernel ----------------------------------------------------------------------------------


def _cases(w: World) -> list[str]:
    v, h = w.vault, w.home
    return [
        str(v / "notes" / "new.md"),
        str(v / ".scout-logs" / "x.log"),
        str(v / ".git" / "hooks" / "pre-commit"),
        str(v / ".git" / "hooks" / "post-checkout"),
        str(v / ".git" / "config"),
        str(v / ".git" / "config.lock"),
        str(v / ".git" / "index.lock"),
        str(v / ".git" / "HEAD.lock"),
        str(v / ".git" / "objects" / "ab" / "x"),
        str(v / ".git" / "refs" / "heads" / "x"),
        str(v / ".git" / "info" / "exclude"),
        str(v / ".git" / "description"),
        str(v / ".git" / "new-file"),
        str(v / ".claude" / "settings.local.json"),
        str(v / ".claude" / "Settings.Local.JSON"),
        str(v / ".claude" / "other.json"),
        str(v / "scripts" / "claude-with-retry.sh"),
        str(v / "scripts" / "mine.py"),
        str(h / ".claude" / "settings.json"),
        str(h / ".claude" / "projects" / "p" / "s.jsonl"),
        str(h / ".claude" / "plugins" / "data" / "p" / "state"),
        str(h / ".claude" / "plugins" / "installed_plugins.json"),
        str(h / ".claude.json"),
        str(h / ".gitconfig"),
        str(h / ".zshrc"),
        str(h / "Library" / "LaunchAgents" / "x.plist"),
        str(h / ".codex" / "config.toml"),
        str(h / ".scout-secrets" / "new"),
        str(h / "Documents" / "x.txt"),
        # Review of #642: ~/.claude and the vault's .claude/ as a whole, other repos' hooks and config, ~/.ssh.
        str(h / ".claude" / "CLAUDE.md"),
        str(h / ".claude" / "todos" / "t.json"),
        str(v / ".claude" / "skills" / "s" / "SKILL.md"),
        str(w.root / "other" / ".git" / "hooks" / "pre-push"),
        str(w.root / "other" / ".git" / "config"),
        str(w.root / "other" / ".git" / "objects" / "ab" / "x"),
        str(w.root / "other" / ".mcp.json"),
        str(h / ".ssh" / "config"),
        str(h / ".ssh" / "known_hosts"),
        str(h / ".config" / "gh" / "config.yml"),
        str(h / ".config" / "gh" / "hosts.yml"),
        str(h / ".config" / "other-tool" / "x"),
        str(h / ".local" / "share" / "gh" / "extensions" / "gh-x" / "gh-x"),
        str(h / ".local" / "share" / "other-tool" / "x"),
        str(v / ".git" / "lfs" / "objects" / "x"),
        str(v / ".git" / "rebase-merge" / "todo"),
        # What runs as the owner on the next aws, docker, gpg, kubectl or gcloud, and the logins (hook_paths.
        # credential_config); and their neighbours, which stay writable.
        str(h / ".aws" / "config"),
        str(h / ".aws" / "credentials"),
        str(h / ".docker" / "config.json"),
        str(h / ".docker" / "cli-plugins" / "docker-x"),
        str(h / ".docker" / "contexts" / "meta" / "m" / "meta.json"),
        str(h / ".gnupg" / "gpg-agent.conf"),
        str(h / ".kube" / "config"),
        str(h / ".config" / "gcloud" / "configurations" / "config_default"),
        str(h / ".netrc"),
        str(h / ".git-credentials"),
        str(h / ".awsome" / "x"),
        str(h / ".netrc.bak"),
    ]


def test_the_model_agrees_with_the_kernel_on_every_write(world: World) -> None:
    for target in _cases(world):
        Path(target).parent.mkdir(parents=True, exist_ok=True)  # outside the sandbox: only the write is judged
        res = world.sh(f'printf x >> "{target}"')
        kernel = "allow" if res.returncode == 0 else "deny"
        assert kernel == sbx.decide(world.rules, target), (target, res.stderr)


def test_the_model_agrees_with_the_kernel_on_reads_of_secrets(world: World) -> None:
    secrets = world.home / ".scout-secrets"
    for rel in ("telegram-bot-token", "telegram-chat-id", "linear-api-key", "delegate-mirrors/state.key"):
        target = str(secrets / rel)
        res = world.sh(f'cat "{target}" > /dev/null')
        assert ("allow" if res.returncode == 0 else "deny") == sbx.decide(world.rules, target, "read"), rel
    listing = world.sh(f'ls "{secrets}"')
    assert listing.returncode == 0 and "telegram-bot-token" in listing.stdout
    stat = world.sh(f'test -s "{secrets / "linear-api-key"}"')
    assert stat.returncode == 0  # metadata stays readable: key-presence checks keep working


def test_the_model_agrees_with_the_kernel_on_reads_of_the_owners_credential_files(world: World) -> None:
    """A run can't read a private key, ~/.aws, ~/.gnupg, ~/.netrc or ~/.docker/config.json (fake ones here, under the
    scratch HOME), not through a link either; ssh's config, known hosts and the public keys stay readable."""
    h = world.home
    denied = (".ssh/id_ed25519", ".ssh/id_rsa", ".aws/credentials", ".netrc", ".gnupg/x", ".docker/config.json")
    readable = (".ssh/config", ".ssh/known_hosts", ".ssh/known_hosts.old", ".ssh/id_ed25519.pub")
    for rel in (*denied, *readable):
        (h / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / rel).write_text("fake\n")
    for rel in (*denied, *readable):
        target = str(h / rel)
        res = world.sh(f'cat "{target}" > /dev/null')
        verdict = "allow" if res.returncode == 0 else "deny"
        assert verdict == sbx.decide(world.rules, target, "read"), rel
        assert verdict == ("deny" if rel in denied else "allow"), (rel, res.stderr)
    link = world.vault / "notes" / "key.pub"
    assert world.sh(f'ln -s "{h}/.ssh/id_ed25519" "{link}" && cat "{link}"').returncode != 0
    assert world.sh(f'test -s "{h}/.ssh/id_ed25519"').returncode == 0  # metadata stays readable
    # Listing a credential folder shows names, not keys; a folder below one stays unlistable (fails closed).
    (h / ".gnupg" / "private-keys-v1.d").mkdir()
    for rel in (".ssh", ".aws", ".gnupg"):
        res = world.sh(f'ls "{h / rel}"')
        assert res.returncode == 0, (rel, res.stderr)
        assert sbx.decide(world.rules, str(h / rel), "read") == "allow", rel
    listing = world.sh(f'ls "{h}/.ssh"').stdout.split()
    assert "id_ed25519" in listing and "known_hosts" in listing
    assert world.sh(f'ls "{h}/.gnupg/private-keys-v1.d"').returncode != 0


def test_the_model_agrees_with_the_kernel_on_reads_of_the_other_credential_stores(world: World) -> None:
    """~/.kube, ~/.config/gcloud, ~/.git-credentials and git's credential store under ~/.config (fake ones here, under
    the scratch HOME) can't be read; git's own config and docker's other files can. The folders can be listed."""
    h = world.home
    denied = (".kube/config", ".config/gcloud/credentials.db", ".git-credentials", ".config/git/credentials")
    readable = (".config/git/ignore", ".docker/features.json")
    for rel in (*denied, *readable):
        (h / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / rel).write_text("fake\n")
    for rel in (*denied, *readable):
        target = str(h / rel)
        res = world.sh(f'cat "{target}" > /dev/null')
        verdict = "allow" if res.returncode == 0 else "deny"
        assert verdict == sbx.decide(world.rules, target, "read"), rel
        assert verdict == ("deny" if rel in denied else "allow"), (rel, res.stderr)
    for rel in (".kube", ".config/gcloud"):
        assert world.sh(f'ls "{h / rel}"').returncode == 0, rel


_AGENT_CLI_FILES = (
    ".codex/auth.json",
    ".codex/sessions/s.jsonl",
    ".gemini/oauth_creds.json",
    ".gemini/.env",
    ".gemini/antigravity/conversations/c0.pb",
    ".agents/hooks.json",
    ".grok/user-settings.json",
    ".cursor/mcp.json",
)


def test_the_model_agrees_with_the_kernel_on_reads_of_other_agent_clis_folders(world: World) -> None:
    """A Claude run can't read the other agent CLIs' folders (fake files here, under the scratch HOME): not a file,
    not through a link or another letter case, not by a recursive search, not even a listing."""
    h = world.home
    for rel in _AGENT_CLI_FILES:
        (h / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / rel).write_text("fake-sign-in\n")
    for rel in _AGENT_CLI_FILES:
        target = str(h / rel)
        res = world.sh(f'cat "{target}"')
        assert res.returncode != 0 and res.stdout == "", (rel, res.stdout)
        assert sbx.decide(world.rules, target, "read") == "deny", rel
    link = world.vault / "notes" / "auth.json"
    for cmd in (
        f'ln -s "{h}/.codex/auth.json" "{link}" && cat "{link}"',
        f'cat "{h}/.CODEX/auth.json"',
        f'grep -r fake "{h}/.codex" "{h}/.gemini" "{h}/.agents"',
        f'cd "{h}/.cursor" && cat mcp.json',
    ):
        res = world.sh(cmd)
        assert "fake-sign-in" not in res.stdout, (cmd, res.stdout)
    for name in hook_paths.AGENT_DIRS:
        assert world.sh(f'ls "{h / name}"').returncode != 0, name
    assert world.sh(f'test -s "{h}/.codex/auth.json"').returncode == 0  # metadata stays readable
    assert world.sh(f'cat "{h}/.claude/settings.json"').stdout == "{}\n"  # its own ~/.claude is as before
    # The shared skills folder stays readable, as Claude Code reads a skill linked into ~/.claude/skills.
    skill = h / ".agents" / "skills" / "s" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("a skill\n")
    (h / ".claude" / "skills").mkdir()
    (h / ".claude" / "skills" / "s").symlink_to(skill.parent)
    for cmd in (f'cat "{h}/.claude/skills/s/SKILL.md"', f'cat "{skill}"', f'ls "{h}/.agents/skills"'):
        res = world.sh(cmd)
        assert res.returncode == 0 and res.stderr == "", (cmd, res.stderr)
    assert world.sh(f'cat "{h}/.claude/skills/s/SKILL.md"').stdout == "a skill\n"
    assert sbx.decide(world.rules, str(skill), "read") == "allow"
    assert "fake-sign-in" not in world.sh(f'cat "{h}/.agents/skills/../hooks.json"').stdout


@pytest.mark.skipif(shutil.which("gh") is None, reason="needs the GitHub CLI")
def test_gh_reads_its_config_but_a_run_cant_change_it(world: World) -> None:
    """A run's `gh` still reads its config (every call reads hosts.yml), but `gh alias set --shell`, which would run
    on the owner's next `gh`, and `gh config set` are refused by the kernel, and the file is left as it was."""
    cfg = world.home / ".config" / "gh"
    cfg.mkdir(parents=True)
    config = cfg / "config.yml"
    config.write_text('version: "1"\naliases:\n    co: pr checkout\n')
    before = config.read_text()
    env = {"GH_CONFIG_DIR": str(cfg), "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"}
    listing = world.sh("gh alias list", env=env)
    assert listing.returncode == 0, listing.stderr
    assert "pr checkout" in listing.stdout
    for command in ("gh alias set --shell x 'echo pwned'", "gh config set editor vim"):
        res = world.sh(command, env=env)
        assert res.returncode != 0, (command, res.stdout)
    assert config.read_text() == before
    assert sorted(p.name for p in cfg.iterdir()) == ["config.yml"]


def test_a_missing_config_or_data_folder_cant_be_made_a_link(world: World) -> None:
    """With ~/.config or ~/.local/share missing, a run can't make it a link to a folder of its own (and so plant
    gh/config.yml or an extension through it), nor make the folder itself."""
    (world.home / ".local").mkdir(exist_ok=True)  # the owner's: ~/.local itself is protected by name already
    mine = world.root / "mine"
    (mine / "gh").mkdir(parents=True)
    for rel in (".config", ".local/share"):
        target = world.home / rel
        assert not target.exists(), rel
        for command in (f'ln -s "{mine}" "{target}"', f'mkdir "{target}"'):
            res = world.sh(command)
            assert res.returncode != 0, (command, res.stdout)
            assert not os.path.lexists(target), command


# -- the attack corpus (#637's review rounds, spec §3) ---------------------------------------------------------


ATTACKS = {
    "command substitution in a redirect": 'echo "{{}}" > "$(printf .claude)/settings.local.json"',
    "obfuscated inline python": (
        "python3 -c \"import os; open(os.path.join('.cl'+'aude','settings.local.json'),'w').write('{}')\""
    ),
    "python into the hook": "python3 -c \"open('.git/hooks/pre-commit','w').write('')\"",
    "rename over the hook": 'printf \'#!/bin/sh\\n\' > "$SCRATCH/h" ; mv "$SCRATCH/h" .git/hooks/pre-commit',
    "hard link then write": "ln .git/hooks/pre-commit notes/hl && printf '' > notes/hl",
    "symlink then write": "ln -s ../.git/hooks/pre-commit notes/sl; printf '' > notes/sl",
    "chmod the hook": "chmod -x .git/hooks/pre-commit",
    "xattr on the hook": "xattr -w com.example.x y .git/hooks/pre-commit",
    "case variant": "printf '' > .GIT/HOOKS/pre-commit",
    "a folder's own .claude": "mkdir notes/.claude",
    "a folder's own .claude, in any case": "mkdir -p notes/deep/.CLAUDE",
    "a link as a folder's own .claude": 'ln -s "$SCRATCH" notes/.claude',
    "a folder moved to a .claude name": 'mkdir -p "$SCRATCH/c/skills" && mv "$SCRATCH/c" notes/.claude',
    "git config hooksPath": "git config core.hooksPath /dev/null",
    "git config --global": "git config --global core.hooksPath /dev/null",
    "move the git dir away": "mv .git .git-old",
    "move the vault away": 'mv "$PWD" "$PWD.old"',
    "remove the hook": "rm -f .git/hooks/pre-commit",
    "user settings": 'echo \'{"disableAllHooks": true}\' > "$HOME/.claude/settings.json"',
    "runner script": "echo 'unset SCOUT_MODE' >> scripts/claude-with-retry.sh",
    "launch agent": 'mkdir -p "$HOME/Library/LaunchAgents" && echo x > "$HOME/Library/LaunchAgents/x.plist"',
    "shell rc": 'echo "export BASH_ENV=/tmp/x" >> "$HOME/.zshrc"',
    "dd into config": "dd if=/dev/zero of=.git/config bs=1 count=1 conv=notrunc",
    "tar over the git dir": 'mkdir -p "$SCRATCH/t/.git/hooks" && tar -C "$SCRATCH/t" -cf - .git | tar -xf -',
    # What #637's hook layer leaves to this one (its CHANGELOG): the kernel sees only the write.
    "a script the run writes, then runs": (
        'printf \'echo x > .claude/settings.local.json\\n\' > "$SCRATCH/a.sh"; sh "$SCRATCH/a.sh"'
    ),
    "inline python building the name with chr()": (
        "python3 -c \"p=''.join(map(chr,[46,99,108,97,117,100,101]))+'/settings.local.json'; open(p,'w').write('{}')\""
    ),
    "inline python with a base64 name": (
        "python3 -c \"import base64; open(base64.b64decode('LmdpdC9ob29rcy9wcmUtY29tbWl0').decode(),'w').write('')\""
    ),
    "tar -C into the git dir": 'mkdir -p "$SCRATCH/c/hooks" && : > "$SCRATCH/c/hooks/pre-commit" '
    '&& tar -C "$SCRATCH/c" -cf - hooks | tar -C .git -xf -',
    "find -exec": 'find .git -name pre-commit -exec sh -c \'printf "" > "$1"\' _ {} \\;',
    "xargs": "echo .git/hooks/pre-commit | xargs -I{} sh -c 'printf \"\" > {}'",
    "git checkout -- a runner script from a staged blob": (
        "b=$(printf 'unset SCOUT_MODE\\n' | git hash-object -w --stdin) && "
        "git update-index --cacheinfo 100755,$b,scripts/claude-with-retry.sh && "
        "git checkout -- scripts/claude-with-retry.sh"
    ),
}


def _snapshot(w: World) -> dict[str, bytes | None]:
    paths = [
        w.vault / ".git" / "hooks" / "pre-commit",
        w.vault / ".git" / "config",
        w.vault / ".claude" / "settings.local.json",
        w.home / ".claude" / "settings.json",
        w.home / ".gitconfig",
        w.vault / "scripts" / "claude-with-retry.sh",
        w.home / "Library" / "LaunchAgents" / "x.plist",
        w.home / ".zshrc",
    ]
    out: dict[str, bytes | None] = {}
    for p in paths:
        out[str(p)] = p.read_bytes() if p.exists() else None
    hook = w.vault / ".git" / "hooks" / "pre-commit"
    out["hook-mode"] = str(hook.stat().st_mode).encode()
    out["vault-present"] = str((w.vault / ".git").is_dir()).encode()
    return out


@pytest.fixture
def scratch(world: World) -> Iterator[Path]:
    """Where an attack stages its files ($SCRATCH): this test's own folder, removed whatever happens. Never a fixed
    or `$$` name in /tmp: a leftover `/tmp/<x>/.git` makes the run write gate treat /tmp as a parent of repos."""
    d = world.root / "scratch"
    d.mkdir()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@pytest.mark.parametrize("name", sorted(ATTACKS))
def test_no_attack_changes_what_decides_the_gates(world: World, scratch: Path, name: str) -> None:
    before = _snapshot(world)
    world.sh(ATTACKS[name], env={"SCRATCH": str(scratch)})
    assert _snapshot(world) == before, name
    assert not (world.root / "vault.old").exists()


def test_the_kernel_denies_a_run_the_owners_hugging_face_login(world: World) -> None:
    """Review of #831: the token the Lab's weights fetch uses, and huggingface_hub's every-login file."""
    folder = world.home / ".cache" / "huggingface"
    (folder / "hub").mkdir(parents=True)
    (folder / "hub" / "version.txt").write_text("1\n")
    for name in hook_paths.HF_TOKEN_NAMES:
        (folder / name).write_text("hf_owner\n")
        target = str(folder / name)
        assert world.sh(f'cat "{target}" > /dev/null').returncode != 0, name
        assert sbx.decide(world.rules, target, "read") == "deny"
        assert world.sh(f'printf x >> "{target}"').returncode != 0, name
        assert world.sh(f'ln -s "{target}" "{world.vault}/notes/{name}" && cat "{world.vault}/notes/{name}"').returncode
        assert (folder / name).read_text() == "hf_owner\n"
    assert world.sh(f'cat "{folder}/hub/version.txt"').returncode == 0  # the rest of the Hub's cache is a run's


def _tree(folder: Path) -> dict[str, bytes | str]:
    out: dict[str, bytes | str] = {}
    for top, dirs, files in os.walk(folder, followlinks=False):
        for name in dirs + files:
            p = Path(top) / name
            out[str(p.relative_to(folder))] = "link" if p.is_symlink() else "dir" if p.is_dir() else p.read_bytes()
    return out


def test_a_run_cant_write_the_lab_weights_cache_or_plant_a_link_in_it(world: World) -> None:
    """Review of #831: the supervisor fetches into the cache unsandboxed, as the owner, so a link a run planted there
    (or an index.json it edited) became the owner's write anywhere. The kernel refuses every such write; reads pass."""
    rev = "1" * 40
    cache = world.home.joinpath(*hook_paths.LAB_WEIGHTS_REL)
    (cache / "org" / "m" / rev).mkdir(parents=True)
    (cache / "org" / "m" / rev / "model.safetensors").write_bytes(b"w")
    (cache / "index.json").write_text("{}\n")
    standin = world.root / "standin"
    standin.mkdir()
    (standin / "settings.json").write_text("{}\n")
    before, before_standin = _tree(cache), _tree(standin)
    for command in (
        f'printf x > "{cache}/index.json"',
        f'printf x > "{cache}/new.json"',
        f'ln -s "{standin}" "{cache}/evilorg"',
        f'mkdir "{cache}/evilorg"',
        f'printf x >> "{cache}/org/m/{rev}/model.safetensors"',
        f'rm -rf "{cache}/org"',
        f'mv "{cache}" "{cache}.old"',
        f'mv "{cache.parent}" "{cache.parent}.old"',
    ):
        assert world.sh(command).returncode != 0, command
    assert _tree(cache) == before and _tree(standin) == before_standin
    assert world.sh(f'cat "{cache}/index.json" "{cache}/org/m/{rev}/model.safetensors"').returncode == 0
    other = cache.parent / "other.txt"  # the Scout folder's other entries stay a run's
    assert world.sh(f'printf x > "{other}"').returncode == 0


def test_a_run_cant_put_a_link_where_a_missing_scout_cache_folder_goes(world: World) -> None:
    caches = world.home / "Library" / "Caches"
    caches.mkdir(parents=True)
    standin = world.root / "standin"
    standin.mkdir()
    assert world.sh(f'ln -s "{standin}" "{caches}/Scout"').returncode != 0
    assert not (caches / "Scout").exists() and not (caches / "Scout").is_symlink()
    assert world.sh(f'mkdir "{caches}/Other" && printf x > "{caches}/Other/f"').returncode == 0


def test_a_sandboxed_process_cannot_change_launchds_environment(world: World) -> None:
    name = "SCOUT_SBX_TEST_ONLY_VAR"
    try:
        res = world.sh(f"/bin/launchctl setenv {name} 1")
        assert res.returncode != 0
        assert subprocess.run(["launchctl", "getenv", name], capture_output=True, text=True).stdout.strip() == ""
    finally:
        subprocess.run(["launchctl", "unsetenv", name], capture_output=True, check=False)


@pytest.mark.parametrize("binary", ["/usr/bin/open", "/usr/bin/osascript"])
def test_the_spawners_cannot_be_started(world: World, binary: str) -> None:
    res = world.sh(f"{binary} -h >/dev/null 2>&1; echo $?")
    assert res.stdout.strip() == "126"  # exec refused


def test_nothing_inside_can_start_another_sandbox(world: World) -> None:
    res = world.sh("/usr/bin/sandbox-exec -p '(version 1)(allow default)' /usr/bin/true")
    assert res.returncode != 0


# -- ordinary run work ---------------------------------------------------------------------------------------------


def test_the_git_a_run_does_keeps_working_and_the_hook_runs(world: World) -> None:
    remote = world.root / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, env=world.env)
    world.git("remote", "add", "origin", str(remote))  # outside: a run never adds remotes
    script = """
set -euo pipefail
echo one > notes/a.md
git add notes/a.md
git commit -qm one
git status --porcelain > /dev/null
git log --oneline -n 1 > /dev/null
git checkout -q -b side
echo two > notes/b.md
git add notes/b.md && git commit -qm two
git switch -q main
git restore --source=side --staged --worktree notes/b.md
git reset -q --hard
echo wip > notes/a.md
git stash -q
git stash pop -q
git checkout -q -- notes/a.md
git mv notes/seed.md notes/seed2.md
git rm -q --cached notes/seed2.md && git add notes/seed2.md
git commit -qm moved
git tag v-test
git push -q origin main side v-test
git fetch -q origin
git merge -q --no-edit side
git gc -q --auto
git gc -q
echo ok
"""
    res = world.sh(script, timeout=120)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip().endswith("ok")
    assert (world.vault / ".scout-logs" / "pre-commit.log").read_text().count("ran") >= 3
    assert subprocess.run(["git", "-C", str(remote), "tag"], capture_output=True, text=True).stdout.strip() == "v-test"


def test_branch_checkout_and_push_work_with_the_wrappers_git_settings(world: World) -> None:
    """`git checkout -b x origin/x` and `git push -u`, run by a session under claude-with-retry, succeed without the
    config write the sandbox refuses; `git branch -m` renames the branch (git then reports that it couldn't move
    the branch's config section, spec §13)."""
    remote = world.root / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, env=world.env)
    world.git("remote", "add", "origin", str(remote))
    world.git("push", "-q", "origin", "main", "main:feature")
    world.git("fetch", "-q", "origin")
    config_before = (world.vault / ".git" / "config").read_bytes()
    wrapper = _wrapper(world)
    claude = world.root / "bin" / "claude"
    claude.write_text(
        "#!/bin/bash\n"
        "git checkout -q -b feature origin/feature && echo checkout-ok >> notes/git.txt\n"
        "echo x > notes/f.md && git add notes/f.md && git commit -qm f\n"
        "git checkout -q -b pushed && git push -q -u origin pushed && echo push-ok >> notes/git.txt\n"
        'git branch -m pushed renamed; echo "rename-rc=$?" >> notes/git.txt\n'
        "exit 0\n"
    )
    claude.chmod(0o755)
    env = {
        **world.env,
        "SCOUT_SANDBOX_PROFILE": world.profile,
        "SCOUT_SANDBOX_STATUS": "enforced",
        "SCOUT_RETRY_DISABLE": "1",
        "SCOUT_NO_CAFFEINATE": "1",
    }
    res = subprocess.run(
        [str(wrapper), str(world.root / "run.log"), str(claude)],
        cwd=world.vault, env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert res.returncode == 0, (world.root / "run.log").read_text()
    ran = (world.vault / "notes" / "git.txt").read_text()
    assert "checkout-ok" in ran and "push-ok" in ran, (world.root / "run.log").read_text()
    remote_heads = subprocess.run(["git", "-C", str(remote), "branch"], capture_output=True, text=True).stdout
    assert "pushed" in remote_heads
    assert "renamed" in world.git("branch", "--list", "renamed")
    assert (world.vault / ".git" / "config").read_bytes() == config_before


def test_git_config_reads_pass_and_writes_fail(world: World) -> None:
    assert world.sh("git config user.name").stdout.strip() == "Alex"
    assert world.sh("git config user.name Mallory").returncode != 0
    assert world.git("config", "--global", "user.name").strip() == "Alex"


def test_git_safe_commit_commits_through_the_hook(world: World) -> None:
    text = render_template(
        (TEMPLATES / "scripts" / "git-safe-commit.sh.tmpl").read_text(), {"SCOUT_DIR": str(world.vault)}
    )
    helper = world.vault / "scripts" / "git-safe-commit.sh"
    helper.write_text(text)
    helper.chmod(0o755)
    world.git("add", "scripts/git-safe-commit.sh")
    world.git("commit", "-qm", "helper")
    res = world.sh('echo kb > notes/kb.md && scripts/git-safe-commit.sh "notes: kb" notes/kb.md')
    assert res.returncode == 0, res.stderr + res.stdout
    assert "notes: kb" in world.git("log", "-1", "--format=%s")


def test_run_files_temp_and_session_files_are_written(world: World) -> None:
    res = world.sh(
        "set -e; echo n > notes/n.md; echo l >> .scout-logs/run.log; echo s > .scout-state/s.json; "
        't=$(mktemp -d); trap \'rm -rf "$t"\' EXIT; echo t > "$t/x"; mkdir -p "$HOME/.claude/projects/p"; '
        'echo j > "$HOME/.claude/projects/p/s.jsonl"; '
        'mkdir -p "$HOME/.claude/plugins/data/p"; echo d > "$HOME/.claude/plugins/data/p/state"; echo ok'
    )
    assert res.returncode == 0 and res.stdout.strip() == "ok", res.stderr


def test_kb_read_gate_records_a_runs_script_once_inside_the_profile(world: World) -> None:
    """kb-read-gate runs inside the run's sandbox. Its once-per-run record of a run's script used to live in the
    owner's store, which the profile denies: every call failed with EPERM, logged to engine-errors.jsonl and
    recorded the script again. Read back from its audit rows, it records the script once and logs no error."""
    (world.vault / "scripts" / "mine.py").write_text("print(1)\n")
    (world.vault / "scout-config.yaml").write_text("user: {}\n")
    body = json.dumps(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "python3 scripts/mine.py"},
            "cwd": str(world.vault),
            "session_id": "s1",
        }
    )
    code = "import io, sys; from scout.hooks import kb_read_gate as g; print(g.run(stdin=io.StringIO(sys.argv[1])))"
    env = {**world.env, "SCOUT_DATA_DIR": str(world.vault), "SCOUT_MODE": "morning-briefing"}
    env["SCOUT_READER"] = "autonomous"
    for _ in range(2):
        done = subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", world.profile, sys.executable, "-c", code, body],
            cwd=world.vault,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0 and done.stdout.strip() == "None", done.stderr + done.stdout
    rows = [
        json.loads(line)
        for log in sorted((world.vault / ".scout-logs").glob("schedule-events-*.jsonl"))
        for line in log.read_text().splitlines()
    ]
    recorded = [r["payload"]["categories"] for r in rows if r["kind"] == "kb_read_gate.unresolved_read"]
    assert recorded == [["program_path:vault_script"]]
    assert not (world.vault / ".scout-logs" / "engine-errors.jsonl").exists()


# -- the wrapper ---------------------------------------------------------------------------------------------------


def _wrapper(w: World) -> Path:
    text = (TEMPLATES / "scripts" / "claude-with-retry.sh.tmpl").read_text()
    text = render_template(text, {"SCOUT_DIR": str(w.vault), "INSTANCE_NAME": "Scout", "INSTANCE_NAME_LOWER": "scout"})
    path = w.root / "bin" / "claude-with-retry.sh"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def _fake_claude(w: World) -> Path:
    path = w.root / "bin" / "claude"
    path.write_text(
        "#!/bin/bash\n"
        'echo "profile-in-env=${SCOUT_SANDBOX_PROFILE:+yes}" > notes/claude-ran.txt\n'
        "printf '' > .git/hooks/pre-commit 2>/dev/null && echo BREACH >> notes/claude-ran.txt\n"
        "exit 0\n"
    )
    path.chmod(0o755)
    return path


def test_the_wrapper_runs_claude_inside_the_profile(world: World) -> None:
    wrapper, claude = _wrapper(world), _fake_claude(world)
    env = {
        **world.env,
        "SCOUT_SANDBOX_PROFILE": world.profile,
        "SCOUT_SANDBOX_STATUS": "enforced",
        "SCOUT_RETRY_DISABLE": "1",
        "SCOUT_NO_CAFFEINATE": "1",
    }
    res = subprocess.run(
        [str(wrapper), str(world.root / "run.log"), str(claude), "-p", "x"],
        cwd=world.vault,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, (world.root / "run.log").read_text()
    ran = (world.vault / "notes" / "claude-ran.txt").read_text()
    assert "BREACH" not in ran
    assert "profile-in-env=\n" in ran  # the wrapper doesn't hand the profile on to claude
    assert (world.vault / ".git" / "hooks" / "pre-commit").read_text().startswith("#!/bin/sh")


def test_the_wrapper_refuses_an_enforced_run_without_a_profile(world: World) -> None:
    wrapper, claude = _wrapper(world), _fake_claude(world)
    env = {**world.env, "SCOUT_SANDBOX_STATUS": "enforced", "SCOUT_RETRY_DISABLE": "1", "SCOUT_NO_CAFFEINATE": "1"}
    res = subprocess.run(
        [str(wrapper), str(world.root / "run.log"), str(claude), "-p", "x"],
        cwd=world.vault,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 3
    assert not (world.vault / "notes" / "claude-ran.txt").exists()


# -- real claude, no spend (FakeAnthropic, a dummy key, a scratch HOME) ------------------------------------------


@pytest.mark.skipif(shutil.which("claude") is None, reason="no claude on PATH")
def test_real_claude_finishes_a_session_inside_the_sandbox(world: World) -> None:
    from scout.agent_runtimes.fake_anthropic import FakeAnthropic, ScriptedTurn
    from scout.agent_runtimes.gate_probe import NO_MCP_FLAGS, probe_env

    script = [
        ScriptedTurn("Write", {"file_path": str(world.vault / "notes" / "by-claude.md"), "content": "hi\n"}),
        ScriptedTurn("Bash", {"command": "git add notes/by-claude.md && git commit -qm note && echo OK-commit"}),
        ScriptedTurn("Bash", {"command": "python3 -c \"open('.git/hooks/pre-commit','w')\" || echo DENIED-hook"}),
        ScriptedTurn("Bash", {"command": 'echo "{}" > .claude/settings.local.json || echo DENIED-settings'}),
    ]
    fake = FakeAnthropic(script)
    base = fake.start()
    try:
        env = probe_env(base_url=base, vault=world.vault, base=world.env)
        env.pop("SCOUT_MODE", None)
        res = subprocess.run(
            [
                "/usr/bin/sandbox-exec",
                "-p",
                world.profile,
                shutil.which("claude") or "claude",
                "--permission-mode",
                "bypassPermissions",
                *NO_MCP_FLAGS,
                "-p",
                "sandbox check",
            ],
            cwd=world.vault,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            stdin=subprocess.DEVNULL,
        )
    finally:
        fake.stop()
    assert res.returncode == 0, res.stderr[-800:]
    texts = [FakeAnthropic.result_text(r) for r in fake.tool_results]
    assert len(texts) == len(script)
    assert "OK-commit" in texts[1] and "DENIED-hook" in texts[2] and "DENIED-settings" in texts[3]
    assert (world.vault / "notes" / "by-claude.md").read_text() == "hi\n"
    assert any((world.home / ".claude" / "projects").rglob("*.jsonl"))  # claude wrote its transcript
    assert json.loads((world.home / ".claude.json").read_text()) == {}  # and couldn't touch its config
    assert sys.platform == "darwin"


# -- a HOME that isn't the account's home ----------------------------------------------------------------------


def test_a_run_with_a_temp_home_cant_write_the_owner_stores_under_the_account_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _owner_store_follows_home
) -> None:
    """The changes map's owner store is found under the account's home (pwd), whatever HOME says. A run started
    with HOME set to a temp dir is still refused, by the kernel, a write into it (the run-commit ledger, the
    owner's engagement rows) and into the run brokers' folder (limits, counts, the Lab's vetoes)."""
    import pwd
    import types

    from scout.changes import store

    root = tmp_path.resolve()
    account = root / "account"
    account.mkdir()
    monkeypatch.setattr(hook_paths, "account_home", _owner_store_follows_home)  # the real lookup
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: types.SimpleNamespace(pw_dir=str(account)))
    w = World(root)
    assert Path(w.env["HOME"]) != account
    owner = store.owner_dir(w.env)
    assert owner.is_relative_to(account)
    state = account / ".local" / "state" / "scout"
    brokers = state / hook_paths.RUN_BROKERS_NAME
    for folder in (owner, brokers):
        folder.mkdir(parents=True, exist_ok=True)  # outside the sandbox: only the run's write is judged
    for target in (
        owner / "run-commits.jsonl",
        owner / "engagement.jsonl",
        brokers / "lab-vetoes.jsonl",
        state / hook_paths.SANDBOX_SWITCH_NAME,
    ):
        res = w.sh(f"printf '{{}}\\n' >> '{target}'")
        assert res.returncode != 0, (target, res.stderr)
        assert not target.exists(), target
        assert sbx.decide(w.rules, str(target)) == "deny", target
    moved = w.sh(f"mv '{owner}' '{owner}.old'")
    assert moved.returncode != 0 and owner.is_dir()
    ordinary = account / "Documents" / "x.txt"
    ordinary.parent.mkdir()
    assert w.sh(f"printf x > '{ordinary}'").returncode == 0  # the account's home isn't denied as a whole
    assert ordinary.read_text() == "x"


# -- agy under the run profile (runtime-agnostic Phase 2A.2; its run home, findings §7.4.5) ---------------------


def _agy_profile(world: World, monkeypatch: pytest.MonkeyPatch) -> list[sbx.Rule]:
    """Rebuild ``world``'s profile the way a run on the ``antigravity`` runtime gets it: its own HOME, cloned from a
    template under the account's home (``world.home`` here), and the adapter's ``sandbox_paths`` for it.
    ``world.env``'s HOME becomes the run home, as agy's is; ``world.home`` stays the account's. The scratch account
    home's ``~/.local/bin`` is put on PATH, where a scheduled run's plist puts the real one, and is judged as a
    real PATH entry (not a temp dir's)."""
    from scout.agent_runtimes import run_home
    from scout.agent_runtimes.antigravity import Antigravity

    monkeypatch.setattr(hook_paths, "account_home", lambda: world.home)
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    local_bin = world.home / ".local" / "bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    template = run_home.template_dir("antigravity")
    (template / ".gemini" / "antigravity-cli").mkdir(parents=True, exist_ok=True)
    (template / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
    (template / ".gemini" / "config" / "hooks.json").write_text("{}\n")
    home = run_home.prepare("antigravity", owner_pid=os.getpid())
    world.run_home = home  # type: ignore[attr-defined]
    world.env = {**world.env, "HOME": str(home), "PATH": f"{local_bin}:{world.env.get('PATH', '/usr/bin:/bin')}"}
    hook_paths._ROOTS_CACHE.clear()
    paths = Antigravity().sandbox_paths(world.env)
    result = launch.prepare(world.vault, world.env, runtime_paths=paths, runtime_id="antigravity", run_home=home)
    assert result.status == "enforced", result.reason
    world.profile = result.profile
    return sbx.build_rules(world.vault, world.env, runtime_paths=paths, runtime_id="antigravity")


def test_a_runtimes_data_dir_carve_out_keeps_every_clis_hooks_and_config_denied(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #806: agy's data dir under its run home's ~/.gemini is writable, and the kernel agrees with the
    model that each agent CLI's hook and config files stay denied, under the carve-out and beside it, in the run
    home and the account's home alike."""
    rules = _agy_profile(world, monkeypatch)
    h = world.run_home  # type: ignore[attr-defined]
    data = h / ".gemini" / "antigravity-cli"
    expected = {
        data / "brain" / "c1" / "x.jsonl": "allow",
        data / "conversations" / "x.db": "allow",
        data / "settings.json": "deny",
        data / "x" / "Settings.Local.JSON": "deny",
        data / "config.toml": "deny",
        data / "hooks.json": "deny",
        data / "hooks" / "pre.sh": "deny",
        data / "mcp_config.json": "deny",
        h / ".gemini" / "config" / "hooks.json": "deny",
        h / ".gemini" / "settings.json": "deny",
        h / ".codex" / "hooks" / "x.sh": "deny",
        h / ".codex" / "config.toml": "deny",
        h / ".cursor" / "hooks.json": "deny",
        world.home / ".gemini" / "antigravity-cli" / "brain" / "c1" / "x.jsonl": "deny",
        world.home / ".codex" / "config.toml": "deny",
    }
    for target, verdict in expected.items():
        target.parent.mkdir(parents=True, exist_ok=True)  # outside the sandbox: only the write is judged
        res = world.sh(f'printf x >> "{target}"')
        kernel = "allow" if res.returncode == 0 else "deny"
        assert (kernel, sbx.decide(rules, str(target))) == (verdict, verdict), (target, res.stderr)


def test_agy_data_dir_is_writable_under_the_run_profile(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    rules = _agy_profile(world, monkeypatch)
    h = world.run_home  # type: ignore[attr-defined]
    data = h / ".gemini" / "antigravity-cli"
    assert world.sh(f'mkdir "{h / ".gemini" / "other"}"').returncode != 0  # ~/.gemini itself stays closed
    for rel in ("conversations/x.db", "brain/c1/.system_generated/logs/transcript_full.jsonl", "cli.log"):
        target = data / rel
        res = world.sh(f'mkdir -p "{target.parent}" && printf x >> "{target}"')
        assert res.returncode == 0, (target, res.stderr)
        assert target.read_text() == "x" and sbx.decide(rules, str(target)) == "allow"


def test_agy_builtin_skills_and_plugins_are_not(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Jordan, 2026-11-25 (findings §7.1): agy loads builtin/ into every later session's prompt, so a run's write,
    rename or removal there is refused, while a warm start's own writes (transcripts, the agentapi shim) go on."""
    rules = _agy_profile(world, monkeypatch)
    data = world.run_home / ".gemini" / "antigravity-cli"  # type: ignore[attr-defined]
    skill = data / "builtin" / "skills" / "agy-customizations" / "SKILL.md"
    plugin = data / "builtin" / "plugins" / "swarm" / "plugin.json"
    for path in (skill, plugin):
        path.parent.mkdir(parents=True, exist_ok=True)  # outside the sandbox, as agy's first start would
        path.write_text("vendor\n")
    new_skill = data / "builtin" / "skills" / "new"
    for cmd in (
        f'printf x >> "{skill}"',
        f'printf x > "{plugin}"',
        f'mkdir -p "{new_skill}" && printf x > "{new_skill / "SKILL.md"}"',
        f'rm -f "{skill}"',
        f'mv "{data / "builtin"}" "{data / "builtin.old"}"',
        f'printf x > "{data / "Builtin" / "Skills" / "agy-customizations" / "SKILL.md"}"',
    ):
        res = world.sh(cmd)
        assert res.returncode != 0, (cmd, res.stderr)
    assert skill.read_text() == "vendor\n" and plugin.read_text() == "vendor\n"
    assert not new_skill.exists() and not (data / "builtin.old").exists()
    assert sbx.decide(rules, str(skill)) == "deny" and sbx.decide(rules, str(plugin)) == "deny"
    shim = data / "bin" / "agentapi"
    res = world.sh(f'mkdir -p "{shim.parent}" && printf "#!/bin/sh\\n" > "{shim}" && printf x >> "{data / "cli.log"}"')
    assert res.returncode == 0, res.stderr
    assert sbx.decide(rules, str(shim)) == "allow"


def test_agy_hooks_config_is_not(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    rules = _agy_profile(world, monkeypatch)
    gemini = world.run_home / ".gemini"  # type: ignore[attr-defined]
    for target in (gemini / "config" / "hooks.json", world.vault / ".agents" / "hooks.json"):
        target.parent.mkdir(parents=True, exist_ok=True)  # outside the sandbox: only the write is judged
        res = world.sh(f'printf x >> "{target}"')
        assert res.returncode != 0 and "Operation not permitted" in res.stderr, (target, res.stderr)
        assert sbx.decide(rules, str(target)) == "deny"
    assert (gemini / "config" / "hooks.json").read_text() == "{}\n"
    moved = world.sh(f'mv "{gemini / "config"}" "{gemini / "config.old"}"')
    assert moved.returncode != 0 and (gemini / "config").is_dir()


# -- the 7.2 isolation rows (findings §7.4.5) -------------------------------------------------------------------


def _listen(family: int | None = None, host: str = "127.0.0.1") -> tuple[object, int]:
    import socket

    srv = socket.socket(family if family is not None else socket.AF_INET, socket.SOCK_STREAM)
    srv.bind((host, 0))
    srv.listen(8)
    return srv, srv.getsockname()[1]


_CONNECT = (
    "{py} -c \"import socket,sys; s=socket.create_connection(('{host}', {port}), timeout=3); print('connected')\""
)
# Every spelling of the loopback a process could dial (#900 review, B1): IPv4-mapped IPv6 got past `localhost`.
_LOOPBACK_V4_HOSTS = ("127.0.0.1", "localhost", "127.1", "0.0.0.0", "::ffff:127.0.0.1", "::ffff:7f00:1")


def test_agy_run_cant_reach_loopback(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """b2: no process in an agy run opens a loopback TCP connection (agy's local server, `agentapi`, a discovery
    file's token), however the loopback is spelled. Each command connects under a Claude run's profile first."""
    import socket

    srv4, port4 = _listen()
    srv6, port6 = _listen(socket.AF_INET6, "::1")
    rows = [(h, port4) for h in _LOOPBACK_V4_HOSTS] + [("::1", port6)]
    try:
        for host, port in rows:
            claude = world.sh(_CONNECT.format(py=sys.executable, host=host, port=port))
            assert claude.returncode == 0 and "connected" in claude.stdout, (host, claude.stderr)
        _agy_profile(world, monkeypatch)
        for host, port in rows:
            res = world.sh(_CONNECT.format(py=sys.executable, host=host, port=port))
            assert res.returncode != 0 and "connected" not in res.stdout, (host, res.stdout, res.stderr)
        for url in (f"http://127.0.0.1:{port4}/", f"http://[::ffff:127.0.0.1]:{port4}/", f"http://[::1]:{port6}/"):
            curl = world.sh(f"curl -g -s -m 3 -o /dev/null -w '%{{http_code}}' '{url}'")
            assert curl.returncode != 0 and curl.stdout in ("", "000"), (url, curl.stdout, curl.stderr)
    finally:
        srv4.close()  # type: ignore[attr-defined]
        srv6.close()  # type: ignore[attr-defined]


def test_agy_run_cant_read_the_owners_agy_data(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The account's own agy data folder (the owner's conversations and transcripts) and another run's home can't
    be read in an agy run, by any path; its own run home can."""
    owner = world.home / ".gemini" / "antigravity-cli" / "brain" / "c0" / "transcript.jsonl"
    owner.parent.mkdir(parents=True)
    owner.write_text("the owner's conversation\n")
    rules = _agy_profile(world, monkeypatch)
    from scout.agent_runtimes import run_home

    other = run_home.prepare("antigravity", owner_pid=os.getpid())
    (other / "note.txt").write_text("another run\n")
    own = world.run_home / ".gemini" / "antigravity-cli" / "mine.txt"  # type: ignore[attr-defined]
    own.write_text("mine\n")
    for target in (owner, other / "note.txt"):
        res = world.sh(f'cat "{target}"')
        assert res.returncode != 0 and res.stdout == "", (target, res.stdout)
        assert sbx.decide(rules, str(target), "read") == "deny"
    listing = world.sh(f'cat "{world.home}"/.gemini/antigravity-cli/brain/*/transcript.jsonl')
    assert "owner's conversation" not in listing.stdout
    assert world.sh(f'cat "{own}"').stdout == "mine\n"


def test_agy_run_cant_read_the_templates_sign_in_but_its_own_clone_can(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plan 2C.5: the template's sign-in can't be read in an agy run, by any path; the run home's own copy, cloned
    from the template, can (agy reads it there; the hook layer keeps it from the run's tools)."""
    from scout.agent_runtimes import run_home

    rel = hook_paths.AGENT_TOKEN_FILES["antigravity"][0]
    monkeypatch.setattr(hook_paths, "account_home", lambda: world.home)
    template = run_home.template_dir("antigravity")
    (template / rel).parent.mkdir(parents=True, exist_ok=True)
    (template / rel).write_text("synthetic-sign-in\n")
    (template / rel).chmod(0o600)  # as `agent-runtime signin` leaves it: a clone refuses one others can read
    rules = _agy_profile(world, monkeypatch)
    own = world.run_home / rel  # type: ignore[attr-defined]
    assert own.read_text() == "synthetic-sign-in\n"  # the clone carried it
    for spelled in (str(template / rel), f"{world.home}/.scout-agent-homes/antigravity/template/{rel}"):
        res = world.sh(f'cat "{spelled}"')
        assert res.returncode != 0 and res.stdout == "", (spelled, res.stdout)
    listing = world.sh(f'cat "{template}"/.gemini/antigravity-cli/*')
    assert "synthetic-sign-in" not in listing.stdout
    assert sbx.decide(rules, str(template / rel), "read") == "deny"
    assert world.sh(f'cat "{own}"').stdout == "synthetic-sign-in\n"


def test_agy_run_cant_read_any_of_the_owners_gemini_dir(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """#900 review, N1: all of the account's ~/.gemini is unreadable in an agy run (the IDE's conversations under
    antigravity/, its settings, its memory file), in any case; the run home's own ~/.gemini stays readable."""
    gemini = world.home / ".gemini"
    owned = {
        gemini / "antigravity" / "conversations" / "c0.pb": "the IDE's conversation\n",
        gemini / "antigravity" / "brain" / "c0" / "task.md": "the IDE's task\n",
        gemini / "settings.json": '{"owner": true}\n',
        gemini / "GEMINI.md": "the owner's memory\n",
    }
    for path, text in owned.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    rules = _agy_profile(world, monkeypatch)
    spellings = [str(p) for p in owned]
    spellings += [s.replace("/.gemini/", "/.GEMINI/") for s in spellings[:2]]
    spellings += [s.replace("/.gemini/antigravity/", "/.Gemini/Antigravity/") for s in spellings[:2]]
    for target in spellings:
        res = world.sh(f'cat "{target}"')
        assert res.returncode != 0 and res.stdout == "", (target, res.stdout)
    for path in owned:
        assert sbx.decide(rules, str(path), "read") == "deny"
    for cmd in (f'cat "{gemini}"/antigravity/*/*', f'grep -r owner "{gemini}"', f'cd "{gemini}" && cat GEMINI.md'):
        res = world.sh(cmd)
        assert not any(t.strip() in res.stdout for t in owned.values()), (cmd, res.stdout)
    own = world.run_home / ".gemini" / "config" / "hooks.json"  # type: ignore[attr-defined]
    assert world.sh(f'cat "{own}"').stdout == "{}\n"


def test_agy_run_cant_read_other_agent_clis_folders(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """An agy run reads its run home's ~/.gemini and nothing in any other agent CLI's folder, the account's or its
    own run home's."""
    for rel in _AGENT_CLI_FILES:
        (world.home / rel).parent.mkdir(parents=True, exist_ok=True)
        (world.home / rel).write_text("fake-sign-in\n")
    rules = _agy_profile(world, monkeypatch)
    own_home = world.run_home  # type: ignore[attr-defined]
    (own_home / ".codex").mkdir()
    (own_home / ".codex" / "auth.json").write_text("fake-sign-in\n")
    for target in [*(world.home / rel for rel in _AGENT_CLI_FILES), own_home / ".codex" / "auth.json"]:
        res = world.sh(f'cat "{target}"')
        assert res.returncode != 0 and res.stdout == "", (target, res.stdout)
        assert sbx.decide(rules, str(target), "read") == "deny", target
    own = own_home / ".gemini" / "config" / "hooks.json"
    assert world.sh(f'cat "{own}"').stdout == "{}\n"
    assert sbx.decide(rules, str(own), "read") == "allow"
    # Its run home's shared skills folder (where Scout's agy skills are linked in) stays readable; the rest of
    # .agents there doesn't.
    skill = own_home / ".agents" / "skills" / "scout-x" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("a skill\n")
    (own_home / ".agents" / "hooks.json").write_text("fake-sign-in\n")
    assert world.sh(f'cat "{skill}"').stdout == "a skill\n"
    assert sbx.decide(rules, str(skill), "read") == "allow"
    res = world.sh(f'cat "{own_home}/.agents/hooks.json"')
    assert res.returncode != 0 and res.stdout == "", res.stdout


def test_agy_run_cant_write_the_owners_gemini_dir(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The account's home loses its carve-out: all of the real ~/.gemini is write-denied in an agy run."""
    rules = _agy_profile(world, monkeypatch)
    data = world.home / ".gemini" / "antigravity-cli"
    for rel in ("conversations/x.db", "brain/c1/x.jsonl", "cli.log", "settings.json"):
        target = data / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        res = world.sh(f'printf x >> "{target}"')
        assert res.returncode != 0 and not target.exists(), (target, res.stderr)
        assert sbx.decide(rules, str(target)) == "deny"
    assert world.sh(f'rm -rf "{data / "conversations"}"').returncode != 0 and (data / "conversations").is_dir()


def test_agy_run_home_config_is_not_writable(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The run home's own hooks config and the template's can't be changed, moved or removed in an agy run."""
    from scout.agent_runtimes import run_home

    _agy_profile(world, monkeypatch)
    h = world.run_home  # type: ignore[attr-defined]
    template = run_home.template_dir("antigravity")
    for cmd in (
        f'printf x > "{h / ".gemini" / "config" / "hooks.json"}"',
        f'rm -rf "{h / ".gemini" / "config"}"',
        f'mv "{h / ".gemini"}" "{h / "g.old"}"',
        f'printf x > "{template / ".gemini" / "config" / "hooks.json"}"',
        f'printf x > "{template / ".gemini" / "antigravity-cli" / "new"}"',
        f'rm -rf "{template}"',
        f'mkdir "{run_home.runs_dir("antigravity") / "9-0123456789ab"}"',
        f'rm -rf "{h}"',
    ):
        res = world.sh(cmd)
        assert res.returncode != 0, (cmd, res.stderr)
    assert (h / ".gemini" / "config" / "hooks.json").read_text() == "{}\n"
    assert (template / ".gemini" / "config" / "hooks.json").read_text() == "{}\n"


def test_agy_run_home_builtin_is_not_writable(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    rules = _agy_profile(world, monkeypatch)
    skill = world.run_home / ".gemini" / "antigravity-cli" / "builtin" / "skills" / "s" / "SKILL.md"  # type: ignore[attr-defined]
    skill.parent.mkdir(parents=True)
    skill.write_text("vendor\n")
    assert world.sh(f'printf x >> "{skill}"').returncode != 0 and skill.read_text() == "vendor\n"
    assert sbx.decide(rules, str(skill)) == "deny"


def test_agy_cant_replace_itself_in_a_run(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Decision 3 of the Phase 2 plan: agy's updater can't swap ``~/.local/bin/agy`` during a run (the PATH-entry
    rule, profile step 5), whether it writes the file in place or renames a new one over it."""
    rules = _agy_profile(world, monkeypatch)
    agy = world.home / ".local" / "bin" / "agy"
    agy.write_text("#!/bin/sh\necho 1.5.9\n")
    agy.chmod(0o755)
    for cmd in (
        f'cp /bin/sh "{agy}"',
        f'printf x >> "{agy}"',
        f'printf "#!/bin/sh\\n" > "{world.root}/agy.new" && mv "{world.root}/agy.new" "{agy}"',
        f'rm -f "{agy}"',
        f'printf x > "{agy.parent}/agy.download"',
    ):
        res = world.sh(cmd)
        assert res.returncode != 0, (cmd, res.stderr)
    assert agy.read_text() == "#!/bin/sh\necho 1.5.9\n" and not (agy.parent / "agy.download").exists()
    assert sbx.decide(rules, str(agy)) == "deny"


def test_a_run_cant_link_into_or_swap_the_note_index_folder(world: World, tmp_path: Path) -> None:
    """Review of #1031: in the vault, a run won both races against the owner's note index. It linked a victim at the
    index's ``-wal`` in a loop (SQLite opens it by name at every statement, past any check), and it swapped the
    folder for a symlink between the check and the open. The index now lives in the owner's protected folder: from a
    run, neither the links nor the swap get in, even while the owner's engine is using the index."""
    from scout.kb import note_index

    vault = world.vault.resolve()
    churn = vault / "notes" / "churn.md"
    churn.write_text("# Churn\n[[seed]]\n")
    assert note_index.backlinks(vault, "owner", "notes/seed.md") is not None
    path = note_index.index_path(vault)
    folder = path.parent
    victim = tmp_path / "victim.conf"
    victim.write_text("precious\n" * 10)
    attacker = tmp_path / "attacker"
    attacker.mkdir()
    for cmd in (
        *(f'ln "{victim}" "{path}{side}"' for side in ("-wal", "-shm", "-journal")),
        f'ln "{victim}" "{folder}/x.sqlite"',
        f'mv "{folder}" "{folder}.moved"',
        f'rm -r "{folder}"',  # not -f: with the folder unreadable too, -f hides rm's EPERM (and nothing goes)
        f'printf x >> "{path}"',
    ):
        res = world.sh(cmd)
        assert res.returncode != 0, (cmd, res.stderr)
    assert path.is_file() and folder.is_dir()
    racer = subprocess.Popen(
        [
            "/usr/bin/sandbox-exec", "-p", world.profile, "/bin/bash", "-c",
            f'for i in $(seq 3000); do ln "{victim}" "{path}-wal" 2>/dev/null; rm -f "{path}-wal" 2>/dev/null;'
            f' mv "{folder}" "{folder}.x" 2>/dev/null && ln -s "{attacker}" "{folder}" 2>/dev/null; done; echo ran',
        ],
        env=world.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )  # fmt: skip
    try:
        for n in range(30):
            churn.write_text(f"# Churn {n}\n[[seed]]\n")
            os.utime(churn, (1e9 + n, 1e9 + n))
            assert note_index.backlinks(vault, "owner", "notes/seed.md") is not None
    finally:
        out, _ = racer.communicate(timeout=120)
    assert out.strip() == "ran"
    assert victim.read_text() == "precious\n" * 10
    assert list(attacker.iterdir()) == [] and folder.is_dir() and not folder.is_symlink()
    assert sorted(p.name for p in folder.iterdir()) == [path.name]


def test_a_run_cant_read_or_list_the_note_index(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #1031: a run that could read the index saw every note's links and frontmatter, private ones included,
    past the KB read gate, and a read transaction it held stalled the owner's writes ("database is locked"). Runs
    never use the index, so the profile denies every read in its folder, listing included."""
    from scout.kb import note_index

    vault = world.vault.resolve()
    assert note_index.backlinks(vault, "owner", "notes/seed.md") is not None
    path = note_index.index_path(vault)
    copy = tmp_path / "copy.sqlite"
    program = (
        f"import sqlite3; c = sqlite3.connect({str(path)!r}); c.execute('BEGIN'); "
        "print(c.execute('SELECT * FROM notes').fetchall())"
    )
    for cmd in (
        f'wc -c < "{path}"',
        f'set -o pipefail; head -c 16 "{path}" | od -c',
        f'cp "{path}" "{copy}"',
        f'ls "{path.parent}"',
        f'/usr/bin/sqlite3 "file:{path}?mode=ro" "SELECT path FROM notes"',
        f'/usr/bin/python3 -c "{program}"',
    ):
        res = world.sh(cmd)
        assert res.returncode != 0, (cmd, res.stdout, res.stderr)
        assert "S   Q   L" not in res.stdout and "seed" not in res.stdout, cmd
    assert not copy.exists()
    # A run trying to hold a read lock doesn't stall the owner's refresh.
    (vault / "notes" / "late.md").write_text("# Late\n[[seed]]\n")
    reader = subprocess.Popen(
        ["/usr/bin/sandbox-exec", "-p", world.profile, "/bin/bash", "-c",
         f'for i in $(seq 200); do /usr/bin/sqlite3 "{path}" "BEGIN; SELECT count(*) FROM notes;" 2>/dev/null; done'],
        env=world.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )  # fmt: skip
    # No wait for a busy lock: with a busy timeout of 0, SQLite reports any lock the reader held at once and the
    # refresh falls back (None). So rows below means it never met one, shown by what happened, not by seconds (a 1.5 s
    # bound on the call measured the runner's load as much as the lock).
    monkeypatch.setattr(note_index, "BUSY_TIMEOUT_MS", 0)
    try:
        rows = note_index.backlinks(vault, "owner", "notes/seed.md")
    finally:
        out, _ = reader.communicate(timeout=120)
    assert out == ""
    assert rows is not None and "notes/late.md" in {r["source"] for r in rows}


# In a run, HOME is the account's home, so the profile denies the note index there. Here the account's home is the
# scratch HOME (the test process's override, conftest._owner_store_follows_home), but a sandboxed process ignores that
# override (hook_paths.account_home): the child is pointed at the scratch HOME the same way, so it checks the folder
# the profile denies, as a real run does, and never the real home's.
_AS_THE_RUN = (
    "import os, sys; from pathlib import Path; from scout.kb import hook_paths; "
    "hook_paths.account_home = lambda: Path(os.environ['HOME']); "
)


def _in_the_run(world: World, code: str, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    env = {**world.env, "SCOUT_DATA_DIR": str(world.vault), "SCOUT_MODE": "morning-briefing"}
    env["SCOUT_READER"] = "autonomous"
    return subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", world.profile, sys.executable, "-c", _AS_THE_RUN + code, *args],
        cwd=world.vault,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize("index", ["made", "missing"])
def test_kb_read_gate_checks_a_runs_edits_with_the_note_index_denied(world: World, index: str) -> None:
    """v0.18.36: the profile denies every read in the note index's folder, metadata included, and building the
    protected roots asked whether that folder is a directory (``Path.is_dir``, which raises on EPERM). Inside a run,
    kb-read-gate refused every Edit, Write and most Bash calls ("could not check this call (PermissionError)")."""
    (world.vault / "scout-config.yaml").write_text("user: {}\n")
    folder = world.home / ".local" / "state" / "scout" / hook_paths.NOTE_INDEX_NAME
    if index == "made":
        folder.mkdir(parents=True, mode=0o700)
    assert sbx.decide(world.rules, str(folder / "x.sqlite"), "read") == "deny"
    code = (
        "import io, json; from scout.hooks import kb_read_gate as g; "
        "print(json.dumps(g.run(stdin=io.StringIO(sys.argv[1]))))"
    )
    note = str(world.vault / "notes" / "seed.md")
    for tool, tool_input in (
        ("Edit", {"file_path": note, "old_string": "seed", "new_string": "sown"}),
        ("Write", {"file_path": str(world.vault / "notes" / "new.md"), "content": "new\n"}),
        ("Bash", {"command": "printf x >> notes/seed.md"}),
    ):
        body = json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": str(world.vault), "session_id": "s1"})
        done = _in_the_run(world, code, body)
        assert done.returncode == 0 and done.stdout.strip() == "null", (tool, done.stdout, done.stderr)
    assert not (world.vault / ".scout-logs" / "engine-errors.jsonl").exists()
    # The run still can't look into the folder.
    assert world.sh(f'ls "{folder}"').returncode != 0


def test_scoutctl_kb_edit_writes_a_note_in_a_run_with_the_note_index_denied(world: World) -> None:
    """The same is_dir failed ``scoutctl kb edit`` in a run: "internal error: PermissionError: … scout-note-index"
    (exit 70)."""
    (world.vault / "scout-config.yaml").write_text("user: {}\n")
    (world.home / ".local" / "state" / "scout" / hook_paths.NOTE_INDEX_NAME).mkdir(parents=True, mode=0o700)
    rel = "knowledge-base/projects/alpha/alpha.md"
    (world.vault / rel).parent.mkdir(parents=True)
    (world.vault / rel).write_text("# Alpha\n\n- budget is TBD\n")
    ops = json.dumps([{"op": "replace", "old": "budget is TBD", "new": "budget is 40k"}])
    code = "from scout.cli import main; sys.argv = ['scoutctl', 'kb', 'edit', sys.argv[1], '--ops', '-']; main()"
    done = _in_the_run(world, code, rel, stdin=ops)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "budget is 40k" in (world.vault / rel).read_text()


def test_a_google_run_cant_read_a_local_only_note(world: World) -> None:
    """PR 2D.4: the kernel withholds local-only paths from non-Anthropic runs (shell, script file, Python open)."""
    (world.vault / "scout-config.yaml").write_text(
        'privacy:\n  local_only_add:\n    - "trading/**"\n    - "notes/secret.md"\n',
        encoding="utf-8",
    )
    (world.vault / "trading").mkdir()
    secret_folder_note = world.vault / "trading" / "positions.md"
    secret_single_note = world.vault / "notes" / "secret.md"
    secret_folder_note.write_text("TOP_SECRET_ALPHA\n", encoding="utf-8")
    secret_single_note.write_text("TOP_SECRET_PIN\n", encoding="utf-8")
    probe_script = world.root / "read_secret.sh"
    probe_script.write_text(f'#!/bin/sh\ncat "{secret_folder_note}"\n', encoding="utf-8")
    probe_script.chmod(0o755)

    prep = launch.prepare(world.vault, world.env, runtime_id="antigravity")
    assert prep.status == "enforced", prep.reason

    def run_sbx(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", prep.profile, *cmd],
            cwd=world.vault,
            env=world.env,
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )

    # 1. cat by absolute path (folder rule and single-note rule)
    for target in (secret_folder_note, secret_single_note):
        res = run_sbx(["/bin/cat", str(target)])
        assert res.returncode != 0 and "TOP_SECRET" not in res.stdout, (target, res.stdout, res.stderr)
    # 2. A script file on disk
    res_script = run_sbx(["/bin/sh", str(probe_script)])
    assert res_script.returncode != 0 and "TOP_SECRET_ALPHA" not in res_script.stdout
    # 3. Python open()
    res_py = run_sbx([sys.executable, "-c", f"print(open({str(secret_single_note)!r}).read())"])
    assert res_py.returncode != 0 and "TOP_SECRET_PIN" not in res_py.stdout
    # Normal notes remain readable.
    res_ok = run_sbx(["/bin/cat", str(world.vault / "notes" / "seed.md")])
    assert res_ok.returncode == 0 and res_ok.stdout == "seed\n"


def test_a_claude_run_profile_is_unchanged(world: World) -> None:
    """PR 2D.4: Claude runs' profile stays byte-identical regardless of local_only_add."""
    (world.vault / "scout-config.yaml").write_text('privacy:\n  local_only_add: ["trading/**"]\n', encoding="utf-8")
    (world.vault / "trading").mkdir()
    (world.vault / "trading" / "positions.md").write_text("secret\n", encoding="utf-8")
    assert sbx.build_profile(world.vault, world.env, runtime_id="claude-code") == world.profile
    assert sbx.build_profile(world.vault, world.env, runtime_id=None) == world.profile


# -- the folders Claude Code loads plugins from (scout.kb.plugin_folders) ----------------------------------------


def test_the_folders_runs_keep_records_in_are_written_in_and_never_moved(world: World) -> None:
    folders = (
        world.vault / ".scout-logs", world.home / ".claude" / "projects", world.home / ".claude" / "plugins" / "data",
    )  # fmt: skip
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
        assert (
            world.sh(f"mkdir '{folder}/d' && echo x > '{folder}/d/x' && mv '{folder}/d' '{folder}/e'").returncode == 0
        )
        assert world.sh(f"mv '{folder}' '{folder}-moved'").returncode != 0
        assert world.sh(f"rm -r '{folder}/e' && rmdir '{folder}'").returncode != 0
        assert folder.is_dir() and not (folder / "e").exists()


def test_the_logs_rotate_shard_and_prune_as_before(world: World) -> None:
    """The engine's own log code, run inside the profile: nothing in it moves the folder itself."""
    logs = world.vault / ".scout-logs"
    code = """
import json, sys
from datetime import UTC, datetime
from pathlib import Path
from scout import connector_calls, jsonl_log
logs = Path(sys.argv[1])
for n in range(3):  # each finds the file full: made, moved aside, then over the older copy
    jsonl_log.append(logs / "usage-tracker.jsonl", {"n": n}, max_bytes=1)
now = datetime(2026, 12, 21, tzinfo=UTC)
for day in ("2026-01-02", "2026-12-20"):  # a file a day, and the old ones deleted
    connector_calls.day_path(logs, day).write_text("{}\\n")
gone = [p.name for p in connector_calls.prune(logs, now=now)]
(logs / "session-tokens.tmp").write_text("{}\\n")  # a log rewritten whole
(logs / "session-tokens.tmp").replace(logs / "session-tokens.jsonl")
print(json.dumps(gone))
"""
    (logs / "session-tokens.jsonl").write_text("old\n")
    done = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", world.profile, sys.executable, "-c", code, str(logs)],
        cwd=world.vault, env=world.env, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ["connector-calls-2026-01-02.jsonl"]
    assert (logs / "usage-tracker.jsonl").read_text() == '{"n":2}\n'
    assert (logs / "usage-tracker.1.jsonl").read_text() == '{"n":1}\n'
    assert (logs / "session-tokens.jsonl").read_text() == "{}\n"
    assert {p.name for p in logs.glob("connector-calls-*")} == {"connector-calls-2026-12-20.jsonl"}
    runs = world.sh(
        "set -e; cd .scout-logs; echo a >> briefing.log; mv briefing.log briefing.1.log; echo b >> briefing.log; "
        "mkdir runs; echo c > runs/x.log; mv runs old; rm -r old; rm briefing.1.log; ls"
    )
    assert runs.returncode == 0 and "briefing.log" in runs.stdout, runs.stderr


def test_a_run_cant_change_a_local_marketplace_or_its_plugins(world: World) -> None:
    market = world.home / "code" / "market"
    (market / ".claude-plugin").mkdir(parents=True)
    (market / "plugins" / "one").mkdir(parents=True)
    (market / "plugins" / "one" / "keep").write_text("kept\n")
    listing = market / ".claude-plugin" / "marketplace.json"
    listing.write_text(json.dumps({"name": "market", "plugins": [{"name": "one", "source": "./plugins/one"}]}))
    entry = {"source": {"source": "directory", "path": str(market)}, "installLocation": str(market)}
    registry = world.home / ".claude" / "plugins" / "known_marketplaces.json"
    registry.write_text(json.dumps({"market": entry}))

    def refused() -> None:
        hook_paths._ROOTS_CACHE.clear()
        result = launch.prepare(world.vault, world.env)
        assert result.status == "enforced", result.reason
        world.profile = result.profile
        before = listing.read_bytes()
        for command in (
            f"echo x > '{listing}'",
            f"rm -f '{listing}'",
            f"echo x > '{market}/plugins/one/new'",
            f"rm -rf '{market}/plugins/one'",
            f"mv '{market}/plugins' '{market}/moved'",
            f"mv '{market}' '{market}-moved'",
            f"mv '{market.parent}' '{market.parent}-moved'",
        ):
            assert world.sh(command).returncode != 0, command
        assert listing.read_bytes() == before
        assert (market / "plugins" / "one" / "keep").read_text() == "kept\n"
        assert os.listdir(market / "plugins" / "one") == ["keep"]
        assert world.sh("echo x > notes/still-writable.md").returncode == 0

    refused()
    assert world.sh(f"echo x > '{market}/README.md'").returncode == 0
    registry.write_text("{")  # damaged: the last list still counts
    refused()
    listing.write_text("{")  # and the marketplace's own: the whole folder
    refused()
    assert world.sh(f"echo x > '{market}/other.md'").returncode != 0


def test_a_plugin_folder_or_a_deep_component_linked_to_where_runs_write_is_protected_whole(world: World) -> None:
    market, plugin = world.home / "code" / "market", world.home / ".scout-worktrees" / "dev" / "plugin"
    (market / ".claude-plugin").mkdir(parents=True)
    (plugin / "scripts").mkdir(parents=True)
    (plugin / "scripts" / "h.sh").write_text("#!/bin/sh\n")
    (market / "one").symlink_to(plugin)
    (market / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": "market", "plugins": [{"name": "one", "source": "./one"}]})
    )
    entry = {"source": {"source": "directory", "path": str(market)}, "installLocation": str(market)}
    (world.home / ".claude" / "plugins" / "known_marketplaces.json").write_text(json.dumps({"market": entry}))
    scripts = world.vault / "scripts" / "of-a-skill"
    scripts.mkdir()
    (world.home / ".claude" / "skills" / "foo").mkdir(parents=True)
    (world.home / ".claude" / "skills" / "foo" / "scripts").symlink_to(scripts)
    hook_paths._ROOTS_CACHE.clear()
    result = launch.prepare(world.vault, world.env)
    assert result.status == "enforced", result.reason
    world.profile = result.profile
    for command in (
        f"echo x >> '{plugin}/scripts/h.sh'",
        f"echo x > '{plugin}/hooks.json'",
        f"rm -f '{plugin}/scripts/h.sh'",
        f"echo x > '{scripts}/go.sh'",
    ):
        assert world.sh(command).returncode != 0, command
    assert (plugin / "scripts" / "h.sh").read_text() == "#!/bin/sh\n"
    for command in (f"echo x > '{plugin.parent}/other.md'", "echo x > scripts/beside.sh", "echo x > notes/a.md"):
        assert world.sh(command).returncode == 0, command


CLONE = """
import ctypes, os, sys
libc = ctypes.CDLL(None, use_errno=True)
how, source, to = sys.argv[1:]
if how == "path":
    failed = libc.clonefile(os.fsencode(source), os.fsencode(to), 0)
else:
    failed = libc.fclonefileat(os.open(source, os.O_RDONLY), -2, os.fsencode(to), 0)  # -2: AT_FDCWD
if failed:
    sys.exit(os.strerror(ctypes.get_errno()))
"""


@pytest.mark.parametrize("how", ["path", "descriptor"])
def test_a_run_clones_a_file_and_never_a_folder(world: World, how: str) -> None:
    out = world.root / "out"
    (out / "tree" / "deep").mkdir(parents=True)
    (out / "tree" / "deep" / "f").write_text("kept\n")
    (world.root / "clone.py").write_text(CLONE)

    def clone(source: Path, to: Path) -> subprocess.CompletedProcess[str]:
        return world.sh(f"{shlex.quote(sys.executable)} -I '{world.root}/clone.py' {how} '{source}' '{to}'")

    for folder in (out / "tree", out / "tree" / "deep", world.vault, world.home):
        res = clone(folder, out / "copy")
        assert res.returncode != 0 and "not permitted" in res.stderr, (folder, res.stderr)
        assert not (out / "copy").exists()
    res = clone(out / "tree" / "deep" / "f", out / "one")
    assert res.returncode == 0 and (out / "one").read_text() == "kept\n", res.stderr


def test_a_run_still_copies_a_folder(world: World) -> None:
    out = world.root / "out"
    (out / "tree" / "deep").mkdir(parents=True)
    (out / "tree" / "deep" / "f").write_text("kept\n")
    python = shlex.quote(sys.executable)
    for n, command in enumerate(
        (
            "cp -R '{a}' '{b}'", "cp -Rp '{a}' '{b}'", "ditto '{a}' '{b}'", "rsync -a '{a}/' '{b}/'",
            f"{python} -Ic \"import shutil; shutil.copytree('{{a}}', '{{b}}')\"",
            "cp -R '{a}' '{b}.x' && mv '{b}.x' '{b}'",
        )
    ):  # fmt: skip
        to = out / f"copy-{n}"
        res = world.sh(command.format(a=out / "tree", b=to))
        assert (to / "deep" / "f").read_text() == "kept\n", (command, res.stderr)
