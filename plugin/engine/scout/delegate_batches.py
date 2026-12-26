"""Accepting, rejecting and undoing agents' proposals in batches, for the owner (bulk review, P1).

Design: ``docs/superpowers/specs/2026-12-12-delegate-inbox-bulk-review-and-wider-edits-design.md`` §7.

- **Preview** (:func:`preview`) says what a batch would take and what it leaves, and names the set by a digest.
- **Run** (:func:`run`) works that set out again under the locks and refuses (``batch_changed``) when it isn't the
  one previewed. Then it goes one item at a time through the same function a single accept uses, with every check,
  one commit each. An item that fails stays waiting; only something wrong with the vault itself (HEAD moved by
  someone else, a commit that can't be accounted for) stops the batch. No new item starts after
  :data:`BUDGET_S`, so a run that waits for the session lock is never kept long.
- **Undo** (:func:`preview_undo`, :func:`undo`) puts back what review accepted, newest first, one commit each, and
  skips whatever changed since. What a batch did is read from the signed state's entries, so it works even when
  ``batches.json`` is lost.
- **Show** (:func:`show`) is one item's exact change; ``result_sha256`` pins a note edit's accept to it.
- **Expiry** (:func:`expire`) rejects what waited past the owner's own limit (:mod:`scout.kb.delegate_expiry`).
  Nothing here accepts on its own.

Everything is the owner's, between runs (``headless_gate``), like the rest of ``inbox review``.
"""

from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import hmac
import json
import os
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from scout import delegate_apply as da
from scout import delegate_holds as dh
from scout import delegate_inbox as di
from scout import delegate_proposals as dp
from scout import delegate_records as records_mod
from scout import delegate_review as dr
from scout.ids import new_ulid
from scout.repo_sync import RepoSyncError, headless_gate

MAX_ITEMS = 50  # items one batch takes; the rest wait for the next
MAX_COMMENTS = 10  # comments one bulk accept takes: sending runs read them
MAX_ONE_OP = da.BURST  # of one op in one bulk accept
BUDGET_S = 90.0  # no new item starts after this
RECENT = 50  # single decisions listed beside the batches
STOPS = frozenset({"commit_unclear", "head_moved"})
KINDS = ("observation", "comment", "op", "note_edit", "document")


@dataclass(frozen=True)
class Filter:
    delegate: str | None = None
    kind: str | None = None
    landing: str | None = None
    older_than_days: int | None = None
    ulids: tuple[str, ...] | None = None

    def checked(self) -> Filter:
        if self.kind is not None and self.kind not in KINDS:
            raise RepoSyncError("bad_arguments", f"refused: --kind is one of {', '.join(KINDS)}")
        if self.landing is not None and self.landing not in dh.LANDINGS:
            raise RepoSyncError("bad_arguments", f"refused: --landing is one of {', '.join(dh.LANDINGS)}")
        if self.older_than_days is not None and self.older_than_days < 0:
            raise RepoSyncError("bad_arguments", "refused: --older-than takes a number of days, such as 7d")
        if self.ulids is not None:
            if not self.ulids or not all(dp.ULID_RE.match(u) for u in self.ulids):
                raise RepoSyncError("bad_arguments", "refused: --ulids takes proposals' ULIDs, comma-separated")
            return Filter(self.delegate, self.kind, self.landing, self.older_than_days, tuple(sorted(set(self.ulids))))
        return self

    def takes(self, c: dh.Classed, when: dt.datetime) -> bool:
        return (
            (self.delegate is None or c.item.delegate == self.delegate)
            and (self.kind is None or c.item.kind == self.kind)
            and (self.landing is None or c.landing == self.landing)
            and (self.ulids is None or c.item.ulid in self.ulids)
            and (
                self.older_than_days is None
                or when - dp.ulid_time(c.item.ulid) >= dt.timedelta(days=self.older_than_days)
            )
        )

    def to_json(self) -> dict[str, Any]:
        out = {k: v for k, v in asdict(self).items() if v is not None}
        if self.ulids is not None:
            out["ulids"] = list(self.ulids)
        return out


