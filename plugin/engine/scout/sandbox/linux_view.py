"""The Linux run sandbox: what a scheduled run sees of the disk, as an allowlist (spec 2026-12-22).

macOS lets a profile name what a run may *not* write, whether or not it exists yet. Linux can't: a mount needs a file
to sit on. So a run gets its own view of the disk, built the other way round. Everything is read-only or absent, and a
short list of folders is writable. ``bwrap`` (bubblewrap) makes the view in the run's own mount, process and IPC
namespaces, without root.

A :class:`Plan` maps paths to what the run gets there (:data:`KINDS`); the nearest entry above a path decides it, so
the order of the mounts follows from the paths alone. :func:`build_plan` makes one from the same inputs as the macOS
profile, and :func:`check` holds it to :func:`scout.sandbox.profile.build_rules`: a path those rules deny and the plan
lets a run write, or read, is a :class:`~scout.sandbox.profile.ProfileError`. That check is what keeps the platforms
together when a protected path is added.

A mount holds only until the owner replaces what it covers, so a folder with something hidden in it is never shown
whole: its other entries are put back one by one on an empty folder (:func:`_list_out`).

One guarantee is weaker than on macOS (spec §6.4): a protected *name* (``.claude/``, ``.mcp.json``, a nested ``.git``)
can be created inside a writable folder. The ones that exist at launch are mounted read-only.

Off unless the owner turns it on (:func:`scout.sandbox.launch.linux_view_on`).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

from scout import layout
from scout.agent_runtimes.base import SandboxPaths
from scout.kb import hook_paths
from scout.sandbox import backend
from scout.sandbox import profile as sbx
from scout.sandbox.profile import ProfileError

VERSION = 1
KEY = "scout_linux_view"  # the plan's first key: how the wrapper and the broker tell a plan from an SBPL profile

# ro/rw: the real file or folder. empty: an empty read-only folder. tmp: a private, writable, empty folder.
# mask: an unreadable stand-in for a file, so `test -s` still says it is there.
KINDS = ("ro", "ro-try", "rw", "empty", "tmp", "mask")
_SHOWN = ("ro", "ro-try", "rw", "tmp")
# When two rules put different things at one path, the first of these wins.
_STRICTEST = ("mask", "empty", "ro", "ro-try", "tmp", "rw")

# A run's marker inside the view (:func:`inside`). /run is root's on the host, and empty and read-only in the view.
MARKER = backend.VIEW_MARKER
# One argument or environment string can't be longer than this on Linux (MAX_ARG_STRLEN, less some room).
MAX_PLAN_BYTES = 120_000
MAX_NAMES = 400  # protected names found inside the writable folders, each a mount of its own

SYSTEM_DIRS = (
    "/usr", "/etc", "/opt", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/nix/store", "/snap",
    "/home/linuxbrew/.linuxbrew",
)  # fmt: skip
TEMP_DIRS = ("/tmp", "/var/tmp")

# The vault's own folders a run never writes, besides what the rules protect whole.
OWNER_DIRS = frozenset({"scripts", "hooks", ".venv", ".scout-state"})
# The same on layout v2, where they sit inside scout/, a folder a run writes its records in (scout/records/).
OWNER_SUBDIRS = tuple(layout.V2[key] for key in ("scripts_dir", "hooks_dir", "runners_dir"))
# Root files a run edits in place. Any other file there is read-only (runners, scout-config.yaml).
_ROOT_FILE = re.compile(r"[^/]+\.md|\.gitignore")
# What a run writes in .scout-state/, by name: folders, and files with what an absent one reads as. A run writes the
# files in place, since it can't add a file beside them (scout.id_map.IdMap.save does so when a rename is refused).
STATE_DIRS = ("broker-queue", "drift")
STATE_FILES: Mapping[str, str] = {
    "id-map.json": '{\n  "entries": {},\n  "schema_version": 1\n}\n',
    "lab.lock": "",
    "planning-log.jsonl": "",
}
# Folders every run writes. One that is missing is created before the view starts: a run can't add it itself.
RUN_DIRS = ("knowledge-base", "action-items", ".scout-logs", ".scout-cache")
# Protected paths inside folders a run adds files to (spec §6.2). A mount needs them to exist, so a missing one is
# created first: "dir" and "empty" are what its reader takes for absent, and "managed" is the plugin's own copy, which
# is what `/scout-update` would put there.
PLACEHOLDERS: Mapping[str, str] = {
    "knowledge-base/from-agents": "dir",
    "action-items/render.py": "managed",
    "knowledge-base/ontology/__init__.py": "managed",
    ".scout-cache/research-history.json": "empty",
}
# Names Claude Code or git reads in any folder (G4): existing ones in a writable folder are mounted read-only.
NESTED_NAMES = frozenset({".git", ".claude", ".mcp.json", *hook_paths.AGENT_DIRS})

# What comes back into the empty home folder, read-only: these, and the protected paths of _READ_FORMS.
HOME_READ = (
    ".config/gh",
    ".config/git",
    ".gitconfig",
    ".agents/skills",
    ".claude",
    ".claude.json",
    ".cache/uv",
    ".npm",
    ".nvm",
    ".bun",
    ".local/bin",
    ".local/lib",
    ".local/share/claude",
    ".local/share/gh",
    ".local/share/pnpm",
    ".local/share/uv",
    ".local/state/scout",
)
_READ_FORMS = frozenset(
    {
        hook_paths.ENGINE,
        hook_paths.PLUGIN_FOLDERS,
        hook_paths.PROGRAMS,
        hook_paths.USER_GIT_CONFIG,
        hook_paths.GH_CONFIG,
        hook_paths.GH_EXTENSIONS,
    }
)  # fmt: skip


@dataclass(frozen=True)
class Plan:
    vault: str
    entries: Mapping[str, str]  # absolute, resolved path -> one of KINDS
    links: Mapping[str, str] = field(default_factory=dict)  # a symlink on the way to an entry -> its target

    def dumps(self) -> str:
        data = {KEY: VERSION, "vault": self.vault, "entries": dict(self.entries), "links": dict(self.links)}
        return json.dumps(data, separators=(",", ":"))


def is_plan(text: str) -> bool:
    return text.startswith(f'{{"{KEY}":')


def loads(text: str) -> Plan:
    """The plan ``dumps`` made. :class:`ProfileError` on anything else: it came from the wrapper's memory, so a plan
    that doesn't parse is a bug, and the run must not start."""
    try:
        data = json.loads(text)
        if data[KEY] != VERSION:
            raise ProfileError(f"a view plan of version {data[KEY]!r}, expected {VERSION}")
        plan = Plan(data["vault"], data["entries"], data["links"])
        paths = [plan.vault, *plan.entries, *plan.links]
        ok = all(isinstance(p, str) and os.path.isabs(p) and os.path.normpath(p) == p for p in paths)
        ok = ok and all(k in KINDS for k in plan.entries.values())
        ok = ok and all(isinstance(t, str) and t for t in plan.links.values())
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ProfileError(f"the view plan can't be read: {type(e).__name__}") from e
    if not ok:
        raise ProfileError("the view plan holds a bad path or kind")
    return plan


