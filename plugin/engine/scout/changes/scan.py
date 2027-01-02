"""Git scanner: turns self-change commits in a Scout vault repo into ``Change`` rows, idempotently by commit SHA.

Only the commit subject-derived summary, vault-relative paths, the sha and the why are recorded; never diff
content. A non-repo or any git failure (a timeout included) means "no new changes", never an exception."""

from __future__ import annotations

import contextlib
import contextvars
import os
import re
import subprocess
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from scout.changes import run_commits
from scout.changes.models import CHANGE_ID_RE, INBOX_PREFIX, SUMMARY_MAX, WHY_TYPES, Change, Why
from scout.changes.run_commits import Ledger, RunCommit, Window
from scout.changes.store import append_change, read_changes, read_scan_mark, write_scan_mark

if TYPE_CHECKING:
    from scout.changes.commit_cache import CommitCache

# One git call may take this long; past it the scan records nothing and the watermark stays put.
GIT_TIMEOUT_S = 30.0
# `derive` reads this many commits per git call, so a big ledger stays under ARG_MAX and the timeout.
DERIVE_CHUNK = 500
# How far back the first watermark scan reads (no mark yet, or its commit is gone from the repository).
FALLBACK_WINDOW = timedelta(days=14)

BRAIN_FILES = frozenset({"SKILL.md", "DREAMING.md", "RESEARCH.md", "RESPOND.md"})
# The vault's own brain rules, folded into the brain files at assembly (scout.scripts.brain_overlay, #929).
OVERLAY_PREFIX = "phases.local/"


_RULE_KINDS = frozenset(name.removesuffix(".md") for name in BRAIN_FILES)
# Files an agent loads by itself from the folder it works in, or a folder above it: a line in one steers every later
# run and the owner's own sessions as much as a brain file does. Any case: some disks don't tell them apart.
AGENT_INSTRUCTION_FILES = frozenset({"claude.md", "claude.local.md", "agents.md"})


def is_agent_instructions(path: str) -> bool:
    """A ``CLAUDE.md``, ``CLAUDE.local.md`` or ``AGENTS.md`` anywhere in the vault."""
    return path.rsplit("/", 1)[-1].casefold() in AGENT_INSTRUCTION_FILES


def is_overlay_path(path: str) -> bool:
    """Anything in the ``phases.local/`` overlay, or the folder itself (a gitlink): a brain change, whether or not
    its brain file was reassembled. Any case of it counts (``PHASES.LOCAL/skill/10-x.md``): on a case-insensitive
    disk that is the same folder. So does what assembly never reads (a nested repository, a note, a subfolder):
    it can hide a rule from git, so the guards judge it rather than skip it (:func:`is_rule_path`)."""
    folded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", path).casefold())  # brain_overlay.fold
    return folded.rstrip("/") == OVERLAY_PREFIX.rstrip("/") or folded.startswith(OVERLAY_PREFIX)


def is_rule_path(path: str) -> bool:
    """A local rule as assembly reads one: ``phases.local/<KIND>/<name>.md``, spelled exactly, directly in a brain
    kind's folder and not a dotfile (scout.scripts.brain_overlay.read_overlay)."""
    parts = path.split("/")
    return (
        len(parts) == 3
        and parts[0] == OVERLAY_PREFIX.rstrip("/")
        and parts[1] in _RULE_KINDS
        and parts[2].endswith(".md")
        and not parts[2].startswith(".")
    )


_PHASE_LANES = ("briefing", "consolidation", "dreaming", "research", "work")
_UPDATE_PREFIXES = ("scout-update:", "upgrade", "chore(scout-update)")
_PREFIX_RE = re.compile(r"^(?:(?:briefing|consolidation|dreaming|research|work|trading) \[[^\]]*\]|scout):\s*")
_PATTERN_RE = re.compile(r"Pattern\s+#(\d+)", re.IGNORECASE)
_WISHLIST_PATH_RE = re.compile(r"docs/wishlist/([A-Za-z0-9._-]+?)(?:\.md)?(?=\s|$|[,;:)\]])")
_STATUS_DONE_RE = re.compile(r"^\+\s*status:\s*done\b", re.MULTILINE)
_REVERTS_BODY_RE = re.compile(r"^This reverts commit ([0-9a-f]{40})", re.MULTILINE)
_FULL_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
# A commit is a governance candidate when it moves a pending file into applied/ (what scout.changes.actions' apply
# does); whether the owner approved it, and whether the commit holds that diff and nothing else, is checked at report
# time (scout.changes.governance.approved_application). The folder names are spelled out here because the scanner
# imports nothing from governance at module level.
_PENDING_MD_RE = re.compile(r"^governance-pending/([a-z0-9][a-z0-9-]{0,60})\.md$")
_RS, _US = "\x1e", "\x1f"


