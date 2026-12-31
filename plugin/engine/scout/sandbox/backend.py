"""The OS sandbox a command runs in, chosen by platform (#946 part 1).

Every place that runs a command inside the kernel sandbox gets its argv from :func:`current`: the scheduled
run's self-test (:func:`scout.sandbox.profile.self_test`), the broker's engine check
(:func:`scout.sandbox.broker.python_starts`), the lab's experiments (:mod:`scout.lab.runner`) and the gate
probe's network limit (:func:`scout.agent_runtimes.gate_probe.sandbox_prefix`). The one backend today is macOS
``sandbox-exec`` (:class:`SandboxExec`); every other platform gets :class:`NoSandbox`, which is never available
and refuses to wrap anything, so a caller that needs the sandbox fails closed rather than running the command
unsandboxed. Where a caller has a documented no-sandbox mode (a scheduled run's ``unavailable`` status, the gate
probe's env-only limits) it asks :meth:`SandboxBackend.available` first and keeps that mode.

The profile text is the backend's own language: ``sandbox-exec`` takes SBPL, which
:func:`scout.sandbox.profile.render` writes from the platform-neutral :class:`scout.sandbox.profile.Rule` list.
A second backend (bubblewrap, Landlock) renders the same rules its own way and registers in :data:`BACKENDS`.

One more place names ``sandbox-exec``: the run wrapper ``templates/scripts/claude-with-retry.sh.tmpl``, a shell
script that can't call this module. It runs it only when the runner hands it a profile, which only an available
:class:`SandboxExec` makes, and a test holds its literal to :meth:`SandboxExec.wrap`.

On Linux a scheduled run can have :class:`Bubblewrap`, when the owner turned it on. It isn't in :data:`BACKENDS`: the
callers above assume SBPL or macOS features, so they keep :class:`NoSandbox` there and their no-sandbox behaviour.
:func:`for_run` answers for a run, and :func:`for_profile` for a profile a run was given.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

# The only place the engine names the macOS sandbox's path. Tests point it at a stand-in.
SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
# A run's marker inside the Linux view (scout.sandbox.linux_view). Here so that asking costs a kb read no extra import.
VIEW_MARKER = "/run/scout-run-view"


class SandboxUnavailable(RuntimeError):
    """Asked to wrap a command on a platform with no OS sandbox: the caller must not run it unsandboxed."""


class SandboxBackend(Protocol):
    @property
    def name(self) -> str:
        """What doctor and health call it ("sandbox-exec"), as in ``enforced (sandbox-exec, self-test ok)``."""

    def available(self) -> bool:
        """Whether a command can be run inside it on this machine now."""

    def unavailable_reason(self) -> str:
        """Why not, for doctor and health, when :meth:`available` is False."""

    def describe(self) -> str:
        """One line for doctor and health: its name when available, else why it isn't."""

    def wrap(self, profile: str, argv: Sequence[str]) -> list[str]:
        """``argv`` run inside the sandbox with the ``profile`` text; an empty ``argv`` gives the prefix alone."""

    def wrap_file(self, profile_path: str, argv: Sequence[str]) -> list[str]:
        """As :meth:`wrap`, with the profile in a file the sandbox reads (for a profile too big for an argument)."""

    @property
    def launcher_names(self) -> tuple[str, ...]:
        """The names its launcher shows in a process list, to tell a sandboxed run's descendants."""

    def inside(self) -> bool:
        """Whether this process already runs inside such a sandbox (where it can't be asked: yes, fail closed)."""


@dataclass(frozen=True)
class SandboxExec:
    """macOS ``sandbox-exec``, given an SBPL profile with ``-p`` (text) or ``-f`` (a file)."""

    executable: Path | None = None  # None: :data:`SANDBOX_EXEC`, read at each call

    @property
    def name(self) -> str:
        return "sandbox-exec"

    @property
    def launcher_names(self) -> tuple[str, ...]:
        return ("sandbox-exec",)

    @property
    def path(self) -> Path:
        return SANDBOX_EXEC if self.executable is None else self.executable

    def available(self) -> bool:
        return os.access(self.path, os.X_OK)

    def unavailable_reason(self) -> str:
        return "no sandbox-exec"

    def describe(self) -> str:
        return self.name if self.available() else self.unavailable_reason()

    def wrap(self, profile: str, argv: Sequence[str]) -> list[str]:
        return [str(self.path), "-p", profile, *argv]

    def wrap_file(self, profile_path: str, argv: Sequence[str]) -> list[str]:
        return [str(self.path), "-f", profile_path, *argv]

    def inside(self) -> bool:
        try:
            import ctypes

            check = ctypes.CDLL("/usr/lib/libSystem.dylib").sandbox_check
            check.restype = ctypes.c_int
            check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
            return bool(check(os.getpid(), None, 0))
        except (OSError, AttributeError):  # pragma: no cover - libSystem without sandbox_check: fail closed
            return True


