"""Research notes an Agnes agent saved come home between runs, and nothing else comes home this way.

An agent the owner asks for research saves it in the hosted copy of the vault as one new file under
:data:`FOLDER`, in a commit of its own whose whole message is :data:`SUBJECT`. :func:`pull` brings such commits
home without the owner and without a full ``scoutctl repo sync``:

- **It only pulls.** It never pushes and never moves ``last_laptop``, so the next full sync still uploads what was
  done here since the last one, on top of the notes, as it does after any replay.
- **It stops at the first commit that isn't a research note** (:func:`why_not_research`) and leaves that one and
  everything after it for a full sync. Whatever Agnes writes anywhere else, none of it reaches the vault here.
- **Git hides the notes first.** Nothing is fetched until git prints no note's text to a scheduled run
  (:func:`scout.kb.agent_git.ensure_hidden`), whether or not a note is waiting.
- **Like the inbox sync,** the fetch holds no lock, and the replay holds the Repository Writer Lease and then the
  vault's session lock, waiting for neither (``lease_held``, ``busy``).

A note arrives unaccepted (no ``accepted_at``, no ``promoted_from``), so a scheduled run can't read it until the
owner accepts it.
"""

from __future__ import annotations

import dataclasses
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scout import delegate_apply as da
from scout import delegate_inbox_sync as dis
from scout import repo_sync as rs
from scout.kb import agent_git
from scout.kb.privacy import (
    classifier_block,
    decode_head,
    holds_unaccepted,
    load_frontmatter_yaml,
    load_policy,
    note_facts,
)
from scout.repo_sync import Host, RepoSyncError

FOLDER = "knowledge-base/from-agents/agnes/"
SUBJECT = "inbox: research note from Agnes"
MAX_NOTE_BYTES = 1_000_000
LEASE_WHAT = "research-pull"
_NAME = re.compile(re.escape(FOLDER) + r"\d{4}-\d{2}-\d{2}-[0-9a-f]{32}\.md")
_PROBE = f"{FOLDER}2000-01-01-{'0' * 32}.md"
_REGULAR = "100644"
_AUTHOR = "delegate:agnes"


@dataclass
class PullResult:
    pulled: list[str] = field(default_factory=list)  # the vault commits made, one per research commit
    stopped: str | None = None  # why the pull stopped short of the mirror's tip: what a full sync must settle
    waiting: int = 0  # mirror commits not brought home
    skipped: str | None = None  # why it waited for the next tick: busy | lease_held | lease_unavailable

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def why_not_research(vault: Path, parent: str, rev: str) -> str | None:
    """Why mirror commit ``rev`` isn't research notes on ``parent``; None when it is.

    It is when ``parent`` is its one parent, its message is :data:`SUBJECT` alone, and every change adds a regular
    file (``100644``) named as a research note is, of at most :data:`MAX_NOTE_BYTES`, whose frontmatter says the
    Agnes agent wrote it (``source: delegate:agnes``, ``visibility: private``) and nobody accepted it (no
    ``accepted_at`` or ``promoted_from``, and the classifier reads it as unaccepted).
    """
    if rs.git(vault, "rev-list", "--parents", "-n", "1", rev).stdout.split()[1:] != [parent]:
        return "not_one_parent"
    if rs.commit_meta(vault, rev).message != f"{SUBJECT}\n":
        return "not_the_research_message"
    changes = rs.mirror_changes(vault, parent, rev)
    if not changes:
        return "no_note"
    for ch in changes:
        if ch.old is not None or ch.new is None:
            return "not_an_added_file"
        if not _NAME.fullmatch(ch.path):
            return "not_a_research_path"
        if ch.new.mode != _REGULAR:
            return "not_a_regular_file"
        size = rs.git(vault, "cat-file", "-s", ch.new.sha).stdout.strip()
        if not size.isdigit() or int(size) > MAX_NOTE_BYTES:
            return "note_too_big"
        if not _unaccepted_note(ch.path, rs.cat_blob(vault, ch.new.sha)):
            return "not_an_unaccepted_note"
    return None


