"""``scoutctl agent-runtime install <runtime> [--check]`` (plan 2C.4): a per-run-home runtime's template, made and
checked by the owner, outside any run.

For ``codex`` and ``gemini`` (#889) it is steps 1, 3 and 4 below, with no first start: the folder, private;
:data:`run_home.PRUNE`'s entries removed; and Scout's ``hooks`` key in the template's ``.codex/hooks.json`` or
``.gemini/settings.json`` (``codex_gate.gate_config``, ``gemini_gate.gate_config``), every other key kept. Never the
owner's own ``~/.codex`` or ``~/.gemini``. A run's codex finds its sign-in in the clone's ``.codex`` (``CODEX_HOME``)
and a run's gemini in the clone's ``.gemini``: the owner signs the template in once (docs/runtimes.md).

Every scheduled agy run gets a ``HOME`` cloned from ``~/.scout-agent-homes/antigravity/template``
(:mod:`scout.agent_runtimes.run_home`). ``install`` makes that template:

1. the folder, private (:func:`run_home.make_template`);
2. agy's first start in it, outside the sandbox and without a model turn (``agy models``: signed out it exits 1
   in under a second, having written ``~/.gemini/config``'s first-start files; ``agy -p /usage`` waits on a
   sign-in instead. 2C.4 spike, agy 1.5.25). A run never makes a first start: the run profile denies those files;
3. :data:`run_home.PRUNE`'s entries removed, so no clone starts with a conversation or the first start's logs,
   and :data:`run_home.XDG_FOLDERS` made, empty and private (#906 review);
4. Scout's ``scout`` key in the template's ``.gemini/config/hooks.json`` (``antigravity_gate.gate_config``),
   every other key kept. It is never the owner's own ``~/.gemini``.

A link anywhere on the way to what the first start writes or prune removes is refused before agy starts: agy would
write through it, outside the template (#904 review). The first start runs agy with the updater off, no ``XDG_*``,
in a process group of its own that is killed when agy exits (:mod:`scout.agent_runtimes.oneshot`).

``--check`` writes nothing in the template and lists each way it differs from that (drift): the runners' refusal
check reads the same comparison for the hooks (rule 4b, :func:`gate_drift`). Given the CLI, it also checks whether
a clone of the template is signed in and records the answer (:mod:`scout.agent_runtimes.auth_cache`), which health
and the runners' check read (``signed_out``). Both also report any hook file in the vault Scout didn't write (spec
§8.5): Scout writes none there, so each is the owner's to look at.

``scoutctl agent-runtime signin <runtime>`` (:func:`signin`, plan 2C.5) signs the template in: agy in the owner's
terminal with ``HOME`` the template and its file token store forced, so the sign-in is a file every clone carries
(``hook_paths.AGENT_TOKEN_FILES``; a run's tools may never read or write it). Until then the recorded answer is
signed out and the runners' check refuses agy runs.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from scout.agent_runtimes import oneshot, run_home
from scout.agent_runtimes.base import GateContext, GeneratedFile

# The runtimes `install` makes a template for: those that run in a per-run HOME.
INSTALLABLE: tuple[str, ...] = ("antigravity", "codex", "gemini")
# The first start, as arguments to the CLI: no model turn, no sign-in wait (2C.4 spike, agy 1.5.25). Only agy needs
# one: Codex CLI and Gemini CLI write their state on their own first run, and a run starts with no first-start files
# missing (#889). Their templates hold only Scout's hooks until the owner signs one in.
FIRST_START_ARGV: Mapping[str, tuple[str, ...]] = {"antigravity": ("models",)}
# What a first start leaves, relative to the home; a template without them makes every run fail (agy exits 1 on a
# first start the run profile denies).
FIRST_START_FILES: Mapping[str, tuple[str, ...]] = {
    "antigravity": (
        ".gemini/config/.migrated",
        ".gemini/config/config.json",
        ".gemini/config/mcp_config.json",
        ".gemini/config/projects/default-cli-project.json",
    )
}
FIRST_START_TIMEOUT_S = 60.0
# Left by a CLI that updates itself (agy's updater, 2C.4 spike): reported, never removed.
UPDATER: Mapping[str, str] = {"antigravity": ".gemini/antigravity-cli/updater"}
# Hook files an agent CLI would load from the vault (spec §8.5). Scout writes none of them.
VAULT_HOOK_FILES: tuple[str, ...] = (
    ".agents/hooks.json",
    ".codex/hooks.json",
    ".codex/config.toml",
    ".gemini/settings.json",
    ".gemini/config/hooks.json",
)

# How the first start is run: ``oneshot.run_group``'s shape (argv, env=, cwd=, timeout_s=). Tests pass a fake.
Runner = Callable[..., oneshot.Result]


class InstallError(Exception):
    """The template couldn't be made as Scout writes it. Nothing a run uses is half-written: a clone is taken only
    from a template the check passes."""


@dataclass
class InstallReport:
    runtime: str
    template: Path
    changed: list[str] = field(default_factory=list)  # what install did, in words
    drift: list[str] = field(default_factory=list)  # how the template differs (``--check``)
    foreign: list[str] = field(default_factory=list)  # vault hook files Scout didn't write
    notes: list[str] = field(default_factory=list)  # worth knowing, not wrong
    signed_in: bool | None = None  # a clone's sign-in, when ``--check`` asked (None: not asked, or can't tell)

    def to_dict(self) -> dict[str, Any]:
        return {
            "runtime": self.runtime,
            "template": str(self.template),
            "changed": list(self.changed),
            "drift": list(self.drift),
            "foreign": list(self.foreign),
            "notes": list(self.notes),
            "signed_in": self.signed_in,
        }


def default_scoutctl() -> Path:
    """The engine's launcher, as the installed hook command calls it (``hook_probe.default_scoutctl``'s path)."""
    return Path(__file__).resolve().parents[2] / "bin" / "scoutctl"


def translator(runtime_id: str) -> ModuleType:
    """The runtime's gate translator, which writes its hook config (``gate_config``)."""
    if runtime_id == "antigravity":
        from scout.agent_runtimes import antigravity_gate

        return antigravity_gate
    if runtime_id == "codex":
        from scout.agent_runtimes import codex_gate

        return codex_gate
    if runtime_id == "gemini":
        from scout.agent_runtimes import gemini_gate

        return gemini_gate
    raise InstallError(f"Scout has nothing to install for the {runtime_id!r} runtime")


