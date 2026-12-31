"""The vault's labelled listing, kept between searches by a server that stays up (``scoutctl mcp serve``).

A search first needs to know which files the reader may see. :func:`scout.kb.read.visible_files` answers that by
walking the vault and labelling every file, on every call, whatever folder the search is for. That takes a fraction
of a second on an idle machine, and longer than a search's whole time budget on one that is overloaded or short of
memory: the search then ends before it has read a note, and the next one starts the walk again.

:class:`ListingCache` keeps the last walk's labels in memory and does the walk on its own thread:

- **Every search asks for a new walk**, and waits for it at most :data:`FRESH_WAIT_S` when there is an earlier listing
  to fall back on. So on a machine that keeps up, a search sees the vault as it is now, as before. On one that
  doesn't, it uses the last listing, and the answer says how old that is.
- **With nothing to fall back on** (the first search, a changed privacy policy, a listing past :data:`MAX_AGE_S`) it
  waits until its deadline. The walk goes on after that, so asking again finds its result.
- **One walk at a time** per vault and policy, however many searches ask.

**Privacy.** Only the labels are kept, never a decision about who sees what: :meth:`Listing.files` applies the
policy the caller has just loaded, and a listing made under another policy is never used. A label can still be older
than its file, so a listing is only for a caller that labels each note again from its own bytes before it shows it
(:func:`scout.kb.read.read_file`, which ``agent_query.search`` calls on every result), and for a reader who sees every
note's label (``agent_query`` uses it for the owner's own agent only): a count or an order can't then tell anyone about
a note hidden since the walk.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from scout.kb import timing
from scout.kb.privacy import Label, Policy

# How long a search that has an earlier listing waits for a new one: well over what a walk takes on a machine that
# keeps up, and a small part of a search's budget on one that doesn't.
FRESH_WAIT_S = 2.0
# The oldest listing a search may use: past this it waits for a new one, as if there were none.
MAX_AGE_S = 3600.0


class StillListing(Exception):
    """The deadline passed before the vault's first listing was ready. The walk goes on for the next call."""


@dataclass(frozen=True)
class Listing:
    """One walk of a vault: every listed file's label, under one policy, and its lstat. ``at`` is when the walk began
    (:func:`time.time`: a monotonic clock may stand still while the machine sleeps)."""

    labels: Mapping[str, Label]
    policy: str
    at: float
    stats: Mapping[str, os.stat_result] = field(default_factory=dict)
    walk: int = 0  # which of the cache's walks made it: ``at`` can't order two, as the clock can be set back

    @property
    def age(self) -> float:
        return max(0.0, time.time() - self.at)

    def files(self, reader: str, policy: Policy, globs: Sequence[str]) -> list[tuple[str, Label]]:
        """What :func:`scout.kb.read.visible_files` lists for ``globs``, each of them one the walk was made for."""
        from scout.kb.file_walk import Scope
        from scout.kb.read import seen_among

        scope = Scope(policy, globs)  # the walk went wherever any scope's glob does: leave out what this one doesn't
        return [(rel, lab) for rel, lab in seen_among(self.labels, reader, policy, globs) if not scope.unwalked(rel)]


@dataclass
class _Walk:
    number: int  # in the order the walks started
    done: threading.Event = field(default_factory=threading.Event)


class ListingCache:
    """The last :class:`Listing` of each vault this process serves (module docstring).

    ``globs`` are every glob a caller may ask for, so one walk covers them all: a glob that names a plumbing path
    makes the walk go there (:class:`scout.kb.file_walk.Scope`). ``log`` gets one line per walk, with counts and
    times only, never a path.
    """

    def __init__(self, globs: Sequence[str], *, log: Callable[[str], None] | None = None) -> None:
        self.globs = tuple(dict.fromkeys(globs))
        self.log = log
        self.fresh_wait = FRESH_WAIT_S
        self.max_age = MAX_AGE_S
        self._lock = threading.Lock()  # guards everything below
        self._kept: dict[str, Listing] = {}  # by resolved vault
        self._walks: dict[tuple[str, str], _Walk] = {}  # by resolved vault and policy hash
        self._started = 0  # walks so far

    def newest(self, vault: Path, policy: Policy, deadline: float | None = None) -> Listing | None:
        """The newest listing there is time for. None when the walk failed and there is no earlier one: the caller
        lists the vault itself, and meets the error. :class:`StillListing` when ``deadline`` (a :func:`time.monotonic`
        value) passes with nothing to use."""
        from scout.kb.read import policy_hash

        root = vault.resolve()
        want = policy_hash(policy)
        earlier = self._usable(root, want)
        walk = self._walk(root, policy, want)
        left = None if deadline is None else max(0.0, deadline - time.monotonic())
        if earlier is not None:
            left = self.fresh_wait if left is None else min(self.fresh_wait, left)
        with timing.phase("listing"):
            finished = walk.done.wait(left)
        listing = self._usable(root, want)
        if listing is None and not finished:
            raise StillListing
        timing.note(listing="kept" if listing is earlier else "new")
        return listing

    def _usable(self, root: Path, want: str) -> Listing | None:
        with self._lock:
            kept = self._kept.get(str(root))
        return kept if kept is not None and kept.policy == want and kept.age <= self.max_age else None

    def _walk(self, root: Path, policy: Policy, want: str) -> _Walk:
        """The walk of ``root`` under ``policy`` that is running, else a new one on its own thread."""
        key = (str(root), want)
        with self._lock:
            walk = self._walks.get(key)
            if walk is None:
                self._started += 1
                walk = self._walks[key] = _Walk(self._started)
                # A daemon: a walk must not hold up the server's exit. The index it writes is replaced atomically.
                threading.Thread(
                    target=self._run, args=(root, policy, want, walk), name="scout-listing", daemon=True
                ).start()
        return walk

    def _run(self, root: Path, policy: Policy, want: str, walk: _Walk) -> None:
        from scout.kb.read import all_labels

        at, begun = time.time(), time.monotonic()
        state = "failed"
        with timing.recording() as spent:
            try:
                stats: dict[str, os.stat_result] = {}
                listing = Listing(all_labels(root, policy, self.globs, stats=stats), want, at, stats, walk.number)
                state = "listed the vault"
                with self._lock:
                    kept = self._kept.get(str(root))
                    if kept is None or kept.walk < walk.number:  # never an older walk's, under a policy since replaced
                        self._kept[str(root)] = listing
            except Exception as e:  # noqa: BLE001 - whoever waits falls back (files) and meets the error itself
                state = f"couldn't list the vault ({type(e).__name__})"
            finally:
                with self._lock:
                    self._walks.pop((str(root), want), None)
                walk.done.set()
        if self.log is not None:
            detail = spent.summary()
            took = round((time.monotonic() - begun) * 1000)
            self.log(f"{state} in {took}ms" + (f" ({detail})" if detail else ""))
