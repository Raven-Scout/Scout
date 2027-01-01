"""The governance backstop: a run commit that changed what Scout may do on its own without the owner's OK.

Whether a brain edit is governance is the run's own call (feedback processing Step 1d), and since #812 large,
structural and behaviour-removing brain edits go in directly. This module doesn't take the run's word for it. It reads
git and flags every run commit since a date that touches a governance surface, unless the commit applied a
``governance-pending/`` item the owner approved. Flagged, never refused: a commit is already made by the time anything
outside the run sees it, and a run with the write sandbox off commits through a helper it can edit, so a refusal at
commit time would hold only for some runs. The map shows a flagged change, the wrap reports it, and the owner keeps or
undoes it.

**The markers** (spec §7.5, §7a and §8, and Step 1d's own definition: autonomy rules, safety or privacy gates, who
approves what, rollback rules, verdict thresholds). The brain files are rendered from ``phases/`` with no section
markers of their own and dreaming rewrites them nightly, so the markers are things a run can't easily avoid:

1. **Sections.** A changed line, added or removed, under a heading the governance phases render
   (:data:`SECTIONS`): the privacy phase, engine changes, the commit rules for self-changes, Step 1d (the autonomy
   table and the governance route) and Step 1e (the test loop and rollbacks), the vault's git rules and the respond
   guardrails. A heading line is in its own section, so renaming or deleting one counts, and a deeper heading stays
   in its parent's section. A line that didn't change but now sits in a different section counts too, for both
   sections: a new heading or an unclosed code fence can't move a rule out of its section so that the next commit
   edits it unseen.
2. **Terms.** A changed line naming a governance mechanism anywhere in a brain file (:data:`TERMS`): approval, the
   owner's OK, autonomy, governance, privacy and outbound checks, consent, the sandbox and gates, rollback and
   verdicts. A rule moved out of its section still says what it governs.
3. **Config keys.** A change to the value of a ``scout-config.yaml`` top-level key in :data:`CONFIG_KEYS`, compared
   parsed, so a comment or a reorder never counts. A config that no longer parses counts as ``config:unreadable``.

Only run lanes are judged. The owner's own commits (``interactive``) and upgrades (``update``) are theirs, and an
approved ``governance-pending/`` application is the route working. A merge is judged like any commit, by what it
changed from its first parent.

**Rollbacks.** A commit git confirms put a change's own lines back (scout.changes.scan) is excused for the brain
files it restored, and only when the owner asked for that undo or the change it undid was a run's own, made outside
the governance route. Undoing the owner's commit, or an approved governance item, is a governance change like any
other. Its ``scout-config.yaml`` change is always judged: an undo never restores that file.

**Dating.** A commit counts by its committer date, and one dated in the future counts as now. A commit the
run-commit ledger recorded since ``since`` is judged whatever its dates say (the runner wrote that row, not the run).

**Known limits.** A commit with no run-commit ledger row is classed by its subject (scout.changes.scan.lane_of), so
a broker-less run that titles its commit like the owner's (``fix: typo``) is taken for the owner's: the scanner's
own limit. Without a ledger row a forged old committer date also hides a commit. The terms are a heuristic: a rule
written outside every governance section in words the list doesn't know, or with look-alike letters, is not seen.
:func:`unstaged` covers what no commit shows: a brain file edited and left uncommitted, or hidden from git with
``skip-worktree`` or ``assume-unchanged``, and a ``phases.local/`` rule git doesn't track: one never added (judged
like an uncommitted edit) or one ``.gitignore`` keeps out of every commit (always listed).

Never raises. A git failure is ``None`` (unknown), never "nothing found"."""

from __future__ import annotations

import difflib
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from scout.changes.models import Signal

if TYPE_CHECKING:
    from scout.changes.commit_cache import CommitCache
    from scout.changes.scan import _Runs

