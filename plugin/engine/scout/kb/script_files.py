"""The script files a scheduled run's shell command runs or sources, as the KB read gate reads them.

``sh x.sh``, ``bash x.sh``, ``./x.sh``, ``source x.sh``, ``. ./x.sh``, ``exec x.sh``: the commands that run are in
the file, not in the command, so the gate (:func:`scout.kb.live_run.run_escape`'s ``script``) reads the file and
judges its text as part of the command, with the same rules. This module finds and reads one: it never judges.

A file is read only when it is a regular file of at most :data:`MAX_BYTES`; a FIFO, a device (``/dev/stdin``,
``<(…)``'s ``/dev/fd/63``), a folder or a bigger file is unreadable, and the gate refuses the command. A command word
that is a program of another kind (a ``#!`` interpreter that isn't a shell, a binary) is no shell script and is
left as it was.

Scout's own shell scripts are trusted as ``scoutctl`` is, their text not judged: a file of a Scout plugin
(:func:`plugin_roots`: the engine's, ``$CLAUDE_PLUGIN_ROOT``, an installed copy) outside a third-party folder, and
the vault's runner scripts bootstrap installs (:data:`scout.kb.hook_paths.RUNNER_FILES`: ``scripts/scoutctl``,
``scripts/git-safe-commit.sh`` …). A run may write none of these paths, so what is there is Scout's or the owner's.
For the runner scripts that holds where the run's sandbox is enforced; elsewhere one git shows this run changed
(edited, or committed since the run started) is judged as any other script (review of #840, round 9: a recursive
copy or an archive could replace it). (Matching
their bytes against the plugin's templates denied real vaults rendered by another version: the replay of #840.)
Any other vault script git tracks unchanged is the vault's own tooling (:func:`vault_tracked`).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from scout.kb import shell_prefixes

# How big a script the gate reads. Scout's own runner scripts are under 40 KiB. One the vault's git tracks unchanged
# may be bigger, up to TRACKED_MAX_BYTES (a generated tool's text: the replay of #840).
MAX_BYTES = 256 * 1024
TRACKED_MAX_BYTES = 2 * 1024 * 1024
# Folders in the plugin that hold code that isn't Scout's.
_THIRD_PARTY = frozenset({".venv", "venv", "site-packages", "dist-packages", "node_modules", ".tox", ".eggs"})
# How executables that aren't scripts start: Mach-O (both byte orders, fat), ELF.
_BINARY_MAGIC = (
    b"\xcf\xfa\xed\xfe",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xfe\xed\xfa\xce",
    b"\xca\xfe\xba\xbe",
    b"\x7fELF",
)


class Script(NamedTuple):
    """One file a script word may name (see the module doc)."""

    path: str  # absolute, normalized
    text: str | None = None  # what it holds, to be judged; None when trusted, missing, unreadable or not a shell script
    missing: bool = False  # nothing there
    unreadable: bool = False  # a FIFO, device, folder, a file too big or one the gate can't open
    trusted: bool = False  # Scout's own: run as it is, like scoutctl
    other: bool = False  # a command word that runs a program of another kind (`#!` python, a binary)
    binary: bool = False  # that program is compiled (no text a run could have written as it does a script)
    protected: bool = False  # a path a run may not write (a runner script's, the plugin's): it can't appear later
    tracked: bool = False  # in the vault, and git has it unchanged: worktree == index == HEAD (vault_tracked)
    why: str = ""  # for a script judged in full: why it isn't the vault's own (vault_class)


def plugin_roots(env: Mapping[str, str]) -> list[Path]:
    """The plugin the running engine ships in (``<plugin>/engine/scout``), ``$CLAUDE_PLUGIN_ROOT``, and each Scout
    plugin Claude Code installed (``<claude dir>/plugins/cache/<marketplace>/scout/<version>/``: a run calls the
    installed ``engine/bin/scoutctl`` by its path while the hooks may run another engine). A run may write none of
    them (scout.kb.hook_paths: the engine's roots, and the agent settings' ``plugins`` tree)."""
    import scout
    from scout.kb.hook_paths import claude_dirs

    roots = [Path(scout.__file__).resolve().parent.parents[1]]
    given = [env.get("CLAUDE_PLUGIN_ROOT") or ""]
    for base in claude_dirs(env):
        given += [str(p) for p in (base / "plugins" / "cache").glob("*/scout/*") if p.is_dir()]
    for one in given:
        if one:
            try:
                roots.append(Path(one).resolve())
            except (OSError, RuntimeError):
                pass
    return list(dict.fromkeys(roots))


def _in_plugin(real: Path, roots: list[Path]) -> bool:
    for root in roots:
        if real.is_relative_to(root):
            return not _THIRD_PARTY.intersection(real.relative_to(root).parts)
    return False


def _scouts_own(real: Path, vault: Path, env: Mapping[str, str], roots: list[Path]) -> bool:
    """A Scout plugin's file (:func:`plugin_roots`), a runner script (:func:`_runner_rel`), or a file of what
    scout.kb.hook_paths protects as Scout's engine (the plugin the vault's pre-commit hook calls, the engine pointer's,
    ``$CLAUDE_PLUGIN_ROOT``: a dev-managed install runs from a plugin checkout), outside a third-party folder. A run
    may write none of them. A runner script counts only where the run's sandbox is enforced
    (``SCOUT_SANDBOX_STATUS``): without it a recursive copy or an archive into ``scripts/`` can replace one, so it is
    trusted only as git has it (:func:`read_script`)."""
    if _in_plugin(real, roots) or (_runner_rel(real, vault) is not None and _enforced(env)):
        return True
    if _THIRD_PARTY.intersection(real.parts):
        return False
    from scout.kb import hook_paths

    try:
        return hook_paths.protected_write(str(real), vault, env) == hook_paths.ENGINE
    except Exception:  # noqa: BLE001 - a check that fails trusts nothing
        return False


def _enforced(env: Mapping[str, str]) -> bool:
    return env.get("SCOUT_SANDBOX_STATUS") == "enforced"


def _runner_rel(real: Path, vault: Path) -> str | None:
    """``real``'s path in the vault when it is a runner shell script bootstrap installs, else None."""
    from scout.kb.hook_paths import RUNNER_FILES

    try:
        home = vault.resolve()
    except (OSError, RuntimeError):
        return None
    if not real.is_relative_to(home):
        return None
    rel = real.relative_to(home).as_posix()
    return rel if rel in RUNNER_FILES and not rel.endswith(".py") else None


