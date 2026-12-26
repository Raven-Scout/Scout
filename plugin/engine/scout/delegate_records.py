"""What the owner's review of agents' proposals records besides the decisions themselves (bulk review, P1):
``.scout-state/delegate-inbox/batches.json``.

The signed inbox state (:mod:`scout.delegate_inbox`) stays the authority for what was decided: each decision's
entry carries its ``batch``. This file is the index beside it, and holds what an older engine must not drop
(``save_state`` writes back only the fields it knows, so a new top-level key there would be lost):

- ``batches``: each bulk step, with its filter, its digest, its items and what came of each;
- ``intents``: an accept that is about to commit (:func:`open_intent`), so a crash between the commit and the state
  save is noticed and put right (:func:`reconcile`) by the next review or inbox sync;
- ``strays``: commits that said they accepted a proposal and failed that check, for health;
- ``warm``: when each delegate's items were first past the warm-up (:mod:`scout.delegate_holds`).

It is signed with the state key under its own kind, so neither file's signature passes for the other's, and it is
in the inbox's own 0700 folder, which no run can write. It holds ids, paths, hashes and, in an intent, the task lines
an undo needs; never a proposal's text.

**Reconciling.** A trailer proves nothing about who made a commit. So a leftover intent is settled as accepted only
when exactly one recent commit is newer than it, was not made by a run (the run-commit ledger), carries
``Scout-Proposal: <ULID>`` and holds, at the intent's path, the very bytes the owner was accepting. A run can't
write the intent, can't keep its commit out of the ledger, and could only match by writing what the owner accepted.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import stat
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout import delegate_apply as da
from scout import delegate_inbox as di
from scout import delegate_mirror as dm
from scout import delegate_proposals as dp
from scout.action_items.edit_lock import edit_lock
from scout.errors import ActionItemsBusy
from scout.repo_sync import RepoSyncError, git

SCHEMA_VERSION = 1
NAME = "batches.json"
REL = "/".join((*di.STATE_DIR, NAME))
SIGN_KIND = "inbox-batches"  # not the state's: a state.json signature can't be replayed here
KEPT = dt.timedelta(days=90)  # as long as the state keeps a decision (delegate_apply.APPLIED_KEPT)
STRAYS_KEPT = dt.timedelta(days=30)
MAX_STRAYS = 20
SEARCHED = 200  # commits looked at for a leftover intent's commit
TRAILER = "Scout-Proposal"
# What the owner (or a limit they set) decided, or apply wrote. Any other outcome is apply's note on an item it
# couldn't apply, such as ``stale``: it says nothing about an accept that had committed already.
DECIDED = frozenset({"accepted", "applied", "rejected", "reverted", "expired"})


@dataclass
class Records:
    batches: dict[str, dict[str, Any]] = field(default_factory=dict)
    intents: dict[str, dict[str, Any]] = field(default_factory=dict)
    strays: list[dict[str, str]] = field(default_factory=list)
    warm: dict[str, str] = field(default_factory=dict)


def load(vault: Path) -> Records:
    """The signed records; empty when there are none. One Scout didn't sign on this computer is refused."""
    dir_fd = di._state_dir(vault, create=False)
    if dir_fd is None:
        return Records()
    try:
        try:
            fd = os.open(NAME, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
        except FileNotFoundError:
            return Records()
        except OSError as e:
            raise RepoSyncError("inbox_batches_unreadable", f"refused: {REL} can't be read ({e.strerror})") from e
        if not stat.S_ISREG(os.fstat(fd).st_mode):  # before fdopen, which raises IsADirectoryError on a folder
            os.close(fd)
            raise RepoSyncError("inbox_batches_unreadable", f"refused: {REL} isn't a plain file")
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read()
    finally:
        os.close(dir_fd)
    try:
        body = dm._verified(SIGN_KIND, json.loads(raw.decode("utf-8")))
        if body is None:
            raise RepoSyncError(
                "inbox_batches_unverified",
                f"refused: {REL} wasn't written by Scout on this computer (its signature doesn't match). Move it aside "
                "and try again: what each batch did is in the signed inbox state too, so batches can still be undone",
            )
        return Records(
            batches={str(k): dict(v) for k, v in body.get("batches", {}).items()},
            intents={str(k): dict(v) for k, v in body.get("intents", {}).items()},
            strays=[dict(s) for s in body.get("strays", [])],
            warm={str(k): str(v) for k, v in body.get("warm", {}).items()},
        )
    except (ValueError, TypeError, AttributeError, RecursionError) as e:
        raise RepoSyncError("inbox_batches_unreadable", f"refused: {REL} can't be read ({type(e).__name__})") from e


def save(vault: Path, records: Records) -> None:
    """Sign and write the records, as :func:`scout.delegate_inbox.save_state` writes the state."""
    key = dm._state_key(create=True)
    assert key is not None
    doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "batches": records.batches,
        "intents": records.intents,
        "strays": records.strays[-MAX_STRAYS:],
        "warm": records.warm,
    }
    doc["mac"] = dm._sign(key, SIGN_KIND, doc)
    dir_fd = di._state_dir(vault, create=True)
    assert dir_fd is not None
    try:
        data = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
        di._write_new(dir_fd, NAME, data, mode=0o600)
    finally:
        os.close(dir_fd)