def in_linux_view() -> bool:
    """Whether this process runs in a Linux view. The run can't remove the marker: it is a read-only mount.

    A view has its own process list, so the PID of anything outside it (the runner that holds the session lock, the
    owner's sessions) names no process in here, or another one. In here a missing PID never means a dead holder."""
    return sys.platform == "linux" and os.path.lexists(VIEW_MARKER)


@dataclass(frozen=True)
class NoSandbox:
    """A platform Scout has no OS sandbox for yet: never available, and wrapping a command raises."""

    platform: str

    @property
    def name(self) -> str:
        return "none"

    @property
    def launcher_names(self) -> tuple[str, ...]:
        return ()

    def available(self) -> bool:
        return False

    def unavailable_reason(self) -> str:
        return f"no OS write sandbox for {self.platform} yet"

    def describe(self) -> str:
        return self.unavailable_reason()

    def wrap(self, profile: str, argv: Sequence[str]) -> list[str]:
        raise SandboxUnavailable(self.unavailable_reason())

    def wrap_file(self, profile_path: str, argv: Sequence[str]) -> list[str]:
        raise SandboxUnavailable(self.unavailable_reason())

    def inside(self) -> bool:
        return in_linux_view()  # a scheduled run may be in one even though other callers have none


@dataclass(frozen=True)
class Bubblewrap:
    """Linux ``bwrap``, given a view plan (:mod:`scout.sandbox.linux_view`). Scheduled runs only."""

    @property
    def name(self) -> str:
        return "bubblewrap"

    @property
    def launcher_names(self) -> tuple[str, ...]:
        return ("bwrap",)

    def available(self) -> bool:
        from scout.sandbox import linux_view

        return linux_view.bwrap_path() is not None

    def unavailable_reason(self) -> str:
        return "bubblewrap (bwrap) isn't installed"

    def describe(self) -> str:
        return self.name if self.available() else self.unavailable_reason()

    def wrap(self, profile: str, argv: Sequence[str]) -> list[str]:
        from scout.sandbox import linux_view

        return linux_view.wrap(profile, argv)

    def wrap_file(self, profile_path: str, argv: Sequence[str]) -> list[str]:
        from scout.sandbox import linux_view

        return linux_view.wrap(profile_path, argv, option="-f")

    def inside(self) -> bool:
        return in_linux_view()


# sys.platform -> its backend. A platform not listed gets NoSandbox.
BACKENDS: dict[str, Callable[[], SandboxBackend]] = {"darwin": SandboxExec}


def for_platform(platform: str) -> SandboxBackend:
    factory = BACKENDS.get(platform)
    return factory() if factory is not None else NoSandbox(platform)


def current() -> SandboxBackend:
    """The backend for the platform this process runs on (read at each call, so tests can change it)."""
    return for_platform(sys.platform)


def for_run(platform: str, *, linux_view_on: bool) -> SandboxBackend:
    """The backend for a scheduled run: bubblewrap on Linux when the owner turned it on, else the platform's."""
    return Bubblewrap() if platform == "linux" and linux_view_on else for_platform(platform)


def for_profile(text: str) -> SandboxBackend:
    """The backend that takes the profile ``text`` of a run: a view plan goes to bubblewrap."""
    from scout.sandbox import linux_view

    return Bubblewrap() if linux_view.is_plan(text) else current()


def launcher_names() -> tuple[str, ...]:
    """Every registered backend's launcher names, whatever this platform is (a process list can come from anywhere)."""
    names: list[str] = []
    for factory in BACKENDS.values():
        for name in factory().launcher_names:
            if name not in names:
                names.append(name)
    return tuple(names)
