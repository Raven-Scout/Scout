"""A plain git remote as a linked vault's host: any git repository the owner has, with no Agnes.

``scoutctl repo link --git-remote <url>`` links a vault to one. :mod:`scout.repo_sync` does the work, as it does
for Agnes: the same gates, Local-Only rules, replay and mirror history. What differs follows from one fact: git
enforces nothing about a note. Whoever can fetch the repository reads all of it, its history included. So
(``repo_sync.PLAIN_GIT``):

- **Private notes stay home.** Agnes gets them with their label and keeps them from other readers. Here a file goes
  up only if the owner would be shown it away from the vault (:func:`scout.kb.privacy.visible_to`, reader
  ``elsewhere``), judged under the stricter of the live and the committed ``scout-config.yaml``, by its version in
  HEAD and by its uncommitted one.
- **One commit per sync, of HEAD.** A commit in between may hold a note that has turned private since. Its message
  is generic: a subject can name what stays home.
- **``scout-config.yaml`` neither goes up nor comes home.** It names the folders that stay home, and a change made
  on the remote could open them. ``.scout-state/`` stays home too, but for one small file saying what the copy is.
- **A write that can't come home is reported**, and the sync takes it off the remote's current files: Agnes refuses
  such a push, and a git remote takes any. A symlink never comes home, and nothing done there removes, replaces or
  opens a note that is private here.
- **The Local-Only list** Agnes would keep is kept in the link state. A path that leaves ``scout-config.yaml`` stays
  home until ``scoutctl repo local-only --accept``.
- **No writer lease** (:mod:`scout.repo_lease`). A push is never forced, so one that isn't on top of the remote's
  newest commit is refused and nothing is lost.

What this can't do: a normal note that mentions a private one goes up as it is, mention included, as it does to
Agnes; and what a repository's history once held can only be removed by deleting the repository.

**Which repository.** Asked at link and at every sync, before anything is fetched or pushed. On github.com, as for a
delegate's mirror (:func:`scout.delegate_mirror.check_remote`): private, not a fork, in a personal account, with no
collaborator. A local path must be outside the vault. Scout can't ask any other server who may read a repository, so
the owner says so once (``--confirm-private-remote``), and an ``https`` one that answers without a sign-in is refused.
git signs in as it does for the owner; Scout keeps no credential, and refuses an address that holds one.
"""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from scout import delegate_mirror as dm
from scout.repo_sync import PLAIN_GIT, HostStatus, LinkState, RepoSyncError

# https://host/path, ssh://user@host/path or user@host:path. No password, no option, no remote helper (ext::…).
_HTTPS = re.compile(r"^https://(?P<host>[A-Za-z0-9.-]+)(?::\d+)?/[^\s?#]+$")
_SSH = re.compile(
    r"^(?:ssh://(?:[\w.-]+@)?(?P<url>[A-Za-z0-9][A-Za-z0-9.-]*)(?::\d+)?/|[\w.-]+@(?P<scp>[A-Za-z0-9][A-Za-z0-9.-]*):)[^\s:]+$"
)
PROBE_TIMEOUT = 30  # seconds for the sign-in-free question to an https remote


@dataclass(frozen=True)
class GitLink:
    """What the link state keeps for a plain git remote (``LinkState.git``)."""

    remote: str
    confirmed_private: bool = False
    local_only: tuple[str, ...] = ()


def normal_remote(remote: str) -> str:
    """``remote`` as the link keeps it: a local path absolute. Refuses one git could take for something else."""
    remote = remote.strip()
    if remote.startswith("-") or not remote or any(ord(c) < 32 for c in remote):
        raise RepoSyncError("remote_unsupported", "refused: that isn't a git repository's address")
    if re.match(r"^[a-z+]+://[^/@]*:[^/@]*@", remote):
        raise RepoSyncError(
            "remote_holds_password",
            "refused: that address holds a password or token, which Scout would write down. Give the address alone "
            "and let git's credential helper sign in",
        )
    local = dm._local_remote(remote)
    return str(local.resolve()) if local is not None else remote