def _check_runtime(runtime_id: str) -> None:
    if runtime_id not in INSTALLABLE:
        raise InstallError(f"Scout has nothing to install for the {runtime_id!r} runtime")


def _rel(path: Path, home: Path) -> str:
    return path.relative_to(home).as_posix()


_MISSING = object()


def _managed(runtime_id: str, gen: GeneratedFile, first: bool) -> list[tuple[tuple[str, ...], Any]]:
    """What Scout manages in one generated config file, as (path in the file, value): its hooks key, and in the
    runtime's first file the translator's ``MANAGED_SETTINGS`` (gemini's ``hooksConfig``, telemetry and self-update:
    #889 review, S3)."""
    out: list[tuple[tuple[str, ...], Any]] = [((gen.marker,), json.loads(gen.content)[gen.marker])]
    if first:
        out += list(getattr(translator(runtime_id), "MANAGED_SETTINGS", {}).items())
    return out


def _get(doc: Any, path: tuple[str, ...]) -> Any:
    for key in path:
        if not isinstance(doc, dict) or key not in doc:
            return _MISSING
        doc = doc[key]
    return doc


def _set(doc: dict[str, Any], path: tuple[str, ...], value: Any, rel: str) -> None:
    for key in path[:-1]:
        nxt = doc.setdefault(key, {})
        if not isinstance(nxt, dict):
            raise InstallError(f"{key!r} in the template's {rel} isn't a JSON object; Scout won't overwrite it")
        doc = nxt
    doc[path[-1]] = value


