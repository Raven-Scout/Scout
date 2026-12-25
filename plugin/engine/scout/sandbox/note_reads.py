"""Where a vault's notes are, as the run sandbox names them, and the rules that report a run's reads of them.

A scheduled run reads notes through ``scoutctl kb``, which the run broker answers (:mod:`scout.sandbox.kb_broker`).
Before the profile refuses the other reads, the owner can have them reported: :func:`with_reports` adds rules that
allow each read exactly as before and make the kernel log it. :mod:`scout.sandbox.note_read_shadow` counts what it
logs.

A note store (:class:`Store`) is a note tree, the vault's git folder (its objects hold every note and its history), the
vault's front page (``knowledge-base.md``), or a place the privacy policy marks private or local-only by path. The
policy's ``always`` list is left out: it is the machine's own plumbing (logs, caches), which a run reads. The engine's
note index (:data:`scout.kb.hook_paths.NOTE_INDEX_NAME`) isn't one either: the run's profile already denies it, so a
report could never name it.

The operation is ``file-read-data`` alone, the one a later deny would name: a file's content or a folder's names. A
``stat`` is neither counted nor to be denied.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.sandbox import profile as sbx

NOTES, GIT, PAGE, POLICY, CANARY = "notes", "git", "front_page", "policy", "canary"
NOTE_TREES: tuple[str, ...] = (
    "knowledge-base",
    "knowledge_base",
    "action-items/context",
    "action-items/meeting-prep",
    "meetings",
)
NOTE_FILES: tuple[str, ...] = ("knowledge-base.md",)
READ = "file-read-data"
BROADER = frozenset({"file-read*", "file*", "default"})  # operations that hold READ
_DEFAULT = "(allow default)\n"


@dataclass(frozen=True)
class Store:
    kind: str  # NOTES | GIT | PAGE | POLICY | CANARY
    match: str  # "subpath" | "literal" | "regex", as in sandbox.profile.Rule
    path: str  # an absolute path, or an anchored regex over one


def _glob_regex(root: str, glob: str) -> str:
    """``glob`` below ``root`` as a regex the kernel and :mod:`re` read alike: ``**`` crosses folders, ``*`` doesn't,
    and an entry that names a file or folder takes in what is under it (:func:`scout.kb.lint_config.covers`)."""
    from scout.kb.lint_config import named_path

    out: list[str] = []
    for token in re.findall(r"\*\*/|\*\*|\*|\?|[^*?]+", glob):
        if token == "**/":
            out.append("(.*/)?")
        elif token == "**":
            out.append(".*")
        elif token == "*":
            out.append("[^/]*")
        elif token == "?":
            out.append("[^/]")
        else:
            out.append(sbx._rx_any_case(token))
    below = "" if named_path(glob) is None else "(/.*)?"
    return f"^{sbx._rx_escape(root)}/{''.join(out)}{below}$"


def _policy_stores(vault: Path, env: Mapping[str, str]) -> list[Store]:
    from scout.kb.privacy import load_policy

    policy = load_policy(vault)
    if "privacy-overlay-unreadable" in policy.warnings:
        raise ValueError("scout-config.yaml can't be read")
    globs = [g for g, visibility in policy.visibility_defaults if visibility == "private"]
    globs += [*policy.visibility_forced_private, *policy.local_only]
    out: list[Store] = []
    for glob in dict.fromkeys(g.strip("/") for g in globs if g.rstrip("/").removesuffix("/**").strip("/")):
        folder = glob.removesuffix("/**")
        if "*" not in folder and "?" not in folder:  # `x` keeps in what is under it, as `x/**` does
            out += [Store(POLICY, "subpath", form) for form in sbx._forms(str(vault / folder), env)]
        else:
            out += [Store(POLICY, "regex", _glob_regex(form, glob)) for form in sbx._forms(str(vault), env)]
    return out


def stores(vault: Path, env: Mapping[str, str]) -> tuple[list[Store], str | None]:
    """The vault's note stores, and why the policy's are missing (None when they aren't). A policy that can't be read
    never takes the fixed stores with it."""
    out: list[Store] = []
    for rel in NOTE_TREES:
        out += [Store(NOTES, "subpath", form) for form in sbx._forms(str(vault / rel), env)]
    for rel in NOTE_FILES:
        out += [Store(PAGE, "literal", form) for form in sbx._forms(str(vault / rel), env)]
    for gitdir in [vault / ".git", *sbx._git_dirs(vault)]:
        out += [Store(GIT, "subpath", form) for form in sbx._forms(str(gitdir), env)]
    problem = None
    try:
        out += _policy_stores(vault, env)
    except Exception as e:  # noqa: BLE001 - named by its type only: its text could quote the owner's config
        problem = f"the privacy policy's folders are left out ({type(e).__name__})"
    return list(dict.fromkeys(out)), problem


def canary(folder: Path, env: Mapping[str, str]) -> list[Store]:
    """The recorder's own folder of test files, reported like a note store."""
    return [Store(CANARY, "subpath", form) for form in sbx._forms(str(folder), env)]


def store_of(path: str, where: Iterable[Store]) -> str | None:
    """The kind of the first store that holds ``path``, or None."""
    return next(
        (s.kind for s in where if sbx._matches(sbx.Rule("allow", READ, s.match, s.path), path)),
        None,
    )


# -- the profile text ----------------------------------------------------------------------------------------------

_TOKEN = re.compile(r""";[^\n]*|#?"(?:[^"\\]|\\.)*"|[()]|[^\s()";]+""")


def _forms_of(profile: str) -> list[list[Any]]:
    """The profile's top-level forms as nested lists of tokens."""
    stack: list[list[Any]] = [[]]
    for token in _TOKEN.findall(profile):
        if token.startswith(";"):
            continue
        if token == "(":
            stack.append([])
        elif token == ")":
            if len(stack) == 1:
                raise sbx.ProfileError("the profile's brackets don't match")
            done = stack.pop()
            stack[-1].append(done)
        else:
            stack[-1].append(token)
    if len(stack) != 1:
        raise sbx.ProfileError("the profile's brackets don't match")
    return stack[0]


def _filters(form: list[Any]) -> tuple[set[str], list[str]]:
    """A rule's operations, and its filters as text (its ``with`` modifiers aside)."""
    ops = {t for t in form[1:] if isinstance(t, str)}
    return ops, [repr(t) for t in form[1:] if isinstance(t, list) and t[:1] != ["with"]]


def unreported_denies(profile: str) -> int:
    """How many read denies name a broader operation and never :data:`READ` itself.

    The kernel ranks a rule that names the operation above one that names a broader one, wherever each stands. So an
    ``(allow file-read-data …)``, even placed first, wins over a deny that says only ``file-read*``."""
    named: set[str] = set()
    broad: list[list[str]] = []
    for form in _forms_of(profile):
        if form[:1] != ["deny"]:
            continue
        ops, filters = _filters(form)
        if READ in ops:
            named.update(filters or ["everything"])
        elif ops & BROADER:
            broad.append(filters or ["everything"])
    return sum(1 for filters in broad if not set(filters) <= named)


def closes_the_system_log(profile: str) -> bool:
    """Whether the profile keeps its run from the system log (:data:`scout.sandbox.profile.SYSTEM_LOG_TREES`): the
    reports name files, so a run that could read them back would learn names its reader label hides."""
    closed: set[str] = set()
    for form in _forms_of(profile):
        if form[:1] == ["deny"]:
            ops, filters = _filters(form)
            closed.update(f for f in filters if READ in ops or "mach-lookup" in ops)
    wanted = [["subpath", sbx._quote(p)] for p in sbx.SYSTEM_LOG_TREES]
    wanted += [["global-name", sbx._quote(n)] for n in sbx.SYSTEM_LOG_MACH]
    return all(repr(w) in closed for w in wanted)


def with_reports(profile: str, where: Sequence[Store], tag: str) -> str:
    """``profile`` with the reads in ``where`` allowed as they were and reported to the kernel's log under ``tag``.

    The rule goes right after ``(allow default)``, before every rule the profile has: the last match wins, so whatever
    it denies stays denied, and this can only turn a read the default allows into one it allows and reports. That holds
    only while every read deny names :data:`READ`, so a profile with one that doesn't is refused here,
    as is one that leaves the system log open to its run."""
    if profile.count(_DEFAULT) != 1:
        raise sbx.ProfileError("the profile has no single (allow default) to report after")
    if n := unreported_denies(profile):
        raise sbx.ProfileError(
            f"{n} of the profile's read denies don't name {READ}; reports could open what they close"
        )
    if not closes_the_system_log(profile):
        raise sbx.ProfileError("the profile leaves the system log readable, and the reports go there")
    if not re.fullmatch(r"[0-9A-Za-z-]{8,64}", tag):
        raise sbx.ProfileError("not a report tag")
    return profile.replace(_DEFAULT, _DEFAULT + report_rule(where, tag))


def report_rule(where: Sequence[Store], tag: str) -> str:
    filters = []
    for s in where:
        sbx._check_path(s.path)
        filters.append(f'  (regex #"{s.path}")' if s.match == "regex" else f"  ({s.match} {sbx._quote(s.path)})")
    if not filters:
        raise sbx.ProfileError("no note store to report")
    return f'(allow {READ} (with report) (with message "{tag}")\n' + "\n".join(filters) + ")\n"
