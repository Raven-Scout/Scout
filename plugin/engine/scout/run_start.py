"""The last step of a scheduled run's start: the sign-in check, then the pre-session hooks (#922).

Every runner (``run-scout.sh``, ``run-dreaming.sh``, ``run-research.sh``, ``run-respond.sh``) takes
the session lock, then runs its cheap gates (the budget check, the agent runtime, the gate probe, the
write sandbox, the model), and only then calls ``scoutctl run-start prepare`` through
``scout/scripts/scout-lock.sh``'s ``scout_prepare_session``. Before #922 the hooks came first, so a run the
budget gate was about to skip, or whose login was gone, still paid for them, and a hook that hung
held the lock for as long as it liked. Now:

1. **The sign-in check** is the pre-run login refresh ``claude-with-retry.sh`` already did
   (:mod:`scout.run_login_refresh`, #893/#952), made here instead, before the hooks. It runs only
   for a claude-code run on the interactive login: a token in the environment or in Scout's token
   store, another runtime, or ``SCOUT_PRERUN_REFRESH=0`` skip it, as the wrapper skips it. Its
   outcome goes back to the runner, which hands it to the wrapper (``SCOUT_LOGIN_REFRESH``) so the
   login isn't refreshed twice. When Claude rejects the login (``rejected``: signed out, expired),
   the hooks are not started, but for today's action-items file: the session that follows fails on
   the same login within seconds, and the wrapper's auth alert and the ledger's ``failure_class``
   say so as before.
2. **Each hook gets a time budget** (``run_start.hook_timeouts_s`` in scout-config.yaml, defaults in
   :data:`HOOKS`). A hook runs in a process group of its own; when its budget runs out that group,
   and only that group, gets SIGTERM and then SIGKILL, and the run goes on with whatever the hook
   left from earlier runs. The hook's ``run-events.jsonl`` end row says ``timed_out``, and the
   runner puts the names in the run's ledger row (``hook_timeouts``), which ``scoutctl health``
   reads (``run.hook_timeout``).
3. **Today's action-items file is made by every run that gets past the lock** (:data:`ALWAYS`), as
   it was before #922, when that hook ran before every gate: no session or app surface should ever
   see a missing list. A run that reaches the hooks makes it last among them, as before; a run a
   gate skips, or whose login Claude rejected, makes it on its own (``scoutctl run-start
   materialize``, from ``scout_record_skip``).

The hooks are the vault's own scripts (rendered from ``templates/``), run with the runner's
environment, their output going to the run log through this process's stderr. Which hooks a runner
has, and what it passes them, is :data:`RUNNER_HOOKS` and :func:`hook_argv`.

Last, once the hooks are done, it stamps **which brain the session is about to read**
(:func:`brain_stamp`, #930): the SHA-256 and size of the runner's brain file, and the plugin version.
The runner puts them in the ledger row (``brain_sha256``, ``brain_bytes``, ``plugin_version``), so a
run's cost or behaviour can be set against the instructions it was given. Taken here and not after
the run, because a dreaming run may edit its own brain file.

Its stdout is a few ``key=value`` lines for the runner (:meth:`Prepared.lines`). The runner falls
back to running the hooks itself, untimed, only on exit 2 with no ``hooks=`` line (an engine from
before #922: click's "no such command"); a run stopped by signal N exits 128 + N, and the runner
ends there (``scout_prepare_session`` in ``scout/scripts/scout-lock.sh``).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import posixpath
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout import __version__, claude_auth, layout, run_login_refresh, run_steps, safe_write
from scout.typed_config import int_default

CLAUDE_CODE = "claude-code"
CONFIG_SECTION = "run_start"
CONFIG_KEY = "hook_timeouts_s"
# A budget above this is a typo, not a plan: the lock reaper calls a holder wedged after two hours.
MAX_TIMEOUT_S = 3600
# After SIGTERM, how long a hook's group gets before SIGKILL.
KILL_GRACE_S = 5.0

# The sign-in check's outcomes that came from a real call: the runner hands these to the wrapper.
REFRESHED = ("ok", "rejected", "failed", "timed_out")


@dataclass(frozen=True)
class Hook:
    name: str
    """Its step name in run-events.jsonl, and its key under ``run_start.hook_timeouts_s``."""
    folder: str
    """The layout key of the folder it is in: ``hooks_dir`` or ``scripts_dir``."""
    file: str
    args: tuple[str, ...]
    """``{mode}`` is the hook mode (:func:`hook_mode`)."""
    timeout_s: int
    """The default budget. The 2026-12-08 audit (#922) saw the hooks take a median 64 s together under
    heavy load, against ~27 s from run start to session before #918; one stalled for 5-35 minutes. Each
    default is a few times its share of the loaded median, so a busy machine doesn't cut a working hook,
    and the four together cap the start at 9 minutes instead of none."""

    @property
    def path(self) -> str:
        """Relative to a layout v2 vault, as the run scripts spell it (``scout/scripts/…``)."""
        return posixpath.join(layout.V2[self.folder], self.file)

    def rel(self, vault: Path) -> str:
        """Relative to ``vault``, by the layout it has on disk (``scripts/…`` before the move)."""
        return posixpath.join(layout.for_vault(vault)[self.folder], self.file)


def _budget(name: str) -> int:
    """A hook's default budget: scout.typed_config.SCHEMA's ``run_start.hook_timeouts_s.<name>`` (#943)."""
    return int_default(f"run_start.hook_timeouts_s.{name}")


HOOKS: tuple[Hook, ...] = (
    Hook("kb_pre_filter", "hooks_dir", "kb-pre-filter.sh", ("{mode}",), _budget("kb_pre_filter")),
    Hook("pre_session_data", "scripts_dir", "pre-session-data.sh", ("{mode}",), _budget("pre_session_data")),
    Hook("cc_session_cache", "scripts_dir", "cc-session-cache.sh", ("24",), _budget("cc_session_cache")),
    # The daily-file invariant: today's action-items file, copied from the last one when it's missing.
    Hook("materialize_daily_file", "scripts_dir", "materialize-daily-file.sh", (), _budget("materialize_daily_file")),
)
HOOK_NAMES = tuple(h.name for h in HOOKS)
_ALL = HOOK_NAMES
RUNNER_HOOKS: dict[str, tuple[str, ...]] = {
    "scout": _ALL,
    "dreaming": _ALL,
    "respond": _ALL,
    # Research reads no session caches; it only needs today's action-items file.
    "research": ("materialize_daily_file",),
}
# The brain file each runner's prompt tells the session to read in full.
BRAIN_FILES: dict[str, str] = {
    "scout": "SKILL.md",
    "dreaming": "DREAMING.md",
    "research": "RESEARCH.md",
    "respond": "RESPOND.md",
}
# A brain file over this is not hashed: a run can write the name, and the largest real one is a few hundred KB.
BRAIN_MAX_BYTES = 4 * 1024 * 1024
# The hooks every run that holds the lock runs, even one that goes no further (the daily-file invariant).
ALWAYS: tuple[str, ...] = ("materialize_daily_file",)


def hook_mode(runner: str, mode: str) -> str:
    """What the mode-taking hooks are passed: the slot for a briefing or consolidation, else the runner's kind."""
    return mode if runner == "scout" else runner


def hook_argv(vault: Path, hook: Hook, *, runner: str, mode: str) -> list[str]:
    m = hook_mode(runner, mode)
    return [str(vault / hook.rel(vault)), *(m if a == "{mode}" else a for a in hook.args)]


def _warn(msg: str) -> None:
    print(f"scout: run-start: {msg}", file=sys.stderr)


def timeouts(vault: Path | None) -> dict[str, int]:
    """Each hook's budget in seconds: scout-config.yaml's ``run_start.hook_timeouts_s.<hook>``, else its default.

    Read through :mod:`scout.typed_config`, which uses the default for a value that isn't a whole number from 1 to
    :data:`MAX_TIMEOUT_S` and ignores a hook that doesn't exist: a typo never takes a budget away, and never makes one
    so long it stops meaning anything. Each one is named in the run log, as before #943; the rest of the file's
    problems are the doctor's to show (other setting names contain the words the rate-limit check looks for).
    """
    try:
        from scout import typed_config

        cfg = typed_config.load(vault)
        known = {f"{CONFIG_SECTION}.{CONFIG_KEY}", *(f"{CONFIG_SECTION}.{CONFIG_KEY}.{h.name}" for h in HOOKS)}
        for problem in cfg.problems:
            if problem.key in known:
                _warn(f"scout-config.yaml: {problem.key}: {problem.message}")
            elif problem.key.startswith(f"{CONFIG_SECTION}."):
                # Never the key's own name: the run log is searched for rate-limit words after a failure, and
                # `run_start.rate_limit: 5` would hold one.
                _warn(f"scout-config.yaml: an unknown key under {CONFIG_SECTION}; ignored")
        return {h.name: cfg.get_int(f"run_start.hook_timeouts_s.{h.name}") for h in HOOKS}
    except Exception as e:  # noqa: BLE001 - the defaults stand; a run never stops over its budgets
        _warn(f"couldn't read the hook budgets ({type(e).__name__}); using the defaults")
        return {h.name: h.timeout_s for h in HOOKS}


# ----- the sign-in check -------------------------------------------------------


def _stored_token(store: claude_auth.TokenStore | None) -> bool:
    """Whether the wrapper will find a token in Scout's store, without reading the token.

    A store that can't say (a locked Keychain) counts as none: the wrapper then runs on the login too.
    """
    try:
        store = store or claude_auth.default_store()
        if not store.exists():
            return False
    except OSError:
        return False
    if isinstance(store, claude_auth.FileTokenStore):
        # The wrapper reads the file and uses it only when it isn't empty.
        try:
            return store.path.stat().st_size > 0 and os.access(store.path, os.R_OK)
        except OSError:
            return False
    return True


def sign_in_check(
    *,
    runtime: str,
    claude_bin: str,
    environ: Mapping[str, str] | None = None,
    store: claude_auth.TokenStore | None = None,
    refresh: Callable[..., run_login_refresh.RefreshResult] = run_login_refresh.refresh_login,
) -> tuple[str, str]:
    """``(outcome, log line)``: off | other_runtime | token | ok | rejected | failed | timed_out.

    The same choice ``claude-with-retry.sh``'s ``prerun_refresh`` makes, in the same order, and the
    same call. A check that can't run says ``failed`` and the run goes ahead; only :class:`Stopped`
    (the runner was stopped) goes on up, after the call's process group has been stopped.
    """
    env = os.environ if environ is None else environ
    if env.get(run_login_refresh.DISABLE_VAR, "1") == "0":
        return "off", "no sign-in check (SCOUT_PRERUN_REFRESH=0)"
    if (runtime or CLAUDE_CODE) != CLAUDE_CODE:
        return "other_runtime", f"no sign-in check ({runtime} signs itself in)"
    if env.get(claude_auth.ENV_VAR) or _stored_token(store):
        return "token", "no sign-in check (the run uses a token, not your login)"
    timeout = _seconds(env.get("SCOUT_PRERUN_REFRESH_TIMEOUT_S", ""), run_login_refresh.DEFAULT_TIMEOUT_SECONDS)
    try:
        # handle_sigterm=False: a TERM is :class:`Stopped` here, not a refresh that "timed out".
        result = refresh(claude_bin=claude_bin, timeout=timeout, environ=dict(env), handle_sigterm=False)
    except Exception as e:  # noqa: BLE001 - the check never stops a run (Stopped isn't an Exception)
        return "failed", f"sign-in check couldn't run ({type(e).__name__}); the run goes ahead"
    # The engine skips the refresh on a token, as the wrapper reads exit 4.
    outcome = "token" if result.outcome == "skipped" else result.outcome
    return outcome, run_login_refresh.describe(result)


def _seconds(raw: str, default: float) -> float:
    # As the wrapper's seconds_or: digits only, at most 5, and 0 means the default.
    if raw.isascii() and raw.isdigit() and len(raw) <= 5 and int(raw) > 0:
        return float(int(raw))
    return default


# ----- the hooks -----------------------------------------------------------------


# What stops a run: the lock reaper and launchd send TERM, a closed terminal HUP, Ctrl-C INT.
_STOP_SIGNALS = run_login_refresh.STOP_SIGNALS


class Stopped(BaseException):
    """The runner was stopped (SIGTERM/SIGHUP/SIGINT): stop what is running, then exit 128 + the signal.

    A BaseException, so no ``except Exception`` on the way (the sign-in check's) turns it into a
    failure the run carries on past: a stopped run must not go on to the hooks.
    """

    def __init__(self, signum: int = signal.SIGTERM) -> None:
        super().__init__(signum)
        self.signum = int(signum)


class _Signals:
    """What :func:`_stop_on_signals`'s handler does with a stop signal.

    The first one raises :class:`Stopped`, and every one after it is ignored, so nothing cuts short the
    stopping of a process group it starts (the reaper sends TERM to the group and then to each pid, so two
    TERMs a few milliseconds apart are usual). While a group is being stopped for its time budget
    (:func:`_signals_held`), a stop is held instead, and raised once the group is gone.
    """

    stopping = False
    held: list[int] | None = None


def _on_stop_signal(sig: int, _frame: object) -> None:
    if _Signals.stopping:
        return
    if _Signals.held is not None:
        _Signals.held.append(sig)
        return
    _Signals.stopping = True
    raise Stopped(sig)


@contextlib.contextmanager
def _stop_on_signals() -> Iterator[None]:
    """Turn the stop signals into :class:`Stopped` while the block runs (see :class:`_Signals`).

    A signal ignored when the block starts (nohup's HUP, a background job's INT) stays ignored.
    """
    previous: list[tuple[signal.Signals, Any]] = []
    try:
        for sig in _STOP_SIGNALS:
            if signal.getsignal(sig) is not signal.SIG_IGN:
                previous.append((sig, signal.signal(sig, _on_stop_signal)))
    except ValueError:  # not the main thread: the budgets still hold
        pass
    _Signals.stopping, _Signals.held = False, None
    try:
        yield
    finally:
        for old_sig, handler in previous:
            signal.signal(old_sig, handler)
        _Signals.stopping, _Signals.held = False, None


def _stop_group(proc: subprocess.Popen[bytes], grace: float) -> None:
    """SIGTERM, then SIGKILL, to the hook's own process group, and nothing else.

    The KILL goes to the group even when its leader left after the TERM: a member that ignored it
    would otherwise go on writing the caches the session is about to read.
    """
    pgid = proc.pid
    if pgid <= 1 or pgid == os.getpgrp():  # never this process's own group (or init's)
        return
    # A stop signal during the grace would raise in the wait and skip the KILL: hold it until the group is
    # gone, then stop the run. (When the run is already stopping, later ones are ignored: _Signals.)
    # The KILL in a finally too: whatever ends the grace wait (a KeyboardInterrupt where no handler is set),
    # the group still gets it before that goes on up.
    with _signals_held():
        try:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pgid, signal.SIGTERM)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=grace)
        finally:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pgid, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=grace)


