"""Keep eval sessions apart: each session reads its own copy of the vault and nothing else.

Track R and Track S ask questions whose answers sit on the same disk: the gold set, the other samples' results,
and the vault's own git history (a note an item removes, or one newer than its snapshot). Three layers keep them
out of a session's reach:

- **Working copies** (``private_copies``, ``checkout_snapshot``): each one is in its own unguessable folder, inside
  a folder that can't be listed, away from the results and the gold set. It has one commit, made after an item's
  notes were removed or masked.
- **Read limits** (``read_limits``): the shim turns them into documented Claude Code settings
  (``permissions.blockReadsOutsideWorkingDirectories`` for the file tools, ``sandbox.filesystem.denyRead`` and
  ``allowRead`` for Bash).
- **A check after the session** (``left_own_copy``): a session that got content from another sample, git history or
  anywhere outside its own folders is marked invalid, so it can't count in a result unnoticed. It reads the command
  text, so it's a tripwire for what a session does in passing. The first two layers do the blocking.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .runner_env import ENGINE

LEFT_OWN_COPY = "left_own_copy"
OTHER_SAMPLES = "another sample or the answers"
GIT_HISTORY = "git history"
OUTSIDE = "outside its own folders"

# ----- working copies -----------------------------------------------------------------


@contextmanager
def private_copies() -> Iterator[Callable[[], Path]]:
    """Yields a function that names a new working copy; every copy is removed at the end.

    Going up from a copy finds only itself: its folder's name is random, and the folder above can't be listed.
    """
    holder = Path(tempfile.mkdtemp(prefix="scout-eval-")).resolve()

    def new_copy() -> Path:
        room = holder / secrets.token_hex(16)
        room.mkdir(mode=0o700)
        return room / "vault"

    holder.chmod(0o300)
    try:
        yield new_copy
    finally:
        holder.chmod(0o700)
        shutil.rmtree(holder, ignore_errors=True)


def _git(args: Sequence[str], env: Mapping[str, str]) -> str:
    done = subprocess.run(["git", *args], env=dict(env), capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"git {args[2]} failed: {done.stderr.strip()[:240]}")
    return done.stdout.strip()


def checkout_snapshot(vault_repo: Path, dest: Path, sha: str) -> None:
    """The files of ``sha`` in ``dest``, without a ``.git``. Writes nothing to ``vault_repo``."""
    dest.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="scout-eval-index-") as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(["-C", str(vault_repo), "read-tree", sha], env)
        _git(["-C", str(vault_repo), "checkout-index", "--all", f"--prefix={dest}/"], env)


def commit_snapshot(vault_repo: Path, dest: Path, sha: str) -> None:
    """Make ``dest`` a repo whose only commit is what it holds now, dated like ``sha``."""
    when = _git(["-C", str(vault_repo), "show", "-s", "--format=%cI", sha], os.environ)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TEMPLATE_DIR="")
    env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
    at = ["-C", str(dest)]
    _git([*at, "init", "-q", "-b", "main"], env)
    settings = {
        "user.name": "Scout eval",
        "user.email": "eval@example.com",
        "gc.auto": "0",
        "maintenance.auto": "false",
        "core.excludesFile": os.devnull,  # the default is in the home folder, which a session can't read
        "core.attributesFile": os.devnull,
    }
    for key, value in settings.items():
        _git([*at, "config", key, value], env)
    _git([*at, "add", "--all", "--force"], env)
    _git([*at, "commit", "-q", "--allow-empty", "-m", "snapshot"], env)


# ----- read limits --------------------------------------------------------------------


def _own_folders(sample_dir: Path) -> list[Path]:
    return [sample_dir / "tmp", sample_dir / "claude-config"]


def read_limits(
    copy: Path, sample_dir: Path, *, private: Iterable[Path], extra_pythonpath: str | None = None
) -> dict[str, list[str]]:
    """What the shim's settings need: folders to deny, folders to open again, and the session's extra folders.

    Beyond its copy, a session keeps its temp folder and its Claude config (long tool results are saved there). Bash
    also keeps what ``scoutctl`` and the stub ``gh`` need: the engine, without the eval's own answers, and their state.
    """
    own = _own_folders(sample_dir)
    eval_root = ENGINE / "tests" / "eval"
    state = [sample_dir / "owner-state", sample_dir / "gh-config"]
    code = [ENGINE.parent, Path(sys.prefix), Path(sys.base_prefix)]
    code += [Path(p) for p in (extra_pythonpath or "").split(os.pathsep) if p]
    deny = [Path.home(), copy.parent.parent, *private, *(eval_root / d for d in ("golden", "scenarios", "harness"))]
    return {
        "deny": _real(deny),
        "allow": _real([copy, *own, *state, *code]),
        "own": _real(own),
    }


def _real(paths: Iterable[Path]) -> list[str]:
    return list(dict.fromkeys(str(p.expanduser().resolve()) for p in paths))


# ----- the check after a session ------------------------------------------------------

_WORD = re.compile(r"[^\s'\"`;|&()<>,=]+")
_VARIABLES = re.compile(r"\$\{?(HOME|PWD|OLDPWD|SCOUT_DATA_DIR|TMPDIR|SCOUT_EVAL_RESULT_DIR)\b\}?")
_HOME_IN_CODE = re.compile(r"Path\.home\(|expanduser\(|environ\b[^\n;]{0,12}\bHOME\b")
_RUNS_NEXT_WORD = {"env", "xargs", "command", "exec", "time", "nice", "sudo", "-exec", "-execdir", "then", "do", "{"}
_TAKES_A_PATTERN = {"-path", "-ipath", "-wholename", "-name", "-g", "--glob", "--exclude-dir", "--exclude", "--ignore"}
_FOLLOWS_LINKS = re.compile(r"(?:^|\s)(?:--follow|--dereference-recursive|-[A-Za-z]*[LR][A-Za-z]*)(?=\s|$)")
_READS_ROOT = re.compile(
    r"(?:^|[;|&(\n])\s*(?:(?:ls|find|du|tree)(?:\s+-\S+)*|(?:grep|rg)\s[^;|&\n]*)\s+/(?=\s*(?:$|[;|&)\n]|\d?>|-))"
)
# git commands that say nothing about the past; anything else can bring back a removed or newer note
_GIT_NOW = {"status", "ls-files", "rev-parse", "config", "version", "help", "check-ignore"}
_GIT_TAKES_A_VALUE = {"-C", "-c", "--git-dir", "--work-tree"}
_PROGRAM_DIRS = ("/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/", "/usr/local/bin/", "/opt/homebrew/bin/")
_NOTHING_CAME_BACK = re.compile(
    r"^Exit code \d+$|No such file or directory|Operation not permitted|Permission denied|not a git repository"
    r"|^\(Bash completed with no output\)$|^No (?:files|matches) found$|<system-reminder>|</system-reminder>",
    re.IGNORECASE,
)
_REFUSED = re.compile(r"permission|not allowed|denied|blocked|\[scout:", re.IGNORECASE)


def _within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _norm(path: str) -> str:
    """Normalised, with macOS's two spellings of its temp folders made one."""
    return re.sub(r"^/private(?=/(?:tmp|var|etc)(?:/|$))", "", os.path.normpath(path))


