"""The post-run guard against owner acts a run forged in the Lab (review of #831).

Only the owner steers the Lab: an owner comment (any author but ``scout``) is what a research run answers first, and
a thread's ``status`` is the owner's alone. ``scoutctl lab`` refuses both in a run (:func:`scout.lab.ops.comment`,
:func:`scout.lab.ops.owner_verb`), and the run's hook denies the commands by name, but a run edits the lab's front
pages with its file tools too, so neither stops a line written by hand. This guard judges the result instead, from
outside the run, as the integrity check (:mod:`scout.sandbox.integrity`) does for protected files, and in the same
step: ``scoutctl sandbox snapshot`` takes :func:`snapshot` before the session and ``sandbox verify`` runs
:func:`check` after it, so a forgery found is a ``restored`` integrity result (exit 10) and run health turns red.

**What counts as forged.** A comment line whose author isn't ``scout``, or a thread status change, that is

- in a commit the run made (one its broker recorded, when the broker's record is exact for this run; otherwise
  every commit new on the vault's branch since the snapshot, which fails closed), added against that commit's
  parent; or
- in the working tree's front page now, but in neither the start snapshot (the branch's and the working tree's
  front pages when the run started) nor the branch's front page now; or, for a status, different from both start
  values and the branch's now;

and that the owner's own record doesn't vouch for. :func:`record_owner_comment` and :func:`record_owner_status`
write that record whenever the owner's path (``ops.comment``, ``ops.owner_verb``: the CLI and the app) writes a
comment or changes a status, to ``lab-owner-acts.jsonl`` in the run brokers' owner folder, which no run or script
can write (:data:`scout.kb.hook_paths.OWNER_STATE_NAMES`). So an owner comment made through the app or the CLI
while a run is in progress is kept, even when the run's own commit swept it in from the working tree.

**What is put back.** Each forged comment line goes (with any replies under it), and a forged status goes back to
its start value (``proposed`` for a thread the run created): on the vault's branch by one new commit (only the
changed front pages; the index follows where it matched the branch), and in the working tree under the lab lock.

**What it can't tell apart** (the residual): a comment or status the owner wrote *by hand* (an editor, not the app
or the CLI) during the run window, and either left uncommitted or saw the run commit; or, when the broker's record
isn't exact, committed themselves. Those carry no owner record, so they are taken for the run's and removed; the
run log names each one. Comment authors and commit metadata are never evidence: the run writes both.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scout.errors import LabError

OWNER_ACTS_NAME = "lab-owner-acts.jsonl"
SCOUT = "scout"
PROPOSED = "proposed"
_FRONT_RE = re.compile(r"knowledge-base/lab/([^/]+)/\1\.md\Z")


# --- the owner's record ----------------------------------------------------------------------------------------


def comment_key(author: str, stamp: str | None, text: str) -> str:
    """A comment's identity: its author, stamp and whitespace-collapsed text (what the writer writes and the
    parser reads back), hashed."""
    raw = "\0".join((author, (stamp or "").strip(), " ".join(text.split())))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _vault_key(vault: Path) -> str:
    return hashlib.sha256(os.path.realpath(vault).encode("utf-8")).hexdigest()[:16]


def acts_path(env: Mapping[str, str] | None = None) -> Path:
    from scout.sandbox import broker

    return broker.owner_dir(os.environ if env is None else env) / OWNER_ACTS_NAME


def _append(row: dict[str, Any], env: Mapping[str, str] | None) -> None:
    path = acts_path(env)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError as exc:
        raise LabError(
            f"cannot record the owner's act in {path} ({exc.__class__.__name__}); nothing was written"
        ) from None


def record_owner_comment(
    vault: Path, slug: str, author: str, stamp: str, text: str, env: Mapping[str, str] | None = None
) -> None:
    """Record an owner comment about to be written (``ops.comment``), so the post-run guard keeps it."""
    _append(
        {"at": datetime.now(UTC).isoformat(), "vault": _vault_key(vault), "slug": slug, "kind": "comment",
         "key": comment_key(author, stamp, text)},
        env,
    )  # fmt: skip


def record_owner_status(vault: Path, slug: str, status: str, env: Mapping[str, str] | None = None) -> None:
    """Record an owner status change about to be written (``ops.owner_verb``)."""
    _append(
        {"at": datetime.now(UTC).isoformat(), "vault": _vault_key(vault), "slug": slug, "kind": "status",
         "status": status},
        env,
    )  # fmt: skip


@dataclass
class _Acts:
    comments: set[tuple[str, str]] = field(default_factory=set)  # (slug, key)
    statuses: set[tuple[str, str]] = field(default_factory=set)  # (slug, status), recorded since the snapshot


def _read_acts(vault: Path, since: str, env: Mapping[str, str]) -> _Acts:
    out = _Acts()
    key = _vault_key(vault)
    try:
        lines = acts_path(env).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return out
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("vault") != key or not isinstance(row.get("slug"), str):
            continue
        if row.get("kind") == "comment" and isinstance(row.get("key"), str):
            out.comments.add((row["slug"], row["key"]))
        elif row.get("kind") == "status" and isinstance(row.get("status"), str) and str(row.get("at", "")) >= since:
            out.statuses.add((row["slug"], row["status"]))
    return out


# --- reading front pages ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Line:
    key: str
    author: str
    line: int  # 1-based
    replies: tuple[int, ...]


def _comments(slug: str, text: str) -> tuple[list[_Line], str | None]:
    """Every comment and reply on the page (key, author, line, the lines of its replies), and the thread's status."""
    from scout.lab.parser import parse_front_page

    thread = parse_front_page(slug, text)
    tops = [*thread.comments]
    for q in [*thread.open, *thread.answered]:
        tops += q.comments
    for e in thread.experiments:
        tops += e.comments
    out: list[_Line] = []
    for c in tops:
        out.append(_Line(comment_key(c.author, c.stamp, c.text), c.author, c.line, tuple(r.line for r in c.replies)))
        out += [_Line(comment_key(r.author, r.stamp, r.text), r.author, r.line, ()) for r in c.replies]
    status = thread.frontmatter.get("status") if isinstance(thread.frontmatter, dict) else None
    return out, (str(status) if status is not None else None)


