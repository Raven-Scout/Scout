"""Reverse-map vault brain-file edits back into phase fragments.

`scoutctl phases backport` diffs a vault's assembled SKILL/DREAMING/RESEARCH
against the ``.scout-state/last-assembled/`` snapshot, locates each divergence
in its source ``phases/`` fragment, conservatively re-templatizes the added
text, and — gated on a round-trip check — writes the safe edits back into the
phase fragments so a future ``/scout-update`` re-render carries them forward
instead of sidecaring (Scout Open Question #10).

Design: docs/superpowers/specs/2026-06-16-scoutctl-phases-backport-design.md

The core functions here are pure (no disk I/O) so the reverse-mapping logic is
unit-testable; the CLI command (`scout.cli`) does config resolution, section
assembly, file writes, and reporting.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from scout.custom_connectors import CustomConnector
from scout.plural import count, noun
from scout.scripts.custom_assembly import render_custom_sections
from scout.scripts.phase_assembly import (
    BACKPORT_MARKER_PATTERN,
    backport_marker,
    parse_phase_file,
    render_template,
    select_sections,
)

# A marker line sitting directly above a section body (blank lines between allowed).
_MARKER_ABOVE_RE = re.compile(f"^{BACKPORT_MARKER_PATTERN}\\n\\s*\\Z", re.MULTILINE)

# Assembly source dirs + consumed-modes per brain file — mirrors
# bootstrap._assemble so back-port selection matches what assembly produced.
_ASSEMBLY_MAP: dict[str, tuple[tuple[str, ...], set[str]]] = {
    "SKILL": (("core", "connectors"), {"briefing", "consolidation"}),
    "DREAMING": (("core", "modes"), {"dreaming"}),
    "RESEARCH": (("core", "research"), {"research"}),
    "RESPOND": (("core", "respond"), {"respond"}),
}

# Template vars whose values are long/unique enough to reverse without false
# positives in prose. Reversing these is safe and keeps the fragment generic.
SAFE_VARS: tuple[str, ...] = (
    "USER_EMAIL",
    "USER_SLACK_ID",
    "GITHUB_USERNAME",
    "SCOUT_DIR",
    "SCOUTCTL_BIN",
    # The owner's comment handle (`Alex-Example`): the USER_NAME check misses it, since the name isn't a substring
    # of its fold. See `_reversible`: never its fallback `user`, nor a one-word name that is its own handle.
    "USER_HANDLE",
)

# Short/common values (an instance name, a user's first name, a date, a
# timezone) that appear legitimately in prose. Auto-replacing them would
# corrupt the fragment, so we
# never rewrite them; we only REPORT their presence so a human genericizes the
# line before it lands in the (public) engine. A hunk carrying any of these is
# downgraded to needs-review — never auto-written (which would leak instance data).
RISKY_VARS: tuple[str, ...] = (
    "USER_NAME",
    "INSTANCE_NAME",
    "INSTANCE_NAME_LOWER",
    "TIMEZONE",
    "PLATFORM",
    "TODAY_DATE",
    "MAX_BUDGET",
    "AUTO_UPDATE_ENABLED",
    "GITHUB_REPOS",
    # Also safe (above): reported only when it was left unreversed, so such a hunk is never auto-applied.
    "USER_HANDLE",
)

# Values a var takes that are ordinary words, never instance data: the handle's fallback is the word "user".
_GENERIC_VALUES: dict[str, frozenset[str]] = {"USER_HANDLE": frozenset({"user"})}


def _present(name: str, vars_: dict[str, str]) -> bool:
    """Whether ``name`` has a value worth matching: set, and not one of its generic words."""
    value = vars_.get(name)
    return bool(value) and value not in _GENERIC_VALUES.get(name, frozenset())


def _reversible(name: str, vars_: dict[str, str]) -> bool:
    """A safe var is reversed unless it is generic, or it is the (risky, prose-common) user name itself."""
    if not _present(name, vars_):
        return False
    return not (name == "USER_HANDLE" and vars_[name] == vars_.get("USER_NAME"))


@dataclass
class Hunk:
    """A contiguous block of lines added in ``live`` vs ``snapshot``."""

    added: list[str]
    anchor: str | None  # nearest non-empty preceding line — the insertion anchor
    is_replace: bool = False  # True if the diff opcode was 'replace' (a modified line), not a pure 'insert'
    lead: list[str] = field(default_factory=list)  # the blank lines between the anchor and ``added``
    at: int = 0  # index in the snapshot's lines where ``added`` goes (snapshot[at:] follows it)
    next_line: str | None = None  # the vault's line right after ``added`` (None at the end of the file)


@dataclass
class RenderedSection:
    """A phase section paired with its rendered (var-substituted) body."""

    phase_file: Path
    section_name: str
    raw_body: str  # source body, with {{VARS}}
    rendered_body: str  # what assembly produced (vars substituted)
    custom_key: str | None = None  # set for custom-connector sections; never back-ported


@dataclass
class HunkResult:
    """Outcome of trying to back-port one hunk."""

    status: str  # "applied" | "already" | "needs-review" | "unmapped"
    added: list[str]
    phase_file: Path | None = None
    section_name: str | None = None
    anchor: str | None = None
    retemplatized: list[str] | None = None
    risky_hits: list[str] = field(default_factory=list)
    reason: str = ""
    offset: int = 0  # lines between the anchor and where ``retemplatized`` goes, in the section


def retemplatize(
    lines: list[str],
    vars_: dict[str, str],
    safe: tuple[str, ...] = SAFE_VARS,
    risky: tuple[str, ...] = RISKY_VARS,
) -> tuple[list[str], list[str]]:
    """Reverse safe template vars in ``lines``; report (don't rewrite) risky ones.

    Returns ``(rewritten_lines, risky_var_names_present)``. Safe values are
    replaced longest-first so a value that is a substring of another doesn't
    get partially clobbered.
    """
    safe_pairs = sorted(
        ((k, vars_[k]) for k in safe if _reversible(k, vars_)),
        key=lambda kv: len(kv[1]),
        reverse=True,
    )
    out: list[str] = []
    for line in lines:
        for name, value in safe_pairs:
            line = line.replace(value, f"{{{{{name}}}}}")
        out.append(line)
    risky_hits = [k for k in risky if _present(k, vars_) and any(vars_[k] in ln for ln in out)]
    return out, risky_hits


def build_rendered_sections(
    phases_root: Path,
    kind: str,
    vars_: dict[str, str],
    enabled_connectors: set[str],
    *,
    custom: dict[str, CustomConnector] | None = None,
    inputs: dict[str, str] | None = None,
    wrap_channels: Collection[str] | None = None,
) -> list[RenderedSection]:
    """Assemble the per-section provenance for ``kind``, mirroring ``_assemble``.

    Same source dirs, mode filter, sorted glob, and connector gating as
    bootstrap's assembly, but it keeps each section's source file + raw and
    rendered bodies (which ``_assemble`` discards) so a diff hunk can be traced
    back to its fragment. Phase files that fail to parse are skipped, exactly as
    assembly skips them.
    """
    try:
        src_dirs, modes = _ASSEMBLY_MAP[kind]
    except KeyError:
        raise ValueError(f"unknown brain-file kind: {kind!r} (expected SKILL/DREAMING/RESEARCH/RESPOND)") from None
    out: list[RenderedSection] = []
    for dirname in src_dirs:
        src = phases_root / dirname
        if not src.exists():
            continue
        for phase_file in sorted(src.glob("*.md")):
            try:
                sections = parse_phase_file(phase_file)
            except (ValueError, yaml.YAMLError):
                continue
            for s in select_sections(
                sections, enabled_connectors=enabled_connectors, modes=modes, wrap_channels=wrap_channels
            ):
                out.append(
                    RenderedSection(
                        phase_file=phase_file,
                        section_name=s.name,
                        raw_body=s.body,
                        rendered_body=render_template(s.body, vars_),
                    )
                )
    for cs in render_custom_sections(phases_root.parent, kind, custom or {}, enabled_connectors, vars_, inputs or {}):
        out.append(
            RenderedSection(
                phase_file=cs.template,
                section_name=f"custom:{cs.connector_key}:{cs.activity}",
                raw_body=cs.raw_body,
                rendered_body=cs.rendered_body,
                custom_key=cs.connector_key,
            )
        )
    return out


def apply_to_phase_text(file_text: str, old_body: str, new_body: str) -> str:
    """Replace a section's ``old_body`` with ``new_body`` in a phase file's text.

    Section bodies are large, contiguous, unique blocks, so a single literal
    replace preserves frontmatter and every other section. Raises ``ValueError``
    if the body isn't present verbatim (guards against a stale match).
    """
    if old_body not in file_text:
        raise ValueError("section body not found verbatim in phase file — refusing to write")
    return file_text.replace(old_body, new_body, 1)


def mark_backported(file_text: str, body: str, date: str) -> str:
    """Put ``<!-- backported {date} -->`` on the line above a section's ``body`` in a phase file's text.

    A marker already there is replaced, not stacked, and keeps the later of the
    two dates: it says when the section last took a back-port. The parser drops
    the line (``phase_assembly``), so it never reaches an assembled brain file.
    Raises ``ValueError`` if ``body`` isn't present verbatim.
    """
    start = file_text.find(body)
    if start < 0:
        raise ValueError("section body not found verbatim in phase file — refusing to mark it")
    head = file_text[:start]
    if m := _MARKER_ABOVE_RE.search(head):
        date = max(date, m.group(1))
        head = head[: m.start()]
    return f"{head}{backport_marker(date)}\n{file_text[start:]}"


def diff_hunks(snapshot: str, live: str) -> list[Hunk]:
    """Return the added/changed line blocks in ``live`` relative to ``snapshot``.

    ``insert`` and ``replace`` opcodes are returned (the latter flagged via
    ``Hunk.is_replace``); ``delete`` opcodes are intentionally ignored — the
    back-port only carries forward *added* guidance, never removals (vault-side
    deletions are out of scope by design).
    """
    a = snapshot.splitlines()
    b = live.splitlines()
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    hunks: list[Hunk] = []
    for tag, i1, _i2, j1, j2 in sm.get_opcodes():
        if tag not in ("insert", "replace"):
            continue
        pos = next((k for k in range(j1 - 1, -1, -1) if b[k].strip()), None)
        hunks.append(
            Hunk(
                added=b[j1:j2],
                anchor=b[pos] if pos is not None else None,
                is_replace=(tag == "replace"),
                lead=b[pos + 1 : j1] if pos is not None else b[:j1],
                at=i1,
                next_line=b[j2] if j2 < len(b) else None,
            )
        )
    return hunks


def _unique_anchor_index(anchor: str, body: str) -> int | None:
    """Index of ``anchor`` in ``body`` iff it appears exactly once, else None."""
    lines = body.splitlines()
    hits = [i for i, ln in enumerate(lines) if ln == anchor]
    return hits[0] if len(hits) == 1 else None


def insert_after_anchor(
    raw_body: str, rendered_body: str, anchor: str, new_lines: list[str], *, offset: int = 0
) -> str:
    """Insert ``new_lines`` into ``raw_body`` ``offset`` lines below the line matching ``anchor``.

    The anchor is located in the *rendered* body; because ``render_template``
    substitutes single-line values it preserves a 1:1 line correspondence, so
    the same index applies to the raw body.
    """
    rendered_lines = rendered_body.splitlines()
    raw_lines = raw_body.splitlines()
    at = rendered_lines.index(anchor) + 1 + offset
    return "\n".join(raw_lines[:at] + new_lines + raw_lines[at:])


def already_written(after: list[str], lead: list[str], added: list[str], snapshot_rest: list[str]) -> int | None:
    """How many leading lines of ``added`` an earlier ``--apply`` already wrote, or None.

    ``after`` is what the section renders below the anchor now; at the last
    assembly it began ``lead + snapshot_rest[0]`` (the vault's next unchanged
    line). It still does → 0. It begins ``lead + added[:k] + snapshot_rest[0]``
    (an earlier back-port, before /scout-update refreshed the snapshot) → k.
    Anything else — the fragment changed some other way here, or the vault has
    since moved, removed or reworded a back-ported line — is None: no insertion
    point is safe, so the hunk goes to a person. Lines below the next unchanged
    one are not compared, so another edit lower in the section doesn't matter.
    """

    def begins(k: int) -> bool:
        expected = lead + added[:k] + snapshot_rest[:1]
        n = min(len(after), len(expected))
        return after[:n] == expected[:n]

    if begins(0):
        return 0
    if after[: len(lead)] != lead:
        return None
    body = after[len(lead) :]
    k = 0
    while k < len(added) and k < len(body) and body[k] == added[k]:
        k += 1
    return k if k and begins(k) else None


def plan_backport(snapshot: str, live: str, sections: list[RenderedSection], vars_: dict[str, str]) -> list[HunkResult]:
    """Map each divergence hunk to a phase section and classify its outcome.

    Status:
      - ``applied``      — pure insertion, mapped to one section, no risky vars, round-trip ✓
      - ``already``      — the section already renders the lines after the anchor (an earlier back-port)
      - ``needs-review`` — modified line (diff 'replace'), ambiguous anchor, risky var present, or round-trip miss
      - ``unmapped``     — anchor in no phase section (vault-only drift)
    """
    results: list[HunkResult] = []
    snapshot_lines = snapshot.splitlines()
    for hunk in diff_hunks(snapshot, live):
        if not hunk.anchor:
            results.append(HunkResult("needs-review", hunk.added, reason="no anchor (insertion at section start)"))
            continue

        matches = [s for s in sections if _unique_anchor_index(hunk.anchor, s.rendered_body) is not None]
        if not matches:
            results.append(
                HunkResult("unmapped", hunk.added, reason="anchor not found in any phase section (vault-only drift?)")
            )
            continue
        if len(matches) > 1:
            results.append(
                HunkResult("needs-review", hunk.added, reason=f"ambiguous anchor (matches {len(matches)} sections)")
            )
            continue

        sec = matches[0]
        if sec.custom_key is not None:
            # The template is shared by every connector and every user: an edit
            # inside a custom section belongs in that connector's entry instead.
            results.append(
                HunkResult(
                    "needs-review",
                    hunk.added,
                    phase_file=sec.phase_file,
                    section_name=sec.section_name,
                    anchor=hunk.anchor,
                    reason=(
                        f"inside custom connector {sec.custom_key!r} — change its entry in "
                        "connectors.custom.yaml (or re-add it with "
                        "`scoutctl connectors custom add --file <definition>`) instead"
                    ),
                )
            )
            continue
        if hunk.is_replace:
            # 'replace' = a modified line, not a pure insertion. The inserter
            # only adds lines after the anchor, so back-porting a replace would
            # leave the OLD line in the fragment alongside the new one (and the
            # containment round-trip check wouldn't catch it). Surface it for a
            # manual edit instead of corrupting the fragment.
            results.append(
                HunkResult(
                    "needs-review",
                    hunk.added,
                    phase_file=sec.phase_file,
                    section_name=sec.section_name,
                    anchor=hunk.anchor,
                    reason="modified line (diff 'replace') — edit the fragment manually so old text isn't left behind",
                )
            )
            continue

        # The section below the anchor must still be what the snapshot shows, or that plus
        # the block's first lines (an earlier --apply, before /scout-update refreshed the
        # snapshot). Those lines are never written again; only the rest of the block is.
        rendered = sec.rendered_body.splitlines()
        at = rendered.index(hunk.anchor)
        done = already_written(rendered[at + 1 :], hunk.lead, hunk.added, snapshot_lines[hunk.at :])
        if done is None:
            results.append(
                HunkResult(
                    "needs-review",
                    hunk.added,
                    phase_file=sec.phase_file,
                    section_name=sec.section_name,
                    anchor=hunk.anchor,
                    reason="the fragment below this anchor no longer matches the last assembly (an earlier "
                    "back-port the vault has since changed, or an edit to phases/) — back-port it by hand",
                )
            )
            continue
        left = len(rendered) - at - 1  # section lines below the anchor
        offset = len(hunk.lead) + done
        # At the section's end the parser drops trailing blank lines, so a block's own trailing
        # blank (a new paragraph before the next heading) is never in the fragment: once only
        # blank lines are left to write there, the block is already in.
        rest_blank = offset >= left and not any(ln.strip() for ln in hunk.added[done:])
        if done == len(hunk.added) or (done and rest_blank):
            results.append(
                HunkResult(
                    "already",
                    hunk.added,
                    phase_file=sec.phase_file,
                    section_name=sec.section_name,
                    anchor=hunk.anchor,
                    reason="already in phases/ (the snapshot catches up at the next /scout-update)",
                )
            )
            continue
        todo = hunk.added[done:]
        anchor = hunk.anchor

        retempl, risky = retemplatize(todo, vars_)
        if risky:
            results.append(
                HunkResult(
                    "needs-review",
                    todo,
                    phase_file=sec.phase_file,
                    section_name=sec.section_name,
                    anchor=anchor,
                    retemplatized=retempl,
                    risky_hits=risky,
                    reason=f"risky template {noun(len(risky), 'var')} in added text — genericize before writing",
                )
            )
            continue

        if offset > left:
            # The block starts past the section's last line (a new paragraph at its end): put
            # the blank lines the section lacks in front of it. Trailing blank lines go, since
            # the parser drops them and assembly puts one between sections.
            retempl = hunk.lead[left:] + retempl
            while retempl and not retempl[-1].strip():
                retempl.pop()
            offset = left

        # Round-trip: below the anchor, the edited section must render what the vault has — its
        # blank lead, the whole block, then the vault's next line — for as far as the section goes.
        # Where the section ends first, the vault must go on with exactly the one blank line that
        # assembly puts between sections.
        edited_raw = insert_after_anchor(sec.raw_body, sec.rendered_body, anchor, retempl, offset=offset)
        below = render_template(edited_raw, vars_).splitlines()[at + 1 :]
        want = hunk.lead + hunk.added + ([hunk.next_line] if hunk.next_line is not None else [])
        rest = want[len(below) :]
        one_blank = not rest or (not rest[0].strip() and all(ln.strip() for ln in rest[1:2]))
        if below[: len(want)] == want[: len(below)] and one_blank:
            results.append(
                HunkResult(
                    "applied",
                    todo,
                    phase_file=sec.phase_file,
                    section_name=sec.section_name,
                    anchor=anchor,
                    retemplatized=retempl,
                    reason=f"round-trip ✓ ({count(done, 'line')} already in phases/)" if done else "round-trip ✓",
                    offset=offset,
                )
            )
        else:
            results.append(
                HunkResult(
                    "needs-review",
                    todo,
                    phase_file=sec.phase_file,
                    section_name=sec.section_name,
                    anchor=anchor,
                    retemplatized=retempl,
                    reason="round-trip mismatch — would not re-assemble to the vault line",
                )
            )
    return results


def combine_applied(per_kind: list[list[HunkResult]]) -> list[HunkResult]:
    """The applied hunks of every brain file, each edit once.

    A core fragment is assembled into more than one brain file, so the same
    vault edit can be planned once per kind: same fragment, section, anchor
    and lines. Applying it twice would duplicate the lines.
    """
    seen: set[tuple[Path | None, str | None, str | None, int, tuple[str, ...]]] = set()
    out: list[HunkResult] = []
    for results in per_kind:
        for r in results:
            key = (r.phase_file, r.section_name, r.anchor, r.offset, tuple(r.retemplatized or ()))
            if key not in seen:
                seen.add(key)
                out.append(r)
    return out


def bundle_files(
    applied: list[HunkResult], sections: list[RenderedSection], *, date: str | None = None
) -> dict[Path, tuple[str, str]]:
    """The back-port bundle: each phase file the ``applied`` hunks edit → ``(current text, text to write)``.

    Exactly what ``--apply`` writes. Reads each phase file once. With ``date``,
    each edited section gets its ``<!-- backported {date} -->`` line (``mark_backported``).
    """
    sec_by_key = {(s.phase_file, s.section_name): s for s in sections}
    by_file: dict[Path, dict[str, list[HunkResult]]] = {}
    for r in applied:
        if r.phase_file is None or r.section_name is None:
            continue  # an applied hunk always round-tripped into a fragment
        by_file.setdefault(r.phase_file, {}).setdefault(r.section_name, []).append(r)
    bundle: dict[Path, tuple[str, str]] = {}
    for pf, by_section in by_file.items():
        old = text = pf.read_text(encoding="utf-8")
        for section_name, rs in by_section.items():
            sec = sec_by_key[(pf, section_name)]
            edits = [
                (r.anchor, r.retemplatized, r.offset)
                for r in rs
                if r.anchor is not None and r.retemplatized is not None
            ]
            new_body = apply_section_edits(sec.raw_body, sec.rendered_body, edits)
            text = apply_to_phase_text(text, sec.raw_body, new_body)
            if date is not None:
                text = mark_backported(text, new_body, date)
        bundle[pf] = (old, text)
    return bundle


def bundle_privacy_hits(vault: Path, bundle: dict[Path, tuple[str, str]]) -> list[tuple[Path, list[int]]]:
    """``(phase file, line numbers)`` of the bundle's added lines that name a private note of ``vault``.

    ``check_outbound(..., "public_repo")`` (#453, spec §8.4): the plugin repo is
    public. Only added lines count, so a fragment that already used a word that
    happens to be a private slug isn't refused for it. Line numbers only: the
    caller must not print the lines.
    """
    from scout.kb.lint_rules import added_line_numbers
    from scout.kb.outbound import check_outbound

    hits: list[tuple[Path, list[int]]] = []
    for pf, (old, new) in sorted(bundle.items()):
        added = added_line_numbers(old, new)
        lines = [n for n in check_outbound(vault, new, "public_repo") if n in added]
        if lines:
            hits.append((pf, lines))
    return hits


def apply_section_edits(raw_body: str, rendered_body: str, edits: list[tuple[str, list[str], int]]) -> str:
    """Apply multiple ``(anchor, new_lines, offset)`` inserts to one section's raw body.

    Each goes ``offset`` lines below its anchor's line. Inserts are applied in
    descending position order so each insertion does not shift the positions
    of edits still to be applied.
    """
    rendered_lines = rendered_body.splitlines()
    raw_lines = raw_body.splitlines()
    resolved = sorted(
        ((rendered_lines.index(anchor) + 1 + offset, new_lines) for anchor, new_lines, offset in edits),
        key=lambda t: t[0],
        reverse=True,
    )
    for at, new_lines in resolved:
        raw_lines[at:at] = new_lines
    return "\n".join(raw_lines)
