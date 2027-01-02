"""``scoutctl backup``: a vault in one checked file, and back as a vault on another computer (scout.backup)."""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import subprocess
import tarfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from scout import __version__, backup, cli
from scout.backup import BackupError
from scout.scripts import bootstrap, engine_pointer

runner = CliRunner()
KEY_TEXT = "not-a-real-key-0123456789"
KEY_FILES = [
    ".mcp.json.bak", ".mcp.json~", ".mcp.json.tmp", ".mcp.json.swp", ".mcp copy.json", ".mcp (1).json", "#.mcp.json#",
    "..mcp.json.a1b2.tmp", "..env.a1b2.tmp", ".#.env", "x/id_ed25519", "id_ecdsa_work", "id_ed25519.bak", ".netrc",
    ".netrc~", ".git-credentials", ".claude/.credentials.json", ".CREDENTIALS.JSON.bak", "key.p12", "a.pem.old",
    ".pgpass", ".ssh/config",
]  # fmt: skip
PLUGIN_ROOT = Path(backup.__file__).parent.parent.parent


@pytest.fixture(autouse=True)
def _owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner at a terminal: a test run may itself have an agent among its ancestors, or no ``ps``."""
    monkeypatch.setattr("scout.sandbox.broker.scheduled_caller", lambda env, vault: None)


def _git(repo: Path, *args: str) -> str:
    argv = ["git", "-c", "user.name=Alex", "-c", "user.email=alex@example.com", "-C", str(repo), *args]
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """A small vault with one commit, an uncommitted edit, and one of each thing that stays out."""
    root = tmp_path / "old" / "Scout"
    for rel, text in {
        "scout-config.yaml": "connectors:\n  enabled: [github, slack]\n",
        "inbox.md": "# Inbox\n",
        "knowledge-base/people/Priya Ünï.md": "# Priya\n",
        ".gitignore": ".mcp.json\n.scout-cache/\n.scout-logs/\n",
        ".scout-state/schedule.yaml": "schema_version: 1\nslots: {}\n",
        ".scout-state/last-assembled/SKILL.md": "base\n",
    }.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    script = root / "run-scout.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Scout Bot")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "first")
    (root / "inbox.md").write_text("# Inbox\nnot committed yet\n")
    (root / ".scout-logs").mkdir()
    (root / ".scout-logs" / "run-outcomes.jsonl").write_text("{}\n")
    (root / "meetings").mkdir()  # empty
    (root / ".mcp.json").write_text(json.dumps({"mcpServers": {"notes": {"env": {"KEY": KEY_TEXT}}}}))
    return root


def _make(vault: Path, name: str = "b.tar.gz", **kw: Any) -> Path:
    return backup.create(vault, vault.parent / name, **kw).file


def _names(file: Path) -> set[str]:
    with tarfile.open(file) as tar:
        return set(tar.getnames())


# ----- there and back -----------------------------------------------------


def test_a_restored_vault_has_every_file_edit_and_commit(vault: Path, tmp_path: Path) -> None:
    (vault / "people.md").symlink_to("knowledge-base/people")
    os.utime(vault / "inbox.md", (1_700_000_000, 1_700_000_000))
    new = tmp_path / "new" / "Scout"
    backup.restore(_make(vault), new)

    assert (new / "inbox.md").read_text() == "# Inbox\nnot committed yet\n"
    assert (new / "inbox.md").stat().st_mtime == 1_700_000_000
    assert (new / "knowledge-base/people/Priya Ünï.md").read_text() == "# Priya\n"
    assert (new / ".scout-state/last-assembled/SKILL.md").exists()
    assert (new / ".scout-logs/run-outcomes.jsonl").exists()
    assert (new / "meetings").is_dir()
    assert os.readlink(new / "people.md") == "knowledge-base/people"
    assert os.access(new / "run-scout.sh", os.X_OK) and not os.access(new / "inbox.md", os.X_OK)
    assert _git(new, "rev-parse", "HEAD") == _git(vault, "rev-parse", "HEAD")
    assert _git(new, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert _git(new, "status", "--short") == _git(vault, "status", "--short")
    assert _git(new, "config", "--local", "user.name") == "Scout Bot"
    assert [p.name for p in new.parent.iterdir()] == ["Scout"]  # nothing left beside it


def test_git_ignores_the_same_files_after_a_restore(vault: Path, tmp_path: Path) -> None:
    (vault / ".git/info/exclude").write_text("# mine\ndiary.md\n")
    (vault / "diary.md").write_text("private\n")
    new = tmp_path / "Scout"
    backup.restore(_make(vault), new)
    assert (new / "diary.md").exists()
    assert "diary.md" not in _git(new, "status", "--short")
    made = backup.create(vault, vault.parent / "c.tar.gz", history=False)
    assert {"path": ".git/info/exclude", "why": backup.EXCLUDE} in made.manifest["left_out"]


def test_the_newest_stash_is_in_the_list_after_a_restore(vault: Path, tmp_path: Path) -> None:
    _git(vault, "stash", "-q")
    made = backup.create(vault, vault.parent / "b.tar.gz")
    assert not any(row["why"] == backup.STASH for row in made.manifest["left_out"])
    new = tmp_path / "Scout"
    backup.restore(made.file, new)
    assert _git(new, "stash", "list") == _git(vault, "stash", "list")
    _git(new, "stash", "pop")
    assert "not committed yet" in (new / "inbox.md").read_text()

    (vault / "inbox.md").write_text("# Another\n")
    _git(vault, "stash", "-q")
    made = backup.create(vault, vault.parent / "c.tar.gz")
    assert any(row["why"] == backup.STASH for row in made.manifest["left_out"])


def test_other_branches_and_a_detached_head_come_back(vault: Path, tmp_path: Path) -> None:
    _git(vault, "branch", "idea")
    _git(vault, "checkout", "-q", "--detach")
    _git(vault, "commit", "-q", "-am", "on no branch")
    new = tmp_path / "Scout"
    backup.restore(_make(vault), new)
    assert _git(new, "rev-parse", "HEAD") == _git(vault, "rev-parse", "HEAD")
    assert _git(new, "for-each-ref", "--format=%(refname)").split() == ["refs/heads/idea", "refs/heads/main"]
    assert subprocess.run(["git", "-C", str(new), "symbolic-ref", "-q", "HEAD"], capture_output=True).returncode == 1


@pytest.mark.parametrize("how", ["no repository", "no commit", "left out"])
def test_a_vault_without_history_restores_its_files(vault: Path, tmp_path: Path, how: str) -> None:
    if how != "left out":
        subprocess.run(["rm", "-rf", str(vault / ".git")], check=True)
    if how == "no commit":
        _git(vault, "init", "-q")
    file = _make(vault, history=how != "left out")
    new = tmp_path / "Scout"
    assert backup.restore(file, new)["history"] is None
    assert (new / "inbox.md").exists() and not (new / ".git").exists()


def test_the_git_folder_itself_is_never_copied(vault: Path, tmp_path: Path) -> None:
    """Its config can hold a password in a remote's address, and its hooks are programs."""
    _git(vault, "remote", "add", "origin", f"https://alex:{KEY_TEXT}@example.com/notes.git")
    (vault / ".git/hooks/post-checkout").write_text("#!/bin/sh\ntouch ran\n")
    (vault / ".git/hooks/post-checkout").chmod(0o755)
    new = tmp_path / "Scout"
    manifest = backup.restore(_make(vault), new)
    assert manifest["history"]["remotes"] == ["origin"]
    assert KEY_TEXT not in json.dumps(manifest)
    assert KEY_TEXT not in (new / ".git/config").read_text()
    assert not (new / ".git/hooks/post-checkout").exists() and not (new / "ran").exists()