@dataclass
class Preview:
    """What a bulk accept or reject would act on."""

    action: str  # accept | reject
    filter: dict[str, Any]
    included: list[dh.Classed]
    excluded: list[dh.Classed]  # matched the filter, but this batch can't take it: held, or never in bulk
    more: int  # matched and could be taken, but over what one batch takes: for the next one
    digest: str

    @property
    def code(self) -> str:
        return code_of(self.digest)

    def to_json(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "filter": self.filter,
            "included": [_row(c) for c in self.included],
            "excluded": [{**_row(c), "holds": c.holds, "bulk": c.bulk} for c in self.excluded],
            "counts": {
                "landing": dict(sorted(Counter(c.landing for c in self.included).items())),
                "delegate": dict(sorted(Counter(c.item.delegate for c in self.included).items())),
                "subject": dict(sorted(Counter(c.subject for c in self.included if c.subject).items())),
            },
            "more": self.more,
            "digest": self.digest,
            "code": self.code,
        }


def _row(c: dh.Classed) -> dict[str, Any]:
    return {
        "ulid": c.item.ulid,
        "delegate": c.item.delegate,
        "kind": c.item.kind,
        "op": c.item.op,
        "tag": c.item.tag,
        "args": c.args,
        "task": c.task,
        "landing": c.landing,
        "subject": c.subject,
        "about": c.item.about,
        "first_line": c.first_line,
        "more_text": c.more_text,
    }


