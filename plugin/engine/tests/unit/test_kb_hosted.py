"""An account's vault clone that ``scoutctl mcp serve --accounts`` serves is written with no link followed (#1156).

Each writer of a state folder (the kb read log, the privacy index, the relate cache, the shared-reads ledger) is run
three ways: in a hosted vault whose folder is a link into another account's vault, which must stay as it was; in a
hosted vault with plain folders, where the write must land; and in a vault this process doesn't host, where a link
the owner made is followed as it always was. The links stand for a folder swapped after the server checked it: the
check itself is ``test_mcp_accounts.py``'s.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scout import delegate_mirror as dm
from scout import mcp_accounts as ma
from scout import mcp_server as ms
from scout.kb import hosted, read, read_log, shared_reads
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.privacy import load_policy
from scout.kb.relate_backend import RELATE_CACHE_DIR, RelateBackend
from scout.safe_write import UnsafeFileError
from tests.unit.privacy_vault_helpers import NO_AUTO_MAINTENANCE, git, git_env
from tests.unit.test_kb_relate_backend import _FakeRelateDriver

CONFIG = "privacy:\n  delegates:\n    duet:\n      include_private: true\n"
NOTE = "knowledge-base/topics/pricing.md"
SHARED_INPUT = {"owner": "priya@example.com", "path": "topics/plan.md"}
SHARED_TEXT = "The rollout plan moves the catalog work to the second week and leaves the billing cleanup for later."


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(vault: Path, subject: str) -> None:
    git(vault, *NO_AUTO_MAINTENANCE, "add", "-A")
    git(vault, *NO_AUTO_MAINTENANCE, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", subject)


def make_mirror(vault: Path) -> Path:
    """A delegate mirror's repository with one note."""
    manifest = {"schema_version": 1, "generator": "scoutctl delegate sync", "delegate": "duet", "files": 2}
    _write(vault / "scout-config.yaml", CONFIG)
    _write(vault / dm.MANIFEST_PATH, json.dumps(manifest) + "\n")
    _write(vault / NOTE, f"---\nname: pricing\ntype: topic\n---\n\n# Pricing\n\nNotes for {vault.name}.\n")
    os.utime(vault / NOTE, (1_700_000_000, 1_700_000_000))  # old enough for the index to keep it
    git(vault, "init", "-q", "-b", "main")
    _commit(vault, "mirror")
    return vault


def token(account: str) -> str:
    return f"scout_{account}-token"


def accounts_text(vaults: dict[str, Path]) -> str:
    return yaml.safe_dump(
        {
            "schema_version": 1,
            "accounts": [
                {"id": a, "vault": str(v), "tokens": [{"agent": "duet", "sha256": ms.token_hash(token(a))}]}
                for a, v in vaults.items()
            ],
        }
    )


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SCOUT_DATA_DIR", "SCOUT_READER", "SCOUT_MODE", read_log.ENV_RUN):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(hosted, "_vaults", frozenset())
    clear_frontmatter_cache()


@pytest.fixture
def vaults(tmp_path: Path) -> dict[str, Path]:
    out = {a: make_mirror(tmp_path.resolve() / a) for a in ("alpha", "bravo")}
    for vault in out.values():
        git(vault, "config", "core.symlinks", "false")
    return out


# ----- the four writers -----------------------------------------------------------------------------------------


def write_read_log(vault: Path) -> None:
    read_log.log_event(
        vault,
        reader="delegate:duet",
        command="get",
        surface=None,
        args=None,
        returned=1,
        denied=0,
        private_paths=0,
        blocked=False,
    )


def write_index(vault: Path) -> None:
    read.all_labels(vault, load_policy(vault))


def write_relate(vault: Path) -> None:
    RelateBackend(vault, "elsewhere", driver=_FakeRelateDriver()).build()


def write_ledger(vault: Path) -> None:
    assert shared_reads.record_tool_call(vault, SHARED_INPUT, SHARED_TEXT)


Writer = Callable[[Path], None]
# The writer, the folder it writes in, a pattern of what it leaves there, and whether a link there raises (the other
# two are best effort: a read never fails because its log or its index couldn't be written).
WRITERS: dict[str, tuple[Writer, str, str, bool]] = {
    "the kb read log": (write_read_log, ".scout-logs", "kb-reads.jsonl", False),
    "the privacy index": (write_index, ".scout-cache", "privacy-index.json", False),
    "the relate cache": (write_relate, RELATE_CACHE_DIR, "elsewhere-*", True),
    "the shared-reads ledger": (write_ledger, shared_reads.LEDGER_DIR, "*.json", True),
}
LINKED = [
    ("the kb read log", ".scout-logs"),
    ("the privacy index", ".scout-cache"),
    ("the relate cache", ".scout-cache"),
    ("the relate cache", RELATE_CACHE_DIR),
    ("the shared-reads ledger", ".scout-cache"),
    ("the shared-reads ledger", shared_reads.LEDGER_DIR),
]


def tree(folder: Path) -> dict[str, bytes | None]:
    return {str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None for p in sorted(folder.rglob("*"))}


