"""The Letta store: the folder store, inside the git repository a Letta agent keeps its memory in (MemFS).

::

    <repo>/scout/MEMORY.md               what this is, for the agent
    <repo>/scout/notes/MEMORY.md         an index: one line per note, with the vault path it comes from
    <repo>/scout/notes/<title>-<id>.md   a note: where it is from, its properties, then its own words
    <repo>/scout/entities/…              as in the folder store, with an index too

**The layout is the one Letta checks.** Its commit hook wants exactly ``name`` and ``description`` in each file's
frontmatter, a ``MEMORY.md`` with no frontmatter in each folder, and folders at most two deep. A note's own
frontmatter therefore moves into a code block above its text. An agent on Letta's older layout (``system/``) takes
the same files, because its hook looks only at ``system/`` and ``reference/``. Nothing of the agent's is edited, its
own indexes included: Letta lists a folder that has a ``MEMORY.md`` by itself.

**Every change is a commit of its own**, holding only ``scout/``. Letta pushes and pulls a repository only while it is
clean, so files left uncommitted would stop the agent's own sync. What the agent has staged or changed stays as it is.

**The repository is the agent's, so nothing it configured is run.** Its hooks, filters, signing program and file
monitor are off for each git command here, and the commit is made from Scout's own bytes with ``git fast-import``,
which runs none of them.

**A commit is kept for good.** A note that leaves is deleted from the files, not from the history, and a repository
with a remote is one whose text goes to another computer. ``bind`` therefore needs ``--hosted`` for one with a remote,
and a sync refuses when a remote turned up since.
"""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from collections.abc import Collection, Sequence
from pathlib import Path

from scout.kb.frontmatter import frontmatter_block
from scout.memory_stores.folder import ROOT, FolderStore, _slug, _yaml
from scout.memory_stores.record import MemoryRecord
from scout.memory_stores.store import Binding, Capabilities, StoreError, StoreWrite
from scout.repo_sync import git

INDEX = "MEMORY.md"
_BUSY = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "index.lock")
_PLAIN = ("HEAD", "config", "index", "objects", "refs")  # in .git: a link at one of them leads out of the repository
_CONFIG = {
    "core.hooksPath": os.devnull,
    "core.fsmonitor": "false",
    "core.autocrlf": "false",
    "core.quotePath": "false",
    "commit.gpgSign": "false",
    "gc.auto": "0",
    "maintenance.auto": "false",
}
_ELSEWHERE = r"^(remote\..*\.(push)?url|letta\.memoryRepository\.url)$"  # settings that name another computer
_MESSAGE = "memory(scout): sync the owner's notes\n\nScout copied these from the owner's vault. Sources: each file.\n"


