"""The runner's checks that the kernel tests reach only on a Mac, run off the kernel so every leg covers them.

The stand-in ``sandbox-exec``, probe and libproc are :mod:`tests.unit.test_lab_runner_offkernel`'s (the ``fake``
fixture): only processes this test starts are ever counted or signalled. Here: the free-disk floor, the memory
limit and a supervisor's two hooks at a poll; an ML run's log; the weights-cache refusals; the owner's
``lab.python`` refusals; the run lock a supervisor holds for life; and the libproc and statvfs readings.
"""

from __future__ import annotations

import ctypes
import os
import threading
from pathlib import Path
from typing import Any

import pytest

from scout.errors import LabError
from scout.lab import runner
from scout.lab.weights import Fetched
from tests.unit import lab_runner_helpers as h
from tests.unit.test_lab_runner_offkernel import _Kernel, _log
from tests.unit.test_lab_runner_offkernel import fake as fake  # noqa: F401 - the stand-in kernel fixture

BUDGET = 1 << 20
FLOOR = 10_000
HUGE = 10**13
REV = "c" * 40
# The real reading: the suite stubs runner.free_bytes for every lab test (tests/conftest.py), after collection.
_REAL_FREE_BYTES = runner.free_bytes


# --- the free-disk floor and memory, at launch and at a poll --------------------------------------------------------


