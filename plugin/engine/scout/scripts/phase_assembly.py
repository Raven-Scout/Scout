"""Phase file parsing, selection, and template rendering.

Phase files (under ``~/scout-plugin/phases/{core,connectors,modes,research}/``)
have YAML frontmatter and may contain multiple sections separated by ``---``
fences with their own frontmatter blocks. The bootstrap pipeline uses this
module to assemble SKILL.md / DREAMING.md / RESEARCH.md from phase files
based on which connectors the user has enabled.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from scout.plural import noun
from scout.scripts.connector_probes import normalize_connector_keys

# Connectors whose ``slot: notification`` section carries the run's wrap message.
# With no ``notify.wrap_channels`` in scout-config.yaml, every enabled one gets it.
WRAP_CHANNELS = ("slack", "telegram")

# Where a section can run, named by its ``runs_in`` list. No mark means the laptop only.
RUN_TARGETS = ("laptop", "agnes")

# The keys a section's frontmatter is read for. A near miss of one is refused: a misspelled
# ``runs_in`` must not read as "no mark". Unrelated keys are ignored.
_SECTION_KEYS = ("phase", "name", "slot", "mode", "requires", "runs_in")


# Which sections make up each brain file: the folders under phases/, in order, and the run modes that read the file.
# SKILL.md is read by briefings and consolidations, the others by one kind of run each.
ASSEMBLY_MAP: dict[str, tuple[tuple[str, ...], frozenset[str]]] = {
    "SKILL": (("core", "connectors"), frozenset({"briefing", "consolidation"})),
    "DREAMING": (("core", "modes"), frozenset({"dreaming"})),
    "RESEARCH": (("core", "research"), frozenset({"research"})),
    "RESPOND": (("core", "respond"), frozenset({"respond"})),
}
SHORT_FOLDER = "short"
# scout-config.yaml's ``instructions.short``: which kinds of scheduled run follow the short instructions
# (``phases/short/``), and the brain file each one reads. Runs that answer the owner's messages have no short text.
SHORT_KINDS = {"daily": "SKILL", "nightly": "DREAMING", "research": "RESEARCH"}


def assembly_sources(kind: str, short: Collection[str] = ()) -> tuple[tuple[str, ...], frozenset[str]]:
    """``(folders under phases/, modes)`` that brain file ``kind`` is assembled from. ``short`` is the vault's
    ``instructions.short``: a file it names takes every section from ``phases/short/``, none from the full folders."""
    try:
        folders, modes = ASSEMBLY_MAP[kind]
    except KeyError:
        raise ValueError(f"unknown brain-file kind: {kind!r} (expected {'/'.join(ASSEMBLY_MAP)})") from None
    return ((SHORT_FOLDER,) if any(SHORT_KINDS[k] == kind for k in short) else folders), modes


def parse_short_instructions(value: object) -> frozenset[str]:
    """Validate scout-config.yaml's ``instructions.short``: a list drawn from ``SHORT_KINDS``, empty when unset.
    Anything else raises ``ValueError``, so a typo can't silently leave a run on the other text."""
    if value is None:
        return frozenset()
    known = ", ".join(SHORT_KINDS)
    if not isinstance(value, list):
        raise ValueError(f"instructions.short must be a list of any of {known}; got {value!r}")
    if unknown := [v for v in value if v not in SHORT_KINDS]:
        raise ValueError(f"instructions.short: unknown {', '.join(map(repr, unknown))}; expected any of {known}")
    return frozenset(value)


def parse_wrap_channels(value: object) -> frozenset[str] | None:
    """Validate scout-config.yaml's ``notify.wrap_channels``.

    ``None`` (key unset) means "every enabled wrap channel". Otherwise it must be
    a non-empty list drawn from ``WRAP_CHANNELS``; anything else raises
    ``ValueError`` so a typo can't silently drop the wrap.
    """
    if value is None:
        return None
    if not isinstance(value, list) or not value:
        raise ValueError(f"notify.wrap_channels must be a non-empty list of {', '.join(WRAP_CHANNELS)}; got {value!r}")
    unknown = [v for v in value if v not in WRAP_CHANNELS]
    if unknown:
        raise ValueError(
            f"notify.wrap_channels: unknown {noun(len(unknown), 'channel')} {', '.join(map(repr, unknown))}; "
            f"expected any of {', '.join(WRAP_CHANNELS)}"
        )
    return frozenset(value)


