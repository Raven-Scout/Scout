"""Edges of the owner-side weights cache (:mod:`scout.lab.weights`): the Hub's odd answers, the cache's odd
contents, and the HTTP client's own wrapping. The main behaviour is in ``test_lab_weights.py``. Every cache is under
``tmp_path``; no test reaches the network (the client's opener is stood in for).
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import io
import json
import os
import urllib.error
import urllib.request
from email.message import Message
from http.client import HTTPMessage
from pathlib import Path
from typing import Any

import pytest

from scout.errors import LabError
from scout.lab import weights
from scout.lab.model import ModelRef
from tests.unit import lab_runner_helpers as h

REPO = "org/m"
REV = "1" * 40
OTHER = "2" * 40
MODEL = ModelRef(REPO, REV)
WEIGHTS = b"\x08" + b"w" * 999
CONFIG = json.dumps({"model_type": "gpt2"}).encode()
GOOD = {"model.safetensors": WEIGHTS, "config.json": CONFIG}


def _blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class Resp:
    def __init__(self, status: int, body: bytes = b"", fail: bool = False) -> None:
        self.status, self._body, self._fail, self.closed = status, body, fail, False

    def read(self, n: int = -1) -> bytes:
        if self._fail:
            raise OSError("connection reset")
        chunk, self._body = (self._body, b"") if n < 0 else (self._body[:n], self._body[n:])
        return chunk

    def close(self) -> None:
        self.closed = True


class Hub:
    """One repo at one revision. ``listing`` replaces the listing's JSON; ``serve`` replaces a file's bytes on the
    wire (the listing still gives the true size and checksum); ``status`` answers a file with that status."""

    def __init__(
        self,
        files: dict[str, bytes],
        *,
        listing: Any = None,
        raw_listing: bytes | None = None,
        serve: dict[str, bytes] | None = None,
        status: dict[str, int] | None = None,
        down: bool = False,
    ) -> None:
        self.files, self._listing, self._raw = files, listing, raw_listing
        self.serve, self.status, self.down = serve or {}, status or {}, down
        self.resolved: list[str] = []

    def listing(self) -> Any:
        if self._listing is not None:
            return self._listing
        siblings = []
        for name, data in self.files.items():
            entry: dict[str, Any] = {"rfilename": name, "size": len(data)}
            if name.endswith(".safetensors"):
                entry["lfs"] = {"sha256": hashlib.sha256(data).hexdigest()}
            else:
                entry["blobId"] = _blob(data)
            siblings.append(entry)
        return {"sha": REV, "siblings": siblings}

    def get(self, url: str, token: str | None) -> Resp:
        if self.down:
            raise OSError("network is unreachable")
        if "/api/models/" in url:
            return Resp(200, self._raw if self._raw is not None else json.dumps(self.listing()).encode())
        name = url.rsplit(f"/resolve/{REV}/", 1)[-1]
        self.resolved.append(name)
        if name in self.status:
            return Resp(self.status[name])
        return Resp(200, self.serve.get(name, self.files.get(name, b"")))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return weights.cache_root({"HOME": str(tmp_path / "home")})


@pytest.fixture(autouse=True)
def plenty_of_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(weights, "free_bytes", lambda _path: 10**15)


def _fetch(root: Path, hub: Hub, models: list[ModelRef] | None = None, **kw: Any) -> list[weights.Fetched]:
    args: dict[str, Any] = {"max_bytes": 1 << 30, "floor_bytes": 0, "in_use": set(), "token": None, "http": hub}
    args.update(kw)
    return weights.fetch([MODEL] if models is None else models, root=root, **args)


def _index(root: Path) -> dict[str, Any]:
    return json.loads((root / weights.INDEX_NAME).read_text(encoding="utf-8"))


def _set_index(root: Path, index: dict[str, Any]) -> None:
    (root / weights.INDEX_NAME).write_text(json.dumps(index), encoding="utf-8")


# -- the folder walk ------------------------------------------------------------------------------------------------


def test_why_not_a_dir_names_only_links_and_non_folders(tmp_path: Path) -> None:
    (tmp_path / "d").mkdir()
    (tmp_path / "f").write_text("", encoding="utf-8")
    (tmp_path / "l").symlink_to(tmp_path / "d")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert weights._why_not_a_dir(fd, "missing", tmp_path / "missing") is None
        assert weights._why_not_a_dir(fd, "d", tmp_path / "d") is None
        assert "isn't a folder" in str(weights._why_not_a_dir(fd, "f", tmp_path / "f"))
        assert "symbolic link" in str(weights._why_not_a_dir(fd, "l", tmp_path / "l"))
    finally:
        os.close(fd)


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\0b"])
def test_a_folder_name_that_isnt_plain_is_refused(tmp_path: Path, name: str) -> None:
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(LabError, match="not a plain folder name"):
            weights._step(fd, name, tmp_path / "x", create=True)
    finally:
        os.close(fd)


def test_a_folder_gone_as_it_is_made_fails_the_walk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def made_elsewhere(*_a: Any, **_k: Any) -> None:
        raise FileExistsError  # another process made it, and it is gone again by the open

    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        monkeypatch.setattr(weights.os, "mkdir", made_elsewhere)
        with pytest.raises(FileNotFoundError):
            weights._step(fd, "new", tmp_path / "new", create=True)
    finally:
        monkeypatch.undo()
        os.close(fd)


def test_a_folder_that_cant_be_opened_fails_the_walk_as_it_is(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o000)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(PermissionError):
            weights._step(fd, "locked", locked, create=False)
    finally:
        os.close(fd)
        locked.chmod(0o700)


def test_a_link_swapped_in_after_the_look_is_still_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The open refuses a link (O_NOFOLLOW) even when the look before it saw a folder there."""
    (tmp_path / "real").mkdir()
    (tmp_path / "l").symlink_to(tmp_path / "real")
    monkeypatch.setattr(weights, "_why_not_a_dir", lambda *_a: None)
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(LabError, match="symbolic link or not a folder"):
            weights._step(fd, "l", tmp_path / "l", create=False)
    finally:
        os.close(fd)