def program_kind(head: bytes) -> str:
    """What a file run as a command word is, by how it starts: "shell" (``#!`` a shell, or no ``#!``: the shell
    runs it itself), "binary" (Mach-O, ELF, or text with a NUL), or "other" (``#!`` another interpreter)."""
    if head.startswith(_BINARY_MAGIC):
        return "binary"
    if not head.startswith(b"#!"):
        return "binary" if b"\0" in head[:512] else "shell"
    words = head[2:].split(b"\n", 1)[0].decode("utf-8", "replace").split()
    if not words:
        return "shell"
    names = [os.path.basename(w) for w in words]
    if names[0] == "env":  # `#!/usr/bin/env bash`, `#!/usr/bin/env -S bash -e`
        names = [n for n in names[1:] if not n.startswith("-") and "=" not in n][:1]
    return "shell" if names and names[0] in shell_prefixes.SHELLS else "other"


def read_script(path: str, how: str, vault: Path, env: Mapping[str, str]) -> Script:
    """The script at ``path`` (absolute): ``how`` is "word" for a command word (which may be another program),
    "run" or "source" for a shell's file (always shell text)."""
    norm = os.path.normpath(path)
    roots = plugin_roots(env)
    try:
        real = Path(os.path.realpath(norm))
    except (OSError, RuntimeError, ValueError):
        return Script(norm, unreadable=True)
    protected = _scouts_own(real, vault, env, roots)
    try:
        info = os.stat(norm)
    except FileNotFoundError:
        return Script(norm, missing=True, protected=protected)
    except (OSError, ValueError):
        return Script(norm, unreadable=True)
    if not stat.S_ISREG(info.st_mode):
        # A folder, FIFO or device can't be run as a program (execve refuses it): as a command word it only fails.
        # Given to a shell or `source`, a FIFO or device is read: refused.
        return Script(norm, missing=True) if how == "word" else Script(norm, unreadable=True)
    try:
        # O_NONBLOCK: a file swapped for a FIFO after the stat doesn't hang the gate; fstat says what was opened.
        fd = os.open(norm, os.O_RDONLY | os.O_NONBLOCK)
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                return Script(norm, unreadable=True)
            if how == "word":  # a command word: a big binary (`/usr/bin/git`) is no script, whatever its size
                kind = program_kind(os.pread(fd, 4096, 0))
                if kind != "shell":
                    return Script(norm, other=True, binary=kind == "binary", trusted=protected, protected=protected)
            if opened.st_size > TRACKED_MAX_BYTES:
                return Script(norm, unreadable=True)
            chunks, left = [], TRACKED_MAX_BYTES + 1
            while left > 0:
                chunk = os.read(fd, min(left, 65536))
                if not chunk:
                    break
                chunks.append(chunk)
                left -= len(chunk)
            data = b"".join(chunks)
        finally:
            os.close(fd)
    except OSError:
        return Script(norm, unreadable=True)
    if len(data) > TRACKED_MAX_BYTES:
        return Script(norm, unreadable=True)
    if protected:
        return Script(norm, trusted=True, protected=True)
    runner = _runner_rel(real, vault) is not None
    why = vault_class(real, data, vault, env, this_run_only=runner)
    if runner and why in (TRACKED, UNTRACKED):
        # A runner script, the sandbox not enforced: trusted (its text does what no run may) unless git shows this
        # run changed it: edited since it was committed, or committed since the run started (the coordinator,
        # review of #840 round 9). An earlier run's change the integrity check put back after that run; one git
        # doesn't track can't be told apart, and is trusted as before.
        return Script(norm, trusted=True)
    if runner and why in (EDITED, RUN_COMMITTED) and _as_rendered(_runner_rel(real, vault) or "", data, vault, env):
        # What this engine's bootstrap writes there for this vault, byte for byte: `/scout-update` re-rendered it
        # and it isn't committed yet (review of #840, round 10). Only while the config the render reads is the
        # vault's own, unchanged: a run that set `claude_bin` there could have the render run anything.
        return Script(norm, trusted=True)
    if len(data) > MAX_BYTES and why not in (TRACKED, RUN_COMMITTED):
        return Script(norm, unreadable=True)  # too big to read, unless the vault's git has it unchanged
    text = data.decode("utf-8", "replace")
    return Script(norm, text=text, protected=protected, tracked=why == TRACKED, why="" if why == TRACKED else why)


