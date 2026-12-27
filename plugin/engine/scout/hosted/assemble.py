"""The instructions for a briefing run hosted on Agnes.

A laptop run follows SKILL.md, assembled from ``phases/core`` and ``phases/connectors``. This builds the text for the
same briefing run by an agent on Agnes, from the sections of those two folders whose ``runs_in`` names ``agnes``, plus
``phases/agnes/``. Sharing the sections is what keeps the two from drifting apart.

The text is one document in the order the agent works (:data:`_PARTS`), not in file order. ``phases/agnes/
connectors.yaml`` lists the connections and their tools; a tool name in a shared section becomes "`<tool>` of the
<connection> connection", because each Agnes instance names its sources its own way.

A mistake in the shipped phases (a laptop tool left in, a tool nobody listed, a missing or misplaced section) raises
:class:`~scout.errors.ConfigError`. What an owner's vault brings never does: their ``phases.local/SKILL`` rules are
added as written, and a connector that a run on Agnes can't read is left out. Both are named in ``warnings``.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

import yaml

from scout import layout
from scout.errors import ConfigError
from scout.scripts import brain_overlay
from scout.scripts.bootstrap import BootstrapConfig, _template_vars
from scout.scripts.phase_assembly import PhaseSection, parse_phase_file, render_template, select_sections
from scout.scripts.privacy_migrate import _StrictLoader

MAX_BYTES = 80_000

# The text's parts, each a list of (folder under phases/, slot). Within a part, sections with no ``requires`` come
# first, then each connector's together; a connector's sections follow the order given here, then file order.
_START = (
    (("agnes", "start"),),
    (("core", "privacy"),),
    (("core", "setup"),),
    (("agnes", "read"), ("connectors", "query"), ("connectors", "inbound-scan"), ("agnes", "query")),
    (("core", "cross-check"), ("agnes", "cross-check")),
    (("agnes", "kb-guidelines"), ("core", "kb-guidelines")),
    (("core", "action-items"),),
)
_END = ((("agnes", "write"),),)  # after the owner's own rules
_PARTS = (*_START, *_END)
_FOLDERS = ("core", "connectors", "agnes")
_PER_CONNECTOR = {("agnes", "query")}  # with every place in ``connectors``: only filled when a connector is on

# Laptop paths in shared sections. ``prepare`` puts both files in the output folder. One inside a longer path stays
# and is then an error (_LAPTOP_ONLY): `{{SCOUT_DIR}}/scripts/scoutctl` cut short would name a file that isn't there.
# The shared sections name the scripts where layout v2 keeps them (``scout/scripts/``).
_PATHS = {
    ".scout-cache/session-context.json": "session-context.json",
    ".scout-cache/kb-filter.md": "kb-filter.md",
    "scout/scripts/scoutctl": "{{SCOUTCTL}}",
    "scripts/scoutctl": "{{SCOUTCTL}}",
    "scoutctl": "{{SCOUTCTL}}",
}

UNQUOTABLE = re.compile(r'["$`\\\r\n]')  # what a path between double quotes in a shell command can't hold

_VAR = re.compile(r"\{\{(\w+)\}\}")
_CALL = r"(?:\([^`\n]*\))?"
# A tool by its first word. The words in the second group also start field names (`read_at`, `label_ids`), so a last
# part that only a field has doesn't count. The last group is for names like `ListIssues`.
_TOOL_LIKE = re.compile(
    r"(?<![\w-])(?:"
    r"(?:gcal|list|get|save|send|create|update|delete|fetch|find|respond|suggest|add|remove|trash|upload|download|copy"
    r"|shared)_[a-z0-9_]+"
    r"|(?:slack|gmail|search|read|pull|query|post|merge|label|unlabel|mark|reply|forward|edit|move|archive|schedule)_"
    r"(?!(?:ids?|at|by|to|to_text|url|key|names?|date|time|type|count|number|only|state|state_status|status"
    r"|channels|user_id|confirmation|\d+)(?!\w))[a-z0-9_]+"
    r"|issue_(?:read|write)(?!\w)"
    r"|(?:Bulk)?(?:Add|Aggregate|Create|Delete|Describe|Edit|Enable|Extract|Fetch|Find|Get|List|Merge|Pin|Post|Query|Read"
    r"|Remove|Resolve|Restore|Retire|Retrieve|Save|Search|Send|Set|Share(?!Point)|Submit|Update|Upsert)[A-Z][a-z]\w*)"
)
_LAPTOP_ONLY = re.compile(
    r"mcp__\w+|\b(?:ToolSearch|WebSearch|WebFetch|materialize-daily-file|precommit|osascript)\b|(?<![\w-])gh(?![\w-])"
    r"|\bgit\s+(?:-C\s+\S+\s+)?(?:commit|push)\b|\b(?:Read|Edit|Write)`?\s+tools?\b"
    r"|\baction-items\s+materialize\b|\.scout-cache\b|scripts/scoutctl(?![\w-])"
)


@dataclass(frozen=True)
class AssembledBriefing:
    text: str
    connectors: list[str]  # the enabled connectors the text reads
    warnings: list[str]


@dataclass(frozen=True)
class HostedConnector:
    key: str
    connection: str
    tools: dict[str, str]  # every name a section may use -> the tool's name on Agnes


@dataclass(frozen=True)
class _Tools:
    connectors: dict[str, HostedConnector]
    own: frozenset[str]  # Agnes's own tools, of no connection

    def names(self) -> dict[str, str]:
        return {name: tool for c in self.connectors.values() for name, tool in c.tools.items()}


def _load_tools(path: Path) -> _Tools:
    """``phases/agnes/connectors.yaml``. A tool or laptop name listed for two connections is refused: the text
    could not say which one is meant."""

    def bad(why: str) -> ConfigError:
        return ConfigError(f"{path}: {why}")

    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_StrictLoader)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise bad(" ".join(str(e).split())) from None
    entries = data.get("connectors") if isinstance(data, dict) else None
    if not isinstance(entries, dict):
        raise bad("`connectors` must be a mapping")
    own = data.get("agnes_tools") or []
    if not _names(own):
        raise bad("`agnes_tools` must be a list of tool names")
    connectors: dict[str, HostedConnector] = {}
    seen: dict[str, str] = {tool: "agnes_tools" for tool in own}
    for key, entry in entries.items():
        if not isinstance(key, str):
            raise bad(f"{key}: a connector's key must be text")
        connection = entry.get("connection") if isinstance(entry, dict) else None
        if not isinstance(connection, str) or not connection:
            raise bad(f"{key}: `connection` must name the connection")
        listed = entry.get("tools")
        if not isinstance(listed, dict) or not listed:
            raise bad(f"{key}: `tools` must map each tool to the laptop's other names for it")
        tools: dict[str, str] = {}
        for tool, others in listed.items():
            if not isinstance(tool, str):
                raise bad(f"{key}: {tool}: a tool's name must be text")
            if not _names(others):
                raise bad(f"{key}: {tool}: the laptop's other names for it must be a list, like [name]")
            for name in (tool, *others):
                if name in seen:
                    raise bad(f"{name} is listed twice ({seen[name]}, {key})")
                seen[name] = key
                tools[name] = tool
        connectors[key] = HostedConnector(key, connection, tools)
    return _Tools(connectors, frozenset(own))


def _names(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(name, str) and name for name in value)


def _sections(
    phases: Path, enabled: set[str], known: Collection[str]
) -> list[tuple[tuple[int, str, int], PhaseSection]]:
    """Every section the briefing uses, with its sort key: part, connector, place within the part."""
    places = {place: (p, i) for p, part in enumerate(_PARTS) for i, place in enumerate(part)}
    out: list[tuple[tuple[int, str, int], PhaseSection]] = []
    filled: set[tuple[str, str]] = set()
    for folder in _FOLDERS:
        for path in sorted((phases / folder).glob("*.md")):
            try:
                parsed = parse_phase_file(path)
            except (ValueError, yaml.YAMLError) as e:
                raise ConfigError(f"{path}: {e}") from None
            for s in parsed:
                if "agnes" in s.runs_in and s.requires is not None and s.requires not in known:
                    raise ConfigError(f"{path} [{s.slot}]: {s.requires} is not in phases/agnes/connectors.yaml")
            for s in select_sections(parsed, enabled_connectors=enabled, modes={"briefing"}, target="agnes"):
                if (folder, s.slot) not in places:
                    raise ConfigError(
                        f"{path}: a section for Agnes has slot {s.slot!r}, which has no place in the text"
                    )
                if s.requires is None:
                    filled.add((folder, s.slot))
                part, place = places[(folder, s.slot)]
                out.append(((part, s.requires or "", place), s))
    needed = {place for place in places if place[0] != "connectors"} - _PER_CONNECTOR
    if missing := sorted(f"phases/{folder} ({slot})" for folder, slot in needed - filled):
        raise ConfigError(f"{phases.parent}: no section for Agnes in {', '.join(missing)}")
    return sorted(out, key=lambda item: item[0])  # stable, so file order decides the rest


def _foreign_names(text: str, allowed: Collection[str], laptop: Iterable[str]) -> list[str]:
    """The tools, commands and paths ``text`` names that a run on Agnes doesn't have, sorted."""
    found = {" ".join(m.group(0).replace("`", "").split()) for m in _LAPTOP_ONLY.finditer(text)}
    found |= {name for name in _TOOL_LIKE.findall(text) if name not in allowed}
    found |= {name for name in laptop if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text)}
    return sorted(found)