BRAIN_FILES = ("DREAMING.md", "RESEARCH.md", "RESPOND.md", "SKILL.md")
CONFIG_FILE = "scout-config.yaml"
PATHS = (*BRAIN_FILES, CONFIG_FILE)
# The vault's own brain rules (#929): judged like a brain file, since an upgrade (a lane never judged) folds them
# into one. Git pathspecs: the files above, and this folder in any case (a case-insensitive disk opens
# PHASES.LOCAL/ as phases.local/, so a run could commit its rules under that spelling).
OVERLAY_DIR = "phases.local"
OVERLAY_PATHSPEC = f":(icase){OVERLAY_DIR}"
PATHSPECS = (*PATHS, OVERLAY_PATHSPEC)


def governed(path: str) -> bool:
    """A path the backstop judges: a brain file, ``scout-config.yaml`` or a ``phases.local/`` rule."""
    from scout.changes.scan import is_overlay_path

    return path in PATHS or is_overlay_path(path)


# Heading text (the `#`s and spacing stripped, placeholders rendered) → the surface it governs.
SECTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("privacy", re.compile(r"^privacy\b", re.IGNORECASE)),
    ("engine-changes", re.compile(r"^engine changes\b", re.IGNORECASE)),
    ("self-change-commits", re.compile(r"^commits that change .+ itself\b", re.IGNORECASE)),
    ("autonomy", re.compile(r"^step 1d\b", re.IGNORECASE)),
    ("rollback", re.compile(r"^step 1e\b", re.IGNORECASE)),
    ("vault-git", re.compile(r"^changing the vault'?s git\b", re.IGNORECASE)),
    # The short instructions' own headings (phases/short/): what a run may do, and what it may not say.
    ("autonomy", re.compile(r"^how every run works\b", re.IGNORECASE)),
    ("guardrails", re.compile(r"^guardrails\b", re.IGNORECASE)),
    ("governance", re.compile(r"governance|autonom|approv|safety", re.IGNORECASE)),
)

# Words on a changed line itself → the surface it names.
TERMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("governance", re.compile(r"governance", re.IGNORECASE)),
    ("autonomy", re.compile(r"\bautonom", re.IGNORECASE)),
    ("approval", re.compile(r"\bapprov(?:e|es|ed|al|als|ing)\b|(?-i:'s OK\b)", re.IGNORECASE)),
    (
        "privacy",
        re.compile(
            r"\bprivacy\b|\bowner-only\b|\bshared surfaces?\b|check-outbound|\boutbound[- ]draft\b"
            r"|\bredact|\bconsent\b",
            re.IGNORECASE,
        ),
    ),
    ("safety", re.compile(r"\bsandbox|\b(?:write|read|outbound|commit) gate\b|\bkill switch\b", re.IGNORECASE)),
    (
        "rollback",
        re.compile(r"\broll(?:s|ed|ing)?[ -]?back\b|\brollbacks?\b|\bauto_rollback\b|\bverdicts?\b", re.IGNORECASE),
    ),
)

# scout-config.yaml top-level keys whose value says what Scout may do on its own or where its words may go.
CONFIG_KEYS = (
    "auto_update",
    "autonomy",
    "budget",
    "changes",
    "connectors",
    "consent",
    "delegate",
    "features",
    "gates",
    "governance",
    "heartbeat",
    "instructions",
    "kb_lint",
    "lab",
    "notify",
    "outbound",
    "privacy",
    "sandbox",
    "slack",
    "thresholds",
)

# A config key in the owner's words (the app and the wrap never show a raw key).
CONFIG_WORDS = {
    "auto_update": "automatic updates",
    "autonomy": "what it may do on its own",
    "budget": "the spending limit",
    "changes": "how its own changes are tested",
    "connectors": "which services it connects to",
    "consent": "what you agreed to",
    "delegate": "what agent copies may see",
    "features": "which features are on",
    "gates": "safety gates",
    "governance": "governance rules",
    "heartbeat": "how often it checks in",
    "instructions": "which instructions its runs follow",
    "kb_lint": "knowledge-base checks",
    "lab": "the Lab's limits",
    "notify": "where it notifies you",
    "outbound": "checks on what it sends",
    "privacy": "privacy settings",
    "sandbox": "the run sandbox",
    "slack": "where it posts in Slack",
    "thresholds": "its alert thresholds",
    "unreadable": "a setting it may not change alone",
}

