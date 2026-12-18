"""Who a ``scoutctl mcp serve`` request is for: the account (whose vault) and the agent (which view of it).

Today's server serves one owner's vault (:class:`LocalAccounts`, the default, unchanged). Hosted Scout serves many
owners from one process, each from a vault of their own (:class:`HostedAccounts`, ``--accounts <dir>``). The
account a request reads comes from its credential alone, resolved on every request by an
:class:`AccountResolver`, never from a header, a path segment or an argument the client chooses. A future sign-in
layer (OAuth: a verified token's subject mapped to an account) is one more resolver; nothing in the server
changes for it.

What keeps accounts apart:

- each account's vault is its own folder, resolved once at start and checked again on every request, so a
  symlink swapped under a running server can't point one account at another's files
  (:meth:`Account.check`);
- no two accounts' vaults or inbox clones overlap (one inside another, or one folder under two names);
- a token's hash belongs to one account only: the same hash under two accounts refuses to start, since it
  couldn't say whose vault the request reads;
- every per-call structure the server keeps (answers kept for a retry, calls in flight, the inbox clone locks)
  is keyed by the account as well as the agent (:mod:`scout.mcp_server`);
- each account gets its own environment (``SCOUT_DATA_DIR`` its vault, ``SCOUT_READER`` the delegate its mirror
  was built for), never the process's.

A hosted accounts folder holds one folder per account, named by its id::

    <dir>/<account>/vault/            the account's vault: a delegate mirror clone (it holds the mirror manifest)
    <dir>/<account>/tokens            ``<agent> <sha256>`` lines, as ``--tokens`` takes (``scoutctl mcp token``)
    <dir>/<account>/inboxes/<agent>/  optional: that agent's inbox clone, so it may propose (``--inbox``)

Nothing here writes a vault; the folder is read once, when the server starts.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from scout.kb.reader import is_delegate_id

# The account a server started with --repo serves: there is only one, and it is the owner's.
LOCAL_ACCOUNT = "local"
ACCOUNT_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}", re.ASCII)
VAULT_DIR = "vault"
TOKENS_FILE = "tokens"
INBOXES_DIR = "inboxes"
# The mirror manifest (scout.delegate_mirror.MANIFEST_PATH): which delegate a mirror was built for.
MIRROR_MANIFEST = ".scout-state/delegate-mirror.json"
# Variables an account's environment never inherits from the process: each account sets its own.
_PER_ACCOUNT_ENV = ("SCOUT_DATA_DIR", "SCOUT_READER", "SCOUT_INBOX_DIR")


class AccountError(ValueError):
    """An accounts folder, or one account in it, that can't be served safely."""


def is_account_id(value: str) -> bool:
    return value.isascii() and ACCOUNT_ID_RE.fullmatch(value) is not None


@dataclass
class Account:
    """One vault and what may read it: the agents whose tokens belong to it and their inbox clones."""

    id: str
    vault: Path
    env: Mapping[str, str]
    inboxes: Mapping[str, Path] = field(default_factory=dict)
    # The agents whose tokens belong to this account.
    agents: frozenset[str] = frozenset()
    # The vault's real path when the server started: every request checks it still is (check()), unless
    # ``guarded`` is off (the local server, which has only one vault to reach).
    real: str = ""
    guarded: bool = True
    # One writer per inbox clone (a push rebases it), keyed by agent within this account only.
    clone_locks: dict[str, threading.Lock] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.real = self.real or os.path.realpath(self.vault)
        self.clone_locks = {a: threading.Lock() for a in self.inboxes}

    def check(self) -> bool:
        """Whether the vault is still the folder it was when the server started (no symlink swapped in)."""
        if not self.guarded:
            return True
        return os.path.realpath(self.vault) == self.real and os.path.isdir(self.real)


@dataclass(frozen=True)
class Principal:
    """Who a request is: the account whose vault it reads, and the agent (whose view of that vault)."""

    account: Account
    agent: str


class AccountResolver(Protocol):
    """Finds the account and agent a request's credential belongs to; ``None`` when it belongs to none.

    ``authorization`` is the request's ``Authorization`` header, ``path_token`` the token sent as the URL's last
    part (a client that can't set a header). A resolver may look at nothing else the client sends.
    """

    def resolve(self, authorization: str | None, path_token: str | None) -> Principal | None: ...

    @property
    def accounts(self) -> tuple[Account, ...]: ...


def bearer(authorization: str | None, path_token: str | None) -> str | None:
    """The token a request carries: the URL's, else ``Authorization: Bearer <token>``'s, else None."""
    if path_token is not None:
        return path_token
    if authorization is None:
        return None
    scheme, _, token = authorization.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else None


class _TokenStoreLike(Protocol):
    @property
    def rows(self) -> tuple[tuple[str, str], ...]: ...

    def agent_for(self, token: str | None) -> str | None: ...


class LocalAccounts:
    """Today's server: one vault, one token store. Every valid token reads :data:`LOCAL_ACCOUNT`."""

    def __init__(self, vault: Path, tokens: _TokenStoreLike, env: Mapping[str, str], inboxes: Mapping[str, Path]):
        self.tokens = tokens
        # The process's environment as it is: a local server reads as whatever its environment pins.
        self.account = Account(
            LOCAL_ACCOUNT,
            vault,
            dict(env),
            dict(inboxes),
            agents=frozenset(a for a, _ in tokens.rows),
            real=str(vault),
            guarded=False,
        )

    @property
    def accounts(self) -> tuple[Account, ...]:
        return (self.account,)

    def resolve(self, authorization: str | None, path_token: str | None) -> Principal | None:
        agent = self.tokens.agent_for(bearer(authorization, path_token))
        return None if agent is None else Principal(self.account, agent)