@contextlib.contextmanager
def _signals_held() -> Iterator[None]:
    """:func:`_on_stop_signal` holds a stop while the block runs; the first that came is raised after it.

    A flag the handler reads, not a signal mask: the handler always runs on the main thread, and a mask is
    per-thread, so another thread could take the signal anyway. Never nested (only _stop_group uses it).
    """
    _Signals.held = []
    try:
        yield
    finally:
        got, _Signals.held = _Signals.held, None
    if got and not _Signals.stopping:
        _Signals.stopping = True
        raise Stopped(got[0])


@dataclass(frozen=True)
class HookResult:
    name: str
    status: str
    """ok | failed | timed_out | missing (not in the vault, or not executable) | not_started"""
    exit_code: int | None = None
    seconds: float | None = None


def run_hook(
    argv: list[str],
    *,
    timeout: float,
    out_fd: int = 2,
    grace: float = KILL_GRACE_S,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[str, int | None, float]:
    """Run one hook in a process group of its own, for at most ``timeout`` seconds.

    ``(status, exit code, seconds)``. Its stdout and stderr go to ``out_fd`` (the run log). On timeout its
    group is stopped and the status is ``timed_out``.
    """
    started = clock()
    proc: subprocess.Popen[bytes] | None = None
    try:
        with run_login_refresh.stop_signals_deferred():  # a stop now is raised once `proc` is set, not before
            try:
                proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out_fd, stderr=out_fd, process_group=0)
            except OSError as e:
                print(f"scout: run-start: couldn't start {argv[0]}: {e.strerror or e}", file=sys.stderr)
                return "failed", None, clock() - started
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        assert proc is not None  # only its wait times out
        _stop_group(proc, grace)
        return "timed_out", None, clock() - started
    except BaseException:
        if proc is not None:
            _stop_group(proc, grace)
        raise
    return ("ok" if rc == 0 else "failed"), rc, clock() - started