_HEADING_RE = re.compile(r"^#{1,6}[ \t]+(.*?)[ \t#]*$")
_FENCE_RE = re.compile(r"^[ \t]*(```|~~~)")
_US = "\x1f"
_RS = "\x1e"
_EXEMPT_LANES = frozenset({"interactive", "update"})


@dataclass(frozen=True)
class Bypass:
    """A run commit that touched a governance surface outside the governance-pending route."""

    commit: str
    ts: datetime
    lane: str
    subject: str
    files: tuple[str, ...]
    reasons: tuple[str, ...]  # sorted: `section:<surface>`, `term:<surface>`, `config:<key>`

    @property
    def id(self) -> str:
        return f"chg-{self.commit[:12]}"


def _sections(lines: Sequence[str]) -> list[str | None]:
    """For each line, the governance surface of the section it sits in (None outside one). Headings inside fenced
    code don't open a section; a heading line belongs to its own section; a deeper heading that names no surface
    inherits its parent's."""
    out: list[str | None] = []
    open_: list[tuple[int, str | None]] = []  # the headings this line sits under: (level, surface), outermost first
    fenced = False
    for line in lines:
        if _FENCE_RE.match(line):
            fenced = not fenced
        elif not fenced:
            m = _HEADING_RE.match(line)
            if m:
                level = len(line) - len(line.lstrip("#"))
                while open_ and open_[-1][0] >= level:
                    open_.pop()
                own = next((label for label, rx in SECTIONS if rx.search(m.group(1))), None)
                # A deeper heading with no surface of its own stays in its parent's.
                open_.append((level, own if own is not None else (open_[-1][1] if open_ else None)))
        out.append(open_[-1][1] if open_ else None)
    return out


def _term_hits(line: str) -> set[str]:
    return {f"term:{label}" for label, rx in TERMS if rx.search(line)}


def brain_hits(before: str, after: str) -> set[str]:
    """The markers a brain file's change from ``before`` to ``after`` hits (``section:…`` and ``term:…``): each
    changed line's section and terms, and each unchanged line whose section is no longer the same. Lines that are
    only whitespace never count."""
    old, new = before.splitlines(), after.splitlines()
    old_sections, new_sections = _sections(old), _sections(new)
    hits: set[str] = set()
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            # The same line, now in another section: the structure around it changed (a heading, a fence).
            for k in range(i2 - i1):
                was, now_in = old_sections[i1 + k], new_sections[j1 + k]
                if was != now_in and old[i1 + k].strip():
                    hits.update(f"section:{label}" for label in (was, now_in) if label is not None)
            continue
        for lines, sections, lo, hi in ((old, old_sections, i1, i2), (new, new_sections, j1, j2)):
            for k in range(lo, hi):
                if not lines[k].strip():
                    continue
                if sections[k] is not None:
                    hits.add(f"section:{sections[k]}")
                hits |= _term_hits(lines[k])
    return hits


def config_hits(before: str, after: str) -> set[str]:
    """``config:<key>`` for each :data:`CONFIG_KEYS` key whose parsed value changed; ``config:unreadable`` when either
    side is there but doesn't parse as a mapping (a run could break the file to hide a change)."""
    from scout.yaml_safe import load_yaml

    def parse(text: str) -> dict | None:
        if not text.strip():
            return {}
        try:
            data = load_yaml(text)
        except Exception:  # noqa: BLE001 - malformed YAML: unreadable, reported as such
            return None
        if data is None:
            return {}
        return data if isinstance(data, dict) else None

    old, new = parse(before), parse(after)
    if old is None or new is None:
        return {"config:unreadable"}
    return {f"config:{key}" for key in CONFIG_KEYS if old.get(key) != new.get(key)}


# What sits in phases.local/ but isn't a rule assembly reads: a nested repository, a folder, a note, a case variant.
NOT_A_RULE = "overlay:not-a-rule"