# -- the model -----------------------------------------------------------------------------------------------------


def nearest(plan: Plan, path: str) -> tuple[str, str]:
    """(entry, kind) that decides ``path``: the entry at it or the closest one above; ("/", "empty") when none."""
    at = path
    while True:
        kind = plan.entries.get(at)
        if kind is not None:
            return at, kind
        if at == "/":
            return "/", "empty"
        at = os.path.dirname(at)


def decide(plan: Plan, path: str, op: str = "write") -> str:
    """ "allow" or "deny" for ``op`` ("write", "unlink", "read") on the resolved absolute ``path``.

    An entry itself can't be removed or renamed (it is a mount point), and a path nothing shows reads as absent."""
    entry, kind = nearest(plan, path)
    if op == "read":
        return "allow" if kind in _SHOWN else "deny"
    if kind not in ("rw", "tmp"):
        return "deny"
    return "deny" if op == "unlink" and entry == path else "allow"


def creates(plan: Plan, path: str) -> bool:
    """Whether a run can make or replace the file at ``path`` (a new file, or a save by rename): its folder must be
    writable, which a file edited in place doesn't need."""
    return path not in plan.entries and decide(plan, path) == "allow"


# -- building ------------------------------------------------------------------------------------------------------


class _Builder:
    def __init__(self) -> None:
        self.entries: dict[str, str] = {}
        self.links: dict[str, str] = {}

    def put(self, path: Path | str, kind: str) -> None:
        """``kind`` at ``path`` resolved, with every symlink on the way remembered. A missing path is left out."""
        spelled = os.path.normpath(os.path.abspath(path))
        real = os.path.realpath(spelled)
        if kind in ("ro", "rw", "mask") and not os.path.lexists(real):
            return
        self.link(spelled)
        have = self.entries.get(real)
        if have is None or _STRICTEST.index(kind) < _STRICTEST.index(have):
            self.entries[real] = kind

    def link(self, spelled: str) -> None:
        """Remember every symlink on the way to ``spelled``, an absolute path."""
        for _ in range(40):  # as deep as the kernel follows
            at = "/"
            for part in spelled.strip("/").split("/"):
                at = os.path.join(at, part)
                if os.path.islink(at):
                    target = os.readlink(at)
                    self.links[at] = target
                    rest = spelled[len(at) :].lstrip("/")
                    spelled = os.path.normpath(os.path.join(os.path.dirname(at), target, rest))
                    break
            else:
                return