@dataclass(frozen=True)
class BrainStamp:
    sha256: str
    size: int
    """In bytes."""


def brain_stamp(vault: Path, runner: str) -> BrainStamp | None:
    """The runner's brain file as it is on disk now, or None (said in the run log) when it can't be read.

    A link or anything else that isn't a plain file is not read, and never more than :data:`BRAIN_MAX_BYTES`
    (and a byte, to tell): this runs outside the write sandbox, on a name a run can write. The session starts
    either way.
    """
    name = BRAIN_FILES[runner]
    unsaid = "so this run's ledger row won't say which brain it read"
    try:
        with safe_write.open_read(vault / layout.for_vault(vault).brain(name.removesuffix(".md"))) as fh:
            data: bytes = fh.read(BRAIN_MAX_BYTES + 1)
    except OSError as e:
        _warn(f"couldn't read {name} ({e.strerror or e}), {unsaid}")
        return None
    if len(data) > BRAIN_MAX_BYTES:
        _warn(f"{name} is over {BRAIN_MAX_BYTES} bytes, {unsaid}")
        return None
    return BrainStamp(hashlib.sha256(data).hexdigest(), len(data))


@dataclass
class Prepared:
    login: str
    hooks: str
    """ran | skipped_sign_in"""
    results: list[HookResult] = field(default_factory=list)
    brain: BrainStamp | None = None
    """None for ``materialize``, whose run starts no session, and when the brain file couldn't be read."""

    @property
    def timed_out(self) -> list[str]:
        return [r.name for r in self.results if r.status == "timed_out"]

    def lines(self) -> list[str]:
        out = [f"login={self.login}", f"hooks={self.hooks}", f"hook_timeouts={','.join(self.timed_out)}"]
        if self.brain is not None:
            out += [
                f"brain_sha256={self.brain.sha256}",
                f"brain_bytes={self.brain.size}",
                f"plugin_version={__version__}",
            ]
        return out