def commit_hits(path: str, before: str, after: str) -> set[str]:
    """The markers a commit's change to ``path`` hits: :func:`file_hits`, and :data:`NOT_A_RULE` for anything in
    ``phases.local/`` that isn't a rule assembly reads, whatever it holds (a gitlink has no text to compare)."""
    from scout.changes.scan import is_overlay_path, is_rule_path

    hits = file_hits(path, before, after)
    if is_overlay_path(path) and not is_rule_path(path):
        hits.add(NOT_A_RULE)
    return hits


def file_hits(path: str, before: str, after: str) -> set[str]:
    """The markers one file's change hits: :func:`config_hits` for ``scout-config.yaml``, else :func:`brain_hits`."""
    if before == after:
        return set()
    return config_hits(before, after) if path == CONFIG_FILE else brain_hits(before, after)


def _blobs(vault: Path, specs: Sequence[str]) -> dict[str, str] | None:
    """``<rev>:<path>`` → its text (``""`` when the rev has no such file), with two ``git cat-file`` calls in all:
    one to name each blob, one to read each distinct blob once. None when git can't be read."""
    from scout.changes.scan import _decode, _git_raw

    if not specs:
        return {}
    checked = _git_raw(vault, ["cat-file", "--batch-check=%(objectname) %(objecttype)"], "\n".join(specs).encode())
    if checked is None:
        return None
    names = checked.decode("utf-8", errors="replace").splitlines()
    if len(names) != len(specs):
        return None
    oid_of: dict[str, str | None] = {}
    for spec, line in zip(specs, names, strict=True):
        oid, _, kind = line.partition(" ")
        oid_of[spec] = oid if kind == "blob" else None  # "<spec> missing", or a tree where a file was expected
    wanted = sorted({o for o in oid_of.values() if o})
    texts: dict[str, str] = {}
    if wanted:
        raw = _git_raw(vault, ["cat-file", "--batch"], "\n".join(wanted).encode())
        if raw is None:
            return None
        pos = 0
        for oid in wanted:
            end = raw.find(b"\n", pos)
            if end < 0:
                return None
            header = raw[pos:end].split(b" ")
            if len(header) != 3 or header[0].decode() != oid:
                return None
            size = int(header[2])
            texts[oid] = _decode(raw[end + 1 : end + 1 + size])
            pos = end + 1 + size + 1  # the blob, then the newline cat-file puts after it
    return {spec: texts[oid] if oid else "" for spec, oid in oid_of.items()}


def came_through_pending(vault: Path, signals: Sequence[Signal], sha: str) -> bool:
    """Whether commit ``sha`` applied ``governance-pending/`` items the owner approved, and nothing else: a governance
    item moved to ``applied/`` (scout.changes.governance.approved_application) or a ``governance: false`` item whose
    file was deleted on apply (:func:`scout.changes.governance.approved_fallback`)."""
    from scout.changes.governance import approved_application, approved_fallback

    return approved_application(vault, signals, sha) or approved_fallback(vault, signals, sha)


_LOG_ARGS = ("--no-renames", "--diff-merges=first-parent", f"--format={_RS}%H{_US}%cI{_US}%s{_US}", "--name-only")


def _log_records(raw: str) -> dict[str, tuple[datetime, str, tuple[str, ...]]]:
    """``git log`` output in :data:`_LOG_ARGS`' format → sha: (committer date, subject, the governance paths)."""
    from scout.changes.scan import _FULL_SHA_RE

    out: dict[str, tuple[datetime, str, tuple[str, ...]]] = {}
    for rec in raw.split(_RS):
        parts = rec.split(_US, 3)
        if len(parts) < 4 or not _FULL_SHA_RE.match(parts[0]):
            continue
        sha, when, subject, rest = parts
        try:
            ts = datetime.fromisoformat(when)
        except ValueError:
            continue
        files = tuple(sorted({p for p in rest.splitlines() if governed(p)}))
        if files:
            out[sha] = (ts, subject, files)
    return out