# ----- what stays out -----------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "why"),
    [
        (".git", backup.SKIP),
        (".mcp.json", backup.KEY),
        ("tools/.env.local", backup.KEY),
        ("deploy/server.pem", backup.KEY),
        (".scout-secrets", backup.KEY),
        (".scout-secrets-old/x", backup.KEY),
        *((name, backup.KEY) for name in KEY_FILES),
        ("notes on id_ed25519.md", None),
        ("id_ed25519.pub", None),
        ("server.pem.md", None),
        (".mcp.json.example", None),
        ("credentials.json", None),
        ("talk.key", None),
        (".claude/settings.local.json", backup.LOCAL_SETTINGS),
        (".obsidian/plugins/sync/data.json", backup.LOCAL_SETTINGS),
        ("projects/app/.git", backup.NESTED_GIT),
        ("knowledge-base/lab/a/experiments/b/checkpoints", backup.CHECKPOINTS),
        ("knowledge-base/lab/a/experiments/b/.tmp", backup.SKIP),
        ("knowledge-base/lab/a/experiments/b/notes.md", None),
        (".scout-cache", backup.SKIP),
        (".scout-logs/.scout-session.lock", backup.SKIP),
        (".scout-state/run-queue.json", backup.SKIP),
        (".scout-state/repo-sync.json", backup.SKIP),
        (".scout-state/delegate-mirrors.json", backup.SKIP),
        (".scout-state/telegram-inbound", backup.SKIP),
        (".scout-state/pause.json", backup.SKIP),
        (".scout-state/lab.lock", backup.SKIP),
        # What an upgrade, the schedule and run health on the new computer need, though git ignores some of it.
        (".scout-state/last-assembled", None),
        (".scout-state/last-rendered", None),
        (".scout-state/schedule.yaml", None),
        (".scout-state/triggers.yaml", None),
        (".scout-state/lab-migration.json", None),
        (".scout-logs/usage-tracker.jsonl", None),
        (".claude/settings.json", None),
        (".obsidian/app.json", None),
        ("knowledge-base/pause.json", None),
        ("poetry.lock", None),
    ],
)
def test_what_goes_in(rel: str, why: str | None) -> None:
    assert backup.left_out(rel) == why


def test_every_host_state_the_vault_ignores_stays_out() -> None:
    """templates/.gitignore.tmpl names this computer's state files. A new one is either kept out here or listed."""
    template = (PLUGIN_ROOT / "templates/.gitignore.tmpl").read_text()
    named = [x for x in template.splitlines() if x.startswith(".scout-state/")]
    kept = {".scout-state/last-assembled/", ".scout-state/lab-migration.json"}  # an upgrade needs them
    assert named
    for line in set(named) - kept:
        rel = line.rstrip("/").replace("*", "json" if line.endswith(".*") else "")
        assert backup.left_out(rel) == backup.SKIP, line


