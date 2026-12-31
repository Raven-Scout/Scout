"""Shared two-level scanner for the vault's ``scout-config.yaml``.

Both :mod:`scout.scripts.budget_check` and :mod:`scout.scripts.heartbeat` read a
handful of scalar knobs out of the vault config on a hot path where importing
pyyaml is not worth the startup cost, so each carried its own ``grep``-shaped
line scanner. Keeping two copies let them drift: heartbeat learned the nested
``off_peak: {start, end}`` shape the template writes while budget_check stayed
flat, and a flat scanner is **parent-blind** — it matches ``key: value`` at any
indentation under any parent, so an unrelated subtree can set the budget and a
duplicate key silently wins by being last.

That blindness matters because ``scout-config.yaml`` is not a single-purpose
override file: it doubles as bootstrap state (version stamps, connectors,
schedule, plan), written by several producers, with many subtrees.

So the rule here is explicit about parentage:

* **nested keys** match only as ``(section, key)`` — a direct child of its expected
  top-level section. ``plan.rate_limit_window_hours`` is set by ``plan:`` and by
  nothing else. A deeper block inside the section (``budget.per_runtime``) is
  passed over, and the section's own keys after it still count.
* **flat keys** match only at top level (no indent), for hand-written override
  files that predate the nested shape.

An indented key under the wrong parent matches nothing, which is the whole
point. Values are returned as raw strings; each caller casts and validates.

A section written on its own line (``budget: {daily_usd: 7}``) is read too, by
pyyaml: imported only for a wanted section written that way, so the usual file
costs nothing extra.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping

# A key at the start of a line, after any indent; quotes around it are allowed.
_KEY_LINE_RE = re.compile(r"""^\s*(["']?)([A-Za-z_][A-Za-z0-9_]*)\1\s*:(.*)$""")
# What may follow the colon of a scalar: the value, then an optional comment.
_VALUE_RE = re.compile(r"^\s*([^#\s][^#]*?)\s*(?:#.*)?$")


def top_level_key(line: str) -> tuple[str, str] | None:
    """``(key, rest)`` of a line that opens a top-level key, else None. ``rest`` is what follows the colon, stripped,
    and empty when that is only a comment: the key opens a block."""
    line = line.removeprefix("\ufeff")  # a file saved as "UTF-8 with BOM"
    if not line or line[0].isspace() or (m := _KEY_LINE_RE.match(line)) is None:
        return None
    rest = m.group(3).strip()
    return m.group(2), "" if rest.startswith("#") else rest


def section_end(lines: list[str], start: int) -> int:
    """Index of the line that opens the next top-level entry after ``start``, or ``len(lines)``.

    A closing bracket at the left margin belongs to a mapping opened above it, and a comment or blank line to nothing.
    """
    for i in range(start + 1, len(lines)):
        if lines[i].strip() and lines[i][0] not in " \t#}]":
            return i
    return len(lines)


def _inline_entries(lines: list[str], start: int, section: str) -> list[tuple[str, str | None]]:
    """The direct children of a section whose value starts on its own line (a ``{…}`` mapping), read by pyyaml.

    The section's own lines first, so a mistake elsewhere in the file can't hide it; then the whole file, for a value
    that needs the rest of it. Values stay as written: nothing is converted. Empty when it isn't a mapping.
    """
    import yaml

    for text in ("\n".join(lines[start : section_end(lines, start)]), "\n".join(lines)):
        try:
            root = yaml.compose(text, Loader=yaml.SafeLoader)
        except Exception:  # noqa: BLE001 - YAMLError, or RecursionError on deep nesting: it can't be read
            continue
        if not isinstance(root, yaml.MappingNode):
            continue
        for key, value in reversed(root.value):
            if not isinstance(key, yaml.ScalarNode) or key.value != section or not isinstance(value, yaml.MappingNode):
                continue
            return [
                (k.value, v.value if isinstance(v, yaml.ScalarNode) and v.value else None)
                for k, v in value.value
                if isinstance(k, yaml.ScalarNode)
            ]
    return []


def _entries(text: str, sections: Collection[str]) -> list[tuple[str | None, str, str | None]]:
    """``(section, key, raw value)`` for every top-level key (section None) and every direct child of ``sections``, in
    file order. The value is None for a key that has none, or whose value isn't a scalar on its line."""
    out: list[tuple[str | None, str, str | None]] = []
    lines = text.removeprefix("\ufeff").splitlines()  # a file saved as "UTF-8 with BOM"
    section: str | None = None
    child_indent: int | None = None

    for i, line in enumerate(lines):
        content = line.lstrip()
        if not content or content[0] == "#":
            continue
        indent = len(line) - len(content)
        if indent == 0:
            section = child_indent = None
        else:
            if section is None:
                continue
            # The first child sets the block's indent; anything deeper belongs to one of its children.
            if child_indent is None or indent < child_indent:
                child_indent = indent
            elif indent > child_indent:
                continue
        m = _KEY_LINE_RE.match(line)
        if m is None:
            continue
        key = m.group(2)
        value = _VALUE_RE.match(m.group(3))
        out.append((section, key, value.group(1) if value else None))
        if indent == 0 and key in sections:
            rest = m.group(3).strip()
            if not rest or rest[0] == "#":
                section = key
            else:
                out += [(key, k, raw) for k, raw in _inline_entries(lines, i, key)]
    return out


def section_keys(text: str, section: str) -> list[str]:
    """The keys written directly under the top-level ``section``, in file order."""
    return [key for parent, key, _ in _entries(text, (section,)) if parent == section]


def scan_overrides(
    text: str,
    *,
    flat_keys: Mapping[str, str] | None = None,
    nested_keys: Mapping[tuple[str, str], str] | None = None,
) -> dict[str, str]:
    """Map config text to ``{field_name: raw_value}``.

    ``flat_keys`` maps a top-level ``yaml_key`` to a field name; ``nested_keys``
    maps ``(section, yaml_key)`` to a field name. Keys that match neither rule —
    including a nested key found under the wrong parent — are ignored.
    """
    flat = flat_keys or {}
    nested = nested_keys or {}
    out: dict[str, str] = {}
    for section, key, raw_value in _entries(text, {parent for parent, _ in nested}):
        field_name = flat.get(key) if section is None else nested.get((section, key))
        if field_name is not None and raw_value is not None:
            out[field_name] = raw_value.strip().strip("\"'")
    return out
