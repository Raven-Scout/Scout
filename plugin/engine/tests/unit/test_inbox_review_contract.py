"""`scoutctl inbox review … --json` is a contract with the macOS app's inbox review sheet (#550 V4b3).

``tests/fixtures/contract/inbox-review.json`` is the only copy; the app's tests read it from their bundle
(#944). Set ``SCOUT_REGEN_CONTRACT=1`` to rewrite it from the deterministic vault below, never by hand, and update
what ``apps/macos/ScoutTests/Engine/InboxReviewTests.swift`` expects in the same commit.

One document holds each output the app reads, under a key per command:

- ``review``: ``inbox review --json``. An observation with a no-break space (shown as ``\\u{00A0}``) and a
  look-alike word, a held comment, and an op over the day's limit.
- ``accept``: ``inbox review accept <ULID> --confirm <ULID> --json``.
- ``accepted``: ``inbox review --accepted --json``: one accepted observation kept private, one promoted.
- ``promote_preview``: ``inbox review promote <ULID> --preview --json``, with the delegates who would see it.
- ``promote``: ``inbox review promote <ULID> --to <them> --previewed <sha> --confirm <ULID> --json``.
- ``unpromote_preview``: ``inbox review unpromote <ULID> --preview --json``.
- ``refusal``: a refused command's ``--json`` (promoting a promoted note again).

Reviewing in batches, from a second vault (:func:`build_bulk_vault`), so the documents above stay as they are:

- ``digest``: ``inbox review --digest --json``: an item for each landing P1 has and for each hold.
- ``show``, ``show_dirty``, ``show_conflict``, ``show_missing``: ``inbox review show <ULID> --json`` for a note edit
  in each state. ``show_document``: the same for a document, which would file a new note.
- ``batch_preview`` and ``batch_accept``: ``inbox review accept --all --preview --json``, then the same with
  ``--previewed`` and ``--confirm-batch``. ``batch_reject``: ``inbox review reject --all …``.
- ``undo_preview`` and ``undo``: ``inbox review undo --batch <id> …``, where one item changed since.
- ``batches``: ``inbox review batches --json`` after all of it, with a batch a crash cut short.

The values come from the library calls the CLI makes, with a fixed clock; the CLI's own output is checked
against the same keys below. All text is stand-in text. A new field or state goes into the builder, never the
JSON.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import delegate_apply as da
from scout import delegate_batches as db
from scout import delegate_holds as dh
from scout import delegate_inbox as di
from scout import delegate_mirror as dm
from scout import delegate_proposals as dp
from scout import delegate_records as rec
from scout import delegate_review as dr
from scout.cli import app
from scout.repo_sync import RepoSyncError

from .privacy_vault_helpers import git

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "inbox-review.json"

NOW = dt.datetime(2026, 11, 19, 12, 0, tzinfo=dt.UTC)
STAMP = "2026-11-19T12:00:00Z"
D = "grok-personal"
DATE = "2026-11-19"

CONFIG = """user:
  timezone: America/New_York
privacy:
  delegates:
    grok-personal: {}
    duet:
      include_private: true
    research-bot: {}
