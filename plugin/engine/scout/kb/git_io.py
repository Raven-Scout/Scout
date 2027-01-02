"""Thin git plumbing for kb lint. All output is read NUL-separated (-z)
where paths appear, so spaces and non-ASCII names round-trip."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


# A repository the vault records inside itself is a run's to write, config included: a status or a diff compares its
# commit and never runs git in it, which would run what that config names.
_SAFE_C = ("-c", "core.quotepath=false", "-c", "diff.ignoreSubmodules=dirty")


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *_SAFE_C, *args],
        cwd=repo,
        check=check,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def repo_root(start: Path) -> Path:
    return Path(git(start, "rev-parse", "--show-toplevel").stdout.strip()).resolve()


def main_root(repo: Path) -> Path:
    """The main working tree's root, even when ``repo`` is a linked worktree.

    A commit made from a vault worktree must still log under the MAIN vault's
    ``.scout-logs/`` — that's what connector-health and dreaming read — never
    under the worktree, which is invisible to both. ``--git-common-dir`` is
    shared by every worktree and lives at ``<main root>/.git``, so its parent
    is the main root. Falls back to ``repo`` itself if git fails (not a repo,
    or anything else unexpected) — never let this block logging entirely.
    """
    proc = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    if proc.returncode != 0:
        return repo
    common_dir = proc.stdout.strip()
    if not common_dir:
        return repo
    return Path(common_dir).resolve().parent


SYMLINK_MODE = "120000"
GITLINK_MODE = "160000"  # a submodule's entry: a commit id, no blob to read


@dataclass(frozen=True)
class StagedPath:
    """One staged path: ``head_rel`` is where its content was at HEAD (None for a new file or a copy),
    ``symlink`` whether the staged entry is a symbolic link (its blob is then the target path),
    ``type_change`` whether it was the other kind at HEAD (a file made a link, or a link made a file)."""

    rel: str
    head_rel: str | None
    symlink: bool = False
    type_change: bool = False
    gitlink: bool = False


def _has_head(repo: Path) -> bool:
    return git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0


def staged_paths(repo: Path) -> list[StagedPath]:
    """What the commit adds, changes, renames or copies. A type change (``T``: a file replaced by a
    symlink, or the reverse) is a modification: the path existed at HEAD and its content is new (#606).
    Gitlinks are left out: they have no content to check (:func:`staged_gitlinks` lists them)."""
    return [sp for sp in _staged(repo) if not sp.gitlink]


def staged_gitlinks(repo: Path) -> list[str]:
    """The paths the commit makes a gitlink (a submodule's entry), or whose gitlink it changes."""
    return [sp.rel for sp in _staged(repo) if sp.gitlink]


def head_paths(repo: Path) -> set[str]:
    """Every path at HEAD (empty before the first commit)."""
    return _names(repo, "ls-tree", "-r", "-z", "--name-only", "HEAD") if _has_head(repo) else set()


def _staged(repo: Path) -> list[StagedPath]:
    out = git(repo, "diff", "--cached", "--raw", "-z", "-M", "--abbrev=1", "--diff-filter=ACMRT").stdout
    parts = [p for p in out.split("\0") if p]
    result: list[StagedPath] = []
    i = 0
    while i < len(parts):
        # ":<HEAD mode> <staged mode> <HEAD sha> <staged sha> <status>[score]", then the path or paths.
        _, mode, _, _, status = parts[i].split(" ")
        symlink, gitlink = mode == SYMLINK_MODE, mode == GITLINK_MODE
        if status[0] in "RC":
            src, dst = parts[i + 1], parts[i + 2]
            result.append(StagedPath(dst, src if status[0] == "R" else None, symlink, gitlink=gitlink))
            i += 3
        else:
            rel = parts[i + 1]
            result.append(StagedPath(rel, rel if status[0] in "MT" else None, symlink, status[0] == "T", gitlink))
            i += 2
    return result


def index_modes(repo: Path) -> dict[str, str]:
    """Every path in the index with its mode (``120000`` is a symlink)."""
    out = git(repo, "ls-files", "-s", "-z").stdout
    modes: dict[str, str] = {}
    for record in out.split("\0"):
        if record:
            meta, _, path = record.partition("\t")
            modes[path] = meta.split(" ", 1)[0]
    return modes


def staged_size(repo: Path, rel: str) -> int:
    return int(git(repo, "cat-file", "-s", f":{rel}").stdout.strip())


def head_size(repo: Path, rel: str) -> int | None:
    if not _has_head(repo):
        return None
    proc = git(repo, "cat-file", "-s", f"HEAD:{rel}", check=False)
    return int(proc.stdout.strip()) if proc.returncode == 0 else None


def staged_text(repo: Path, rel: str) -> str:
    return git(repo, "show", f":{rel}").stdout


def head_text(repo: Path, rel: str) -> str | None:
    """``rel``'s content at HEAD, or None when it (or HEAD) does not exist."""
    proc = git(repo, "show", f"HEAD:{rel}", check=False)
    return proc.stdout if proc.returncode == 0 else None


def head_files(repo: Path, prefix: str) -> list[str]:
    """Paths under ``prefix`` that exist at HEAD (empty before the first commit)."""
    if not _has_head(repo):
        return []
    out = git(repo, "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", prefix).stdout
    return sorted(p for p in out.split("\0") if p)


def changed_lines(repo: Path, rel: str, head_rel: str | None = None) -> tuple[list[tuple[int, str]], list[str]]:
    """Added (``+``) lines with their 1-based line numbers in ``rel``, and the
    removed (``-``) lines of the same file diff.

    A pure rename restricts the pathspec to the destination, which prevents
    git from pairing it with its source: the whole file then shows as added,
    and every line re-triggers the diary/mega-line checks. When ``head_rel``
    is given and differs from ``rel``, diff both paths together with rename
    detection so a true rename yields no hunks, and only the hunks for the
    destination side (``+++ b/<rel>``) are parsed.
    """
    if head_rel and head_rel != rel:
        out = git(repo, *_DIFF, "-M", "--", head_rel, rel).stdout
        return _parse_changed_lines(out, rel)
    out = git(repo, *_DIFF, "--", rel).stdout
    return _parse_changed_lines(out, None)


_DIFF = ("diff", "--cached", "-U0", "--no-color", "--no-ext-diff")


@dataclass(frozen=True)
class StagedLines:
    """One staged file's changed lines. ``old_rel`` is None for a new file,
    ``new_rel`` None for a deleted one; a rename has both."""

    old_rel: str | None
    new_rel: str | None
    removed: list[str]
    added: list[str]


def _diff_path(line: str, prefix: str) -> str | None:
    path = _header_path(line)
    return None if path == "/dev/null" else path.removeprefix(prefix)


def staged_line_changes(repo: Path) -> list[StagedLines]:
    """Every staged file's removed and added lines, deletions included (bad UTF-8 replaced).

    One diff of the whole commit, with the same rename detection as
    :func:`staged_paths`, so a true rename shows only the lines it changed."""
    args = ("--no-textconv", "-M", "--src-prefix=a/", "--dst-prefix=b/")
    proc = git_bytes(repo, *_DIFF, *args)
    out: list[StagedLines] = []
    old: str | None = None
    new: str | None = None
    removed: list[str] = []
    added: list[str] = []
    in_hunk = False
    for ln in [*_text(proc.stdout).split("\n"), "diff --git "]:
        if ln.startswith("diff --git "):
            if removed or added:
                out.append(StagedLines(old, new, removed, added))
            old, new, removed, added, in_hunk = None, None, [], [], False
        elif ln.startswith("@@ "):
            in_hunk = True
        elif in_hunk:
            if ln.startswith("-"):
                removed.append(ln[1:])
            elif ln.startswith("+"):
                added.append(ln[1:])
        elif ln.startswith("--- "):
            old = _diff_path(ln, "a/")
        elif ln.startswith("+++ "):
            new = _diff_path(ln, "b/")
    return out


# Lossy readers for the privacy checks (#453). Blobs are read raw (``cat-file``:
# no textconv, no diff driver, no .gitattributes ``binary``/``-diff``) and text
# that isn't UTF-8 is decoded with replacement characters instead of raising,
# so neither a stray byte nor an attribute can crash the (fail-closed) privacy
# pass or hide a line from it.


def index_text_lossy(repo: Path, rel: str) -> str | None:
    """``rel``'s content in the index (bad UTF-8 replaced), or None when it isn't there."""
    proc = git_bytes(repo, "cat-file", "blob", f":{rel}")
    return _text(proc.stdout) if proc.returncode == 0 else None


def staged_text_lossy(repo: Path, rel: str) -> str:
    """``rel``'s staged content, bad UTF-8 replaced (it must be in the index)."""
    return _text(git_bytes(repo, "cat-file", "blob", f":{rel}", check=True).stdout)


def head_text_lossy(repo: Path, rel: str) -> str | None:
    """``rel``'s content at HEAD (bad UTF-8 replaced), or None when it (or HEAD) does not exist."""
    proc = git_bytes(repo, "cat-file", "blob", f"HEAD:{rel}")
    return _text(proc.stdout) if proc.returncode == 0 else None


def staged_blob(repo: Path, rel: str) -> bytes:
    """``rel``'s staged bytes, raw (it must be in the index)."""
    return git_bytes(repo, "cat-file", "blob", f":{rel}", check=True).stdout


def head_blob(repo: Path, rel: str) -> bytes | None:
    """``rel``'s bytes at HEAD, raw, or None when it (or HEAD) does not exist."""
    proc = git_bytes(repo, "cat-file", "blob", f"HEAD:{rel}")
    return proc.stdout if proc.returncode == 0 else None


def _names(repo: Path, *args: str) -> set[str]:
    proc = git_bytes(repo, *args)
    return {p for p in _text(proc.stdout).split("\0") if p} if proc.returncode == 0 else set()


def uncommitted_paths(repo: Path) -> set[str]:
    """Every path whose working-tree, index or HEAD versions differ (renames as both sides). A repository inside the
    vault isn't entered: it has no text here, and git in it would run what its own config names."""
    paths = _names(repo, "diff", "--name-only", "-z", "--no-renames", "--no-ext-diff", "--ignore-submodules=all")
    if _has_head(repo):
        paths |= _names(repo, "diff", "--cached", "--name-only", "-z", "--no-renames", "--no-ext-diff")
    else:
        paths |= _names(repo, "ls-files", "-z", "--cached")
    return paths


_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def _unquote_c(s: str) -> str:
    """Undo git's C-style path quoting (``"b/a\\"b.md"`` → ``b/a"b.md``).
    Octal escapes are raw UTF-8 bytes, so decode the byte string at the end."""
    out = bytearray()
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            octal = s[i + 1 : i + 4]
            if len(octal) == 3 and all(c in "01234567" for c in octal):
                out.append(int(octal, 8))
                i += 4
                continue
            if nxt in _C_ESCAPES:
                out.append(_C_ESCAPES[nxt])
                i += 2
                continue
        out += ch.encode("utf-8")
        i += 1
    return out.decode("utf-8", errors="replace")


def _header_path(line: str) -> str:
    """The path in a ``+++ `` / ``--- `` diff header. git appends a tab when the
    path contains a space, and C-quotes a path with special characters (a
    double quote, a backslash, control characters) even with core.quotepath
    off."""
    s = line[4:]
    if s.endswith("\t"):
        s = s[:-1]
    if len(s) >= 2 and s.startswith('"') and s.endswith('"'):
        s = _unquote_c(s[1:-1])
    return s


def _parse_changed_lines(diff_text: str, want_rel: str | None) -> tuple[list[tuple[int, str]], list[str]]:
    result: list[tuple[int, str]] = []
    removed: list[str] = []
    lineno = 0
    in_hunk = False
    in_wanted_file = want_rel is None
    # split("\n"), not splitlines(): a form feed or U+2028 inside a markdown
    # line must not split it into two diff lines.
    for ln in diff_text.split("\n"):
        if ln.startswith("diff --git "):
            # Start of a new file's diff entry: reset header-parsing state so a
            # multi-file diff (e.g. a rename pair) doesn't leak the previous
            # file's "+++ " match or hunk state into this one.
            in_hunk = False
            if want_rel is not None:
                in_wanted_file = False
            continue
        if not in_hunk and ln.startswith("+++ "):
            if want_rel is not None:
                in_wanted_file = _header_path(ln) == f"b/{want_rel}"
            continue
        m = _HUNK.match(ln)
        if m:
            lineno = int(m.group(1))
            in_hunk = True
            continue
        if not in_hunk or not in_wanted_file:
            continue  # file header lines (---/+++) precede the first hunk
        if ln.startswith("+"):
            result.append((lineno, ln[1:]))
            lineno += 1
        elif ln.startswith("-"):
            removed.append(ln[1:])
    return result, removed


def tracked_files(repo: Path) -> list[str]:
    out = git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").stdout
    return sorted({p for p in out.split("\0") if p})


# ----- history, for `scoutctl kb delta` (#453) -----------------------------------------


def git_bytes(repo: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[bytes]:
    """``git`` with raw bytes out: history holds files that aren't UTF-8."""
    return subprocess.run(["git", *_SAFE_C, *args], cwd=repo, check=check, capture_output=True)


def _text(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class Change:
    """One changed path of a commit: ``status`` is git's letter (A, M, D, R, T ...);
    ``old_path`` is the source of a rename, else None."""

    status: str
    path: str
    old_path: str | None = None


@dataclass(frozen=True)
class LogCommit:
    sha: str
    parent: str | None  # the first parent; None for a root commit
    author: str
    subject: str
    date: str = ""  # the committer date, ISO 8601 with its offset


def resolve_commit(repo: Path, rev: str) -> str | None:
    """The commit ``rev`` names, or None (an option-like ``rev`` never reaches git as an option)."""
    if not rev or rev.startswith("-"):
        return None
    proc = git_bytes(repo, "rev-parse", "--verify", "-q", "--end-of-options", f"{rev}^{{commit}}")
    sha = _text(proc.stdout).strip()
    return sha if proc.returncode == 0 and sha else None


def log_commits(
    repo: Path, *, since_sha: str | None = None, since_date: str | None = None, max_count: int | None = None
) -> list[LogCommit]:
    """Commits reachable from HEAD, newest first: those after ``since_sha``
    (``since_sha..HEAD``), or those since ``since_date`` (``git log --since``),
    at most ``max_count`` of them when given. Empty when HEAD doesn't exist."""
    if not _has_head(repo):
        return []
    args = ["log", "-z", "--format=%H%x1f%P%x1f%an%x1f%cI%x1f%s"]
    if max_count is not None:
        args.append(f"--max-count={max_count}")
    if since_date is not None:
        args += [f"--since={since_date}", "HEAD"]
    else:
        args.append(f"{since_sha}..HEAD")
    proc = git_bytes(repo, *args, check=True)
    commits: list[LogCommit] = []
    for record in _text(proc.stdout).split("\0"):
        record = record.lstrip("\n")
        if not record:
            continue
        sha, parents, author, date, subject = [*record.split("\x1f", 4), "", "", "", ""][:5]
        first = parents.split()[0] if parents.split() else None
        commits.append(LogCommit(sha=sha, parent=first, author=author, subject=subject, date=date))
    return commits


def _tree_range(commit: LogCommit) -> list[str]:
    """``diff-tree`` arguments for a commit against its first parent (a merge
    shows what it brought into the first-parent line; a root, everything)."""
    return [commit.parent, commit.sha] if commit.parent else ["--root", commit.sha]


def commit_changes(repo: Path, commit: LogCommit) -> list[Change]:
    """The paths ``commit`` changed against its first parent, renames detected.

    Paths are relative to ``repo`` (``--relative``): a vault that is a folder
    of a bigger repository sees only its own paths."""
    proc = git_bytes(
        repo,
        "diff-tree",
        "-r",
        "-z",
        "-M",
        "--name-status",
        "--no-commit-id",
        "--relative",
        *_tree_range(commit),
        check=True,
    )
    parts = [p for p in _text(proc.stdout).split("\0") if p]
    changes: list[Change] = []
    i = 0
    while i < len(parts):
        status = parts[i][:1]
        if status in ("R", "C") and i + 2 < len(parts):
            changes.append(Change(status, parts[i + 2], parts[i + 1] if status == "R" else None))
            i += 3
        elif i + 1 < len(parts):
            changes.append(Change(status, parts[i + 1]))
            i += 2
        else:
            break
    return changes


def changed_blobs(repo: Path, commit: LogCommit) -> list[tuple[tuple[str, str], set[str]]]:
    """For each file ``commit`` changed against its first parent: git's hashes of it before and after (zeros for none),
    and its path, both of them for a rename."""
    proc = git_bytes(
        repo, "diff-tree", "-r", "-z", "-M", "--raw", "--no-abbrev", "--no-commit-id", "--relative",
        *_tree_range(commit), check=True,
    )  # fmt: skip
    out: list[tuple[tuple[str, str], set[str]]] = []
    for part in _text(proc.stdout).split("\0"):
        if part.startswith(":") and (row := part.split(" ")) and len(row) == 5:
            out.append(((row[2], row[3]), set()))
        elif part and out:
            out[-1][1].add(part)
    return out


def commit_diff(repo: Path, commit: LogCommit, paths: Sequence[str]) -> str:
    """``commit``'s unified diff against its first parent, limited to ``paths``
    (binary files as git summarises them; bad UTF-8 replaced). No paths, no diff."""
    if not paths:
        return ""
    proc = git_bytes(
        repo,
        "diff-tree",
        "-p",
        "-M",
        "--no-color",
        "--no-commit-id",
        "--relative",
        *_tree_range(commit),
        "--",
        *(f":(literal){p}" for p in paths),
        check=True,
    )
    return _text(proc.stdout)


class BlobUnreadable(Exception):
    """A path exists at a revision but its content couldn't be read."""


def blob_head(repo: Path, rev: str, rel: str, limit: int) -> bytes | None:
    """The first ``limit`` bytes of ``rel`` at ``rev`` (only those are read), or
    None when it isn't there. ``BlobUnreadable`` when it is there and reading fails."""
    spec = f"{rev}:./{rel}"
    if git_bytes(repo, "cat-file", "-e", spec).returncode != 0:
        return None
    try:
        proc = subprocess.Popen(
            ["git", "cat-file", "blob", spec], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
    except OSError as e:
        raise BlobUnreadable(rel) from e
    assert proc.stdout is not None
    try:
        data = proc.stdout.read(limit)
    finally:
        proc.stdout.close()
    if len(data) < limit:
        if proc.wait() != 0:
            raise BlobUnreadable(rel)
    else:  # the head is all we need
        proc.kill()
        proc.wait()
    return data


class BlobHeads:
    """:func:`blob_head` over one ``git cat-file --batch`` process, for a caller that reads many.

    ``blob_head`` starts two git processes per read; ``kb delta`` reads a head for
    every note each commit touched, and over a busy two days that was hundreds of
    processes and most of a minute (the MCP ``changes`` verb timed out on it).
    Same answers: None when the path isn't there, ``BlobUnreadable`` when it is
    there but isn't a readable blob. A path git's batch input can't carry (a
    newline) falls back to :func:`blob_head`. Close it, or use it as a context manager.
    """

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self._proc: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> BlobHeads:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _start(self) -> subprocess.Popen[bytes]:
        if self._proc is None:
            self._proc = subprocess.Popen(
                ["git", "-c", "core.quotepath=false", "cat-file", "--batch"],
                cwd=self.repo,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        return self._proc

    def head(self, rev: str, rel: str, limit: int) -> bytes | None:
        if "\n" in rel or "\r" in rel:
            return blob_head(self.repo, rev, rel, limit)
        try:
            proc = self._start()
        except OSError as e:
            raise BlobUnreadable(rel) from e
        assert proc.stdin is not None and proc.stdout is not None
        try:
            proc.stdin.write(f"{rev}:./{rel}\n".encode())
            proc.stdin.flush()
            header = proc.stdout.readline()
        except OSError as e:
            self._fail()
            raise BlobUnreadable(rel) from e
        fields = header.split()
        if len(fields) == 2 and fields[1] in (b"missing", b"ambiguous"):
            return None
        if len(fields) != 3 or not fields[2].isdigit():  # the process died or answered something else
            self._fail()
            raise BlobUnreadable(rel)
        size = int(fields[2])
        data = proc.stdout.read(min(size, limit))
        rest = size - len(data)
        while rest > 0:  # the head is all we need, but the batch stream must be drained to stay in step
            chunk = proc.stdout.read(min(rest, 1 << 16))
            if not chunk:
                break
            rest -= len(chunk)
        if rest or proc.stdout.read(1) != b"\n":
            self._fail()
            raise BlobUnreadable(rel)
        if fields[1] != b"blob":  # a tree or a submodule commit at that path: there, but not a file
            raise BlobUnreadable(rel)
        return data

    def _fail(self) -> None:
        """Drop a process that is out of step; the next read starts a fresh one."""
        proc, self._proc = self._proc, None
        if proc is not None:
            proc.kill()
            proc.wait()

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        assert proc.stdin is not None
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def shallow_boundaries(repo: Path) -> frozenset[str]:
    """Commits whose parents a shallow clone cut off (empty in a full clone)."""
    proc = git_bytes(repo, "rev-parse", "--path-format=absolute", "--git-path", "shallow")
    if proc.returncode != 0:
        return frozenset()
    try:
        text = Path(_text(proc.stdout).strip()).read_text(encoding="ascii", errors="replace")
    except OSError:
        return frozenset()
    return frozenset(line.strip() for line in text.splitlines() if line.strip())


def recorded_parent(repo: Path, sha: str) -> str | None:
    """The first parent written in ``sha``'s commit object when that parent's
    tree is present locally (a shallow boundary hides it from ``git log``), else None."""
    proc = git_bytes(repo, "cat-file", "commit", sha)
    if proc.returncode != 0:
        return None
    for line in _text(proc.stdout).split("\n"):
        if not line:
            break  # end of the header
        if line.startswith("parent "):
            parent = line.split()[1]
            ok = git_bytes(repo, "cat-file", "-e", f"{parent}^{{tree}}").returncode == 0
            return parent if ok else None
    return None