def recent_strays(records: Records, when: dt.datetime) -> list[dict[str, str]]:
    """The strays health still shows. Read this way because nothing may rewrite the file for months."""
    old = di._stamp(when - STRAYS_KEPT)
    return [s for s in records.strays if s.get("at", "") >= old]


def prune(records: Records, when: dt.datetime) -> None:
    """Forget batches and strays past their time (in memory; the caller saves)."""
    older = di._stamp(when - KEPT)
    records.batches = {k: b for k, b in records.batches.items() if str(b.get("at", "")) >= older}
    records.strays = recent_strays(records, when)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ----- an accept in flight ------------------------------------------------------------------------


def open_intent(
    vault: Path,
    records: Records,
    ulid: str,
    *,
    rel: str,
    before: bytes | None,
    after: bytes,
    entry: Mapping[str, Any],
    when: dt.datetime,
) -> None:
    """Record, before the commit, that ``ulid``'s accept is about to commit ``after`` at ``rel``. ``entry`` is what
    the state will hold once it has, all but the commit."""
    records.intents[ulid] = {
        "at": di._stamp(dt.datetime.now(dt.UTC)),
        "decided_at": di._stamp(when),
        "path": rel,
        "before_sha256": None if before is None else sha256(before),
        "result_sha256": sha256(after),
        "entry": dict(entry),
    }
    save(vault, records)


def close_intent(vault: Path, records: Records, ulid: str) -> None:
    if records.intents.pop(ulid, None) is not None:
        save(vault, records)


def _blob(vault: Path, spec: str) -> bytes | None:
    """``<commit>:<path>``'s exact bytes, or None."""
    from scout.repo_sync import _git_env

    proc = subprocess.run(["git", "cat-file", "blob", spec], cwd=vault, env=_git_env(None), capture_output=True,
                          check=False)  # fmt: skip
    return proc.stdout if proc.returncode == 0 else None


def _claims(vault: Path) -> dict[str, list[tuple[str, int]]]:
    """``{ULID: [(commit, committer time), …]}`` for the recent commits whose trailer block names a proposal."""
    out: dict[str, list[tuple[str, int]]] = {}
    log = git(vault, "log", "-z", f"-{SEARCHED}", "--format=%H%n%ct%n%B", check=False)
    for block in log.stdout.split("\0") if log.returncode == 0 else []:
        sha, _, rest = block.partition("\n")
        stamp, _, body = rest.partition("\n")
        last = re.split(r"\n[ \t]*\n", body.strip())[-1]
        for line in last.splitlines():
            m = re.fullmatch(rf"{TRAILER}: ([0-9A-Z]{{26}})", line.strip())
            if m and stamp.isdigit():
                out.setdefault(m.group(1), []).append((sha, int(stamp)))
    return out


