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
  vault's session lock, waiting for neither (``lease_held``, ``busy``). A HEAD that is detached or in a merge,
  rebase, cherry-pick or revert makes it wait too (``git_busy``).
- **One pull at a time, and a bounded one.** :func:`run` holds :data:`PULL_LOCK_REL` for the whole pull and
  :func:`due` says no while it is held; one pull checks and brings home at most :data:`MAX_PER_PULL` commits, and
  the next tick's pull goes on from there.
- **Agnes's commits are replayed as Agnes** (:data:`IDENTITY`): no name or email from the hosted copy reaches the
  vault's history.

A note arrives unaccepted (no ``accepted_at``, no ``promoted_from``), so a scheduled run can't read it until the
owner accepts it.

**The owner's switch.** Pulling is off until the owner turns it on (:func:`enable`, ``scoutctl repo pull-research
--enable``); the schedule tick then starts a pull when :func:`due` says so, as the owner, between runs. How the last
one went is in :data:`STATE_REL` (:func:`run`), which ``scoutctl health`` and the doctor read. Whether pulling is on
or off, the tick has git hide the folder once the vault's history holds a note (:func:`keep_hidden`).
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scout import delegate_apply as da
from scout import delegate_inbox_sync as dis
from scout import events, paths, safe_write
from scout import repo_sync as rs
from scout.kb import agent_git, git_read
from scout.kb.privacy import (
    classifier_block,
    decode_head,
    holds_unaccepted,
    load_frontmatter_yaml,
    load_policy,
    note_facts,
)
from scout.plural import count
from scout.repo_sync import Host, RepoSyncError

FOLDER = "knowledge-base/from-agents/agnes/"
SUBJECT = "inbox: research note from Agnes"
MAX_NOTE_BYTES = 1_000_000
LEASE_WHAT = "research-pull"
MAX_PER_PULL = 50
IDENTITY = {
    "GIT_AUTHOR_NAME": "Agnes",
    "GIT_AUTHOR_EMAIL": "noreply@agnes.invalid",
    "GIT_COMMITTER_NAME": "Agnes",
    "GIT_COMMITTER_EMAIL": "noreply@agnes.invalid",
}
_NAME = re.compile(re.escape(FOLDER) + r"[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9a-f]{32}\.md")
_PROBE = f"{FOLDER}2000-01-01-{'0' * 32}.md"
_REGULAR = "100644"
_AUTHOR = "delegate:agnes"


@dataclass
class PullResult:
    pulled: list[str] = field(default_factory=list)  # the vault commits made, one per research commit
    stopped: str | None = None  # why the pull stopped short of the mirror's tip: what a full sync must settle
    waiting: int = 0  # mirror commits not brought home
    skipped: str | None = None  # why it waited: busy | git_busy | lease_held | lease_unavailable | running
    refusal: str | None = None  # "code: message" of the refusal behind the stop, when it names the owner's fix
    notes: list[str] = field(default_factory=list)  # the lease's, such as a stale lease it released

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


def _hidden(vault: Path) -> RepoSyncError | None:
    """None when git prints no note's text; else the refusal, whose message names the owner's fix."""
    try:
        agent_git.ensure_hidden(vault)
    except RepoSyncError as e:
        return e
    if agent_git.is_hidden(vault):
        return None
    return RepoSyncError("attributes_undone", "refused: git would print agents' notes to a scheduled run")


_IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")


def _git_busy(vault: Path) -> bool:
    """Whether HEAD is detached, or a merge, rebase, cherry-pick or revert is in progress: the owner is in the
    middle of something, and a commit on top of it would land on the wrong branch or in the middle of their work."""
    if rs.git(vault, "symbolic-ref", "-q", "HEAD", check=False).returncode != 0:
        return True
    git_dir = Path(rs.git(vault, "rev-parse", "--absolute-git-dir").stdout.strip())
    return any(os.path.lexists(git_dir / name) for name in _IN_PROGRESS)