def test_keys_stay_out_and_are_named(vault: Path) -> None:
    nested = vault / "projects/app"
    nested.mkdir(parents=True)
    _git(nested, "init", "-q")
    (nested / "readme.md").write_text("x")
    made = backup.create(vault, vault.parent / "b.tar.gz")
    out = {(row["path"], row["why"]) for row in made.manifest["left_out"]}
    assert out == {(".mcp.json", backup.KEY), ("projects/app/.git", backup.NESTED_GIT)}
    with tarfile.open(made.file) as tar:
        for member in tar:
            assert KEY_TEXT.encode() not in tar.extractfile(member).read()  # type: ignore[union-attr]
    assert "vault/projects/app/readme.md" in _names(made.file)


@pytest.mark.parametrize("target", ["/etc/hosts", "../beside.md", ".mcp.json", ".git/config"])
def test_a_link_to_what_is_not_in_the_backup_is_named(vault: Path, target: str) -> None:
    (vault / "link").symlink_to(target)
    made = backup.create(vault, vault.parent / "b.tar.gz")
    assert {"path": "link", "why": backup.OUTSIDE_LINK} in made.manifest["left_out"]
    assert made.manifest["links"] == {}


def test_an_absolute_link_into_the_vault_becomes_relative(vault: Path, tmp_path: Path) -> None:
    (vault / "knowledge-base/in.md").symlink_to(vault / "inbox.md")
    new = tmp_path / "Scout"
    backup.restore(_make(vault), new)
    assert os.readlink(new / "knowledge-base/in.md") == "../inbox.md"


def test_a_note_that_looks_like_it_holds_a_key_is_reported_not_dropped(vault: Path) -> None:
    (vault / "how-to.md").write_text("token: ghp_" + "a1B2" * 9 + "\n")
    made = backup.create(vault, vault.parent / "b.tar.gz")
    assert made.looks_like_keys == ["how-to.md"]
    assert "vault/how-to.md" in _names(made.file)