def _put_back(vault: Path, intent: Mapping[str, Any]) -> bool:
    """Undo an accept that wrote its file but never committed: only while the file holds exactly the bytes it wrote
    and HEAD still holds what it wrote them over. Else a run's next commit could take the text as its own."""
    rel = str(intent["path"])
    try:
        with edit_lock((vault / rel).parent):  # a daily file may be being edited: never write over that
            return _put_back_held(vault, rel, intent)
    except ActionItemsBusy as e:  # the intent stays, for the next try
        raise RepoSyncError("busy", f"refused: {e}") from e


def _put_back_held(vault: Path, rel: str, intent: Mapping[str, Any]) -> bool:
    here = da._read_plain(vault, rel)
    head = _blob(vault, f"HEAD:{rel}")
    before = None if head is None else sha256(head)
    if here is None or sha256(here) != intent["result_sha256"] or before != intent["before_sha256"]:
        return False
    git(vault, "reset", "-q", "--", rel, check=False)  # it may have been staged
    if head is None:
        (vault / rel).unlink()
    else:
        da._write_bytes(vault / rel, head)
    return True


def reconcile(vault: Path, state: di.InboxState, records: Records, when: dt.datetime) -> list[str]:
    """Settle what a crash left: each leftover intent, then each batch still marked ``started``. The caller holds the
    session and inbox locks. Returns the ULIDs found accepted after all."""
    found: list[str] = []
    if records.intents:
        from scout.changes.scan import _Runs

        claims, runs = _claims(vault), _Runs(vault)
        for ulid, intent in sorted(records.intents.items()):
            owners = [d for d, t in state.taken.items() if ulid in t]
            applied = state.applied.setdefault(owners[0], {}) if len(owners) == 1 else {}
            if len(owners) != 1 or (applied.get(ulid) or {}).get("outcome") in DECIDED:
                del records.intents[ulid]  # decided: only the intent's own removal was lost
                save(vault, records)
                continue
            since = int(dt.datetime.fromisoformat(intent["at"]).timestamp())
            good = []
            for sha, at in claims.get(ulid, []):
                run = runs.get(sha)
                data = _blob(vault, f"{sha}:{intent['path']}")
                if (
                    at >= since
                    and (run is None or run.by not in ("broker", "run"))
                    and data is not None
                    and hmac.compare_digest(sha256(data), str(intent["result_sha256"]))
                ):
                    good.append(sha)
            if len(good) == 1:
                applied[ulid] = {**intent["entry"], "commit": good[0], "at": intent["decided_at"]}
                di.save_state(vault, state)
                from scout.delegate_review import _copies, _remove_copy

                with contextlib.suppress(RepoSyncError), _copies(vault, owners[0]) as dir_fd:
                    if dir_fd is not None:
                        _remove_copy(dir_fd, ulid)
                found.append(ulid)
            else:
                _put_back(vault, intent)
            strays = [sha for sha, _at in claims.get(ulid, []) if sha not in good or len(good) > 1]
            records.strays += [{"ulid": ulid, "commit": sha, "at": di._stamp(when)} for sha in strays]
            del records.intents[ulid]
            save(vault, records)
    started = [(i, b) for i, b in records.batches.items() if b.get("status") == "started"]
    for batch_id, batch in started:
        outcomes = dict(batch.get("outcomes") or {})
        for ulid in batch.get("items", []):
            entry: Mapping[str, Any] = next((a[ulid] for a in state.applied.values() if ulid in a), {})
            if entry.get("batch") == batch_id:
                outcomes[ulid] = str(entry.get("outcome"))
            else:
                outcomes.setdefault(ulid, "not_started")
        batch.update(status="interrupted", outcomes=outcomes)
    if started or records.strays:
        prune(records, when)
        save(vault, records)
    return found


# ----- the commit ---------------------------------------------------------------------------------


def message(subject: str, proposal: dp.Proposal, landing: str, batch: str | None) -> str:
    """An accept commit's message: its subject, then the trailers, all from Scout's own record. They help a reader
    find the commit; nothing takes one as proof of who made it."""
    lines = [
        f"{TRAILER}: {proposal.id}",
        f"Scout-Delegate: delegate-{proposal.delegate}",
        f"Scout-Landing: {landing}",
    ]
    if batch is not None:
        lines.append(f"Scout-Batch: {batch}")
    return f"{subject}\n\n" + "\n".join(lines)