def gate_drift(
    runtime_id: str, *, scoutctl: Path | None = None, base: Path | None = None, home: Path | None = None
) -> list[str]:
    """How the template's installed hook config differs from what this engine writes; ``[]`` when it matches.

    Only what Scout manages is compared (:func:`_managed`): its hooks key, and every other setting of the file that
    decides whether those hooks run or what the CLI sends or updates (gemini's ``hooksConfig``). The owner may keep
    other settings beside them. A link on the way to the file is drift, never followed. ``home`` compares a run home
    (a clone of the template) instead: what a run in it loads, and the one copy a run's own process may read (the
    run sandbox denies every run the template, ``sandbox.profile.run_home_read_rules``).
    """
    _check_runtime(runtime_id)
    template = home if home is not None else run_home.template_dir(runtime_id, base)
    where = "the run home" if home is not None else "the template"
    ctx = GateContext(scoutctl=scoutctl or default_scoutctl(), home=template)
    drift: list[str] = []
    for i, gen in enumerate(translator(runtime_id).gate_config(ctx)):
        rel = _rel(gen.path, template)
        try:
            path = run_home._inside(template, rel)
        except run_home.RunHomeError as e:
            drift.append(str(e))
            continue
        if path.is_symlink():
            drift.append(f"{rel} in {where} is a link")
            continue
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            drift.append(f"Scout's hooks aren't installed in {where} ({rel} is missing)")
            continue
        except (OSError, UnicodeDecodeError, ValueError) as e:
            drift.append(f"{rel} in {where} isn't readable JSON ({type(e).__name__})")
            continue
        for key, expected in _managed(runtime_id, gen, i == 0):
            if _get(current, key) == expected:
                continue
            if key == (gen.marker,):
                drift.append(f"Scout's {gen.marker!r} hooks in {where}'s {rel} aren't what this engine writes")
            else:
                drift.append(f"{'.'.join(key)} in {where}'s {rel} isn't what Scout writes ({json.dumps(expected)})")
    return drift


def vault_hook_files(vault: Path | None) -> list[str]:
    """Each hook file in the vault an agent CLI would load (:data:`VAULT_HOOK_FILES`): Scout writes none."""
    if vault is None:
        return []
    return [rel for rel in VAULT_HOOK_FILES if (vault / rel).exists() or (vault / rel).is_symlink()]


def _oneshot_env(runtime_id: str, template: Path, base_env: Mapping[str, str]) -> dict[str, str]:
    """A one-off CLI's environment with ``HOME`` set to the template: a run's (no key, no endpoint), updater off."""
    from scout.agent_runtimes import registry
    from scout.agent_runtimes.antigravity import Antigravity

    adapter = registry.get(runtime_id)
    if not isinstance(adapter, Antigravity):
        raise InstallError(f"Scout has nothing to install for the {runtime_id!r} runtime")
    return adapter.oneshot_env(template, base_env)


def _first_start(
    runtime_id: str, binary: Path, template: Path, base_env: Mapping[str, str], runner: Runner
) -> oneshot.Result:
    """The CLI's first start with ``HOME`` set to the template, in an empty folder, its process group killed after.
    Its exit code says nothing (signed out, ``agy models`` exits 1): the files it leaves do. ``returncode`` is
    ``None`` when it was stopped at :data:`FIRST_START_TIMEOUT_S`."""
    argv: Sequence[str] = (str(binary), *FIRST_START_ARGV[runtime_id])
    env = _oneshot_env(runtime_id, template, base_env)
    try:
        with tempfile.TemporaryDirectory(prefix="scout-agent-install-") as cwd:
            res = runner(list(argv), env=env, cwd=cwd, timeout_s=FIRST_START_TIMEOUT_S)
    except OSError as e:
        raise InstallError(f"the CLI's first start in the template failed: {e}") from e
    return res


