"""Which vault, and which reader scope, a ``scoutctl mcp serve`` request reads: one grant per token.

A token resolves to a :class:`Grant`: one account, so one vault, one agent and the environment its calls read
under. :class:`scout.mcp_server.ScoutMCP` takes everything a call needs from the grant, never from the process,
so one server can serve many vaults and no request reaches another account's notes. Design:
``docs/superpowers/specs/2026-12-17-mcp-vault-per-account-design.md``.

Two stores answer :meth:`GrantStore.authenticate`:

- :class:`SingleVaultGrants`: the one vault and the ``<agent> <sha256>`` token lines ``--tokens`` has always
  served, every grant with account ``""``.
- :class:`AccountsFile`: a YAML file of accounts (``--accounts`` or ``SCOUT_MCP_ACCOUNTS``), each with its vault, an
  optional reader cap, inbox clones and token hashes (with optional ``expires`` and ``revoked``). It is re-read
  whenever the file changes, so a revocation applies to the next request, and a file that no longer loads refuses
  every request (``unavailable``) until it does: keeping the old mapping would ignore the revocation.

An account's vault is always a delegate mirror clone, read as the delegate its manifest names and never as more:
a hosted server shows each account only what its owner's Scout pushed for that delegate, whatever the server's own
environment says. Each grant's ``SCOUT_DATA_DIR``, ``SCOUT_READER`` and ``SCOUT_INBOX_DIR`` are the account's own,
never the process's.

An accounts database or an OAuth sign-in later only has to implement :class:`GrantStore`.
"""

from __future__ import annotations

import datetime as _dt
import hmac
import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import yaml

from scout import paths
from scout.kb.reader import is_delegate_id
from scout.mcp_server import TokenStore, token_hash

ACCOUNTS_ENV = "SCOUT_MCP_ACCOUNTS"
SCHEMA_VERSION = 1
_ACCOUNT_KEYS = frozenset({"id", "vault", "reader", "inboxes", "tokens"})
_TOKEN_KEYS = frozenset({"agent", "sha256", "expires", "revoked"})
# A grant's own settings in accounts mode: never taken from the server's environment (:func:`_account_env`).
PER_ACCOUNT_ENV = ("SCOUT_DATA_DIR", "SCOUT_READER", "SCOUT_INBOX_DIR")
# What a refused lookup says, in the server's log only: every one of them gets the same 401 (but unavailable: 503).
REFUSALS = ("missing", "unknown", "expired", "revoked", "unavailable")


@dataclass(frozen=True)
class Grant:
    """What one token may read: ``account`` (``""`` in single-vault mode), its ``agent``, the resolved ``vault``,
    the ``env`` its calls read under (single-vault mode: the server's as given; an account: :func:`_account_env`)
    and the agent's ``inbox`` clone when it may propose."""

    account: str
    agent: str
    vault: Path
    env: Mapping[str, str] = field(compare=False, hash=False)
    inbox: Path | None = None

    @property
    def who(self) -> str:
        """The caller as the server's log names it: ``account/agent``, or just the agent in single-vault mode."""
        return f"{self.account}/{self.agent}" if self.account else self.agent


@dataclass(frozen=True)
class Lookup:
    """A token's grant, or why there is none (``refused``, one of :data:`REFUSALS`). ``account`` and ``agent`` name an
    expired or revoked token's owner, for the server's log only; ``reason`` says why the store is unavailable."""

    grant: Grant | None
    refused: str | None = None
    account: str | None = None
    agent: str | None = None
    reason: str = ""


class GrantStore(Protocol):
    """Where a server's grants come from: today one vault or an accounts file; later an accounts database."""

    def authenticate(self, token: str | None) -> Lookup:
        """The grant ``token`` gives, or why it gives none. Must compare every known token in constant time."""

    def grants(self) -> list[Grant]:
        """One grant per (account, agent) with a token, for the startup report."""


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
class Accounts:
    """A loaded accounts file: one row per token hash, and the grant each (account, agent) gets."""

    rows: tuple[_Row, ...]
    by_agent: Mapping[tuple[str, str], Grant]
    accounts: tuple[str, ...]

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