def link(vault: Path, rel: str, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    (vault / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / rel).symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize(("name", "rel"), LINKED)
def test_a_writer_follows_no_link_in_a_hosted_vault(
    vaults: dict[str, Path], name: str, rel: str, capsys: pytest.CaptureFixture[str]
) -> None:
    writer, _folder, _left, raises = WRITERS[name]
    ma.parse_accounts(accounts_text(vaults), "f", {})
    theirs = vaults["bravo"] / rel
    link(vaults["alpha"], rel, theirs)
    before = tree(theirs)
    if raises:
        with pytest.raises(UnsafeFileError, match="a symlink"):
            writer(vaults["alpha"])
    else:
        writer(vaults["alpha"])
    assert tree(theirs) == before
    assert (vaults["alpha"] / rel).is_symlink()  # refused, not replaced
    assert ("couldn't write the kb audit log" in capsys.readouterr().err) is (name == "the kb read log")


@pytest.mark.parametrize("name", WRITERS)
def test_a_writer_writes_a_hosted_vaults_plain_folders(vaults: dict[str, Path], name: str) -> None:
    writer, folder, left, _raises = WRITERS[name]
    ma.parse_accounts(accounts_text(vaults), "f", {})
    writer(vaults["alpha"])
    files = list((vaults["alpha"] / folder).glob(left))
    assert files and all(f.stat().st_mode & 0o777 == 0o600 for f in files)
    assert not (vaults["bravo"] / folder).exists()
    assert not list((vaults["alpha"] / folder).glob(".*"))  # no temp file left


@pytest.mark.parametrize(("name", "rel"), LINKED)
def test_a_vault_that_isnt_hosted_keeps_its_owners_link(
    vaults: dict[str, Path], tmp_path: Path, name: str, rel: str
) -> None:
    """Single-vault mode: the owner's own link to another disk is written through, as it always was."""
    writer, folder, left, _raises = WRITERS[name]
    ma.SingleVaultGrants(vaults["alpha"], ms.TokenStore.parse(f"duet {ms.token_hash('t')}", "x"), {})
    link(vaults["alpha"], rel, tmp_path / "disk")
    writer(vaults["alpha"])
    assert list((vaults["alpha"] / folder).glob(left)) and any((tmp_path / "disk").iterdir())


def test_only_an_accounts_file_hosts_a_vault(vaults: dict[str, Path], tmp_path: Path) -> None:
    alpha = vaults["alpha"]
    assert not hosted.is_hosted(alpha)
    ma.parse_accounts(accounts_text({"alpha": alpha}), "f", {})
    (tmp_path / "alias").symlink_to(alpha, target_is_directory=True)
    view = alpha / ".git" / "scout-delegate-views" / "v"
    assert hosted.is_hosted(alpha) and hosted.is_hosted(tmp_path / "alias") and hosted.is_hosted(view)
    assert not hosted.is_hosted(vaults["bravo"]) and not hosted.is_hosted(alpha.with_name("alpha-2"))


def test_a_hosted_privacy_index_is_kept_and_never_read_through_a_link(vaults: dict[str, Path]) -> None:
    alpha, bravo = vaults["alpha"], vaults["bravo"]
    ma.parse_accounts(accounts_text(vaults), "f", {})
    for vault in (alpha, bravo):
        write_index(vault)
    index = alpha / ".scout-cache" / read.INDEX_FILENAME
    policy, files = read._read_index(index)
    assert policy is not None and NOTE in files
    index.unlink()
    index.symlink_to(bravo / ".scout-cache" / read.INDEX_FILENAME)
    assert read._read_index(index) == (None, {})


def test_a_hosted_relate_snapshot_is_reused_and_pruned(vaults: dict[str, Path]) -> None:
    alpha = vaults["alpha"]
    ma.parse_accounts(accounts_text(vaults), "f", {})
    driver = _FakeRelateDriver()
    backend = RelateBackend(alpha, "elsewhere", driver=driver)
    assert backend.entity("pricing") is not None and backend.entity("nobody") is None
    assert driver.write_opens == 1  # the second question reused the snapshot
    folder = alpha / RELATE_CACHE_DIR
    assert folder.stat().st_mode & 0o777 == 0o700
    (first,) = folder.glob("elsewhere-*.rl")
    _write(alpha / "knowledge-base/topics/new.md", "# New\n")
    backend.entity("pricing")
    (second,) = folder.glob("elsewhere-*.rl")
    assert second != first and driver.write_opens == 2

    # A pointer at a store that isn't the folder's own plain file isn't opened: the snapshot is built again.
    pointer = folder / "elsewhere-current.json"
    doc = json.loads(pointer.read_text(encoding="utf-8"))
    decoy = alpha / ".scout-cache" / "decoy.rl"
    decoy.write_text(second.read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "link.rl").symlink_to(decoy)
    for opens, planted in ((3, "../decoy.rl"), (4, "link.rl")):
        pointer.write_text(json.dumps({**doc, "store_file": planted}), encoding="utf-8")
        assert backend.entity("pricing") is not None and driver.write_opens == opens
        assert json.loads(pointer.read_text(encoding="utf-8")) == doc


def test_a_failed_hosted_relate_build_leaves_nothing(
    vaults: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ma.parse_accounts(accounts_text(vaults), "f", {})
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temp))
    with pytest.raises(RuntimeError, match="simulated build crash"):
        RelateBackend(vaults["alpha"], "elsewhere", driver=_FakeRelateDriver(fail_writes=True)).build()
    assert not list(temp.iterdir()) and not list((vaults["alpha"] / RELATE_CACHE_DIR).iterdir())


