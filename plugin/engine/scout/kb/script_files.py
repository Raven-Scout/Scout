"""The script files a scheduled run's shell command runs or sources, as the KB read gate reads them.

``sh x.sh``, ``bash x.sh``, ``./x.sh``, ``source x.sh``, ``. ./x.sh``, ``exec x.sh``: the commands that run are in
the file, not in the command, so the gate (:func:`scout.kb.live_run.run_escape`'s ``script``) reads the file and
judges its text as part of the command, with the same rules. This module finds and reads one: it never judges.

A file is read only when it is a regular file of at most :data:`MAX_BYTES`; a FIFO, a device (``/dev/stdin``,
``<(…)``'s ``/dev/fd/63``), a folder or a bigger file is unreadable, and the gate refuses the command. A command word
that is a program of another kind (a ``#!`` interpreter that isn't a shell, a binary) is no shell script and is
left as it was.

Scout's own shell scripts are trusted as ``scoutctl`` is, their text not judged: a file of the plugin the engine
ships in (or of ``$CLAUDE_PLUGIN_ROOT``) outside a third-party folder, and a vault copy of a runner script
bootstrap installs (:data:`scout.kb.hook_paths.RUNNER_FILES`, which a run may not write) that is byte for byte
what bootstrap last rendered (``.scout-state/last-rendered/<path>``), or the plugin's template of it as it is or
rendered with plain values (a path, no shell syntax). An edited copy is read and judged like any other script.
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

# How big a script the gate reads. Scout's own runner scripts are under 40 KiB.
MAX_BYTES = 256 * 1024
# Folders in the plugin that hold code that isn't Scout's.
_THIRD_PARTY = frozenset({".venv", "venv", "site-packages", "dist-packages", "node_modules", ".tox", ".eggs"})
_RENDERED = Path(".scout-state") / "last-rendered"
# What a rendered template value may hold: a path or a plain setting (no quote, `$`, backtick, `;`, newline).
_PLAIN_VALUE = r"[A-Za-z0-9_./@%+=:,~ -]*"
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


def plugin_roots(env: Mapping[str, str]) -> list[Path]:
    """The plugin the running engine ships in (``<plugin>/engine/scout``), and ``$CLAUDE_PLUGIN_ROOT``."""
    import scout

    roots = [Path(scout.__file__).resolve().parent.parents[1]]
    given = env.get("CLAUDE_PLUGIN_ROOT")
    if given:
        try:
            roots.append(Path(given).resolve())
        except (OSError, RuntimeError):
            pass
    return roots


def _in_plugin(real: Path, roots: list[Path]) -> bool:
    for root in roots:
        if real.is_relative_to(root):
            return not _THIRD_PARTY.intersection(real.relative_to(root).parts)
    return False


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


def _bytes(path: Path) -> bytes | None:
    try:
        if not path.is_file() or path.stat().st_size > MAX_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def templates_for(rel: str, roots: list[Path]) -> list[Path]:
    """The plugin's templates a vault file may be rendered from: ``templates/<rel>`` as it is, or with ``.tmpl``
    (``scripts/scoutctl`` is ``scoutctl.sh.tmpl``)."""
    names = (rel, f"{rel}.tmpl", f"{rel}.sh.tmpl")
    return [root / "templates" / name for root in roots for name in names if (root / "templates" / name).is_file()]


def _rendered_from(template: str, text: str) -> bool:
    """Whether ``text`` is ``template`` with each ``{{VAR}}`` filled in (bootstrap's render, as
    :func:`scout.scripts.vault_drift.matches` recognises it), every value plain path text: a value a run chose
    couldn't hide a command in it, since a run may not write a runner script at all."""
    from scout.scripts.vault_drift import _VAR_RE, signature

    sig = signature(template, rendered=True)
    lines = text.split("\n")
    if len(lines) != sig.lines:
        return False
    seen: dict[str, str] = {}
    for i, raw in sig.var_lines:
        parts = _VAR_RE.split(raw)
        pattern = re.escape(parts[0]) + "".join(f"({_PLAIN_VALUE})" + re.escape(literal) for literal in parts[2::2])
        m = re.fullmatch(pattern, lines[i])
        if m is None:
            return False
        for name, value in zip(parts[1::2], m.groups(), strict=True):
            if seen.setdefault(name, value) != value:
                return False
        lines[i] = raw
    return signature("\n".join(lines), rendered=False).sha256 == sig.sha256