def parse_trailers(message: str) -> dict[str, str]:
    """Reads the ``Scout-Change-*`` trailers (keys without the prefix, lowercased) from a commit message's last
    paragraph, the trailer block, as git reads trailers: a line quoted in the prose above never counts. There a
    trailer may be indented, since a run copies its commit from a code block nested in a list, indentation and all."""
    out: dict[str, str] = {}
    paragraphs = [p for p in re.split(r"\n[ \t]*\n", message.strip()) if p.strip()]
    for line in (paragraphs[-1] if paragraphs else "").splitlines():
        m = re.match(r"^\s*Scout-Change-(Why|Summary|Targets|Governance|Reverts):\s*(.*?)\s*$", line)
        if m:
            out[m.group(1).lower()] = m.group(2)
    return out


def is_self_path(status: str, path: str) -> bool:
    """A path a self-change is made of, and so what undoing one restores: a brain file or ``phases.local/`` rule,
    a file agents load by themselves (:func:`is_agent_instructions`), anything under ``scripts/`` or
    ``docs/wishlist/``, or either side of a rename inside ``knowledge-base/``. Never session logs, the mistake audit
    or action items: a later run's own bookkeeping there is not part of the change."""
    return (
        path in BRAIN_FILES
        or is_overlay_path(path)
        or is_agent_instructions(path)
        or path.startswith(("scripts/", "docs/wishlist/"))
        or (status[:1] == "R" and path.startswith("knowledge-base/"))
    )


def own_paths(entries: Sequence[tuple[str, Sequence[str]]]) -> list[str]:
    """Sorted, once each: every side of each ``(status, paths)`` entry that has a side :func:`is_self_path` accepts
    (so both sides of a rename into or out of ``scripts/``)."""
    out: set[str] = set()
    for status, sides in entries:
        if any(is_self_path(status, p) for p in sides):
            out.update(sides)
    return sorted(out)


def lane_of(subject: str, run: RunCommit | None = None) -> str | None:
    """The lane that made the commit, or None when it is not Scout's (a trading session's).

    ``run`` is the commit's row in the run-commit ledger (scout.changes.run_commits), which the runner writes and a
    run can't: a commit a run made is in that run's lane whatever its subject says, the lane its mode names, else
    the one its prefix names, else the generic ``run`` lane; never ``interactive``, ``update`` or None. A commit
    with no ledger row, or one an owner worktree vouched for, is classified by its subject prefix: history from
    before the ledger existed, and the owner's own commits.

    ``agent_accepted`` is the delegate inbox's lane (:data:`INBOX_PREFIX`): agent text and agent ops, even once
    the owner accepted them, never the owner's own engagement. The ledger check above comes first, so a run's
    commit titled ``inbox:`` stays in its run's lane, judged and undoable (#1039 H11). A subject can only move a
    commit out of ``interactive`` this way, never into it. An engine that predates the lane calls these commits
    ``interactive``; nothing stores the lane (:func:`_change_from_commit` writes no row for it), so no older
    reader meets it."""
    if run is not None and run.by in ("broker", "run"):
        lane = run_commits.mode_lane(run.mode)
        if lane == "run":
            lane = next((p for p in _PHASE_LANES if subject.startswith(f"{p} [")), lane)
        return lane
    if subject.startswith("trading ["):
        return None
    for lane in _PHASE_LANES:
        if subject.startswith(f"{lane} ["):
            return lane
    if subject.startswith(_UPDATE_PREFIXES):
        return "update"
    if subject.startswith(INBOX_PREFIX):
        return "agent_accepted"
    return "interactive"