def test_nothing_reads_from_a_cache_that_isnt_there(tmp_path: Path) -> None:
    root = weights.cache_root({"HOME": str(tmp_path / "nobody")})
    assert weights.read_index(root) == {"revisions": {}}
    assert weights._revision_dirs(root) == []
    assert weights._open_file(root, MODEL, "config.json") is None
    weights._remove_revision(root, REPO, REV)  # nothing to remove, nothing raised
    assert not root.parent.parent.exists()


def test_a_folder_where_a_file_goes_isnt_a_cached_file(root: Path) -> None:
    (root / REPO / REV / "config.json").mkdir(parents=True)
    assert weights._open_file(root, MODEL, "config.json") is None


def test_the_listing_of_revisions_skips_what_isnt_one(root: Path) -> None:
    (root / REPO / REV).mkdir(parents=True)
    (root / REPO / "main").mkdir()  # a branch name, not a commit
    (root / REPO / "notes.txt").write_text("", encoding="utf-8")
    assert weights._revision_dirs(root) == [(REPO, REV, root / REPO / REV)]


def test_a_removed_revision_leaves_its_repo_folders_when_others_remain(root: Path) -> None:
    for rev in (REV, OTHER):
        (root / REPO / rev).mkdir(parents=True)
        (root / REPO / rev / "model.safetensors").write_bytes(b"x")
    weights._remove_revision(root, REPO, REV)
    assert sorted(p.name for p in (root / REPO).iterdir()) == [OTHER]
    weights._remove_revision(root, REPO, OTHER)
    assert list(root.iterdir()) == []  # the empty repo folders go with the last revision


# -- the disk, the token and the index ----------------------------------------------------------------------------