def _unaccepted_note(rel: str, data: bytes) -> bool:
    """Whether ``data`` is UTF-8 whose frontmatter, within what the classifier reads, names the agent and no
    acceptance."""
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    head = decode_head(data)
    block = classifier_block(head)
    try:
        fm = load_frontmatter_yaml("\n".join(block)) if block is not None else None
    except yaml.YAMLError:
        return False
    if not isinstance(fm, dict) or "accepted_at" in fm or "promoted_from" in fm:
        return False
    if fm.get("source") != _AUTHOR or fm.get("visibility") != "private":
        return False
    facts = note_facts(head)
    return facts.state == "ok" and holds_unaccepted(rel, facts)


def _hidden(vault: Path) -> bool:
    try:
        agent_git.ensure_hidden(vault)
    except RepoSyncError:
        return False
    return agent_git.is_hidden(vault)


def pull(
    vault: Path, host: Host, *, env: Mapping[str, str] | None = None, lease: dis.Lease | None = None
) -> PullResult:
    """Bring home the research commits at the start of what the mirror has that the vault hasn't.

    A refusal that needs the owner stops the pull (``stopped``) and leaves the vault as it is; a live run or a held
    lease makes it wait for the next tick (``skipped``). A link that is missing or broken raises
    :class:`RepoSyncError`, as a sync does.
    """
    env = os.environ if env is None else env
    rs.headless_gate(env, "Pulling research from Agnes (the schedule tick starts it, outside any run)")
    vault = vault.resolve()
    state = rs.load_state(vault)
    if state is None:
        raise RepoSyncError("not_linked", "refused: this vault isn't linked; run scoutctl repo link")
    result = PullResult()
    if not _hidden(vault):
        result.stopped = "git_not_hidden"
        return result
    status = host.status()
    if not status.exists:
        raise RepoSyncError(
            "remote_missing", "refused: the repository on Agnes is gone (erased?); unlink, then link again"
        )
    rules = rs.LocalOnlyRules.build([load_policy(vault)], status.local_only_paths, pinned=state.sync_only)
    if rules.refused(_PROBE):
        result.stopped = "folder_not_synced"
        return result

    remote = rs.fetch_remote(vault, host, status.clone_url)
    if rs._rev(vault, state.last_mirror) is None or not rs._is_ancestor(vault, state.last_mirror, remote):
        result.stopped = "mirror_diverged"
        return result
    revs = rs.git(vault, "rev-list", "--reverse", "--first-parent", f"{state.last_mirror}..{remote}").stdout.split()
    result.waiting = len(revs)
    ready: list[str] = []
    parent = state.last_mirror
    for rev in revs:
        why = why_not_research(vault, parent, rev)
        if why is None and any(rules.refused(ch.path) for ch in rs.mirror_changes(vault, parent, rev)):
            why = "folder_not_synced"
        if why is not None:
            result.stopped = why
            break
        ready.append(rev)
        parent = rev
    if not ready:
        return result

    from scout import repo_lease

    holding = (lease or (lambda v: dis.agnes_lease(v, LEASE_WHAT, host=host)))(vault)
    try:
        holding.__enter__()
    except RepoSyncError as e:
        result.skipped = "lease_held" if e.code == repo_lease.HELD_CODE else "lease_unavailable"
        return result
    try:
        with da._session(vault, "the research pull"):
            now = rs.load_state(vault)
            if now is None or now.last_mirror != state.last_mirror:
                result.skipped = "busy"
                return result
            replayed = rs.Result(action="pull-research")
            try:
                rs.replay_commits(vault, rules, now, ready, replayed)
            except RepoSyncError as e:
                result.stopped = e.code
            result.pulled = replayed.replayed
            result.waiting = len(revs) - (revs.index(now.last_mirror) + 1 if now.last_mirror in revs else 0)
    except RepoSyncError as e:
        if e.code != "busy":
            raise
        result.skipped = "busy"
    finally:
        holding.__exit__(None, None, None)
    return result