def classify(
    paths: list[tuple[str, str]],
    subject: str,
    diff_of: Callable[[str], str],
    *,
    rollback: bool = False,
    lane: str | None = None,
) -> str | None:
    """The commit's kind. ``lane`` is the commit's :func:`lane_of` (from its subject when not given): only the
    ``update`` lane makes an upgrade, so a run's commit titled ``scout-update: ...`` is still judged. ``rollback``
    says git showed it undid the change it names (:func:`_rolls_back`); a ``Scout-Change-Reverts:`` trailer or a
    ``Revert`` subject alone never makes one, so the commit is classified by what it touched, tested and undoable
    like any other."""
    if (lane_of(subject) if lane is None else lane) == "update":
        return "upgrade"
    if rollback:
        return "rollback"
    if any(p in BRAIN_FILES and s[:1] in ("A", "M") for s, p in paths):
        return "brain-edit"
    if any(is_overlay_path(p) and s[:1] in ("A", "M", "D", "R", "T") for s, p in paths):
        return "brain-edit"  # a local rule added, changed or dropped: what runs follow once it is applied
    if any(is_agent_instructions(p) and s[:1] in ("A", "M", "D", "R", "T") for s, p in paths):
        return "brain-edit"  # read at the start of every later session in the vault
    if any(p.startswith("scripts/") and s[:1] in ("A", "M") for s, p in paths):
        return "driver"
    if any(s[:1] == "R" and p.startswith("knowledge-base/") for s, p in paths):
        return "kb-structure"
    for s, p in paths:
        if p.startswith("docs/wishlist/") and s[:1] in ("A", "M") and _STATUS_DONE_RE.search(diff_of(p)):
            return "wishlist-done"
    return None


def infer_why(subject: str, body: str, files: Sequence[str] = ()) -> Why:
    m = _PATTERN_RE.search(subject) or _PATTERN_RE.search(body)
    if m:
        return Why("pattern", f"pattern-{m.group(1)}", inferred=True)
    if "wishlist —" in subject or "wishlist —" in body:
        for text in (*files, subject, body):
            slug = _WISHLIST_PATH_RE.search(text)
            if slug:
                return Why("wishlist", slug.group(1), inferred=True)
    return Why("unknown", "", inferred=True)


def _why_from_trailer(value: str) -> Why:
    for t in sorted(WHY_TYPES - {"unknown"}, key=len, reverse=True):
        if value == t or value.startswith((f"{t}-", f"{t}:")):
            return Why(t, value, inferred=False)
    return Why("unknown", value, inferred=False)


def _summary(subject: str, trailers: dict[str, str]) -> str:
    text = trailers.get("summary") or _PREFIX_RE.sub("", subject, count=1)
    return text.strip()[:SUMMARY_MAX]


_REPO_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")
# Git calls in this process that didn't give output (a non-zero exit, a timeout, no git): scout.changes.commit_cache
# keeps a result only when this didn't move while it was worked out, so a passing failure is never remembered.
_failures = 0


def failures() -> int:
    """How many git calls in this process have failed so far (see :data:`_failures`)."""
    return _failures


def _run(
    vault: Path, args: Sequence[str], stdin: bytes | None = None, *, outside_repo: bool = False
) -> tuple[bytes | None, bool]:
    """The one git runner: ``(stdout bytes, False)``, or ``(None, timed_out)`` on a non-zero exit, a timeout or no
    git. ``stdin`` is fed to git (``git apply`` reading a patch); without it git reads nothing. ``outside_repo`` runs
    git in a plain folder (a private temp one) as a patch tool: no repository is looked for above it, and none the
    environment names is used."""
    # Never take the index lock: a read must not make a concurrent run's `git add` fail.
    # Replace refs, grafts and a planted .git/shallow are ignored: a run can't hide history from the scan with them.
    global _failures
    env = {**os.environ, **run_commits.HARDENED_GIT_ENV, "GIT_OPTIONAL_LOCKS": "0"}
    if outside_repo:
        for key in _REPO_ENV:
            env.pop(key, None)
        env["GIT_CEILING_DIRECTORIES"] = str(vault.parent)
    # diff.ignoreSubmodules: a status never runs git in a repository inside the vault, whose config a run can write.
    safe = ("-c", "core.quotepath=false", "-c", "diff.ignoreSubmodules=dirty")
    try:
        proc = subprocess.run(
            ["git", "-C", str(vault), *safe, *args],
            input=stdin if stdin is not None else b"",
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT_S,
            env=env,
        )
    except subprocess.TimeoutExpired:
        _failures += 1
        return None, True
    except (OSError, subprocess.SubprocessError):
        _failures += 1
        return None, False
    if proc.returncode != 0:
        _failures += 1
        return None, False
    return proc.stdout, False


def _git_raw(
    vault: Path, args: Sequence[str], stdin: bytes | None = None, *, outside_repo: bool = False
) -> bytes | None:
    """:func:`_run`'s stdout, or None however it failed."""
    return _run(vault, args, stdin, outside_repo=outside_repo)[0]