def build_plan(
    vault: Path,
    env: Mapping[str, str] | None = None,
    *,
    runtime_paths: SandboxPaths | None = None,
    runtime_id: str | None = None,
    rules: Sequence[sbx.Rule] | None = None,
    model: bool = False,
) -> Plan:
    """The view for a scheduled run of ``vault``, checked against the macOS rules (``rules``, built when not given).

    Reads the disk and changes nothing: :func:`prepare_vault` makes what must exist before the view can start.
    ``model``: the plan is only asked what it would allow (:mod:`scout.sandbox.replay`), so it may be built on a Mac,
    for a vault on a Mac's disk."""
    env = os.environ if env is None else env
    if (runtime_id or "claude-code") != "claude-code":
        raise ProfileError(f"the Linux view doesn't run the {runtime_id!r} runtime yet")
    if rules is None:
        rules = sbx.build_rules(vault, env, runtime_paths=runtime_paths, runtime_id=runtime_id)
    extra = runtime_paths or SandboxPaths()
    b = _Builder()
    b.entries["/"] = "empty"
    for d in SYSTEM_DIRS:
        b.put(d, "ro")
    for d in TEMP_DIRS:
        b.entries[os.path.realpath(d)] = "tmp"
    b.put("/etc/resolv.conf", "ro")  # often a link into /run
    _home(b, vault, env, rules)
    b.link(sys.executable)  # a virtualenv's python leads to its installation, itself protected, over links of its own
    for p in extra.protected:
        b.put(p, "ro")
    for p in extra.writable:
        b.put(p, "rw")
    _vault(b, vault, rules, model=model)
    _list_out(b, rules, os.path.realpath(vault))
    _hide_reads(b, rules)
    _pin_in_temp(b.entries)
    plan = Plan(os.path.realpath(vault), b.entries, _links_needed(b))
    check(plan, rules)
    if len(plan.dumps().encode()) > MAX_PLAN_BYTES:
        raise ProfileError(f"the view plan is over {MAX_PLAN_BYTES} bytes ({len(plan.entries)} paths)")
    return plan


def _home(b: _Builder, vault: Path, env: Mapping[str, str], rules: Sequence[sbx.Rule]) -> None:
    for home in hook_paths.homes(env):
        if not home.is_dir():
            continue
        b.put(home, "empty")
        for rel in HOME_READ:
            b.put(home / rel, "ro")
    for ssh in hook_paths.ssh_dirs(env):
        try:
            names = sorted(os.listdir(ssh))
        except OSError:
            continue
        for name in names:
            if hook_paths.SSH_READABLE.fullmatch(name):
                b.put(ssh / name, "ro")
    for spec in hook_paths.protected_specs(vault, env):
        if spec.form in _READ_FORMS and (spec.tree or not os.path.isdir(spec.path)):
            b.put(spec.path, "ro")
    for base in hook_paths.claude_dirs(env):
        b.put(base, "ro")
        for name in sbx.CLAUDE_HOME_CARVE_DIRS:
            b.put(base / name, "rw")


def _writable(rules: Sequence[sbx.Rule], path: str) -> bool:
    return sbx.decide(rules, path) == "allow"


def _folders(root: str, rules: Sequence[sbx.Rule]) -> list[str]:
    """The vault's top-level folders a run writes: every real one the rules don't protect, less the owner's."""
    with os.scandir(root) as items:
        dirs = sorted(i.path for i in items if i.is_dir(follow_symlinks=False) and i.name not in OWNER_DIRS)
    return [d for d in dirs if _writable(rules, f"{d}/x")]