def _shipped(rel: str, data: bytes, vault: Path, roots: list[Path]) -> bool:
    """Whether ``data`` is what bootstrap last rendered of ``rel``, or the plugin's template of it, as it is or
    rendered (:func:`_rendered_from`)."""
    if _bytes(vault / _RENDERED / rel) == data:
        return True
    text = data.decode("utf-8", "surrogateescape")
    for template in templates_for(rel, roots):
        raw = _bytes(template)
        if raw == data:
            return True
        if raw is None or template.suffix != ".tmpl":
            continue
        if _rendered_from(raw.decode("utf-8", "surrogateescape"), text):
            return True
    return False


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
    protected = _in_plugin(real, roots) or _runner_rel(real, vault) is not None
    try:
        info = os.stat(norm)
    except FileNotFoundError:
        return Script(norm, missing=True, protected=protected)
    except (OSError, ValueError):
        return Script(norm, unreadable=True)
    if not stat.S_ISREG(info.st_mode):
        return Script(norm, unreadable=True)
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
                    trusted = _in_plugin(real, roots)
                    return Script(norm, other=True, binary=kind == "binary", trusted=trusted, protected=protected)
            if opened.st_size > MAX_BYTES:
                return Script(norm, unreadable=True)
            chunks, left = [], MAX_BYTES + 1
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
    if len(data) > MAX_BYTES:
        return Script(norm, unreadable=True)
    rel = _runner_rel(real, vault)
    if _in_plugin(real, roots) or (rel is not None and _shipped(rel, data, vault.resolve(), roots)):
        return Script(norm, trusted=True, protected=True)
    tracked = vault_tracked(real, data, vault, env)
    return Script(norm, text=data.decode("utf-8", "replace"), protected=protected, tracked=tracked)


def _git(vault: Path, args: list[str], env: Mapping[str, str]) -> str | None:
    """``git -C vault args`` with none of the environment's GIT_* settings and no fsmonitor (nothing a run set may
    pick the repository or run a program); None when it fails."""
    git = shutil.which("git", path=env.get("PATH") or os.defpath) or "/usr/bin/git"
    clean = {k: v for k, v in env.items() if not k.startswith("GIT_")}
    clean.setdefault("PATH", os.defpath)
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
    blob HEAD has for it, and the index has that same blob. A run's edit to it, staged or not, or a file git doesn't
    track, is not (the replay of #840: the vault's own committed scripts are most of what runs run)."""
    try:
        home = vault.resolve()
    except (OSError, RuntimeError):
        return False
    if not real.is_relative_to(home):
        return False
    rel = real.relative_to(home).as_posix()
    if rel == "." or rel.split("/", 1)[0] == ".git":
        return False
    head = _git(home, ["ls-tree", "-z", "HEAD", "--", rel], env)
    index = _git(home, ["ls-files", "-s", "-z", "--", rel], env)
    if not head or not index:
        return False
    head_rows = [r for r in head.split("\0") if r]
    index_rows = [r for r in index.split("\0") if r]
    if len(head_rows) != 1 or len(index_rows) != 1:
        return False
    head_meta, head_path = head_rows[0].split("\t", 1)
    index_meta, index_path = index_rows[0].split("\t", 1)
    head_mode, kind, head_sha = head_meta.split()
    index_mode, index_sha, stage = index_meta.split()
    if kind != "blob" or stage != "0" or head_path != rel or index_path != rel or head_sha != index_sha:
        return False
    if head_mode != index_mode:
        return False
    header = b"blob %d\0" % len(data)
    algo = hashlib.sha256 if len(head_sha) == 64 else hashlib.sha1
    return algo(header + data).hexdigest() == head_sha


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