def _decode(raw: bytes) -> str:
    # What text mode gave before the bytes runner existed: UTF-8, bad bytes replaced, universal newlines.
    return raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _git_timed(vault: Path, *args: str) -> tuple[str | None, bool]:
    """:func:`_git`, and whether a failure was the timeout (so a reader can say so rather than read it as nothing)."""
    raw, timed_out = _run(vault, args)
    return (None if raw is None else _decode(raw)), timed_out


def _git(vault: Path, *args: str) -> str | None:
    raw = _git_raw(vault, args)
    return None if raw is None else _decode(raw)


def _git_bytes(vault: Path, *args: str, stdin: bytes | None = None, outside_repo: bool = False) -> bytes | None:
    """:func:`_git` without decoding: file content (``git show <rev>:<path>``) byte for byte."""
    return _git_raw(vault, args, stdin, outside_repo=outside_repo)


_Commit = tuple[str, datetime, str, str, list[tuple[str, str]], list[tuple[str, str]]]


_NameStatus = list[tuple[str, tuple[str, ...]]]
_DIFF_TREE = ("diff-tree", "-r", "-z", "-M", "--name-status", "--root")
# name_status answers from here first: what :func:`known_name_status` put in for the vault it is reading.
_KNOWN: contextvars.ContextVar[tuple[str, Mapping[str, _NameStatus]] | None] = contextvars.ContextVar(
    "scout_changes_known_name_status", default=None
)


def name_status(vault: Path, sha: str) -> _NameStatus | None:
    """What commit ``sha`` changed against its first parent (a root commit: everything it added), renames detected:
    ``(status, (path,))``, or ``(status, (old, new))`` for a rename. None when ``sha`` is not a full hex sha, git
    can't read it, or the output doesn't parse. Paths round-trip any bytes (``os.fsdecode``). Inside
    :func:`known_name_status` for ``vault``, a commit it already holds is answered without git."""
    if not isinstance(sha, str) or not _FULL_SHA_RE.match(sha):
        return None
    known = _KNOWN.get()
    if known is not None and known[0] == str(vault) and sha in known[1]:
        return [(status, tuple(sides)) for status, sides in known[1][sha]]
    raw = _git_bytes(vault, *_DIFF_TREE, "--no-commit-id", sha, "--")
    if raw is None:
        return None
    if not raw:
        return []  # a commit that changed nothing
    return _entries(os.fsdecode(raw.removesuffix(b"\0")).split("\0"))


def _entries(fields: Sequence[str]) -> _NameStatus | None:
    out: _NameStatus = []
    i = 0
    while i < len(fields):
        status = fields[i]
        width = 2 if status[:1] in ("R", "C") else 1
        sides = tuple(fields[i + 1 : i + 1 + width])
        if not status or len(sides) != width or not all(sides):
            return None
        out.append((status, sides))
        i += 1 + width
    return out


def name_statuses(vault: Path, shas: Sequence[str], cache: CommitCache | None = None) -> dict[str, _NameStatus]:
    """:func:`name_status` of each of ``shas`` (full hex shas that name commits), with two git calls for those
    ``cache`` doesn't hold. A sha that isn't a commit git can read is left out (its :func:`name_status` asks again)."""
    from scout.changes.commit_cache import MISSING

    out: dict[str, _NameStatus] = {}
    todo: list[str] = []
    for sha in dict.fromkeys(s for s in shas if isinstance(s, str) and _FULL_SHA_RE.match(s)):
        hit = cache.get("name-status", sha) if cache is not None else MISSING
        if hit is MISSING:
            todo.append(sha)
        else:
            out[sha] = [(status, tuple(sides)) for status, sides in hit]
    if not todo:
        return out
    # --stdin skips a sha it can't read without failing, and prints nothing for a commit that changed nothing (or a
    # merge): only shas git says are commits go in, so "nothing" never stands for "unreadable" (name_status's None).
    kinds = _object_kinds(vault, todo)
    if kinds is None:
        return out
    todo = [sha for sha in todo if kinds[sha] == "commit"]
    if not todo:
        return out
    # --stdin names each commit before its entries.
    raw = _git_bytes(vault, *_DIFF_TREE, "--stdin", "--", stdin="".join(f"{s}\n" for s in todo).encode())
    if raw is None:
        return out
    fields = os.fsdecode(raw.removesuffix(b"\0")).split("\0") if raw else []
    got: dict[str, list[str]] = {}
    current: list[str] | None = None
    i = 0
    while i < len(fields):
        status = fields[i]
        if _FULL_SHA_RE.match(status):
            current = got.setdefault(status, [])
            i += 1
            continue
        width = 2 if status[:1] in ("R", "C") else 1
        if current is None:
            return out  # output that doesn't parse: leave every commit to name_status
        current.extend(fields[i : i + 1 + width])
        i += 1 + width
    for sha in todo:
        entries = _entries(got.get(sha, []))
        if entries is None:
            continue
        out[sha] = entries
        if cache is not None:
            cache.put("name-status", sha, [[status, list(sides)] for status, sides in entries])
    return out