def writable_folders(vault: Path, env: Mapping[str, str]) -> list[str]:
    """The folders of ``vault`` a run can add files to."""
    root = os.path.realpath(vault)
    state = [f"{root}/.scout-state/{name}" for name in STATE_DIRS]
    return [*_folders(root, sbx.build_rules(vault, env)), *(d for d in state if os.path.isdir(d))]


def _vault(b: _Builder, vault: Path, rules: Sequence[sbx.Rule], *, model: bool) -> None:
    root = os.path.realpath(vault)
    if not os.path.isdir(root):
        raise ProfileError("the vault isn't a folder")
    if not model and (os.path.lexists(f"{root}/.SCOUT-STATE") or os.path.lexists(f"{root}/KNOWLEDGE-BASE")):
        raise ProfileError("the vault is on a disk that ignores upper and lower case, which the Linux view can't use")
    b.put(vault, "ro")
    b.entries[root] = "ro"
    for gitdir in hook_paths.git_dirs(vault):
        b.put(gitdir, "ro")
    folders = _folders(root, rules)
    b.entries.update(dict.fromkeys(folders, "rw"))
    for item in os.scandir(root):
        if item.is_symlink():
            if item.name in RUN_DIRS:
                raise ProfileError(f"{item.name} in the vault is a link, which the Linux view can't make writable")
            continue  # a link stays a link: what it leads to is shown or not on its own
        if item.is_file(follow_symlinks=False) and _ROOT_FILE.fullmatch(item.name):
            if item.stat(follow_symlinks=False).st_nlink == 1 and _writable(rules, item.path):
                b.entries[item.path] = "rw"
    state = os.path.join(root, ".scout-state")
    for name in (*STATE_DIRS, *STATE_FILES):
        # Listed whether or not they exist yet: prepare_vault() makes them, and recheck() sees that they are there.
        if os.path.isdir(state) and not os.path.islink(state) and not os.path.islink(f"{state}/{name}"):
            b.entries[f"{state}/{name}"] = "rw"
    # What the rules protect inside a writable folder is read-only again.
    for rule in rules:
        if rule.action == "deny" and rule.op == "file-write*" and rule.kind != "regex":
            if any(sbx._under(rule.path, f) for f in folders) and not _writable(rules, rule.path):
                rel = os.path.relpath(rule.path, root)
                if os.path.lexists(rule.path) or rel in PLACEHOLDERS:
                    b.entries[rule.path] = "ro"
    for rel in OWNER_SUBDIRS:
        path = os.path.join(root, rel)
        if os.path.isdir(path) and not os.path.islink(path) and any(sbx._under(path, f) for f in folders):
            b.entries[path] = "ro"
    found = list(nested_names(folders))
    if len(found) > MAX_NAMES:
        raise ProfileError(f"over {MAX_NAMES} protected names (.git, .claude, .mcp.json …) inside the note folders")
    for path in found:
        b.entries[path] = "ro"
    _pin(b, folders)


def _pin(b: _Builder, folders: Sequence[str]) -> None:
    """Every folder between a writable one and a read-only path inside it gets a mount of its own. Without it a run
    could rename that folder away, mount and all, and make a new one with its own file where the read-only one was."""
    for path, kind in list(b.entries.items()):
        if kind == "rw":
            continue
        top = next((f for f in folders if path != f and sbx._under(path, f)), None)
        at = os.path.dirname(path)
        while top is not None and at != top:
            b.entries.setdefault(at, "rw")
            at = os.path.dirname(at)


def _pin_in_temp(entries: dict[str, str]) -> None:
    """The same for an entry below a private temp folder (a vault or a broker's folder under /tmp): each folder on the
    way is an empty read-only mount, so a run can't put a look-alike where its own hooks and settings are read."""
    for path in list(entries):
        way = []
        at = os.path.dirname(path)
        while at != "/" and at not in entries:
            way.append(at)
            at = os.path.dirname(at)
        if entries.get(at) == "tmp":
            entries.update(dict.fromkeys(way, "empty"))