def links(runtime_id: str, template: Path) -> list[str]:
    """Each link on the way to what the first start writes or prune removes (``.gemini``, ``.gemini/config``,
    ``.gemini/config/projects``, ``.gemini/antigravity-cli`` …), and each first-start file that is itself a link:
    the CLI would write through it, outside the home. Checked before the first start (#904 review), and in every
    clone (``run_home.prepare``), which a run and a sign-in check start agy in."""
    found: list[str] = []
    rels = (
        *FIRST_START_FILES.get(runtime_id, ()),
        *run_home.PRUNE.get(runtime_id, ()),
        *run_home.CLONE_PRUNE.get(runtime_id, ()),
        *run_home.FORBIDDEN.get(runtime_id, ()),
    )
    for rel in rels:
        try:
            run_home._inside(template, rel)
        except run_home.RunHomeError as e:
            if str(e) not in found:
                found.append(str(e))
    found.extend(
        f"{template / rel} is a link" for rel in FIRST_START_FILES.get(runtime_id, ()) if (template / rel).is_symlink()
    )
    found.extend(e for e in run_home.xdg_links(template) if e not in found)
    return found


def _missing_first_start(runtime_id: str, template: Path) -> list[str]:
    return [
        rel
        for rel in FIRST_START_FILES.get(runtime_id, ())
        if (template / rel).is_symlink() or not (template / rel).is_file()
    ]


def _leftovers(runtime_id: str, template: Path) -> list[str]:
    return [
        rel for rel in run_home.PRUNE.get(runtime_id, ()) if (template / rel).exists() or (template / rel).is_symlink()
    ]


def _write_hooks(runtime_id: str, template: Path, scoutctl: Path) -> list[str]:
    """Scout's key into each generated config file, every other key kept; the files it changed, relative."""
    changed: list[str] = []
    for i, gen in enumerate(translator(runtime_id).gate_config(GateContext(scoutctl=scoutctl, home=template))):
        rel = _rel(gen.path, template)
        try:
            path = run_home._inside(template, rel)
        except run_home.RunHomeError as e:
            raise InstallError(str(e)) from e
        if path.is_symlink():
            raise InstallError(f"{rel} in the template is a link: Scout won't write through it")
        current: dict[str, Any] = {}
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as e:
                raise InstallError(f"{rel} in the template isn't readable JSON; Scout won't overwrite it") from e
            if not isinstance(loaded, dict):
                raise InstallError(f"{rel} in the template isn't a JSON object; Scout won't overwrite it")
            current = loaded
        merged: dict[str, Any] = json.loads(json.dumps(current))
        for key, value in _managed(runtime_id, gen, i == 0):
            _set(merged, key, value, rel)
        if merged == current:
            _private_file(path)  # already Scout's: only its mode, in case it was loosened
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(merged, indent=2) + "\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        changed.append(rel)
    return changed


