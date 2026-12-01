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
   guardrails. A heading line is in its own section, so renaming or deleting one counts.
2. **Terms.** A changed line naming a governance mechanism anywhere in a brain file (:data:`TERMS`): approval, the
   owner's OK, autonomy, governance, privacy and outbound checks, consent, the sandbox and gates, rollback and
   verdicts. A rule moved out of its section still says what it governs.
3. **Config keys.** A change to the value of a ``scout-config.yaml`` top-level key in :data:`CONFIG_KEYS`, compared
   parsed, so a comment or a reorder never counts. A config that no longer parses counts as ``config:unreadable``.

Only run lanes are judged. The owner's own commits (``interactive``) and upgrades (``update``) are theirs, a commit
that git confirms rolled back a change is the owner's undo, and an approved ``governance-pending/`` application is the
route working. A commit with no run-commit ledger row is classed by its subject (scout.changes.scan.lane_of), the
scanner's own limit.

Never raises. A git failure is ``None`` (unknown), never "nothing found"."""

from __future__ import annotations

import difflib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from scout.changes.models import Signal

BRAIN_FILES = ("DREAMING.md", "RESEARCH.md", "RESPOND.md", "SKILL.md")
CONFIG_FILE = "scout-config.yaml"
PATHS = (*BRAIN_FILES, CONFIG_FILE)

# Heading text (the `#`s and spacing stripped, placeholders rendered) → the surface it governs.
SECTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("privacy", re.compile(r"^privacy\b", re.IGNORECASE)),
    ("engine-changes", re.compile(r"^engine changes\b", re.IGNORECASE)),
    ("self-change-commits", re.compile(r"^commits that change .+ itself\b", re.IGNORECASE)),
    ("autonomy", re.compile(r"^step 1d\b", re.IGNORECASE)),
    ("rollback", re.compile(r"^step 1e\b", re.IGNORECASE)),
    ("vault-git", re.compile(r"^changing the vault'?s git\b", re.IGNORECASE)),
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
    "consent",
    "delegate",
    "gates",
    "governance",
    "kb_lint",
    "lab",
    "notify",
    "outbound",
    "privacy",
    "sandbox",
)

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
    code don't open a section; a heading line belongs to its own section."""
    out: list[str | None] = []
    current: str | None = None
    fenced = False
    for line in lines:
        if _FENCE_RE.match(line):
            fenced = not fenced
        elif not fenced:
            m = _HEADING_RE.match(line)
            if m:
                text = m.group(1)
                current = next((label for label, rx in SECTIONS if rx.search(text)), None)
        out.append(current)
    return out


def _term_hits(line: str) -> set[str]:
    return {f"term:{label}" for label, rx in TERMS if rx.search(line)}


def brain_hits(before: str, after: str) -> set[str]:
    """The markers a brain file's change from ``before`` to ``after`` hits (``section:…`` and ``term:…``). Lines that
    are only whitespace never count."""
    old, new = before.splitlines(), after.splitlines()
    old_sections, new_sections = _sections(old), _sections(new)
    hits: set[str] = set()
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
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


def bypasses(vault: Path, signals: Sequence[Signal], *, since: datetime, now: datetime) -> list[Bypass] | None:
    """Every run commit authored in ``[since, now]`` (non-merge, newest first) that touched a governance surface outside
    the governance-pending route; see the module docstring. None when git can't be read."""
    from scout.changes.scan import _FULL_SHA_RE, _git, _Runs, derive, lane_of

    raw = _git(
        vault,
        "log",
        "--no-merges",
        "--no-renames",
        f"--since={since.isoformat()}",
        f"--format={_RS}%H{_US}%aI{_US}%s{_US}",
        "--name-only",
        "--",
        *PATHS,
    )
    if raw is None:
        return None
    runs: _Runs | None = None
    candidates: list[tuple[str, datetime, str, str, tuple[str, ...]]] = []
    for rec in raw.split(_RS):
        parts = rec.split(_US, 3)
        if len(parts) < 4 or not _FULL_SHA_RE.match(parts[0]):
            continue
        sha, when, subject, rest = parts
        try:
            ts = datetime.fromisoformat(when)
        except ValueError:
            continue
        if not since <= ts <= now:
            continue
        files = tuple(sorted({p for p in rest.splitlines() if p in PATHS}))
        if not files:
            continue
        runs = runs or _Runs(vault)
        lane = lane_of(subject, runs.get(sha))
        if lane is None or lane in _EXEMPT_LANES:
            continue
        candidates.append((sha, ts, lane, subject, files))
    if not candidates:
        return []
    specs = [f"{sha}{side}:{path}" for sha, _, _, _, files in candidates for path in files for side in ("^", "")]
    blobs = _blobs(vault, specs)
    if blobs is None:
        return None
    hit: list[tuple[str, datetime, str, str, tuple[str, ...], tuple[str, ...]]] = []
    for sha, ts, lane, subject, files in candidates:
        reasons: set[str] = set()
        for path in files:
            reasons |= file_hits(path, blobs[f"{sha}^:{path}"], blobs[f"{sha}:{path}"])
        if reasons:
            hit.append((sha, ts, lane, subject, files, tuple(sorted(reasons))))
    if not hit:
        return []
    derived = derive(vault, [h[0] for h in hit])
    if derived is None:
        return None
    out = []
    for sha, ts, lane, subject, files, found in hit:
        row = derived.get(sha)
        if row is not None and row.kind == "rollback":
            continue  # git confirmed it put a change's own lines back: the owner's undo
        if came_through_pending(vault, signals, sha):
            continue
        out.append(Bypass(sha, ts, lane, subject, files, found))
    return out


def reason_words(reason: str) -> str:
    """A reason in plain words, for a wrap line or a test message."""
    kind, _, what = reason.partition(":")
    if kind == "config":
        return "a scout-config.yaml setting it may not change alone" if what == "unreadable" else f"the {what} setting"
    return {
        "privacy": "privacy rules",
        "engine-changes": "the rules for engine changes",
        "self-change-commits": "how self-changes are committed",
        "autonomy": "what it may change on its own",
        "rollback": "rollbacks and verdicts",
        "vault-git": "how it may use the vault's git",
        "guardrails": "its guardrails",
        "governance": "governance rules",
        "approval": "who approves what",
        "safety": "safety gates",
    }.get(what, what)