def _undo_excused(vault: Path, signals: Sequence[Signal], runs: _Runs, change_id: str) -> bool:
    """Whether putting change ``change_id``'s lines back needed no OK of its own: the owner asked for that undo, or
    the change was a run's own and went in outside the governance route. Undoing the owner's commit or an approved
    governance item changes what the owner decided. False whenever git can't say."""
    from scout.changes.governance import undo_requested
    from scout.changes.scan import _FULL_SHA_RE, _git, lane_of

    if undo_requested(signals, change_id):
        return True
    full = (
        _git(vault, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{change_id[4:]}^{{commit}}") or ""
    ).strip()
    if not _FULL_SHA_RE.match(full):
        return False
    subject = _git(vault, "log", "-1", "--format=%s", full, "--")
    if subject is None:
        return False
    lane = lane_of(subject.strip(), runs.get(full))
    return lane is not None and lane not in _EXEMPT_LANES and not came_through_pending(vault, signals, full)


def bypasses(
    vault: Path,
    signals: Sequence[Signal],
    *,
    since: datetime,
    now: datetime,
    runs: _Runs | None = None,
    cache: CommitCache | None = None,
) -> list[Bypass] | None:
    """Every run commit since ``since`` (merges too, newest first) that touched a governance surface outside the
    governance-pending route; see the module docstring for what is excused and how a commit is dated. None when git
    can't be read.

    ``runs`` is the run-commit ledger (read here when not given). With ``cache`` (scout.changes.commit_cache), the
    markers each commit hits are worked out once and kept (they depend on the commit alone), and so are the rows and
    file lists the excuses read; who approved what is read every time. The answer is the same as without it."""
    from scout.changes.commit_cache import MISSING
    from scout.changes.scan import _git, _Runs, derive, known_name_status, lane_of, name_statuses

    raw = _git(vault, "log", *_LOG_ARGS, f"--since={since.isoformat()}", "--", *PATHSPECS)
    if raw is None:
        return None
    records = _log_records(raw)
    runs = runs or _Runs(vault)
    # A run's commit the runner recorded is judged whatever dates the run gave it.
    recorded = [sha for sha in runs.recent(since) if sha not in records]
    for k in range(0, len(recorded), 500):
        more = _git(
            vault,
            "log",
            "--no-walk=unsorted",
            "--ignore-missing",
            *_LOG_ARGS,
            *recorded[k : k + 500],
            "--",
            *PATHSPECS,
        )
        if more is None:
            return None
        records.update(_log_records(more))
    candidates: list[tuple[str, datetime, str, str, tuple[str, ...]]] = []
    for sha, (ts, subject, files) in records.items():
        run = runs.get(sha)
        lane = lane_of(subject, run)
        if lane is None or lane in _EXEMPT_LANES:
            continue
        if run is not None and run.ts is not None and run.by in ("broker", "run"):
            ts = max(ts, run.ts)  # the runner's clock, when the commit's own says earlier
        candidates.append((sha, min(ts, now), lane, subject, files))
    if not candidates:
        return []
    # What each commit's change hits depends on the commit alone: kept by sha and the files it touched.
    known: dict[str, dict[str, set[str]]] = {}
    for sha, _, _, _, files in candidates:
        got = cache.get("hits", _hits_key(sha, files)) if cache is not None else MISSING
        if isinstance(got, dict) and set(got) == set(files) and all(isinstance(v, list) for v in got.values()):
            known[sha] = {path: set(found) for path, found in got.items()}
    specs = [
        f"{sha}{side}:{path}"
        for sha, _, _, _, files in candidates
        if sha not in known
        for path in files
        for side in ("^", "")
    ]
    blobs = _blobs(vault, specs)
    if blobs is None:
        return None
    hit: list[tuple[str, datetime, str, str, tuple[str, ...], dict[str, set[str]]]] = []
    for sha, ts, lane, subject, files in candidates:
        if sha in known:
            by_path = known[sha]
        else:
            by_path = {path: commit_hits(path, blobs[f"{sha}^:{path}"], blobs[f"{sha}:{path}"]) for path in files}
            if cache is not None:
                cache.put("hits", _hits_key(sha, files), {path: sorted(found) for path, found in by_path.items()})
        if any(by_path.values()):
            hit.append((sha, ts, lane, subject, files, by_path))
    if not hit:
        return []
    derived = derive(vault, [h[0] for h in hit], runs=runs, cache=cache)
    if derived is None:
        return None
    # The excuses read what each commit changed (scout.changes.governance): one git call for all of them.
    with known_name_status(vault, name_statuses(vault, [h[0] for h in hit], cache)):
        return _judged(vault, signals, runs, hit, derived)


def _hits_key(sha: str, files: Sequence[str]) -> str:
    return f"{sha}:{','.join(files)}"


def _judged(
    vault: Path,
    signals: Sequence[Signal],
    runs: _Runs,
    hit: Sequence[tuple[str, datetime, str, str, tuple[str, ...], dict[str, set[str]]]],
    derived: dict,
) -> list[Bypass]:
    """The commits in ``hit`` (each with the markers it hit) that nothing excuses, newest first."""
    out = []
    for sha, ts, lane, subject, files, by_path in hit:
        row = derived.get(sha)
        if (
            row is not None
            and row.kind == "rollback"
            and row.reverts
            and _undo_excused(vault, signals, runs, row.reverts)
        ):
            # Git confirmed it put that change's lines back in every brain file it touched (scout.changes.actions
            # .restores): only its config change, which an undo never makes, is still judged.
            by_path = {path: found for path, found in by_path.items() if path == CONFIG_FILE}
        reasons = sorted(set().union(*by_path.values()))
        if not reasons or came_through_pending(vault, signals, sha):
            continue
        out.append(Bypass(sha, ts, lane, subject, files, tuple(reasons)))
    out.sort(key=lambda b: b.ts, reverse=True)
    return out


@dataclass(frozen=True)
class Unstaged:
    """A governance file whose working copy is not what ``HEAD`` holds, or that git was told to stop watching."""

    path: str
    # "skip-worktree", "assume-unchanged", "ignored" (a .gitignore'd local rule), "gitlink" (a nested repository
    # committed in phases.local/), "not-a-rule" (something untracked in phases.local/ that isn't a rule: a nested
    # repository, a note), "not-a-file", or None for a plain uncommitted edit (an untracked local rule is one)
    flag: str | None
    reasons: tuple[str, ...]


_MAX_FILE = 4 * 1024 * 1024


def unstaged(vault: Path) -> list[Unstaged] | None:
    """What no commit shows: each governance file git was told to ignore (``skip-worktree`` or ``assume-unchanged``,
    which hide an edit from ``git status`` and every commit while the next run still reads it), is no longer a plain
    file, or has an uncommitted edit that hits a marker. A ``phases.local/`` rule git doesn't track counts too:
    assembly reads it all the same, so one never added is an uncommitted edit to nothing, and one ``.gitignore``
    keeps out of every commit is hidden like ``skip-worktree``. An uncommitted edit that hits none is not listed: a
    run mid-way through its work has those. None when git can't be read."""
    import stat as stat_

    from scout.changes.scan import _RULE_KINDS, _decode, _git, is_rule_path

    # Every path the pathspecs give is governed: the brain files, scout-config.yaml and all of phases.local/.
    listed = _git(vault, "ls-files", "-z", "-v", "-s", "--", *PATHSPECS)
    if listed is None:
        return None
    flags: dict[str, str | None] = {}
    for entry in filter(None, listed.split("\0")):
        head, _, path = entry.partition("\t")  # "<tag> <mode> <object> <stage>\t<path>"
        tag, _, rest = head.partition(" ")
        if rest.startswith("160000 "):
            flags[path] = "gitlink"  # another repository's commit: git never shows what its files say
        else:
            flags[path] = "skip-worktree" if tag.upper() == "S" else "assume-unchanged" if tag.islower() else None
    # Untracked rules one by one, so each is judged by what it says; anything else in phases.local/ as git's
    # --directory gives it, one entry per untracked folder (a nested repository is listed as its folder), so a
    # tree of thousands of files is one item. A folder holding only rules is the rules' listing, not an item.
    rule_specs = [f":(glob){OVERLAY_DIR}/{kind}/*.md" for kind in sorted(_RULE_KINDS)]
    for extra, flag_ in (((), None), (("--ignored",), "ignored")):
        others = ("ls-files", "-z", "--others", "--exclude-standard", *extra)
        rules = _git(vault, *others, "--", *rule_specs)
        loose = _git(vault, *others, "--directory", "--no-empty-directory", "--", OVERLAY_PATHSPEC)
        if rules is None or loose is None:
            return None
        for path in filter(None, rules.split("\0")):
            if is_rule_path(path):
                flags[path] = flag_
        for entry in filter(None, loose.split("\0")):
            path = entry.rstrip("/")
            if not (is_rule_path(path) or (entry.endswith("/") and _holds_only_rules(vault, path))):
                flags[path] = flag_ or "not-a-rule"
    heads = _blobs(vault, [f"HEAD:{path}" for path in flags])
    if heads is None:
        return None
    out = []
    for path in sorted(flags):
        flag = flags[path]
        try:
            info = (vault / path).lstat()
            plain = stat_.S_ISREG(info.st_mode) and info.st_size <= _MAX_FILE
            now_text = _decode((vault / path).read_bytes()) if plain else ""
        except FileNotFoundError:
            plain, now_text = True, ""  # deleted and not committed: judged as an edit to nothing
        except OSError:
            return None
        if not plain:
            flag = flag or "not-a-file"
        reasons = tuple(sorted(file_hits(path, heads[f"HEAD:{path}"], now_text))) if plain else ()
        if flag is not None or reasons:
            out.append(Unstaged(path, flag, reasons))
    return out


def _holds_only_rules(vault: Path, path: str) -> bool:
    """Whether the untracked folder ``path`` is ``phases.local`` or one of its kind folders, spelled exactly, holding
    nothing but rules assembly reads (and kind folders of them): then its rules are listed one by one already."""
    from scout.changes.scan import _RULE_KINDS, is_rule_path

    parts = path.split("/")
    if parts[0] != OVERLAY_DIR or len(parts) > 2 or (len(parts) == 2 and parts[1] not in _RULE_KINDS):
        return False
    try:
        with os.scandir(vault / path) as it:
            for e in it:
                rel = f"{path}/{e.name}"
                if e.is_dir(follow_symlinks=False) and len(parts) == 1 and _holds_only_rules(vault, rel):
                    continue
                if not (is_rule_path(rel) and e.is_file(follow_symlinks=False)):
                    return False
    except OSError:
        return False
    return True


def reason_words(reason: str) -> str:
    """A reason in the owner's words, for the wrap, the app and a summary line. Never a file name or a raw key."""
    kind, _, what = reason.partition(":")
    if kind == "config":
        return CONFIG_WORDS.get(what, "one of its settings")
    return {
        "privacy": "privacy rules",
        "engine-changes": "the rules for engine changes",
        "self-change-commits": "how its own changes are committed",
        "autonomy": "what it may change on its own",
        "rollback": "rollbacks and verdicts",
        "vault-git": "how it may use the vault's git",
        "guardrails": "its guardrails",
        "governance": "governance rules",
        "approval": "who approves what",
        "safety": "safety gates",
        "not-a-rule": "what sits among its local rules",
    }.get(what, "its own rules")


def summary_words(reasons: Sequence[str]) -> str:
    """One plain line for a flagged commit, from its reasons alone: the run wrote the commit's subject, and a subject
    can carry file names or say anything."""
    words = list(dict.fromkeys(reason_words(r) for r in reasons))
    if not words:
        return "Changed its own rules"
    shown = words[:3]
    listed = shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]
    return f"Changed {listed}" + (" and more" if len(words) > 3 else "")