class _StallBounded:
    """``host``, with its git told to give up on a fetch that stalls (:data:`~scout.delegate_mirror.LOW_SPEED`): the
    pull runs detached from the tick, and a fetch that never ends would otherwise keep its process forever."""

    def __init__(self, host: Host) -> None:
        self._host = host

    def __getattr__(self, name: str) -> Any:
        return getattr(self._host, name)

    def git_env(self) -> dict[str, str | None]:
        from scout.delegate_mirror import LOW_SPEED

        env = dict(self._host.git_env())
        n = int(env.get("GIT_CONFIG_COUNT") or 0)
        for i, (key, value) in enumerate((("http.lowSpeedLimit", LOW_SPEED[0]), ("http.lowSpeedTime", LOW_SPEED[1]))):
            env[f"GIT_CONFIG_KEY_{n + i}"] = key
            env[f"GIT_CONFIG_VALUE_{n + i}"] = value
        env["GIT_CONFIG_COUNT"] = str(n + 2)
        return env


def _needs_agnes(link: rs.LinkState) -> None:
    if link.kind != rs.AGNES:
        raise RepoSyncError("wrong_host", "refused: research comes home from Agnes, and this vault is linked elsewhere")


def pull(
    vault: Path, host: Host, *, env: Mapping[str, str] | None = None, lease: dis.Lease | None = None
) -> PullResult:
    """Bring home the research commits at the start of what the mirror has that the vault hasn't, at most
    :data:`MAX_PER_PULL` of them.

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
    _needs_agnes(state)
    from scout import research_review

    with contextlib.suppress(RepoSyncError, OSError), da._session(vault, "the research pull"):
        research_review.repair(vault)
    result = PullResult()
    refusal = _hidden(vault)
    if refusal is not None:
        result.stopped = "git_not_hidden"
        result.refusal = f"{refusal.code}: {refusal.message}"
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

    remote = rs.fetch_remote(vault, _StallBounded(host), status.clone_url)
    if rs._rev(vault, state.last_mirror) is None or not rs._is_ancestor(vault, state.last_mirror, remote):
        result.stopped = "mirror_diverged"
        return result
    revs = rs.git(vault, "rev-list", "--reverse", "--first-parent", f"{state.last_mirror}..{remote}").stdout.split()
    result.waiting = len(revs)
    ready: list[str] = []
    parent = state.last_mirror
    for rev in revs:
        if len(ready) == MAX_PER_PULL:
            break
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
        result.notes = list(holding.__enter__().notes)
    except RepoSyncError as e:
        result.skipped = "lease_held" if e.code == repo_lease.HELD_CODE else "lease_unavailable"
        return result
    try:
        with da._session(vault, "the research pull"):
            now = rs.load_state(vault)
            if now is None or now.last_mirror != state.last_mirror:
                result.skipped = "busy"
                return result
            if _git_busy(vault):
                result.skipped = "git_busy"
                return result
            replayed = rs.Result(action="pull-research")
            try:
                rs.replay_commits(vault, rules, now, ready, replayed, identity=IDENTITY)
            except RepoSyncError as e:
                result.stopped = e.code
                result.refusal = f"{e.code}: {e.message}"
            result.pulled = replayed.replayed
            result.waiting = len(revs) - (revs.index(now.last_mirror) + 1 if now.last_mirror in revs else 0)
    except RepoSyncError as e:
        if e.code != "busy":
            raise
        result.skipped = "busy"
    finally:
        holding.__exit__(None, None, None)
    return result


# ----- the owner's switch and the tick ---------------------------------------------------------

STATE_NAME = "research-pull.json"
STATE_REL = f".scout-state/{STATE_NAME}"  # the owner's: hook_paths keeps a run from writing it
PULL_LOCK_REL = ".scout-state/research-pull.lock"  # held by a pull, from start to end
STATE_LOCK_REL = ".scout-state/research-pull-state.lock"  # held while the state is read, changed and written
HISTORY_CACHE_REL = ".scout-cache/research-history.json"  # the owner's too: hook_paths keeps a run from writing it
_STATE: dict[str, Any] = {
    "enabled": False,
    "enabled_at": None,
    "last_started": None,  # when the tick last started a pull
    "last_ok": None,  # when a pull last reached Agnes
    "stopped": None,  # the last pull's stop reason (PullResult.stopped)
    "waiting": 0,
    "stopped_at": None,  # since when it stops for that reason
    "skipped": None,  # why the last pull waited for the next tick (PullResult.skipped)
    "skipped_since": None,  # since when every pull has waited
    "last_error": None,  # what failed: an error's code, or a refusal's code and the owner's fix
    "notes": [],  # the lease's, from the last pull
}
TURN_ON = "scoutctl repo pull-research --enable"


def state_path(vault: Path) -> Path:
    return vault / ".scout-state" / STATE_NAME


def _on_unsafe(vault: Path) -> safe_write.OnUnsafe:
    """A link a run put at a lock is removed and made again, never followed, and recorded."""
    return events.unsafe_file_recorder(
        paths.logs_dir(vault), kind="research_pull.unsafe_file_replaced", source="repo_research"
    )


@contextlib.contextmanager
def _locked(vault: Path, rel: str, *, wait: bool) -> Iterator[bool]:
    """Hold the lock at ``rel``: True when held, False when another process holds it and ``wait`` is off."""
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fh = safe_write.open_lock(path, on_unsafe=_on_unsafe(vault))
    except safe_write.UnsafeFileError as e:
        raise RepoSyncError("state_unsafe", f"refused: {rel} isn't a plain file ({e.strerror})") from e
    with fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def running(vault: Path) -> bool:
    """Whether a pull holds :data:`PULL_LOCK_REL`; True too when the lock can't be opened, so no pull is started
    beside one that may be going."""
    try:
        with _locked(vault, PULL_LOCK_REL, wait=False) as held:
            return not held
    except (OSError, RepoSyncError):
        return True


def load(vault: Path) -> dict[str, Any]:
    """Every field of ``.scout-state/research-pull.json``; off (the defaults) when there is none or it can't be
    read."""
    try:
        with safe_write.open_read(state_path(vault)) as f:
            data = json.loads(f.read())
    except (OSError, ValueError):
        return dict(_STATE)
    if not isinstance(data, dict):
        return dict(_STATE)
    return {key: data.get(key, default) for key, default in _STATE.items()}


def record(vault: Path, **fields: Any) -> dict[str, Any]:
    """Set these fields (a datetime as ISO text) and write the state, all under :data:`STATE_LOCK_REL`, so a
    ``--disable`` meanwhile stays."""
    unknown = set(fields) - set(_STATE)
    if unknown:
        raise ValueError(f"not a research-pull field: {', '.join(sorted(unknown))}")
    with _locked(vault, STATE_LOCK_REL, wait=True):
        state = load(vault)
        state.update(
            {key: value.isoformat() if isinstance(value, dt.datetime) else value for key, value in fields.items()}
        )
        safe_write.atomic_write_text(state_path(vault), json.dumps(state, indent=2, sort_keys=True) + "\n", mode=0o600)
    return state


def _when(value: object) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=dt.UTC)


def due(
    vault: Path,
    *,
    now: dt.datetime | None = None,
    slot_times: list[dt.datetime] | None = None,
) -> bool:
    """Whether the tick should start a pull: the owner turned it on, none is running (:func:`running`), none
    started in :data:`~scout.delegate_inbox_sync.SYNC_INTERVAL`, and no slot's time is within
    :data:`~scout.delegate_inbox_sync.SLOT_GUARD` ahead (``slot_times``: the slots' targets, in the tick's zone)."""
    state = load(vault)
    if state["enabled"] is not True:
        return False
    now = now or dt.datetime.now(dt.UTC)
    if any(now <= target <= now + dis.SLOT_GUARD for target in slot_times or []):
        return False
    started = _when(state["last_started"])
    if started is not None and dt.timedelta(0) <= now - started < dis.SYNC_INTERVAL:
        return False
    return not running(vault)


def mark_started(vault: Path, *, now: dt.datetime | None = None) -> None:
    record(vault, last_started=now or dt.datetime.now(dt.UTC))


def _sync_only_step(vault: Path, pinned: list[str] | None) -> str | None:
    """The ``scoutctl repo sync-only`` step that puts :data:`FOLDER` on the allowlist; None when it is on it."""
    policy = load_policy(vault)

    def leaves_out(pin: list[str] | None, policies: list[Any]) -> bool:
        return rs.LocalOnlyRules.build(policies, [], pinned=pin).outside_sync_only(_PROBE)

    if not leaves_out(pinned, [policy]):
        return None
    entry = f'"{FOLDER}**"'
    if policy.sync_only is not None and not leaves_out(None, [policy]):
        return "Run: scoutctl repo sync-only --accept"
    if policy.sync_only is None:
        return (
            "Copy the pinned list (scoutctl repo sync-only shows it) into privacy.sync_only in scout-config.yaml, "
            f"add {entry}, then run: scoutctl repo sync-only --accept"
        )
    return f"Add {entry} to privacy.sync_only in scout-config.yaml, then run: scoutctl repo sync-only --accept"


def enable(vault: Path, *, env: Mapping[str, str] | None = None) -> None:
    """Turn pulling on, for the owner at the keyboard. Refused when the vault isn't linked or the folder can't
    come home; the allowlist is never widened here, the refusal names the step that does it."""
    rs.headless_gate(os.environ if env is None else env, "Turning on research pulls from Agnes")
    vault = vault.resolve()
    link = rs.load_state(vault)
    if link is None:
        raise RepoSyncError("not_linked", "refused: this vault isn't linked; run scoutctl repo link")
    _needs_agnes(link)
    step = _sync_only_step(vault, link.sync_only)
    if step is not None:
        raise RepoSyncError(
            "folder_not_synced",
            f"refused: privacy.sync_only leaves out {FOLDER}, so research can't come home. {step}",
        )
    if rs.LocalOnlyRules.build([load_policy(vault)], [], pinned=link.sync_only).refused(_PROBE):
        raise RepoSyncError(
            "folder_not_synced",
            f"refused: a Local-Only Path in scout-config.yaml covers {FOLDER}, so research can't come home; "
            "take it off privacy.local_only_add first",
        )
    record(
        vault,
        enabled=True,
        enabled_at=dt.datetime.now(dt.UTC),
        stopped=None,
        stopped_at=None,
        last_error=None,
        notes=[],
    )


def disable(vault: Path, *, env: Mapping[str, str] | None = None) -> None:
    rs.headless_gate(os.environ if env is None else env, "Turning off research pulls from Agnes")
    record(vault.resolve(), enabled=False)


def history_holds_notes(vault: Path) -> bool:
    """:func:`agent_git.in_history`, with a "no" kept in :data:`HISTORY_CACHE_REL` until a ref moves: a vault whose
    history holds no note costs one ``git show-ref`` here, not a walk of its history. A wrong "no" there only leaves
    the line unwritten, which the read gate meets by refusing a run's whole-patch git output. A vault outside a git
    repository has no history: no git is started."""
    if git_read.find_repo(vault.resolve(), None, None) is None:
        return False
    try:
        refs = rs.git(vault, "show-ref", "--head", check=False)
    except OSError:
        return agent_git.in_history(vault)
    key = hashlib.sha256(refs.stdout.encode()).hexdigest() if refs.returncode == 0 else None
    cache = vault / HISTORY_CACHE_REL
    if key is not None:
        try:
            with safe_write.open_read(cache) as f:
                if json.loads(f.read()).get("refs") == key:
                    return False
        except (OSError, ValueError, AttributeError):
            pass
    if agent_git.in_history(vault):
        return True
    if key is not None:
        try:
            cache.parent.mkdir(exist_ok=True)
            safe_write.atomic_write_text(cache, json.dumps({"refs": key}) + "\n")
        except OSError:
            pass
    return False


def keep_hidden(vault: Path, *, cached: bool = True) -> bool:
    """Have git hide the folder when the vault's history holds a note, pulling on or off, so a fresh clone gets the
    line without waiting for a pull. True when it wrote it. Raises :class:`RepoSyncError` when
    :func:`agent_git.ensure_hidden` refuses: its message names the owner's fix."""
    if agent_git.is_hidden(vault):
        return False
    if not (history_holds_notes(vault) if cached else agent_git.in_history(vault)):
        return False
    agent_git.ensure_hidden(vault)
    return True