def _env() -> dict[str, str]:
    env = {
        "GIT_ALLOW_PROTOCOL": "none",  # a git too old for GIT_NO_LAZY_FETCH runs a remote's ext:: command to fetch
        "GIT_CONFIG_COUNT": str(len(_CONFIG)),
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    for n, (key, value) in enumerate(_CONFIG.items()):
        env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"] = key, value
    return env


def _head_lines(record: MemoryRecord) -> list[str]:
    lines = [
        f"From the owner's Scout vault: `{record.path}`",
        f"Scout id {record.scout_id}, version {record.version}, copied as it was on {record.recorded_at}",
    ]
    for source in record.sources:
        if source.kind == "note":
            lines.append(f"Cites the note `{source.path}` (here, the file ending in {_short(source.ref)}.md)")
    return lines


def _short(scout_id: str) -> str:
    return scout_id[-8:].lower()


def _fence(text: str) -> str:
    """A run of backticks longer than any in ``text``."""
    longest = run = 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    return "`" * max(3, longest + 1)


class LettaStore(FolderStore):
    """:class:`~scout.memory_stores.store.MemoryStore` over ``<repo>/scout/``, committed."""

    capabilities = Capabilities(facts=False, keeps_history=True)
    guide = INDEX

    # ----- whose folder it is ---------------------------------------------------------------------

    def check(self, binding: Binding, mark: str) -> None:
        super().check(binding, mark)
        self._check_repo()
        if not binding.hosted and (where := self.remotes()):
            raise StoreError(
                "store_hosted",
                f"refused: {self.folder} has a git remote ({', '.join(where)}), so its agent may send your notes to "
                f"another computer. If that is what you want: scoutctl memory bind {binding.name} --delegate "
                f"{binding.delegate} --folder {self.folder} --letta --hosted (add --replace if it is bound already)",
            )

    def _check_repo(self) -> None:
        """Refuse anything but a plain repository of the folder's own, on a branch and with nothing half done."""
        dot = self.folder / ".git"
        try:
            whole = stat.S_ISDIR(dot.lstat().st_mode) and not os.path.lexists(dot / "commondir")
            linked = [n for n in _PLAIN if (dot / n).is_symlink()]
        except OSError:
            whole, linked = False, []
        if not whole or linked:
            raise StoreError(
                "not_a_repository",
                f"refused: {self.folder} isn't the top of a plain git repository. For a Letta agent, give its memory "
                "folder ($MEMORY_DIR)",
            )
        if busy := next((n for n in _BUSY if os.path.lexists(dot / n)), None):
            raise StoreError(
                "store_busy",
                f"refused: a git command is unfinished in {self.folder} ({busy}). Try again once it is done",
            )
        if self._git("rev-parse", "-q", "--verify", "HEAD^{commit}", check=False) is None:
            raise StoreError("not_a_repository", f"refused: {self.folder} has no commit yet")
        self._branch()

    def _branch(self) -> str:
        ref = (self._git("symbolic-ref", "-q", "HEAD", check=False) or "").strip()
        if not ref.startswith("refs/heads/"):
            raise StoreError("store_busy", f"refused: {self.folder} isn't on a branch")
        return ref

    def remotes(self) -> list[str]:
        """The names of the places git, or Letta's backup setting, would send this repository. Never the addresses:
        one can hold a password."""
        said = self._git("config", "-z", "--name-only", "--get-regexp", _ELSEWHERE,
                         check=False) or ""  # fmt: skip
        names = {k.split(".", 1)[1].rsplit(".", 1)[0] for k in said.split("\0") if k.startswith("remote.")}
        if "letta.memoryRepository.url" in said.split("\0"):
            names.add("Letta's backup repository")
        return sorted("".join(ch if ch.isprintable() else "?" for ch in n) for n in names)

    # ----- records --------------------------------------------------------------------------------

    def from_record(self, record: MemoryRecord) -> StoreWrite:
        if record.kind == "note":
            place, body = "notes", _properties_first(record)
        elif record.kind == "entity":
            place, body = "entities", record.text + "\n"
        else:
            raise StoreError("not_carried", f"the Letta store keeps no {record.kind} records")
        what = record.entity_type.replace("_", " ") or "entity" if record.kind == "entity" else "note"
        head = f"---\nname: {_yaml(record.title or record.path)}\n"
        head += f"description: {_yaml(f'Scout {what}: {record.path}')}\n---\n\n"
        text = head + "  \n".join(_head_lines(record)) + "\n\n" + body
        return _write(f"{place}/{_slug(record.title)}-{_short(record.scout_id)}.md", text)

    def index(self, held: Sequence[tuple[MemoryRecord, StoreWrite]]) -> list[StoreWrite]:
        out = []
        for place, what in (("notes", "The owner's notes"), ("entities", "People, projects and so on in the notes")):
            lines = sorted(
                f"- `{write.ref.split('/')[1]}`: {_yaml(record.title)}, from `{record.path}`"
                for record, write in held
                if write.ref.startswith(f"{place}/")
            )
            out.append(_write(f"{place}/{INDEX}", "\n".join([f"# {what}", "", *lines, ""])))
        return out

    # ----- the commit -----------------------------------------------------------------------------

    def finish(self, refs: Collection[str]) -> None:
        """Commit ``scout/`` as it now is: ``refs`` and Scout's own files as they are on disk, and out with whatever
        is committed there and isn't on disk any more. No commit when that changes nothing."""
        branch, head = self._branch(), (self._git("rev-parse", "HEAD") or "").strip()
        committed = self._tree(head)
        ours = {f"{ROOT}/{ref}": self._read(ref) for ref in {*refs, *self.own_files()}}
        put = {p: d for p, d in ours.items() if d is not None and _blob(d, len(head)) != committed.get(p)}
        gone = [
            p
            for p in committed
            if "\ufffd" not in p and ours.get(p) is None and self.digest(p.removeprefix(f"{ROOT}/")) is None
        ]  # a name that isn't text is never one of Scout's
        if put or gone:
            self._commit(branch, head, put, gone)
        # The agent's index still has the old ones: bring over these paths and leave its other entries alone.
        now = self._tree("HEAD")
        lines = [f"100644 {now[p]}\t{p}\0" for p in ours if p in now]
        lines += [f"0 {'0' * len(head)}\t{p}\0" for p in gone]
        staged = self._git("ls-files", "-s", "-z", "--", f"{ROOT}/") or ""
        have = {e.split("\t", 1)[1]: e.split(" ")[1] for e in staged.split("\0") if e}
        if any(have.get(p) != now[p] for p in ours if p in now) or any(p in have for p in gone):
            self._stage("".join(lines).encode("utf-8", "surrogateescape"))

    def _stage(self, lines: bytes) -> None:
        """Put ``lines`` in the agent's index. Writing it makes git read again each file changed as late as the index
        was, through the filters the agent configured. From an empty work tree it finds no file, so none is run. The
        index then keeps its old time, so the agent's own git still reads those files again: with a new time, an edit
        that left a file's size as it was would look committed."""
        index = self.folder / ".git" / "index"
        try:
            old = index.lstat().st_mtime_ns
        except FileNotFoundError:
            old = None
        with tempfile.TemporaryDirectory() as empty:
            self._git("update-index", "-z", "--index-info", feed=lines, work_tree=Path(empty))
        if old is not None:
            os.utime(index, ns=(old, old), follow_symlinks=False)

    def _tree(self, commit: str) -> dict[str, str]:
        """``path -> blob id`` of what ``commit`` holds in ``scout/``."""
        out = self._git("ls-tree", "-r", "-z", commit, "--", f"{ROOT}/") or ""
        return {e.split("\t", 1)[1]: e.split("\t", 1)[0].split(" ")[2] for e in out.split("\0") if e}

    def _commit(self, branch: str, head: str, put: dict[str, bytes], gone: list[str]) -> None:
        when = f"{int(_now())} +0000"
        message = _MESSAGE.encode()
        feed = [f"commit {branch}\ncommitter Scout <scout@localhost> {when}\ndata {len(message)}\n".encode(), message]
        feed.append(f"from {head}\n".encode())
        feed += [f"D {_quoted(p)}\n".encode() for p in sorted(gone)]  # deletes first: a file may give way to a folder
        for path, data in sorted(put.items()):
            feed += [f"M 100644 inline {_quoted(path)}\ndata {len(data)}\n".encode(), data, b"\n"]
        # Without --force it moves the branch only forward: one the agent committed to meanwhile is left as it is.
        self._git("fast-import", "--quiet", "--date-format=raw", feed=b"".join([*feed, b"\ndone\n"]))

    def _git(
        self, *args: str, feed: bytes | None = None, check: bool = True, work_tree: Path | None = None
    ) -> str | None:
        """Git's output, or None when ``check`` is off and it failed."""
        tree = work_tree or self.folder
        out = git(self.folder, "-C", str(tree), f"--git-dir={self.folder / '.git'}", f"--work-tree={tree}", *args,
                  env=_env(), input=feed, check=False)  # fmt: skip
        if out.returncode == 0:
            return out.stdout
        if check:
            raise StoreError(
                "store_git_failed", f"refused: git {args[0]} failed in {self.folder}: {out.stderr.strip()}"
            )
        return None


def _now() -> float:
    import time

    return time.time()


def _properties_first(record: MemoryRecord) -> str:
    """The note's frontmatter as a code block, then its text, both word for word."""
    lines = record.text.split("\n")
    block = frontmatter_block(lines)
    if block is None:
        return record.text
    end = next(i for i, line in enumerate(lines) if i and line.rstrip() == "---")
    said = "\n".join(lines[1:end])
    fence = _fence(said)
    return f"{fence}yaml\n{said}\n{fence}\n" + "\n".join(lines[end + 1 :])


def _write(ref: str, text: str) -> StoreWrite:
    data = text.encode("utf-8", "surrogateescape")
    return StoreWrite(ref, data, hashlib.sha256(data).hexdigest())


def _blob(data: bytes, width: int) -> str:
    """The id git gives ``data`` as a blob; ``width`` tells a sha1 repository (40) from a sha256 one (64)."""
    algorithm = hashlib.sha256 if width == 64 else hashlib.sha1
    return algorithm(b"blob %d\0" % len(data) + data).hexdigest()


def _quoted(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