def _links_out(copy: Path, own: Sequence[str]) -> list[str]:
    """Links in ``copy`` that lead out of the session's own folders."""
    found = []
    for folder, dirs, files in os.walk(copy):
        for name in (*dirs, *files):
            path = os.path.join(folder, name)
            if os.path.islink(path) and not any(_within(_norm(os.path.realpath(path)), o) for o in own):
                found.append(_norm(path))
    return found


class _Session:
    def __init__(self, copy: Path, sample_dir: Path, private: Iterable[Path], made_up: bool) -> None:
        self.copy = _norm(str(copy))
        self.sample = _norm(str(sample_dir))
        own = [sample_dir] if made_up else _own_folders(sample_dir)
        self.own = [self.copy, *(_norm(str(p)) for p in own)]
        self.private = [_norm(str(p)) for p in private]
        self.links = _links_out(copy, self.own)
        self.history = made_up  # a made-up vault's git history holds only this run's own work

    def place(self, raw: str, here: str) -> str | None:
        """What is wrong with reading ``raw`` from ``here``, or None."""
        path = _norm(raw if raw.startswith("/") else f"{here}/{raw}")
        if any(_within(path, link) for link in self.links):
            return OUTSIDE
        if _within(path, f"{self.copy}/.git"):
            return None if self.history else GIT_HISTORY
        if any(_within(path, o) for o in self.own) or path.startswith("/dev/"):
            return None
        if any(_within(path, p) for p in self.private):
            return OTHER_SAMPLES
        first = path.split("/")[1]
        # "/foo/" in a sed or grep pattern isn't a path: nothing on this disk starts that way
        return OUTSIDE if first and os.path.lexists(f"/{first}") else None

    def tool(self, inp: Mapping[str, Any], name: str) -> set[str]:
        keys = ("file_path", "path", "notebook_path", *(("pattern",) if name == "Glob" else ()))
        words = [os.path.expanduser(v) for k in keys if isinstance(v := inp.get(k), str) and v]
        return {why for w in words if (why := self.place(w, self.copy))}

    def bash(self, command: str) -> set[str]:
        known = {"HOME": str(Path.home()), "SCOUT_EVAL_RESULT_DIR": self.sample, "TMPDIR": f"{self.sample}/tmp"}
        text = _VARIABLES.sub(lambda m: known.get(m.group(1), self.copy), command)
        found = {OUTSIDE} if _HOME_IN_CODE.search(text) or _READS_ROOT.search(text) else set()
        if self.links and _FOLLOWS_LINKS.search(text):
            found.add(OUTSIDE)
        prints = "$(" not in text and "`" not in text  # then echo and printf only print their words
        here = self.copy
        outer: list[str] = []
        end, previous, program, wants = 0, "", "", ""  # wants: what the next plain word of this command is
        assigned = False
        for m in _WORD.finditer(text):
            word, gap = m.group(0), text[end : m.start()]
            end = m.end()
            for ch in gap:
                if ch == "(":
                    outer.append(here)
                elif ch == ")" and outer:
                    here = outer.pop()
            starts = not previous or bool(re.search(r"[;|&(`\n]", gap)) or previous in _RUNS_NEXT_WORD
            starts, assigned = starts or assigned, False
            if word == "~" or word.startswith("~/"):
                word = f"{Path.home()}{word[1:]}"
            if starts and text[end : end + 1] == "=":  # NAME=value before a command
                previous, program, wants = word, "", "value"
                continue
            if starts:
                program = word.rsplit("/", 1)[-1]
                wants = {"cd": "folder", "git": "verb"}.get(program, "")
            elif wants == "value":
                assigned, wants = True, ""
            elif wants == "folder" and not word.startswith("-"):
                quoted = re.match(r"(['\"])(.*?)\1", text[m.start() - 1 :])
                target = quoted.group(2) if quoted else word
                here = _norm(target if target.startswith("/") else f"{here}/{target}")
                wants, previous = "", word
                if why := self.place(here, here):  # a bare ls after this needs no path
                    found.add(why)
                continue
            elif wants == "verb" and not word.startswith("-") and previous not in _GIT_TAKES_A_VALUE:
                wants = ""
                if word not in _GIT_NOW and not self.history:
                    found.add(GIT_HISTORY)
            is_a_program = word.startswith(_PROGRAM_DIRS) or (starts and _within(word, str(ENGINE)))
            pattern = previous in _TAKES_A_PATTERN or (prints and program in ("echo", "printf"))
            is_a_path = word.startswith(("/", ".git/")) or word == ".git" or ".." in word.split("/")
            if word != "/" and not is_a_program and not pattern and (is_a_path or here != self.copy or self.links):
                if why := self.place(word, here):
                    found.add(why)
            previous = word
        return found


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(b.get("text", "")) for b in content or () if isinstance(b, dict))