def wrap_channels_problem(wrap_channels: Collection[str] | None, enabled_connectors: Collection[str]) -> str | None:
    """Why a vault's ``notify.wrap_channels`` choice leaves its runs with no wrap, or None.

    The choice only narrows the enabled wrap channels, so naming none that is
    enabled assembles no notification section at all: the run finishes, exits 0
    and sends nothing (#559). ``enabled_connectors`` may hold legacy or roster
    spellings (``notify:telegram``).
    """
    if wrap_channels is None or set(wrap_channels) & normalize_connector_keys(set(enabled_connectors)):
        return None
    return (
        f"scout-config.yaml: notify.wrap_channels ({', '.join(sorted(wrap_channels))}) "
        f"names no enabled connector among {', '.join(WRAP_CHANNELS)}: runs will send no wrap notification"
    )


@dataclass(frozen=True)
class PhaseSection:
    """One frontmatter+body section of a phase file."""

    phase: str
    name: str
    slot: str
    mode: list[str]
    requires: str | None
    body: str
    runs_in: list[str] = field(default_factory=lambda: ["laptop"])


_FRONTMATTER_FENCE = "---"

# `scoutctl phases backport --apply` puts this line first in each section body it
# writes (#170), so a fragment shows which sections came from a vault and when.
# It is provenance for people reading phases/, not run guidance: the parser drops
# it (first body line only), so assembly, the brain-size pins, `bootstrap drift`
# and the upgrade's 3-way merge never see it.
BACKPORT_MARKER_PATTERN = r"<!--[ \t]*backported[ \t]+(\d{4}-\d{2}-\d{2})[ \t]*-->[ \t]*"
BACKPORT_MARKER_RE = re.compile(f"^{BACKPORT_MARKER_PATTERN}$")


def backport_marker(date: str) -> str:
    """The marker line for a back-port on ``date`` (``YYYY-MM-DD``)."""
    return f"<!-- backported {date} -->"


def _strip_backport_marker(body: str) -> str:
    """``body`` (already stripped of surrounding newlines) without a leading marker line."""
    first, _sep, rest = body.partition("\n")
    return rest.strip("\n") if BACKPORT_MARKER_RE.match(first) else body