def _as_rendered(rel: str, data: bytes, vault: Path, env: Mapping[str, str]) -> bool:
    """Whether ``data`` is what this engine's bootstrap renders at the runner path ``rel`` for ``vault``, from a
    ``scout-config.yaml`` git has unchanged. Anything that fails is a no."""
    config = vault / "scout-config.yaml"
    try:
        if vault_class(config.resolve(), config.read_bytes(), vault, env) != TRACKED:
            return False
        return _rendered_runners(str(vault), config.stat().st_mtime_ns).get(rel) == data
    except Exception:  # noqa: BLE001 - a render the gate can't make vouches for nothing
        return False


_RENDERS: dict[tuple[str, int], dict[str, bytes]] = {}


def _rendered_runners(vault: str, stamp: int) -> dict[str, bytes]:
    if (vault, stamp) not in _RENDERS:
        import scout
        from scout.kb.hook_paths import RUNNER_FILES
        from scout.scripts.bootstrap import config_from_vault, managed_renders

        plugin_root = Path(scout.__file__).resolve().parent.parent.parent
        cfg = config_from_vault(Path(vault), plugin_root=plugin_root, plugin_version=scout.__version__)
        _RENDERS[(vault, stamp)] = {
            r.file.vault_rel: r.text.encode("utf-8") for r in managed_renders(cfg) if r.file.vault_rel in RUNNER_FILES
        }
    return _RENDERS[(vault, stamp)]