def run(vault: Path, host: Host, *, env: Mapping[str, str] | None = None) -> PullResult:
    """:func:`pull`, with what it found recorded for ``scoutctl health`` and the doctor (:func:`record`).

    It holds :data:`PULL_LOCK_REL` throughout; while another pull holds it, nothing is pulled or recorded
    (``skipped: running``). Any raised error is recorded by its code, or its type's name (``last_error``), clears an
    older stop, and is raised again. A pull that stopped keeps its reason and since when (``stopped_at``), and a
    refusal's message, which names the owner's fix. A pull that waited (``skipped``) keeps since when every pull has
    waited (``skipped_since``), and doesn't count as one that reached Agnes (``last_ok``)."""
    env = os.environ if env is None else env
    rs.headless_gate(env, "Pulling research from Agnes")
    vault = vault.resolve()
    with _locked(vault, PULL_LOCK_REL, wait=False) as held:
        if not held:
            return PullResult(skipped="running")
        try:
            result = pull(vault, host, env=env)
        except Exception as e:
            try:
                record(
                    vault,
                    last_error=e.code if isinstance(e, RepoSyncError) else type(e).__name__,
                    stopped=None,
                    stopped_at=None,
                )
            except (OSError, ValueError, RepoSyncError):
                pass
            raise
        now = dt.datetime.now(dt.UTC)
        before = load(vault)
        fields: dict[str, Any] = {
            "stopped": result.stopped,
            "waiting": result.waiting,
            "last_error": result.refusal,
            "notes": result.notes,
            "skipped": result.skipped,
            "skipped_since": (before["skipped_since"] or now) if result.skipped else None,
        }
        if result.stopped is None:
            fields["stopped_at"] = None
        elif before["stopped"] != result.stopped or before["stopped_at"] is None:
            fields["stopped_at"] = now
        if result.stopped != "git_not_hidden" and result.skipped is None:
            fields["last_ok"] = now
        record(vault, **fields)
    return result