class HostedAccounts:
    """Many owners from one server: an account per folder under ``root`` (module docstring).

    A token is found by its hash across every account (each row is compared, as :class:`TokenStore` does); its
    account is the one whose ``tokens`` file lists it. Raises :class:`AccountError` for anything that would let
    one account's request reach another's vault.
    """

    def __init__(self, root: Path, env: Mapping[str, str]) -> None:
        from scout import mcp_server as ms

        self.root = root
        base = {k: v for k, v in env.items() if k not in _PER_ACCOUNT_ENV}
        try:
            entries = sorted(p for p in root.iterdir() if not p.name.startswith("."))
        except OSError as e:
            raise AccountError(f"can't read the accounts folder {root}: {e.strerror or e}") from e
        accounts: list[Account] = []
        stores: list[tuple[Account, _TokenStoreLike]] = []
        seen_hashes: dict[str, str] = {}
        for folder in entries:
            if not folder.is_dir():
                continue
            account_id = folder.name
            if not is_account_id(account_id):
                raise AccountError(
                    f"{folder}: an account folder's name is its id: lower-case letters, digits and hyphens, at most 63"
                )
            vault = folder / VAULT_DIR
            if not vault.is_dir():
                raise AccountError(f"account {account_id}: no vault at {vault}")
            reader = _mirror_reader(vault, account_id)
            tokens_file = folder / TOKENS_FILE
            try:
                store = ms.TokenStore.parse(tokens_file.read_text(encoding="utf-8"), str(tokens_file))
            except OSError as e:
                raise AccountError(f"account {account_id}: can't read {tokens_file}: {e.strerror or e}") from e
            except ValueError as e:  # TokenError
                raise AccountError(f"account {account_id}: {e}") from e
            for _agent, digest in store.rows:
                other = seen_hashes.get(digest)
                if other is not None:
                    raise AccountError(
                        f"account {account_id}: a token of its is also {other}'s; each token belongs to one account"
                    )
                seen_hashes[digest] = account_id
            account_env = {**base, "SCOUT_DATA_DIR": str(vault), "SCOUT_READER": reader}
            agents = {a for a, _ in store.rows}
            inboxes: dict[str, Path] = {}
            inbox_root = folder / INBOXES_DIR
            if inbox_root.is_dir():
                for clone in sorted(inbox_root.iterdir()):
                    if clone.name.startswith(".") or not clone.is_dir():
                        continue
                    agent = clone.name
                    if not is_delegate_id(agent) or agent not in agents:
                        raise AccountError(f"account {account_id}: {clone}: no token of this account is for {agent}")
                    try:
                        inboxes[agent] = _inbox_clone(clone, account_env)
                    except ValueError as e:
                        raise AccountError(f"account {account_id}: {clone}: {e}") from e
            account = Account(account_id, vault, account_env, inboxes, agents=frozenset(agents))
            accounts.append(account)
            stores.append((account, store))
        if not accounts:
            raise AccountError(f"{root} holds no accounts: make <account>/{VAULT_DIR} and <account>/{TOKENS_FILE}")
        _refuse_overlaps(accounts)
        self._accounts = tuple(accounts)
        self._stores = tuple(stores)

    @property
    def accounts(self) -> tuple[Account, ...]:
        return self._accounts

    def resolve(self, authorization: str | None, path_token: str | None) -> Principal | None:
        token = bearer(authorization, path_token)
        if not token:
            return None
        found: Principal | None = None
        for account, store in self._stores:  # no early exit: every account's rows are compared
            agent = store.agent_for(token)
            if agent is not None and found is None:
                found = Principal(account, agent)
        return found


def _inbox_clone(clone: Path, env: Mapping[str, str]) -> Path:
    from scout.delegate_inbox import inbox_clone
    from scout.repo_sync import RepoSyncError

    try:
        return inbox_clone(clone, env)
    except RepoSyncError as e:
        raise ValueError(str(e.message).removeprefix("refused: ")) from e


def _mirror_reader(vault: Path, account_id: str) -> str:
    """``delegate:<id>`` for the delegate the account's mirror was built for: a hosted account serves only a
    mirror, read only as its delegate, so the server never shows a hosted vault more than its owner pushed."""
    path = vault / MIRROR_MANIFEST
    try:
        delegate = json.loads(path.read_text(encoding="utf-8"))["delegate"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise AccountError(
            f"account {account_id}: its vault isn't a delegate mirror ({MIRROR_MANIFEST} can't be read); a hosted "
            "account serves the filtered mirror its owner's Scout pushes, never a whole vault"
        ) from e
    if not isinstance(delegate, str) or not is_delegate_id(delegate):
        raise AccountError(f"account {account_id}: {MIRROR_MANIFEST} names no valid delegate")
    return f"delegate:{delegate}"


def _refuse_overlaps(accounts: Iterable[Account]) -> None:
    """No account's vault or inbox clone may be, hold, or sit inside another account's."""
    from scout.delegate_mirror import _overlaps

    places = [(a.id, Path(a.real)) for a in accounts]
    places += [(a.id, c.resolve()) for a in accounts for c in a.inboxes.values()]
    for i, (owner, path) in enumerate(places):
        for other, there in places[i + 1 :]:
            if owner != other and _overlaps(path, there):
                raise AccountError(f"accounts {owner} and {other} share a folder ({path}); give each its own")
