"""Bootstrap pipeline — install/upgrade orchestrator for setup and /scout-update.

8 stages, behavior varies by command:
1. Pre-flight       — vault state checks, lock acquisition
2. Schema migrations — empty in 0.4.0
3. Managed files    — plugin-owned scripts, hooks, runners, render.py, parser.py;
                      a vault's edits are kept, merged or parked (vault_drift)
4. .gitignore       — append-only merge
5. Cat 4 assembled  — SKILL/DREAMING/RESEARCH/RESPOND (3-way merge on upgrade; see brain_merge)
6. Job lifecycle    — launchd / cron
7. Version stamp    — scout-config.yaml plugin.version_*
8. Doctor smoke     — runs bootstrap_doctor.run_doctor

See docs/superpowers/specs/2026-05-09-plan-8-scout-setup-repair-design.md.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path

import yaml

from scout import config as scout_config
from scout import custom_connectors, safe_write, yaml_blocks
from scout.errors import ConfigError, LabError
from scout.lab import migration as lab_migration
from scout.lab import ops as lab_ops
from scout.lab.model import owner_handle
from scout.paths import SETUP_HINT
from scout.plural import noun
from scout.scripts import brain_merge, brain_overlay, vault_drift
from scout.scripts.bootstrap_doctor import DoctorReport, run_doctor
from scout.scripts.bootstrap_lock import (
    acquire_lock_with_wait,
    release_lock,
)
from scout.scripts.connector_probes import normalize_connector_keys
from scout.scripts.custom_assembly import render_custom_sections
from scout.scripts.install_schedule_plist import resolve_scoutctl_bin
from scout.scripts.migrate_perfile import migrate_perfile
from scout.scripts.phase_assembly import (
    ASSEMBLY_MAP,
    SHORT_KINDS,
    assembly_sources,
    parse_phase_file,
    parse_short_instructions,
    parse_wrap_channels,
    render_template,
    select_sections,
    wrap_channels_problem,
)
from scout.scripts.three_way_merge import three_way_merge
from scout.scripts.vault_drift import VaultEdit
from scout.yaml_safe import load_yaml, yaml_problem


@dataclass
class BootstrapConfig:
    vault: Path
    plugin_root: Path
    instance_name: str
    instance_name_lower: str
    user_name: str
    user_email: str
    timezone: str  # IANA override; "" = follow the host's zone (the default)
    platform: str  # "macos" | "linux"
    plugin_version: str
    enabled_connectors: set[str]
    connector_inputs: dict[str, str]
    skip_jobs: bool = False
    managed_by: str = "unknown"
    # Install-time auto-update preference from setup. None = not asked:
    # leave scout-config.yaml's auto_update block untouched.
    auto_update: bool | None = None
    # scout-config.yaml's notify.wrap_channels: which enabled wrap channels
    # (phase_assembly.WRAP_CHANNELS) get the wrap notification section.
    # None = all of them.
    wrap_channels: frozenset[str] | None = None
    # scout-config.yaml's instructions.short: the kinds of run (phase_assembly.SHORT_KINDS) whose brain file is
    # assembled from phases/short/ instead of the full sections. Empty = none, the default.
    short_instructions: frozenset[str] = frozenset()
    # The clock for the times the install stamps (the Lab migration marker). None = the vault's
    # wall clock. The eval fixture build pins it, so two builds of the same day are identical.
    now: _dt.datetime | None = None

    def __post_init__(self) -> None:
        # Vaults configured before a probe-key rename (gmail → email) carry the
        # legacy key in connectors.enabled; normalizing at construction covers
        # every entrypoint (install / upgrade / migrate-legacy / backport) and
        # lets upgrade persist the canonical key back into scout-config.yaml.
        self.enabled_connectors = normalize_connector_keys(self.enabled_connectors)


@dataclass
class InstallResult:
    vault: Path
    doctor: DoctorReport
    pointer: Path | None = None


@dataclass
class UpgradeResult:
    vault: Path
    doctor: DoctorReport
    # <file>.proposed-merge sidecars this upgrade wrote.
    conflicts: list[str] = field(default_factory=list)
    # Vault copies an upgrade replaced, parked under .scout-state/drift/.
    backups: list[str] = field(default_factory=list)
    # Brain-file sidecars already pending: the upgrade left that file alone.
    skipped: list[str] = field(default_factory=list)
    # Brain files whose live copy still holds conflict markers: left alone.
    conflict_markers: list[str] = field(default_factory=list)
    # Brain files missing from the vault that the upgrade wrote from the assembly.
    installed: list[str] = field(default_factory=list)
    # Every vault edit to a managed file the upgrade kept, merged, or parked.
    vault_edits: list[VaultEdit] = field(default_factory=list)
    pointer: Path | None = None


@dataclass
class MigrateLegacyResult:
    vault: Path
    doctor: DoctorReport
    backups: list[str] = field(default_factory=list)
    snapshots_recorded: list[str] = field(default_factory=list)
    vault_edits: list[VaultEdit] = field(default_factory=list)
    pointer: Path | None = None


# ---------- shared helpers ----------

_CAT1_DIR_LAYOUT = (
    "knowledge-base/projects",
    "knowledge-base/ontology/entities",
    "knowledge-base/people",
    "knowledge-base/personal",
    "knowledge-base/recurring-tasks",
    # Layered KB (write protocol): topic notes, source notes, session-log shards.
    "knowledge-base/topics",
    "knowledge-base/sources",
    "knowledge-base/session-log",
    "action-items/archive",
    "action-items/meeting-prep",
    "meetings",
    "docs",
    "docs/wishlist",
    "scripts",
    "hooks",
    ".scout-logs",
    ".scout-cache",
    ".scout-state/last-assembled",
)

_CAT1_FILES_FROM_PLUGIN = {
    "knowledge-base/ontology/__init__.py": "templates/knowledge-base/ontology/__init__.py",
    "action-items/render.py": "templates/action-items/render.py",
    "scripts/recurring-task-status.py": "templates/scripts/recurring-task-status.py",
    # Optional helpers the plugin-owned scripts call, guarded: the git-truth
    # staleness ranking (hooks/kb-pre-filter.sh) and the session-lane watchdog
    # (scripts/heartbeat.sh). Standard-library Python, run with python3.
    "scripts/vault-freshness.py": "templates/scripts/vault-freshness.py",
    "scripts/session-lane-liveness.py": "templates/scripts/session-lane-liveness.py",
    # The KB log sharder (one-time log sharding, spec 2026-09-26 §3.1).
    "scripts/kb-shard-log.py": "templates/scripts/kb-shard-log.py",
}

# Plugin-owned files the vault is known to extend, not just patch: parser.py is
# grown by dreaming sessions in the vault (Pattern #68), and the KB page
# standard is tailored by vaults that wrote their own before the plugin shipped
# one. They are managed files like the rest, with one difference: when there is
# no recorded base to merge against, the vault's version stays live and the
# plugin's is parked. Engines before last-rendered/ merged parser.py into a
# blocking `<file>.proposed-merge` sidecar; one an older engine left behind
# still blocks the upgrade (_refuse_pending_sidecars), so the name stays.
_CAT_MERGE_FILES = {
    "knowledge-base/ontology/parser.py": "templates/knowledge-base/ontology/parser.py",
    # What a KB page must look like; the write protocol and kb-deep-work link it.
    "docs/kb-page-standard.md": "templates/docs/kb-page-standard.md",
}

_CAT1_TEMPLATES = (
    # scout-tz.sh first: it is the runtime timezone resolver every other script
    # calls via TZ="$(scripts/scout-tz.sh)", and the assembled brain files as
    # `scripts/scout-tz.sh date '+FORMAT'` (no command substitution: #742).
    ("scripts/scout-tz.sh", "templates/scripts/scout-tz.sh.tmpl"),
    # How the brain files call the engine (`scripts/scoutctl …`): finds it when
    # it isn't on PATH, and points it at this vault wherever the vault lives.
    ("scripts/scoutctl", "templates/scripts/scoutctl.sh.tmpl"),
    ("scripts/budget-check.sh", "templates/scripts/budget-check.sh.tmpl"),
    ("scripts/heartbeat.sh", "templates/scripts/heartbeat.sh.tmpl"),
    ("scripts/pre-session-data.sh", "templates/scripts/pre-session-data.sh.tmpl"),
    ("scripts/cc-session-cache.sh", "templates/scripts/cc-session-cache.sh.tmpl"),
    ("scripts/write-session-cost.sh", "templates/scripts/write-session-cost.sh.tmpl"),
    ("scripts/rate-limit-detect.sh", "templates/scripts/rate-limit-detect.sh.tmpl"),
    ("scripts/claude-with-retry.sh", "templates/scripts/claude-with-retry.sh.tmpl"),
    ("scripts/post-session-backfill.sh", "templates/scripts/post-session-backfill.sh.tmpl"),
    ("scripts/materialize-daily-file.sh", "templates/scripts/materialize-daily-file.sh.tmpl"),
    # The runners' out-of-band record of how each run ended (run-outcomes.jsonl).
    ("scripts/run-outcome.sh", "templates/scripts/run-outcome.sh.tmpl"),
    # The session lock every run-*.sh sources: wait, skip rows, redundancy (#218).
    ("scripts/scout-lock.sh", "templates/scripts/scout-lock.sh.tmpl"),
    # The dreaming and research commit steps (and /scout-work): explicit paths only, behind a
    # cross-session mutex, so overlapping runs never commit each other's work.
    ("scripts/git-safe-commit.sh", "templates/scripts/git-safe-commit.sh.tmpl"),
    ("hooks/kb-pre-filter.sh", "templates/hooks/kb-pre-filter.sh.tmpl"),
    (".gitignore", "templates/.gitignore.tmpl"),
)

# Cat-1 templates the vault also edits, so an upgrade merges them into the live
# file instead of overwriting it (see merge_gitignore). A vault's .gitignore can
# carry lines that keep secrets out of git; the sessions auto-commit the vault,
# so dropping one of those lines on upgrade can commit a live credential.
_CAT1_APPEND_ONLY = frozenset({".gitignore"})

_INSTALL_ONLY_TEMPLATES = (
    # Vault-owned files (cat 2): seeded by install, upgrade and migrate-legacy
    # only where the vault has none, so a file added here reaches existing
    # vaults too. Never overwritten.
    ("knowledge-base/scout-mistake-audit.md", "templates/scout-mistake-audit.md.tmpl"),
    ("knowledge-base/review-queue.md", "templates/review-queue.md.tmpl"),
    ("inbox.md", "templates/inbox.md.tmpl"),
    ("meetings/meetings.md", "templates/meetings/meetings.md.tmpl"),
    # The shape meeting-prep.md gives a new meeting's home file. In docs/, not meetings/, so the staleness
    # ranking and the meetings search never take it for a meeting.
    ("docs/meeting-home-template.md", "templates/docs/meeting-home-template.md.tmpl"),
    # Layered-KB indexes the write protocol links to.
    ("knowledge-base/topics/topics.md", "templates/knowledge-base/topics/topics.md.tmpl"),
    ("knowledge-base/sources/sources.md", "templates/knowledge-base/sources/sources.md.tmpl"),
    ("knowledge-base/session-log.md", "templates/knowledge-base/session-log.md.tmpl"),
    # The KB index and the directories it links, which every session reads.
    ("knowledge-base/knowledge-base.md", "templates/knowledge-base/knowledge-base.md.tmpl"),
    ("knowledge-base/people.md", "templates/knowledge-base/people.md.tmpl"),
    ("knowledge-base/channels.md", "templates/knowledge-base/channels.md.tmpl"),
    ("knowledge-base/projects/projects.md", "templates/knowledge-base/projects/projects.md.tmpl"),
)

# Vault-owned files seeded, like the cat-2 templates above, only where the
# vault has none, but copied byte for byte from a file the engine package ships
# rather than from templates/ (so there is one copy in the repo, not two). The
# ontology schema: the vault's parser.py loads the schema.yaml next to it and
# fails without one, and the engine's resolve_schema_path prefers it to the
# packaged default, which it starts out identical to.
_PACKAGED_SEEDS = (("knowledge-base/ontology/schema.yaml", ("kb", "schema.yaml")),)

_CAT1B_RUNNERS = (
    ("run-scout.sh", "templates/run-scout.sh.tmpl"),
    ("run-dreaming.sh", "templates/run-dreaming.sh.tmpl"),
    ("run-research.sh", "templates/run-research.sh.tmpl"),
    ("run-respond.sh", "templates/run-respond.sh.tmpl"),
)


def resolve_claude_bin(explicit: str = "", *, home: Path | None = None) -> str:
    """Absolute path to the ``claude`` CLI the scheduled runners should call.

    An explicit value (``--claude-bin``, or one persisted in scout-config.yaml)
    always wins, with a leading ``~/``, ``$HOME/`` or ``${HOME}/`` written out: the
    runners read the path literally. Otherwise: the first executable among ``which claude``, the
    native installer's ``~/.local/bin/claude``, Homebrew, then ``/usr/local/bin``
    — the same order Scout.app's ClaudeLauncher uses. When none is executable,
    return the native-installer location (the most likely place it will land)
    rather than a path no current installer uses; the doctor flags it either way.
    """
    home = home or Path.home()
    if explicit:
        for prefix in ("~/", "$HOME/", "${HOME}/"):
            if explicit.startswith(prefix):
                return str(home / explicit.removeprefix(prefix))
        return explicit
    native = str(home / ".local" / "bin" / "claude")
    candidates = [shutil.which("claude"), native, "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]
    for candidate in candidates:
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    return native


@dataclass(frozen=True)
class _ManagedFile:
    """A plugin-owned file the upgrade rewrites, keeping any vault edit to it."""

    vault_rel: str
    plugin_rel: str
    rendered: bool  # template variables substituted
    executable: bool
    placeholder_if_missing: bool  # else skipped when the plugin lacks the source
    vault_developed: bool = False  # see _CAT_MERGE_FILES


_MANAGED_FILES = (
    *(_ManagedFile(v, p, False, False, True) for v, p in _CAT1_FILES_FROM_PLUGIN.items()),
    *(_ManagedFile(v, p, False, False, False, vault_developed=True) for v, p in _CAT_MERGE_FILES.items()),
    *(_ManagedFile(v, p, True, True, True) for v, p in _CAT1_TEMPLATES if v not in _CAT1_APPEND_ONLY),
    *(_ManagedFile(v, p, True, True, False) for v, p in _CAT1B_RUNNERS),
)


def _text(value: object) -> str:
    """A config value as text: a key left blank (YAML's null) is "", and a bare number is what it reads as."""
    return "" if value is None else str(value)


def _template_vars(cfg: BootstrapConfig) -> dict[str, str]:
    """The values as they are, for Markdown (the brain files, seeds, connector sections). A shell script takes
    :func:`_shell_vars`."""
    inputs = cfg.connector_inputs
    return {
        "INSTANCE_NAME": _text(cfg.instance_name),
        "INSTANCE_NAME_LOWER": _text(cfg.instance_name_lower),
        "USER_NAME": _text(cfg.user_name),
        # The handle the app signs the owner's comments with, so a run never folds the name itself.
        "USER_HANDLE": owner_handle(_text(cfg.user_name)),
        "USER_EMAIL": _text(cfg.user_email),
        "USER_SLACK_ID": _text(inputs.get("user_slack_id")),
        "GITHUB_USERNAME": _text(inputs.get("github_username")),
        "GITHUB_REPOS": _text(inputs.get("github_repos")),
        "SCOUT_DIR": str(cfg.vault),
        "SCOUTCTL_BIN": str(resolve_scoutctl_bin()),
        "TIMEZONE": _text(cfg.timezone),
        "PLATFORM": _text(cfg.platform),
        "MAX_BUDGET": _text(inputs.get("max_budget")).strip() or DEFAULT_MAX_BUDGET,
        "CLAUDE_BIN": resolve_claude_bin(_text(inputs.get("claude_bin"))),
        # Today in the timezone being installed: the override if one was
        # given, else the host's zone. Not config.today(): during a fresh
        # install the vault's scout-config.yaml does not exist yet, so the
        # merged config cannot answer. #207.
        "TODAY_DATE": _dt.datetime.now(scout_config.timezone_or_default(cfg.timezone)).date().isoformat(),
        "AUTO_UPDATE_ENABLED": _auto_update_enabled(cfg),
    }


PLAIN_NUMBER = re.compile(r"[0-9]+\.?[0-9]*|\.[0-9]+")
DEFAULT_MAX_BUDGET = "5.00"  # USD per session, when connectors.inputs.max_budget is absent or blank
# Every variable the rendered managed files (all shell scripts) use, and the setting each comes from. Only these are
# escaped and checked: a value that never reaches a script can't stop an upgrade.
_SHELL_VARS = {
    "INSTANCE_NAME": "instance.name",
    "INSTANCE_NAME_LOWER": "instance.name_lower",
    "USER_NAME": "user.name",
    "USER_EMAIL": "user.email",
    "SCOUT_DIR": "the vault path",
    "SCOUTCTL_BIN": "the scoutctl path",
    "CLAUDE_BIN": "connectors.inputs.claude_bin",
    "MAX_BUDGET": "connectors.inputs.max_budget",
}


def _shell_vars(cfg: BootstrapConfig) -> dict[str, str]:
    """:func:`_template_vars` for the shell scripts, which put each value in a double-quoted string or a comment."""
    vars_ = _template_vars(cfg)
    for name, setting in _SHELL_VARS.items():
        vars_[name] = _shell_escape(setting, vars_[name])
    # The cap is a number, not text: anything else would only fail later, in every run.
    if not PLAIN_NUMBER.fullmatch(vars_["MAX_BUDGET"]):
        raise ConfigError(
            "scout-config.yaml: connectors.inputs.max_budget must be a plain number (e.g. 5.00), "
            f"not {cfg.connector_inputs.get('max_budget')!r}."
        )
    return vars_


def _shell_escape(setting: str, value: str) -> str:
    """``value`` made literal inside a double-quoted shell string, where only ``\\``, ``"``, ``$`` and a backtick are
    special: anything else (an apostrophe, ``&``, a space) is left as it is. A template never
    puts one inside ``"${VAR:-…}"``, where bash reads an apostrophe or a ``}`` as syntax. Line ends around it are
    dropped; any other control character is refused, since a newline would end a comment the value is in."""
    value = value.strip("\r\n")
    if bad := sorted({hex(ord(c)) for c in value if ord(c) < 0x20 or c == "\x7f"}):
        raise ConfigError(
            f"scout-config.yaml: {setting} contains a control character ({', '.join(bad)}) that can't go into the "
            "runner scripts. Remove it and run the update again."
        )
    return re.sub(r'([\\"$`])', r"\\\1", value)


def _auto_update_enabled(cfg: BootstrapConfig) -> str:
    """``true``/``false``: this run's ``--auto-update`` choice, else the vault's
    ``auto_update.enabled``, else the packaged default (run-health spec §7.9).

    It used to read ``connector_inputs.auto_update_enabled``, which no code sets,
    so it always rendered ``false`` whatever the vault said.
    """
    if cfg.auto_update is not None:
        return "true" if cfg.auto_update else "false"
    block = scout_config.load_config(cfg.vault).get("auto_update")
    return "true" if isinstance(block, dict) and block.get("enabled") is True else "false"


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A random temp name made O_EXCL | O_NOFOLLOW: a symlink a run planted beside a protected file (a runner
    # script, a settings file) is never written through.
    safe_write.atomic_write_text(path, content)


def merge_gitignore(vault_text: str, template_text: str) -> str:
    """The vault's .gitignore plus any template pattern it lacks. Append-only.

    Every vault line is kept in place and in order; nothing is ever removed, so a
    line the vault added (a secrets file, a local venv) survives any upgrade.
    Template patterns the vault is missing are appended after a blank line,
    together with the comment lines directly above them in the template.
    Patterns compare with trailing whitespace stripped, which git ignores; leading
    whitespace is part of a git pattern, so it counts. When the vault already
    has every template pattern, its text comes back byte-identical.
    """
    present = {s for line in vault_text.splitlines() if (s := line.rstrip()) and not s.startswith("#")}
    additions: list[str] = []
    comments: list[str] = []
    for line in template_text.splitlines():
        s = line.rstrip()
        if not s:
            comments = []
        elif s.startswith("#"):
            comments.append(line)
        else:
            if s not in present:
                additions += comments + [line]
                present.add(s)
            comments = []
    if not additions:
        return vault_text
    if not vault_text.strip():
        return template_text
    base = vault_text if vault_text.endswith("\n") else vault_text + "\n"
    return base + "\n" + "\n".join(additions) + "\n"


# ---------- stages ----------


def _stage_create_dirs(cfg: BootstrapConfig) -> None:
    for rel in _CAT1_DIR_LAYOUT:
        (cfg.vault / rel).mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class ManagedRender:
    file: _ManagedFile
    template: str  # the plugin's source (a placeholder when the source is missing)
    text: str  # what this plugin version writes into the vault


# Template variables whose value changes without any edit to the vault.
_UNPINNED_VARS = frozenset({"SCOUTCTL_BIN", "TODAY_DATE"})


def managed_renders(cfg: BootstrapConfig) -> list[ManagedRender]:
    """This plugin version's render of every managed file, in write order.

    A file whose source is missing gets its placeholder, or is left out when
    it has none (the runners, parser.py).
    """
    vars_ = _shell_vars(cfg)
    out: list[ManagedRender] = []
    for m in _MANAGED_FILES:
        src = cfg.plugin_root / m.plugin_rel
        if src.exists():
            raw = src.read_text(encoding="utf-8")
            out.append(ManagedRender(m, raw, render_template(raw, vars_) if m.rendered else raw))
        elif m.placeholder_if_missing:
            placeholder = f"# placeholder: {m.plugin_rel}\n"
            out.append(ManagedRender(m, placeholder, placeholder))
    return out


def _stage_managed_files(cfg: BootstrapConfig) -> list[VaultEdit]:
    """Stage 3: write every managed file without losing a vault edit to it.

    Each file goes through vault_drift.reconcile: an unedited file takes the
    plugin's render, an edited one is kept, merged, or parked, and nothing it
    parks can block the next upgrade. Returns the edits worth reporting.
    """
    history = vault_drift.load_render_history()
    # With no recorded base, a file only counts as an unedited render if every
    # template variable has this upgrade's value — a hand-fixed path or budget
    # is an edit. The exceptions move on their own: the plugin root, the date.
    pinned = {k: v for k, v in _shell_vars(cfg).items() if k not in _UNPINNED_VARS}
    edits: list[VaultEdit] = []
    for r in managed_renders(cfg):
        m = r.file
        # Older releases' templates, and the current one: a render of it with
        # other variable values (the plugin root moved) is not a vault edit.
        signatures = [*history.get(m.vault_rel, ()), vault_drift.signature(r.template, rendered=m.rendered)]
        try:
            edit = vault_drift.reconcile(
                cfg.vault,
                m.vault_rel,
                r.text,
                signatures=signatures,
                pinned=pinned,
                vault_developed=m.vault_developed,
            )
            if m.executable:
                (cfg.vault / m.vault_rel).chmod(0o755)
        except OSError as e:
            # One unreadable or locked file must not stop the stage: the other
            # files still upgrade and this one is reported, untouched.
            edit = VaultEdit(m.vault_rel, "error", detail=f"{type(e).__name__}: {e}")
        if edit is not None:
            edits.append(edit)
    vault_drift.prune_snapshots(cfg.vault, (m.vault_rel for m in _MANAGED_FILES))
    return edits


def _parked_copies(edits: list[VaultEdit]) -> list[str]:
    """The vault copies an upgrade replaced and set aside — its backups."""
    return [p for e in edits if e.outcome == "replaced" for p in e.parked]


def _stage_gitignore(cfg: BootstrapConfig) -> None:
    """Stage 4: the _CAT1_APPEND_ONLY files, merged into the vault's copy."""
    vars_ = _template_vars(cfg)
    for vault_rel, tmpl_rel in _CAT1_TEMPLATES:
        if vault_rel not in _CAT1_APPEND_ONLY:
            continue
        src = cfg.plugin_root / tmpl_rel
        target = cfg.vault / vault_rel
        merge = target.exists()
        if not src.exists():
            # A placeholder over an append-only file would drop every vault line.
            if not merge:
                _atomic_write(target, f"# placeholder: {tmpl_rel}\n")
            continue
        rendered = render_template(src.read_text(encoding="utf-8"), vars_)
        if merge:
            try:
                current = target.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                # Leave it as it is: overwriting would drop its lines, and
                # raising would leave the vault half-upgraded on every retry.
                print(f"warning: left {vault_rel} unchanged, could not read it: {e}", file=sys.stderr)
                continue
            rendered = merge_gitignore(current, rendered)
        _atomic_write(target, rendered)
        target.chmod(0o755)


def _stage_install_only_seeds(cfg: BootstrapConfig) -> None:
    """Seed each cat-2 vault-owned file the vault doesn't have. Create-only.

    Anything already at the path is the vault's: an edited or emptied file, or
    a symlink, even a dangling one (``exists()`` follows it and reads False).
    The price of running on upgrade: a cat-2 file the user deleted comes back.
    """
    vars_ = _template_vars(cfg)
    for vault_rel, tmpl_rel in _INSTALL_ONLY_TEMPLATES:
        target = cfg.vault / vault_rel
        if target.exists() or target.is_symlink():
            continue  # never overwrite
        src = cfg.plugin_root / tmpl_rel
        if not src.exists():
            continue
        rendered = render_template(src.read_text(encoding="utf-8"), vars_)
        _atomic_write(target, rendered)
    for vault_rel, resource in _PACKAGED_SEEDS:
        target = cfg.vault / vault_rel
        if target.exists() or target.is_symlink():
            continue  # never overwrite: the vault may have extended it
        _atomic_write(target, files("scout").joinpath(*resource).read_text(encoding="utf-8"))


def load_custom(cfg: BootstrapConfig) -> dict[str, custom_connectors.CustomConnector]:
    """Valid custom connectors in ``cfg.vault``; each problem is warned on stderr and that entry skipped.

    A value PyYAML can't build stops the caller instead: assembling without the
    file would take its connectors' sections out of the brain files.
    """
    result = custom_connectors.load(cfg.vault, plugin_root=cfg.plugin_root)
    if result.unbuildable:
        raise ConfigError(f"{custom_connectors.CUSTOM_FILE} {result.issues[0].message}; fix it, then run this again")
    for issue in result.issues:
        print(f"warning: {custom_connectors.CUSTOM_FILE}: {issue.path}: {issue.message}", file=sys.stderr)
    return result.connectors


def _assemble(
    cfg: BootstrapConfig,
    kind: str,
    *,
    custom: dict[str, custom_connectors.CustomConnector] | None = None,
    overlay: bool = True,
) -> str:
    """Assemble SKILL/DREAMING/RESEARCH/RESPOND from phase files, then add custom-connector sections
    (appended; in RESEARCH, just before the first ``deep-research`` section), then the vault's own
    ``phases.local/<KIND>/*.md`` (last; see ``brain_overlay`` for the order). ``overlay=False`` leaves them out.

    ``custom=None`` loads ``connectors.custom.yaml`` from the vault; the custom-change
    apply path passes explicit before/after sets. ``plugin/phases/custom/`` is never globbed
    here — its templates have no ``requires:`` gate and are rendered only per connector.
    """
    vars_ = _template_vars(cfg)
    phases_root = cfg.plugin_root / "phases"
    bodies: list[str] = [brain_merge.assembly_header(kind, cfg.vault)]
    # Index in `bodies` of the first shipped section whose slot is `deep-research`.
    deep_research_at: int | None = None
    folders, target_modes = assembly_sources(kind, cfg.short_instructions)
    sources = [phases_root / folder for folder in folders]
    for src_dir in sources:
        if not src_dir.exists():
            continue
        for phase_file in sorted(src_dir.glob("*.md")):
            try:
                sections = parse_phase_file(phase_file)
            except (ValueError, yaml.YAMLError) as e:
                # Phase file failed to parse — skip it (graceful degradation) but warn
                # loudly so the dropped phase can't vanish invisibly. The bundled phase
                # files all parse today; body horizontal rules use '***' (not bare '---',
                # which parse_phase_file treats as a frontmatter delimiter). This guard
                # exists to surface any future regression instead of silently dropping
                # a whole phase from the assembled SKILL/DREAMING/RESEARCH.
                print(
                    f"warning: skipping unparseable phase file {phase_file}: {e}",
                    file=sys.stderr,
                )
                continue
            kept = select_sections(
                sections,
                enabled_connectors=cfg.enabled_connectors,
                modes=set(target_modes),
                wrap_channels=cfg.wrap_channels,
            )
            for s in kept:
                if deep_research_at is None and s.slot == "deep-research":
                    deep_research_at = len(bodies)
                bodies.append(render_template(s.body, vars_))
    if custom is None:
        custom = load_custom(cfg)
    custom_bodies = [
        section.rendered_body
        for section in render_custom_sections(
            cfg.plugin_root, kind, custom, cfg.enabled_connectors, vars_, cfg.connector_inputs
        )
    ]
    # RESEARCH: lookups go just before Deep Research, where queries happen (commit-notify sorts
    # first alphabetically). With no such section, and for SKILL/DREAMING, they are appended.
    if kind == "RESEARCH" and deep_research_at is not None:
        bodies[deep_research_at:deep_research_at] = custom_bodies
    else:
        bodies.extend(custom_bodies)
    if overlay:
        local = brain_overlay.read_overlay(cfg.vault, kind)
        brain_overlay.warn_problems(local)
        block = brain_overlay.render_block(local)
        if block is not None:
            bodies.append(block)
    return "\n\n".join(bodies)


def phase_topics(cfg: BootstrapConfig) -> dict[str, Path]:
    """The phase files a run can ask to read (``scoutctl phases show``): name to path. The full folders only; a
    connector's file is there when the connector is enabled."""
    folders = dict.fromkeys(f for dirs, _ in ASSEMBLY_MAP.values() for f in dirs)
    found = {p.stem: p for f in folders for p in sorted((cfg.plugin_root / "phases" / f).glob("*.md"))}
    return {name: found[name] for name in sorted(found) if phase_text(cfg, found[name])}


def phase_text(cfg: BootstrapConfig, path: Path) -> str:
    """Every section of the phase file at ``path`` that this vault's runs would get, rendered."""
    try:
        kept = select_sections(parse_phase_file(path), enabled_connectors=cfg.enabled_connectors)
    except (ValueError, yaml.YAMLError):
        return ""
    vars_ = _template_vars(cfg)
    return "\n\n".join(render_template(s.body, vars_) for s in kept)


def _snapshot_dir(cfg: BootstrapConfig) -> Path:
    return cfg.vault / ".scout-state" / "last-assembled"


def _write_provenance(snapshot_dir: Path, records: dict[str, brain_merge.Provenance]) -> None:
    _atomic_write(snapshot_dir / brain_merge.PROVENANCE_FILE, brain_merge.dumps_provenance(records))


def _stage_cat4_install(cfg: BootstrapConfig) -> None:
    """Stage 5 (install): assemble + write live + write snapshot."""
    snapshot_dir = _snapshot_dir(cfg)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    records: dict[str, brain_merge.Provenance] = {}
    custom = load_custom(cfg)
    for kind in brain_merge.BRAIN_KINDS:
        content = _assemble(cfg, kind, custom=custom)
        _atomic_write(cfg.vault / f"{kind}.md", content)
        _atomic_write(snapshot_dir / f"{kind}.md", content)
        records[f"{kind}.md"] = brain_merge.Provenance.assembled(content)
    _write_provenance(snapshot_dir, records)


def _proposed_path(snapshot_dir: Path, name: str) -> Path:
    return snapshot_dir / brain_merge.PROPOSED_DIR / name


@dataclass
class _Cat4Outcome:
    conflicts: list[str] = field(default_factory=list)  # sidecars written this run
    skipped: list[str] = field(default_factory=list)  # already-pending sidecars
    held: list[str] = field(default_factory=list)  # live files that still hold conflict markers
    backups: list[str] = field(default_factory=list)  # parked copies of live files replaced on the fingerprint alone
    installed: list[str] = field(default_factory=list)  # live files that were missing and got the assembly
    refused: list[str] = field(default_factory=list)  # propose=False: files that would have got a sidecar


def _stage_cat4_upgrade(
    cfg: BootstrapConfig,
    *,
    custom: dict[str, custom_connectors.CustomConnector] | None = None,
    kinds: tuple[str, ...] = brain_merge.BRAIN_KINDS,
    propose: bool = True,
) -> _Cat4Outcome:
    """Stage 5 (upgrade): reconcile each brain file with its fresh assembly.

    ``brain_merge.decide`` picks the action per file; see its module docstring
    and docs/superpowers/specs/2026-10-02-brain-sidecars-never-block-upgrade-design.md.
    In short: a pending sidecar skips only that file, and so does a live file
    that still holds conflict markers (reported as held); live is fast-forwarded
    or merged only over a snapshot the plugin is known to have written;
    anything else gets the plugin's version as a ``<KIND>.md.proposed-merge``
    sidecar with live and snapshot untouched (the M3-incident guard). The
    snapshot advances only once live has absorbed the assembly, which is what
    ``phases backport`` diffs against.

    Provenance is persisted after each file, so a failure on a later file
    can't leave an earlier, already-advanced snapshot without its record.

    ``custom``/``kinds`` exist for ``apply_custom_change``: reconcile only the
    brain files a custom-connector change touched, assembled with the new
    custom set. ``upgrade()`` uses the defaults. ``propose=False``
    (``apply_local_overlay``, which a run may call) writes no sidecar: a file
    that would get one is left as it is, snapshot included, and listed in
    ``refused`` for the next upgrade to settle.
    """
    snapshot_dir = _snapshot_dir(cfg)
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    records = brain_merge.load_provenance(snapshot_dir)
    if records and not (snapshot_dir / brain_merge.PROVENANCE_FILE).exists():
        # An unreadable file was just set aside and every record reads as
        # invalid. Persist that now, so the next upgrade still fails closed
        # even if this one advances no snapshot.
        _write_provenance(snapshot_dir, records)
    out = _Cat4Outcome()
    if custom is None:
        custom = load_custom(cfg)
    for kind in kinds:
        name = f"{kind}.md"
        ours = _assemble(cfg, kind, custom=custom)
        live = cfg.vault / name
        # A missing live file (a brain kind new to this vault, or one an
        # earlier engine recorded as installed without writing it) reads as
        # ``ours``, so decide() advances and the write below installs it.
        live_exists = live.exists()
        theirs = live.read_text(encoding="utf-8") if live_exists else ours
        snap = snapshot_dir / name
        base = snap.read_text(encoding="utf-8") if snap.exists() else None
        proposed_path = _proposed_path(snapshot_dir, name)
        proposed = proposed_path.read_text(encoding="utf-8") if proposed_path.exists() else None
        sidecar = cfg.vault / brain_merge.sidecar_name(kind)
        prov = records.get(name, brain_merge.Provenance())

        action = brain_merge.decide(
            kind, ours=ours, theirs=theirs, base=base, prov=prov, proposed=proposed, sidecar_pending=sidecar.exists()
        )
        if action is brain_merge.Action.SKIP:
            out.skipped.append(sidecar.name)
            continue
        if action is brain_merge.Action.HOLD:
            out.held.append(name)
            continue
        new_live = theirs
        proposal: str | None = None  # what goes to the sidecar, if anything
        if action is brain_merge.Action.FAST_FORWARD:
            new_live = ours
        elif action is brain_merge.Action.PROPOSE:
            proposal = ours
        elif action is brain_merge.Action.MERGE:
            assert base is not None  # decide() merges only over a snapshot that exists
            result = three_way_merge(base=base, ours=ours, theirs=theirs)
            if result.conflicts:
                proposal = result.content
            else:
                new_live = result.content
        # ADVANCE: live already equals ours (or is missing, and gets ours).

        if proposal is not None and not propose:
            out.refused.append(name)
            continue
        if proposal is not None:
            # The assembly is kept so `bootstrap resolve` can make it the base.
            _atomic_write(proposed_path, ours)
            _atomic_write(sidecar, proposal)
            out.conflicts.append(sidecar.name)
            continue
        if not live_exists or new_live != theirs:
            if live_exists and prov.snapshot is None and theirs != proposed:
                # Only the fingerprint vouches for the base (a vault from before
                # provenance): park the file being replaced, once, like any
                # vault copy an upgrade replaces.
                parked = vault_drift.park_vault_copy(cfg.vault, name, theirs)
                out.backups.append(parked.relative_to(cfg.vault).as_posix())
            _atomic_write(live, new_live)
            if not live_exists:
                out.installed.append(name)
        # Live has absorbed ``ours``: it becomes the merge base.
        _atomic_write(snap, ours)
        records[name] = brain_merge.Provenance.assembled(ours)
        _write_provenance(snapshot_dir, records)
        proposed_path.unlink(missing_ok=True)
    return out


@dataclass(frozen=True)
class ResolveResult:
    name: str  # "SKILL.md"
    recorded_base: bool  # the proposal behind the sidecar became the merge base
    removed_sidecar: bool


def resolve_brain_file(vault: Path, kind: str) -> ResolveResult:
    """Record that the vault's ``<KIND>.md`` is now the resolution of its sidecar.

    The user has made the live file the version they want (moved the sidecar
    into place, merged it by hand, or kept their own). The assembly the
    sidecar was built from becomes the merge base, so the next upgrade merges
    only later plugin changes into the resolution, and the sidecar is removed.
    A sidecar an older engine left has no recorded assembly: it is removed and
    the base stays, so the next upgrade merges the file again.

    Raises ``ValueError`` while the live file holds conflict markers, or when
    there is nothing to resolve; ``FileNotFoundError`` if the live file is missing.
    """
    name = f"{kind}.md"
    live = vault / name
    sidecar = vault / brain_merge.sidecar_name(kind)
    snapshot_dir = vault / ".scout-state" / "last-assembled"
    proposed_path = _proposed_path(snapshot_dir, name)
    if not live.exists():
        raise FileNotFoundError(f"{name} is missing from {vault}")
    if brain_merge.has_conflict_markers(live.read_text(encoding="utf-8")):
        raise ValueError(f"{name} still has conflict markers (<<<<<<< / >>>>>>>); finish the merge first")
    if not proposed_path.exists() and not sidecar.exists():
        raise ValueError(f"nothing to resolve for {name}: no pending sidecar or recorded proposal")
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    acquire_lock_with_wait(lock)
    try:
        recorded = proposed_path.exists()
        if recorded:
            proposal = proposed_path.read_text(encoding="utf-8")
            _atomic_write(snapshot_dir / name, proposal)
            records = brain_merge.load_provenance(snapshot_dir)
            records[name] = brain_merge.Provenance.assembled(proposal)
            _write_provenance(snapshot_dir, records)
            proposed_path.unlink()
        removed = sidecar.exists()
        sidecar.unlink(missing_ok=True)
    finally:
        release_lock(lock)
    return ResolveResult(name=name, recorded_base=recorded, removed_sidecar=removed)


def connectors_enabled_problem(value: object) -> str | None:
    """What is wrong with ``connectors.enabled``, or None. Text (``enabled: slack, linear``) is refused: read as a
    list it is one connector per letter, and an upgrade would switch every real one off."""
    if value is None or value == "" or (isinstance(value, list) and all(isinstance(k, str) for k in value)):
        return None
    return "connectors 'enabled' must be a list of connector names, e.g. enabled: [slack, linear]"


def host_platform(default: str) -> str:
    """This computer's platform as a :class:`BootstrapConfig` names it; ``default`` when Scout has no scheduler here.

    An upgrade goes by this, not by the ``platform:`` recorded in scout-config.yaml: a vault copied from a Mac, or a
    settings file without the line, sent a Linux upgrade to launchctl.
    """
    return {"Darwin": "macos", "Linux": "linux"}.get(platform.system(), default)


def config_from_vault(
    vault: Path,
    *,
    plugin_root: Path,
    plugin_version: str,
    skip_jobs: bool = False,
    managed_by: str = "unknown",
) -> BootstrapConfig:
    """BootstrapConfig for an existing vault, read back from its scout-config.yaml.

    Shared by `bootstrap upgrade` / `auto` (via cli._config_from_existing_vault) and
    the custom-connector commands. Raises yaml.YAMLError / UnicodeDecodeError / OSError,
    and ValueError when the file parses but isn't shaped as a mapping (top level, or
    its instance/user/connectors/notify blocks, or connectors.inputs), when
    connectors.enabled isn't a list of names, or when notify.wrap_channels isn't
    a non-empty list of known wrap channels.
    """
    text = (vault / "scout-config.yaml").read_text(encoding="utf-8")
    try:
        existing = load_yaml(text)
    except yaml.YAMLError as e:
        raise yaml.YAMLError(yaml_problem(e, text)) from e  # the callers print it; a YAML error quotes the file
    if existing is None:
        existing = {}
    if not isinstance(existing, dict):
        raise ValueError("scout-config.yaml must be a mapping at the top level")

    def _submapping(key: str) -> dict:
        value = existing.get(key)
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError(f"scout-config.yaml: {key!r} must be a mapping")
        return value

    instance = _submapping("instance")
    user = _submapping("user")
    connectors = _submapping("connectors")
    inputs = connectors.get("inputs")
    if inputs is not None and not isinstance(inputs, dict):
        raise ValueError("scout-config.yaml: connectors 'inputs' must be a mapping")
    if problem := connectors_enabled_problem(connectors.get("enabled")):
        raise ValueError(f"scout-config.yaml: {problem}")
    enabled = set(connectors.get("enabled") or [])
    wrap_channels = parse_wrap_channels(_submapping("notify").get("wrap_channels"))
    short_instructions = parse_short_instructions(_submapping("instructions").get("short"))
    if problem := wrap_channels_problem(wrap_channels, enabled):
        # Also a `bootstrap doctor` warning (_check_wrap_channels): stderr alone is easy to miss.
        print(f"warning: {problem}", file=sys.stderr)
    return BootstrapConfig(
        vault=vault,
        plugin_root=plugin_root,
        instance_name=instance.get("name", "Scout"),
        instance_name_lower=instance.get("name_lower", "scout"),
        user_name=user.get("name", ""),
        user_email=user.get("email", ""),
        timezone=existing.get("timezone") or "",  # "" = follow the host (#279)
        platform=host_platform(existing.get("platform") or "macos"),
        plugin_version=plugin_version,
        enabled_connectors=enabled,
        connector_inputs=dict(inputs or {}),
        skip_jobs=skip_jobs,
        managed_by=managed_by,
        wrap_channels=wrap_channels,
        short_instructions=short_instructions,
    )


def write_connector_config(vault: Path, *, enabled: set[str], inputs: dict[str, str]) -> None:
    """Rewrite connectors.enabled / connectors.inputs, keeping the file's comments (#251)."""
    path = vault / "scout-config.yaml"
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    # Not setdefault: a present-but-null `connectors:` would come back as None.
    connectors = data.get("connectors") or {}
    data["connectors"] = connectors
    connectors["enabled"] = sorted(enabled)
    connectors["inputs"] = dict(inputs)
    _atomic_write(path, _dump_keeping_comments(text, data))


@dataclass
class CustomApplyResult:
    status: str  # "applied" | "unchanged" | "deferred" | "conflict"
    updated: list[str] = field(default_factory=list)  # brain files that now carry the change
    sidecars: list[str] = field(default_factory=list)  # sidecars this change wrote
    waiting: list[str] = field(default_factory=list)  # brain files skipped: pending sidecar or conflict markers
    backups: list[str] = field(default_factory=list)  # parked copies (pre-provenance vaults)
    drifted: list[str] = field(default_factory=list)  # brain files whose snapshot missed `before` (deferred by drift)


def apply_custom_change(
    before: BootstrapConfig,
    after: BootstrapConfig,
    *,
    custom_before: dict[str, custom_connectors.CustomConnector],
    custom_after: dict[str, custom_connectors.CustomConnector],
) -> CustomApplyResult:
    """Apply a custom-connector add/remove to the live brain files (custom-connectors spec §2).

    The caller holds the vault lock. For every brain file the change touches,
    ``before`` must re-assemble to the recorded snapshot: that proves the plugin
    has not drifted since the last install/upgrade, so the only difference is the
    custom delta. If any changed file fails that check, nothing is written and the
    change waits for /scout-update ("deferred"). Otherwise the changed files go
    through the normal ``_stage_cat4_upgrade`` reconciliation (brain_merge.decide):
    fast-forward or merge into live, a sidecar on conflict or on a snapshot the
    plugin didn't write, and a skip for a pending sidecar or held conflict markers.
    Brain files the change doesn't touch are never reconciled.
    """
    snapshot_dir = _snapshot_dir(after)
    changed: list[str] = []
    drifted: list[str] = []
    for kind in brain_merge.BRAIN_KINDS:
        old = _assemble(before, kind, custom=custom_before)
        if old == _assemble(after, kind, custom=custom_after):
            continue
        snap = snapshot_dir / f"{kind}.md"
        # The snapshot may carry an older phases.local/ block than ``old`` (rules changed and not applied yet):
        # that is vault content, not a plugin change, and the reconciliation below folds it in too.
        base = _assemble(before, kind, custom=custom_before, overlay=False)
        if not snap.exists() or not _carries_assembly(snap.read_text(encoding="utf-8"), base, kind):
            drifted.append(f"{kind}.md")
            continue
        changed.append(kind)
    if drifted:
        return CustomApplyResult(status="deferred", drifted=drifted)
    if not changed:
        return CustomApplyResult(status="unchanged")
    outcome = _stage_cat4_upgrade(after, custom=custom_after, kinds=tuple(changed))
    suffix = ".proposed-merge"
    waiting = sorted({n.removesuffix(suffix) for n in outcome.skipped} | set(outcome.held))
    conflicted = {n.removesuffix(suffix) for n in outcome.conflicts}
    updated = [f"{k}.md" for k in changed if f"{k}.md" not in set(waiting) | conflicted]
    status = "conflict" if outcome.conflicts else "deferred" if waiting else "applied"
    return CustomApplyResult(
        status=status, updated=updated, sidecars=list(outcome.conflicts), waiting=waiting, backups=list(outcome.backups)
    )


@dataclass
class LocalApplyResult:
    status: str  # "applied" | "unchanged" | "deferred"
    updated: list[str] = field(default_factory=list)  # brain files that now carry their phases.local/ rules
    waiting: list[str] = field(default_factory=list)  # skipped: a pending sidecar or conflict markers
    drifted: list[str] = field(default_factory=list)  # the plugin's phases changed since the last assembly
    refused: list[str] = field(default_factory=list)  # the rules don't merge cleanly into the live file
    problems: list[str] = field(default_factory=list)  # overlay files refused or unreadable (left out)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "updated": self.updated,
            "waiting": self.waiting,
            "drifted": self.drifted,
            "refused": self.refused,
            "problems": self.problems,
        }


def apply_local_overlay(cfg: BootstrapConfig, *, kinds: tuple[str, ...] = brain_merge.BRAIN_KINDS) -> LocalApplyResult:
    """Fold each brain file's ``phases.local/<KIND>/`` rules into the live file, without a plugin upgrade (#929).

    The caller holds the vault lock (or is the run that holds it). Like ``apply_custom_change``, a brain file is
    reconciled only when its snapshot is an engine assembly of the plugin as it is now, give or take the overlay
    block (``drifted`` otherwise: the plugin changed since, and its changes come with /scout-update, overlay
    included). Reconciliation is the upgrade's own (``brain_merge.decide`` and the three-way merge, so edits
    made to the live file directly are kept), except that it never writes a sidecar: a file whose overlay
    doesn't merge cleanly is left as it is and listed in ``refused``. Brain files whose overlay didn't change
    are not touched.
    """
    with brain_overlay.quiet():  # problems go in the result, once; the caller reports them
        return _apply_local_overlay(cfg, kinds)


def _carries_assembly(snapshot: str, base: str, kind: str) -> bool:
    """Whether ``snapshot`` is ``base`` (an assembly without the overlay), alone or with a phases.local/ block."""
    return snapshot == base or snapshot.startswith(f"{base}\n\n{brain_overlay.marker(kind)}\n")


def _apply_local_overlay(cfg: BootstrapConfig, kinds: tuple[str, ...]) -> LocalApplyResult:
    snapshot_dir = _snapshot_dir(cfg)
    records = brain_merge.load_provenance(snapshot_dir)
    custom = load_custom(cfg)
    out = LocalApplyResult(status="unchanged")
    changed: list[str] = []
    for kind in kinds:
        name = f"{kind}.md"
        local = brain_overlay.read_overlay(cfg.vault, kind)
        out.problems += local.problems
        full = _assemble(cfg, kind, custom=custom)
        snap = snapshot_dir / name
        current = snap.read_text(encoding="utf-8") if snap.exists() else None
        if current == full:
            continue
        base = _assemble(cfg, kind, custom=custom, overlay=False)
        prov = records.get(name, brain_merge.Provenance())
        engine_wrote = current is not None and prov.snapshot == brain_merge.ASSEMBLED
        if not engine_wrote or not brain_merge.is_plugin_assembly(kind, current, prov):
            out.drifted.append(name)
            continue
        assert current is not None
        if not _carries_assembly(current, base, kind):
            out.drifted.append(name)
            continue
        changed.append(kind)
    if changed:
        outcome = _stage_cat4_upgrade(cfg, custom=custom, kinds=tuple(changed), propose=False)
        suffix = ".proposed-merge"
        out.waiting = sorted({n.removesuffix(suffix) for n in outcome.skipped} | set(outcome.held))
        out.refused = list(outcome.refused)
        not_done = set(out.waiting) | set(out.refused)
        out.updated = [f"{k}.md" for k in changed if f"{k}.md" not in not_done]
    if out.drifted or out.waiting or out.refused:
        out.status = "deferred"
    elif out.updated:
        out.status = "applied"
    return out


@dataclass
class InstructionsResult:
    status: str  # "applied" | "unchanged" | "edited" | "deferred"
    updated: list[str] = field(default_factory=list)  # brain files now assembled from the chosen text
    edited: list[str] = field(default_factory=list)  # "edited": brain files with lines of their own; nothing written
    waiting: list[str] = field(default_factory=list)  # "deferred": /scout-update has to settle these first
    backups: list[str] = field(default_factory=list)  # copies of the edited files that were replaced


def switch_instructions(
    cfg: BootstrapConfig, short: frozenset[str], *, replace_edited: bool = False
) -> InstructionsResult:
    """Set ``instructions.short`` to ``short`` and reassemble the brain files it changes.

    The caller holds the vault lock. The two texts share no lines, so an edit made to a brain file itself has nothing
    to merge into: such a file stops the switch ("edited") unless ``replace_edited``, which parks a copy of it first.
    Rules in ``phases.local/`` are folded into either text and never stand in the way. All or nothing: when a file's
    last assembly isn't this plugin's, or a sidecar or conflict markers wait, nothing is written ("deferred").
    """
    after = dataclasses.replace(cfg, short_instructions=short)
    snapshot_dir = _snapshot_dir(cfg)
    records = brain_merge.load_provenance(snapshot_dir)
    custom = load_custom(cfg)
    changed = [SHORT_KINDS[k] for k in SHORT_KINDS if (k in short) != (k in cfg.short_instructions)]
    edited: list[tuple[str, str, str]] = []
    waiting: list[str] = []
    with brain_overlay.quiet():
        for kind in changed:
            name = f"{kind}.md"
            snap, live = snapshot_dir / name, cfg.vault / name
            prov = records.get(name, brain_merge.Provenance())
            last = snap.read_text(encoding="utf-8") if snap.exists() else None
            now = live.read_text(encoding="utf-8") if live.exists() else None
            ours = last is not None and prov.snapshot == brain_merge.ASSEMBLED
            if (
                last is None
                or not ours
                or not brain_merge.is_plugin_assembly(kind, last, prov)
                or not _carries_assembly(last, _assemble(cfg, kind, custom=custom, overlay=False), kind)
                or (cfg.vault / brain_merge.sidecar_name(kind)).exists()
                or (now is not None and brain_merge.has_conflict_markers(now))
            ):
                waiting.append(name)
            elif now is not None and now != last:
                edited.append((name, now, last))
    if waiting:
        return InstructionsResult(status="deferred", waiting=waiting)
    if edited and not replace_edited:
        return InstructionsResult(status="edited", edited=[name for name, _, _ in edited])
    if short == cfg.short_instructions:
        return InstructionsResult(status="unchanged")
    out = InstructionsResult(status="applied")
    path = cfg.vault / "scout-config.yaml"
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text) or {}
    data["instructions"] = {**(data.get("instructions") or {}), "short": [k for k in SHORT_KINDS if k in short]}
    _atomic_write(path, _dump_keeping_comments(text, data))
    for name, now, last in edited:
        out.backups.append(vault_drift.park_vault_copy(cfg.vault, name, now).relative_to(cfg.vault).as_posix())
        _atomic_write(cfg.vault / name, last)
    _stage_cat4_upgrade(after, custom=custom, kinds=tuple(changed), propose=False)
    out.updated = [f"{k}.md" for k in changed]
    return out