def test_free_bytes_asks_the_nearest_existing_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # the real free_bytes
    asked: list[str] = []
    real = os.statvfs

    def statvfs(path: str) -> os.statvfs_result:
        asked.append(path)
        return real(path)

    monkeypatch.setattr(weights.os, "statvfs", statvfs)
    free = weights.free_bytes(tmp_path / "not" / "yet")
    assert isinstance(free, int) and free > 0
    assert asked == [os.path.realpath(tmp_path)]


def test_free_bytes_is_none_when_the_volume_cant_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()

    def fails(_path: str) -> os.statvfs_result:
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(weights.os, "statvfs", fails)
    assert weights.free_bytes(tmp_path) is None


def test_no_home_and_no_hf_home_is_no_login(tmp_path: Path) -> None:
    assert weights.read_token({}, {}) is None
    hf = tmp_path / "hf"
    hf.mkdir()
    (hf / "token").write_text("hf_abc\n", encoding="utf-8")
    assert weights.read_token({}, {"HF_HOME": str(hf)}) == "hf_abc"


def test_an_index_that_isnt_an_object_reads_as_empty(root: Path) -> None:
    root.mkdir(parents=True)
    for body in ("[]", '{"revisions": []}', "nope", '"text"'):
        (root / weights.INDEX_NAME).write_text(body, encoding="utf-8")
        assert weights.read_index(root) == {"revisions": {}}


