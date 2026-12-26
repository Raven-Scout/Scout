"""Whether and how a scheduled run is sandboxed: the switch, the status, the profile the runner hands claude-with-retry.

``scoutctl sandbox profile`` prints the profile and exits with the status (:data:`STATUS_EXIT`); the runners
act on that exit code (spec 2026-11-15 §8, Jordan's answers to Q1/Q2):

- ``enforced`` (0): run sandboxed;
- ``failed`` (3): a sandbox is expected here but the profile couldn't be built or failed its self-test, so the
  run is skipped (``skipped_sandbox``), never run with a profile that may be wrong;
- ``unavailable`` (6): no OS sandbox on this platform, so the run goes ahead as today and health says so;
- ``off`` (7): the owner turned it off (``scoutctl sandbox off``);
- ``conflict`` (8): Claude Code's own Bash sandbox is on and can't run inside this one, so the run goes ahead
  under Claude's sandbox only.

The switch is NOT in scout-config.yaml, which a run can write: it's ``~/.local/state/scout/run-sandbox.json``,
protected by both layers (hook_paths' engine roots), or ``SCOUT_RUN_SANDBOX`` in the environment (tests and the
eval harness), which a run can't set for a later run.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.agent_runtimes.base import SandboxPaths
from scout.kb.hook_paths import SANDBOX_SWITCH_NAME
from scout.sandbox import backend
from scout.sandbox import profile as sbx

STATUS_EXIT = {"enforced": 0, "failed": 3, "unavailable": 6, "off": 7, "conflict": 8}
ENV_SWITCH = "SCOUT_RUN_SANDBOX"
_OFF = ("0", "off", "false", "no")
OFF_VALUES = _OFF  # what turns it off, for callers that read the variable themselves
_ON = ("1", "on", "true", "yes")


def switch_path(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("HOME") or Path.home()) / ".local" / "state" / "scout" / SANDBOX_SWITCH_NAME


def switch(env: Mapping[str, str] | None = None) -> tuple[bool, str]:
    """(on, where that came from): the environment, then the owner's file, then the default (on).

    An unreadable or malformed file counts as on: the safe side.
    """
    env = os.environ if env is None else env
    raw = env.get(ENV_SWITCH, "").strip().lower()
    if raw in _OFF:
        return False, f"{ENV_SWITCH}={raw}"
    if raw in _ON:
        return True, f"{ENV_SWITCH}={raw}"
    try:
        data = json.loads(switch_path(env).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return True, "default"
    if isinstance(data, dict) and data.get("scheduled_runs") is False:
        return False, str(switch_path(env))
    return True, "default"


def _switch_file(env: Mapping[str, str] | None) -> dict[str, Any]:
    try:
        data = json.loads(switch_path(env).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


# Whether a scheduled run's reads of the vault's notes outside `scoutctl kb` are counted (scout.sandbox.note_reads).
# No environment variable sets it, and only the brokers' owner side reads it, outside the run's sandbox.
NOTE_READS_KEY = "note_reads"
NOTE_READS = ("off", "shadow")


def note_reads(env: Mapping[str, str] | None = None) -> str:
    """The owner's setting. Missing, malformed or unknown is off, which leaves a run's profile as it was."""
    value = _switch_file(env).get(NOTE_READS_KEY)
    return value if isinstance(value, str) and value in NOTE_READS else "off"


def set_note_reads(value: str, env: Mapping[str, str] | None = None) -> Path:
    if value not in NOTE_READS:
        raise ValueError(f"not one of {', '.join(NOTE_READS)}: {value!r}")
    return _write_switch({NOTE_READS_KEY: value}, env)


# Whether scheduled runs on Linux get the bubblewrap view (scout.sandbox.linux_view). Off until it has run real sessions
# for a while (spec 2026-12-22 §11); no environment variable sets it. Other platforms ignore it.
LINUX_VIEW_KEY = "linux_view"
# Why a Linux run has no sandbox while the owner hasn't turned the view on.
LINUX_VIEW_OFF = "the Linux run sandbox is a trial and off; `scoutctl sandbox linux-view on` turns it on"


def linux_view_on(env: Mapping[str, str] | None = None) -> bool:
    return _switch_file(env).get(LINUX_VIEW_KEY) is True


def runs_get_linux_view(env: Mapping[str, str] | None = None, *, platform: str | None = None) -> bool:
    """Whether the owner's settings give a scheduled run here the Linux view (it may still not start)."""
    return (platform or sys.platform) == "linux" and switch(env)[0] and linux_view_on(env)