def _stage_jobs_install(cfg: BootstrapConfig) -> None:
    """Stage 6: install schedule-tick + heartbeat (or cron block)."""
    if cfg.skip_jobs:
        return
    if cfg.platform == "macos":
        from scout.scripts.install_heartbeat_plist import install_plist as install_hb
        from scout.scripts.install_schedule_plist import install_plist as install_st

        install_st(home=Path.home(), force=True, bootstrap=True, vault=cfg.vault)
        install_hb(home=Path.home(), force=True, bootstrap=True, vault=cfg.vault)
    elif cfg.platform == "linux":
        from scout.scripts.install_cron import install_cron

        install_cron(home=Path.home(), vault=cfg.vault)


def _stage_install_scoutctl_shim(cfg: BootstrapConfig) -> None:
    """Put `scoutctl` on the interactive PATH via a ~/.local/bin wrapper.

    This is what makes the bare `scoutctl` calls in the SKILL.md-driven
    session resolve (#99). Gated by `skip_jobs` alongside the other
    system-level install side-effects (LaunchAgents/cron) so headless/CI
    installs don't touch the real `~/.local/bin`. Best-effort regardless —
    it never fails the install.
    """
    if cfg.skip_jobs:
        return
    from scout.scripts.install_scoutctl_shim import install_scoutctl_shim

    install_scoutctl_shim(home=Path.home())