def _event(vault: Path, event: str, name: str, at_ms: int, **extra: object) -> None:
    run_steps.emit(vault, event, name, at_ms, **extra)


def run_hooks(
    vault: Path,
    *,
    runner: str,
    mode: str,
    budgets: Mapping[str, int] | None = None,
    out_fd: int = 2,
    grace: float = KILL_GRACE_S,
    only: tuple[str, ...] | None = None,
) -> list[HookResult]:
    """Run ``runner``'s hooks (those of them in ``only``, when given) in order, each within its budget.

    A hook that fails or times out never stops the rest.
    """
    budgets = dict(budgets) if budgets is not None else timeouts(vault)
    by_name = {h.name: h for h in HOOKS}
    results: list[HookResult] = []
    for name in RUNNER_HOOKS.get(runner, ()):
        if only is not None and name not in only:
            continue
        hook = by_name[name]
        argv = hook_argv(vault, hook, runner=runner, mode=mode)
        if not os.access(argv[0], os.X_OK) or not os.path.isfile(argv[0]):
            results.append(HookResult(name, "missing"))
            continue
        budget = budgets.get(name, hook.timeout_s)
        tags = {"runner": runner or None, "mode": mode or None}
        t0 = run_steps.now_ms()
        _event(vault, run_steps.EVENT_START, name, t0, **tags)
        status, rc, secs = "error", None, 0.0
        try:
            status, rc, secs = run_hook(argv, timeout=budget, out_fd=out_fd, grace=grace)
        finally:
            t1 = run_steps.now_ms()
            _event(
                vault,
                run_steps.EVENT_END,
                name,
                t1,
                **tags,
                status=status,
                exit_code=rc,
                duration_ms=max(0, t1 - t0),
                timeout_s=budget if status == "timed_out" else None,
            )
        if status == "timed_out":
            print(
                f"=== Pre-session hook {name} ran past its {budget} s budget: stopped it; "
                "the run goes ahead with what it left from earlier runs ===",
                file=sys.stderr,
            )
        results.append(HookResult(name, status, rc, secs))
    return results