def settle_names(vault: Path | None, env: Mapping[str, str]) -> list[str]:
    """Before a run's view is built: :func:`scout.sandbox.linux_names.before_run`, as log lines. No view, no lines."""
    if vault is None or not runs_get_linux_view(env):
        return []
    from scout.sandbox import linux_names

    return [moved.line() for moved in linux_names.before_run(vault, env)]


def set_linux_view(on: bool, env: Mapping[str, str] | None = None) -> Path:
    return _write_switch({LINUX_VIEW_KEY: on}, env)


def set_switch(on: bool, env: Mapping[str, str] | None = None) -> Path:
    return _write_switch({"scheduled_runs": on}, env)


SWITCH_LOCK_S = 5.0


@contextlib.contextmanager
def _switch_lock(folder: Path) -> Iterator[None]:
    """One change to the owner's file at a time, by a lock on its folder, which leaves no lock file behind. After
    :data:`SWITCH_LOCK_S` the change goes ahead without it: whatever holds the lock, the owner can use the switch."""
    fd = os.open(folder, os.O_RDONLY | os.O_CLOEXEC)
    try:
        deadline = time.monotonic() + SWITCH_LOCK_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    break
                time.sleep(0.02)
            except OSError:
                break  # a disk with no locks
        yield
    finally:
        os.close(fd)


def _write_switch(change: Mapping[str, Any], env: Mapping[str, str] | None) -> Path:
    """The owner's file with ``change`` made and its other keys kept."""
    path = switch_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _switch_lock(path.parent):
        return _replace_switch(path, {**_switch_file(env), **change})