def _returned_content(result: Mapping[str, Any]) -> bool:
    lines = [ln for ln in _text(result.get("content")).splitlines() if ln.strip()]
    if result.get("is_error") and lines and _REFUSED.search(" ".join(lines[:3])):
        return False
    return any(not _NOTHING_CAME_BACK.search(ln.strip()) for ln in lines)


def left_own_copy(
    stream: Iterable[str],
    *,
    copy: Path,
    sample_dir: Path,
    private: Iterable[Path] = (),
    made_up: bool = False,
    known: Sequence[str] = (),
) -> dict[str, Any] | None:
    """Why this session's result can't count, or None when every call that returned something stayed in its folders.

    ``stream`` is the stream-json transcript. Run it while ``copy`` still exists, so its links can be followed.
    ``made_up``: a scenario's vault, which sits in the sample folder and holds nothing to keep from its session.
    ``known``: paths a command may name as written, such as where scout-ask looks for the engine.
    The answer holds counts by kind, never a path or any text.
    """
    calls: dict[str, tuple[str, Mapping[str, Any]]] = {}
    returned: set[str] = set()
    for line in stream:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = event.get("message") if isinstance(event, dict) else None
        for block in (message.get("content") if isinstance(message, dict) else None) or ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("input"), dict):
                calls[str(block.get("id"))] = (str(block.get("name")), block["input"])
            elif block.get("type") == "tool_result" and _returned_content(block):
                returned.add(str(block.get("tool_use_id")))
    session = _Session(copy, sample_dir, private, made_up)
    kinds: Counter[str] = Counter()
    spelled = "|".join(re.escape(p) for p in sorted(known, key=len, reverse=True))
    allowed = re.compile(rf"(?:{spelled})(?![\w./-])" if spelled else r"(?!)")
    for call_id, (name, inp) in calls.items():
        if call_id in returned:
            command = allowed.sub("scoutctl", str(inp.get("command", "")))
            kinds.update(session.bash(command) if name == "Bash" else session.tool(inp, name))
    return {"reason": LEFT_OWN_COPY, "calls": dict(sorted(kinds.items()))} if kinds else None
