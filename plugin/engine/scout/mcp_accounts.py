"""Which vault, and which reader scope, a ``scoutctl mcp serve`` request reads: one grant per token.

A token resolves to a :class:`Grant`: one account, so one vault, one agent and the environment its calls read
under. :class:`scout.mcp_server.ScoutMCP` takes everything a call needs from the grant, never from the process,
so one server can serve many vaults and no request reaches another account's notes. Design:
``docs/superpowers/specs/2026-12-17-mcp-vault-per-account-design.md``.

Two stores answer :meth:`GrantStore.authenticate`:

- :class:`SingleVaultGrants`: the one vault and the ``<agent> <sha256>`` token lines ``--tokens`` has always
  served, every grant with account ``""``.
- :class:`AccountsFile`: a YAML file of accounts (``--accounts`` or ``SCOUT_MCP_ACCOUNTS``), each with its vault,
  inbox clones and token hashes (with optional ``expires`` and ``revoked``). It is re-read whenever the file
  changes, so a revocation applies to the next request, and a file that no longer loads refuses every request
  (``unavailable``) until it does: keeping the old mapping would ignore the revocation. The file must be the server
  user's (or root's) and writable by no one else, and so must its folder.

An account's vault is always a delegate mirror clone, read as the delegate its manifest names and never as more:
a hosted server shows each account only what its owner's Scout pushed for that delegate, whatever the server's own
environment says. Each grant's ``SCOUT_DATA_DIR``, ``SCOUT_READER`` and ``SCOUT_INBOX_DIR`` are the account's own,
never the process's. The server keeps its logs and caches in each vault's state folders (:data:`STATE_DIRS`) and
serves an account only while they are plain folders (``unsafe`` otherwise, :class:`_VaultGuard`). It writes in them
with no link followed (:mod:`scout.kb.hosted`), and serves only clones where git checks out a committed link as a
plain file (:func:`checks_out_links`).

With a ``sign_in`` block, people also sign in with a hosted provider: an account's ``people`` names each by the
provider's issuer and stable subject, and their access token (:mod:`scout.mcp_sign_in`) gives the grant the account's
own tokens give. Who is linked is looked up on every request, so an unlinked person stops at the next one.

An accounts database later only has to implement :class:`GrantStore`.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import os
import stat
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import yaml

from scout import paths
from scout.kb import hosted
from scout.kb.reader import is_delegate_id
from scout.mcp_server import TokenStore, token_hash

if TYPE_CHECKING:
    from scout.mcp_sign_in import SignIn, Verifier

ACCOUNTS_ENV = "SCOUT_MCP_ACCOUNTS"
SCHEMA_VERSION = 1
_ACCOUNT_KEYS = frozenset({"id", "vault", "inboxes", "tokens", "people"})
_TOKEN_KEYS = frozenset({"agent", "sha256", "expires", "revoked"})
_PERSON_KEYS = frozenset({"issuer", "subject", "revoked"})
# A grant's own settings in accounts mode: never taken from the server's environment (:func:`_account_env`).
PER_ACCOUNT_ENV = ("SCOUT_DATA_DIR", "SCOUT_READER", "SCOUT_INBOX_DIR")
# What a refused lookup says, in the server's log only: every one of them gets the same 401, but unavailable (the
# file doesn't load), unsafe (the account's vault can't be written safely) and keys (the sign-in provider's keys can't
# be had) get a 503, and uninvited (signed in, but linked to no account, or no longer) a 403.
REFUSALS = ("missing", "unknown", "expired", "revoked", "unavailable", "unsafe", "keys", "uninvited")
# How many refused people the log remembers, so as to name each once.
REFUSED_KEPT = 256
# A file that didn't load is tried again when it changes, and this often in case what stopped it has passed.
RETRY_S = 10.0
# Where the server writes in a vault it serves: the kb read log, the privacy index, the relate cache, the ledgers.
STATE_DIRS = (".scout-logs", ".scout-cache", ".scout-state")


@dataclass(frozen=True)
class Grant:
    """What one token may read: ``account`` (``""`` in single-vault mode), its ``agent``, the resolved ``vault``,
    the ``env`` its calls read under (single-vault mode: the server's as given; an account: :func:`_account_env`)
    and the agent's ``inbox`` clone when it may propose. ``person`` is the short tag (:func:`person_tag`) of whoever
    signed in, for the logs only; ``""`` for a token."""

    account: str
    agent: str
    vault: Path
    env: Mapping[str, str] = field(compare=False, hash=False)
    inbox: Path | None = None
    person: str = ""

    @property
    def who(self) -> str:
        """The caller as the server's log names it: ``account/agent``, or just the agent in single-vault mode, and
        the ``person`` who signed in."""
        if self.person:
            return f"{self.account}/{self.agent} person={self.person}"
        return f"{self.account}/{self.agent}" if self.account else self.agent


@dataclass(frozen=True)
class Lookup:
    """A token's grant, or why there is none (``refused``, one of :data:`REFUSALS`). ``account`` and ``agent`` name an
    expired, revoked or unsafe token's owner, for the server's log only; ``reason`` says why the store is unavailable
    or the account unsafe. The store logs that reason itself, once each time it changes. ``subject`` is an uninvited
    person's id at the sign-in provider, for the answer they get."""

    grant: Grant | None
    refused: str | None = None
    account: str | None = None
    agent: str | None = None
    reason: str = ""
    subject: str = ""


class GrantStore(Protocol):
    """Where a server's grants come from: today one vault or an accounts file; later an accounts database."""

    def authenticate(self, token: str | None) -> Lookup:
        """The grant ``token`` gives, or why it gives none. Must compare every known token in constant time."""

    def grants(self) -> list[Grant]:
        """One grant per (account, agent) with a token, for the startup report."""

    def sign_in(self) -> SignIn | None:
        """The provider people sign in with, or None when only Scout's own tokens are taken."""


def _account_env(env: Mapping[str, str], vault: Path, reader: str) -> dict[str, str]:
    """An account's env: the server's without its own vault, reader and inbox (:data:`PER_ACCOUNT_ENV`), then the
    account's vault and reader. A process-wide ``SCOUT_INBOX_DIR`` or ``SCOUT_READER`` never reaches an account."""
    out = {k: v for k, v in env.items() if k not in PER_ACCOUNT_ENV}
    out["SCOUT_DATA_DIR"] = str(vault)
    out["SCOUT_READER"] = reader
    return out


class SingleVaultGrants:
    """Today's server: one vault, ``agent -> sha256`` token lines, ``agent -> inbox clone``."""

    def __init__(
        self, vault: Path, tokens: TokenStore, env: Mapping[str, str], inboxes: Mapping[str, Path] | None = None
    ) -> None:
        self.vault = vault
        self.tokens = tokens
        self.env = dict(env)
        self.inboxes = dict(inboxes or {})

    def _grant(self, agent: str) -> Grant:
        # The env is the server's as given: single-vault mode reads exactly as it always has.
        return Grant("", agent, self.vault, self.env, self.inboxes.get(agent))

    def authenticate(self, token: str | None) -> Lookup:
        if not token:
            return Lookup(None, "missing")
        agent = self.tokens.agent_for(token)
        return Lookup(None, "unknown") if agent is None else Lookup(self._grant(agent))

    def grants(self) -> list[Grant]:
        return [self._grant(a) for a in self.tokens.agents]

    def sign_in(self) -> None:
        return None


# ----- the accounts file ------------------------------------------------------------------------------------------


class AccountsError(ValueError):
    """An accounts file that can't be served: it doesn't parse or fails a check."""


@dataclass(frozen=True)
class _Row:
    digest: str
    account: str
    agent: str
    expires: float | None  # epoch seconds
    revoked: bool


@dataclass(frozen=True)
class _Person:
    account: str
    agent: str
    revoked: bool


@dataclass(frozen=True)
class Accounts:
    """A loaded accounts file: one row per token hash and per person, and the grant each (account, agent) gets."""

    rows: tuple[_Row, ...]
    by_agent: Mapping[tuple[str, str], Grant]
    accounts: tuple[str, ...]
    delegates: Mapping[str, str] = field(default_factory=dict)  # account -> its mirror's delegate
    sign_in: SignIn | None = None
    people: Mapping[tuple[str, str], _Person] = field(default_factory=dict)  # (issuer, subject) -> their account

    def lookup(self, token: str, now: float) -> Lookup:
        digest = token_hash(token)
        found: _Row | None = None
        for row in self.rows:  # no early exit: every row is compared
            if hmac.compare_digest(digest, row.digest):
                found = row
        if found is None:
            return Lookup(None, "unknown")
        if found.revoked:
            return Lookup(None, "revoked", found.account, found.agent)
        if found.expires is not None and now >= found.expires:
            return Lookup(None, "expired", found.account, found.agent)
        return Lookup(self.by_agent[(found.account, found.agent)])

    def signed_in(self, issuer: str, subject: str) -> Lookup:
        """The grant of the person the provider ``issuer`` calls ``subject``. Never by email address or name."""
        found = self.people.get((issuer, subject))
        if found is None:
            return Lookup(None, "uninvited", subject=subject)
        if found.revoked:
            return Lookup(None, "uninvited", found.account, found.agent, subject=subject)
        return Lookup(replace(self.by_agent[(found.account, found.agent)], person=person_tag(issuer, subject)))


def person_tag(issuer: str, subject: str) -> str:
    """A short stand-in for a person in the logs: part of a hash, so a row doesn't hold their id at the provider.
    ``mcp check-accounts`` prints whose it is."""
    return hashlib.sha256(f"{issuer}\0{subject}".encode()).hexdigest()[:12]


def _overlap(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _expiry(value: Any, where: str) -> float:
    if isinstance(value, _dt.datetime):  # YAML reads an unquoted timestamp as one
        stamp = value
    elif isinstance(value, str):
        try:
            stamp = _dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            raise AccountsError(f"{where}: expires {value!r} isn't an ISO 8601 time") from None
    else:
        raise AccountsError(f"{where}: expires must be an ISO 8601 time with a zone")
    if stamp.tzinfo is None:
        raise AccountsError(f"{where}: expires {value!s} has no time zone (end it with Z or +HH:MM)")
    return stamp.timestamp()


def _committed_manifest(vault: Path) -> bytes | None:
    """The mirror manifest as HEAD commits it (a plain file, never a link), or None."""
    from scout.delegate_mirror import MANIFEST_PATH
    from scout.kb.git_io import git_bytes

    listed = git_bytes(vault, "ls-tree", "-z", "HEAD", "--", MANIFEST_PATH)
    head, _, _name = listed.stdout.partition(b"\t")
    fields = head.split()
    if listed.returncode != 0 or len(fields) != 3 or fields[0] != b"100644":
        return None
    blob = git_bytes(vault, "cat-file", "blob", fields[2].decode("ascii", "replace"))
    return blob.stdout if blob.returncode == 0 else None


def mirror_delegate(vault: Path) -> str:
    """The delegate the mirror clone at ``vault`` was built for, from the manifest HEAD commits, which the working
    tree must match. ``ValueError`` when ``vault`` isn't a delegate mirror: an account serves the filtered mirror its
    owner's Scout pushes, never a whole vault, and an uncommitted manifest is no mirror's."""
    from scout.delegate_mirror import MANIFEST_PATH

    try:  # its own repository: else git would search the folders above it, and a pull would go unseen
        own = stat.S_ISDIR(os.lstat(vault / ".git").st_mode)
    except OSError:
        own = False
    if not own:
        raise ValueError(
            "its vault isn't a clone of its own (.git isn't a folder: a worktree, a separate git dir or no "
            "repository); an account serves the filtered mirror its owner's Scout pushes, never a whole vault"
        )
    committed = _committed_manifest(vault)
    if committed is None:
        raise ValueError(
            f"its vault isn't a delegate mirror (HEAD commits no {MANIFEST_PATH}); an account serves the filtered "
            "mirror its owner's Scout pushes, never a whole vault"
        )
    try:
        here = (vault / MANIFEST_PATH).read_bytes()
    except OSError:
        here = None
    if here != committed:
        raise ValueError(f"its {MANIFEST_PATH} isn't the one HEAD commits")
    try:
        doc = json.loads(committed)
    except ValueError:
        doc = None
    if not isinstance(doc, dict) or doc.get("generator") != "scoutctl delegate sync":
        raise ValueError(f"{MANIFEST_PATH} isn't a delegate mirror's manifest")
    delegate = doc.get("delegate")
    if not isinstance(delegate, str) or not is_delegate_id(delegate):
        raise ValueError(f"{MANIFEST_PATH} names no valid delegate")
    return delegate


def checks_out_links(vault: Path) -> bool:
    """Whether git may check out a committed symlink in the clone at ``vault`` as a link: true unless its
    ``core.symlinks`` is false, which makes every one a plain file holding the link's text."""
    from scout.kb.git_io import git_bytes

    asked = git_bytes(vault, "config", "--bool", "core.symlinks")
    return asked.returncode != 0 or asked.stdout.strip() != b"false"


def state_problem(vault: Path) -> str | None:
    """Why the server mustn't write in ``vault``'s state folders, or None. Each of :data:`STATE_DIRS` that exists
    must be a real folder holding no symlink at any depth, as the server's log, cache and index writes expect."""
    for name in STATE_DIRS:
        top = vault / name
        try:
            mode = os.lstat(top).st_mode
        except FileNotFoundError:
            continue
        except OSError as e:
            return f"{name} can't be checked ({e.strerror or e})"
        if not stat.S_ISDIR(mode):
            return f"{name} is {'a symlink' if stat.S_ISLNK(mode) else 'not a folder'}"
        todo = [top]
        while todo:
            here = todo.pop()
            try:
                with os.scandir(here) as entries:
                    for entry in entries:
                        if entry.is_symlink():
                            return f"{Path(entry.path).relative_to(vault)} is a symlink"
                        if entry.is_dir(follow_symlinks=False):
                            todo.append(Path(entry.path))
            except OSError as e:
                return f"{here.relative_to(vault)} can't be checked ({e.strerror or e})"
    return None


_Sig = tuple[object, ...]


def _lstat_sig(path: Path) -> tuple[int, int, int, int] | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns)


class _VaultGuard:
    """Whether an account's vault may be served now: :func:`state_problem`, and its mirror still the delegate's it
    was loaded as. Checked on every request, cheaply: the walk runs again only when a state folder or the clone's
    git index or HEAD changed (a pull or checkout rewrites them), as only git brings its owner's files in."""

    def __init__(self, vault: Path, delegate: str) -> None:
        self.vault = vault
        self.delegate = delegate
        self._lock = threading.Lock()
        self._sig: _Sig | None = None
        self._problem: str | None = None

    def _signature(self) -> _Sig:
        git = self.vault / ".git"
        return tuple(_lstat_sig(p) for p in (*(self.vault / n for n in STATE_DIRS), git / "index", git / "HEAD"))

    def problem(self) -> str | None:
        """Why the vault can't be served now, or None. Only a pass is kept: a refusal is checked again on every
        request, as a pull writes the tree and index before it moves the branch ref, which no key here sees."""
        with self._lock:
            sig = self._signature()
            if sig != self._sig or self._problem is not None:
                self._sig, self._problem = sig, self._check()
            return self._problem

    def _check(self) -> str | None:
        unsafe = state_problem(self.vault)
        if unsafe is not None:
            return unsafe
        try:
            now = mirror_delegate(self.vault)
        except ValueError as e:
            return str(e)
        return None if now == self.delegate else f"its vault is now {now}'s mirror, not {self.delegate}'s"


def _parse_people(listed: Any, where: str, sign_in: SignIn | None) -> Iterator[tuple[tuple[str, str], bool]]:
    """An account's ``people``: each one's (issuer, subject), and whether the link is revoked."""
    if sign_in is None:
        raise AccountsError(f"{where}: people need `sign_in` at the top of the file")
    from scout.mcp_sign_in import is_subject

    if not isinstance(listed, list):
        raise AccountsError(f"{where}: people must be a list")
    for n, row in enumerate(listed, 1):
        at = f"{where} person {n}"
        if not isinstance(row, dict):
            raise AccountsError(f"{at}: expected a mapping")
        unknown = sorted(str(k) for k in set(row) - _PERSON_KEYS)
        if unknown:
            raise AccountsError(f"{at}: unknown {', '.join(unknown)}")
        if row.get("issuer") != sign_in.issuer:  # an id means nothing at another provider, or could be someone else's
            raise AccountsError(f"{at}: issuer must be sign_in's, {sign_in.issuer}")
        subject = row.get("subject")
        if not is_subject(subject):
            raise AccountsError(f"{at}: subject must be the provider's id for them, in quotes, with no spaces")
        revoked = row.get("revoked", False)
        if not isinstance(revoked, bool):
            raise AccountsError(f"{at}: revoked must be true or false")
        yield (sign_in.issuer, subject), revoked


def parse_accounts(text: str, source: str, env: Mapping[str, str]) -> Accounts:
    """Load and check an accounts file's ``text`` (spec: "The accounts file"). ``AccountsError`` on any problem."""
    from scout.delegate_inbox import inbox_clone
    from scout.repo_sync import RepoSyncError

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise AccountsError(f"{source} isn't YAML: {e}") from e
    except RecursionError:
        raise AccountsError(f"{source} is nested too deeply") from None
    except (ValueError, OverflowError) as e:  # a date or number YAML recognises and Python can't hold
        raise AccountsError(f"{source} holds a date or number that doesn't exist ({e}); is it missing quotes?") from e
    if not isinstance(raw, dict) or set(raw) - {"schema_version", "accounts", "sign_in"}:
        raise AccountsError(f"{source}: expected `schema_version` and `accounts` only (and `sign_in`, to sign in)")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise AccountsError(f"{source}: schema_version must be {SCHEMA_VERSION}")
    listed = raw.get("accounts")
    if not isinstance(listed, list) or not listed:
        raise AccountsError(f"{source} lists no accounts")
    sign_in: SignIn | None = None
    if "sign_in" in raw:  # only then is anything of it loaded
        from scout.mcp_sign_in import SignInError, parse_sign_in

        try:
            sign_in = parse_sign_in(raw["sign_in"], source)
        except SignInError as e:
            raise AccountsError(str(e)) from None

    rows: list[_Row] = []
    grants: dict[tuple[str, str], Grant] = {}
    vaults: dict[str, Path] = {}
    delegates: dict[str, str] = {}
    clones: dict[Path, str] = {}
    seen: set[str] = set()
    people: dict[tuple[str, str], _Person] = {}
    for n, entry in enumerate(listed, 1):
        where = f"{source} account {n}"
        if not isinstance(entry, dict):
            raise AccountsError(f"{where}: expected a mapping")
        unknown = sorted(str(k) for k in set(entry) - _ACCOUNT_KEYS)
        if unknown:
            raise AccountsError(f"{where}: unknown {', '.join(unknown)}")
        account = entry.get("id")
        if not isinstance(account, str) or not is_delegate_id(account):
            raise AccountsError(f"{where}: id must be lower-case letters, digits and hyphens, at most 40")
        where = f"{source} account {account}"
        if account in vaults:
            raise AccountsError(f"{where} is listed twice")
        folder = entry.get("vault")
        if not isinstance(folder, str) or "\0" in folder or not Path(folder).is_absolute():
            raise AccountsError(f"{where}: vault must be an absolute path")
        try:
            vault = Path(folder).resolve(strict=True)
        except (OSError, RuntimeError):
            raise AccountsError(f"{where}: no folder at {folder}") from None
        if not vault.is_dir() or not (vault / paths.VAULT_MARKER).is_file():
            raise AccountsError(f"{where}: {folder} isn't a Scout vault (no {paths.VAULT_MARKER})")
        for other, theirs in vaults.items():
            if _overlap(vault, theirs):
                raise AccountsError(f"{where}: its vault and account {other}'s are the same folder or nest")
        vaults[account] = vault
        unsafe = state_problem(vault)  # before the manifest is read: it lives in one of them
        if unsafe is not None:
            raise AccountsError(f"{where}: {unsafe}; the server writes its logs and caches there")
        try:
            delegate = mirror_delegate(vault)
        except ValueError as e:
            raise AccountsError(f"{where}: {e}") from None
        if checks_out_links(vault):
            raise AccountsError(
                f"{where}: git may check out links in its vault (core.symlinks isn't false); clone it with "
                "`git clone -c core.symlinks=false`, or see docs/mcp-server.md for a clone you already have"
            )
        delegates[account] = delegate
        reader = f"delegate:{delegate}"  # the mirror's own delegate, never more

        tokens = entry.get("tokens") or []
        if not isinstance(tokens, list):
            raise AccountsError(f"{where}: tokens must be a list")
        agents: set[str] = set()
        for t, row in enumerate(tokens, 1):
            at = f"{where} token {t}"
            if not isinstance(row, dict):
                raise AccountsError(f"{at}: expected a mapping")
            unknown = sorted(str(k) for k in set(row) - _TOKEN_KEYS)
            if unknown:
                raise AccountsError(f"{at}: unknown {', '.join(unknown)}")
            agent = row.get("agent")
            if not isinstance(agent, str) or not is_delegate_id(agent):
                raise AccountsError(f"{at}: agent must be an agent id (lower-case letters, digits, hyphens)")
            if agent != delegate:  # a mirror holds one delegate's view: any other agent would read it as that one
                raise AccountsError(
                    f"{at}: a token for {agent}, but this account's vault is {delegate}'s mirror; a mirror serves "
                    "only the delegate it was built for"
                )
            digest = row.get("sha256")
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise AccountsError(f"{at}: sha256 must be 64 lower-case hex digits (`scoutctl mcp token` prints it)")
            if digest in seen:  # one token, one vault: never two accounts, never two agents
                raise AccountsError(f"{at}: that hash is listed twice in the file")
            seen.add(digest)
            revoked = row.get("revoked", False)
            if not isinstance(revoked, bool):
                raise AccountsError(f"{at}: revoked must be true or false")
            expires = _expiry(row["expires"], at) if "expires" in row else None
            rows.append(_Row(digest, account, agent, expires, revoked))
            agents.add(agent)

        if "people" in entry:
            for who, revoked in _parse_people(entry["people"], where, sign_in):
                if who in people:  # one person, one vault
                    raise AccountsError(f"{where}: a person is linked twice in the file")
                people[who] = _Person(account, delegate, revoked)
                agents.add(delegate)  # they read as the mirror's own delegate, as its tokens do

        inboxes = entry.get("inboxes") or {}
        if not isinstance(inboxes, dict):
            raise AccountsError(f"{where}: inboxes must map an agent to its inbox clone")
        given: dict[str, Path] = {}
        for agent, clone_dir in inboxes.items():
            if agent not in agents:
                raise AccountsError(f"{where}: inbox for {agent!r}, which has no token in this account")
            if not isinstance(clone_dir, str) or "\0" in clone_dir or not Path(clone_dir).is_absolute():
                raise AccountsError(f"{where}: {agent}'s inbox must be an absolute path")
            try:
                clone = inbox_clone(Path(clone_dir), {"SCOUT_DATA_DIR": str(vault)})
            except RepoSyncError as e:
                raise AccountsError(f"{where}: {agent}'s inbox: {str(e.message).removeprefix('refused: ')}") from e
            if clone in clones:
                raise AccountsError(f"{where}: {agent}'s inbox is {clones[clone]}'s too; give each its own")
            clones[clone] = f"{account}/{agent}"
            given[agent] = clone
        env_for = _account_env(env, vault, reader)
        for agent in sorted(agents):
            grants[(account, agent)] = Grant(account, agent, vault, env_for, given.get(agent))

    for clone, owner in clones.items():  # a clone inside any vault, or a vault inside a clone, is refused
        for account, vault in vaults.items():
            if _overlap(clone, vault):
                raise AccountsError(f"{source}: {owner}'s inbox and account {account}'s vault are inside one another")
    for vault in vaults.values():  # from here on, the engine's writers follow no link in their state folders
        hosted.add(vault)
    return Accounts(tuple(rows), grants, tuple(vaults), delegates, sign_in, people)


_Stat = tuple[int, int, int, int]


def _stat(path: Path) -> _Stat | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def file_problem(path: Path) -> str | None:
    """Why the accounts file at ``path`` mustn't be trusted, or None: it, or its folder (both, when ``path`` is a
    symlink: the link's and its target's), belongs to someone other than the server's user (or root), or someone
    else may write it. The server re-reads it on every change, so
    whoever can write it can give any token any vault."""
    me = os.geteuid()
    folders = dict.fromkeys((path.absolute().parent, path.resolve().parent))  # a link's folder, and its target's
    for what, at in (("the accounts file", path), *(("its folder", f) for f in folders)):
        try:
            st = os.stat(at)
        except OSError:
            return None  # a missing file is the loader's to report
        if st.st_uid not in (me, 0):
            return f"{what} {at} belongs to uid {st.st_uid}, not this server's user"
        if st.st_mode & 0o022:
            return f"{what} {at} is writable by its group or everyone (chmod go-w)"
    return None


class AccountsFile:
    """The accounts file at ``path``, re-read whenever its ``stat`` changes. Construction raises
    ``AccountsError`` when it doesn't load. While a changed file doesn't load, every lookup is ``unavailable``; it is
    tried again when it changes, and every :data:`RETRY_S`.

    ``check_owner`` (on in a server) refuses a file :func:`file_problem` finds fault with; ``mcp check-accounts``
    only warns, as whoever checks a file may not be the user who serves it. ``on_new`` hears of the grants a reload
    adds (a new account, agent or vault), outside the lock, for the startup report and the version handshake.
    ``fetch_keys`` and ``ticks`` stand in for the sign-in provider's key address and the monotonic clock in tests.
    """

    def __init__(
        self,
        path: Path,
        env: Mapping[str, str],
        *,
        clock: Callable[[], float] = time.time,
        log: Callable[[str], None] | None = None,
        check_owner: bool = True,
        on_new: Callable[[list[Grant]], None] | None = None,
        fetch_keys: Callable[[str], bytes] | None = None,
        ticks: Callable[[], float] = time.monotonic,
    ) -> None:
        self.path = path
        self.env = dict(env)
        self.clock = clock
        self.log = log
        self.check_owner = check_owner
        self.on_new = on_new
        self.fetch_keys = fetch_keys
        self.ticks = ticks
        self._lock = threading.Lock()
        self._stat = _stat(path)
        self._accounts: Accounts | None = self._load()
        self._broken = ""
        self._retry_at = 0.0
        self._guards: dict[str, _VaultGuard] = {}
        self._unsafe: dict[str, str] = {}  # account -> the problem last logged for it
        self._sign_in = self._accounts.sign_in
        self._verifier: Verifier | None = None
        self._turned_away: dict[str, str | None] = {}  # uninvited subject -> the account it was revoked from

    def _load(self) -> Accounts:
        """The file as it is now, or ``AccountsError`` with what is wrong with it."""
        try:
            return self._read()
        except AccountsError:
            raise
        except Exception as e:
            raise AccountsError(f"{self.path} can't be loaded ({type(e).__name__})") from e

    def _read(self) -> Accounts:
        if self.check_owner:
            problem = file_problem(self.path)
            if problem is not None:
                raise AccountsError(f"{problem}: whoever can change it can give any token any vault")
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError as e:
            raise AccountsError(f"can't read {self.path}: {e.strerror or e}") from e
        except UnicodeDecodeError:
            raise AccountsError(f"{self.path} isn't UTF-8 text") from None
        return parse_accounts(text, str(self.path), self.env)

    def _current(self) -> Accounts | None:
        fresh: list[Grant] = []
        with self._lock:
            now = _stat(self.path)
            if now != self._stat or (self._accounts is None and self.ticks() >= self._retry_at):
                before, said = self._accounts, self._broken
                # unavailable until the file has loaded
                self._stat, self._accounts, self._broken = now, None, "it didn't finish loading"
                self._retry_at = self.ticks() + RETRY_S
                try:
                    loaded = self._load()
                except AccountsError as e:
                    self._broken = str(e)
                    if self._broken != said:
                        self._say(f"accounts file no longer loads, so every request is refused until it does: {e}")
                else:
                    self._accounts, self._broken, self._sign_in = loaded, "", loaded.sign_in
                    old = set() if before is None else {(g.account, g.agent, g.vault) for g in before.by_agent.values()}
                    fresh = [
                        loaded.by_agent[k]
                        for k in sorted(loaded.by_agent)
                        if (k[0], k[1], loaded.by_agent[k].vault) not in old
                    ]
                    self._say(f"accounts reloaded: {len(loaded.accounts)} accounts")
            accounts = self._accounts
        if fresh and self.on_new is not None:
            self.on_new(fresh)
        return accounts

    def _say(self, line: str) -> None:
        if self.log is not None:
            self.log(line)

    def _guard(self, accounts: Accounts, grant: Grant) -> str | None:
        """Why ``grant``'s account can't be served right now (:class:`_VaultGuard`), logged once each time it
        changes."""
        delegate = accounts.delegates.get(grant.account, grant.agent)
        with self._lock:
            guard = self._guards.get(grant.account)
            if guard is None or (guard.vault, guard.delegate) != (grant.vault, delegate):
                guard = self._guards[grant.account] = _VaultGuard(grant.vault, delegate)
        problem = guard.problem()
        with self._lock:
            if self._unsafe.get(grant.account) != problem:
                if problem is None:
                    self._unsafe.pop(grant.account, None)
                    self._say(f"account {grant.account} is served again")
                else:
                    self._unsafe[grant.account] = problem
                    self._say(f"account {grant.account} is refused until its vault is fixed: {problem}")
        return problem

    def authenticate(self, token: str | None) -> Lookup:
        accounts = self._current()
        if accounts is None:
            return Lookup(None, "unavailable", reason=self._broken)
        if not token:
            return Lookup(None, "missing")
        found = accounts.lookup(token, self.clock())
        sign_in = accounts.sign_in
        if found.refused == "unknown" and sign_in is not None:
            from scout.mcp_sign_in import KeysUnavailable

            try:
                person = self._verifier_for(sign_in).person(token)
            except KeysUnavailable:
                return Lookup(None, "keys")
            if person is None:
                return found
            accounts = self._current()  # again: checking may have waited for keys, and a link removed since is gone
            if accounts is None:
                return Lookup(None, "unavailable", reason=self._broken)
            if accounts.sign_in != sign_in:  # checked for a provider or an address that no longer holds
                return found
            found = accounts.signed_in(*person)
            self._note_person(person[1], found)
        if found.grant is None:
            return found
        problem = self._guard(accounts, found.grant)
        if problem is not None:
            return Lookup(None, "unsafe", found.grant.account, found.grant.agent, reason=problem)
        return found

    def _verifier_for(self, sign_in: SignIn) -> Verifier:
        """The provider's verifier, with the keys it holds: a new one only when ``sign_in`` changed."""
        from scout import mcp_sign_in as si

        with self._lock:
            if self._verifier is None or self._verifier.sign_in != sign_in:
                fetch = self.fetch_keys or si.fetch_keys
                self._verifier = si.Verifier(sign_in, fetch=fetch, clock=self.clock, ticks=self.ticks, log=self._say)
            return self._verifier

    def _note_person(self, subject: str, found: Lookup) -> None:
        """Log a person turned away, once until that changes: the operator needs their id to link them."""
        with self._lock:
            if found.grant is not None:
                self._turned_away.pop(subject, None)
                return
            if self._turned_away.get(subject, "") == found.account:
                return
            if len(self._turned_away) >= REFUSED_KEPT:
                self._turned_away.clear()
            self._turned_away[subject] = found.account
        why = f"is revoked ({found.account}/{found.agent})" if found.account else "isn't linked to an account"
        self._say(f"sign-in refused: subject {subject} {why}")

    def sign_in(self) -> SignIn | None:
        """The provider in the file, or in the last one that loaded: who signs in where hasn't changed when a new
        file is broken, and no one gets in until it is fixed."""
        self._current()
        return self._sign_in

    def people(self) -> list[tuple[str, str, str, bool]]:
        """Everyone the file links: their account, their tag in the logs, their subject, and whether it is revoked."""
        accounts = self._current()
        rows = {} if accounts is None else accounts.people
        return [(p.account, person_tag(*who), who[1], p.revoked) for who, p in rows.items()]

    def grants(self) -> list[Grant]:
        accounts = self._current()
        if accounts is None:
            return []
        return [accounts.by_agent[k] for k in sorted(accounts.by_agent)]


def accounts_path(given: Path | None, env: Mapping[str, str]) -> Path | None:
    """``--accounts``, else ``SCOUT_MCP_ACCOUNTS``, else None (single-vault mode)."""
    if given is not None:
        return given
    value = env.get(ACCOUNTS_ENV, "").strip()
    return Path(value) if value else None


__all__ = [
    "ACCOUNTS_ENV",
    "PER_ACCOUNT_ENV",
    "Accounts",
    "AccountsError",
    "AccountsFile",
    "Grant",
    "GrantStore",
    "Lookup",
    "SingleVaultGrants",
    "STATE_DIRS",
    "accounts_path",
    "checks_out_links",
    "file_problem",
    "mirror_delegate",
    "parse_accounts",
    "state_problem",
]
