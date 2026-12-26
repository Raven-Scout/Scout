"""``deploy/mcp/accounts.sh``, the script that hosts several people's mirrors in one container (docs/hosting.md).

It runs here outside a container, against local repositories standing in for GitHub: cloning and updating, putting an
accounts file in place, and a backup restored into an empty data folder.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from scout.mcp_server import token_hash
from tests.unit.privacy_vault_helpers import NO_AUTO_MAINTENANCE, git, git_env

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "mcp" / "accounts.sh"
ACCOUNTS = ("alex", "priya")

pytestmark = [
    pytest.mark.skipif(
        sys.platform != "linux" or not shutil.which("flock"), reason="runs in a Linux container, with util-linux"
    ),
    pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="the script refuses to run as root"),
]


@dataclass
class Host:
    root: Path
    data: Path
    mirrors: Path
    env: dict[str, str]

    def run(self, *args: str, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
        env = {**self.env, "SCOUT_MCP_DATA": str(self.data)}
        return subprocess.run(["sh", str(SCRIPT), *args], input=stdin, env=env, capture_output=True, check=False)

    def ok(self, *args: str, stdin: bytes = b"") -> bytes:
        done = self.run(*args, stdin=stdin)
        assert done.returncode == 0, done.stderr.decode()
        return done.stdout

    def accounts(self) -> bytes:
        rows = [
            {"id": a, "vault": str(self.data / "vaults" / a), "tokens": [{"agent": "duet", "sha256": token_hash(a)}]}
            for a in ACCOUNTS
        ]
        return json.dumps({"schema_version": 1, "accounts": rows}).encode()

    def push(self, account: str, rel: str, text: str) -> None:
        work = self.root / "work" / account
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text, encoding="utf-8")
        self.commit(account)

    def commit(self, account: str) -> None:
        work = self.root / "work" / account
        git(work, *NO_AUTO_MAINTENANCE, "add", "-A")
        git(work, *NO_AUTO_MAINTENANCE, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "sync")
        git(work, "push", "-q", "--force", str(self.root / "github" / "example-org" / f"{account}.git"), "HEAD:main")


@pytest.fixture
def host(tmp_path: Path) -> Host:
    root = tmp_path.resolve()
    shim = root / "bin" / "scoutctl"
    shim.parent.mkdir()
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m scout "$@"\n', encoding="utf-8")
    shim.chmod(0o755)
    config = root / "gitconfig"  # what the script asks github.com for comes from the local repositories
    config.write_text(f'[url "file://{root}/github/"]\n\tinsteadOf = https://github.com/\n', encoding="utf-8")
    env = {**git_env(), "PATH": f"{shim.parent}{os.pathsep}{os.environ['PATH']}", "GIT_CONFIG_GLOBAL": str(config)}
    made = Host(root, root / "data", root / "mirrors", env)
    for account in ACCOUNTS:
        bare = root / "github" / "example-org" / f"{account}.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True, env=git_env())
        work = root / "work" / account
        (work / ".scout-state").mkdir(parents=True)
        (work / ".scout-state/delegate-mirror.json").write_text(
            json.dumps({"schema_version": 1, "generator": "scoutctl delegate sync", "delegate": "duet"})
        )
        (work / "scout-config.yaml").write_text("privacy:\n  delegates:\n    duet: {}\n")
        git(work, "init", "-q", "-b", "main")
        made.push(account, "knowledge-base/topics/pricing.md", f"# Pricing\n\nNotes of {account}.\n")
    made.mirrors.write_text("".join(f"{a} example-org/{a} token-of-{a}\n" for a in ACCOUNTS), encoding="utf-8")
    made.env["SCOUT_MCP_MIRRORS"] = str(made.mirrors)
    return made


def test_sync_clones_updates_and_checks_out_no_links(host: Host) -> None:
    host.ok("sync")
    host.push("alex", "knowledge-base/topics/pricing.md", "# Pricing\n\nNew prices.\n")
    (host.root / "work/alex/leak.md").symlink_to(host.mirrors)
    host.commit("alex")
    host.ok("sync")

    vault = host.data / "vaults/alex"
    assert "New prices" in (vault / "knowledge-base/topics/pricing.md").read_text()
    assert not (vault / "leak.md").is_symlink() and "token-of" not in (vault / "leak.md").read_text()
    stored = subprocess.run(["grep", "-r", "token-of", str(host.data)], capture_output=True, check=False)
    assert stored.returncode == 1, "a mirror's token was written to the data folder"


def test_a_bad_line_or_a_failed_mirror_leaves_the_others_and_shows_no_token(host: Host) -> None:
    host.mirrors.write_text(
        "token-of-alex alex example-org/alex\n../up example-org/alex t\n" + host.mirrors.read_text()
    )
    done = host.run("sync")
    assert done.returncode == 1
    assert b"line 1 of" in done.stderr and b"line 2 of" in done.stderr and b"token-of" not in done.stderr
    assert sorted(p.name for p in (host.data / "vaults").iterdir()) == list(ACCOUNTS)

    shutil.rmtree(host.root / "github/example-org/alex.git")  # that repository can't be reached any more
    host.push("priya", "new.md", "later\n")
    assert b"alex: the update failed" in host.run("sync").stderr
    assert (host.data / "vaults/alex/knowledge-base/topics/pricing.md").is_file()
    assert (host.data / "vaults/priya/new.md").is_file()


def test_apply_keeps_the_old_file_unless_the_new_one_loads(host: Host) -> None:
    host.ok("sync")
    host.ok("apply", stdin=host.accounts())
    live = host.data / "config/accounts.yaml"
    before = live.read_bytes()
    assert host.run("apply", stdin=b"schema_version: 9\n").returncode == 1
    assert live.read_bytes() == before and [p.name for p in live.parent.iterdir()] == ["accounts.yaml"]
    host.ok("check")
    assert host.run("check", "-1").returncode == 1  # every sync is older than that


def test_a_restart_serves_the_last_copies_while_github_hangs(host: Host) -> None:
    host.ok("sync")
    host.ok("apply", stdin=host.accounts())
    served, fetching = host.root / "served", host.root / "fetching"
    shims = host.root / "slow"
    shims.mkdir()
    engine, real_git = host.root / "bin/scoutctl", shutil.which("git")
    (shims / "scoutctl").write_text(
        "#!/bin/sh\n"
        f'[ "$2" != serve ] || {{ echo "$*" >"{served}.new"; mv "{served}.new" "{served}"; exec sleep 60; }}\n'
        f'exec "{engine}" "$@"\n'
    )
    (shims / "git").write_text(
        f'#!/bin/sh\ncase " $* " in *" fetch "*) : >"{fetching}"; exec sleep 60 ;; esac\nexec "{real_git}" "$@"\n'
    )
    for shim in shims.iterdir():
        shim.chmod(0o755)
    env = {**host.env, "SCOUT_MCP_DATA": str(host.data), "PATH": f"{shims}{os.pathsep}{host.env['PATH']}"}
    server = subprocess.Popen(
        [str(SCRIPT), "serve"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
    )
    try:
        deadline = time.monotonic() + 40
        while not (served.exists() and fetching.exists()) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert fetching.exists(), "it never tried to update a mirror"
        assert served.exists(), "the server waited for a mirror to update"
        assert f"--accounts {host.data}/config/accounts.yaml" in served.read_text()
    finally:
        os.killpg(server.pid, signal.SIGKILL)  # the server, the sync loop and its git
        server.wait()


def _tar(names: dict[str, bytes], link: str | None = None) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in names.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        if link is not None:
            info = tarfile.TarInfo(link)
            info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(info)
    return out.getvalue()


def test_a_backup_restores_into_an_empty_data_folder(host: Host) -> None:
    host.ok("sync")
    host.ok("apply", stdin=host.accounts())
    audit = host.data / "vaults/alex/.scout-logs/kb-reads.jsonl"
    audit.parent.mkdir()
    audit.write_text('{"command": "get"}\n')
    backup = host.ok("backup")
    with tarfile.open(fileobj=io.BytesIO(backup)) as tar:
        kept = {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}  # type: ignore[union-attr]
    assert sorted(kept) == ["accounts.yaml", "audit/alex.jsonl", "made-at", "mirrors"]
    assert b"token-of" not in b"".join(kept.values())

    assert b"refused" in host.run("restore", stdin=backup).stderr  # never over a folder in use

    saved = (host.data / "config/accounts.yaml").read_bytes()
    host.data.rename(host.root / "lost")
    host.ok("restore", stdin=backup)
    assert (host.data / "config/accounts.yaml").read_bytes() == saved
    assert audit.read_text() == '{"command": "get"}\n'
    assert "Notes of priya" in (host.data / "vaults/priya/knowledge-base/topics/pricing.md").read_text()
    host.ok("check")


@pytest.mark.parametrize(
    "backup",
    [
        lambda h: b"not a backup",
        lambda h: _tar({"accounts.yaml": h.accounts()}),
        lambda h: _tar({"accounts.yaml": h.accounts(), "made-at": b"now\n"}, link="audit"),
        lambda h: _tar({"accounts.yaml": b"schema_version: 9\n", "made-at": b"now\n"}),
    ],
    ids=["junk", "incomplete", "link", "accounts-file-that-does-not-load"],
)
def test_restore_refuses_what_it_cannot_serve(host: Host, backup: Callable[[Host], bytes]) -> None:
    assert host.run("restore", stdin=backup(host)).returncode == 1
    assert not (host.data / "config/accounts.yaml").exists()