def test_a_key_across_two_reads_of_a_big_file_is_found(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup, "_IN_MEMORY", 1024)
    (vault / "big.md").write_text("x " * (backup._CHUNK // 2 - 5) + "ghp_" + "a1B2" * 9 + "\n")
    assert backup.create(vault, vault.parent / "b.tar.gz").looks_like_keys == ["big.md"]


def test_a_file_whose_name_may_mean_a_key_goes_in_and_is_named(vault: Path) -> None:
    names = ["credentials.json", "my-token.json", "talk.key", "mcp.json"]
    for name in names:
        (vault / name).write_text("{}")
    (vault / "tokenizer.json").write_text("{}")
    made = backup.create(vault, vault.parent / "b.tar.gz")
    assert made.looks_like_keys == sorted(names)
    assert {f"vault/{name}" for name in names} <= _names(made.file)


def test_a_secrets_folder_inside_the_vault_stays_out(vault: Path) -> None:
    (vault / "Private/keys").mkdir(parents=True)
    (vault / "Private/keys/linear-api-key").write_text(KEY_TEXT)
    env = {"SCOUT_SECRETS_DIR": str(vault / "Private/keys")}
    made = backup.create(vault, vault.parent / "b.tar.gz", env=env)
    assert {"path": "Private/keys", "why": backup.KEY} in made.manifest["left_out"]
    assert not any("linear-api-key" in name for name in _names(made.file))
    _git(vault, "add", "Private")
    _git(vault, "commit", "-q", "-m", "oops")
    with pytest.raises(BackupError, match="linear-api-key"):
        backup.create(vault, vault.parent / "c.tar.gz", env=env)
    with pytest.raises(BackupError, match="SCOUT_SECRETS_DIR"):
        backup.create(vault, vault.parent / "c.tar.gz", env={"SCOUT_SECRETS_DIR": str(vault)})


@pytest.mark.parametrize("name", [".mcp.json.bak", "id_ed25519"])
def test_a_copy_of_a_key_file_in_an_old_commit_stops_the_backup(vault: Path, name: str) -> None:
    (vault / name).write_text(KEY_TEXT)
    _git(vault, "add", "-f", name)
    _git(vault, "commit", "-q", "-m", "oops")
    with pytest.raises(BackupError, match="can hold keys"):
        _make(vault)


def test_keys_in_old_commits_stop_the_backup_until_the_owner_chooses(vault: Path) -> None:
    _git(vault, "add", "-f", ".mcp.json")
    _git(vault, "commit", "-q", "-m", "oops")
    _git(vault, "rm", "-q", "--cached", ".mcp.json")
    _git(vault, "commit", "-q", "-m", "better")
    file = vault.parent / "b.tar.gz"
    with pytest.raises(BackupError, match=r"\.mcp\.json.*--without-history"):
        backup.create(vault, file)
    assert not file.exists()
    assert backup.create(vault, file, history=False).manifest["history"] is None
    assert backup.create(vault, vault.parent / "c.tar.gz", keys_in_history=True).manifest["history"]


# ----- making one ---------------------------------------------------------


def test_a_backup_is_private_and_never_replaces_a_file(vault: Path) -> None:
    file = _make(vault)
    assert file.stat().st_mode & 0o777 == 0o600
    before = file.read_bytes()
    with pytest.raises(BackupError, match="exists already"):
        _make(vault)
    assert file.read_bytes() == before
    assert not list(vault.parent.glob(".scout-*"))


def test_it_refuses_a_place_inside_the_vault_and_a_folder_that_is_no_vault(vault: Path, tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="outside your Scout folder"):
        backup.create(vault, vault / "b.tar.gz")
    with pytest.raises(BackupError, match="not a Scout folder"):
        backup.create(tmp_path, tmp_path / "b.tar.gz")


def test_it_holds_the_run_lock_and_refuses_while_a_run_has_it(vault: Path) -> None:
    lock = vault / ".scout-logs/.scout-session.lock"
    held: list[bool] = []
    backup.create(vault, vault.parent / "b.tar.gz", say=lambda _: held.append(lock.exists()))
    assert held[0] and not lock.exists()
    lock.write_text(str(os.getpid()))
    with pytest.raises(BackupError, match="run is going"):
        backup.create(vault, vault.parent / "c.tar.gz")
    assert lock.read_text() == str(os.getpid())


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_a_file_it_cannot_read_stops_it(vault: Path) -> None:
    (vault / "inbox.md").chmod(0)
    with pytest.raises(BackupError, match=r"can't read inbox\.md"):
        _make(vault)
    assert not (vault.parent / "b.tar.gz").exists()


def test_a_broken_git_store_is_reported_with_the_way_round(vault: Path) -> None:
    (vault / ".git/refs/heads/main").write_text("1" * 40 + "\n")
    with pytest.raises(BackupError, match="--without-history"):
        _make(vault)
    assert _make(vault, history=False).exists()


# ----- a file that isn't what it should be --------------------------------


def _rebuild(file: Path, change: Callable[[dict[str, bytes], dict[str, Any]], None], *, rehash: bool = True) -> Path:
    """``file`` again with its members or manifest changed, its checksums made to match unless told not to."""
    with tarfile.open(file) as tar:
        data = {m.name: tar.extractfile(m).read() for m in tar}  # type: ignore[union-attr]
    manifest = json.loads(data.pop("manifest.json"))
    change(data, manifest)
    if rehash:
        manifest["files"] = {
            n.removeprefix("vault/"): {"size": len(b), "sha256": hashlib.sha256(b).hexdigest()}
            for n, b in data.items()
            if n != "history.bundle"
        }
    out = file.with_name("changed.tar.gz")
    with tarfile.open(out, "w:gz") as tar:
        for name, body in [*data.items(), ("manifest.json", json.dumps(manifest).encode())]:
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return out


def _refused(file: Path, tmp_path: Path, match: str) -> None:
    with pytest.raises(BackupError, match=match):
        backup.check(file)
    target = tmp_path / "there" / "Scout"
    with pytest.raises(BackupError, match=match):
        backup.restore(file, target)
    assert not target.exists() and not list(target.parent.iterdir())


@pytest.mark.parametrize("keep", [0, 100, 0.5, -20])
def test_a_file_cut_short_is_refused(vault: Path, tmp_path: Path, keep: float) -> None:
    file = _make(vault)
    whole = file.read_bytes()
    file.write_bytes(whole[: int(len(whole) * keep) if isinstance(keep, float) else int(keep)])
    _refused(file, tmp_path, "cut short")


def test_changed_missing_and_added_files_are_refused(vault: Path, tmp_path: Path) -> None:
    file = _make(vault)
    changes: list[Callable[[dict[str, bytes], dict[str, Any]], Any]] = [
        lambda data, _: data.update({"vault/inbox.md": b"other"}),
        lambda data, _: data.pop("vault/inbox.md"),
        lambda data, _: data.update({"vault/extra.md": b"x"}),
        lambda data, _: data.pop("history.bundle"),
    ]
    for change in changes:
        _refused(_rebuild(file, change, rehash=False), tmp_path, "damaged")


@pytest.mark.parametrize(
    "name",
    ["../out.md", "/etc/x", "a/../../out.md", "a//b", ".git/hooks/pre-commit", "sub/.GIT/config", "."],
)
def test_a_name_that_leaves_the_vault_or_enters_git_is_refused(vault: Path, tmp_path: Path, name: str) -> None:
    file = _rebuild(_make(vault), lambda data, _: data.update({f"vault/{name}": b"x"}))
    _refused(file, tmp_path, "no place in a Scout folder")


@pytest.mark.parametrize("target", ["/etc", "../..", ".git/hooks"])
def test_a_link_in_the_list_that_leaves_the_vault_is_refused(vault: Path, tmp_path: Path, target: str) -> None:
    file = _rebuild(_make(vault), lambda _, manifest: manifest.update(links={"out": target}))
    _refused(file, tmp_path, "holds a link")


def test_a_link_in_the_archive_is_refused(vault: Path, tmp_path: Path) -> None:
    file = _make(vault)
    bad = file.with_name("bad.tar.gz")
    with tarfile.open(bad, "w:gz") as tar:
        info = tarfile.TarInfo("vault/x")
        info.type, info.linkname = tarfile.SYMTYPE, "/etc"
        tar.addfile(info)
    _refused(bad, tmp_path, "never puts in one")


def test_a_backup_from_a_newer_scout_is_refused(vault: Path, tmp_path: Path) -> None:
    file = _make(vault)
    newer = _rebuild(file, lambda _, manifest: manifest.update(scout_version="99.0.0"))
    with pytest.raises(BackupError, match="Update Scout here first"):
        backup.restore(newer, tmp_path / "Scout")
    assert not (tmp_path / "Scout").exists()
    _refused(_rebuild(file, lambda _, manifest: manifest.update(format_version=2)), tmp_path, "newer Scout")


def test_some_other_archive_is_refused(vault: Path, tmp_path: Path) -> None:
    other = tmp_path / "photos.tar.gz"
    with tarfile.open(other, "w:gz") as tar:
        tar.add(vault / "inbox.md", "inbox.md")
    _refused(other, tmp_path, "never puts in one")


# ----- where it restores to -----------------------------------------------


def test_restore_never_writes_into_a_folder_that_holds_something(vault: Path, tmp_path: Path) -> None:
    file = _make(vault)
    taken = tmp_path / "Scout"
    taken.mkdir()
    (taken / "mine.md").write_text("mine")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "elsewhere")
    plain = tmp_path / "file"
    plain.write_text("x")
    for target in (taken, link, plain):
        with pytest.raises(BackupError, match="already holds something"):
            backup.restore(file, target)
    assert [p.name for p in taken.iterdir()] == ["mine.md"]


def test_restore_never_overwrites_what_arrives_while_it_reads(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file, target = _make(vault), tmp_path / "there" / "Scout"
    real = backup._read

    def read(*args: Any) -> dict[str, Any]:
        target.mkdir()
        (target / "mine.md").write_text("mine")
        return real(*args)

    monkeypatch.setattr(backup, "_read", read)
    with pytest.raises(BackupError, match="already holds something"):
        backup.restore(file, target)
    assert (target / "mine.md").read_text() == "mine" and len(list(target.parent.iterdir())) == 1


def test_a_folder_finder_has_opened_counts_as_empty(vault: Path, tmp_path: Path) -> None:
    target = tmp_path / "Scout"
    target.mkdir()
    (target / ".DS_Store").write_text("")
    backup.restore(_make(vault), target)
    assert (target / "inbox.md").exists() and not (target / ".DS_Store").exists()


# ----- the sign-in list ---------------------------------------------------


def test_the_sign_in_list_names_what_the_old_computer_had(vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".scout-secrets").mkdir(parents=True)
    for name in ("telegram-bot-token", "telegram-chat-id", "weather-key"):
        (home / ".scout-secrets" / name).write_text(KEY_TEXT)
    made = backup.create(vault, tmp_path / "b.tar.gz", home=home, env={})
    lines = "\n".join(backup.again_lines(made.manifest))
    for word in ("claude auth login", "gh auth login", "claude.ai/settings/connectors", "(notes)", "weather-key"):
        assert word in lines
    assert lines.count("Telegram") == 1 and "Linear" not in lines
    assert KEY_TEXT not in json.dumps(made.manifest)


def test_every_command_the_sign_in_list_names_exists() -> None:
    import re

    import typer.main

    root = typer.main.get_command(cli.app)
    named = re.findall(r"`scoutctl ([a-z-]+)(?: ([a-z-]+))?`", "\n".join(backup.AGAIN.values()))
    assert named
    for group, command in named:
        found = root.commands[group]  # type: ignore[attr-defined]
        assert not command or command in found.commands


def test_names_from_a_backup_cannot_write_to_the_terminal(vault: Path) -> None:
    manifest = {"again": {"ids": ["claude", "nonsense"], "mcp_servers": ["a\x1b[2Jb"]}}
    lines = backup.again_lines(manifest)
    assert len(lines) == 2 and "\x1b" not in "".join(lines)


# ----- the commands, on a vault setup made --------------------------------


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A vault `bootstrap install` made for a Mac that isn't here, without jobs."""
    root = tmp_path / "old-mac" / "Scout"
    cfg = bootstrap.BootstrapConfig(
        vault=root,
        plugin_root=PLUGIN_ROOT,
        instance_name="Scout",
        instance_name_lower="scout",
        user_name="Alex",
        user_email="alex@example.com",
        timezone="",
        platform="macos",
        plugin_version=__version__,
        enabled_connectors={"slack"},
        connector_inputs={"claude_bin": "/Users/alex-old/.local/bin/claude", "max_budget": "5.00"},
        skip_jobs=True,
    )
    bootstrap.install(cfg)
    file = tmp_path / "b.tar.gz"
    backup.create(root, file)
    (tmp_path / "old-mac").rename(tmp_path / "gone")  # its paths mean nothing any more
    monkeypatch.setattr(backup.platform, "system", lambda: "Linux")
    yield file


@pytest.fixture
def cron(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in `crontab`, whose table is the returned file."""
    table, folder = tmp_path / "crontab.txt", tmp_path / "cron-bin"
    folder.mkdir()
    script = folder / "crontab"
    script.write_text(
        f'#!/bin/sh\nif [ "$1" != -l ]; then exec cp "$1" "{table}"; fi\n'
        f'[ -e "{table}" ] || {{ echo "no crontab for me" >&2; exit 1; }}\ncat "{table}"\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return table


def _claude(home: Path) -> Path:
    claude = home / ".local/bin/claude"
    claude.parent.mkdir(parents=True, exist_ok=True)
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    return claude


def test_restore_sets_up_the_jobs_with_this_computers_paths(installed: Path, cron: Path, tmp_path: Path) -> None:
    home = Path.home()
    claude = _claude(home)
    result = runner.invoke(cli.app, ["backup", "restore", str(installed), "--claude-bin", str(claude)])
    new = home / "Scout"
    assert result.exit_code == 0, result.output
    assert f"SCOUT_DATA_DIR={new}" in cron.read_text()
    config = yaml.safe_load((new / "scout-config.yaml").read_text())
    assert config["platform"] == "linux" and config["connectors"]["inputs"]["claude_bin"] == str(claude)
    pointer = engine_pointer.read_pointer(home=home)
    assert pointer is not None and pointer.vault == str(new)
    assert (new / ".git/hooks/pre-commit").exists()
    old = str(tmp_path / "old-mac")
    left = [p for p in new.rglob("*") if p.is_file() and ".git" not in p.parts and old.encode() in p.read_bytes()]
    assert left == []
    assert "claude auth login" in result.output and "old computer" in result.output


def test_a_trial_restore_leaves_this_computers_scout_alone(installed: Path, cron: Path, tmp_path: Path) -> None:
    home = Path.home()
    first = runner.invoke(cli.app, ["backup", "restore", str(installed)])
    assert "Scheduled runs are set up" in first.output
    table, pointer = cron.read_text(), engine_pointer.pointer_path(home).read_text()
    trial = tmp_path / "Trial"
    result = runner.invoke(cli.app, ["backup", "restore", str(installed), "--vault", str(trial)])
    assert (trial / "scout-config.yaml").exists()
    assert f"still runs from {home / 'Scout'}" in result.output
    assert cron.read_text() == table and engine_pointer.pointer_path(home).read_text() == pointer


def test_setup_restore_is_the_one_line_install(installed: Path, cron: Path) -> None:
    result = runner.invoke(cli.app, ["setup", "--managed-by", "install.sh", "--restore", str(installed)])
    assert "Your Scout folder is back" in result.output
    pointer = engine_pointer.read_pointer(home=Path.home())
    assert pointer is not None and pointer.managed_by == "install.sh"


def test_no_jobs_sets_up_none(installed: Path, cron: Path) -> None:
    result = runner.invoke(cli.app, ["backup", "restore", str(installed), "--no-jobs"])
    assert "No scheduled runs were set up" in result.output
    assert not cron.exists() and engine_pointer.read_pointer(home=Path.home()) is None


def test_a_last_step_that_fails_says_the_notes_are_there(
    installed: Path, cron: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_cfg: object) -> None:
        raise RuntimeError("no room")

    monkeypatch.setattr(bootstrap, "upgrade", fail)
    result = runner.invoke(cli.app, ["backup", "restore", str(installed)])
    assert result.exit_code == 1
    assert "notes are all there" in result.output and "no room" in result.output
    assert "bootstrap upgrade" in result.output and "Scheduled runs are set up" not in result.output
    assert (Path.home() / "Scout/inbox.md").exists()


def test_with_no_file_named_it_goes_in_the_home_folder(vault: Path) -> None:
    result = runner.invoke(cli.app, ["backup", "create", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    assert len(list(Path.home().glob("scout-backup-*.tar.gz"))) == 1


def test_create_says_what_the_file_is_and_what_is_not_in_it(vault: Path, tmp_path: Path) -> None:
    file = tmp_path / "mine.tar.gz"
    result = runner.invoke(cli.app, ["backup", "create", str(file), "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    assert "sign-ins are not in it" in result.output and "private notes and isn't encrypted" in result.output
    assert ".mcp.json: holds keys" in result.output
    checked = runner.invoke(cli.app, ["backup", "check", str(file)])
    assert checked.exit_code == 0 and "The backup is whole" in checked.output


def test_a_run_can_neither_make_nor_restore_one(
    installed: Path, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scout.sandbox.broker.scheduled_caller", lambda env, vault: "a scheduled run")
    monkeypatch.setenv("SCOUT_MODE", "consolidation")
    made = runner.invoke(cli.app, ["backup", "create", str(tmp_path / "x.tar.gz"), "--vault", str(vault)])
    assert made.exit_code == 4 and not (tmp_path / "x.tar.gz").exists()
    restored = runner.invoke(cli.app, ["backup", "restore", str(installed)])
    assert restored.exit_code == 4 and not (Path.home() / "Scout").exists()


def test_settings_that_name_the_old_computer_are_listed(vault: Path) -> None:
    manifest = {"vault": "/Users/alex-old/Scout", "home": "/Users/alex-old"}
    (vault / "connectors.custom.yaml").write_text("probe: /Users/alex-old/bin/tool\n")
    (vault / ".scout-state/schedule.yaml").write_text("x: /Users/alex-older/bin\n")
    assert backup.old_paths(vault, manifest) == ["connectors.custom.yaml"]


# ----- when something is in the way ---------------------------------------


def _os_error(code: int = errno.EIO) -> Callable[..., Any]:
    def fail(*_args: Any, **_kw: Any) -> Any:
        raise OSError(code, os.strerror(code))

    return fail


def test_git_that_cannot_run_or_list_stops_the_backup(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(backup.subprocess, "run", _os_error(errno.ENOENT))
        with pytest.raises(BackupError, match=r"git couldn't be run.*--without-history"):
            _make(vault)
    real = backup._git_command

    def broken(repo: Path, args: tuple[str, ...]) -> tuple[list[str], dict[str, str]]:
        argv, env = real(repo, args)
        return (["false"] if args[0] == "rev-list" else argv), env

    monkeypatch.setattr(backup, "_git_command", broken)
    with pytest.raises(BackupError, match="couldn't list the history"):
        _make(vault)
    assert not (vault.parent / "b.tar.gz").exists()


def test_a_shallow_clone_is_refused(vault: Path, tmp_path: Path) -> None:
    _git(vault, "commit", "-q", "-am", "second")
    _git(tmp_path, "clone", "-q", "--depth", "1", vault.as_uri(), str(tmp_path / "shallow"))
    with pytest.raises(BackupError, match="shallow clone"):
        _make(tmp_path / "shallow")


def test_an_ignore_list_it_cannot_read_stops_it_and_none_is_fine(vault: Path) -> None:
    (vault / ".git/info/exclude").unlink(missing_ok=True)
    assert backup._exclude(vault) == ""
    (vault / ".git/info/exclude").mkdir(parents=True)
    with pytest.raises(BackupError, match="can't read .git/info/exclude"):
        _make(vault)


def test_a_folder_it_cannot_read_stops_it(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup.os, "scandir", _os_error(errno.EACCES))
    with pytest.raises(BackupError, match="can't read the folder"):
        backup._walk(vault, None)


def test_what_goes_away_while_it_reads_is_passed_over(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (vault / "link.md").symlink_to("inbox.md")
    with monkeypatch.context() as m:
        m.setattr(backup, "_link_target", _os_error(errno.ENOENT))
        assert "link.md" not in backup._walk(vault, None).links
    real = backup._walk

    def walk(root: Path, secrets: str | None) -> backup.Found:
        found = real(root, secrets)
        found.files.append("gone.md")
        os.mkfifo(root / "pipe.md")
        found.files.append("pipe.md")  # a file when it was listed
        return found

    monkeypatch.setattr(backup, "_walk", walk)
    made = backup.create(vault, vault.parent / "b.tar.gz")
    assert "inbox.md" in made.manifest["files"]
    assert not {"gone.md", "pipe.md"} & made.manifest["files"].keys()
    monkeypatch.undo()
    with monkeypatch.context() as m:
        m.setattr(backup.os, "scandir", _os_error(errno.ENOENT))
        assert backup._walk(vault, None).files == []


def test_a_pipe_is_named_not_read(vault: Path) -> None:
    os.mkfifo(vault / "pipe")
    made = backup.create(vault, vault.parent / "b.tar.gz")
    assert {"path": "pipe", "why": backup.SPECIAL} in made.manifest["left_out"]


@pytest.mark.parametrize("hard_links", [True, False])
def test_a_file_made_there_meanwhile_is_kept(vault: Path, monkeypatch: pytest.MonkeyPatch, hard_links: bool) -> None:
    file, real = vault.parent / "b.tar.gz", backup.check

    def check(made: Path) -> dict[str, Any]:
        file.write_text("mine")
        return real(made)

    monkeypatch.setattr(backup, "check", check)
    if not hard_links:
        monkeypatch.setattr(backup.os, "link", _os_error(errno.EPERM))
    with pytest.raises(BackupError, match="never replaces a file"):
        backup.create(vault, file)
    assert file.read_text() == "mine"


def test_a_disk_without_hard_links_gets_its_backup(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup.os, "link", _os_error(errno.EPERM))
    assert backup.check(_make(vault))["files"]


def test_a_disk_error_is_told_in_words(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(BackupError, match="there is no folder"):
        backup.create(vault, tmp_path / "nowhere" / "b.tar.gz")
    for act in (backup.check, lambda file: backup.restore(file, tmp_path / "Scout")):
        with pytest.raises(BackupError, match="there is no file"):
            act(tmp_path / "none.tar.gz")
    file = _make(vault)
    monkeypatch.setattr(backup.tempfile, "TemporaryDirectory", _os_error(errno.ENOSPC))
    with pytest.raises(BackupError, match="couldn't write the backup: No space"):
        _make(vault, "c.tar.gz")
    with pytest.raises(BackupError, match="couldn't check"):
        backup.check(file)
    with pytest.raises(BackupError, match="was not made"):
        backup.restore(file, tmp_path / "Scout")
    assert not (tmp_path / "Scout").exists()


def test_a_list_that_makes_no_sense_is_refused(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = _make(vault)
    _refused(_rebuild(file, lambda _, m: m.update(links=[])), tmp_path, "makes no sense")
    _refused(_rebuild(file, lambda _, m: m.update(format="photos")), tmp_path, "is not a Scout backup")
    _refused(_rebuild(file, lambda _, m: m["history"].update(branch="refs/tags/x")), tmp_path, "names no branch")
    _refused(_rebuild(file, lambda _, m: m["history"].update(commit="0" * 40)), tmp_path, "isn't the one")
    monkeypatch.setattr(backup, "MAX_MANIFEST_BYTES", 10)
    _refused(file, tmp_path, "too big")


def _archive(file: Path, members: list[tuple[str, bytes]]) -> Path:
    with tarfile.open(file, "w:gz") as tar:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return file


def test_an_archive_with_no_list_or_more_after_it_is_refused(tmp_path: Path) -> None:
    _refused(_archive(tmp_path / "a.tar.gz", [("vault/x", b"x")]), tmp_path, "no list of its files")
    after = [("manifest.json", b"{}"), ("vault/x", b"x")]
    _refused(_archive(tmp_path / "b.tar.gz", after), tmp_path, "after its end")


def test_names_the_new_disk_cannot_tell_apart_are_refused(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file, real = _make(vault), os.open

    def same(path: Any, flags: int, *args: Any, **kw: Any) -> int:
        if flags & os.O_EXCL and str(path).endswith("inbox.md"):
            raise FileExistsError(errno.EEXIST, "exists")
        return real(path, flags, *args, **kw)

    monkeypatch.setattr(backup.os, "open", same)
    with pytest.raises(BackupError, match="can't tell apart"):
        backup.restore(file, tmp_path / "Scout")
    assert not (tmp_path / "Scout").exists()


def test_what_the_owner_set_on_the_old_computer_is_listed(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout import claude_auth
    from scout.kb import hook_paths

    class Store:
        def exists(self) -> bool:
            return True

    home = tmp_path / "home"
    owner = engine_pointer.state_dir(home)
    owner.mkdir(parents=True)
    for name in (hook_paths.RUN_LIMITS_NAME, hook_paths.PROVIDER_CONSENT_NAME):
        (owner / name).write_text("{}")
    (vault / "scout-config.yaml").write_text("connectors: [\n")  # doesn't load: no tools named, and no crash
    (vault / ".scout-state/schedule.yaml").write_text("slots: [\n")
    monkeypatch.setattr(claude_auth, "default_store", lambda _home: Store())
    again = backup.sign_ins(vault, home=home, env={})
    assert again["ids"] == ["claude", "claude-token", "limits", "consent"] and again["runtimes"] == []


def test_the_commands_say_what_they_left_and_what_to_look_at(
    vault: Path, tmp_path: Path, cron: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(backup.platform, "system", lambda: "Linux")
    _git(vault, "remote", "add", "origin", "https://alex:pw@example.com/notes.git")
    (vault / "connectors.custom.yaml").write_text(f"probe: {vault}/tool\n")
    for n in range(22):
        (vault / f"k{n}.pem").write_text("x")
    for n in range(12):
        (vault / f"token-{n}.json").write_text("{}")
    file = tmp_path / "b.tar.gz"
    both = ["backup", "create", str(file), "--vault", str(vault), "--without-history", "--keys-in-history"]
    assert runner.invoke(cli.app, both).exit_code == 2
    made = runner.invoke(cli.app, ["backup", "create", str(file), "--vault", str(vault)])
    assert made.exit_code == 0, made.output
    assert "token-0.json" in made.output and "and 2 more" in made.output  # 12 named, 10 shown
    assert "and 3 more" in made.output  # 22 and .mcp.json, 20 shown
    plain = ["backup", "create", str(tmp_path / "c.tar.gz"), "--vault", str(vault), "--without-history"]
    assert "Without the notes' git history" in runner.invoke(cli.app, plain).output

    vault.rename(tmp_path / "gone")
    said = runner.invoke(cli.app, ["backup", "restore", str(file), "--no-jobs"]).output
    assert "had a remote (origin)" in said and "pw@" not in said
    assert "still name a folder of the old computer" in said and "connectors.custom.yaml" in said


def test_restore_stops_before_it_starts_when_it_cannot_finish(installed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wrong = runner.invoke(cli.app, ["backup", "restore", str(installed), "--managed-by", "no such one"])
    assert wrong.exit_code == 2
    monkeypatch.setattr(cli.sys, "platform", "linux")
    monkeypatch.setattr("shutil.which", lambda *_a, **_kw: None)
    result = runner.invoke(cli.app, ["backup", "restore", str(installed)])
    assert result.exit_code == 1 and "--no-jobs" in result.output
    assert not (Path.home() / "Scout").exists()


def test_a_health_check_that_finds_something_fails_the_restore(
    installed: Path, cron: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = bootstrap.upgrade

    def upgrade(cfg: Any) -> Any:
        result = real(cfg)
        result.doctor.errors.append("a made-up fault")
        return result

    monkeypatch.setattr(bootstrap, "upgrade", upgrade)
    result = runner.invoke(cli.app, ["backup", "restore", str(installed)])
    assert result.exit_code == 1 and "a made-up fault" in result.output


def test_a_run_stopped_on_the_old_computer_is_not_taken_for_a_crash_on_the_new_one(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from scout import lost_runs
    from scout.health import read_outcomes

    now = datetime.now(UTC)
    row = {"runner": "scout", "mode": "morning-briefing", "pid": 4_000_000, "run_id": "01LOSTRUNAAAAAAAAAAAAAAAAA"}
    steps = [("run", "start", 60), ("session", "start", 50), ("run", "end", 40)]
    (vault / ".scout-logs" / "run-events.jsonl").write_text(
        "".join(
            json.dumps(row | {"step": s, "event": e, "ts": f"{now - timedelta(minutes=m):%Y-%m-%dT%H:%M:%S.000Z}"})
            + "\n"
            for s, e, m in steps
        )
    )
    monkeypatch.setattr(lost_runs, "boot_time", lambda: now - timedelta(minutes=5))  # the new computer, just started
    new = tmp_path / "new" / "Scout"
    backup.restore(_make(vault), new)
    (new / ".scout-logs" / "run-outcomes.jsonl").write_text("")
    assert lost_runs.settle(new, notify=lambda _v: None) == [] and read_outcomes(new) == []