def parse_phase_file(path: Path) -> list[PhaseSection]:
    """Return all sections in a phase file (single or multi).

    Raises ``ValueError`` if the file does not start with a frontmatter fence,
    if a frontmatter block is malformed, if ``mode`` / ``requires`` have
    unexpected types, if ``runs_in`` isn't a non-empty list of ``RUN_TARGETS``,
    or if a section has a key that looks like a misspelling of one it is read for.
    """
    text = path.read_text(encoding="utf-8")
    if not text.startswith(_FRONTMATTER_FENCE):
        raise ValueError(f"{path}: phase file must start with '---' frontmatter fence")

    # Split on lines that are exactly "---" (frontmatter delimiter).
    # Multi-section files have alternating frontmatter blocks and bodies:
    #   ---\n<frontmatter>\n---\n<body>\n---\n<frontmatter>\n---\n<body>\n...
    parts = re.split(r"^---\s*$", text, flags=re.MULTILINE)
    # parts[0] is the leading empty string before the first '---'.
    # Then alternating: frontmatter, body, frontmatter, body, ...
    sections: list[PhaseSection] = []
    i = 1
    while i < len(parts):
        fm_text = parts[i]
        # Body is the next part; may be absent for a corrupt/trailing fence.
        body = parts[i + 1] if i + 1 < len(parts) else ""
        i += 2
        # Skip empty junk sections (trailing '---' fence is a common editor artifact).
        if not fm_text.strip() and not body.strip():
            continue

        fm = yaml.safe_load(fm_text) or {}

        section_id = fm.get("name") or f"section at index {(i // 2)}"

        for key in fm:
            if key in _SECTION_KEYS:
                continue
            spelled = str(key).lower().replace("-", "_")
            if near := difflib.get_close_matches(spelled, _SECTION_KEYS, n=1, cutoff=0.8):
                raise ValueError(f"{path} [{section_id}]: unknown frontmatter key {key!r}; did you mean {near[0]!r}?")

        # Validate and normalise ``mode``: must be a list of strings (or absent).
        raw_mode = fm.get("mode")
        if raw_mode is None:
            mode: list[str] = []
        elif isinstance(raw_mode, list):
            mode = [str(m) for m in raw_mode]
        elif isinstance(raw_mode, str):
            raise ValueError(
                f"{path} [{section_id}]: 'mode' must be a YAML list, got {type(raw_mode).__name__}. "
                "Wrap in brackets: [briefing]"
            )
        else:
            raise ValueError(f"{path} [{section_id}]: 'mode' must be a YAML list, got {type(raw_mode).__name__}")

        # Validate ``requires``: must be a string or null, not a list.
        raw_requires = fm.get("requires")
        if raw_requires is None:
            requires: str | None = None
        elif isinstance(raw_requires, str):
            requires = raw_requires
        else:
            raise ValueError(
                f"{path} [{section_id}]: 'requires' must be a string or null, got {type(raw_requires).__name__}"
            )

        # Validate ``runs_in``: a mistake here must not move a section between targets.
        runs_in = fm.get("runs_in")
        if runs_in is None:
            runs_in = ["laptop"]
        elif not isinstance(runs_in, list) or not runs_in or any(t not in RUN_TARGETS for t in runs_in):
            raise ValueError(
                f"{path} [{section_id}]: 'runs_in' must be a non-empty YAML list of "
                f"{', '.join(RUN_TARGETS)}; got {runs_in!r}"
            )

        # Validate ``phase``: must be present and non-empty.
        phase_val = str(fm.get("phase", "")).strip()
        if not phase_val:
            raise ValueError(f"{path} [{section_id}]: 'phase' field is required and must be non-empty")

        sections.append(
            PhaseSection(
                phase=phase_val,
                name=str(fm.get("name", "")),
                slot=str(fm.get("slot", "")),
                mode=mode,
                requires=requires,
                body=_strip_backport_marker(body.strip("\n")),
                runs_in=runs_in,
            )
        )
    return sections


def select_sections(
    sections: list[PhaseSection],
    *,
    enabled_connectors: set[str],
    slot: str | None = None,
    modes: set[str] | None = None,
    wrap_channels: Collection[str] | None = None,
    target: str = "laptop",
) -> list[PhaseSection]:
    """Filter sections by target, connector, slot, and mode.

    Kept when ALL of the following hold:
      - ``target`` is in the section's ``runs_in``
      - ``requires`` is null OR is an enabled connector. The match is exact:
        ``BootstrapConfig`` normalizes legacy and roster spellings
        (``CONNECTOR_KEY_ALIASES``) before any caller gets here
      - ``slot`` is None OR matches the section's slot
      - ``modes`` is None OR the section's mode is empty (applies to every
        target) OR the section's mode list intersects ``modes``
      - ``wrap_channels`` is None OR the section is not a wrap section (a
        ``notification`` slot gated on a ``WRAP_CHANNELS`` connector) OR its
        connector is one of ``wrap_channels``

    The ``modes`` filter exists so a phase declared ``mode: [briefing]``
    doesn't leak into a DREAMING.md assembly. Empty/absent mode means
    "applies to every assembly target" (back-compat: phases authored
    before mode filtering was enforced).
    """
    if target not in RUN_TARGETS:
        raise ValueError(f"unknown target {target!r}; expected any of {', '.join(RUN_TARGETS)}")
    out: list[PhaseSection] = []
    for s in sections:
        if target not in s.runs_in:
            continue
        if s.requires is not None and s.requires not in enabled_connectors:
            continue
        if (
            wrap_channels is not None
            and s.slot == "notification"
            and s.requires in WRAP_CHANNELS
            and s.requires not in wrap_channels
        ):
            continue
        if slot is not None and s.slot != slot:
            continue
        if modes is not None and s.mode and not set(s.mode) & modes:
            continue
        out.append(s)
    return out


_VAR_RE = re.compile(r"\{\{(\w+)\}\}")


def render_template(text: str, variables: dict[str, str]) -> str:
    """Replace ``{{VAR}}`` with ``variables[VAR]``; unknown vars become ""."""
    return _VAR_RE.sub(lambda m: variables.get(m.group(1), ""), text)