def _replace_switch(path: Path, data: Mapping[str, Any]) -> Path:
    # A fresh temp file of our own (mkstemp opens it O_CREAT|O_EXCL, mode 0600), never a fixed name that could
    # already exist as a link to somewhere else; then an atomic rename over the switch.
    fd, tmp = tempfile.mkstemp(prefix=f".{SANDBOX_SWITCH_NAME}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data) + "\n")
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return path


@dataclass(frozen=True)
class Prepared:
    status: str  # a STATUS_EXIT key
    reason: str
    profile: str = ""

    @property
    def exit_code(self) -> int:
        return STATUS_EXIT[self.status]


def precheck(
    vault: Path | None,
    env: Mapping[str, str] | None = None,
    *,
    available: Callable[[], bool] = sbx.available,
    platform: str | None = None,
) -> Prepared | None:
    """The status when it's decided without building anything (``off``, ``unavailable``, ``conflict``), else None.

    Reads the switch and the Claude settings files only: no subprocess, no temp files. None means the profile has to
    be built and self-tested to tell ``enforced`` from ``failed`` (:func:`prepare`).
    """
    env = os.environ if env is None else env
    on, source = switch(env)
    if not on:
        return Prepared("off", f"turned off ({source})")
    box = backend.for_run(platform or sys.platform, linux_view_on=linux_view_on(env))
    if not (box.available() if isinstance(box, backend.Bubblewrap) else available()):
        # No backend for this platform, or its tool is missing: the documented no-sandbox mode, never a refusal.
        reason = box.unavailable_reason()
        if isinstance(box, backend.NoSandbox) and box.platform == "linux":
            reason = LINUX_VIEW_OFF
        return Prepared("unavailable", reason)
    if sbx.claude_sandbox_enabled(vault, env):
        return Prepared("conflict", "Claude Code's own Bash sandbox is on (sandbox.enabled), and the two can't nest")
    return None


def remember_plugin_folders(vault: Path | None, env: Mapping[str, str]) -> None:
    """Keep the plugin folders this run protects in the owner's state, for its hooks and for a later run that can't
    read Claude Code's own list (:mod:`scout.kb.plugin_folders`). Never stops a run: a failure is said on stderr, which
    the runners log."""
    try:
        from scout.kb import hook_paths, plugin_folders

        store = hook_paths.plugin_folders_store_path(env)
        scan = hook_paths.plugin_scan(vault, env)
        scan.places()  # past the profile's limit, it keeps only what fits
        now = scan.known
        if now != plugin_folders.load(store, vault):
            plugin_folders.save(store, vault, now, home=hook_paths.account_home())
    except Exception as e:  # noqa: BLE001 - the profile reads the folders again, and that failing does stop the run
        if env.get("SCOUT_SANDBOX_STATUS") != "enforced":  # inside a run the sandbox refuses the write, as it should
            print(f"[scout:plugin-folders] couldn't keep the list: {e!r}", file=sys.stderr)


def prepare(
    vault: Path | None,
    env: Mapping[str, str] | None = None,
    *,
    available: Callable[[], bool] = sbx.available,
    self_test: Callable[[str], str | None] = sbx.self_test,
    platform: str | None = None,
    runtime_paths: SandboxPaths | None = None,
    runtime_id: str | None = None,
    run_home: Path | None = None,
) -> Prepared:
    """Decide the run's sandbox status and, when it's ``enforced``, build and self-test the profile.

    ``runtime_paths`` is what the run's agent runtime adds to the profile (its adapter's ``sandbox_paths``), and
    ``runtime_id`` the registered id it was asked for by (:func:`scout.sandbox.profile.build_rules`). ``run_home``
    is the run's own ``HOME`` (:mod:`scout.agent_runtimes.run_home`): the switch and Claude's settings are still read
    from ``env``, and the profile is built for ``env`` with ``HOME`` set to it, as the run will see it."""
    env = os.environ if env is None else env
    remember_plugin_folders(vault, env)
    decided = precheck(vault, env, available=available, platform=platform)
    if decided is not None:
        return decided
    build_env = env if run_home is None else {**env, "HOME": str(run_home)}
    if (platform or sys.platform) == "linux" and linux_view_on(env):
        return _prepare_view(vault, build_env, runtime_paths, runtime_id)
    try:
        text = sbx.build_profile(vault, build_env, runtime_paths=runtime_paths, runtime_id=runtime_id)
    except sbx.ProfileError as e:
        return Prepared("failed", str(e))
    box = backend.current()  # the backend the self-test runs the profile in (sbx.self_test asks the same)
    problem = self_test(text)
    if problem is not None:
        return Prepared("failed", f"self-test: {problem}")
    return Prepared("enforced", f"{box.name}, self-test ok", text)


def _prepare_view(
    vault: Path | None, env: Mapping[str, str], runtime_paths: SandboxPaths | None, runtime_id: str | None
) -> Prepared:
    """:func:`prepare` for the Linux view: the plan is the profile."""
    from scout.sandbox import linux_view

    if vault is None:
        return Prepared("failed", "no vault to build the view for")
    blocked = linux_view.user_namespaces_blocked()
    if blocked is not None:
        return Prepared("unavailable", blocked)
    try:
        linux_view.prepare_vault(vault)
        plan = linux_view.build_plan(vault, env, runtime_paths=runtime_paths, runtime_id=runtime_id)
    except sbx.ProfileError as e:
        return Prepared("failed", str(e))
    problem = linux_view.self_test(plan)
    if problem is not None:
        return Prepared("failed", f"self-test: {problem}")
    return Prepared("enforced", "bubblewrap, self-test ok", plan.dumps())