def _digest(doc: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def code_of(digest: str) -> str:
    """What the owner types to confirm a batch: the digest's first 8 characters, upper-case."""
    return digest[:8].upper()


def _confirmed(digest: str, previewed: str | None, code: str | None, what: str) -> None:
    """The step is the one previewed, and the owner typed its code. The digest is checked first: a set that changed
    is told apart from a wrong code."""
    if previewed is None or code is None:
        raise RepoSyncError(
            "not_confirmed",
            f"refused: preview the {what} first (--preview), then pass --previewed <digest> --confirm-batch <code>; "
            "nothing was changed",
        )
    if not hmac.compare_digest(previewed.strip().encode(), digest.encode()):
        raise RepoSyncError(
            "batch_changed", f"refused: this {what} isn't what the preview showed any more; look at it again. Nothing "
            "was changed"
        )  # fmt: skip
    if not hmac.compare_digest(code.strip().upper().encode(), code_of(digest).encode()):
        raise RepoSyncError("not_confirmed", f"refused: that isn't the {what}'s code; nothing was changed")


# ----- the digest: everything that waits ------------------------------------------------------------


@dataclass
class Digest:
    """Everything that waits, with what accepting each would do."""

    items: list[dh.Classed]
    research: int  # research notes that wait in their own list (inbox review research)

    def to_json(self) -> dict[str, Any]:
        return {
            "items": [c.to_json() for c in self.items],
            "counts": {
                "waiting": len(self.items),
                "bulk_ready": sum(c.ready for c in self.items),
                "landing": dict(sorted(Counter(c.landing for c in self.items).items())),
            },
            "oldest": min((c.item.proposed for c in self.items), default=None),
            "research": self.research,
        }


def _classified(vault: Path, state: di.InboxState, records: records_mod.Records, when: dt.datetime) -> list[dh.Classed]:
    return dh.classify(vault, state, records, list(dr.waiting(vault, state, when)))


def digest(
    vault: Path, *, delegate: str | None = None, now: dt.datetime | None = None, env: Mapping[str, str] | None = None
) -> Digest:
    from scout import research_review

    env = os.environ if env is None else env
    headless_gate(env, "Reviewing what agents proposed")
    vault = vault.resolve()
    with di.locked(vault):
        state = di.load_state(vault)
        items = _classified(vault, state, records_mod.load(vault), now or dt.datetime.now(dt.UTC))
    research = len(research_review.waiting(vault, env=env)) if delegate is None else 0
    return Digest([c for c in items if delegate is None or c.item.delegate == delegate], research)


# ----- accept and reject ----------------------------------------------------------------------------


def _select(items: Sequence[dh.Classed], action: str, filt: Filter, when: dt.datetime) -> Preview:
    included: list[dh.Classed] = []
    excluded: list[dh.Classed] = []
    more = 0
    ops: Counter[str] = Counter()
    for c in items:  # in ULID order: the oldest first
        if not filt.takes(c, when):
            continue
        if action == "accept" and not c.ready:
            excluded.append(c)
            continue
        kind = str(c.item.op) if c.landing in ("comment", "op") else ""
        limit = MAX_COMMENTS if c.landing == "comment" else MAX_ONE_OP
        if len(included) >= MAX_ITEMS or (action == "accept" and kind and ops[kind] >= limit):
            more += 1
            continue
        ops[kind] += 1
        included.append(c)
    doc = {
        "action": action,
        "filter": filt.to_json(),
        "items": [[c.item.ulid, c.mac, c.landing, c.subject] for c in included],
    }
    return Preview(action, filt.to_json(), included, excluded, more, _digest(doc))


def _checked_action(action: str) -> None:
    if action not in ("accept", "reject"):
        raise ValueError(action)


def preview(
    vault: Path,
    action: str,
    filt: Filter,
    *,
    now: dt.datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> Preview:
    """What ``action`` (accept or reject) over ``filt`` would act on now. Writes nothing."""
    _checked_action(action)
    headless_gate(os.environ if env is None else env, "Reviewing agents' proposals in a batch")
    vault, filt = vault.resolve(), filt.checked()
    when = now or dt.datetime.now(dt.UTC)
    with di.locked(vault):
        items = _classified(vault, di.load_state(vault), records_mod.load(vault), when)
    return _select(items, action, filt, when)


@dataclass
class BatchResult:
    batch: str
    action: str  # accept | reject | undo
    status: str  # done | stopped
    outcomes: dict[str, str] = field(default_factory=dict)  # ULID -> outcome, a refusal's code, or not_started
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "counts": dict(sorted(Counter(self.outcomes.values()).items()))}


def run(
    vault: Path,
    action: str,
    filt: Filter,
    *,
    previewed: str | None,
    code: str | None,
    by: str = "terminal",
    now: dt.datetime | None = None,
    env: Mapping[str, str] | None = None,
    commit: da.Committer | None = None,
    budget: float = BUDGET_S,
) -> BatchResult:
    """Accept or reject exactly the previewed set. ``by`` (terminal or app) is where the owner confirmed it."""
    _checked_action(action)
    headless_gate(os.environ if env is None else env, "Reviewing agents' proposals in a batch")
    vault, filt = vault.resolve(), filt.checked()
    when = now or dt.datetime.now(dt.UTC)
    if action == "reject":
        with dr.rejecting(vault, when) as ctx:
            return _run(ctx, action, filt, previewed, code, by, budget)
    with da._session(vault, "a bulk accept"), di.locked(vault):
        return _run(dr.accepting(vault, when, commit or da._default_commit), action, filt, previewed, code, by, budget)


def _run(
    ctx: dr.Accepting, action: str, filt: Filter, previewed: str | None, code: str | None, by: str, budget: float
) -> BatchResult:
    vault, records = ctx.vault, ctx.records
    plan = _select(_classified(vault, ctx.state, records, ctx.when), action, filt, ctx.when)
    _confirmed(plan.digest, previewed, code, "batch")
    if not plan.included:
        raise RepoSyncError("empty_batch", "refused: nothing in this batch to act on; nothing was changed")
    ctx.batch = new_ulid()
    ulids = [c.item.ulid for c in plan.included]
    batch: dict[str, Any] = {
        "at": di._stamp(ctx.when),
        "by": by,
        "action": action,
        "filter": plan.filter,
        "digest": plan.digest,
        "items": ulids,
        "status": "started",
        "outcomes": {},
    }
    records_mod.prune(records, ctx.when)
    records.batches[ctx.batch] = batch
    dh.note_warm(ctx.state, records, ctx.when)
    records_mod.save(vault, records)
    result = BatchResult(ctx.batch, action, "done")
    outcomes = result.outcomes
    deadline = time.monotonic() + budget
    head = da._head(vault)
    for ulid in ulids:
        if result.status == "stopped" or time.monotonic() >= deadline:
            outcomes[ulid] = "not_started"
            continue
        if action == "accept" and da._head(vault) != head:
            outcomes[ulid] = "not_started"
            result.status = "stopped"
            result.notes.append("Something else committed to the vault, so the batch stopped there.")
            continue
        try:
            decision = dr.accept_one(ctx, ulid) if action == "accept" else dr.reject_one(ctx, ulid)
        except RepoSyncError as e:
            outcomes[ulid] = e.code  # it stays waiting
            if e.code in STOPS:
                result.status = "stopped"
                result.notes.append(e.message)
        except Exception as e:  # noqa: BLE001 - whatever one item does, the rest still go
            outcomes[ulid] = "error"
            result.notes.append(f"{ulid} failed ({type(e).__name__}) and still waits.")
        else:
            outcomes[ulid] = decision.outcome
            head = da._head(vault)
    batch.update(status=result.status, outcomes=outcomes)
    records_mod.save(vault, records)
    late = sum(o == "not_started" for o in outcomes.values())
    if late and result.status == "done":
        result.notes.append(f"Out of time: {late} not started, and still waiting. Run it again for them.")
    if action == "accept" and any(o in ("accepted", "applied") for o in outcomes.values()):
        result.notes.append(f"Undo the whole batch with: scoutctl inbox review undo --batch {ctx.batch}")
    return result


# ----- undo -----------------------------------------------------------------------------------------


def _undoable(entry: Mapping[str, Any]) -> bool:
    """Whether ``entry`` is a review decision that wrote something and still stands. What apply did on its own is
    ``inbox revert``'s."""
    outcome = entry.get("outcome")
    return outcome == "accepted" or (outcome == "applied" and entry.get("by") == "owner")


@dataclass
class UndoPreview:
    batch: str | None
    items: list[dict[str, Any]]  # {ulid, delegate, landing, path, code}: code is None when it can be undone
    digest: str

    def to_json(self) -> dict[str, Any]:
        ready = sum(i["code"] is None for i in self.items)
        return {
            "batch": self.batch,
            "items": self.items,
            "counts": {"undo": ready, "skip": len(self.items) - ready},
            "digest": self.digest,
            "code": code_of(self.digest),
        }


def _landing(entry: Mapping[str, Any]) -> str:
    """An entry's landing; one an engine before P1 wrote has none, and its kind says it."""
    if entry.get("landing"):
        return str(entry["landing"])
    by_kind = {"observation": "private_note", "note_edit": "edit", "document": "document"}
    return by_kind.get(str(entry.get("kind")), "comment" if entry.get("op") in da.HELD_OPS else "op")


def _path(entry: Mapping[str, Any]) -> str | None:
    """The file an entry's change is in."""
    if entry.get("date"):
        return da._daily_rel(str(entry["date"]))
    path = entry.get("note") or entry.get("path")
    return str(path) if path else None


def _undo_plan(vault: Path, state: di.InboxState, ulid: str | None, batch: str | None) -> UndoPreview:
    if (ulid is None) == (batch is None):
        raise RepoSyncError("bad_arguments", "refused: undo takes one ULID, or --batch <id>")
    if not dp.ULID_RE.match(str(ulid or batch)):
        raise RepoSyncError("bad_arguments", "refused: undo takes a proposal's ULID or a batch's id")
    chosen = [
        (u, who, e)
        for who, applied in state.applied.items()
        for u, e in applied.items()
        if (u == ulid if batch is None else e.get("batch") == batch) and _undoable(e)
    ]
    if not chosen:
        raise RepoSyncError("nothing_to_undo", f"refused: nothing you accepted under {ulid or batch} is left to undo")
    if batch is None and len(chosen) > 1:
        raise RepoSyncError("ambiguous", f"refused: {ulid} is on record for {len(chosen)} delegates")
    items: list[dict[str, Any]] = []
    dry: dict[str, str] = {}
    for u, who, entry in sorted(chosen, key=lambda c: c[0], reverse=True):  # newest first: the way back
        code = None
        try:
            da.revert_entry(vault, state, who, u, entry, da._default_commit, dry=dry)
        except RepoSyncError as e:
            code = e.code
        items.append({"ulid": u, "delegate": who, "landing": _landing(entry), "path": _path(entry), "code": code})
    commits = {u: e.get("commit") for u, _who, e in chosen}
    doc = {"action": "undo", "batch": batch, "items": [[i["ulid"], i["code"], commits[i["ulid"]]] for i in items]}
    return UndoPreview(batch, items, _digest(doc))


def preview_undo(
    vault: Path, *, ulid: str | None = None, batch: str | None = None, env: Mapping[str, str] | None = None
) -> UndoPreview:
    """What undoing one accepted item, or a batch, would put back, and what it would skip. Writes nothing."""
    headless_gate(os.environ if env is None else env, "Undoing what you accepted")
    vault = vault.resolve()
    with di.locked(vault):
        return _undo_plan(vault, di.load_state(vault), ulid, batch)


def undo(
    vault: Path,
    *,
    ulid: str | None = None,
    batch: str | None = None,
    previewed: str | None,
    code: str | None,
    now: dt.datetime | None = None,
    env: Mapping[str, str] | None = None,
    commit: da.Committer | None = None,
    budget: float = BUDGET_S,
) -> BatchResult:
    """Put back exactly what the preview showed, newest first. What changed since is skipped, never forced."""
    headless_gate(os.environ if env is None else env, "Undoing what you accepted")
    vault = vault.resolve()
    with da._session(vault, "undoing a review"), di.locked(vault):
        ctx = dr.accepting(vault, now or dt.datetime.now(dt.UTC), commit or da._default_commit)
        plan = _undo_plan(vault, ctx.state, ulid, batch)
        _confirmed(plan.digest, previewed, code, "undo")
        result = BatchResult(str(batch or ulid), "undo", "done")
        deadline = time.monotonic() + budget
        for item in plan.items:
            u, who = item["ulid"], item["delegate"]
            if result.status == "stopped" or time.monotonic() >= deadline:
                result.outcomes[u] = "not_started"
                continue
            try:
                da.revert_entry(vault, ctx.state, who, u, ctx.state.applied[who][u], ctx.commit)
                result.outcomes[u] = "reverted"
            except RepoSyncError as e:
                result.outcomes[u] = e.code
                if e.code in STOPS:
                    result.status = "stopped"
                    result.notes.append(e.message)
            except Exception as e:  # noqa: BLE001 - whatever one item does, the rest still go
                result.outcomes[u] = "error"
                result.notes.append(f"{u} couldn't be undone ({type(e).__name__}).")
        if batch in ctx.records.batches and "reverted" in result.outcomes.values():
            ctx.records.batches[batch]["undone_at"] = di._stamp(ctx.when)
            records_mod.save(vault, ctx.records)
    kept = sum(o not in ("reverted", "not_started") for o in result.outcomes.values())
    if kept:
        result.notes.append(f"{kept} left as they are: changed since you accepted them, or promoted.")
    late = sum(o == "not_started" for o in result.outcomes.values())
    if late:
        result.notes.append(f"{late} not started; undo again for them.")
    return result


# ----- what was decided -------------------------------------------------------------------------------


def _decided_row(who: str, ulid: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "ulid": ulid,
        "delegate": who,
        "landing": _landing(entry),
        "path": _path(entry),
        "outcome": entry.get("outcome"),
        "commit": entry.get("commit"),
        "at": entry.get("at"),
        "can_undo": _undoable(entry),
    }


def recent(vault: Path, *, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """``inbox review batches``: each batch, newest first, and the latest items accepted one at a time. Ids, paths
    and times, never text. A batch only the state still knows (``batches.json`` lost) is listed from its items."""
    headless_gate(os.environ if env is None else env, "Reviewing what agents proposed")
    vault = vault.resolve()
    with di.locked(vault):
        state, records = di.load_state(vault), records_mod.load(vault)
    decided: dict[str, list[dict[str, Any]]] = {}
    single: list[dict[str, Any]] = []
    for who, applied in state.applied.items():
        for ulid, entry in applied.items():
            if entry.get("batch") is not None:
                decided.setdefault(str(entry["batch"]), []).append(_decided_row(who, ulid, entry))
            elif _undoable(entry):
                single.append(_decided_row(who, ulid, entry))
    batches = []
    for batch_id in sorted(set(records.batches) | set(decided), reverse=True):
        b, items = records.batches.get(batch_id), sorted(decided.get(batch_id, []), key=lambda i: i["ulid"])
        outcomes = (b or {}).get("outcomes") or {i["ulid"]: i["outcome"] for i in items}
        status = (b or {}).get("status", "done")
        batches.append(
            {
                "id": batch_id,
                "at": b["at"] if b else min(str(i["at"]) for i in items),
                "by": b.get("by") if b else None,
                "action": b.get("action") if b else ("reject" if items[0]["outcome"] == "rejected" else "accept"),
                "filter": b.get("filter") if b else None,
                # A batch still "started" when no one holds the lock is one a crash cut short.
                "status": "interrupted" if status == "started" else status,
                "counts": dict(sorted(Counter(map(str, outcomes.values())).items())),
                "items": items,
                "undone_at": (b or {}).get("undone_at"),
                "can_undo": any(i["can_undo"] for i in items),
            }
        )
    single.sort(key=lambda i: (str(i["at"]), i["ulid"]), reverse=True)
    return {"batches": batches, "single": single[:RECENT]}


# ----- one item's exact change ------------------------------------------------------------------------


@dataclass
class Shown:
    """One waiting item and exactly what accepting it would write."""

    classed: dh.Classed
    diff: list[str] | None = None  # the lines of a note edit, or of the note it files, each safe to print
    result_sha256: str | None = None  # a note edit's: accept --previewed must come out as exactly this
    state: str | None = None  # a note edit's: clean | dirty | conflict | missing
    refusal: dict[str, str] | None = None  # why accepting would be refused now
    warnings: list[str] = field(default_factory=list)  # Scout's own markers or citations the edit adds

    def to_json(self) -> dict[str, Any]:
        out = {k: v for k, v in asdict(self).items() if k != "classed"}
        return {**self.classed.to_json(), **out}


def _diff(before: str, after: str) -> list[str]:
    """A unified diff with 3 lines of context, without its two file headers: every line's first character is a
    space, ``-``, ``+`` or ``@``, and never the start of a line of the note."""
    lines = list(difflib.unified_diff(before.split("\n"), after.split("\n"), lineterm="", n=3))[2:]
    return [dr.shown(line) for line in lines]


def show(vault: Path, ulid: str, *, now: dt.datetime | None = None, env: Mapping[str, str] | None = None) -> Shown:
    """One waiting item's text, holds and exact change against the vault as it is now. Writes nothing."""
    headless_gate(os.environ if env is None else env, "Reviewing what agents proposed")
    if not dp.ULID_RE.match(ulid):
        raise RepoSyncError("bad_arguments", "refused: inbox review show takes a proposal's ULID")
    vault = vault.resolve()
    when = now or dt.datetime.now(dt.UTC)
    with di.locked(vault):
        state = di.load_state(vault)
        found = list(dr.waiting(vault, state, when))
        proposal = next((p for p, _ in found if p.id == ulid), None)
        if proposal is None:
            raise RepoSyncError("not_reviewable", f"refused: {ulid} doesn't wait for review")
        classed = next(c for c in dh.classify(vault, state, records_mod.load(vault), found) if c.item.ulid == ulid)
        out = Shown(classed)
        if proposal.kind == "observation":
            note = dr._note_text(proposal, di._stamp(when)).rstrip("\n")
            out.diff = [dr.shown(f"+{line}") for line in note.split("\n")]
        elif proposal.kind == "note_edit":
            _show_edit(vault, proposal, out)
        elif proposal.kind == "document":
            _show_document(vault, proposal, di._stamp(when), out)
    return out


def _show_document(vault: Path, proposal: dp.Proposal, at: str, out: Shown) -> None:
    try:
        plan = dr.plan_document(vault, proposal, at)
    except RepoSyncError as e:
        out.refusal = {"code": e.code, "message": e.message}
        return
    after = plan.after.decode("utf-8")
    if plan.before is None:
        out.diff = [dr.shown(f"+{line}") for line in after.rstrip("\n").split("\n")]
    else:
        out.diff = _diff(plan.before.decode("utf-8"), after)


def _show_edit(vault: Path, proposal: dp.Proposal, out: Shown) -> None:
    if not os.path.lexists(vault / proposal.body["path"]):
        out.state = "missing"
    try:
        plan = dr.plan_note_edit(vault, proposal, da._Seen(vault, proposal.delegate))
    except RepoSyncError as e:
        out.state = out.state or ("dirty" if e.code == "dirty" else "conflict")
        out.refusal = {"code": e.code, "message": e.message}
        return
    out.state = "clean"
    out.diff = _diff(plan.before, plan.after)
    out.result_sha256 = records_mod.sha256(plan.after.encode("utf-8"))
    added = Counter(dh.claim_marks(plan.after)) - Counter(dh.claim_marks(plan.before))
    out.warnings = [dr.shown(m) for m in sorted(added)]


# ----- expiry -----------------------------------------------------------------------------------------


def expire(vault: Path, *, now: dt.datetime | None = None) -> dict[str, int]:
    """Reject what waited past each delegate's limit, as ``expired``: nothing is written to the vault and the copy
    goes. ``{delegate: how many}``. The caller (``inbox sync``) holds the session and inbox locks.

    An item's age is how long it has waited here, from the pull that took it. A delegate with no limit, or a limit
    that can't be read, expires nothing."""
    from scout.kb import delegate_expiry

    limits = delegate_expiry.limits(vault)
    if not limits:
        return {}
    when = now or dt.datetime.now(dt.UTC)
    ctx = dr.accepting(vault, when, da._default_commit)
    out: dict[str, int] = {}
    for who, days in sorted(limits.items()):
        taken, applied = ctx.state.taken.get(who, {}), ctx.state.applied.setdefault(who, {})
        old = [
            u
            for u in dr.waiting_reviews(ctx.state, who)
            if (at := dh._stamped(taken[u].get("at"))) is not None and when - at >= dt.timedelta(days=days)
        ]
        if not old:
            continue
        with dr._copies(vault, who) as dir_fd:
            for ulid in old:
                proposal = dr._verified(dir_fd, who, ulid, taken) if dir_fd is not None else None
                known = dr.what(proposal) if proposal is not None else {}
                applied[ulid] = {**(applied.get(ulid) or {}), **known, "outcome": "expired", "at": di._stamp(when)}
            di.save_state(vault, ctx.state)
            for ulid in old if dir_fd is not None else []:
                assert dir_fd is not None
                dr._remove_copy(dir_fd, ulid)
        out[who] = len(old)
    return out