def _mirror_delegate(vault: Path, where: str) -> str:
    """The delegate the mirror clone at ``vault`` was built for, from its manifest. ``AccountsError`` when ``vault``
    isn't a delegate mirror: an account serves the filtered mirror its owner's Scout pushes, never a whole vault."""
    import json

    from scout.delegate_mirror import MANIFEST_PATH

    try:
        doc = json.loads((vault / MANIFEST_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise AccountsError(
            f"{where}: its vault isn't a delegate mirror ({MANIFEST_PATH} can't be read); an account serves the "
            "filtered mirror its owner's Scout pushes, never a whole vault"
        ) from e
    if not isinstance(doc, dict) or doc.get("generator") != "scoutctl delegate sync":
        raise AccountsError(f"{where}: {MANIFEST_PATH} isn't a delegate mirror's manifest")
    delegate = doc.get("delegate")
    if not isinstance(delegate, str) or not is_delegate_id(delegate):
        raise AccountsError(f"{where}: {MANIFEST_PATH} names no valid delegate")
    return delegate


def _reader_cap(value: Any, env: Mapping[str, str], where: str) -> str:
    import typer

    from scout.kb.reader import resolve_reader

    if not isinstance(value, str) or not value.strip():
        raise AccountsError(f"{where}: reader must be a reader such as elsewhere or delegate:<id>")
    try:
        return resolve_reader(value.strip(), env)
    except typer.BadParameter as e:
        raise AccountsError(f"{where}: reader {value!r}: {e.message}") from e


def parse_accounts(text: str, source: str, env: Mapping[str, str]) -> Accounts:
    """Load and check an accounts file's ``text`` (spec: "The accounts file"). ``AccountsError`` on any problem."""
    from scout.delegate_inbox import inbox_clone
    from scout.repo_sync import RepoSyncError

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise AccountsError(f"{source} isn't YAML: {e}") from e
    if not isinstance(raw, dict) or set(raw) - {"schema_version", "accounts"}:
        raise AccountsError(f"{source}: expected `schema_version` and `accounts` only")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise AccountsError(f"{source}: schema_version must be {SCHEMA_VERSION}")
    listed = raw.get("accounts")
    if not isinstance(listed, list) or not listed:
        raise AccountsError(f"{source} lists no accounts")

    rows: list[_Row] = []
    grants: dict[tuple[str, str], Grant] = {}
    vaults: dict[str, Path] = {}
    clones: dict[Path, str] = {}
    seen: set[str] = set()
    for n, entry in enumerate(listed, 1):
        where = f"{source} account {n}"
        if not isinstance(entry, dict):
            raise AccountsError(f"{where}: expected a mapping")
        unknown = sorted(set(entry) - _ACCOUNT_KEYS)
        if unknown:
            raise AccountsError(f"{where}: unknown {', '.join(unknown)}")
        account = entry.get("id")
        if not isinstance(account, str) or not is_delegate_id(account):
            raise AccountsError(f"{where}: id must be lower-case letters, digits and hyphens, at most 40")
        where = f"{source} account {account}"
        if account in vaults:
            raise AccountsError(f"{where} is listed twice")
        folder = entry.get("vault")
        if not isinstance(folder, str) or not Path(folder).is_absolute():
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
        delegate = _mirror_delegate(vault, where)
        reader = f"delegate:{delegate}"  # the mirror's own delegate: an account's `reader` may only narrow it
        if "reader" in entry:
            reader = _reader_cap(entry["reader"], {"SCOUT_READER": reader}, where)

        tokens = entry.get("tokens") or []
        if not isinstance(tokens, list):
            raise AccountsError(f"{where}: tokens must be a list")
        agents: set[str] = set()
        for t, row in enumerate(tokens, 1):
            at = f"{where} token {t}"
            if not isinstance(row, dict):
                raise AccountsError(f"{at}: expected a mapping")
            unknown = sorted(set(row) - _TOKEN_KEYS)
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

        inboxes = entry.get("inboxes") or {}
        if not isinstance(inboxes, dict):
            raise AccountsError(f"{where}: inboxes must map an agent to its inbox clone")
        given: dict[str, Path] = {}
        for agent, clone_dir in inboxes.items():
            if agent not in agents:
                raise AccountsError(f"{where}: inbox for {agent!r}, which has no token in this account")
            if not isinstance(clone_dir, str) or not Path(clone_dir).is_absolute():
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
    return Accounts(tuple(rows), grants, tuple(vaults))


_Stat = tuple[int, int, int, int]


def _stat(path: Path) -> _Stat | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


class AccountsFile:
    """The accounts file at ``path``, re-read whenever its ``stat`` changes. Construction raises
    ``AccountsError`` when it doesn't load; a later reload that fails makes every lookup ``unavailable``."""

    def __init__(
        self,
        path: Path,
        env: Mapping[str, str],
        *,
        clock: Callable[[], float] = time.time,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.path = path
        self.env = dict(env)
        self.clock = clock
        self.log = log
        self._lock = threading.Lock()
        self._stat = _stat(path)
        self._accounts: Accounts | None = self._load()
        self._broken = ""

    def _load(self) -> Accounts:
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError as e:
            raise AccountsError(f"can't read {self.path}: {e.strerror or e}") from e
        return parse_accounts(text, str(self.path), self.env)

    def _current(self) -> Accounts | None:
        with self._lock:
            now = _stat(self.path)
            if now != self._stat:
                self._stat = now
                try:
                    self._accounts, self._broken = self._load(), ""
                    self._say(f"accounts reloaded: {len(self._accounts.accounts)} accounts")
                except AccountsError as e:
                    self._accounts, self._broken = None, str(e)
                    self._say(f"accounts file no longer loads, so every request is refused until it does: {e}")
            return self._accounts

    def _say(self, line: str) -> None:
        if self.log is not None:
            self.log(line)

    def authenticate(self, token: str | None) -> Lookup:
        accounts = self._current()
        if accounts is None:
            return Lookup(None, "unavailable", reason=self._broken)
        if not token:
            return Lookup(None, "missing")
        return accounts.lookup(token, self.clock())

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
    "accounts_path",
    "parse_accounts",
]