def _git(vault: Path, args: list[str], env: Mapping[str, str]) -> str | None:
    """``git -C vault args`` with none of the environment's GIT_* settings and no fsmonitor (nothing a run set may
    pick the repository or run a program); None when it fails."""
    git = shutil.which("git", path=env.get("PATH") or os.defpath) or "/usr/bin/git"
    from scout.changes.run_commits import HARDENED_GIT_ENV

    clean = {k: v for k, v in env.items() if not k.startswith("GIT_")}
    clean.setdefault("PATH", os.defpath)
    clean |= HARDENED_GIT_ENV  # no replace refs, grafts or planted shallow file steer what git reports
    try:
        out = subprocess.run(
            [git, "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(vault), *args],
            capture_output=True,
            env=clean,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.decode("utf-8", "surrogateescape") if out.returncode == 0 else None


def vault_tracked(real: Path, data: bytes, vault: Path, env: Mapping[str, str]) -> bool:
    """Whether ``real`` is a file of the vault's git repository, unchanged: ``data`` (what the gate read) is the
    blob HEAD has for it, and the index has that same blob, and no run made it so (:func:`run_committed`). A run's
    edit to it, staged or not, or a file git doesn't track, is not (the replay of #840: the vault's own committed
    scripts are most of what runs run)."""
    return vault_class(real, data, vault, env) == TRACKED


# What a vault script is to the gate (vault_class): the vault's own, or why not. Each but TRACKED is judged in full,
# and a deny from its text says which it is.
TRACKED = "the vault's own"
OUTSIDE = "outside the vault"
UNTRACKED = "not tracked by the vault's git"
EDITED = "changed since it was committed"
RUN_COMMITTED = "last committed by a Scout run"


def vault_class(real: Path, data: bytes, vault: Path, env: Mapping[str, str], *, this_run_only: bool = False) -> str:
    """:data:`TRACKED` for a script the vault's git has unchanged that no run made what it is; else why not.
    ``this_run_only`` counts only this run's commits as a run's (:func:`run_committed`)."""
    try:
        home = vault.resolve()
    except (OSError, RuntimeError):
        return OUTSIDE
    if not real.is_relative_to(home):
        return OUTSIDE
    rel = real.relative_to(home).as_posix()
    if rel == "." or rel.split("/", 1)[0] == ".git":
        return OUTSIDE
    head = _git(home, ["ls-tree", "-z", "HEAD", "--", rel], env)
    index = _git(home, ["ls-files", "-s", "-z", "--", rel], env)
    if not head or not index:
        return UNTRACKED
    head_rows = [r for r in head.split("\0") if r]
    index_rows = [r for r in index.split("\0") if r]
    if len(head_rows) != 1 or len(index_rows) != 1:
        return UNTRACKED
    head_meta, head_path = head_rows[0].split("\t", 1)
    index_meta, index_path = index_rows[0].split("\t", 1)
    head_mode, kind, head_sha = head_meta.split()
    index_mode, index_sha, stage = index_meta.split()
    if kind != "blob" or stage != "0" or head_path != rel or index_path != rel:
        return UNTRACKED
    if head_sha != index_sha or head_mode != index_mode:
        return EDITED
    header = b"blob %d\0" % len(data)
    algo = hashlib.sha256 if len(head_sha) == 64 else hashlib.sha1
    if algo(header + data).hexdigest() != head_sha:
        return EDITED
    return RUN_COMMITTED if run_committed(home, rel, head_sha, env, this_run_only=this_run_only) else TRACKED


# How long the gate may spend asking git whether a run committed a script (the ledger's git windows).
_WINDOW_BUDGET_S = 2.0


def run_committed(home: Path, rel: str, blob: str, env: Mapping[str, str], *, this_run_only: bool = False) -> bool:
    """Whether a Scout run may have made the vault script ``rel`` what it is: the last commit that touched it, or a
    commit that added (or dropped) its blob ``blob`` there, is a run's. A run commits through git-safe-commit.sh
    under the owner's own git identity, so the author says nothing; a commit is a run's when the run-commit ledger
    (scout.changes.run_commits, which a run can't write) names it, when one of the ledger's git windows (a run
    without its broker) holds it, or when its subject carries a run lane's prefix (``dreaming [...]:``). Failing
    closed: git or the ledger can't be read, or the windows take longer than :data:`_WINDOW_BUDGET_S`, is a yes.
    Without this a run could write a script, commit it, and run it as the vault's own (review of #840).

    First, the run's own start (review of #840, round 9: the ledger learns a broker-less run's commits only after
    the run): a commit that isn't in the history of the vault's HEAD when the run started (``SCOUT_RUN_START_HEAD``,
    which the runner sets in the environment claude and its hooks inherit) is the run's; with no start HEAD, any
    commit may be."""
    import time

    from scout.changes import run_commits
    from scout.changes.scan import lane_of
    from scout.kb import script_baseline

    baseline = script_baseline.read(home)
    blessed = baseline is not None and blob in baseline.blobs
    fmt = "--format=%H%x1f%ct%x1f%s%x1e"
    last = _git(home, ["log", "-n", "1", fmt, "--", rel], env)
    # A blob the owner's baseline holds needs no history search for who added it: its last commit and the run's
    # start (below) say whether anything since is a run's (review of #840, round 4: ~0.9 s a script).
    added = "" if blessed else _git(home, ["log", f"--find-object={blob}", fmt, "--", rel], env)
    if last is None or added is None:
        return True
    rows = [row.strip("\n").split("\x1f", 2) for row in f"{last}{added}".split("\x1e")]
    stamped = {row[0]: (row[1], row[2]) for row in rows if len(row) == 3}
    commits = {sha: subject for sha, (_ct, subject) in stamped.items()}
    if not commits:
        return True
    if _since_run_start(home, stamped, env):
        return True
    if this_run_only:
        return False
    try:
        ledger = run_commits.read()
    except Exception:  # noqa: BLE001 - read() never raises; a ledger that does can't vouch for anything
        return True
    for sha in commits:
        row = ledger.commits.get(sha)
        if sha in ledger.named or (row is not None and row.by in ("broker", "run")):
            return True
    # The owner's baseline (scout.kb.script_baseline): a blob /scout-update recorded is the vault's own, whatever a
    # commit's subject or a run's git window says about commits made up to then; a run's commit after it still counts.
    later = {
        sha
        for sha, (ct, _subject) in stamped.items()
        if not ct.isdigit() or baseline is None or int(ct) > baseline.recorded
    }
    judged = {sha: subject for sha, subject in commits.items() if not blessed or sha in later}
    for subject in judged.values():
        if lane_of(subject) not in ("interactive", "update"):
            return True
    if not judged:
        return False
    deadline = time.monotonic() + _WINDOW_BUDGET_S
    for window in sorted(ledger.windows, key=lambda w: w.ts.timestamp() if w.ts else 0.0, reverse=True):
        if time.monotonic() > deadline:
            return True
        # The ledger holds every vault's windows: another repository's shas are missing here, not an error.
        listing = ["rev-list", "--no-merges", "--ignore-missing", "--stdin"]
        members = _git_stdin(home, listing, window.rev_list_input(), env)
        if members is None or any(sha in members.split() for sha in judged):
            return True
    return False


_SHA = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def _since_run_start(home: Path, stamped: Mapping[str, tuple[str, str]], env: Mapping[str, str]) -> bool:
    """Whether one of ``stamped``'s commits (``{sha: (committer time, subject)}``) was made during the run: not in
    the history of ``SCOUT_RUN_START_HEAD``. A start HEAD git can't read is a yes. Without one it is a yes too
    (review of #840, round 10): the gate judges only runs, and a run whose runner didn't say where it started may
    have made any commit, so none vouches for a script. ``SCOUT_RUN_STARTED`` alone doesn't: a commit's date is
    whatever the run sets (`GIT_COMMITTER_DATE=@1`), so a backdated one would pass (review of #840, round 2)."""
    start = env.get("SCOUT_RUN_START_HEAD", "").strip()
    if not start or not _SHA.fullmatch(start):
        return True
    # The commits reachable from them but not from the start: any of them listed was made since.
    out = _git(home, ["rev-list", *stamped, "--not", start], env)
    return out is None or bool(set(out.split()) & set(stamped))


def _git_stdin(vault: Path, args: list[str], data: bytes, env: Mapping[str, str]) -> str | None:
    from scout.changes.run_commits import HARDENED_GIT_ENV

    git = shutil.which("git", path=env.get("PATH") or os.defpath) or "/usr/bin/git"
    clean = {k: v for k, v in env.items() if not k.startswith("GIT_")} | HARDENED_GIT_ENV
    clean.setdefault("PATH", os.defpath)
    try:
        out = subprocess.run(
            [git, "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(vault), *args],
            input=data, capture_output=True, env=clean, timeout=_WINDOW_BUDGET_S, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.decode("utf-8", "surrogateescape") if out.returncode == 0 else None


def find_scripts(target: str, raw: str, how: str, vault: Path, env: Mapping[str, str]) -> list[Script]:
    """Every file a script word may run: ``target`` (the word resolved against the session's folder), and for a
    shell's file or a sourced one named without a slash, the same name in each of PATH's folders (bash and zsh look
    there too). The ones that exist, or ``target`` as missing when none does."""
    candidates = [target]
    if "/" not in raw and how in ("run", "source"):
        candidates += [os.path.join(d, raw) for d in env.get("PATH", "").split(":") if d.startswith("/")]
    found: list[Script] = []
    for one in dict.fromkeys(os.path.normpath(c) for c in candidates):
        script = read_script(one, how, vault, env)
        if not script.missing:
            found.append(script)
    return found or [read_script(target, how, vault, env)]