# ----- through the server ---------------------------------------------------------------------------------------


def call(srv: ms.ScoutMCP, account: str) -> ms.Response:
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get", "arguments": {"ref": NOTE}}}
    headers = {"Authorization": f"Bearer {token(account)}"}
    return srv.handle("POST", ms.ENDPOINT, headers, json.dumps(message).encode())


def test_a_folder_swapped_after_the_servers_check_is_not_written_through(
    vaults: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "accounts.yaml"
    file.write_text(accounts_text(vaults), encoding="utf-8")
    file.chmod(0o600)
    srv = ms.ScoutMCP(None, None, {}, grants=ma.AccountsFile(file, {}, check_owner=False), log=lambda _l: None)
    assert [call(srv, a).status for a in vaults] == [200, 200]
    theirs = vaults["bravo"] / ".scout-logs"
    before = tree(theirs)
    assert list(before) == ["kb-reads.jsonl"]

    monkeypatch.setattr(ma._VaultGuard, "problem", lambda _self: None)  # it looked just before the swap
    mine = vaults["alpha"] / ".scout-logs"
    mine.rename(mine.with_name("aside"))
    link(vaults["alpha"], ".scout-logs", theirs)
    resp = call(srv, "alpha")
    answer: dict[str, Any] = resp.body["result"]["structuredContent"]
    assert resp.status == 200 and answer["ok"] is True  # a read never fails for its log
    assert tree(theirs) == before
    assert "couldn't write the kb audit log" in capsys.readouterr().err


# ----- core.symlinks=false --------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "true"])
def test_a_clone_that_checks_out_links_is_refused_at_load(vaults: dict[str, Path], value: str | None) -> None:
    ma.parse_accounts(accounts_text(vaults), "f", {})
    if value is None:
        git(vaults["bravo"], "config", "--unset", "core.symlinks")
    else:
        git(vaults["bravo"], "config", "core.symlinks", value)
    with pytest.raises(ma.AccountsError, match=r"account bravo: git may check out links .*core\.symlinks"):
        ma.parse_accounts(accounts_text(vaults), "f", {})
    git(vaults["bravo"], "config", "core.symlinks", "no")  # git's other spelling of false
    ma.parse_accounts(accounts_text(vaults), "f", {})


def test_a_reload_refuses_a_clone_that_checks_out_links(vaults: dict[str, Path], tmp_path: Path) -> None:
    file = tmp_path / "accounts.yaml"
    file.write_text(accounts_text(vaults), encoding="utf-8")
    store = ma.AccountsFile(file, {}, check_owner=False)
    assert store.authenticate(token("alpha")).grant is not None
    git(vaults["alpha"], "config", "core.symlinks", "true")
    file.write_text(accounts_text(vaults) + "# touched\n", encoding="utf-8")
    lookup = store.authenticate(token("alpha"))
    assert lookup.refused == "unavailable" and "core.symlinks" in lookup.reason


def test_a_committed_link_reaches_a_hosted_clone_as_a_plain_file(vaults: dict[str, Path], tmp_path: Path) -> None:
    """What the setting is for: the owner's mirror commits a link where the server writes, and a pull brings it."""
    source = make_mirror(tmp_path.resolve() / "source")
    clone = tmp_path.resolve() / "clone"
    subprocess.run(
        ["git", "clone", "-q", "-c", "core.symlinks=false", str(source), str(clone)],
        check=True,
        env=git_env(),
        capture_output=True,
    )
    pair = {"charlie": clone, "bravo": vaults["bravo"]}
    file = tmp_path / "accounts.yaml"
    file.write_text(accounts_text(pair), encoding="utf-8")
    store = ma.AccountsFile(file, {}, check_owner=False)
    assert store.authenticate(token("charlie")).grant is not None

    (source / ".scout-logs").symlink_to(vaults["bravo"] / ".scout-logs", target_is_directory=True)
    git(source, *NO_AUTO_MAINTENANCE, "add", "-f", ".scout-logs")
    _commit(source, "a link where the server writes")
    git(clone, *NO_AUTO_MAINTENANCE, "pull", "-q", "--ff-only")
    assert (clone / ".scout-logs").is_file() and not (clone / ".scout-logs").is_symlink()
    lookup = store.authenticate(token("charlie"))
    assert lookup.refused == "unsafe" and lookup.reason == ".scout-logs is not a folder"
    assert store.authenticate(token("bravo")).grant is not None