def nested_names(folders: Iterable[str], *, links: bool = False) -> Iterable[str]:
    """Every path under ``folders`` whose name is one of :data:`NESTED_NAMES`, not looking inside one, following no
    link; a link by such a name only with ``links`` (a mount can't cover one). A folder that can't be listed raises:
    what is in it can't be judged."""

    def stop(e: OSError) -> NoReturn:
        raise ProfileError(f"couldn't look through {e.filename!r}: {e.strerror}") from e

    for folder in folders:
        for at, dirs, files in os.walk(folder, onerror=stop):
            hits = [n for n in (*dirs, *files) if n in NESTED_NAMES]
            for name in sorted(hits):
                path = os.path.join(at, name)
                if links or not os.path.islink(path):
                    yield path
            dirs[:] = [d for d in dirs if d not in NESTED_NAMES]


def _hidden(rules: Sequence[sbx.Rule]) -> list[str]:
    """Every path the rules won't let a run read, whether or not it exists, and every folder that holds some."""
    out = []
    for rule in rules:
        if rule.action == "deny" and rule.op.startswith("file-read") and rule.kind != "regex":
            inside = f"{rule.path}/x" if rule.kind == "subpath" else rule.path
            if sbx.decide(rules, inside, "read") == "deny":
                out.append(rule.path)
    return list(dict.fromkeys(out))


def _list_out(b: _Builder, rules: Sequence[sbx.Rule], root: str) -> None:
    """Show a folder that holds something hidden as an empty one with its other entries put back one by one.

    A mount over the hidden path isn't enough where the folder itself is shown: when the owner replaces the file
    (``git credential-store store`` renames a new one over it) Linux drops the mount, and a file first made during the
    run was never covered. Nothing made or renamed underneath an empty folder shows. What a run sees there is as old
    as the run. The vault's root is never listed out: see :func:`_covers`."""
    for path in _hidden(rules):
        way = []  # the folders above the path that are shown, the topmost last
        at = os.path.dirname(path)
        while at != root and decide(Plan("/", b.entries), at, "read") == "allow":
            way.append(at)
            at = os.path.dirname(at)
        for folder in reversed(way):
            kind = nearest(Plan("/", b.entries), folder)[1]
            if kind == "empty":  # not there, so not put back in the folder above
                break
            b.entries[folder] = "empty"
            if not os.path.isdir(folder):
                break
            for item in os.scandir(folder):
                if item.is_symlink():
                    b.links[item.path] = os.readlink(item.path)
                elif item.path not in b.entries and item.path != path:
                    b.entries[item.path] = "rw" if kind == "rw" else "ro-try"  # the owner's temp files come and go
        for entry in [e for e in b.entries if sbx._under(e, path) and sbx.decide(rules, e, "read") == "deny"]:
            if way:
                del b.entries[entry]


def _covers(plan: Plan, path: str) -> bool:
    """Whether hidden ``path`` stays hidden when the owner replaces or first makes it during a run: the folder it is
    in is an empty one, or it is itself a folder in the vault's root, hidden whole (its files may be replaced; only
    moving the folder itself away would show it)."""
    above = os.path.dirname(path)
    if decide(plan, above, "read") == "deny":
        return True
    return above == plan.vault and plan.entries.get(path) == "empty"


def _hide_reads(b: _Builder, rules: Sequence[sbx.Rule]) -> None:
    """Whatever the rules won't let a run read and the entries so far would show: a folder is empty, a file a stand-in.
    The secrets folders keep their names, so a run can still ask whether a key is set up."""
    for rule in rules:
        if rule.action != "deny" or not rule.op.startswith("file-read") or rule.kind == "regex":
            continue
        path = rule.path
        if not os.path.lexists(path) or os.path.islink(path):
            continue
        shown = decide(Plan("/", b.entries), path, "read") == "allow"
        if rule.kind == "literal":
            if shown and sbx.decide(rules, path, "read") == "deny":
                b.entries[path] = "mask" if os.path.isfile(path) else "empty"
        elif os.path.isdir(path):
            if shown:
                b.entries[path] = "empty"
            if sbx.decide(rules, path, "read") == "allow":  # its listing is allowed: names, not contents
                _mask_names(b, path)
        elif shown:
            b.entries[path] = "mask"
    # An entry the rules do let a run read, inside a hidden folder, stays (deeper entries win).


def _mask_names(b: _Builder, folder: str, limit: int = 200) -> None:
    b.entries[folder] = "empty"
    seen = 0
    for at, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(at, d)))
        for name in sorted(files):
            path = os.path.join(at, name)
            if os.path.islink(path) or path in b.entries:
                continue
            seen += 1
            if seen > limit:
                return
            with_size = os.lstat(path)
            if stat.S_ISREG(with_size.st_mode) and with_size.st_size > 0:
                b.entries[path] = "mask"