def prepare(
    vault: Path,
    *,
    runner: str,
    mode: str,
    runtime: str,
    claude_bin: str,
    environ: Mapping[str, str] | None = None,
    sign_in: Callable[..., tuple[str, str]] = sign_in_check,
    hooks: Callable[..., list[HookResult]] = run_hooks,
) -> Prepared:
    """The sign-in check, then the hooks (after a rejected login, only :data:`ALWAYS`), then the brain's stamp."""
    with _stop_on_signals():
        t0 = run_steps.now_ms()
        _event(vault, run_steps.EVENT_START, "sign_in_check", t0, runner=runner or None, mode=mode or None)
        login, line = sign_in(runtime=runtime, claude_bin=claude_bin, environ=environ)
        t1 = run_steps.now_ms()
        _event(
            vault,
            run_steps.EVENT_END,
            "sign_in_check",
            t1,
            runner=runner or None,
            mode=mode or None,
            status=login,
            duration_ms=max(0, t1 - t0),
        )
        print(f"=== Claude sign-in: {line} ===", file=sys.stderr)
        if login == "rejected":
            print(
                "=== Claude rejected the login, so the pre-session hooks were not started, but for today's "
                "action-items file: the session below will fail on it too and say how to sign in again ===",
                file=sys.stderr,
            )
            ran, results = "skipped_sign_in", hooks(vault, runner=runner, mode=mode, only=ALWAYS)
        else:
            ran, results = "ran", hooks(vault, runner=runner, mode=mode)
        return Prepared(login, ran, results, brain_stamp(vault, runner))


def materialize_today(
    vault: Path,
    *,
    runner: str,
    mode: str,
    hooks: Callable[..., list[HookResult]] = run_hooks,
) -> Prepared:
    """Only :data:`ALWAYS`, within its budget: for a run a gate skips (``scout_record_skip``)."""
    with _stop_on_signals():
        return Prepared("", "ran", hooks(vault, runner=runner, mode=mode, only=ALWAYS))


__all__ = [
    "ALWAYS",
    "BRAIN_FILES",
    "BRAIN_MAX_BYTES",
    "CONFIG_KEY",
    "CONFIG_SECTION",
    "HOOKS",
    "HOOK_NAMES",
    "MAX_TIMEOUT_S",
    "REFRESHED",
    "RUNNER_HOOKS",
    "BrainStamp",
    "Stopped",
    "Hook",
    "HookResult",
    "Prepared",
    "brain_stamp",
    "hook_argv",
    "hook_mode",
    "materialize_today",
    "prepare",
    "run_hook",
    "run_hooks",
    "sign_in_check",
    "timeouts",
]