@contextlib.contextmanager
def known_name_status(vault: Path, known: Mapping[str, _NameStatus]) -> Iterator[None]:
    """Inside the block, :func:`name_status` answers for ``vault`` from ``known`` (commits never change)."""
    token = _KNOWN.set((str(vault), known))
    try:
        yield
    finally:
        _KNOWN.reset(token)


def _parse_log(raw: str) -> list[_Commit]:
    """``(sha, ts, subject, body, paths, renames)`` per commit: ``paths`` is ``(status, path)`` with a rename's new
    side, ``renames`` is ``(old, new)`` for each rename."""
    commits = []
    for rec in raw.split(_RS):
        if not rec.strip():
            continue
        parts = rec.split(_US, 4)
        if len(parts) < 5:
            continue
        sha, date, subject, body, rest = parts
        try:
            ts = datetime.fromisoformat(date)
        except ValueError:
            continue
        paths = []
        renames = []
        for line in rest.splitlines():
            cols = line.split("\t")
            if len(cols) >= 2 and cols[0]:
                paths.append((cols[0], cols[-1]))
                if cols[0][:1] == "R" and len(cols) == 3:
                    renames.append((cols[1], cols[2]))
        commits.append((sha, ts, subject, body, paths, renames))
    return commits


def _applies_governance(renames: Sequence[tuple[str, str]]) -> bool:
    """The commit moves ``governance-pending/<slug>.md`` to ``governance-pending/applied/<slug>.md``: what
    ``scoutctl changes apply`` does to a governance item the owner approved. A trailer alone never makes a change
    governance (a run could claim it to make any edit immune to rollback)."""
    for old, new in renames:
        m = _PENDING_MD_RE.match(old)
        if m and new == f"governance-pending/applied/{m.group(1)}.md":
            return True
    return False


def scan(vault: Path, *, since: datetime | None, backfilled: bool = False) -> list[Change]:
    """Record the changes in commits since ``since`` (all history when None). Leaves the watermark alone: a
    narrow explicit window must not mark the commits before it as read."""
    revs = [f"--since={since.isoformat()}"] if since is not None else []
    return _record(vault, revs, backfilled=backfilled) or []


def scan_new(vault: Path, *, now: datetime) -> list[Change]:
    """Record the changes in commits made since the last ``scan_new``: those reachable from HEAD but not from the
    watermark commit, or the last :data:`FALLBACK_WINDOW` when there is no usable mark. The mark moves to the HEAD
    read only once the log was read, so a long gap between runs (gates, budget, a lock) loses nothing and a failed
    read retries the same range. Idempotent by sha either way.

    The mark and the ledger are run-writable, so the run commits the run-commit ledger recorded in the last
    :data:`FALLBACK_WINDOW` are read too (:func:`_record_ledger`): a run that moves the mark past its own commits,
    or truncates the ledger, still has them judged."""
    head = (_git(vault, "rev-parse", "--verify", "--quiet", "HEAD^{commit}") or "").strip()
    if not head:
        return []
    mark = read_scan_mark(vault)
    if mark is not None and _git(vault, "cat-file", "-e", f"{mark}^{{commit}}") is not None:
        revs = [f"{mark}..{head}"]
    else:
        revs = [f"--since={(now - FALLBACK_WINDOW).isoformat()}", head]
    new = _record(vault, revs, backfilled=False)
    if new is None:
        return []
    new += _record_ledger(vault, head, now)
    write_scan_mark(vault, head, now)
    return new


def _record_ledger(vault: Path, head: str, now: datetime) -> list[Change]:
    """Append a row for each run commit the ledger recorded since ``now - FALLBACK_WINDOW`` that is a self-change in
    ``head``'s history and has no row yet, oldest first."""
    runs = _Runs(vault)
    known = {c.id for c in read_changes(vault)[0]}
    wanted = [s for s in runs.recent(now - FALLBACK_WINDOW) if f"chg-{s[:12]}" not in known]
    got = _derive(vault, wanted, runs) if wanted else None
    if not got:
        return []
    new: list[Change] = []
    for change in sorted((c for c in got.values() if c is not None), key=lambda c: c.ts):
        if change.id in known or _git_raw(vault, ["merge-base", "--is-ancestor", change.commit, head]) is None:
            continue
        append_change(vault, change)
        known.add(change.id)
        new.append(change)
    return new