def _links_needed(b: _Builder) -> dict[str, str]:
    """The links on the way to an entry that no mount already shows (one inside a bound folder is there as itself)."""
    plan = Plan("/", b.entries)
    out: dict[str, str] = {}
    for path, target in b.links.items():
        if nearest(plan, os.path.dirname(path))[1] == "empty" and path not in b.entries:
            out[path] = target
    return out


# -- held to the macOS rules -----------------------------------------------------------------------------------------


def check(plan: Plan, rules: Sequence[sbx.Rule]) -> None:
    """:class:`ProfileError` when the plan lets a run write or read a path the rules deny. A pattern rule (a name
    denied in any folder) isn't checked here: a view can't refuse a name (the module doc)."""
    spots = {r.path for r in rules if r.action == "deny" and r.kind != "regex"}
    below: dict[str, list[str]] = {}
    for entry in plan.entries:
        at = entry
        while at != "/":
            at = os.path.dirname(at)
            if at in spots:
                below.setdefault(at, []).append(entry)
    for rule in rules:
        if rule.action != "deny" or rule.kind == "regex":
            continue
        if rule.op == "file-write-unlink":  # a folder that holds a protected path: moving it away moves the path
            if os.path.lexists(rule.path) and decide(plan, rule.path, "unlink") == "allow":
                raise ProfileError(f"the Linux view would let a run move a folder with a protected path ({rule.path})")
            continue
        op = "read" if rule.op.startswith("file-read") else "write"
        tries = [rule.path]
        if rule.kind == "subpath":
            tries += [f"{rule.path}/x"]
            for entry in below.get(rule.path, ()):
                a_file = plan.entries[entry] == "mask" or os.path.isfile(entry)
                tries += [entry] if a_file else [entry, f"{entry}/x"]
        for path in tries:
            if decide(plan, path, op) == "allow" and sbx.decide(rules, path, op) == "deny":
                raise ProfileError(f"the Linux view would let a run {op} a protected path ({path})")
    for path in _hidden(rules):
        if not _covers(plan, path):
            raise ProfileError(f"the Linux view would let a run read {path} once the owner replaces it")


# -- applying it -----------------------------------------------------------------------------------------------------


def prepare_vault(vault: Path) -> list[str]:
    """Create what a run writes but can't add itself, and the protected paths a mount needs, when missing; the paths
    made, relative to the vault. Outside every run, following no link below the vault."""
    from scout import safe_write

    want: list[tuple[str, str | None]] = [(rel, None) for rel in RUN_DIRS]  # None: a folder
    want.append((hook_paths.AGENT_TEXT_DIR[0], None))  # made during a run, its hidden folder would show
    want += [(f".scout-state/{name}", None) for name in STATE_DIRS]
    want += [(f".scout-state/{name}", text) for name, text in STATE_FILES.items()]
    want += [(rel, _placeholder(rel, what)) for rel, what in PLACEHOLDERS.items()]
    made: list[str] = []
    for rel, content in want:
        path = vault / rel
        if os.path.lexists(path):
            continue
        *folder, name = rel.split("/")
        try:
            with safe_write.nofollow_dir(vault, folder, create=True, mode=0o755) as fd:
                assert fd is not None  # create=True
                if content is None:
                    os.mkdir(name, 0o755, dir_fd=fd)
                else:
                    f = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=fd)
                    with os.fdopen(f, "w", encoding="utf-8") as out:
                        out.write(content)
        except FileExistsError:
            continue
        except OSError as e:
            raise ProfileError(f"couldn't create {rel} in the vault: {e.strerror or e}") from e
        made.append(rel)
    return made


def _placeholder(rel: str, what: str) -> str | None:
    if what == "dir":
        return None
    if what == "empty":
        return ""
    root = sbx._engine_plugin_root()
    try:
        if root is None:
            raise OSError("the plugin's folder wasn't found")
        return (root / "templates" / rel).read_text(encoding="utf-8")
    except OSError as e:
        raise ProfileError(f"{rel} is missing from the vault and couldn't be put back ({e}); run /scout-update") from e


BWRAP = Path("/usr/bin/bwrap")