"""


def _ulid(minutes_before: int, tail: str) -> str:
    """A ULID made ``minutes_before`` NOW, with a fixed random part."""
    ms = int((NOW - dt.timedelta(minutes=minutes_before)).timestamp() * 1000)
    head = ""
    for _ in range(10):
        head = dp._CROCKFORD[ms % 32] + head
        ms //= 32
    assert len(tail) == 16
    return head + tail


OBSERVATION = _ulid(50, "00000000000000AB")
COMMENT = _ulid(40, "00000000000000CD")
LIMITED = _ulid(30, "00000000000000EF")
KEPT = _ulid(20, "00000000000000GH")
PROMOTED = _ulid(10, "00000000000000JK")

PROPOSALS: list[tuple[str, str, dict[str, Any]]] = [
    (
        OBSERVATION,
        "observation",
        {
            "text": "The supplier said the new parts ship in two weeks.\nThe next\u00a0payment is due on the 1st.",
            "about": "Parts: supplier",
            "source": "https://example.com/supplier-update",
        },
    ),
    (COMMENT, "action_item_op", {"op": "add-comment", "tag": "AB12", "date": DATE, "args": {"comment": "Done?"}}),
    (LIMITED, "action_item_op", {"op": "mark-done", "tag": "CD34", "date": DATE, "args": {}}),
    (KEPT, "observation", {"text": "The office moves to the third floor in March."}),
    (PROMOTED, "observation", {"text": "The team meeting moved to Thursdays."}),
]
# A look-alike word: a Cyrillic a (U+0430) in "payment", put into the first observation below.
LOOK_ALIKE = "p\u0430yment"


def _commit(vault: Path, message: str, rels: list[str]) -> str:
    git(vault, "add", "--", *rels)
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", message, "--", *rels)
    return git(vault, "rev-parse", "HEAD").strip()


def build_vault(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The fixture's vault (a temp HOME: the signing key goes there, not the real one), with fixed git dates."""
    vault = root / "Scout"
    home = root / "home"
    vault.mkdir()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    monkeypatch.delenv("SCOUT_READER", raising=False)
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(name, STAMP)
    monkeypatch.setattr(da, "_default_commit", _commit)
    (vault / "scout-config.yaml").write_text(CONFIG, encoding="utf-8")
    git(vault, "init", "-q", "-b", "main")
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "config")
    state = di.InboxState(
        inboxes={
            D: di.InboxLink(
                id=D,
                remote="https://github.com/example-user/grok-inbox.git",
                linked_at="2026-11-10T09:00:00Z",
                bound_to="github:1:2",
                last_pull="2026-11-19T11:45:00Z",
            )
        }
    )
    folder = vault.joinpath(*di.INBOX_DIR, D)
    folder.mkdir(parents=True)
    for ulid, kind, body in PROPOSALS:
        if ulid == OBSERVATION:
            body = {**body, "text": body["text"].replace("payment", LOOK_ALIKE)}
        draft = dp.Proposal(id=ulid, delegate=D, made_at="2026-11-19T11:00:00Z", kind=kind, body=body)
        proposal = dp.parse(draft.path, draft.to_bytes(), D)
        data = proposal.to_bytes()
        state.taken.setdefault(D, {})[ulid] = {"mac": di.proposal_mac(D, ulid, data), "at": "2026-11-19T11:45:00Z"}
        (folder / f"{ulid}.json").write_bytes(data)
    state.applied[D] = {
        COMMENT: {"op": "add-comment", "tag": "AB12", "date": DATE, "outcome": "held", "at": "2026-11-19T11:46:00Z"},
        LIMITED: {"op": "mark-done", "tag": "CD34", "date": DATE, "outcome": "limited", "at": "2026-11-19T11:46:00Z"},
    }
    di.save_state(vault, state)
    return vault


def _ok(obj: Any) -> dict[str, Any]:
    return {"ok": True, **obj.to_json()}


# ----- the vault for reviewing in batches ---------------------------------------------------------------

DAILY = """# Action items

- [ ] [#AB12] Send the draft
- [ ] [#EF56] Book the room
"""
PARTS = "---\ntitle: Parts\nvisibility: normal\n---\n\nThe part ships in March.\nPriya owns it.\n"
TOPICS = "knowledge-base/topics"


def _obs(text: str, **more: str) -> tuple[str, dict[str, Any]]:
    return "observation", {"text": text, **more}