def _private_file(path: Path) -> None:
    """``path``'s mode set to 0600 through a handle opened without following a link."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        raise InstallError(f"couldn't open {path.name} in the template: {e}") from e
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def install(
    runtime_id: str,
    *,
    binary: Path | None,
    check: bool = False,
    scoutctl: Path | None = None,
    vault: Path | None = None,
    base: Path | None = None,
    env: Mapping[str, str] | None = None,
    runner: Runner = oneshot.run_group,
    refresh_auth: bool = False,
) -> InstallReport:
    """Make (or, with ``check``, only compare) ``runtime_id``'s template; :class:`InstallError` when it can't be.

    ``binary`` is the CLI for the first start; ``check`` needs none. With ``check``, ``refresh_auth`` and a
    ``binary``, a clone's sign-in is checked and recorded too (:func:`auth_cache.status`); the doctor checks it on
    its own. ``base`` replaces the account home (tests).
    """
    _check_runtime(runtime_id)
    scoutctl = scoutctl or default_scoutctl()
    template = run_home.template_dir(runtime_id, base)
    report = InstallReport(runtime_id, template, foreign=vault_hook_files(vault))
    try:
        _install(runtime_id, report, binary=binary, check=check, scoutctl=scoutctl, base=base, env=env, runner=runner)
        if check and refresh_auth and binary is not None and not report.drift:
            _refresh_auth(runtime_id, binary, report, base)
        return report
    finally:
        if (updater := UPDATER.get(runtime_id)) and (template / updater).is_dir():
            report.notes.append(
                "the CLI updates itself (its updater ran in the template): after it does, re-run "
                f"scoutctl agent-runtime install {runtime_id} --check"
            )


def _refresh_auth(runtime_id: str, binary: Path, report: InstallReport, base: Path | None) -> None:
    from scout.agent_runtimes import auth_cache, registry

    auth = auth_cache.status(registry.get(runtime_id), binary, refresh=True, base=base)
    report.signed_in = auth.signed_in
    if auth.signed_in is False:
        report.notes.append(
            f"a clone of the template isn't signed in ({auth.detail}): the runs are refused until it is "
            f"({run_home.sign_in_how(runtime_id)})"
        )
    elif auth.signed_in is None:
        report.notes.append(f"couldn't tell whether a clone of the template is signed in ({auth.detail})")
    else:
        report.notes.append(f"a clone of the template is signed in ({auth.detail})")


def _install(
    runtime_id: str,
    report: InstallReport,
    *,
    binary: Path | None,
    check: bool,
    scoutctl: Path,
    base: Path | None,
    env: Mapping[str, str] | None,
    runner: Runner,
) -> InstallReport:
    template = report.template
    if check:
        if template.is_symlink() or not template.is_dir():
            report.drift.append(f"there is no template at {template}")
            return report
        report.drift.extend(links(runtime_id, template))
        if missing := _missing_first_start(runtime_id, template):
            report.drift.append(f"the CLI's first start hasn't run in the template ({missing[0]} is missing)")
        report.drift.extend(
            f"the template holds {rel}, which a run home must not start with"
            for rel in _leftovers(runtime_id, template)
        )
        report.drift.extend(
            f"the template holds {rel}, which no run home may start with: remove it"
            for rel in run_home.forbidden(template, runtime_id)
        )
        report.drift.extend(_stray(runtime_id, template))
        report.drift.extend(sign_in_file_problems(runtime_id, template)[1])
        report.drift.extend(gate_drift(runtime_id, scoutctl=scoutctl, base=base))
        report.drift[:] = list(dict.fromkeys(report.drift))  # a link both checks name is one line (#904 re-review)
        return report

    try:
        run_home.make_template(runtime_id, base)
    except run_home.RunHomeError as e:
        raise InstallError(str(e)) from e
    if found := links(runtime_id, template):
        raise InstallError(
            f"{found[0]}: Scout won't start the CLI in a template shaped like that; remove it, then re-run"
        )
    started: oneshot.Result | None = None
    if _missing_first_start(runtime_id, template):
        if binary is None:
            raise InstallError("the CLI isn't installed, so its first start can't run in the template")
        started = _first_start(runtime_id, binary, template, os.environ if env is None else env, runner)
        if missing := _missing_first_start(runtime_id, template):
            why = "" if started.returncode is not None else f", and was stopped after {FIRST_START_TIMEOUT_S:.0f}s"
            raise InstallError(f"the CLI's first start in the template didn't write {missing[0]}{why}")
        report.changed.append("ran the CLI's first start in the template")
    if held := run_home.forbidden(template, runtime_id):
        # Never removed for the owner: what put it there is worth a look first.
        raise InstallError(f"the template holds {held[0]}, which no run home may start with: remove it, then re-run")
    try:
        removed = run_home.prune(template, runtime_id)
    except run_home.RunHomeError as e:
        raise InstallError(str(e)) from e
    report.changed.extend(f"removed {rel}" for rel in removed)
    tightened, problems = sign_in_file_problems(runtime_id, template, tighten=True)
    if problems:
        raise InstallError(problems[0])
    report.changed.extend(tightened)
    try:
        report.changed.extend(f"made {rel}, empty" for rel in run_home.make_xdg_folders(template))
    except run_home.RunHomeError as e:
        raise InstallError(str(e)) from e
    report.changed.extend(f"wrote Scout's hooks into {rel}" for rel in _write_hooks(runtime_id, template, scoutctl))
    if started is not None and _asks_for_sign_in(runtime_id, started.output):
        # The first start already said the template is signed out: recorded, so health and the runners' check
        # know it before the doctor first runs (#904 re-review, N1).
        _record_signed_out(runtime_id, base)
    return report


def _interactive(argv: list[str], *, env: Mapping[str, str], cwd: str) -> int:
    """The CLI in the owner's terminal, its exit code (the owner quits it)."""
    import subprocess

    return subprocess.run(argv, env=dict(env), cwd=cwd, check=False).returncode