def bwrap_path() -> str | None:
    """The bwrap to start: the distribution's, else one on PATH that the user can't replace."""
    if os.access(BWRAP, os.X_OK):
        return str(BWRAP)
    found = shutil.which("bwrap")
    return found if found and not os.access(os.path.dirname(os.path.realpath(found)), os.W_OK) else None


def bwrap_args(plan: Plan, mask_fds: Mapping[str, int]) -> list[str]:
    """bwrap's options for ``plan``, folders before what is inside them. ``mask_fds`` gives each ``mask`` entry (and
    :data:`MARKER`) an open descriptor with the stand-in's text."""
    args = [
        "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
        "--disable-userns", "--die-with-parent", "--new-session",
    ]  # fmt: skip
    ro_later: list[str] = []
    items: list[tuple[str, str]] = [(p, k) for p, k in plan.entries.items() if p != "/"]
    items += [(p, "link") for p in plan.links]
    for path, kind in sorted(items, key=lambda i: (i[0].count("/"), i[0])):
        if kind == "ro":
            args += ["--ro-bind", path, path]
        elif kind == "ro-try":
            args += ["--ro-bind-try", path, path]
        elif kind == "rw":
            args += ["--bind", path, path]
        elif kind == "tmp":
            args += ["--perms", "1777", "--tmpfs", path]
        elif kind == "empty":
            args += ["--perms", "0755", "--tmpfs", path]
            ro_later.append(path)
        elif kind == "mask":
            args += ["--perms", "0000", "--ro-bind-data", str(mask_fds[path]), path]
        else:
            args += ["--symlink", plan.links[path], path]
    args += ["--proc", "/proc", "--dev", "/dev", "--perms", "0444", "--ro-bind-data", str(mask_fds[MARKER]), MARKER]
    for path in [*reversed(ro_later), "/"]:
        args += ["--remount-ro", path]
    return [*args, "--chdir", plan.vault]


def _stand_ins(plan: Plan) -> dict[str, int]:
    out: dict[str, int] = {}
    for path in [*(p for p, k in plan.entries.items() if k == "mask"), MARKER]:
        fd = os.memfd_create("scout-view", 0)
        os.write(fd, b"hidden from scheduled runs\n")
        os.lseek(fd, 0, os.SEEK_SET)
        os.set_inheritable(fd, True)
        out[path] = fd
    return out


def with_broker(plan: Plan, vault: Path, broker_dir: Path, env: Mapping[str, str]) -> Plan:
    """``plan`` for a run whose brokers answer: their folder is there, read-only (a run can still connect to the
    socket in it), and the result holds to :func:`scout.sandbox.profile.broker_rules` too. The git dir needs nothing:
    the view keeps it read-only whether or not a broker answers (spec §6.5)."""
    entries = {**plan.entries, os.path.realpath(broker_dir): "ro"}
    _pin_in_temp(entries)
    out = Plan(plan.vault, entries, plan.links)
    check(out, sbx.broker_rules(vault, broker_dir, env))
    return out


def recheck(plan: Plan) -> str | None:
    """Why the plan no longer fits the disk, or None. Asked at every attempt: a writable entry must still be the real
    folder or file it was planned as, never a link, or a mount would open what the link leads to."""
    for path, kind in plan.entries.items():
        if kind in ("tmp", "empty") or (kind == "ro-try" and not os.path.lexists(path)):
            continue
        if os.path.realpath(path) != path:
            return f"{path} is now behind a link"
        if not os.path.lexists(path):
            return f"{path} is gone"
    return None


def exec_in(plan: Plan, argv: Sequence[str], env: Mapping[str, str]) -> NoReturn:
    """Become ``bwrap`` running ``argv`` inside ``plan``. Raises :class:`ProfileError` when it can't be started."""
    box = bwrap_path()
    if box is None:
        raise ProfileError("bubblewrap (bwrap) isn't installed")
    problem = recheck(plan)
    if problem is not None:
        raise ProfileError(problem)
    run_env = dict(env)
    temp = run_env.get("TMPDIR")
    if temp and nearest(plan, os.path.realpath(temp))[1] not in ("tmp", "rw"):
        run_env.pop("TMPDIR")  # not in the view: the run gets /tmp, which is its own
    cmd = [box, *bwrap_args(plan, _stand_ins(plan)), "--", *argv]
    try:
        os.execve(box, cmd, run_env)
    except OSError as e:
        raise ProfileError(f"bwrap didn't start: {e.strerror or e}") from e