def _stage_git_init(cfg: BootstrapConfig) -> None:
    """Make the vault a git repo with one initial commit, if it is not one (#433).

    Runs commit, sync and drift all assume a repo, and nothing else creates
    one: the git-setup phase only sets the identity. Upgrade runs this too, so
    a vault installed without it is repaired by its next update. The identity
    is the git-setup phase's, set in the vault's own config, so the first
    commit works on a host with no global git identity. That commit skips
    signing and hooks: no kb-lint hook exists yet, and a global signing or
    hooks setting must not block it.

    An existing repo is left alone. Never fatal: with no git, or a git that
    fails, it warns and the install goes on.
    """
    if (cfg.vault / ".git").exists():
        return
    git = shutil.which("git")
    if git is None:
        print(
            f"warning: git not found — {cfg.vault} is not a git repo; install git, then re-run /scout-update.",
            file=sys.stderr,
        )
        return
    steps = [
        ["-c", "init.defaultBranch=main", "init", "-q"],
        ["config", "user.email", cfg.user_email],
        ["config", "user.name", f"{cfg.instance_name} Bot"],
        ["add", "-A"],
        [
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            "commit",
            "-q",
            "--no-verify",
            "-m",
            f"Initial {cfg.instance_name} vault",
        ],
    ]
    for args in steps:
        try:
            proc = subprocess.run([git, "-C", str(cfg.vault), *args], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            detail = str(e)
        else:
            if proc.returncode == 0:
                continue
            detail = (proc.stderr or proc.stdout).strip()
        print(f"warning: could not initialize git in {cfg.vault} (git {' '.join(args)}): {detail}", file=sys.stderr)
        return


def _stage_install_git_hook(cfg: BootstrapConfig) -> None:
    """Install the kb-lint pre-commit hook when the vault is a git repo.

    Never fatal: a foreign pre-commit hook is left alone with a warning, and a
    vault that is not a git repo (no git on the host) is skipped — the next
    /scout-update after _stage_git_init succeeds installs it.
    """
    if not (cfg.vault / ".git").exists():
        return
    from scout.kb.hook import HookConflict, install_hook

    # Prefer the engine launcher: it follows the engine pointer, so it also
    # finds an app-managed engine that has no plugin_root/.venv.
    launcher = cfg.plugin_root / "engine" / "bin" / "scoutctl"
    scoutctl = launcher if launcher.exists() else cfg.plugin_root / ".venv" / "bin" / "scoutctl"
    try:
        install_hook(cfg.vault, scoutctl=str(scoutctl))
    except HookConflict as e:
        print(f"warning: {e}", file=sys.stderr)


def _stage_seed_schedule(cfg: BootstrapConfig) -> None:
    """Seed .scout-state/schedule.yaml from plugin defaults (install only)."""
    src = cfg.plugin_root / "engine" / "scout" / "defaults" / "schedule.yaml"
    target = cfg.vault / ".scout-state" / "schedule.yaml"
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if src.exists():
        safe_write.atomic_write_bytes(target, src.read_bytes())
    else:
        safe_write.atomic_write_text(target, "schema_version: 1\nslots: {}\n")


def _dump_at(value: dict, indent: int) -> str:
    """``yaml.safe_dump(value)`` with every non-blank line shifted right by ``indent`` spaces."""
    dumped = yaml.safe_dump(value, sort_keys=False)
    return "".join(" " * indent + line if line.strip() else line for line in dumped.splitlines(keepends=True))


def _same_value(a: object, b: object) -> bool:
    """``a == b`` for parsed YAML, but type-strict all the way down.

    Python's ``1 == True`` and ``1.0 == 1`` would let ``enabled: 1`` pass for
    ``enabled: true``, and readers such as the privacy overlay take only a real
    bool. Raises ``RecursionError`` on a cyclic alias, like ``==`` does.
    """
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        assert isinstance(b, dict)
        return len(a) == len(b) and all(k in b and _same_value(v, b[k]) for k, v in a.items())
    if isinstance(a, list):
        assert isinstance(b, list)
        return len(a) == len(b) and all(_same_value(x, y) for x, y in zip(a, b, strict=True))
    return bool(a == b)


def _loads_back(text: str, value: object) -> bool:
    try:
        return _same_value(yaml.safe_load(text), value)
    except (yaml.YAMLError, RecursionError):
        return False


def _rewrite_block(key: str, block: list[str], old: object, new: object, indent: int) -> str:
    """The changed ``key`` block (its key line + body, at ``indent``) rewritten to hold ``new``.

    When both values are mappings and ``block`` is block-style (a bare ``key:``
    line, a trailing comment allowed), its children are rebuilt like the top
    level: unchanged ones byte for byte, changed ones recursed into or
    re-dumped. Otherwise, or when that rebuild does not load back as
    ``{key: new}``, the whole block is re-dumped -- losing only its own comments.
    So is a mapping with a non-string key (``1:``, YAML 1.1's ``on:``):
    ``split_blocks`` names keys by ``str()``, which wouldn't match it.
    """
    plain = _dump_at({key: new}, indent)
    if not (isinstance(old, dict) and isinstance(new, dict)) or len(block) < 2:
        return plain
    if not all(isinstance(k, str) for k in (*old, *new)):
        return plain
    head, body = block[0], block[1:]
    try:
        bare = yaml.safe_load(head[indent:]) == {key: None}
    except yaml.YAMLError:
        bare = False
    content = (line for line in body if line.strip() and not line.lstrip().startswith("#"))
    child = next((len(line) - len(line.lstrip(" ")) for line in content), None)
    if not bare or child is None or child <= indent:
        return plain
    split = yaml_blocks.split_blocks("".join(body), indent=child)
    if split is None:
        return plain
    _header, segments, trailer = split
    rebuilt = head + "".join(_rebuild_mapping(segments, trailer, old, new, indent=child))
    return rebuilt if _loads_back(rebuilt, {key: new}) else plain


def _rebuild_mapping(
    segments: list[yaml_blocks.Segment], trailer: list[str], original: dict, data: dict, *, indent: int
) -> list[str]:
    """The lines of a mapping at ``indent`` holding ``data``, rebuilt over the split of its ``original`` text."""
    # See custom_connectors._rebuild_entries for what `prev_block_text`/
    # `prev_intact` track and why: a `leading` run is only safe to emit
    # verbatim when the thing right before it in `out` is still what it
    # originally followed in `text`. A removed key's own `leading` is kept
    # here (unlike custom_connectors, which drops it with the key) -- that's
    # this function's existing, tested behavior -- but it still needs the
    # same boundary check once something *else* has already changed.
    out: list[str] = []
    prev_block_text = ""
    prev_intact = True
    for key, leading, block in segments:
        out += leading if prev_intact else yaml_blocks.fit_leading(prev_block_text, leading, indent=indent)
        if key not in data:
            prev_intact = False
            continue
        try:
            unchanged = key in original and _same_value(original[key], data[key])
        except RecursionError:
            unchanged = False  # a cyclic alias equality can't decide -- treat as changed
        block_text = "".join(block) if unchanged else _rewrite_block(key, block, original.get(key), data[key], indent)
        out.append(block_text)
        prev_block_text = block_text
        prev_intact = unchanged
    added = {key: value for key, value in data.items() if key not in {k for k, _, _ in segments}}
    if added:
        if out and not out[-1].endswith("\n"):
            out.append("\n")
        added_text = _dump_at(added, indent)
        out.append(added_text)
        prev_block_text = added_text
        prev_intact = False
    out += trailer if prev_intact else yaml_blocks.fit_leading(prev_block_text, trailer, indent=indent)
    return out


def _dump_keeping_comments(text: str, data: dict) -> str:
    """``yaml.safe_dump(data)``, but written over ``text`` so its comments survive.

    Each top-level block whose value is unchanged comes back byte-for-byte, with
    every comment inside it. A changed block-style mapping is rebuilt the same
    way one level down, and so on (see ``_rewrite_block``): only the keys that
    changed are re-dumped, so ``kb share`` setting ``privacy.federation.enabled``
    keeps every other line of ``privacy:``. Any other changed block is re-dumped
    under its original leading comments, losing the comments inside it. New keys
    are appended at the end of their mapping. Falls back to a plain dump
    whenever the text cannot be split safely, or the result would not load back
    as ``data``, and then warns on stderr if that loses comments. Splitting
    itself is shared with ``custom_connectors.write`` — see
    ``yaml_blocks.split_blocks``.
    """
    plain = yaml.safe_dump(data, sort_keys=False)

    def fallback(reason: str) -> str:
        if any(line.lstrip().startswith("#") for line in text.splitlines()):
            print(f"warning: scout-config.yaml comments not preserved ({reason})", file=sys.stderr)
        return plain

    split = yaml_blocks.split_blocks(text, indent=0)
    try:
        original = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        return fallback("the file does not parse as YAML")
    if split is None or not isinstance(original, dict):
        return fallback("its layout cannot be rewritten block by block")
    _header, segments, trailer = split

    result = "".join(_rebuild_mapping(segments, trailer, original, data, indent=0))
    try:
        loaded = yaml.safe_load(result)
    except yaml.YAMLError:
        return fallback("the block-wise rewrite did not parse")
    try:
        mismatch = not _same_value(loaded, data)
    except RecursionError:
        mismatch = True
    if mismatch:
        return fallback("the block-wise rewrite did not load back identically")
    return result


def _stage_version_stamp(cfg: BootstrapConfig, *, is_upgrade: bool) -> None:
    """Stage 7: write/update plugin.version_at_last_{setup,update} plus persist
    connector_inputs so subsequent upgrades render templates with the same values
    that setup/migration used. Without this, upgrade defaults claude_bin /
    max_budget / user_slack_id back to their fallback values, which makes
    every rendered file look changed by the plugin on every upgrade.
    """
    config_path = cfg.vault / "scout-config.yaml"
    text = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
    existing = yaml.safe_load(text) or {}
    # A blank section (`user:` with nothing under it) reads as None, which setdefault keeps.
    for section in ("user", "connectors", "auto_update", "plugin"):
        if section in existing and existing[section] is None:
            existing[section] = {}
    if "plugin" in existing and not isinstance(existing["plugin"], dict):
        existing["plugin"] = {}  # only Scout's own version stamps go here
    existing.setdefault("user", {})
    existing["user"]["name"] = cfg.user_name
    existing["user"]["email"] = cfg.user_email
    existing["instance"] = {
        "name": cfg.instance_name,
        "name_lower": cfg.instance_name_lower,
    }
    # An empty zone means "follow the host's": never stamp one the user did not
    # choose. Writing America/New_York here whenever the key was missing used
    # to undo, on the next upgrade, every vault that deleted it to follow the
    # computer's zone.
    if cfg.timezone:
        existing["timezone"] = cfg.timezone
    existing["platform"] = cfg.platform
    # Persist connectors: enabled list + inputs so upgrade can rebuild
    # BootstrapConfig faithfully without losing claude_bin/max_budget/etc.
    connectors = existing.setdefault("connectors", {})
    connectors["enabled"] = sorted(cfg.enabled_connectors)
    connectors["inputs"] = dict(cfg.connector_inputs)
    if cfg.auto_update is not None:
        auto_update = existing.setdefault("auto_update", {})
        auto_update["enabled"] = cfg.auto_update
        auto_update.setdefault("channel", "stable")
    plugin = existing.setdefault("plugin", {})
    if not is_upgrade:
        plugin["version_at_last_setup"] = cfg.plugin_version
    else:
        # Backfill version_at_last_setup if it's missing — happens for vaults
        # whose first /scout-update predates this field being persisted, and
        # for vaults whose scout-config.yaml had duplicate `plugin:` blocks
        # (PyYAML silently drops the earlier one on read). Doctor requires
        # both fields, so leaving the gap was making upgraded vaults
        # permanently red.
        plugin.setdefault("version_at_last_setup", cfg.plugin_version)
    plugin["version_at_last_update"] = cfg.plugin_version
    plugin.setdefault("applied_migrations", [])
    # Not a plain safe_dump: that round-trip deleted every comment in the file
    # on every upgrade, including the one `scoutctl budget set` writes.
    _atomic_write(config_path, _dump_keeping_comments(text, existing))


def _stage_write_engine_pointer(cfg: BootstrapConfig) -> Path | None:
    """Record where THIS engine lives (~/.local/state/scout/engine.json, §4.2).

    Gated by `skip_jobs` like the plists and `_stage_install_scoutctl_shim`
    (spec §4.2): the pointer must track the plists the doctor compares it
    with. A `--no-jobs` run leaves plists, shim and pointer alone, so a
    scratch install can never repoint Scout.app. migrate-legacy installs no
    shim but still writes the pointer, after its version stamp.
    Returns the pointer path, or None when skipped.
    """
    if cfg.skip_jobs:
        return None
    from scout.scripts.engine_pointer import current_pointer, write_pointer

    return write_pointer(current_pointer(vault=cfg.vault, managed_by=cfg.managed_by), home=Path.home())


# ---------- entry points ----------

_VAULT_MARKERS = ("scout-config.yaml", ".scout-state")

# Written by install() right after it creates the vault directory and removed
# right after the version stamp (which writes scout-config.yaml). While it
# exists the directory is an unfinished install, not a vault: detection sends
# it back to install (which resumes it) and upgrade/migrate-legacy refuse it.
# Without it, a failure between the first stage (.scout-state/) and the last
# (scout-config.yaml) looked like a legacy vault to the retry.
INSTALL_INCOMPLETE_MARKER = ".scout-state/install-incomplete"
# Root marker `scoutctl try` leaves in the folder it seeds. first_run/write.py keeps its own copy (it must not
# import this module); a test pins the two together.
TRY_MARKER = ".scout-try.json"


def install_incomplete(vault: Path) -> bool:
    return (vault / INSTALL_INCOMPLETE_MARKER).exists()


def _vault_exists(vault: Path) -> bool:
    if not vault.exists() or install_incomplete(vault):
        return False
    return any((vault / m).exists() for m in _VAULT_MARKERS)


def _refuse_interrupted_install(vault: Path) -> None:
    if install_incomplete(vault):
        raise FileNotFoundError(
            f"{vault} holds an interrupted install ({INSTALL_INCOMPLETE_MARKER} present) — "
            f"re-run `scoutctl bootstrap install` (or `scoutctl bootstrap auto`) to finish it."
        )


def blocking_sidecars(vault: Path) -> list[str]:
    """Pending sidecars that make ``upgrade`` refuse: the ``_CAT_MERGE_FILES``
    ones. A pending brain-file sidecar only skips that file
    (``brain_merge.pending_brain_sidecars``)."""
    return [
        f"{vault_rel}.proposed-merge"
        for vault_rel in _CAT_MERGE_FILES
        if (vault / f"{vault_rel}.proposed-merge").exists()
    ]


def _refuse_pending_sidecars(vault: Path) -> None:
    pending = blocking_sidecars(vault)
    if pending:
        raise RuntimeError(
            f"Unresolved proposed-merge {noun(len(pending), 'sidecar')}: {pending}. "
            f"Edit each to remove conflict markers, then "
            f"`mv <file>.proposed-merge <file>`, then re-run /scout-update."
        )


def install(cfg: BootstrapConfig) -> InstallResult:
    """Run the install pipeline. Stage 1 refuses if vault already exists.

    An interrupted install (INSTALL_INCOMPLETE_MARKER present) is not a vault,
    so re-running install() resumes it: every stage is safe to repeat. The
    existence check is repeated once the lock is held, so a second concurrent
    install of the same folder refuses rather than re-running the stages.
    """
    if _vault_exists(cfg.vault):
        raise FileExistsError(
            f"vault detected at {cfg.vault} — run /scout-update instead, "
            f"or manually remove the vault first (see Plan 8 §4.6 reset snippet)."
        )
    cfg.vault.mkdir(parents=True, exist_ok=True)
    marker = cfg.vault / INSTALL_INCOMPLETE_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(marker, "")
    lock = cfg.vault / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    acquire_lock_with_wait(lock)
    try:
        # Re-check under the lock. A concurrent install of this folder hides
        # behind the marker until its version stamp, so the check above can
        # pass while it is still running; this run then waits here for its
        # lock. Only the version stamp writes scout-config.yaml, so finding it
        # now means an install finished: refuse instead of re-running every
        # stage over it, and drop the marker this run touched (or one a crash
        # right after the stamp left behind) so the vault reads as installed.
        if (cfg.vault / "scout-config.yaml").exists():
            marker.unlink(missing_ok=True)
            raise FileExistsError(
                f"vault detected at {cfg.vault} — another install finished it while this one "
                f"waited for the lock; run /scout-update (or `scoutctl bootstrap upgrade`) instead."
            )
        _stage_create_dirs(cfg)
        _stage_managed_files(cfg)
        _stage_gitignore(cfg)
        _stage_install_only_seeds(cfg)
        _stage_seed_schedule(cfg)
        _stage_cat4_install(cfg)
        _stage_jobs_install(cfg)
        _stage_install_scoutctl_shim(cfg)
        _stage_version_stamp(cfg, is_upgrade=False)
        # After the stamp, so the vault's zone is read from its config. Host state, gitignored with its lock.
        _stage_lab_migration_done(cfg.vault, cfg.now)
        marker.unlink(missing_ok=True)
        # The folder is a vault now: `scoutctl try`'s marker has done its job (its seed files stay).
        (cfg.vault / TRY_MARKER).unlink(missing_ok=True)
        # After the stamp and the marker, so the initial commit holds the whole
        # install (scout-config.yaml included) and never the marker.
        _stage_git_init(cfg)
        _stage_install_git_hook(cfg)
        pointer = _stage_write_engine_pointer(cfg)
    finally:
        release_lock(lock)
    report = run_doctor(vault=cfg.vault, check_jobs=not cfg.skip_jobs)
    return InstallResult(vault=cfg.vault, doctor=report, pointer=pointer)


def _is_legacy_vault(vault: Path) -> bool:
    """Legacy: `.scout-state/` exists but `scout-config.yaml` doesn't.

    Indicates a Plan-5-era vault that pre-dates the Plan 8 config conventions.
    Such vaults need `scoutctl bootstrap migrate-legacy` before `upgrade` works.
    An interrupted install has the same shape but is not legacy (see
    INSTALL_INCOMPLETE_MARKER).
    """
    if install_incomplete(vault):
        return False
    return (vault / ".scout-state").exists() and not (vault / "scout-config.yaml").exists()


def _stage_migrations(cfg: BootstrapConfig) -> None:
    """Run idempotent data-format migrations on an existing vault.

    Currently: convert a single-file Wishlist + research-queue into the
    per-file format, then move the vault onto the Lab once (its open queue
    items are read after ``migrate_perfile`` has split them into files).
    ``migrate_perfile`` no-ops on already-migrated vaults and the Lab step on
    a vault with a ``.scout-state/lab-migration.json`` marker, so this is safe
    to run on every upgrade. A Lab step that fails (a corrupt marker, an
    unreadable git history) warns and lets the upgrade go on: it wrote no
    marker, so the next upgrade retries it.
    """
    migrate_perfile(cfg.vault)
    try:
        lab_migration.migrate(cfg.vault)
    except LabError as e:
        print(f"warning: lab migration skipped: {e}; the next scout-update retries", file=sys.stderr)


def _stage_lab_migration_done(vault: Path, now: _dt.datetime | None = None) -> None:
    """Mark a new vault's Lab migration ``done`` (ruling R8): it never had a research queue to move.

    Without the marker, the research topic notes Lab-era runs write would read as past research on the first
    upgrade and set off a needless grouping run. ``now`` is :attr:`BootstrapConfig.now`.
    """
    when = lab_ops.stamp(vault, now).replace(" ", "T")  # as the migration stamps it: the vault's zone
    lab_migration.write_state(vault, lab_migration.MigrationState("done", when, when, [], []))


def _stage_privacy_report(vault: Path) -> None:
    """Print the per-note privacy migration report on stderr (#453, spec §10 P5). Never edits.

    Legacy ``visibility:`` values, private links in shared files, and
    trading/brokerage folders to make local-only. Changing any of them needs the
    owner: ``/scout-update`` asks per note and per path and then runs
    ``scoutctl bootstrap privacy-migrate --set-private`` / ``--local-only``.
    A headless upgrade (self-update, the app) gets this report and nothing else.
    A failure here never fails the upgrade.
    """
    from scout.scripts import privacy_migrate

    try:
        # persist=False: no privacy-index write, so repeated upgrades stay byte-identical.
        rep = privacy_migrate.report(vault, persist=False)
    except Exception as e:  # noqa: BLE001 - a report must never fail the upgrade
        print(f"warning: privacy migration report skipped ({type(e).__name__}: {e})", file=sys.stderr)
        return
    if not rep:
        return
    print("privacy migration (nothing was changed; review it with the owner in /scout-update):", file=sys.stderr)
    for line in rep.lines():
        print(f"  {line}", file=sys.stderr)


SHARED_EDITS_NOTICE = (
    "privacy: scheduled runs may now add to notes you share, after the commit hook checks each line for private "
    "note names (privacy.shared_edits: checked, the default). The hook can't see a paraphrase. To keep shared "
    "notes frozen, set `shared_edits: refuse` under `privacy:` in scout-config.yaml and commit it."
)


def _stage_shared_edits_notice(vault: Path) -> None:
    """Say on stderr, at every upgrade until the owner picks a mode, that runs may edit shared notes.

    Only when sharing is on and ``privacy.shared_edits`` isn't set: the default ``checked``
    loosened what a run may commit to a shared note, and an upgrade must not do that unsaid.
    Never edits (repeated upgrades stay byte-identical) and never fails the upgrade.
    """
    from scout.kb.privacy import load_policy
    from scout.yaml_safe import load_yaml_key

    try:
        if not load_policy(vault).federation_enabled:
            return
        block = load_yaml_key((vault / "scout-config.yaml").read_text(encoding="utf-8"), "privacy")
    except Exception:  # noqa: BLE001 - a notice must never fail the upgrade
        return
    if isinstance(block, dict) and "shared_edits" in block:
        return
    print(SHARED_EDITS_NOTICE, file=sys.stderr)


def upgrade(cfg: BootstrapConfig) -> UpgradeResult:
    """Run the upgrade pipeline. Refuses if no vault, an interrupted install, or a legacy (pre-Plan-8) vault."""
    _refuse_interrupted_install(cfg.vault)
    if not _vault_exists(cfg.vault):
        raise FileNotFoundError(f"no vault at {cfg.vault} — {SETUP_HINT}.")
    if _is_legacy_vault(cfg.vault):
        raise RuntimeError(
            f"legacy vault detected at {cfg.vault} (no scout-config.yaml). "
            f"Run `scoutctl bootstrap migrate-legacy` first to establish a "
            f"Plan 8 baseline before running upgrade."
        )
    _refuse_pending_sidecars(cfg.vault)
    lock = cfg.vault / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    acquire_lock_with_wait(lock)
    try:
        # Migrations run FIRST so later stages (e.g. cat-4 assembly of
        # DREAMING/RESEARCH) land on an already-migrated vault. Idempotent:
        # no-ops on vaults that are already per-file or never had legacy files.
        _stage_migrations(cfg)
        vault_edits = _stage_managed_files(cfg)
        _stage_gitignore(cfg)
        # _stage_seed_schedule is idempotent (returns early if the file
        # exists) so it's safe to call on upgrade. Without it, vaults set
        # up before .scout-state/schedule.yaml was a first-class file
        # never get one written, and the dispatcher silently falls back
        # to the packaged default.
        _stage_seed_schedule(cfg)
        # Same reason, per file: a cat-2 file added after this vault was
        # installed would otherwise never reach it (#197). Create-only.
        _stage_install_only_seeds(cfg)
        cat4 = _stage_cat4_upgrade(cfg)
        conflicts = cat4.conflicts
        _stage_jobs_install(cfg)
        _stage_install_scoutctl_shim(cfg)
        _stage_version_stamp(cfg, is_upgrade=True)
        # A vault installed before #433 was never initialized: repair it here.
        _stage_git_init(cfg)
        _stage_install_git_hook(cfg)
        pointer = _stage_write_engine_pointer(cfg)
        _stage_privacy_report(cfg.vault)
        _stage_shared_edits_notice(cfg.vault)
    finally:
        release_lock(lock)
    report = run_doctor(vault=cfg.vault, check_jobs=not cfg.skip_jobs)
    return UpgradeResult(
        vault=cfg.vault,
        doctor=report,
        conflicts=conflicts,
        backups=_parked_copies(vault_edits) + cat4.backups,
        skipped=cat4.skipped,
        conflict_markers=cat4.held,
        installed=cat4.installed,
        vault_edits=vault_edits,
        pointer=pointer,
    )


def migrate_legacy(cfg: BootstrapConfig) -> MigrateLegacyResult:
    """One-time migration of a Plan-5-era vault to Plan 8 format.

    Required: cfg.vault must have ``.scout-state/`` but no ``scout-config.yaml``.

    Actions (in order):
      1. Acquire global lock.
      2. Snapshot current SKILL.md / DREAMING.md / RESEARCH.md to
         ``.scout-state/last-assembled/`` as the merge baseline, recorded as
         *seeded* so no upgrade ever overwrites or merges over them (the M3
         incident). Live files never touched.
      3. Write the managed files (scripts, hooks, runners, …) rendered against
         the user-provided cfg vars. A file no release shipped (a customised
         legacy runner) is parked under ``.scout-state/drift/`` first.
      4. Merge ``.gitignore`` (append-only), then seed the cat-2 files the
         vault lacks (never overwriting one it has).
      5. Skip cat-4 merge entirely — snapshots just established, nothing to
         merge.
      6. Job lifecycle (subject to cfg.skip_jobs), then the kb-lint
         pre-commit hook when the vault is a git repo.
      7. Write version stamps to a fresh scout-config.yaml.
      8. Doctor.

    After this, the vault is Plan 8-compatible and `upgrade()` works normally.
    Refuses an interrupted install, which has a legacy vault's shape.
    """
    _refuse_interrupted_install(cfg.vault)
    if not (cfg.vault / ".scout-state").exists():
        raise FileNotFoundError(
            f"no vault at {cfg.vault} (no .scout-state/ directory) — {SETUP_HINT} for a fresh install."
        )
    if (cfg.vault / "scout-config.yaml").exists():
        raise FileExistsError(
            f"vault at {cfg.vault} is not a legacy vault (scout-config.yaml "
            f"exists). Use `scoutctl bootstrap upgrade` instead."
        )
    lock = cfg.vault / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    acquire_lock_with_wait(lock)
    snapshots_recorded: list[str] = []
    try:
        # 1. Establish snapshots from current live cat-4 files.
        snapshot_dir = _snapshot_dir(cfg)
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        records: dict[str, brain_merge.Provenance] = {}
        for kind in brain_merge.BRAIN_KINDS:
            live = cfg.vault / f"{kind}.md"
            if live.exists():
                content = live.read_text(encoding="utf-8")
                _atomic_write(snapshot_dir / f"{kind}.md", content)
                records[f"{kind}.md"] = brain_merge.Provenance.seeded(content)
                snapshots_recorded.append(f"{kind}.md")
        _write_provenance(snapshot_dir, records)
        # 2. Seed .scout-state/schedule.yaml if missing. Legacy Plan-5-era
        #    vaults never explicitly wrote this file; the live dispatcher
        #    silently falls back to packaged defaults. Make the vault copy
        #    explicit so the doctor reports green and future schedule edits
        #    have a stable home.
        _stage_seed_schedule(cfg)
        # 3. Managed files with the now-correct template vars. A legacy vault
        #    has no record of its last render, so a file no release shipped
        #    (a customised runner) is parked, not overwritten silently.
        vault_edits = _stage_managed_files(cfg)
        _stage_gitignore(cfg)
        # 4b. Cat-2 files the legacy vault lacks (create-only, #197).
        _stage_install_only_seeds(cfg)
        # 5. SKIP cat-4 merge: snapshots just established equal current live.
        # 6. Jobs.
        _stage_jobs_install(cfg)
        _stage_install_git_hook(cfg)
        # 7. Version stamps (is_upgrade=False so both version_at_last_setup and
        #    version_at_last_update are written; setup marks "migrated at this
        #    plugin version", matching how a freshly-installed vault records it).
        _stage_version_stamp(cfg, is_upgrade=False)
        pointer = _stage_write_engine_pointer(cfg)
    finally:
        release_lock(lock)
    report = run_doctor(vault=cfg.vault, check_jobs=not cfg.skip_jobs)
    return MigrateLegacyResult(
        vault=cfg.vault,
        doctor=report,
        backups=_parked_copies(vault_edits),
        snapshots_recorded=snapshots_recorded,
        vault_edits=vault_edits,
        pointer=pointer,
    )