def signin(
    runtime_id: str,
    *,
    binary: Path,
    base: Path | None = None,
    env: Mapping[str, str] | None = None,
    interactive: Callable[..., int] = _interactive,
    tty: bool | None = None,
) -> InstallReport:
    """Sign the template in (plan 2C.5): the CLI interactively in the owner's terminal, with ``HOME`` set to the
    template, the file token store forced, the updater off and no ``XDG_*`` (:meth:`Antigravity.oneshot_env`), in an
    empty folder. The owner signs in in the browser, then quits. After it: :data:`run_home.PRUNE`'s entries removed
    (the session's log and history), the template checked as ``install --check`` checks it, and a clone's sign-in
    checked and recorded (:func:`auth_cache.status`), which health and the runners' check read.

    :class:`InstallError` when there is no template as ``install`` makes it, or no terminal to sign in from.
    """
    _check_runtime(runtime_id)
    if how := run_home.SIGN_IN.get(runtime_id):  # codex and gemini sign in with their own steps (#889)
        raise InstallError(f"Scout doesn't start {runtime_id} to sign it in: {how}")
    template = run_home.template_dir(runtime_id, base)
    if template.is_symlink() or not template.is_dir() or _missing_first_start(runtime_id, template):
        raise InstallError(f"there is no template to sign in yet: run scoutctl agent-runtime install {runtime_id}")
    if found := links(runtime_id, template):
        raise InstallError(f"{found[0]}: Scout won't start the CLI in a template shaped like that")
    if held := run_home.forbidden(template, runtime_id):
        raise InstallError(f"the template holds {held[0]}, which no run home may start with: remove it, then re-run")
    tightened, problems = sign_in_file_problems(runtime_id, template, tighten=True)
    if problems:  # a link or a foreign file there: agy would write the new sign-in through it
        raise InstallError(problems[0])
    if not (os.isatty(0) and os.isatty(1) if tty is None else tty):
        raise InstallError("signing in is interactive: run this in a terminal")
    run_env = _oneshot_env(runtime_id, template, os.environ if env is None else env)
    with tempfile.TemporaryDirectory(prefix="scout-agent-signin-") as cwd:
        try:
            interactive([str(binary)], env=run_env, cwd=cwd)
        except OSError as e:
            raise InstallError(f"the CLI didn't start: {e}") from e
    report = InstallReport(runtime_id, template, changed=list(tightened))
    try:
        report.changed.extend(f"removed {rel}" for rel in run_home.prune(template, runtime_id))
    except run_home.RunHomeError as e:
        raise InstallError(str(e)) from e
    report.drift.extend(_stray(runtime_id, template))
    tightened, problems = sign_in_file_problems(runtime_id, template, tighten=True)
    report.changed.extend(tightened)
    report.drift.extend(problems)
    _refresh_auth(runtime_id, binary, report, base)
    return report


def _owner_uid() -> int:
    return os.getuid()