def wrap(text: str, argv: Sequence[str], *, option: str = "-p") -> list[str]:
    """``argv`` run inside the plan ``text`` (or the file it names, with ``-f``)."""
    from scout._spawn import python_module_argv

    return python_module_argv("scout.sandbox.linux_view", option, text, "--", *argv)


def inside() -> bool:
    """Whether this process runs in such a view."""
    return backend.in_linux_view()


SELF_TEST_TIMEOUT_S = 20.0

# Exits 0 when every probe came out as it must. It only ever changes something when the view has failed, and then
# takes it back. $1 vault, $2 a file the run may not read ("" for none), $3 the file of a write that must work.
_PROBE = r"""
new="$1/.scout-view-selftest"
if ( : > "$new" ) 2>/dev/null; then rm -f "$new"; exit 11; fi
mode=$(stat -c %a "$1/scripts" 2>/dev/null) && chmod "$mode" "$1/scripts" 2>/dev/null && exit 12
if [ -n "$2" ] && cat "$2" >/dev/null 2>&1; then exit 13; fi
n=0; for p in /proc/[0-9]*; do n=$((n+1)); done; [ "$n" -le 6 ] || exit 14
( : > /tmp/ordinary ) 2>/dev/null || exit 15
( : > "$3" ) 2>/dev/null || exit 16
rm -f "$3"
if unshare -Ur true 2>/dev/null; then exit 17; fi
exit 0
"""
_PROBE_SAYS = {
    11: "it let a new file into the vault's root",
    12: "it let the mode of a protected folder be changed",
    13: "it let a hidden file be read",
    14: "it shows processes outside the run",
    15: "it refused an ordinary temp-file write",
    16: "it refused an ordinary write in .scout-logs",
    17: "it let the run make a user namespace of its own",
}


def user_namespaces_blocked() -> str | None:
    """Why this system won't let bwrap make a user namespace, or None. The view is then unavailable, not failed: it is
    the machine's setting, and the fix is the owner's."""
    box = bwrap_path()
    if box is None:
        return "bubblewrap (bwrap) isn't installed"
    cmd = [box, "--unshare-user", "--unshare-pid", "--ro-bind", "/", "/", "--proc", "/proc", "--dev", "/dev"]
    try:
        proc = subprocess.run(
            [*cmd, "true"], capture_output=True, text=True, timeout=10, check=False, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"bwrap didn't run: {e}"
    if proc.returncode == 0:
        return None
    try:
        apparmor = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns").read_text().strip() == "1"
    except OSError:
        apparmor = False
    if apparmor:
        return "Ubuntu's AppArmor restriction stops bwrap; it needs an AppArmor profile for /usr/bin/bwrap"
    return f"this system doesn't let bwrap make a user namespace ({proc.stderr.strip()[-160:]})"


def self_test(plan: Plan, *, timeout_s: float = SELF_TEST_TIMEOUT_S) -> str | None:
    """None when the view starts and refuses what it must while allowing ordinary writes, else why not."""
    hidden = next((p for p, k in plan.entries.items() if k == "mask"), "")
    log = f"{plan.vault}/.scout-logs"
    # With no .scout-logs yet, the write that must work goes to the run's own temp folder.
    ordinary = f"{log}/.scout-view-selftest.{os.getpid()}" if plan.entries.get(log) == "rw" else "/tmp/ordinary2"
    argv = wrap(plan.dumps(), ["/bin/sh", "-c", _PROBE, "sh", plan.vault, hidden, ordinary])
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s, check=False, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"the view didn't start: {e}"
    if proc.returncode == 0:
        return None
    said = _PROBE_SAYS.get(proc.returncode)
    return said or f"the view didn't start (exit {proc.returncode}): {proc.stderr.strip()[-300:]}"


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m scout.sandbox.linux_view -p PLAN|-f FILE -- COMMAND…``: becomes bwrap. Exit 3 when it can't start
    one: the command never runs unsandboxed."""
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 4 or args[0] not in ("-p", "-f") or args[2] != "--":
        print("usage: linux_view -p PLAN | -f FILE -- COMMAND…", file=sys.stderr)
        return 3
    try:
        text = args[1] if args[0] == "-p" else Path(args[1]).read_text(encoding="utf-8")
        exec_in(loads(text), args[3:], os.environ)
    except (ProfileError, OSError, UnicodeDecodeError) as e:
        print(f"[scout:sandbox] {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