def stopped_summary(stopped: str, waiting: int) -> str:
    """Why a pull stopped, in words; it names no note."""
    if stopped == "git_not_hidden":
        return "git in this vault would print an agent's note to a scheduled run, so nothing was fetched"
    wait = f"{count(waiting, 'commit')} in Agnes {'waits' if waiting == 1 else 'wait'} for a full sync"
    if stopped == "folder_not_synced":
        return f"{FOLDER} isn't synced (privacy.sync_only or a Local-Only Path); {wait}"
    if _replay_stop(stopped):
        return f"bringing a research note home failed ({stopped}); {wait}"
    return f"at a commit that isn't a research note, or that only a full sync can settle ({stopped}); {wait}"


def stopped_fix(stopped: str, last_error: str | None) -> str:
    """What the owner does about it: the refusal's own fix when git can't hide the notes, else a full sync."""
    if stopped == "git_not_hidden":
        why = (last_error or "").partition(": ")[2].removeprefix("refused: ").removesuffix(", then sync")
        first = f"{why[:1].upper()}{why[1:]}" if why else "See why with: scoutctl repo pull-research"
        return f"{first}. After that, scoutctl repo sync or the next tick's pull brings the notes home"
    if _replay_stop(stopped):
        why = (last_error or "").partition(": ")[2].removeprefix("refused: ")
        return f"{why[:1].upper()}{why[1:]}" if why else "See why with: scoutctl repo pull-research"
    if stopped == "folder_not_synced":
        return (
            f'Add "{FOLDER}**" to privacy.sync_only in scout-config.yaml and run scoutctl repo sync-only --accept '
            "(or take the folder off the Local-Only Paths), then scoutctl repo sync"
        )
    return "Run scoutctl repo sync: it brings home what Agnes has, and research pulls go on after it"


def _replay_stop(stopped: str) -> bool:
    """Whether the stop came from bringing a note home (the replay's own refusals), not from what the note is."""
    return stopped.startswith("replay_") or stopped == "git_failed"


_SKIP_WORDS = {
    "busy": "a run or another command held the vault",
    "git_busy": "HEAD was detached, or a merge, rebase, cherry-pick or revert was in progress",
    "lease_held": "another writer held the repository on Agnes",
    "lease_unavailable": "Agnes didn't answer for the repository's writer lease",
    "running": "an earlier pull was still running",
}


def skipped_summary(skipped: str) -> str:
    """Why the pulls waited, in words."""
    return _SKIP_WORDS.get(skipped, skipped)