def _reverts_of(trailers: dict[str, str], body: str) -> str | None:
    value = trailers.get("reverts", "")
    if CHANGE_ID_RE.match(value):
        return value
    m = _REVERTS_BODY_RE.search(body)
    return f"chg-{m.group(1)[:12]}" if m else None


def _may_roll_back(body: str) -> bool:
    """Whether a commit's message names a change it undoes, so :func:`_rolls_back` has to look at it."""
    return "reverts" in parse_trailers(body) or _REVERTS_BODY_RE.search(body) is not None


# How deep :func:`_rolls_back` follows a chain of rollbacks of rollbacks; past it the commit is an ordinary edit.
_ROLLBACK_DEPTH = 8


def _rolls_back(vault: Path, sha: str, trailers: dict[str, str], body: str, *, depth: int = 0) -> str | None:
    """The change id commit ``sha`` undid, or None. The candidate comes from its ``Scout-Change-Reverts:`` trailer or
    a ``git revert`` body; it counts only when git resolves it to one commit, ``sha`` really put that commit's own
    lines back and touched no other self-change path (scout.changes.actions.restores), and that commit is not itself a
    rollback: undoing a rollback puts the change it undid back, which is an ordinary edit, tested and undoable. A
    chain deeper than :data:`_ROLLBACK_DEPTH`, or a message git can't read, is never a rollback."""
    from scout.changes.actions import restores  # actions imports this module

    cid = _reverts_of(trailers, body)
    if cid is None:
        return None
    m = _REVERTS_BODY_RE.search(body)
    full = m.group(1) if m and m.group(1).startswith(cid[4:]) else None
    if full is None:
        found = (
            _git(vault, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{cid[4:]}^{{commit}}") or ""
        ).strip()
        full = found if _FULL_SHA_RE.match(found) and found.startswith(cid[4:]) else None
    if full is None or depth >= _ROLLBACK_DEPTH or not restores(vault, full, sha):
        return None
    target_body = _git(vault, "log", "-1", "--format=%b", full, "--")
    if target_body is None:
        return None
    target_trailers = parse_trailers(target_body)
    if "reverts" in target_trailers or _REVERTS_BODY_RE.search(target_body):
        if _rolls_back(vault, full, target_trailers, target_body, depth=depth + 1) is not None:
            return None
    return cid


class _Runs:
    """The run-commit ledger for one read: a commit's own row, or the window it falls in (each window's commits
    worked out once, from git). A broker or run row beats a worktree row, as in the ledger itself."""

    def __init__(self, vault: Path, ledger: Ledger | None = None) -> None:
        self.vault = vault
        self.ledger = run_commits.read() if ledger is None else ledger
        self._members: dict[int, frozenset[str]] = {}

    def _in(self, i: int, w: Window) -> frozenset[str]:
        """The window's commits. A known commit gone since (the owner's gc) is never dropped from the exclusion
        silently, which would make all history the run's: the window is bounded by its snapshot time instead, or is
        empty without one."""
        if i not in self._members:
            self._members[i] = frozenset()
            present = set((_git(self.vault, "rev-list", "--no-walk", "--ignore-missing", *w.known, "--") or "").split())
            args = ["rev-list", "--no-merges", "--ignore-missing", "--stdin"]
            if len(present) < len(set(w.known)):
                if w.taken_at is None:
                    return self._members[i]
                args.append(f"--since={w.taken_at.isoformat()}")
            raw = _git_raw(self.vault, args, w.rev_list_input())
            if raw is not None:
                self._members[i] = frozenset(raw.decode().split())
        return self._members[i]

    def get(self, sha: str) -> RunCommit | None:
        hit = self.ledger.commits.get(sha)
        if hit is not None and hit.by in ("broker", "run"):
            return hit
        for i, w in enumerate(self.ledger.windows):
            if sha in self._in(i, w):
                return RunCommit(sha, w.mode, "run", w.ts)
        return hit

    def recent(self, since: datetime) -> list[str]:
        """The run commits recorded at or after ``since``, once each."""
        out = dict.fromkeys(
            c.sha
            for c in self.ledger.commits.values()
            if c.by in ("broker", "run") and c.ts is not None and c.ts >= since
        )
        for i, w in enumerate(self.ledger.windows):
            if w.ts is not None and w.ts >= since:
                out.update(dict.fromkeys(sorted(self._in(i, w))))
        return list(out)


def _change_from_commit(
    vault: Path,
    sha: str,
    ts: datetime,
    subject: str,
    body: str,
    paths: list[tuple[str, str]],
    renames: Sequence[tuple[str, str]],
    *,
    backfilled: bool,
    runs: _Runs,
) -> Change | None:
    """The row the scanner writes for one commit, or None when it is not a self-change. ``runs`` is the run-commit
    ledger (scout.changes.run_commits)."""
    lane = lane_of(subject, runs.get(sha))
    if lane is None or lane == "agent_accepted":  # an agent's change the owner reviewed item by item: not a self-change
        return None

    def diff_of(path: str) -> str:
        # The diff as git stores it: no textconv, external diff or binary (-diff) from the vault's (run-writable)
        # .gitattributes.
        return _git(vault, "show", "--no-ext-diff", "--no-textconv", "--text", "--format=", sha, "--", path) or ""

    trailers = parse_trailers(body)
    reverts = _rolls_back(vault, sha, trailers, body) if _may_roll_back(body) else None
    kind = classify(paths, subject, diff_of, rollback=reverts is not None, lane=lane)
    if kind is None:
        return None
    files = tuple(p for _, p in paths)
    why = _why_from_trailer(trailers["why"]) if "why" in trailers else infer_why(subject, body, files)
    if "targets" in trailers:
        targets = tuple(t.strip() for t in trailers["targets"].split(",") if t.strip())
    else:
        targets = (why.ref,) if why.type == "pattern" else ()
    return Change(
        id=f"chg-{sha[:12]}",
        ts=ts,
        kind=kind,
        summary=_summary(subject, trailers),
        why=why,
        commit=sha,
        files=files,
        targets=targets,
        governance=_applies_governance(renames),
        author_lane=lane,
        backfilled=backfilled,
        reverts=reverts if kind == "rollback" else None,
    )


_LOG_FORMAT = f"--format={_RS}%H{_US}%aI{_US}%s{_US}%b{_US}"


def derive(
    vault: Path, shas: Sequence[str], *, runs: _Runs | None = None, cache: CommitCache | None = None
) -> dict[str, Change | None] | None:
    """What the scanner would write now for each commit: a row, or None when the commit is not a self-change or is
    missing. None for the whole call when git can't be read. Anything that is not a full hex sha maps to None
    without reaching git, so a forged ledger value is never an option or a revision expression.

    ``runs`` is the run-commit ledger (read here when not given). With ``cache`` (scout.changes.commit_cache), a
    commit's row is worked out once for each ledger lane it can have and kept: one git call says which commits
    exist, and only commits the cache doesn't hold are read. A rollback's verdict also depends on HEAD
    (scout.changes.actions.restores asks whether its target is on it), so its row is kept against the HEAD it was
    worked out on, and only when HEAD did not move meanwhile. The answer is the same as without it."""
    if cache is None:
        return _derive(vault, shas, runs)
    from scout.changes.commit_cache import MISSING

    out: dict[str, Change | None] = {s: None for s in dict.fromkeys(shas) if isinstance(s, str)}
    valid = [s for s in out if _FULL_SHA_RE.match(s)]
    if not valid:
        return out
    kinds = _object_kinds(vault, valid)
    if kinds is None:
        return None
    if any(kind not in ("commit", "missing") for kind in kinds.values()):
        return _derive(vault, shas, runs)  # what git itself says of a sha that names something else
    runs = runs or _Runs(vault)
    keys: dict[str, str] = {}

    def held(key: str) -> tuple[bool, Change | None]:
        hit = cache.get("derive", key)
        try:
            if hit is not MISSING:
                return True, None if hit is None else Change.from_row(hit)
        except (AttributeError, TypeError, ValueError):  # a cached row this reader can't read: work it out again
            pass
        return False, None

    missed: list[str] = []
    for sha in valid:
        if kinds[sha] == "missing":
            continue  # gone from the repository: None, as the uncached read's --ignore-missing leaves it
        keys[sha] = f"{sha}:{_lane_key(runs.get(sha))}"
        found, change = held(keys[sha])
        if found:
            out[sha] = change
        else:
            missed.append(sha)
    if not missed:
        return out
    head = _head(vault)  # a commit not kept as it is may be a rollback kept against HEAD
    todo: list[str] = []
    for sha in missed:
        found, change = held(f"{keys[sha]}@{head}") if head else (False, None)
        if found:
            out[sha] = change
        else:
            todo.append(sha)
    if todo:
        rollbacks: dict[str, dict | None] = {}

        def remember(sha: str, row: dict | None, on_head: bool) -> None:
            if on_head:
                rollbacks[sha] = row
            else:
                cache.put("derive", keys[sha], row)

        got = _derive(vault, todo, runs, remember=remember)
        if got is None:
            return None
        out.update(got)
        if rollbacks and head and _head(vault) == head:
            for sha, row in rollbacks.items():
                cache.put("derive", f"{keys[sha]}@{head}", row)
    return out


def _head(vault: Path) -> str | None:
    """The commit HEAD names, or None (no commit yet, or git can't say)."""
    head = (_git(vault, "rev-parse", "--verify", "--quiet", "HEAD^{commit}") or "").strip()
    return head if _FULL_SHA_RE.match(head) else None


def _lane_key(run: RunCommit | None) -> str:
    """What of a commit's ledger row :func:`lane_of` reads: its grade and mode, when the row is a run's."""
    return f"{run.by}/{run.mode}" if run is not None and run.by in ("broker", "run") else "-"


def _object_kinds(vault: Path, shas: Sequence[str]) -> dict[str, str] | None:
    """Each sha's object type (``commit``, ``tree``, ...) or ``missing``, in one git call; None when git can't say."""
    raw = _git_raw(
        vault, ["cat-file", "--batch-check=%(objectname) %(objecttype)"], "".join(f"{s}\n" for s in shas).encode()
    )
    if raw is None:
        return None
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if len(lines) != len(shas):
        return None
    out: dict[str, str] = {}
    for sha, line in zip(shas, lines, strict=True):
        name, _, kind = line.partition(" ")
        if name != sha:
            return None
        out[sha] = kind.strip()
    return out


def _derive(
    vault: Path,
    shas: Sequence[str],
    runs: _Runs | None,
    *,
    remember: Callable[[str, dict | None, bool], None] | None = None,
) -> dict[str, Change | None] | None:
    """:func:`derive` without a cache. ``remember`` is told each commit's row (as a ledger row, or None) when every
    git call behind it succeeded, and whether the row depends on HEAD (a rollback's verdict does)."""
    out: dict[str, Change | None] = {}
    valid = [s for s in dict.fromkeys(shas) if isinstance(s, str) and _FULL_SHA_RE.match(s)]
    out.update({s: None for s in dict.fromkeys(shas) if isinstance(s, str)})
    if not valid:
        return out
    runs = runs or _Runs(vault)
    for i in range(0, len(valid), DERIVE_CHUNK):
        raw = _git(
            vault,
            "log",
            "--no-walk=unsorted",
            "--ignore-missing",
            "--no-merges",
            "-M",
            "--name-status",
            _LOG_FORMAT,
            *valid[i : i + DERIVE_CHUNK],
            "--",
        )
        if raw is None:
            return None
        listed: set[str] = set()
        for sha, ts, subject, body, paths, renames in _parse_log(raw):  # git lists only the shas it was given
            before = _failures
            out[sha] = _change_from_commit(vault, sha, ts, subject, body, paths, renames, backfilled=False, runs=runs)
            listed.add(sha)
            if remember is not None and _failures == before:
                change = out[sha]
                remember(sha, None if change is None else change.to_row(), _may_roll_back(body))
        if remember is not None:
            for sha in valid[i : i + DERIVE_CHUNK]:
                if sha not in listed:
                    remember(sha, None, False)  # a merge (the read leaves merges out), or a commit that is gone
    return out


def _record(vault: Path, revs: list[str], *, backfilled: bool) -> list[Change] | None:
    """Append a row per new change in ``git log <revs>``. None when git couldn't read the log."""
    raw = _git(vault, "log", "--no-merges", "-M", "--name-status", _LOG_FORMAT, *revs, "--")
    if raw is None:
        return None
    known = {c.id for c in read_changes(vault)[0]}
    runs = _Runs(vault)
    new: list[Change] = []
    for sha, ts, subject, body, paths, renames in reversed(_parse_log(raw)):
        if f"chg-{sha[:12]}" in known:
            continue
        change = _change_from_commit(vault, sha, ts, subject, body, paths, renames, backfilled=backfilled, runs=runs)
        if change is None:
            continue
        append_change(vault, change)
        known.add(change.id)
        new.append(change)
    return new