def test_a_launch_below_the_floor_runs_nothing(tmp_path: Path, fake: _Kernel, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = h.make_vault(tmp_path)
    monkeypatch.setattr(runner, "free_bytes", lambda _vault: FLOOR + BUDGET - 1)
    with pytest.raises(runner.DiskFloorError, match="free disk would fall below the floor") as err:
        h.run(vault, tmp_path, "touch ran.marker", max_total_bytes=BUDGET, disk_free_floor_bytes=FLOOR)
    assert err.value.exit_code == 4 and not fake.pids()
    assert not (h.exp_dir(vault) / "ran.marker").exists()


def test_a_volume_that_cant_be_read_counts_as_below_the_floor(
    tmp_path: Path, fake: _Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = h.make_vault(tmp_path)
    monkeypatch.setattr(runner, "free_bytes", lambda _vault: None)
    with pytest.raises(runner.DiskFloorError):
        h.run(vault, tmp_path, "true", max_total_bytes=BUDGET, disk_free_floor_bytes=FLOOR)
    assert not fake.pids()


def test_free_space_falling_below_the_floor_at_a_poll_stops_the_run(
    tmp_path: Path, fake: _Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = h.make_vault(tmp_path)
    calls = {"n": 0}

    def free(_vault: Path) -> int:
        calls["n"] += 1
        return HUGE if calls["n"] == 1 else FLOOR - 1  # the launch check sees room; the first poll doesn't

    monkeypatch.setattr(runner, "free_bytes", free)
    out = h.run(vault, tmp_path, "sleep 60", timeout_s=50, max_total_bytes=BUDGET, disk_free_floor_bytes=FLOOR)
    assert out.over_disk_floor and not out.timed_out and not out.over_bytes and out.exit != 0
    assert "over_disk_floor: true" in _log(vault)


def test_holders_over_the_memory_limit_at_a_poll_stop_the_run(
    tmp_path: Path, fake: _Kernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = h.make_vault(tmp_path)
    monkeypatch.setattr(runner, "footprint_bytes", lambda _pid: 600)  # two holders or more pass 1000 together
    out = h.run(vault, tmp_path, "sleep 60 & sleep 60 & wait", timeout_s=50, max_memory_bytes=1000)
    assert out.over_memory and not out.timed_out and not out.over_disk_floor and out.exit != 0
    assert "over_memory: true (limit 1000 bytes)" in _log(vault)


def test_the_supervisors_hooks_see_the_sweep_paths_and_stop_the_run(tmp_path: Path, fake: _Kernel) -> None:
    vault = h.make_vault(tmp_path)
    started: list[tuple[str, str]] = []
    asked = {"n": 0}

    def should_stop() -> str | None:
        asked["n"] += 1
        return "vetoed by the owner" if asked["n"] >= 2 else None

    out = runner.run_experiment(
        vault, h.SLUG, h.EID, ["/bin/sh", "-c", "sleep 60"], cap_usd=1, timeout_s=50, env=h.make_env(tmp_path),
        claude_argv=(str(h.FAKE), str(tmp_path / "calls.log")),
        on_started=lambda marker, outside: started.append((marker, outside)), should_stop=should_stop,
    )  # fmt: skip
    assert out.stopped == "vetoed by the owner" and not out.timed_out and out.exit != 0
    [(marker, outside)] = started  # once, before the gate opened
    assert os.path.isabs(marker) and os.path.isabs(outside)
    assert "detached: true" in _log(vault)


# --- an ML run: the owner's python, the GPU switch and the cached weights -------------------------------------------


def _cache(tmp_path: Path, name: str = "model.bin", data: bytes = b"weights") -> tuple[Path, Fetched]:
    root = tmp_path / "cache"
    folder = root / "org" / "m" / REV
    folder.mkdir(parents=True)
    path = folder / name
    path.write_bytes(data)
    return root, Fetched("org/m", REV, path, len(data), "ab" * 32)


def test_an_ml_run_logs_its_python_gpu_and_every_weights_file(tmp_path: Path, fake: _Kernel) -> None:
    vault = h.make_vault(tmp_path)
    root, first = _cache(tmp_path)
    second = Fetched("org/m", REV, first.path.parent / "config.json", 2, "cd" * 32)
    second.path.write_text("{}", encoding="utf-8")
    python = tmp_path / "py" / "bin" / "python3"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    python.chmod(0o755)
    out = runner.run_experiment(
        vault, h.SLUG, h.EID, ["/bin/sh", "-c", 'echo "$SCOUT_LAB_WEIGHTS_DIR"'], cap_usd=1, timeout_s=50,
        env=h.make_env(tmp_path), claude_argv=(str(h.FAKE), str(tmp_path / "calls.log")),
        weights=[first, second], weights_root=root, python=str(python), gpu=True,
    )  # fmt: skip
    assert out.exit == 0, out.stderr_tail
    log = _log(vault)
    real_root = os.path.realpath(root)
    for line in (
        f"python: {python}",
        "gpu: on",
        f"weights_dir: {real_root}",
        f"weights: org/m@{REV} model.bin sha256:{'ab' * 32} (7 bytes)",
        f"weights: org/m@{REV} config.json sha256:{'cd' * 32} (2 bytes)",
    ):
        assert line in log, line


def test_ml_log_lines_name_a_file_outside_its_folder_by_its_own_name(tmp_path: Path) -> None:
    root, fetched = _cache(tmp_path)
    stray = Fetched("org/m", REV, tmp_path / "elsewhere.bin", 1, "ef" * 32)
    ml = runner._ML((fetched, stray), runner.weights_dirs([fetched], root), None, False)
    lines = ml.log_lines()
    assert lines[0] == f"weights_dir: {os.path.realpath(root)}"
    assert lines[-1] == f"weights: org/m@{REV} elsewhere.bin sha256:{'ef' * 32} (1 bytes)"
    assert not any(line.startswith(("python:", "gpu:")) for line in lines)


def test_weights_dirs_lists_each_revision_folder_once(tmp_path: Path) -> None:
    root, first = _cache(tmp_path)
    second = Fetched("org/m", REV, first.path.parent / "b.bin", 1, "0" * 64)
    second.path.write_bytes(b"x")
    folders, real_root = runner.weights_dirs([first, second], root)
    assert folders == (os.path.join(os.path.realpath(root), "org", "m", REV),)
    assert real_root == os.path.realpath(root)
    assert runner.weights_dirs([], None) == ((), None)


def test_weights_without_their_cache_are_refused(tmp_path: Path) -> None:
    _root, fetched = _cache(tmp_path)
    with pytest.raises(LabError, match="without the cache that holds them"):
        runner.weights_dirs([fetched], None)


@pytest.mark.parametrize(("repo", "revision"), [("../x", REV), ("org/m", "main")])
def test_weights_not_pinned_to_a_commit_are_refused(tmp_path: Path, repo: str, revision: str) -> None:
    root, fetched = _cache(tmp_path)
    bad = Fetched(repo, revision, fetched.path, fetched.size, fetched.sha256)
    with pytest.raises(LabError, match="isn't a model pinned to a commit"):
        runner.weights_dirs([bad], root)


def test_a_revision_folder_missing_or_behind_a_link_is_refused(tmp_path: Path) -> None:
    root, fetched = _cache(tmp_path)
    other = "d" * 40
    with pytest.raises(LabError, match=f"the weights for org/m@{other} aren't in the cache"):
        runner.weights_dirs([Fetched("org/m", other, fetched.path, 1, "0" * 64)], root)
    (root / "org" / "m" / other).symlink_to(fetched.path.parent)  # a link to a real revision folder
    with pytest.raises(LabError, match="aren't in the cache"):
        runner.weights_dirs([Fetched("org/m", other, root / "org" / "m" / other / "model.bin", 1, "0" * 64)], root)


def test_a_weights_file_outside_its_revision_folder_is_refused(tmp_path: Path) -> None:
    root, fetched = _cache(tmp_path)
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"x")
    with pytest.raises(LabError, match="isn't in its cache folder"):
        runner.weights_dirs([Fetched("org/m", REV, outside, 1, "0" * 64)], root)
    with pytest.raises(LabError, match="isn't in its cache folder"):  # named in the folder, but not there
        runner.weights_dirs([Fetched("org/m", REV, fetched.path.parent / "gone.bin", 1, "0" * 64)], root)


def test_a_bad_weights_cache_refuses_before_anything_runs(tmp_path: Path, fake: _Kernel) -> None:
    vault = h.make_vault(tmp_path)
    _root, fetched = _cache(tmp_path)
    with pytest.raises(LabError, match="without the cache"):
        runner.run_experiment(
            vault, h.SLUG, h.EID, ["/bin/sh", "-c", "true"], cap_usd=1, timeout_s=50, env=h.make_env(tmp_path),
            weights=[fetched],
        )  # fmt: skip
    assert not fake.pids()


# --- the owner's lab.python ------------------------------------------------------------------------------------------


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_the_owners_python_must_be_an_absolute_executable_file(tmp_path: Path) -> None:
    runner.check_owner_python(None)
    runner.check_owner_python(str(_executable(tmp_path / "py" / "bin" / "python3")))
    plain = tmp_path / "plain"
    plain.write_text("", encoding="utf-8")
    for bad in ("python3", str(tmp_path / "missing"), str(tmp_path), str(plain)):
        with pytest.raises(LabError, match="isn't an executable file; not run"):
            runner.check_owner_python(bad)


@pytest.mark.parametrize("parts", [("pyenv", "shims", "python3"), ("volta", "bin", "volta-shim")])
def test_a_version_manager_shim_as_the_owners_python_is_refused(tmp_path: Path, parts: tuple[str, ...]) -> None:
    shim = _executable(tmp_path.joinpath(*parts))
    with pytest.raises(LabError, match="is a version-manager shim; name the real interpreter"):
        runner.check_owner_python(str(shim))


# --- the run lock a supervisor holds for life -----------------------------------------------------------------------


def test_a_run_inside_its_own_threads_hold_reuses_the_lock_and_others_are_refused(tmp_path: Path) -> None:
    vault = h.make_vault(tmp_path)
    env = h.make_env(tmp_path)
    refused: list[BaseException] = []

    def other_thread() -> None:
        try:
            with runner._run_lock(vault, h.SLUG, h.EID, env):
                pass
        except LabError as exc:
            refused.append(exc)

    with runner.hold_run_lock(vault, h.SLUG, h.EID, env):
        with runner._run_lock(vault, h.SLUG, h.EID, env):  # the same thread: used as it is, not refused
            t = threading.Thread(target=other_thread)
            t.start()
            t.join()
    assert len(refused) == 1 and isinstance(refused[0], runner.RunLockBusy)
    with runner._run_lock(vault, h.SLUG, h.EID, env):  # let go once the hold ends
        pass


# --- what the runner reads from the system --------------------------------------------------------------------------


def test_free_bytes_reads_the_volume_or_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    free = _REAL_FREE_BYTES(tmp_path)
    assert free is not None and 0 < free < 1 << 50

    def broken(_path: str) -> Any:
        raise OSError("no volume")

    monkeypatch.setattr(runner.os, "statvfs", broken)
    assert _REAL_FREE_BYTES(tmp_path) is None


class _FakeRusage:
    """A stand-in for libproc's ``proc_pid_rusage``: fills the footprint field, or fails with ``rc``."""

    def __init__(self, footprint: int, rc: int = 0) -> None:
        self.footprint, self.rc = footprint, rc
        self.restype: object = None
        self.argtypes: object = None
        self.calls: list[tuple[int, int]] = []

    def __call__(self, pid: int, flavor: int, buf: Any) -> int:
        self.calls.append((pid, flavor))
        raw = self.footprint.to_bytes(8, "little")
        ctypes.memmove(ctypes.addressof(buf) + runner._PHYS_FOOTPRINT_OFFSET, raw, len(raw))
        return self.rc


class _FakeLib:
    def __init__(self, fn: _FakeRusage) -> None:
        self.proc_pid_rusage = fn


def test_footprint_bytes_reads_the_phys_footprint_field(monkeypatch: pytest.MonkeyPatch) -> None:
    fn = _FakeRusage(123_456_789)
    loads: list[str] = []

    def cdll(name: str, **_kw: object) -> _FakeLib:
        loads.append(name)
        return _FakeLib(fn)

    monkeypatch.setattr(runner, "_rusage", None)
    monkeypatch.setattr(ctypes, "CDLL", cdll)
    assert runner.footprint_bytes(4242) == 123_456_789
    assert runner.footprint_bytes(4243) == 123_456_789  # the library is loaded once
    assert len(loads) == 1 and fn.calls == [(4242, runner._RUSAGE_INFO_V4), (4243, runner._RUSAGE_INFO_V4)]
    assert fn.restype is ctypes.c_int


def test_footprint_bytes_is_none_when_the_kernel_wont_report(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "_rusage", _FakeRusage(1, rc=-1))
    assert runner.footprint_bytes(4242) is None


# --- the deny walk --------------------------------------------------------------------------------------------------


def test_a_kb_with_nothing_readable_is_denied_as_one_folder(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    people = vault / "knowledge-base" / "people"
    people.mkdir(parents=True)
    (people / "sam.md").write_text("---\ntype: person\nvisibility: private\n---\n# Sam\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    denied, _ = runner._deny_reads(vault, os.path.realpath(elsewhere))
    assert vault / "knowledge-base" in denied
    assert people / "sam.md" not in denied  # under the folder denied as a whole
