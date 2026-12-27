"""The engine's one walk of a vault's files: the file set of the privacy index and of every KB reader.

:func:`walk` never follows a symlink (a linked file or folder is skipped, so
nothing outside the vault, and no second spelling of a note inside it, is
listed) and leaves plumbing out: ``local_only.always`` minus ``sync_allow``,
and every ``.git`` folder (ruling R13; :class:`Scope`). ``kb files``, the
privacy index (:func:`scout.kb.read.all_labels`), the knowledge graph
(:class:`scout.kb.ontology.KnowledgeGraph`) and the structure pass all take
their files from it, so they list the same notes.

Its own module so :mod:`scout.kb.ontology`, which :mod:`scout.kb.read`
imports, can use it too.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from pathlib import Path

from scout.kb.lint_config import any_covers, any_match, fold_path, glob_match
from scout.kb.privacy import Policy


def literal_prefix(glob: str) -> str:
    """The part of a glob before its first wildcard."""
    cut = [i for i in (glob.find("*"), glob.find("?")) if i >= 0]
    return glob[: min(cut)] if cut else glob


class Scope:
    """Which paths a listing walks and returns (ruling R13; see :mod:`scout.kb.read`)."""

    def __init__(self, policy: Policy, globs: Sequence[str] = ()) -> None:
        self.always = policy.local_only_always
        self.allow = policy.sync_allow
        self.explicit = tuple(g for g in globs if g and g[0] not in "*?")
        prefixes = tuple(fold_path(literal_prefix(g)) for g in self.always)
        # A cheap pre-check: a path that starts with none of these can't be plumbing.
        self._always_prefixes = prefixes if all(prefixes) else ("",)
        # Directories a `P/**` entry covers whole: never walked unless needed.
        self._roots = tuple(
            fold_path(g[:-3]) for g in self.always if g.endswith("/**") and g[:-3] == literal_prefix(g[:-3])
        )
        self._needed = tuple(fold_path(literal_prefix(g)) for g in (*self.allow, *self.explicit))

    def plumbing(self, rel: str) -> bool:
        """``local_only.always``, in any letter case, and not carved out by ``sync_allow``."""
        if not fold_path(rel).startswith(self._always_prefixes):
            return False
        return any_covers(self.always, rel) and not any_match(self.allow, rel)

    def skip_file(self, rel: str) -> bool:
        return self.plumbing(rel) and not any(glob_match(g, rel) for g in self.explicit)

    def skip_dir(self, rel: str) -> bool:
        if rel.rsplit("/", 1)[-1] == ".git":
            return True
        folded = fold_path(rel)
        if not any(folded == r or folded.startswith(r + "/") for r in self._roots):
            return False
        d = folded + "/"
        return not any(p.startswith(d) or d.startswith(p) for p in self._needed)

    def unwalked(self, rel: str) -> bool:
        """Whether a file at ``rel`` is outside this listing (for keeping its index entry)."""
        parts = rel.split("/")
        if any(self.skip_dir("/".join(parts[:i])) for i in range(1, len(parts))):
            return True
        return self.skip_file(rel)


def walk(
    vault: Path,
    scope: Scope,
    under: str = "",
    directory: Path | str | None = None,
    *,
    links: list[str] | None = None,
) -> Iterator[tuple[str, os.stat_result]]:
    """``(vault-relative path, lstat)`` for every regular file ``scope`` keeps.

    ``under`` (a vault-relative folder, symlinks resolved, as
    :func:`~scout.kb.privacy.normalize_rel` spells it) walks only that folder;
    ``directory`` is where it is on disk when that isn't ``vault / under``
    (the ``knowledge_base`` alias). Nothing is yielded when ``under`` is itself
    plumbing. Symlinks below it are never followed, nor is one on the way to
    ``vault / under`` (nothing is yielded then: the folder isn't the vault's);
    a caller that resolved the folder itself passes ``directory``, as the KB
    root's alias is resolved. ``links`` collects the vault-relative path of
    every symlink the walk skipped, for a caller that fails closed on one.
    """
    prefix = ""
    start = str(vault)
    if under:
        parts = under.split("/")
        if any(scope.skip_dir("/".join(parts[:i])) for i in range(1, len(parts) + 1)):
            return
        prefix = under + "/"
        if directory is None:
            start = os.path.join(str(vault), *parts)
            if os.path.realpath(start) != os.path.join(os.path.realpath(vault), *parts):
                if links is not None and os.path.lexists(start):
                    links.append(under)
                return
        else:
            start = str(directory)
    stack = [(start, prefix)]
    while stack:
        current, base = stack.pop()
        try:
            it = os.scandir(current)
        except OSError:
            continue
        with it:
            for entry in it:
                rel = base + entry.name
                try:
                    if entry.is_symlink():
                        if links is not None:
                            links.append(rel)
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if not scope.skip_dir(rel):
                            stack.append((entry.path, rel + "/"))
                    elif entry.is_file(follow_symlinks=False) and not scope.skip_file(rel):
                        yield rel, entry.stat(follow_symlinks=False)
                except OSError:
                    continue


def notes_under(vault: Path, policy: Policy, under: str, directory: Path | str | None = None) -> list[str]:
    """The vault-relative paths of the ``.md`` files :func:`walk` keeps below ``under``, sorted."""
    return sorted(rel for rel, _ in walk(vault, Scope(policy), under, directory) if rel.endswith(".md"))