def _task(op: str, tag: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return "action_item_op", {"op": op, "tag": tag, "date": DATE, "args": args}


def _edit(note: str, old: str, new: str) -> tuple[str, dict[str, Any]]:
    return "note_edit", {"path": f"{TOPICS}/{note}.md", "edits": [{"old": old, "new": new}], "reason": "The new date"}


# In the order they were made. The first four can be accepted together; each of the rest shows one hold, one
# state of a note edit, or a document.
BULK: dict[str, tuple[str, str, dict[str, Any]]] = {
    name: (_ulid(60 - n, f"0000000000000B{dp._CROCKFORD[n // 32]}{dp._CROCKFORD[n % 32]}"), kind, body)
    for n, (name, (kind, body)) in enumerate(
        {
            "fact": _obs("The office moves in March.\nThe lease ends in April.", about="Office"),
            "other": _obs("Alex runs the Thursday meeting."),
            "comment": _task("add-comment", "AB12", {"comment": "Is this done?"}),
            "op": _task("set-estimate", "EF56", {"minutes": 30}),
            "look_alikes": _obs(f"The {LOOK_ALIKE} is due."),
            "escaped": _obs("The next\u00a0payment is due."),
            "long": _obs("A long report. " * 140),
            "secret_like": _obs("The test key is sk-example-only-not-a-key-0."),
            "claim_marks": _obs("Priya owns the parts [verified].", source="https://example.com/parts"),
            "angle_bracket": _task("add-comment", "AB12", {"comment": "Fewer than 3 is < 3."}),
            "duplicate": _obs("The draft went out."),
            "duplicate_again": _obs("the draft  went out."),
            "clean": _edit("parts", "ships in March", "ships in April [verified]"),
            "dirty": _edit("dirty", "ships in March", "ships in April"),
            "conflict": _edit("conflict", "ships in March", "ships in April"),
            "missing": _edit("missing", "ships in March", "ships in April"),
            "document": (
                "document",
                {
                    "document": "garden-plan",
                    "title": "Garden plan",
                    "revision": 1,
                    "text": "# Garden plan\n\n- [ ] Order the seeds\n",
                },
            ),
        }.items()
    )
}
BURST = _ulid(5, "0000000000000C00")  # duet's, the 21st it sent within an hour
WARM_UP = _ulid(4, "0000000000000C01")  # research-bot's first


def _take(vault: Path, state: di.InboxState, who: str, ulid: str, kind: str, body: dict[str, Any], at: str) -> None:
    draft = dp.Proposal(id=ulid, delegate=who, made_at="2026-11-19T11:00:00Z", kind=kind, body=body)
    data = dp.parse(draft.path, draft.to_bytes(), who).to_bytes()
    state.taken.setdefault(who, {})[ulid] = {"mac": di.proposal_mac(who, ulid, data), "at": at}
    folder = vault.joinpath(*di.INBOX_DIR, who)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{ulid}.json").write_bytes(data)


def build_bulk_vault(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root.mkdir()
    vault = build_vault(root, monkeypatch)
    monkeypatch.setattr(da, "_today", lambda _vault: DATE)
    # A preview's digest covers each copy's signature, so this vault's key is fixed (and fake).
    dm._private_dir()
    key = dm.secrets_dir() / dm.STATE_KEY
    key.write_text("00" * 32 + "\n", encoding="utf-8")
    key.chmod(0o600)
    # One agent reads the notes: an edit to a note other agents read too is refused (#739). The two others' inboxes
    # stay linked.
    config = CONFIG.partition("    duet:")[0]
    (vault / "scout-config.yaml").write_text(config, encoding="utf-8")
    files = {f"action-items/action-items-{DATE}.md": DAILY}
    entries = {}
    for line, (tag, title) in ((3, ("AB12", "Send the draft")), (4, ("EF56", "Book the room"))):
        ulid = _ulid(6000 + line, "0000000000000F00")  # known already: a new one would be random, and committed
        entries[ulid] = {"last_file": f"action-items-{DATE}.md", "last_line": line, "last_title": title,
                         "short_prefix": tag, "ulid": ulid}  # fmt: skip
    files[da.ID_MAP_REL] = json.dumps({"entries": entries, "schema_version": 1}, indent=2) + "\n"
    files |= {f"{TOPICS}/{n}.md": PARTS for n in ("parts", "dirty", "conflict", "missing")}
    for rel, text in files.items():
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text, encoding="utf-8")
    seen = _commit(vault, "notes", ["scout-config.yaml", *files])
    dm.save_links(
        vault,
        {
            D: dm.DelegateLink(
                id=D, remote="https://github.com/example-user/grok-mirror.git", linked_at="2026-11-10T09:00:00Z",
                account_unshared=True, last_mirror=seen, last_vault=seen,
            )
        },
    )  # fmt: skip
    # What changed since the agent read them.
    (vault / TOPICS / "conflict.md").write_text(PARTS.replace("March", "May"), encoding="utf-8")
    (vault / TOPICS / "missing.md").unlink()
    _commit(vault, "changed", [f"{TOPICS}/conflict.md", f"{TOPICS}/missing.md"])
    (vault / TOPICS / "dirty.md").write_text(PARTS + "Not saved yet.\n", encoding="utf-8")

    state = di.InboxState(
        inboxes={
            who: di.InboxLink(id=who, remote="x", linked_at="2026-11-10T09:00:00Z", bound_to="x")
            for who in (D, "duet", "research-bot")
        }
    )
    shutil.rmtree(vault.joinpath(*di.INBOX_DIR))
    for ulid, kind, body in BULK.values():
        _take(vault, state, D, ulid, kind, body, "2026-11-19T11:45:00Z")
    for name in ("comment", "op", "angle_bracket"):
        ulid, _, body = BULK[name]
        outcome = "limited" if name == "op" else "held"
        state.applied.setdefault(D, {})[ulid] = {
            "op": body["op"], "tag": body["tag"], "date": DATE, "outcome": outcome, "at": "2026-11-19T11:46:00Z",
        }  # fmt: skip
    _take(vault, state, "duet", BURST, *_obs("The room is booked."), "2026-11-19T11:45:00Z")
    _take(vault, state, "research-bot", WARM_UP, *_obs("The report is ready."), "2026-11-19T11:45:00Z")
    for who, count in ((D, dh.WARM_UP), ("duet", 20)):  # decided one at a time before: past the warm-up
        for n in range(count):
            ulid = _ulid(3000 + n, "0000000000000D00")
            at = "2026-11-19T11:30:00Z" if who == "duet" else "2026-11-17T09:00:00Z"
            state.taken[who][ulid] = {"mac": "0" * 64, "at": at}
            state.applied.setdefault(who, {})[ulid] = {"kind": "observation", "outcome": "rejected", "at": at}
    di.save_state(vault, state)
    ids = (_ulid(-n, f"0000000000000E0{n}") for n in range(1, 9))
    monkeypatch.setattr(db, "new_ulid", lambda: next(ids))
    return vault


def bulk_document(root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    vault = build_bulk_vault(root, monkeypatch)
    doc: dict[str, Any] = {"digest": _ok(db.digest(vault, now=NOW))}
    for key, name in (("show", "clean"), ("show_dirty", "dirty"), ("show_conflict", "conflict"),
                      ("show_missing", "missing"), ("show_document", "document")):  # fmt: skip
        doc[key] = _ok(db.show(vault, BULK[name][0], now=NOW))

    plan = db.preview(vault, "accept", db.Filter(), now=NOW)
    doc["batch_preview"] = _ok(plan)
    done = db.run(vault, "accept", db.Filter(), previewed=plan.digest, code=plan.code, now=NOW)
    doc["batch_accept"] = _ok(done)
    twice = db.Filter(ulids=(BULK["duplicate"][0], BULK["duplicate_again"][0]))
    plan = db.preview(vault, "reject", twice, now=NOW)
    doc["batch_reject"] = _ok(db.run(vault, "reject", twice, previewed=plan.digest, code=plan.code, by="app", now=NOW))
    records = rec.load(vault)
    records.batches[db.new_ulid()] = {
        "at": STAMP, "by": "app", "action": "accept", "filter": {"landing": "comment"}, "digest": "0" * 64,
        "items": [BULK["angle_bracket"][0]], "status": "started", "outcomes": {},
    }  # fmt: skip
    rec.save(vault, records)

    changed = dr.note_rel(D, BULK["other"][0])
    (vault / changed).write_text((vault / changed).read_text(encoding="utf-8") + "\nMine.\n", encoding="utf-8")
    _commit(vault, "edited by hand", [changed])
    back = db.preview_undo(vault, batch=done.batch)
    doc["undo_preview"] = _ok(back)
    doc["undo"] = _ok(db.undo(vault, batch=done.batch, previewed=back.digest, code=db.code_of(back.digest), now=NOW))
    dr.accept(vault, BULK["escaped"][0], confirm=BULK["escaped"][0], now=NOW)
    doc["batches"] = {"ok": True, **db.recent(vault)}
    return doc


def document(root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    vault = build_vault(root, monkeypatch)
    doc: dict[str, Any] = {"accept": _ok(dr.accept(vault, KEPT, confirm=KEPT, now=NOW))}
    dr.accept(vault, PROMOTED, confirm=PROMOTED, now=NOW)
    doc["review"] = [i.to_json() for i in dr.review(vault, now=NOW)]  # what still waits
    preview = dr.preview_promote(vault, PROMOTED, now=NOW)
    doc["promote_preview"] = _ok(preview)
    doc["promote"] = _ok(
        dr.promote(vault, PROMOTED, confirm=PROMOTED, previewed=preview.sha256, to=preview.audience, now=NOW)
    )
    doc["accepted"] = [a.to_json() for a in dr.accepted(vault)]
    doc["unpromote_preview"] = _ok(dr.preview_unpromote(vault, PROMOTED))
    with pytest.raises(RepoSyncError) as e:
        dr.preview_promote(vault, PROMOTED, now=NOW)
    doc["refusal"] = {"ok": False, "code": e.value.code, "message": e.value.message}
    return doc | bulk_document(root / "bulk", monkeypatch)


def render(root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    return json.dumps(document(root, monkeypatch), indent=2, sort_keys=True) + "\n"


def test_inbox_review_matches_the_shared_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = render(tmp_path, monkeypatch)
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, "regenerate it with SCOUT_REGEN_CONTRACT=1 (never by hand)"


@pytest.fixture
def doc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    return json.loads(render(tmp_path, monkeypatch))


def test_the_fixture_exercises_every_shape(doc: dict[str, Any]) -> None:
    review = {i["ulid"]: i for i in doc["review"]}
    assert list(review) == [OBSERVATION, COMMENT, LIMITED]
    obs, comment, limited = review[OBSERVATION], review[COMMENT], review[LIMITED]
    assert obs["kind"] == "observation" and obs["status"] == "waiting" and obs["delegate"] == D
    assert "next\\u{00A0}" in obs["text"] and obs["look_alikes"] == [LOOK_ALIKE]
    assert obs["about"] == "Parts: supplier" and obs["source"] == "https://example.com/supplier-update"
    assert comment["kind"] == "comment" and comment["status"] == "held" and comment["tag"] == "AB12"
    assert limited["kind"] == "op" and limited["status"] == "limited" and limited["op"] == "mark-done"
    assert doc["accept"]["outcome"] == "accepted" and doc["accept"]["note"] == dr.note_rel(D, KEPT)
    assert dr.EDITED in doc["accept"]["notes"]
    assert doc["promote_preview"]["audience"] == ["grok-personal", "duet", "research-bot"]
    assert doc["promote_preview"]["sha256"] and doc["promote_preview"]["status"] == "accepted"
    assert doc["promote"]["outcome"] == "promoted"
    kept, promoted = doc["accepted"]
    assert kept["ulid"] == KEPT and not kept["promoted"] and kept["promoted_to"] is None
    assert promoted["promoted"] and promoted["promoted_to"] == doc["promote_preview"]["audience"]
    assert doc["unpromote_preview"]["audience"] == doc["promote_preview"]["audience"]
    assert doc["unpromote_preview"]["status"] == "promoted"
    assert doc["refusal"] == {"ok": False, "code": "already_promoted", "message": doc["refusal"]["message"]}


def test_the_fixture_exercises_every_batch_shape(doc: dict[str, Any]) -> None:
    items = {i["ulid"]: i for i in doc["digest"]["items"]}
    of = {name: items[ulid] for name, (ulid, _, _) in BULK.items()}
    ready = {BULK[n][0] for n in ("fact", "other", "comment", "op")}
    assert {u for u, i in items.items() if i["bulk"] and not i["holds"]} == ready
    assert {of[n]["landing"] for n in ("fact", "comment", "op", "clean", "document")} == set(dh.LANDINGS)
    assert {h for i in items.values() for h in i["holds"]} == set(dh.HOLDS)
    for hold in set(dh.HOLDS) & set(BULK):
        assert of[hold]["holds"] == [hold]
    assert items[BURST]["holds"] == ["burst"] and items[WARM_UP]["holds"] == ["warm_up"]
    assert doc["digest"]["counts"]["bulk_ready"] == 4 and of["op"]["args"] == {"minutes": 30}
    assert [doc[k]["state"] for k in ("show", "show_dirty", "show_conflict", "show_missing")] == [
        "clean", "dirty", "conflict", "missing"]  # fmt: skip
    assert doc["show"]["result_sha256"] and doc["show"]["warnings"] == ["[verified]"]
    assert not of["document"]["bulk"] and of["document"]["holds"] == [] and doc["show_document"]["state"] is None
    assert "+> - [ ] Order the seeds" in doc["show_document"]["diff"]
    assert {i["ulid"] for i in doc["batch_preview"]["included"]} == ready
    assert doc["batch_accept"]["counts"] == {"accepted": 3, "applied": 1}
    assert doc["batch_reject"]["counts"] == {"rejected": 2}
    assert doc["undo_preview"]["counts"] == {"undo": 3, "skip": 1}
    assert doc["undo"]["counts"] == {"revert_conflict": 1, "reverted": 3}
    assert [(b["action"], b["status"], b["by"]) for b in doc["batches"]["batches"]] == [
        ("accept", "interrupted", "app"), ("reject", "done", "app"), ("accept", "done", "terminal")]  # fmt: skip
    assert [i["ulid"] for i in doc["batches"]["single"]] == [BULK["escaped"][0]]


def test_no_secret_or_path_reaches_the_fixture(doc: dict[str, Any], tmp_path: Path) -> None:
    text = json.dumps(doc)
    for leaked in (str(tmp_path), "scout-secrets", '"mac"', "bound_to", "grok-inbox"):
        assert leaked not in text


def test_the_cli_prints_the_same_shapes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixture comes from the library; the CLI the app runs prints the same keys around it."""
    build_vault(tmp_path, monkeypatch)
    # The CLI reads the real clock, and the vault's op over the limit is listed for a week after its fixed
    # time, so these calls run at NOW like the fixture's.
    for name in ("review", "accept", "preview_promote", "promote", "unpromote"):
        monkeypatch.setattr(dr, name, functools.partial(getattr(dr, name), now=NOW))
    expected = json.loads(CANONICAL.read_text(encoding="utf-8"))
    runner = CliRunner()

    def run(*args: str) -> Any:
        result = runner.invoke(app, ["inbox", "review", *args, "--json"])
        assert result.exit_code in (0, 2), result.output
        return json.loads(result.output)

    assert set(run("accept", KEPT, "--confirm", KEPT)) == set(expected["accept"])
    run("accept", PROMOTED, "--confirm", PROMOTED)
    assert [set(i) for i in run()] == [set(i) for i in expected["review"]]
    preview = run("promote", PROMOTED, "--preview")
    assert set(preview) == set(expected["promote_preview"]) and preview["audience"] == ["grok-personal", "duet",
                                                                                       "research-bot"]  # fmt: skip
    to = ",".join(preview["audience"])
    stale = run("promote", PROMOTED, "--to", to, "--previewed", "0" * 64, "--confirm", PROMOTED)
    assert stale["ok"] is False and stale["code"] == "note_changed"  # the app's hash is what binds it
    done = run("promote", PROMOTED, "--to", to, "--previewed", preview["sha256"], "--confirm", PROMOTED)
    assert set(done) == set(expected["promote"])
    assert [set(a) for a in run("--accepted")] == [set(a) for a in expected["accepted"]]
    back = run("unpromote", PROMOTED, "--preview")
    assert set(back) == set(expected["unpromote_preview"])
    assert set(run("promote", PROMOTED, "--preview")) == set(expected["refusal"])
    stale = run("unpromote", PROMOTED, "--previewed", "0" * 64)
    assert stale["code"] == "note_changed"
    assert run("unpromote", PROMOTED, "--previewed", back["sha256"])["outcome"] == "unpromoted"


def test_the_cli_prints_the_same_batch_shapes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    build_bulk_vault(tmp_path / "bulk", monkeypatch)
    for name in ("digest", "show", "preview", "run", "undo"):
        monkeypatch.setattr(db, name, functools.partial(getattr(db, name), now=NOW))
    expected = json.loads(CANONICAL.read_text(encoding="utf-8"))
    runner = CliRunner()

    def same(key: str, *args: str) -> Any:
        result = runner.invoke(app, ["inbox", "review", *args, "--json"])
        assert result.exit_code == 0, result.output
        got = json.loads(result.output)
        assert set(got) == set(expected[key])
        return got

    assert same("digest", "--digest") == expected["digest"]
    assert same("show", "show", BULK["clean"][0]) == expected["show"]
    plan = same("batch_preview", "accept", "--all", "--preview")
    assert plan == expected["batch_preview"]
    ok = ("--previewed", plan["digest"], "--confirm-batch", plan["code"])
    done = same("batch_accept", "accept", "--all", *ok)
    ulids = ("--ulids", ",".join(BULK[n][0] for n in ("duplicate", "duplicate_again")))
    plan = same("batch_preview", "reject", "--all", *ulids, "--preview")
    same("batch_reject", "reject", "--all", *ulids, "--previewed", plan["digest"], "--confirm-batch", plan["code"])
    same("batches", "batches")
    back = same("undo_preview", "undo", "--batch", done["batch"], "--preview")
    same("undo", "undo", "--batch", done["batch"], "--previewed", back["digest"], "--confirm-batch", back["code"])