class GitHost:
    """:class:`scout.repo_sync.Host` over a plain git remote. ``status`` and the lease never touch the network."""

    kind = PLAIN_GIT

    def __init__(self, vault: Path, link: GitLink, *, gh: dm.GhRunner = dm._gh) -> None:
        self.vault = vault.resolve()
        self.link = link
        self._gh = gh

    @classmethod
    def for_link(
        cls, vault: Path, remote: str, *, confirmed_private: bool = False, gh: dm.GhRunner = dm._gh
    ) -> GitHost:
        """The host to link ``vault`` to. Nothing is asked yet; :meth:`check` does that."""
        return cls(vault, GitLink(normal_remote(remote), confirmed_private), gh=gh)

    @classmethod
    def from_state(cls, vault: Path, state: LinkState, *, gh: dm.GhRunner = dm._gh) -> GitHost:
        raw = state.git or {}
        remote, entries = raw.get("remote"), raw.get("local_only")
        if not isinstance(remote, str) or not isinstance(entries, list) or remote != state.clone_url:
            raise RepoSyncError(
                "state_unreadable", "the link state's git settings can't be read; unlink and link again"
            )
        confirmed = raw.get("confirmed_private") is True
        return cls(vault, GitLink(normal_remote(remote), confirmed, tuple(str(e) for e in entries)), gh=gh)

    def git_link(self) -> dict[str, Any]:
        return {**asdict(self.link), "local_only": list(self.link.local_only)}

    # ----- the repository ------------------------------------------------------------------------------

    def check(self, vault: Path) -> None:
        remote = self.link.remote
        for other in dm.load_links(self.vault).values():
            if dm._same_remote(other.remote, remote):
                raise RepoSyncError(
                    "remote_taken", f"refused: {remote} is {other.id}'s mirror; the vault needs a repository of its own"
                )
        if dm.github_repo(remote) is not None or dm._local_remote(remote) is not None:
            dm.check_remote(remote, vault=self.vault, gh=self._gh)
            return
        server = _server(remote)
        if server is None:
            raise RepoSyncError(
                "remote_unsupported",
                "refused: a git remote is https://<server>/<path>, ssh://<user>@<server>/<path>, "
                "<user>@<server>:<path> or a local path",
            )
        if "github" in server.casefold():
            raise RepoSyncError(
                "remote_unverified",
                f"refused: Scout can't ask GitHub about {remote}. Use https://github.com/<owner>/<repo> or "
                "git@github.com:<owner>/<repo>",
            )
        dm._check_rewrites(self.vault, remote)
        if not self.link.confirmed_private:
            raise RepoSyncError(
                "remote_unconfirmed",
                f"refused: Scout can't ask {server} who can read {remote}. If only you can, link with "
                "--confirm-private-remote",
            )
        if remote.startswith("https://") and _answers_anyone(remote):
            raise RepoSyncError("remote_public", f"refused: {remote} answers without a sign-in, so anyone can read it")

    def status(self) -> HostStatus:
        """What the link state says. Whether the repository can be reached shows when git fetches from it."""
        return HostStatus(
            exists=True, can_create=False, clone_url=self.link.remote, local_only_paths=self.link.local_only
        )

    def create(self) -> HostStatus:
        raise RepoSyncError(
            "host_cannot_create", "refused: Scout doesn't make git repositories; make an empty one first"
        )

    def set_local_only(self, entries: Sequence[str]) -> tuple[str, ...]:
        """Keep the list here; the sync writes it to the link state. The remote is told none of it."""
        self.link = GitLink(self.link.remote, self.link.confirmed_private, tuple(dict.fromkeys(entries)))
        return self.link.local_only

    def delete(self) -> None:
        raise RepoSyncError(
            "host_cannot_delete", "refused: Scout doesn't delete a git repository; delete it where it is hosted"
        )

    def git_env(self) -> Mapping[str, str | None]:
        """:func:`scout.delegate_mirror.remote_env` (certificates checked, a stalled transfer given up, no inherited
        command-line config) as changes to this process's environment. The delegates' push token isn't sent."""
        env = dm.remote_env(self.vault, self.link.remote, push_token=False)
        return {**{key: None for key in os.environ if key not in env}, **env}

    # ----- the lease: none is granted, so the lease file here is all there is (scout.repo_lease) --------

    def lease_acquire(self, holder_ref: str, holder_label: str) -> dict[str, Any]:
        return {"token": secrets.token_hex(16), "generation": 0}

    def lease_renew(self, token: str) -> dict[str, Any]:
        return {}

    def lease_release(self, token: str) -> None:
        return None

    def lease_status(self) -> dict[str, Any]:
        return {"held": False, "enforced": False}


def _server(remote: str) -> str | None:
    """The server a remote names, or None for an address that isn't one of the kinds Scout takes."""
    m = _HTTPS.match(remote) or _SSH.match(remote)
    return next((name for name in m.groupdict().values() if name), None) if m else None


def _answers_anyone(remote: str) -> bool:
    """Whether an https remote lists its branches to a git with no credentials, config or home folder."""
    drop = re.compile(r"^(GIT_|SSH_)")
    with tempfile.TemporaryDirectory(prefix="scout-remote-check-") as empty:
        env = {key: value for key, value in os.environ.items() if not drop.match(key)}
        env |= {
            "HOME": empty,
            "XDG_CONFIG_HOME": empty,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "false",
        }
        try:
            proc = subprocess.run(
                ["git", "ls-remote", remote],
                cwd=empty,
                env=env,
                capture_output=True,
                check=False,
                timeout=PROBE_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
    return proc.returncode == 0