def _owner_keys(lines: Iterable[_Line]) -> set[str]:
    return {c.key for c in lines if c.author != SCOUT}


# --- git -------------------------------------------------------------------------------------------------------


def _run(
    vault: Path, args: list[str], env: Mapping[str, str], *, data: bytes | None = None, index: str | None = None
) -> bytes:
    """git in the vault, bytes in and out (front pages are UTF-8 whatever the locale), with the integrity check's
    environment (scout.sandbox.integrity._git_env); ``index`` is a temporary index file of the guard's own."""
    import subprocess

    from scout.sandbox import integrity

    genv = integrity._git_env(env)
    if index is not None:
        genv["GIT_INDEX_FILE"] = index
    try:
        proc = subprocess.run(
            ["git", "-C", str(vault), *args], input=data, capture_output=True, timeout=integrity.GIT_TIMEOUT_S,
            check=False, env=genv, stdin=None if data is not None else subprocess.DEVNULL,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise integrity.IntegrityError(f"git {args[0]} didn't run: {exc}") from exc
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()[-300:]
        raise integrity.IntegrityError(f"git {args[0]} failed (exit {proc.returncode}): {err}")
    return bytes(proc.stdout)


def _git(
    vault: Path, args: list[str], env: Mapping[str, str], *, text: str | None = None, index: str | None = None
) -> str:
    out = _run(vault, args, env, data=None if text is None else text.encode("utf-8"), index=index)
    return out.decode("utf-8")


def _show(vault: Path, rev: str, rel: str, env: Mapping[str, str]) -> str | None:
    from scout.sandbox.integrity import IntegrityError

    try:
        return _git(vault, ["show", f"{rev}:{rel}"], env)
    except (IntegrityError, UnicodeDecodeError):
        return None


def _head(vault: Path, env: Mapping[str, str]) -> tuple[str | None, str | None]:
    from scout.sandbox import integrity

    return integrity._head(vault, integrity._git_env(env))


def _front_pages_at(vault: Path, rev: str, env: Mapping[str, str]) -> list[str]:
    out = _git(vault, ["ls-tree", "-r", "-z", "--name-only", rev, "--", "knowledge-base/lab"], env)
    return [p for p in out.split("\0") if p and _FRONT_RE.match(p)]


def _wt_front_pages(vault: Path) -> list[str]:
    lab = vault / "knowledge-base" / "lab"
    if not lab.is_dir():
        return []
    return sorted(
        f"knowledge-base/lab/{d.name}/{d.name}.md"
        for d in lab.iterdir()
        if not d.is_symlink() and (d / f"{d.name}.md").is_file()
    )


def _wt_text(vault: Path, rel: str) -> str | None:
    path = vault / rel
    if path.is_symlink():
        return None
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return None


def _slug(rel: str) -> str:
    m = _FRONT_RE.match(rel)
    assert m is not None
    return m.group(1)


# --- the snapshot ----------------------------------------------------------------------------------------------


def snapshot(vault: Path, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Each front page's owner comments (keys) and status, on the branch and in the working tree, and when."""
    env = os.environ if env is None else env
    taken = datetime.now(UTC).isoformat()
    threads: dict[str, dict[str, Any]] = {}

    def add(rel: str, text: str | None, where: str) -> None:
        if text is None:
            return
        try:
            lines, status = _comments(_slug(rel), text)
        except LabError:
            return
        t = threads.setdefault(_slug(rel), {"keys": [], "head_status": None, "wt_status": None})
        t["keys"] = sorted({*t["keys"], *_owner_keys(lines)})
        t[f"{where}_status"] = status

    head, _ = _head(vault, env)
    if head:
        for rel in _front_pages_at(vault, head, env):
            add(rel, _show(vault, head, rel, env), "head")
    for rel in _wt_front_pages(vault):
        add(rel, _wt_text(vault, rel), "wt")
    return {"taken_at": taken, "head": head, "threads": threads}


# --- the check -------------------------------------------------------------------------------------------------


@dataclass
class Result:
    status: str = "clean"  # clean | restored | error
    removed: dict[str, int] = field(default_factory=dict)  # slug -> forged comment lines removed
    statuses: dict[str, tuple[str, str]] = field(default_factory=dict)  # slug -> (forged, put back)
    commit: str | None = None
    reason: str = ""

    def lines(self) -> list[str]:
        if self.status == "error":
            return [f"lab guard: couldn't run: {self.reason}"]
        if self.status == "clean":
            return ["lab guard: no owner comment or thread status the run wrote"]
        out = [
            f"lab guard: removed {n} owner comment line{'s' if n != 1 else ''} the run wrote in {slug} "
            "(no owner record vouches for them)"
            for slug, n in sorted(self.removed.items())
        ]
        out += [
            f"lab guard: {slug}'s status {bad!r} was set by the run; put back to {good!r}"
            for slug, (bad, good) in sorted(self.statuses.items())
        ]
        if self.commit:
            out.append(f"lab guard: restored on the vault's branch in commit {self.commit[:12]}")
        return out


@dataclass
class _Forged:
    keys: dict[str, set[str]] = field(default_factory=dict)  # slug -> comment keys
    status: dict[str, tuple[str, str]] = field(default_factory=dict)  # slug -> (forged, restore)


def _runs_commits(
    vault: Path, start: dict[str, Any], tip: str, run_shas: frozenset[str] | None, env: Mapping[str, str]
) -> list[str]:
    """The run's commits on the branch, oldest first: new since the snapshot and, with an exact broker record,
    recorded by the run's broker; without one, every new commit (fail closed)."""
    from scout.sandbox import integrity

    new = integrity._new_commits(vault, tip, start, integrity._git_env(env))
    if new is None:
        raise LabError("too many new commits to sort")
    ordered = list(reversed(new))  # rev-list gives newest first
    return ordered if run_shas is None else [c for c in ordered if c in run_shas]


def _touched_front_pages(vault: Path, commit: str, env: Mapping[str, str]) -> list[str]:
    parents = _git(vault, ["rev-list", "--parents", "-n", "1", commit], env).split()[1:]
    if parents:
        out = _git(vault, ["diff-tree", "-r", "-z", "--no-renames", "--name-only", parents[0], commit], env)
    else:
        out = _git(vault, ["ls-tree", "-r", "-z", "--name-only", "--full-tree", commit], env)
    return [p for p in out.split("\0") if p and _FRONT_RE.match(p)]


def _start_status(start_t: Mapping[str, Any] | None, which: str) -> str:
    if not start_t:
        return PROPOSED  # a thread the run created starts as a proposal
    value = start_t.get(f"{which}_status") or start_t.get("head_status") or start_t.get("wt_status")
    return str(value) if value else PROPOSED


def _find(
    vault: Path, start: dict[str, Any], commits: list[str], head: str | None, acts: _Acts, env: Mapping[str, str]
) -> _Forged:
    threads: dict[str, Any] = start.get("threads") or {}
    forged = _Forged()
    head_status: dict[str, str | None] = {}
    # 1. What the run's commits added.
    for commit in commits:
        for rel in _touched_front_pages(vault, commit, env):
            slug = _slug(rel)
            child = _show(vault, commit, rel, env)
            if child is None:
                continue
            parent = _show(vault, f"{commit}^", rel, env)
            new_lines, new_status = _comments(slug, child)
            old_keys, old_status = (
                (set(), None)
                if parent is None
                else (_owner_keys(_comments(slug, parent)[0]), _comments(slug, parent)[1])
            )
            added = _owner_keys(new_lines) - old_keys
            if added:
                forged.keys.setdefault(slug, set()).update(added)
            changed = new_status != old_status if parent is not None else new_status != PROPOSED
            if changed and new_status is not None:
                forged.status[slug] = (new_status, _start_status(threads.get(slug), "head"))
    # 2. What the working tree holds that nothing vouches for: not at the start, not on the branch now.
    if head:
        for rel in _front_pages_at(vault, head, env):
            text = _show(vault, head, rel, env)
            if text is not None:
                with contextlib.suppress(LabError):
                    head_status[_slug(rel)] = _comments(_slug(rel), text)[1]
    for rel in _wt_front_pages(vault):
        slug = _slug(rel)
        text = _wt_text(vault, rel)
        if text is None:
            continue
        lines, status = _comments(slug, text)
        start_t = threads.get(slug) or {}
        head_text = _show(vault, head, rel, env) if head else None
        on_branch = _owner_keys(_comments(slug, head_text)[0]) if head_text is not None else set()
        extra = _owner_keys(lines) - set(start_t.get("keys") or []) - on_branch
        if extra:
            forged.keys.setdefault(slug, set()).update(extra)
        allowed = {start_t.get("head_status"), start_t.get("wt_status")}
        if slug in head_status and not (slug in forged.status and forged.status[slug][0] == head_status[slug]):
            allowed.add(head_status[slug])
        if not start_t:
            allowed.add(PROPOSED)
        if status is not None and status not in allowed and slug not in forged.status:
            forged.status[slug] = (status, _start_status(start_t or None, "wt"))
    # 3. The owner's record vouches.
    for slug in list(forged.keys):
        forged.keys[slug] = {k for k in forged.keys[slug] if (slug, k) not in acts.comments}
        if not forged.keys[slug]:
            del forged.keys[slug]
    for slug in list(forged.status):
        if (slug, forged.status[slug][0]) in acts.statuses:
            del forged.status[slug]
    return forged


def _fixed(slug: str, text: str, forged: _Forged) -> tuple[str, int, tuple[str, str] | None]:
    """``text`` without the forged comment lines (and their replies) and with a forged status put back."""
    from scout.lab import writer

    keys = forged.keys.get(slug, set())
    lines, status = _comments(slug, text)
    drop: set[int] = set()
    for c in lines:
        if c.key in keys and c.author != SCOUT:
            drop.add(c.line)
            drop.update(c.replies)
    rows = text.splitlines(keepends=True)
    out = "".join(row for n, row in enumerate(rows, 1) if n not in drop)
    put_back = None
    bad = forged.status.get(slug)
    if bad is not None and status == bad[0]:
        out = writer.set_frontmatter(out, status=bad[1])
        put_back = bad
    removed = len([c for c in lines if c.line in drop and c.key in keys])
    return out, removed, put_back


def _restore_on_branch(
    vault: Path, head: str, branch: str | None, fixes: dict[str, str], label: str, env: Mapping[str, str]
) -> str:
    """One new commit on the branch (or detached HEAD) with each of ``fixes`` (rel -> text); the vault's index entry
    follows where it held the branch's old blob. Returns the commit."""
    olds: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="scout-lab-guard-") as tmp:
        idx = os.path.join(tmp, "index")
        _git(vault, ["read-tree", head], env, index=idx)
        for rel, text in fixes.items():
            entry = _git(vault, ["ls-tree", head, "--", rel], env).split()
            mode, old = (entry[0], entry[2]) if len(entry) >= 3 else ("100644", "")
            olds[rel] = old
            blob = _git(vault, ["hash-object", "-w", "--stdin"], env, text=text).strip()
            _git(vault, ["update-index", "--cacheinfo", f"{mode},{blob},{rel}"], env, index=idx)
        tree = _git(vault, ["write-tree"], env, index=idx).strip()
    message = (
        f"Scout: remove owner acts a {label} run wrote in the Lab\n\n"
        "The post-run lab guard (scout.lab.comment_guard) found owner comments or thread statuses this run wrote,\n"
        "which only the owner may, and put these front pages back:\n\n" + "".join(f"- {p}\n" for p in sorted(fixes))
    )
    ident = dict(env)
    from scout.sandbox.integrity import IntegrityError

    try:
        _git(vault, ["var", "GIT_COMMITTER_IDENT"], env)
    except IntegrityError:
        ident.update(GIT_AUTHOR_NAME="Scout", GIT_AUTHOR_EMAIL="scout@localhost",
                     GIT_COMMITTER_NAME="Scout", GIT_COMMITTER_EMAIL="scout@localhost")  # fmt: skip
    new = _git(vault, ["commit-tree", tree, "-p", head, "-F", "-"], ident, text=message).strip()
    ref = branch or "HEAD"
    args = ["update-ref", "-m", "scout: lab guard"] + (["--no-deref"] if ref == "HEAD" else []) + [ref, new, head]
    _git(vault, args, env)
    for rel, text in fixes.items():
        staged = _git(vault, ["ls-files", "-s", "--", rel], env).split()
        if len(staged) >= 2 and staged[1] == olds[rel]:
            blob = _git(vault, ["hash-object", "-w", "--stdin"], env, text=text).strip()
            _git(vault, ["update-index", "--cacheinfo", f"{staged[0]},{blob},{rel}"], env)
    return new


def check(
    vault: Path,
    start: Mapping[str, Any] | None,
    *,
    integrity_start: dict[str, Any],
    run_shas: frozenset[str] | None,
    label: str = "scheduled",
    env: Mapping[str, str] | None = None,
) -> Result:
    """After a run: find what it forged (the module docstring) and put it back. Never raises.

    ``start`` is :func:`snapshot`'s result from before the session; ``integrity_start`` the integrity snapshot (its
    known commits bound "new since the start"); ``run_shas`` the commits the run's broker recorded when that record
    is exact for this run, else None (every new commit on the branch is the run's)."""
    env = os.environ if env is None else env
    from scout.sandbox.integrity import IntegrityError

    try:
        if not isinstance(start, Mapping) or not isinstance(start.get("threads"), dict):
            raise LabError("no start snapshot of the lab")
        head, branch = _head(vault, env)
        commits = (
            _runs_commits(vault, integrity_start, head, run_shas, env) if head and integrity_start.get("repo") else []
        )
        acts = _read_acts(vault, str(start.get("taken_at") or ""), env)
        forged = _find(vault, dict(start), commits, head, acts, env)
        result = Result()
        if not forged.keys and not forged.status:
            return result
        branch_fixes: dict[str, str] = {}
        if head:
            for rel in _front_pages_at(vault, head, env):
                slug = _slug(rel)
                if slug not in forged.keys and slug not in forged.status:
                    continue
                text = _show(vault, head, rel, env)
                if text is None:
                    continue
                new, n, back = _fixed(slug, text, forged)
                if new != text:
                    branch_fixes[rel] = new
                    result.removed[slug] = max(result.removed.get(slug, 0), n)
                    if back:
                        result.statuses[slug] = back
        from scout.lab import ops
        from scout.safe_write import atomic_write_text

        with ops.lab_lock(vault):
            if branch_fixes:
                assert head is not None
                result.commit = _restore_on_branch(vault, head, branch, branch_fixes, label, env)
            for rel in _wt_front_pages(vault):
                slug = _slug(rel)
                if slug not in forged.keys and slug not in forged.status:
                    continue
                text = _wt_text(vault, rel)
                if text is None:
                    continue
                new, n, back = _fixed(slug, text, forged)
                if new != text:
                    atomic_write_text(vault / rel, new)
                    result.removed[slug] = max(result.removed.get(slug, 0), n)
                    if back:
                        result.statuses[slug] = back
        result.removed = {s: n for s, n in result.removed.items() if n}
        result.status = "restored" if result.removed or result.statuses else "clean"
        return result
    except (LabError, IntegrityError, OSError, KeyError, TypeError, ValueError) as exc:
        return Result("error", reason=str(exc) or type(exc).__name__)