def sign_in_file_problems(runtime_id: str, template: Path, *, tighten: bool = False) -> tuple[list[str], list[str]]:
    """Each of the template's sign-in files (``hook_paths.AGENT_TOKEN_FILES``: agy's token, codex's ``auth.json``,
    gemini's ``.env``, ``oauth_creds.json`` and ``google_accounts.json``) it has must be a plain file of the owner's,
    with no other name (a hard link: a change to it, or install's chmod, would reach a file outside the template),
    that no one else can read (#911 review, N1 and round 2; #889 review, B1): a link would send the CLI's sign-in,
    and every clone's copy, somewhere else, and the doctor's sign-in check (``codex login status``) runs outside the
    sandbox. ``template`` may be a clone too (``run_home.prepare`` checks each one). Looked at through a descriptor
    opened without following a link, so what is checked is what is changed. ``tighten``: group and other bits are
    taken off (the owner's own bits are kept: 400 stays 400), and that is reported as changed; else they are a
    problem. Returns (changed, problems)."""
    from scout.kb import hook_paths

    changed: list[str] = []
    problems: list[str] = []
    again = f"remove it, then sign in again ({run_home.sign_in_how(runtime_id)})"
    for rel in hook_paths.AGENT_TOKEN_FILES.get(runtime_id, ()):
        try:
            fd = os.open(template / rel, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            continue  # not signed in yet
        except OSError as e:
            if e.errno == errno.ELOOP:
                problems.append(f"the template's sign-in {rel} is a link: {again}")
            else:
                problems.append(f"the template's sign-in {rel} can't be read ({e.strerror}): {again}")
            continue
        try:
            st = os.fstat(fd)
            mode = stat.S_IMODE(st.st_mode)
            if not stat.S_ISREG(st.st_mode):
                problems.append(f"the template's sign-in {rel} isn't a plain file: {again}")
            elif st.st_uid != _owner_uid():
                problems.append(f"the template's sign-in {rel} belongs to another user: {again}")
            elif st.st_nlink > 1:
                problems.append(f"the template's sign-in {rel} has another name (a hard link): {again}")
            elif mode & 0o077 and tighten:
                os.fchmod(fd, mode & 0o700)
                changed.append(f"made {rel} readable by you only (mode {mode & 0o700:o}, was {mode:o})")
            elif mode & 0o077:
                problems.append(
                    f"the template's sign-in {rel} is readable by others (mode {mode:o}): re-run scoutctl "
                    f"agent-runtime install {runtime_id}, which makes it readable by you only"
                )
        finally:
            os.close(fd)
    return changed, problems


# What the CLI leaves outside its own folder that a template shouldn't hold, by runtime: agy's Keychain fallback
# writes `credential-user-scope` here when the file store isn't forced (2C.4 v2 spike). With it forced (RUN_HOME_ENV)
# it shouldn't appear; if it does, `--check` reports it as drift, never keeps it quietly (plan 2C.5).
STRAY: Mapping[str, tuple[str, ...]] = {"antigravity": ("Library/Application Support/antigravity",)}


def _stray(runtime_id: str, template: Path) -> list[str]:
    return [
        f"the template holds {rel}, which a sign-in with the file token store doesn't leave: remove it, then sign in "
        f"again (scoutctl agent-runtime signin {runtime_id})"
        for rel in STRAY.get(runtime_id, ())
        if (template / rel).exists() or (template / rel).is_symlink()
    ]


def _asks_for_sign_in(runtime_id: str, text: str) -> bool:
    from scout.agent_runtimes import antigravity

    return runtime_id == "antigravity" and antigravity.asks_for_sign_in(text)


def _record_signed_out(runtime_id: str, base: Path | None) -> None:
    from scout.agent_runtimes import antigravity, auth_cache
    from scout.agent_runtimes.base import RuntimeAuth

    auth = RuntimeAuth(signed_in=False, mode=antigravity.RUN_HOME_AUTH_MODE, detail=antigravity.RUN_HOME_NOT_SIGNED_IN)
    auth_cache.record(runtime_id, auth, base=base)


__all__ = [
    "FIRST_START_ARGV",
    "FIRST_START_FILES",
    "INSTALLABLE",
    "UPDATER",
    "VAULT_HOOK_FILES",
    "InstallError",
    "InstallReport",
    "STRAY",
    "default_scoutctl",
    "gate_drift",
    "install",
    "sign_in_file_problems",
    "signin",
    "translator",
    "vault_hook_files",
]