def test_a_fetch_waits_for_another_one_then_goes_ahead(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another fetch holds the cache's lock; this one waits (asking whether to stop), then takes its turn."""
    with weights._dir(root, create=True) as folder:
        assert folder is not None
        other = os.open(weights.LOCK_NAME, os.O_WRONLY | os.O_CREAT, 0o200, dir_fd=folder)
    fcntl.flock(other, fcntl.LOCK_EX)
    asked: list[int] = []

    def ask() -> None:
        asked.append(1)

    def other_finishes(_s: float) -> None:
        fcntl.flock(other, fcntl.LOCK_UN)

    monkeypatch.setattr(weights.time, "sleep", other_finishes)
    try:
        with weights._locked(root, ask):
            entered = True
    finally:
        os.close(other)
    assert entered and asked == [1]


# -- the Hub's answers ----------------------------------------------------------------------------------------------


def test_a_hub_that_cant_be_reached_is_named(root: Path) -> None:
    with pytest.raises(LabError, match=f"the Hub refused {REPO}: network is unreachable"):
        _fetch(root, Hub(GOOD, down=True))


@pytest.mark.parametrize(
    ("hub", "why"),
    [
        (Hub(GOOD, raw_listing=b"not json"), "the file listing isn't JSON"),
        (Hub(GOOD, listing={"sha": REV}), "the file listing has no files"),
        (Hub(GOOD, listing=["model.safetensors"]), "the file listing has no files"),
        (
            Hub(GOOD, listing={"siblings": [{"rfilename": "model.safetensors", "lfs": {"sha256": "0" * 64}}]}),
            "a file without a size",
        ),
        (
            Hub(GOOD, listing={"siblings": [{"rfilename": "model.safetensors", "size": True, "lfs": {}}]}),
            "a file without a size",
        ),
    ],
)
def test_a_listing_that_cant_be_used_is_refused(root: Path, hub: Hub, why: str) -> None:
    with pytest.raises(LabError, match=why):
        _fetch(root, hub)
    assert hub.resolved == []


def test_a_listing_too_large_is_refused(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(weights, "LISTING_MAX_BYTES", 16)
    with pytest.raises(LabError, match="the file listing is too large"):
        _fetch(root, Hub(GOOD))


def test_a_listing_read_that_fails_is_the_hubs(root: Path) -> None:
    class Broken(Hub):
        def get(self, url: str, token: str | None) -> Resp:
            return Resp(200, fail=True)

    with pytest.raises(LabError, match="connection reset"):
        _fetch(root, Broken(GOOD))


@pytest.mark.parametrize(
    ("hub", "why"),
    [
        (Hub(GOOD, status={"model.safetensors": 403}), "403"),
        (Hub(GOOD, serve={"model.safetensors": WEIGHTS + b"extra"}), "size mismatch"),
        (Hub(GOOD, serve={"model.safetensors": WEIGHTS[:-10]}), "size mismatch"),
    ],
)
def test_a_download_that_isnt_the_listed_file_is_refused(root: Path, hub: Hub, why: str) -> None:
    with pytest.raises(LabError, match=why):
        _fetch(root, hub)
    assert not (root / REPO / REV / "model.safetensors").exists()
    assert [p.name for p in (root / REPO / REV).iterdir() if p.name.endswith(weights.PART_SUFFIX)] == []


def test_a_large_tokenizer_file_isnt_read_for_remote_code(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(weights, "CONFIG_PARSE_MAX_BYTES", 8)
    files = {**GOOD, "tokenizer.json": json.dumps({"auto_map": {"x": "y"}}).encode()}
    got = _fetch(root, Hub(files))  # a vocabulary that big isn't parsed; only *config.json always is
    assert sorted(f.path.name for f in got) == ["config.json", "model.safetensors", "tokenizer.json"]


def test_a_json_file_that_isnt_json_is_kept_unless_it_is_a_config(root: Path) -> None:
    files = {**GOOD, "vocab.json": b"\xff not json"}
    got = _fetch(root, Hub(files))
    assert "vocab.json" in [f.path.name for f in got]


def test_a_missing_json_file_is_unusable_only_when_it_is_a_config(root: Path) -> None:
    root.mkdir(parents=True)
    weights._check_json(MODEL, root, "vocab.json", 10)  # gone: nothing to rule out
    with pytest.raises(weights._Unusable, match="unreadable config.json"):
        weights._check_json(MODEL, root, "config.json", 10)


# -- what the cache already holds ---------------------------------------------------------------------------------


def test_a_file_of_the_wrong_size_already_there_is_fetched_again(root: Path) -> None:
    folder = root / REPO / REV
    folder.mkdir(parents=True)
    (folder / "model.safetensors").write_bytes(b"short")
    hub = Hub(GOOD)
    _fetch(root, hub)
    assert "model.safetensors" in hub.resolved
    assert (folder / "model.safetensors").read_bytes() == WEIGHTS


def test_an_index_entry_without_a_good_sha_is_checked_not_trusted(root: Path) -> None:
    _fetch(root, Hub(GOOD))
    index = _index(root)
    entry = index["revisions"][f"{REPO}@{REV}"]
    entry.pop("complete")
    entry["files"]["model.safetensors"]["sha256"] = "not-a-sha"
    _set_index(root, index)
    hub = Hub(GOOD)
    _fetch(root, hub)
    assert hub.resolved == []  # read back, found right, not fetched again
    assert _index(root)["revisions"][f"{REPO}@{REV}"]["files"]["model.safetensors"]["sha256"] == (
        hashlib.sha256(WEIGHTS).hexdigest()
    )


@pytest.mark.parametrize(
    "spoil",
    [
        lambda files: files.__setitem__("../escape.safetensors", {"size": 1, "sha256": "0" * 64}),
        lambda files: files["model.safetensors"].__setitem__("sha256", "short"),
        lambda files: files["model.safetensors"].__setitem__("size", 3),
        lambda files: files.pop("model.safetensors"),
    ],
    ids=["unsafe-name", "bad-sha", "size-changed", "no-weights"],
)
def test_a_cached_revision_the_index_cant_vouch_for_is_listed_again(root: Path, spoil: Any) -> None:
    _fetch(root, Hub(GOOD))
    index = _index(root)
    spoil(index["revisions"][f"{REPO}@{REV}"]["files"])
    _set_index(root, index)
    assert weights._cached(root, index, MODEL) is None
    got = _fetch(root, Hub(GOOD))
    assert sorted(f.path.name for f in got) == ["config.json", "model.safetensors"]


# -- the download's checks ----------------------------------------------------------------------------------------


def test_a_download_stops_for_a_stop_and_for_the_floor(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(LabError, match="stopped by the owner"):
        weights._Checks(root, 0, lambda: "stopped by the owner")()
    checks = weights._Checks(root, 0, lambda: None)
    checks()
    checks.should_stop = lambda: "late"
    checks()  # asked again only after CHECK_EVERY_S
    monkeypatch.setattr(weights, "free_bytes", lambda _p: 10)
    with pytest.raises(LabError, match=weights.FLOOR_REASON):
        weights._Checks(root, 100, None)()
    monkeypatch.setattr(weights, "free_bytes", lambda _p: None)
    with pytest.raises(LabError, match=weights.FLOOR_REASON):  # a volume that can't be read can't be shown above it
        weights._Checks(root, 100, None)()


# -- what fetch is asked for ----------------------------------------------------------------------------------------


def test_fetching_nothing_needs_nothing(root: Path) -> None:
    assert _fetch(root, Hub(GOOD, down=True), models=[], max_bytes=0) == []
    assert not root.exists()


def test_a_model_named_twice_is_fetched_once(root: Path) -> None:
    hub = Hub(GOOD)
    got = _fetch(root, hub, models=[MODEL, MODEL])
    assert sorted(f.path.name for f in got) == ["config.json", "model.safetensors"]
    assert sorted(hub.resolved) == ["config.json", "model.safetensors"]


@pytest.mark.parametrize("model", [ModelRef("org/m", "main"), ModelRef("not a repo", REV)])
def test_a_model_not_pinned_to_a_commit_is_refused(root: Path, model: ModelRef) -> None:
    with pytest.raises(LabError, match="isn't a model pinned to a commit"):
        _fetch(root, Hub(GOOD), models=[model])
    assert not root.exists()


def test_in_use_skips_a_note_that_cant_be_read(tmp_path: Path) -> None:
    vault = h.make_vault(tmp_path, status="planned")
    note = h.exp_dir(vault).parent / "E5-broken.md"
    note.write_bytes(b"\xff\xfe not utf-8")
    weights.in_use(vault)  # the unreadable note is skipped, not raised
    assert weights.in_use(tmp_path / "no-vault") == set()


# -- the real client, without the network -------------------------------------------------------------------------


def test_the_hub_client_wraps_answers_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    client = weights.HubHttp(timeout_s=5)
    sent: list[urllib.request.Request] = []

    class Answer(io.BytesIO):
        status = 200

    def ok(req: urllib.request.Request, timeout: float) -> Answer:
        sent.append(req)
        assert timeout == 5
        return Answer(b"payload")

    monkeypatch.setattr(client._opener, "open", ok)
    resp = client.get("https://huggingface.co/api/models/org/m", "hf_tok")
    assert resp.status == 200 and resp.read(3) == b"pay" and resp.read() == b"load"
    resp.close()
    assert sent[0].unredirected_hdrs.get("Authorization") == "Bearer hf_tok"
    client.get("https://huggingface.co/api/models/org/m", None)
    assert "Authorization" not in sent[1].unredirected_hdrs

    def missing(req: urllib.request.Request, timeout: float) -> Answer:
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", Message(), io.BytesIO(b""))

    monkeypatch.setattr(client._opener, "open", missing)
    status = client.get("https://huggingface.co/x", None)
    assert status.status == 404 and status.read() == b""
    status.close()


@pytest.mark.parametrize(
    "url", ["https://huggingface.co:8443/x", "http://huggingface.co/x", "https://u:p@huggingface.co/x"]
)
def test_a_hub_url_with_an_odd_port_scheme_or_user_isnt_the_hub(url: str) -> None:
    assert weights._hub_host(url) is None


def test_a_redirect_to_the_hub_without_a_token_carries_none() -> None:
    req = urllib.request.Request("https://huggingface.co/org/m/resolve/x")
    new = weights._HubRedirects().redirect_request(
        req, io.BytesIO(b""), 302, "Found", HTTPMessage(), "https://huggingface.co/other"
    )
    assert new is not None and "Authorization" not in new.unredirected_hdrs