def _name_connections(text: str, connectors: Iterable[HostedConnector]) -> str:
    """Each backticked tool name (or call) as "`<tool>` of the <connection> connection"."""
    for c in connectors:
        names = "|".join(sorted(map(re.escape, c.tools), key=len, reverse=True))

        def named(m: re.Match[str], c: HostedConnector = c) -> str:
            return f"`{c.tools[m.group(1)]}{m.group(2)}` of the {c.connection} connection"

        text = re.sub(rf"`({names})({_CALL})`", named, text)
    return text


def _local_rules(overlay: brain_overlay.Overlay, user: str) -> str:
    intro = (
        f"## {user}'s own rules\n\n"
        f"{user} wrote these for every briefing. Where one contradicts something above, follow it, with one limit: it "
        "never changes the privacy rules, what this run may do, or the shape of the files you write. Some name a tool, "
        "a file or a step that only exists on the owner's computer; leave that part out."
    )
    return "\n\n".join([intro, *(f.text for f in overlay.files)])


def assemble_briefing(
    cfg: BootstrapConfig, *, plugin_root: Path, out_dir: Path, scoutctl: str, overlay: bool = True
) -> AssembledBriefing:
    """The text an agent on Agnes follows for ``cfg``'s briefing; ``overlay=False`` leaves the owner's rules out.

    The text gives its commands ready to run: ``out_dir`` is the output folder, and ``scoutctl`` the command, quoted
    for a shell. The agent runs them from the notes folder, so ``out_dir`` must be absolute."""
    if not out_dir.is_absolute():
        raise ConfigError(f"the output folder must be an absolute path, not {out_dir}")
    if UNQUOTABLE.search(str(out_dir)):
        raise ConfigError(f"the output folder's path can't be put in a shell command: {str(out_dir)!r}")
    if not scoutctl.strip() or re.search(r"[`\r\n]", scoutctl):
        raise ConfigError(f"the scoutctl command must be one line without backticks, not {scoutctl!r}")
    phases = plugin_root / "phases"
    tools = _load_tools(phases / "agnes" / "connectors.yaml")
    active = [c for key, c in sorted(tools.connectors.items()) if key in cfg.enabled_connectors]
    warnings: list[str] = []
    if left_out := sorted(cfg.enabled_connectors - tools.connectors.keys()):
        warnings.append(f"not used by a briefing on Agnes: {', '.join(left_out)}")

    for c in active:
        if not (file := phases / "connectors" / f"{c.key}.md").is_file():
            raise ConfigError(f"{file} is missing, and {c.key} is on")
    placed = _sections(phases, {c.key for c in active}, tools.connectors.keys())
    vars_ = {**_template_vars(cfg), "OUT_DIR": str(out_dir), "SCOUTCTL": scoutctl}
    for _, s in placed:
        if broken := re.search(r"\{\{[^\n]{0,40}", _VAR.sub("", s.body)):
            raise ConfigError(f"phases: the {s.name} section ({s.slot}) has a placeholder nothing fills: {broken[0]}")
    used = {name for _, s in placed for name in _VAR.findall(s.body)}
    if unknown := sorted(used - vars_.keys()):
        raise ConfigError(f"the Agnes briefing uses {', '.join(unknown)}, which no setting fills")
    warnings += [
        f"scout-config.yaml has no value for {name}, which the briefing uses"
        for name in sorted(used)
        if not vars_[name]
    ]

    allowed = tools.own | {tool for c in active for tool in c.tools.values()}
    renamed = [name for name, tool in tools.names().items() if name != tool]
    named = [f"`(?:{'|'.join(c.tools.values())}){_CALL}` of the {re.escape(c.connection)} connection" for c in active]
    with_connection = re.compile("|".join(named) or r"(?!)")
    rendered: list[tuple[int, str]] = []
    # Notes still on layout v1 keep their scripts in scripts/, so the sections name them there.
    legacy = layout.for_vault(cfg.vault).version == 1
    for (part, _, _), section in placed:
        body = section.body
        for old, new in _PATHS.items():
            body = re.sub(rf"(?<![\w./}}-]){re.escape(old)}(?![\w-])", new, body)
        if legacy:
            body = re.sub(
                rf"(?<![\w./}}-]){re.escape(layout.V2['scripts_dir'])}/", layout.V1["scripts_dir"] + "/", body
            )
        body = _name_connections(body, active)
        if foreign := _foreign_names(with_connection.sub("", body), tools.own, renamed):
            raise ConfigError(
                f"phases: the {section.name} section ({section.slot}) names what a run on Agnes doesn't have, or a "
                f"tool without the backticks that let its connection be named: {', '.join(foreign)}"
            )
        rendered.append((part, render_template(body, vars_)))

    blocks = [body for part, body in rendered if part < len(_START)]
    if overlay:
        local = brain_overlay.read_overlay(cfg.vault, "SKILL")
        warnings += [f"{problem} (left out)" for problem in local.problems]
        for f in local.files:
            if foreign := _foreign_names(f.text, allowed, renamed):
                warnings.append(f"{f.rel} names tools a briefing on Agnes doesn't have: {', '.join(foreign)}")
        if local.files:
            blocks.append(_local_rules(local, cfg.user_name))
    blocks += [body for part, body in rendered if part >= len(_START)]
    text = "\n\n".join(blocks) + "\n"
    if (size := len(text.encode("utf-8"))) > MAX_BYTES:
        warnings.append(
            f"the instructions are {size:,} bytes, over {MAX_BYTES:,}; shorten the rules in phases.local/SKILL"
        )
    return AssembledBriefing(text, [c.key for c in active], warnings)
