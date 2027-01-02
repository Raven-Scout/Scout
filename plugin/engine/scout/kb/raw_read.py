"""What counts as reading the KB around ``scoutctl kb`` (#453; hard-rule audit 2026-10, row 2).

One definition for three users: the ``kb-read-gate`` PreToolUse hook
(:mod:`scout.hooks.kb_read_gate`), which denies these calls in scheduled runs,
the ``kb-read-label`` PostToolUse hook (:mod:`scout.hooks.kb_read_label`),
which labels a Read of any path :func:`is_kb_note_path` accepts, and the eval
harness's ``privacy_hygiene`` check, which counts them. All three judge a path
with :data:`KB_PATH`, so ``knowledge-base.md`` (the KB's index) is KB for each.
Pure: it judges strings and does no I/O, so the eval's scoring layer can import
it.
"""

from __future__ import annotations

import fnmatch
import os
import posixpath
import re
import shlex
import unicodedata
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout.kb import shell_prefixes
from scout.kb.shell_syntax import REDIRECT_FD, REDIRECT_OPS, python_glob

if TYPE_CHECKING:
    from scout.kb.other_reads import OtherReads

KB_PATH = re.compile(r"(?:^|[\s'\"=:/<{,])(?:knowledge-base|knowledge_base|action-items/context)(?:/|\b|$)")
KB_DIRS = ("knowledge-base", "knowledge_base", "action-items/context")
_READ_COMMANDS = {
    "cat", "rg", "grep", "egrep", "fgrep", "ls", "find", "head", "tail", "less", "more", "sed", "awk", "gawk",
    "mawk", "wc", "tree", "bat", "nl", "strings", "stat", "du", "file", "cut", "sort", "uniq", "diff", "cmp",
    "comm", "od", "xxd", "hexdump", "tac", "rev", "paste", "column", "fold", "fmt", "pr", "zcat", "base64",
    "iconv", "jq", "yq", "view", "vi", "vim", "nano", "most", "pg", "ag", "ack", "fd", "ugrep",
    "ug", "ug+", "ugrep+", "fdfind", "ack-grep",  # aliases: _command_name reads them as ugrep, fd, ack
}  # fmt: skip
# More plain readers from the BSD and GNU text utilities: each prints what is in the files it is given (or their
# lines, shuffled, joined, side by side, converted). The readers that take files another way (copies, archives,
# sed's `r`, awk's `getline <`, perl, dd, source) are scout.kb.other_reads'.
_READ_COMMANDS |= {
    "join", "expand", "unexpand", "shuf", "tsort", "ptx", "nawk", "sdiff", "diff3", "lam", "ul", "vis", "hd",
    "base32", "basenc", "uuencode", "zless", "zmore", "zgrep", "zegrep", "zfgrep", "gzcat", "bzcat", "bzgrep",
    "bzless", "bzmore", "xzcat", "xzgrep", "xzless", "zstdcat", "lz4cat", "ed", "ex", "nvim", "textutil", "glow",
    "mdcat", "pandoc",
}  # fmt: skip
# Readers of what a compressed file holds, readers too. (`zgrep`, `xzegrep` and the like are grep with
# decompression on: _command_name reads them as grep, see _DECOMPRESSING.)
_DECOMPRESSING_READERS = {
    "zcat", "gzcat", "bzcat", "xzcat", "lzcat", "lz4cat", "zstdcat", "zless", "zmore", "bzless", "bzmore", "xzless",
    "xzmore", "zdiff", "zcmp", "bzdiff", "bzcmp", "xzdiff", "xzcmp",
}  # fmt: skip
_READ_COMMANDS |= _DECOMPRESSING_READERS
# What runs the word after it (scout.kb.shell_prefixes, the one table both run gates build theirs from):
# zsh's precommand modifiers, launchers, env, nohup, the shells and eval. `noglob grep -r TODO .` is
# `grep -r TODO .` to the shell; `-` is a stray flag to _strip.
_PREFIX_WORDS = set(shell_prefixes.ALL)
# Prefix flags that take a separate value (`xargs -n 1 wc`, `nice -n 10 cat`): the value is not the command.
_PREFIX_VALUE_FLAGS = {
    "xargs": {
        "-n",
        "-I",
        "-J",
        "-R",
        "-S",
        "-L",
        "-P",
        "-s",
        "-d",
        "-E",
        "-a",
        "--max-args",
        "--max-procs",
        "--delimiter",
    },  # -J, -R, -S: BSD's replstr, its count and size
    "parallel": {"-j", "-n", "-N", "-I", "--jobs"},
    "nice": {"-n"},
    "time": {"-o", "-f", "--output", "--format"},  # GNU time's `-o FILE`: FILE gets the timing, not the command
    "sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-U"},
    "env": {"-u", "-C", "-S", "-P", "--unset", "--chdir", "--split-string"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "gtimeout": {"-s", "-k", "--signal", "--kill-after"},
    "stdbuf": {"-i", "-o", "-e"},
    "gstdbuf": {"-i", "-o", "-e"},
    "exec": {"-a"},  # `exec -a NAME cmd`: NAME is the command's argv[0], not the command
    "caffeinate": {"-t", "-w"},
    "xcrun": {"--sdk", "-sdk", "--toolchain", "-toolchain"},
    "arch": {"-arch", "-e", "-d"},  # `arch -arm64 cmd` is a flag; `arch -arch arm64 cmd` takes one
    "sandbox-exec": {"-f", "-n", "-p", "-D"},  # `sandbox-exec -n no-network cmd`
    **dict.fromkeys(("sh", "bash", "zsh", "dash", "ksh"), {"-o", "-O", "+o", "+O"}),
}
# A positional the prefix takes before the command (`timeout 10 cat …`).
_PREFIX_POSITIONAL = {"timeout": 1, "gtimeout": 1}
# Shell keywords a command can follow inside a compound (`for …; do wc -c "$f"; done`, `if …; then cat x; fi`).
_KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "}", "done", "fi"}
_SEGMENTS = re.compile(r"&&|\|\||[;&|\n`]|\$\(|\(|\)")
_MESSAGE_ARG = re.compile(r"(\s(?:-m|--message|-F|--body|--title))(?:\s+|=)(\"(?:[^\"\\]|\\.)*\"|'[^']*')")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GIT_READ = re.compile(
    r"^(?:-C\s+\S+\s+)?(?:(?i:show|diff|grep|blame|annotate|cat-file)|(?i:log)\b.*\s(?:-p|--patch|-u)\b)"
)
# An input redirection from a KB path (`wc -c <knowledge-base/x.md`, `done < knowledge-base/list`,
# `$(<knowledge-base/x.md)`), not a here-document (`<<`), a here-string (`<<<`) or `<(…)`.
_KB_REDIRECT = re.compile(
    r"(?<![<\d])\d?<(?![<(&])\s*['\"]?[^\s;&|'\"]*(?:knowledge-base|knowledge_base|action-items/context)(?:/|\b|$)"
)
# A variable a command sets: `f=…`, `export f=…`, `local f=…`, `declare -x f=…`, `readonly f=…`.
_SETS = re.compile(
    r"(?:^|[\s;&|(`{])(?:(?:export|local|declare|typeset|readonly)\s+(?:-\w+\s+)*)?([A-Za-z_][A-Za-z0-9_]*)=([^;\n]*)"
)
_FOR = re.compile(r"(?:^|[\s;&|(`{])(?:for|select)\s+([A-Za-z_][A-Za-z0-9_]*)\s+in\s+([^;\n]*)")
_READ_VAR = re.compile(r"(?:^|[\s;&|(`{])(read|mapfile|readarray)\b([^;&|\n)]*)")
# The flags of `read` and `mapfile` that take a value: the value is not a variable name.
_READ_VALUE_FLAGS = {
    "read": {"-d", "-i", "-n", "-N", "-p", "-t", "-u"},
    "mapfile": {"-d", "-n", "-O", "-s", "-u", "-C", "-c"},
    "readarray": {"-d", "-n", "-O", "-s", "-u", "-C", "-c"},
}
# What puts KB paths in front of a later command: a KB path, or a `scoutctl kb` (or `scoutctl query`) command that
# prints paths.
# (`kb read` prints a note's labelled text: reading that through a pipe or a variable is fine.)
_KB_SOURCE = re.compile(
    r"(?:knowledge-base|knowledge_base|action-items/context)"
    r"|\b(?i:scoutctl)\s+kb\s+(?:files|search|resolve|name-lookup|delta|structure|query|related|traverse|path|paths|neighbors|via|backlinks|link-gaps|stat|rename|merge)\b"
    r"|\b(?i:scoutctl)\s+query\s+(?:search|related)\b"
)
# knowledge-base/ontology/schema.yaml and parser.py are tooling, not notes: reading them is fine.
ONTOLOGY_TOOLING = re.compile(r"(?:^|/)(?:knowledge-base|knowledge_base)/ontology/(?:schema\.ya?ml|parser\.py)$")
WHOLE_VAULT_GLOBS = {"*", "**", "**/*", "*.md", "**/*.md", "**/*.*"}
# The file formats the KB keeps facts in: notes, and the data files beside them (ontology entities,
# the CSV and JSON tables an ingestion writes). A file filter naming one of these does not keep a
# search rooted at the vault out of the KB (#541). Code (``*.py``, ``*.sh``) and logs do.
KB_FILE_EXTENSIONS = ("md", "markdown", "yaml", "yml", "csv", "tsv", "json", "txt", "html", "htm")
# ripgrep's ``-t`` names for those formats, and ``all``. ripgrep has no ``tsv`` type, and its ``csv``
# type is ``*.csv`` only, so ``rg -t tsv`` is an error and ``*.tsv`` is caught as a glob only.
_KB_RG_TYPES = {"all", "md", "markdown", "yaml", "csv", "json", "txt", "html"}


class _Stripped:
    """A segment's command words after its prefixes, and what the prefixes said."""

    def __init__(
        self, words: list[str], fed: bool, chdir: str | None, assignments: list[tuple[str, str]] | None = None
    ) -> None:
        self.words = words
        self.fed = fed  # `xargs`/`parallel` gives the command its arguments from stdin
        self.chdir = chdir  # `env -C <dir>` runs it in another folder
        self.assignments = assignments or []  # `F=x cmd`, `env F=x cmd`: what it puts in the command's environment


# Tools that run a command in an environment they set up: `uv run`, `poetry run`, `pipx run`, `conda run -n x`.
_RUNNERS = {"uv", "uvx", "poetry", "pipx", "pdm", "hatch", "rye", "conda", "mamba", "micromamba", "pixi", "pipenv"}
_RUNNER_VALUES = {"--with", "--python", "-p", "--project", "--directory", "--env-file", "--extra", "--group",
                  "--package", "--index", "--with-requirements", "--from", "-n", "--name", "--prefix", "--spec",
                  "-e", "--env", "--manifest-path"}  # fmt: skip


def _strip(words: list[str]) -> _Stripped:
    """``words`` without what runs before the command: prefix programs (``xargs``, ``sudo``,
    ``env X=1``, ``timeout -s KILL 10``) with their flags and values, assignments and shell
    keywords (``do``, ``then``, ``!``). ``command -v x`` runs nothing."""
    fed = False
    chdir: str | None = None
    assignments: list[tuple[str, str]] = []
    words = list(words)
    prefix: str | None = None
    pending = 0  # positionals the prefix still takes before the command (`timeout 10 …`)
    while words:
        word = words[0]
        base = _command_name(word)  # `/usr/bin/env`, `/usr/bin/xargs` are prefixes too
        if base in _RUNNERS and (base in ("uvx", "pipx") or (len(words) > 1 and _command_name(words[1]) == "run")):
            prefix = "runner"  # `uv run python3 …`, `poetry run x.py`, `uvx tool`: what runs is the next word
            words.pop(0)
            if words and _command_name(words[0]) == "run":
                words.pop(0)
            pending = 0
            continue
        if prefix == "runner" and not word.startswith("-") and re.search(r"\.py[w]?$", _unquoted(word)):
            words.insert(0, "python3")  # `uv run x.py`: python runs it
            break
        if base in shell_prefixes.MULTICALL and len(words) > 1:
            words.pop(0)  # `busybox xargs rg x`: the applet named next is what runs
            continue
        spelled = fold(_unquoted(word))
        if base in shell_prefixes.GNU and (spelled == base or "/" in word):
            base, spelled = shell_prefixes.GNU[base], shell_prefixes.GNU[base]  # `gnice` is nice
        if base in _PREFIX_WORDS and (spelled == base or "/" in word):
            if base == "command" and len(words) > 1 and words[1] in ("-v", "-V") and not _names_kb(" ".join(words[2:])):
                return _Stripped([], fed, chdir)  # a lookup: nothing runs (main denied one naming a KB path)
            word = base
            prefix = word
            fed = fed or word in ("xargs", "parallel")
            pending = _PREFIX_POSITIONAL.get(word, 0)
            words.pop(0)
        elif prefix == "env" and not word.startswith("-") and "=" in _unquoted(word)[1:]:
            # env sets any word with an `=` before its program (`env a.b=1 rg …`, `env é=1 rg …`), not only a
            # shell name's (review of #1036, round 20); one that starts with it is zsh's `=rg`, the program
            env_name, _eq, env_value = _unquoted(word).partition("=")
            assignments.append((env_name, env_value))
            words.pop(0)
        elif word.startswith("-") and prefix is not None:
            words.pop(0)
            flag, value = _prefix_option(prefix, word, words)
            if prefix == "env" and flag in ("-C", "--chdir"):
                chdir = value
            elif prefix == "env" and flag in ("-S", "--split-string") and value is not None:
                # `env -S 'cat x'` runs the words of its value, then the rest: judged as the command, as `sh -c` is.
                words = _split_words(value) + words
                prefix = None
        elif word.startswith("-"):
            words.pop(0)  # a stray flag with no prefix before it
        elif pending and prefix is not None:
            pending -= 1
            words.pop(0)
        elif word in ("always", "coproc"):
            words.pop(0)  # zsh's `} always { cmd }`, `coproc cmd`: the command follows
        elif word == "repeat" and len(words) > 1:
            del words[:2]  # zsh's `repeat N cmd`
        elif _ASSIGNMENT.match(word) or word in _KEYWORDS:
            if word not in _KEYWORDS:
                name, _eq, value = word.partition("=")
                assignments.append((name, value))
            words.pop(0)
        else:
            break
    return _Stripped(words, fed, chdir, assignments)


def _prefix_option(prefix: str, word: str, words: list[str]) -> tuple[str | None, str | None]:
    """The value-taking option ``word`` gives a prefix, and its value (taken off ``words`` when it is the next word),
    read getopt-style: ``-la x`` is ``-l`` then ``-a x``, ``-oL`` is ``-o L``, ``-Scat`` is ``-S cat``. A long or
    exact multi-letter option (``--chdir=x``, ``--sdk x``, ``-arch x``) is matched whole. ``(None, None)`` for a flag
    that takes nothing."""
    values = _RUNNER_VALUES if prefix == "runner" else _PREFIX_VALUE_FLAGS.get(prefix, set())  # `uv run --with x`
    if word.startswith("--") or word in values:
        flag, eq, attached = word.partition("=")
        if eq:
            return flag, attached
        if flag in values:
            return flag, words.pop(0) if words else None
        return None, None
    for j, ch in enumerate(word[1:], 1):
        if f"-{ch}" in values:
            attached = word[j + 1 :]
            return f"-{ch}", attached if attached else (words.pop(0) if words else None)
    return None, None


def _split_words(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _unquoted(text: str) -> str:
    """``text`` as the shell would join it: quotes and backslashes gone (``know"ledge-base"`` → ``knowledge-base``)."""
    return re.sub(r"[\"'\\]", "", text)


def _names_kb(text: str) -> bool:
    return bool(KB_PATH.search(" " + text) or KB_PATH.search(" " + _unquoted(text)))


# What a `$(…)` or backtick that runs a path-printing `scoutctl kb` command stands for: KB paths.
_KB_PATHS = "knowledge-base/__scoutctl_kb_paths__"


def _substitutions(command: str, *, bash: bool = False) -> list[tuple[int, int, bool]]:
    """The ``(start, end, odd)`` of each outermost ``$(…)`` and backtick substitution, ended where zsh ends it, or
    bash 3.2 (``bash``), as live_run finds it.
    ``odd``: its end can't be placed, so ``end`` is only past its opening and what follows is read on."""
    from scout.kb.live_run import _bash_close, _zsh_close  # live_run imports this module

    spans: list[tuple[int, int, bool]] = []
    i, n = 0, len(command)
    while i < n:
        opening = 2 if command.startswith("$(", i) else int(command[i] == "`")
        if not opening:
            i += 1
            continue
        close, odd = (_bash_close if bash else _zsh_close)(command, i + opening, ")" if opening == 2 else "`")
        end = i + opening if odd else min(close + 1, n)
        spans.append((i, end, odd))
        i = end
    return spans


def _with_kb_paths(command: str, *, bash: bool = False) -> str:
    """``command`` with each substitution that runs a path-printing ``scoutctl kb`` replaced by
    :data:`_KB_PATHS`, so ``cat $(scoutctl kb files)`` reads as ``cat <KB paths>``. One whose end can't be placed
    may run any ``scoutctl kb`` after it: the paths are put in and its own text stays."""
    out, last = [], 0
    for start, end, odd in _substitutions(command, bash=bash):
        body = command[start:] if odd else command[start:end]
        if _KB_SOURCE.search(body) and _SCOUTCTL_KB.search(body):
            out += [command[last:start], " ", _KB_PATHS, " "]
            last = end
    return "".join(out) + command[last:] if out else command


_SCOUTCTL_KB = re.compile(r"\b(?i:scoutctl)\s+(?:kb|query)\b")


def _kb_variables(command: str) -> set[str]:
    """The shell variables this command fills with a KB path or with what ``scoutctl kb`` prints:
    ``f=knowledge-base/x.md``, ``for f in knowledge-base/*``, ``for f in $(scoutctl kb files)``,
    ``… | while read f``, and any variable set from one of those (``D=$P/knowledge``)."""
    tainted: set[str] = set()
    sets = [(m.group(1), m.group(2)) for m in _SETS.finditer(command)]
    sets += [(m.group(1), m.group(2)) for m in _FOR.finditer(command)]
    if _KB_SOURCE.search(command):
        for m in _READ_VAR.finditer(command):
            tainted.update(_read_names(m.group(1), m.group(2).split()))
    while True:
        grown = {
            name
            for name, value in sets
            if name not in tainted
            and (_KB_SOURCE.search(value) or any(re.search(rf"\$\{{?{re.escape(t)}\b", value) for t in tainted))
        }
        if not grown:
            return tainted
        tainted |= grown


def _local_values(command: str) -> dict[str, str]:
    """Plain values the command itself assigns (``d=scripts; rg x $d``), for resolving a root."""
    out: dict[str, str] = {}
    for m in _SETS.finditer(command):
        value = m.group(2).split()[0] if m.group(2).split() else ""
        if value and not any(c in value for c in "$`();&|<>"):
            out[m.group(1)] = value.strip("\"'")
    return out


def _read_names(builtin: str, words: list[str]) -> set[str]:
    """The variables ``read -r f`` / ``mapfile -t lines`` fill: words that aren't flags or a flag's value."""
    names: set[str] = set()
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word in _READ_VALUE_FLAGS[builtin]:
            skip = True
        elif not word.startswith("-") and re.fullmatch(r"[A-Za-z_]\w*", word):
            names.add(word)
    return names


def _uses(text: str, names: set[str]) -> bool:
    return any(re.search(rf"\$\{{?{re.escape(n)}\b", text) for n in names)


# Reader flags that take a separate value: `head -n $n file` reads `file`, not `$n`.
_GREP_VALUES = {"-e", "-f", "-m", "-A", "-B", "-C", "-d", "-D", "--max-count", "--after-context",
                "--before-context", "--context", "--include", "--exclude", "--exclude-dir", "--exclude-from",
                "--label", "--binary-files", "--devices", "--directories", "--regexp", "--file"}  # fmt: skip
_RG_VALUES = {"-A", "-B", "-C", "-e", "-f", "-g", "-j", "-m", "-M", "-t", "-T", "-E", "-d", "-r",
              "--after-context", "--before-context", "--context", "--regexp", "--file", "--glob", "--iglob",
              "--threads", "--max-count", "--max-columns", "--type", "--type-not", "--encoding", "--max-depth",
              "--maxdepth", "--max-filesize", "--path-separator", "--replace", "--sort", "--sortr", "--colors",
              "--context-separator", "--field-context-separator", "--field-match-separator", "--ignore-file",
              "--pre", "--pre-glob", "--type-add", "--type-clear", "--dfa-size-limit", "--regex-size-limit",
              "--engine", "--hostname-bin", "--hyperlink-format", "--generate"}  # fmt: skip
_FIND_VALUES = {"-name", "-iname", "-path", "-ipath", "-wholename", "-regex", "-iregex", "-type", "-size",
                "-mtime", "-mmin", "-atime", "-amin", "-ctime", "-cmin", "-newer", "-user", "-group", "-perm",
                "-maxdepth", "-mindepth", "-printf", "-fprint", "-links", "-inum", "-samefile"}  # fmt: skip
# ag's `-A`/`-B`/`-C` take a count only when the next word is a number (`ag -A x` searches for `x`),
# and its `--after`/`--before`/`--context` take one only attached (`--context=3`).
_AG_VALUES = {"-A", "-B", "-C", "-G", "-g", "-m", "-p", "-W", "--depth", "--file-search-regex", "--ignore",
              "--ignore-dir", "--max-count", "--pager", "--path-to-ignore", "--workers", "--width",
              "--color-path", "--color-match", "--color-line-number"}  # fmt: skip
_AG_COUNTS = {"-A", "-B", "-C"}
_ACK_VALUES = {"-A", "-B", "-C", "-g", "-m", "-t", "-T", "--after-context", "--before-context", "--context",
               "--ignore-dir", "--ignore-file", "--match", "--max-count", "--output", "--pager", "--type",
               "--type-add", "--type-del", "--type-set", "--and", "--or", "--not", "--range-start", "--range-end",
               "--files-from"}  # fmt: skip
_UGREP_VALUES = _GREP_VALUES | {"-g", "--glob", "-t", "-O", "-M", "-N", "-J", "-K", "--and", "--andnot", "--not",
                                 "--depth", "--jobs", "--range", "--iglob", "--include-dir", "--include-from",
                                 "--from", "--file-extension", "--file-type", "--file-magic", "--exclude-fs",
                                 "--include-fs"}  # fmt: skip
_FD_VALUES = {"-d", "-e", "-E", "-t", "-S", "-o", "-j", "-c", "-C", "--max-depth", "--min-depth",
              "--exact-depth", "--extension", "--exclude", "--type", "--size", "--changed-within",
              "--changed-before", "--newer", "--older", "--changed-after", "--change-newer-than",
              "--change-older-than", "--owner", "--base-directory", "--search-path", "--path-separator",
              "--threads", "--max-results", "--color", "--ignore-file", "--ignore-contain", "--format", "--and",
              "--batch-size"}  # fmt: skip
# fd's flags that run a command on what it finds: the words after them are that command, up to a `;`.
_FD_EXEC = {"-x", "--exec", "-X", "--exec-batch"}
# Other names the search tools are installed under (Debian's `fdfind`, `ack-grep`; ugrep's `ug`).
_ALIASES = {"ug": "ugrep", "ug+": "ugrep", "ugrep+": "ugrep", "fdfind": "fd", "ack-grep": "ack"}
# The greps that decompress what they read (macOS's zgrep is BSD grep with -Z), read as the grep they wrap.
_DECOMPRESSING = {f"{z}{g}": g for z in ("z", "bz", "xz", "lz", "lz4", "zstd") for g in ("grep", "egrep", "fgrep")}
_ALIASES.update(_DECOMPRESSING)
# What a decompressing read opens (BSD grep's -Z and ugrep's -z): compressed files, whose member is the name
# without the suffix (`x.md.gz` holds `x.md`), and archives, whose members the gate can't name.
_COMPRESSED_SUFFIXES = ("gz", "z", "bz2", "bz", "xz", "lzma", "lz", "lz4", "zst", "zstd", "br")
_ARCHIVE_SUFFIXES = ("tar", "tgz", "taz", "tbz", "tbz2", "tb2", "txz", "tlz", "tzst", "zip", "jar", "war", "7z",
                     "cpio", "pax", "zipx", "apk", "ipa", "xpi", "epub", "docx", "xlsx", "pptx", "odt")  # fmt: skip
# The type names for the formats the KB keeps, in ack's and ugrep's `-t` (ugrep's `+` adds shebangs).
_KB_TOOL_TYPES = {"markdown", "md", "yaml", "yml", "json", "csv", "tsv", "html", "htm", "xml", "text", "txt"}
# Claude Code's shell snapshot (`~/.claude/shell-snapshots/snapshot-zsh-*.sh`), which every Bash call of a run
# sources, defines `grep` and `find` as functions: `grep …` runs the Claude binary's embedded ugrep with these flags
# before the caller's, `find …` its embedded bfs. A program called by its path (`/usr/bin/grep`) is the real one.
# The snapshot is Claude Code's and may change between versions, so a bare `grep`/`egrep`/`fgrep` is judged both
# as itself and as this ugrep, and a bare `find` as itself and as bfs: a read either one makes counts.
# `scoutctl bootstrap doctor` says when the newest snapshot shadows anything else (scout.kb.shell_shadows).
SNAPSHOT_UGREP_FLAGS = (
    "-G", "--ignore-files", "--hidden", "-I",
    *(f"--exclude-dir=.{vcs}" for vcs in ("git", "svn", "hg", "bzr", "jj", "sl")),
)  # fmt: skip
SNAPSHOT_BFS_FLAGS = ("-S", "dfs", "-regextype", "findutils-default")
# The names a run's shell may run as another program, and that program's model here.
SHADOWED = {"grep": "ugrep", "egrep": "ugrep", "fgrep": "ugrep", "find": "bfs"}


def run_models(word: str, name: str, args: list[str]) -> list[tuple[str, list[str]]]:
    """The ways a run's shell may run ``word args`` (``name`` is :func:`_command_name` of ``word``), each as
    ``(model, args)``: the program itself, and for a bare ``grep``/``egrep``/``fgrep``/``find`` (``\\grep``
    and a quoted name too: only a path skips a shell function) also the snapshot's ugrep or bfs. A function is
    found by its exact spelling, so ``GREP`` is the program a case-insensitive disk finds, BSD grep, and
    ``name`` (folded) is that program."""
    alt = SHADOWED.get(_unquoted(word))
    if alt is None or "/" in word:
        return [(name, args)]
    if alt == "ugrep":
        return [(name, args), ("ugrep", [*SNAPSHOT_UGREP_FLAGS, *args])]
    return [(name, args), ("bfs", args)]


_VALUE_FLAGS: dict[str, set[str]] = {
    "head": {"-n", "-c", "--lines", "--bytes"},
    "tail": {"-n", "-c", "--lines", "--bytes"},
    "grep": _GREP_VALUES, "egrep": _GREP_VALUES, "fgrep": _GREP_VALUES,
    "ugrep": _UGREP_VALUES,
    "rg": _RG_VALUES,
    "ag": _AG_VALUES, "ack": _ACK_VALUES, "fd": _FD_VALUES,
    "sed": {"-e", "-f", "-l", "--expression", "--file"},
    "awk": {"-v", "-f", "-F", "--file"}, "gawk": {"-v", "-f", "-F", "--file"}, "mawk": {"-v", "-f", "-F", "--file"},
    "cut": {"-d", "-f", "-c", "-b"},
    "sort": {"-k", "-t", "-o", "-S", "-T"},
    "uniq": {"-f", "-s", "-w"},
    "find": _FIND_VALUES,
    "tree": {"-L", "-P", "-I", "-o"},
    "du": {"-d", "--max-depth", "-B", "--block-size"},
    "jq": {"--arg", "--argjson", "-f", "--from-file"},
}  # fmt: skip


def _scan(name: str, args: list[str]) -> tuple[list[tuple[str, str | None]], list[str]]:
    """``args`` read getopt-style: each option given with its value (``-t md``, ``-tmd``, ``-rt md``,
    ``--type md``, ``--type=md``), and the words that are not a value (flags included)."""
    takes = _VALUE_FLAGS.get(name, set())
    opts: list[tuple[str, str | None]] = []
    words: list[str] = []
    i, ended = 0, False
    while i < len(args):
        a = args[i]
        i += 1
        if ended or a == "-" or not a.startswith("-"):
            words.append(a)
            continue
        words.append(a)
        if a == "--":
            ended = True  # kept in `words`, so _split_args still reads what follows as positionals
        elif a.startswith("--"):
            flag, eq, value = a.partition("=")
            if eq:
                opts.append((flag, value))
            elif flag in takes and i < len(args):
                opts.append((flag, args[i]))
                i += 1
            else:
                opts.append((flag, None))
        else:
            for j, ch in enumerate(a[1:], 1):
                if not ch.isalnum():
                    break  # not a flag letter: the rest is a value we don't know (`sed -i.bak`)
                flag = "-" + ch
                if flag not in takes:
                    opts.append((flag, None))
                    continue
                if j < len(a) - 1:
                    opts.append((flag, a[j + 1 :]))  # attached: `-tpy`, `-rO md` → `-O` takes `md`
                elif i < len(args) and not (name == "ag" and flag in _AG_COUNTS and not args[i].isdigit()):
                    opts.append((flag, args[i]))
                    i += 1
                else:
                    opts.append((flag, None))
                break
    return opts, words


def _options(name: str, args: list[str]) -> list[tuple[str, str | None]]:
    return _scan(name, args)[0]


def _operands(name: str, args: list[str]) -> list[str]:
    """``args`` without the values of the reader's value-taking flags."""
    return _scan(name, args)[1]


def _values(name: str, args: list[str], flags: set[str]) -> list[str]:
    """The values given to any of ``flags``, quotes gone."""
    return [v.strip("\"'") for f, v in _options(name, args) if f in flags and v is not None]


def _split_list(value: str) -> list[str]:
    """A comma-separated list of globs or names, keeping a ``{a,b}`` together."""
    out, depth, start = [], 0, 0
    for i, c in enumerate(value):
        depth += {"{": 1, "}": -1}.get(c, 0)
        if c == "," and depth <= 0:
            out.append(value[start:i])
            start = i + 1
    return [p for p in [*out, value[start:]] if p]


def _uses_operand(name: str, args: list[str], names: set[str]) -> bool:
    return bool(names) and _uses(" ".join(_operands(name, args)), names)


_NOT_A_READ = {"--version", "--help", "-version", "-help", "--type-list"}
# Per tool: the flags that print a version, help or a type list and read no file.
_TOOL_NOT_A_READ = {
    "rg": {"-V"}, "grep": {"-V"}, "egrep": {"-V"}, "fgrep": {"-V"}, "ugrep": {"-V"},
    "ag": {"-V", "--list-file-types"}, "fd": {"-V", "-h"}, "ack": {"--help-types", "--dump"},
}  # fmt: skip


def _not_a_read(name: str, args: list[str]) -> bool:
    return any(a in _NOT_A_READ or a in _TOOL_NOT_A_READ.get(name, ()) for a in args)


# Readers whose first operand is a pattern or a program, not a file, unless a flag gives it (`grep -e x f`).
_PROGRAM_FIRST: dict[str, set[str]] = {
    **dict.fromkeys(("grep", "egrep", "fgrep"), {"-e", "-f", "--regexp", "--file"}),
    "rg": {"-e", "-f", "--regexp", "--file", "--files"},
    "sed": {"-e", "-f", "--expression", "--file"},
    **dict.fromkeys(("awk", "gawk", "mawk"), {"-f", "--file"}),
    "jq": {"-f", "--from-file"},
    "ugrep": {"-e", "-f", "--regexp", "--file"},
    "ag": {"-g"},  # `ag -g PATTERN dir`: -g's value is the pattern
    "ack": {"--match", "-f", "-g"},  # `ack -f dir` lists files: no pattern
    "fd": set(),  # `fd [pattern] [path...]`
}
# Readers that read a folder they're given (its names, or the files below it); the rest only open files.
# ugrep reads a folder it's given one level deep even without -r (`grep TODO context` from `action-items/`).
_FOLDER_READERS = {"tree", "du", "find", "bfs", "rg", "ag", "ack", "fd", "ugrep", "diff"}  # `diff -N dir empty/` too

# find's flags before its paths (BSD and bfs); bfs's flags that take the next word, or attach a number (`-O3`).
_FIND_FLAGS = {"-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x"}
_BFS_FLAG_VALUES = {"-D", "-S"}
_BFS_ATTACHED = re.compile(r"^-[Oj]\d+$")
# bfs's expression words that take the next word (`-fprintf` takes two), and the two that take an optional count.
_BFS_VALUES = {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex", "-lname",
               "-ilname", "-type", "-xtype", "-size", "-perm", "-user", "-group", "-uid", "-gid", "-inum", "-links",
               "-samefile", "-newer", "-anewer", "-Bnewer", "-cnewer", "-mnewer", "-amin", "-Bmin", "-cmin", "-mmin",
               "-atime", "-Btime", "-ctime", "-mtime", "-asince", "-Bsince", "-csince", "-msince", "-since", "-used",
               "-maxdepth", "-mindepth", "-fstype", "-regextype", "-xattrname", "-limit", "-fls", "-fprint",
               "-fprint0", "-printf", "-files0-from", "-context"}  # fmt: skip
_BFS_NEWER_XY = re.compile(r"^-newer[aBcm][aBcmt]$")
_VALUE_FLAGS["bfs"] = _BFS_VALUES | _BFS_FLAG_VALUES  # not -f: its value is a path bfs searches
_FIND_EXEC = {"-exec", "-execdir", "-ok", "-okdir"}
_FILES0 = "-files0-from"  # bfs: the paths to search, NUL-separated, in a file (`-` for stdin)


def _find_roots(args: list[str], bfs: bool) -> list[str]:
    """:func:`_roots_read` with each end an ``-exec`` command may have: at a ``;``, and at a quoted ``'\\;'`` too."""
    return list(dict.fromkeys([*_roots_read(args, bfs, quoted=False), *_roots_read(args, bfs, quoted=True)]))


def _roots_read(args: list[str], bfs: bool, *, quoted: bool) -> list[str]:
    """The paths ``find args`` searches, as written (none: bfs searches ``.``, BSD find stops). BSD find takes them
    after its flags (``-L``, ``-s``, ``-f PATH``) and before the expression. bfs takes them anywhere: ``find docs
    -name '*.md' .`` searches ``.`` too (words its expression takes are not paths: ``-name x``, ``-exec … ;``)."""
    roots: list[str] = []
    i = 0
    while i < len(args):  # the leading flags, for both
        a = args[i].strip("\"'")
        if a == "-f" and i + 1 < len(args):
            roots.append(args[i + 1])
            i += 2
        elif a in _FIND_FLAGS or (bfs and _BFS_ATTACHED.match(a)):
            i += 1
        elif bfs and a in _BFS_FLAG_VALUES:
            i += 2
        else:
            break
    if not bfs:
        while i < len(args) and not args[i].strip("\"'").startswith(("-", "(", "!")):
            roots.append(args[i])
            i += 1
        return roots
    while i < len(args):
        a = args[i].strip("\"'")
        i += 1
        if a in _FIND_EXEC:  # the command runs up to `;`, or a `+` right after `{}`
            while (
                i < len(args)
                and args[i] != ";"  # a quoted `'\\;'` is the command's own argument, or ends it (``quoted``)
                and not (quoted and args[i].strip("\"'\\") == ";")
                and not (args[i].strip("\"'") == "+" and args[i - 1].strip("\"'") == "{}")
            ):
                i += 1
            i += 1
        elif a == "-f" and i < len(args):
            roots.append(args[i])
            i += 1
        elif a in _BFS_VALUES or a in _BFS_FLAG_VALUES or _BFS_NEWER_XY.match(a):
            i += 1
        elif a == "-fprintf":
            i += 2
        elif a in ("-depth", "-exit") and i < len(args) and re.fullmatch(r"[-+]?\d+", args[i].strip("\"'")):
            i += 1
        elif not a.startswith("-") and a not in ("(", ")", "!", ",", "\\(", "\\)", "\\!"):
            roots.append(args[i - 1])
    return roots


def reads_folders(name: str, args: list[str]) -> bool:
    """Whether ``name args`` reads a folder among its operands: ``ls`` without ``-d``, ``tree``, ``find``, ``rg``…,
    ``grep -r``. ``cat dir``, ``head dir``, ``grep x dir`` only print an error."""
    if name == "ls":
        return not any(a == "--directory" or re.fullmatch(r"-[A-Za-z]*d[A-Za-z]*", a) for a in args)
    if name in _FOLDER_READERS:
        return True
    if name in ("grep", "egrep", "fgrep"):
        return _grep_recursive(name, args)
    return False


def reads_contents_below(name: str, args: list[str]) -> bool:
    """Whether ``name args`` reads what the files below a folder operand hold, at any depth: ``grep -r``,
    ``ugrep``, ``rg`` (not ``--files``), ``ag`` (not ``-g``), ``ack`` (not ``-f``), ``diff -r``, ``find -exec``,
    ``fd -x``. Listing names (``ls -R``, ``find``, ``fd``, ``tree``, ``du``) isn't. Unlike :func:`_recursive`, no
    file filter bounds it: what it would let through is judged elsewhere, for the KB only."""
    if _not_a_read(name, args):
        return False
    if name in ("grep", "egrep", "fgrep"):
        return _grep_recursive(name, args)
    if name == "rg":
        return "--files" not in args
    if name == "ag":
        return "-g" not in args
    if name == "ack":
        return "-f" not in args
    if name == "ugrep":  # its -d default and -NUM depths recurse too: taken as recursing always
        return True
    if name == "diff":
        return any(f in ("-r", "--recursive") or re.fullmatch(r"-[A-Za-z]*r[A-Za-z]*", f) for f in args)
    if name == "find":
        return any(a in ("-exec", "-execdir", "-ok", "-okdir") for a in args)
    if name == "fd":
        return _fd_without_exec(args)[1]
    return False


def searches_stdin(name: str, args: list[str]) -> bool:
    """Whether ``name args``, given no path, searches its stdin when one is piped or redirected in rather than the
    folder it runs in: ``rg``, ``ag``, ``ack``, and ``ugrep`` unless told to recurse (``echo hi | grep h`` under the
    shell snapshot's ugrep). ``grep -r`` (GNU searches the folder whatever stdin is) and ``find``/``fd`` don't."""
    if name in ("rg", "ag", "ack"):
        return True
    return name == "ugrep" and not _grep_recursive(name, args)


# The flags whose value is a file the reader opens: a pattern file, a script, a file list.
_FILE_FLAGS: dict[str, set[str]] = {
    **dict.fromkeys(("grep", "egrep", "fgrep", "rg"), {"-f", "--file"}),
    "ugrep": {"-f", "--file", "--from"},  # `--from=list`: the files to search, one per line
    "sed": {"-f", "--file"},
    **dict.fromkeys(("awk", "gawk", "mawk"), {"-f", "--file"}),
    "jq": {"-f", "--from-file"},
    "ack": {"--files-from"},
}


def _program_given(name: str, args: list[str]) -> bool:
    """A flag gives the pattern or program (``grep -e x``, ``sed -ne p``, ``rg --regexp=x``), so every
    positional is a file. Read with :func:`_scan`, so a cluster ending in ``-e`` counts too."""
    given = _PROGRAM_FIRST.get(name, set())
    return any(flag in given for flag, _value in _options(name, args))


def read_operands(name: str, args: list[str]) -> list[str] | None:
    """The files a reading command (:data:`_READ_COMMANDS`) reads, as written: its positionals without its
    flags' values, a pattern or program it takes first (``grep x f``, ``sed 1p f``, ``awk '{…}' f``, ``jq . f``),
    or ``find``'s expression (its roots only). None for a call that reads no file (``--version``, ``du -s``)."""
    if _not_a_read(name, args) or (name == "du" and _du_summary(args)):
        return None
    if name in ("find", "bfs"):
        files0 = [args[i + 1] for i, a in enumerate(args[:-1]) if name == "bfs" and a.strip("\"'") == _FILES0]
        return [*_find_roots(args, name == "bfs"), *files0]
    if name == "sed":  # BSD `sed -i '' …` / `sed -i .bak …`: the backup suffix is -i's own word
        args = [a for i, a in enumerate(args) if not (i and args[i - 1] == "-i" and (not a or a.startswith(".")))]
    _flags, plain = _split_args(_operands(name, args))
    if name in _PROGRAM_FIRST and plain and not _program_given(name, args):
        plain = plain[1:]
    given = [v for f, v in _options(name, args) if f in _FILE_FLAGS.get(name, ()) and v]  # `grep -f pats f`
    return [p for p in [*given, *plain] if p and p != "-"]


# The search tools' flags that make them print file paths: names that match, or that hold a match.
_LISTS_FILES = {
    "ag": {"-g", "-l", "-L", "--files-with-matches", "--files-without-matches"},
    "ack": {"-f", "-g", "-l", "-L", "--files-with-matches", "--files-without-matches"},
    "ugrep": {"-l", "-L", "--files-with-matches", "--files-without-match"},
}


def listed_roots(name: str, args: list[str]) -> list[str] | None:
    """For ``fd``, and ``ag``/``ack``/``ugrep`` when they print file paths (``ag -g``, ``ack -f``,
    ``ugrep -l``): the folders whose file paths they print, for ``… | xargs cat`` to read. None for any other
    call. Their other names (``fdfind``, ``ack-grep``, ``ug``) count too. [] when a file filter keeps every
    KB note out of the listing (``fd -e py``)."""
    name = _ALIASES.get(name, name)
    if name == "fd":
        if _fd_without_exec(args)[1] or _not_a_read(name, args):
            return None  # it prints what the command it runs prints
        rec = _recursive("fd", args)
        return [] if rec is None else rec.roots or ["."]
    if name not in _LISTS_FILES or not any(f in _LISTS_FILES[name] for f, _v in _options(name, args)):
        return None
    return read_operands(name, args) or ["."]


_BRACE_SEQUENCE = re.compile(r"^(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.(-?\d+))?$")


def brace_expand(word: str, limit: int = 64) -> list[str] | None:
    """``word`` after the shell's brace expansion: ``a{b,c}d`` is ``abd acd``, nested lists and sequences
    (``{1..3}``, ``{a..c}``, ``{1..9..4}``) included. ``${…}``, ``{}``, ``{a}`` and an unclosed or
    backslashed ``{`` stay as written. None when it makes more than ``limit`` words."""
    start = _brace_open(word)
    if start is None:
        return [word]
    end, commas = _brace_close(word, start)
    if end is None:
        return [word]
    body = word[start + 1 : end]
    alternatives: list[str] | None
    if commas:
        cuts = [start, *commas, end]
        alternatives = [word[a + 1 : b] for a, b in zip(cuts, cuts[1:], strict=False)]
    else:
        alternatives = _sequence(body, limit)
        if alternatives is None:
            return None
        if not alternatives:  # not a list: the brace is a plain character, look past it
            rest = brace_expand(word[start + 1 :], limit)
            return None if rest is None else [word[: start + 1] + r for r in rest]
    out: list[str] = []
    for alt in alternatives:
        more = brace_expand(word[:start] + alt + word[end + 1 :], limit)
        if more is None:
            return None
        out += more
        if len(out) > limit:
            return None
    return out


def _brace_open(word: str) -> int | None:
    i = 0
    while i < len(word):
        if word[i] == "\\":
            i += 2
            continue
        if word[i] == "{" and not (i and word[i - 1] == "$"):
            return i
        i += 1
    return None


def _brace_close(word: str, start: int) -> tuple[int | None, list[int]]:
    """Where the brace opened at ``start`` closes, and its top-level commas."""
    commas: list[int] = []
    depth, i = 0, start
    while i < len(word):
        c = word[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i, commas
        elif c == "," and depth == 1:
            commas.append(i)
        i += 1
    return None, []


def _sequence(body: str, limit: int) -> list[str] | None:
    """``1..3`` / ``a..c`` / ``1..9..4`` as its words; [] when ``body`` is no sequence; None above ``limit``."""
    m = _BRACE_SEQUENCE.match(body)
    if m is None:
        return []
    a, b, step = m[1], m[2], abs(int(m[3] or 1)) or 1
    if a.lstrip("-").isdigit() != b.lstrip("-").isdigit():
        return []
    lo, hi = (int(a), int(b)) if a.lstrip("-").isdigit() else (ord(a), ord(b))
    if abs(hi - lo) // step + 1 > limit:
        return None
    values = range(lo, hi + 1, step) if lo <= hi else range(lo, hi - 1, -step)
    return [str(v) if a.lstrip("-").isdigit() else chr(v) for v in values]


class _Recursive:
    """A recursive read: where it starts (``roots``; empty for the shell's folder), whether it
    reads file contents (``grep -r``, ``rg``, ``git grep``, ``find -exec``) or only names
    (``find``, ``ls -R``, ``tree``, ``du``), how deep it goes, and the folder names it excludes."""

    def __init__(self, roots: list[str], content: bool, depth: int | None = None, excluded: tuple[str, ...] = ()):
        self.roots, self.content, self.depth, self.excluded = roots, content, depth, excluded
        self.follows = False  # it follows symlinks below its roots (`find -L`, `grep -R`, `rg -L`)


# The flags that make a recursive read follow symlinks below its roots, per tool (`-H`-style "the roots only"
# needs none: a root is judged with its links resolved anyway).
_FOLLOWS = {
    **dict.fromkeys(("grep", "egrep", "fgrep"), {"-R", "-S", "--dereference-recursive"}),
    "ugrep": {"-R", "-S", "--dereference-recursive", "--dereference-files"},
    "rg": {"-L", "--follow"},
    "fd": {"-L", "--follow"},
    "ag": {"-f", "--follow"},
    "ack": {"--follow"},
    "tree": {"-l"},
    "du": {"-L"},
    "ls": {"-L"},
}


_FIND_CLUSTER = re.compile(r"^-[HLPEXdsx]+$")  # find's leading flags, clustered (`-HL`)


def _follows_links(name: str, args: list[str]) -> bool:
    if name in ("find", "bfs"):
        words = [a.strip("\"'") for a in args]
        # `-L`/`-follow`, `-L` in a cluster, or an exec'd command handed `{}/…`: it opens what a link points to
        # (`find docs -type l -exec cat {}/top.md \;`).
        return any(w == "-follow" or (_FIND_CLUSTER.match(w) and "L" in w) or ("{}" in w and w != "{}") for w in words)
    flags = _FOLLOWS.get(name, set())
    return any(
        f in flags or (f in ("-d", "--directories") and v == "dereference-recurse") for f, v in _options(name, args)
    )


def follows_links(name: str, args: list[str]) -> bool:
    """Whether reading command ``name args`` opens what a link below its operands points to: ``grep -R``/``-S``,
    ``rg -L``, ``find -L``/``-H``/``-follow``, ``du -L``, ``ls -RL``, ``tree -l``… (``ls -L`` alone lists one
    level). Plain ``grep -r`` follows none."""
    if name == "ls":
        return _follows_links(name, args) and any(f == "-R" for f, _v in _options(name, args))
    if name in ("find", "bfs") and any(_FIND_CLUSTER.match(a.strip("\"'")) and "H" in a for a in args):
        return True
    return _follows_links(name, args)


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _flag_value(args: list[str], names: set[str]) -> str | None:
    """The value of the last of ``names`` given, separate (``-L 2``) or attached (``--max-depth=2``)."""
    found = None
    for i, a in enumerate(args):
        if a in names and i + 1 < len(args):
            found = args[i + 1]
        elif "=" in a and a.split("=", 1)[0] in names:
            found = a.split("=", 1)[1]
    return found


def _exclusions(args: list[str], name: str = "rg") -> tuple[str, ...]:
    """What ``--exclude-dir=X`` / ``-g '!X/**'`` keep out, as the text of each exclusion. grep has no ``-g``.
    ugrep's ``-g`` is a list, negated by ``!`` or ``^``, and keeps a folder out only when the entry ends in ``/``
    (``-g '!context/'``; ``-g '!context'`` skips files named so and still searches the folder)."""
    out = []
    for i, a in enumerate(args):
        value = None
        if a in ("--exclude-dir", "-g", "--glob", "--iglob") and i + 1 < len(args):
            value = args[i + 1]
        elif a.startswith(("--exclude-dir=", "--glob=", "--iglob=")):
            value = a.split("=", 1)[1]
        if value is None:
            continue
        value = value.strip("\"'")
        if a.startswith("--exclude-dir"):
            out.append(value)
        elif name == "ugrep":
            out += [e[1:-1] for e in _split_list(value) if e.startswith(("!", "^")) and e.endswith("/")]
        elif name not in ("grep", "egrep", "fgrep") and value.startswith("!"):
            out.append(value[1:])
    return tuple(out)


def _recursive(name: str, args: list[str], word: str | None = None) -> _Recursive | None:
    """Where a recursive read starts, or None for a command that isn't one, or one whose file
    filter stays out of the KB (``--glob 'action-items/*.md'``, ``--include=*.py``), as for the
    Grep tool. ``word`` is the command word as written (``zgrep`` is grep that decompresses). ``follows`` says
    whether it follows the symlinks below its roots."""
    rec = _recursive_read(name, args, word)
    if rec is not None:
        rec.follows = _follows_links(name, args)
    return rec


def _recursive_read(name: str, args: list[str], word: str | None = None) -> _Recursive | None:
    if _not_a_read(name, args):
        return None
    runs = False  # fd -x/-X: it runs a command on each file it finds
    if name == "fd":
        args, runs = _fd_without_exec(args)
    flags, plain = _split_args(_operands(name, args) if name not in ("find", "bfs") else args)
    filters: list[str] = []
    if name in ("grep", "egrep", "fgrep", "ugrep"):
        if name == "ugrep" and any(f == "--from" for f, _v in _options(name, args)):
            return _Recursive([_UNKNOWN], True)  # `--from=list`: the files to search are in a file, or stdin
        if not _grep_recursive(name, args) or (name == "ugrep" and _ugrep_dir_bound(name, args)):
            return None
        pattern_given = _program_given(name, args)
        roots = plain if pattern_given else plain[1:]
        filters = [a.split("=", 1)[1] for a in args if a.startswith("--include=")] + _flag_values(args, {"--include"})
        types: list[str] = []
        if name == "ugrep":  # ugrep also filters with `-g GLOBS`, `-O EXTS` and `-t TYPES`
            filters = [e for e in _ugrep_includes(name, args, _UGREP_GLOBS) if not e.endswith("/")]  # `x/`: folders
            filters += ["*." + e.lstrip(".") for e in _ugrep_includes(name, args, {"-O", "--file-extension"})]
            types = _ugrep_includes(name, args, {"-t", "--file-type"})
        rec = _Recursive(roots, True, None, _exclusions(args, name))
        if _decompresses(word or name, name, args) and any(_may_match_compressed(f) for f in filters):
            return rec  # `--include='*.gz'` reads what each archive holds: notes, perhaps
        return _either_filter(rec, filters, types, prefix=name == "ugrep")
    if name in ("ag", "ack"):  # recursive by default; the first positional is the pattern
        lists = "-g" in args or (name == "ack" and "-f" in args)  # file names only, no pattern
        pattern_given = name == "ack" and any(a == "--match" or a.startswith("--match=") for a in args)
        rec = _Recursive(plain if lists or pattern_given else plain[1:], not lists)
        if name == "ack" and not any(f in ("--type-set", "--type-add") for f, _v in _options(name, args)):
            # `-T TYPE` and `--type=noTYPE` exclude a type: they widen the search, never bound it.
            types = [t for t in _values(name, args, {"-t", "--type"}) if not t.lower().startswith("no")]
            return _either_filter(rec, [], types)
        return rec
    if name == "fd":  # `fd [pattern] [path...]`: names, or contents when it runs a command on them
        paths = plain[1:] + _values(name, args, {"--search-path"})
        base = _values(name, args, {"-C", "--base-directory"})
        if base:  # the paths are under the base directory, which is the search itself when none is given
            paths = [p if p.startswith(("/", "~", "$")) else posixpath.join(base[-1], p) for p in paths] or base[-1:]
        globs = ["*." + e.lstrip(".") for e in _values(name, args, {"-e", "--extension"})]
        depth = _int(next(iter(_values(name, args, {"-d", "--max-depth"})[-1:]), None))
        return _filtered(_Recursive(paths, runs, depth), globs)
    if name == "rg":
        if "--files" in args:  # lists the files it would search: names, no pattern
            return _Recursive(plain, False, _int(_flag_value(args, {"--max-depth", "--maxdepth", "-d"})))
        pattern_given = _program_given(name, args)
        roots = plain if pattern_given else plain[1:]
        globs = _flag_values(args, {"-g", "--glob", "--iglob"})
        globs += [a.split("=", 1)[1] for a in args if a.startswith(("--glob=", "--iglob="))]
        filters = [g for g in globs if not g.strip("\"'").startswith("!")]
        depth = _int(_flag_value(args, {"--max-depth", "--maxdepth", "-d"}))
        types = _flag_values(args, {"-t", "--type"}) + [a.split("=", 1)[1] for a in args if a.startswith("--type=")]
        types += [a[2:] for a in args if re.match(r"^-t[A-Za-z0-9]", a)]  # attached: `-tpy`
        if any(a == "--type-add" or a.startswith("--type-add=") for a in args):
            types = []  # a type defined in the command itself: it can name anything
        return _filtered(_Recursive(roots, True, depth, _exclusions(args)), filters, types)
    if name in ("find", "bfs"):
        content = any(a.strip("\"'") in _FIND_EXEC for a in args)
        if name == "bfs" and any(a.strip("\"'") == _FILES0 for a in args):
            return _Recursive([_UNKNOWN], True)  # the paths are in a file, or stdin: the gate can't place them
        return _Recursive(_find_roots(args, name == "bfs"), content, _int(_flag_value(args, {"-maxdepth"})))
    if name == "ls":
        if not any(re.match(r"^-[A-Za-z]*R", f) or f == "--recursive" for f in flags):
            return None
        return _Recursive(plain, False)
    if name == "du":
        if any(re.match(r"^-[A-Za-z]*s", f) or f == "--summarize" for f in flags):
            return None
        return _Recursive(plain, False, _int(_flag_value(args, {"-d", "--max-depth"})))
    if name == "tree":
        return _Recursive(plain, False, _int(_flag_value(args, {"-L"})))
    return None


def _fd_without_exec(args: list[str]) -> tuple[list[str], bool]:
    """fd's own words, and whether it runs a command: ``-x``/``-X`` take the words after them up to a
    ``;``, and fd reads options and paths again after it (``fd x scripts -X cat ';' .``). A word is fd's own where
    it is one whether a quoted ``'\\;'`` ends a command or is its argument."""
    own: set[int] = set()
    runs = False
    for ends in ((";",), (";", "\\;")):
        skipping = False
        for k, a in enumerate(args):
            if skipping:
                skipping = a not in ends
            elif _fd_exec_starts(a):
                runs = skipping = True
            else:
                own.add(k)
    return [a for k, a in enumerate(args) if k in own], runs


def _fd_exec_starts(word: str) -> bool:
    """``word`` starts fd's exec command: ``-x``, ``--exec=cat``, or a cluster reaching ``x``/``X`` before
    any flag that takes a value (``-Hx``, ``-xcat``, ``-x=cat``, ``-HX``; ``-ex`` is ``-e x``)."""
    if word in _FD_EXEC or word.startswith(("--exec=", "--exec-batch=")):
        return True
    if not word.startswith("-") or word.startswith("--"):
        return False
    for ch in word[1:]:
        if ch in "xX":
            return True
        if not ch.isalnum() or "-" + ch in _FD_VALUES:
            return False
    return False


def _kb_filter(glob: str) -> bool:
    """A file filter that may let a KB file through."""
    return _names_kb(glob) or glob.strip("\"'") in WHOLE_VAULT_GLOBS or _may_match_kb(glob)


def _either_filter(rec: _Recursive, filters: list[str], types: list[str], prefix: bool = False) -> _Recursive | None:
    """For ugrep and ack, where a file passes if it matches any one of the filters (a glob, an
    extension or a ``-t`` type): None when there are filters and none of them can match a KB file.
    ugrep takes a type by its first letters (``-t mark`` is markdown): ``prefix`` matches that way."""
    if not filters and not types:
        return rec

    def kb_type(t: str) -> bool:
        t = t.lower().rstrip("+")
        return any(k.startswith(t) for k in _KB_TOOL_TYPES) if prefix else t in _KB_TOOL_TYPES

    if any(_kb_filter(f) for f in filters) or any(kb_type(t) for t in types):
        return rec
    return None


def _ugrep_includes(name: str, args: list[str], flags: set[str]) -> list[str]:
    """The entries of ugrep's comma-separated ``flags`` lists that include files. An entry that starts
    with ``!`` or ``^`` excludes instead (``-O '^py'``, ``-g '^*.py'``), so it never bounds a search."""
    entries = [e for v in _values(name, args, flags) for e in _split_list(v)]
    return [e for e in entries if not e.startswith(("!", "^"))]


_GREP_RECURSE = {"-r", "-R", "--recursive", "--dereference-recursive"}


_UGREP_GLOBS = {"-g", "--glob", "--iglob", "--include"}


def _grep_recursive(name: str, args: list[str]) -> bool:
    """grep's recursion, read with :func:`_scan` so a cluster counts (``-rnA3``, ``-rC2``, ``-r3``):
    ``-r``/``-R``, ``-d recurse``. For ugrep also ``-NUM`` (``-3-5``, ``-1,3``), ``--depth``, ``--index``,
    ``--include-dir``, and an include glob holding a ``/`` (``-g '**/*.md'``; one ending in ``/`` names folders)."""
    for flag, value in _options(name, args):
        if flag in _GREP_RECURSE or (flag in ("-d", "--directories") and value in ("recurse", "dereference-recurse")):
            return True
        if name != "ugrep":
            continue
        if flag in ("--depth", "--index", "--include-dir") or re.fullmatch(r"-\d", flag):
            return True
        if flag in _UGREP_GLOBS and value is not None:
            entries = _split_list(value.strip("\"'"))
            if any("/" in e and not e.startswith(("!", "^")) for e in entries):
                return True
    return False


def _ugrep_dir_bound(name: str, args: list[str]) -> bool:
    """ugrep's ``--include-dir`` (and an include glob ending in ``/``) enters only the folders it names: True
    when none it names can be a KB folder, so the search never gets into the KB. A glob that names a path
    (``docs/sub/``) bounds nothing here."""
    globs = [v.strip("\"'") for v in _values(name, args, {"--include-dir"})]
    globs += [e[:-1] for e in _ugrep_includes(name, args, _UGREP_GLOBS) if e.endswith("/")]
    if not globs or any("/" in g for g in globs):
        return False

    def can(folder: str) -> bool:  # folded, as --iglob and a case-insensitive disk match: more matches bound less
        return any(fnmatch.fnmatchcase(fold(folder), python_glob(fold(g))) for g in globs)

    return not (can("knowledge-base") or can("knowledge_base") or (can("action-items") and can("context")))


_GREPS = ("grep", "egrep", "fgrep", "ugrep")


def _decompresses(word: str, name: str, args: list[str]) -> bool:
    """A reader of what compressed files and archives hold: ``zcat``, ``zgrep`` and their kin; a grep with ``-Z``
    (BSD grep's ``--decompress``; GNU's ``--null``, judged the BSD way), ``-z`` (ugrep's ``--decompress``, which a
    run's bare ``grep`` is; GNU's and BSD's ``--null-data``) or ``--decompress``."""
    if _bare(word) in _DECOMPRESSING or name in _DECOMPRESSING_READERS:
        return True
    if name == "rg":  # `rg -z`/`--search-zip` searches inside compressed files
        return any(f in ("-z", "--search-zip") for f, _v in _options(name, args))
    return name in _GREPS and any(f in ("-z", "-Z", "--decompress") for f, _v in _options(name, args))


def _searches_folders(name: str, args: list[str]) -> bool:
    """A recursive search (``rg``, ``grep -r``): its operands are roots, judged by the recursive rule with its file
    filters (``zgrep -r --include='*.py' x .`` opens no archive)."""
    return name == "rg" or (name in _GREPS and _grep_recursive(name, args))


def _may_hold_archive(word: str, always: bool, env: Mapping[str, str], local: Mapping[str, str]) -> bool:
    """Whether a file a decompressing read opens may be an archive. For a reader that always decompresses
    (``zcat``, ``zgrep``), anything but ``<stem>.<ext>.<compression>`` (:func:`_one_file`) may: ``kb.gz``, a tarball
    named ``kbdump``, a glob, a variable. A grep's ``-z``/``-Z`` (``--null`` for GNU grep) also leaves a plainly named
    file (``file.py``, ``docs/a.md``) alone."""
    expanded = _expand(word, env, local)
    if expanded == _UNKNOWN or _GLOB_CHARS.search(expanded):
        return True
    if _one_file(expanded):
        return False
    if always or _archive(expanded):
        return True
    name = posixpath.basename(expanded).lower()
    return any(name.endswith("." + c) for c in _COMPRESSED_SUFFIXES) or "." not in name


def _archive(path: str) -> bool:
    """A file whose members a decompressing read reads and the gate can't name: an archive (``kb.tgz``,
    ``notes.zip``), or a compressed one (``kb.tar.gz``). ``x.md.gz`` holds one file, ``x.md``, which its own
    name tells."""
    name = posixpath.basename(_unquoted(path)).lower()
    for suffix in _COMPRESSED_SUFFIXES:
        if name.endswith("." + suffix):
            name = name[: -len(suffix) - 1]
            break
    return name.rsplit(".", 1)[-1] in _ARCHIVE_SUFFIXES if "." in name else False


def _may_match_compressed(glob: str) -> bool:
    """Whether a file filter could let through a compressed file or an archive (``*.gz``, ``*.tgz``, ``*.md.*``):
    under decompression its members are read, and they may be notes. Tried on the glob's last part, since an
    archive can sit in any folder."""
    g = glob.strip("\"'").removeprefix("!").rsplit("/", 1)[-1]
    words = {w for w in re.findall(r"[A-Za-z0-9_-]+", g)}
    stems = {"x", *(s for w in words for s in (w, f"{w}x", f"x{w}", f"x{w}x"))}
    exts = [*_ARCHIVE_SUFFIXES, *(f"{k}.{c}" for k in (*KB_FILE_EXTENSIONS, "tar") for c in _COMPRESSED_SUFFIXES)]
    rx = _glob_regex(g)
    return any(rx.fullmatch(f"{stem}.{ext}") for stem in stems for ext in exts)


# ----- archive tools: what reads an archive's members, and what an archive is made of -------------
# Programs that read an archive's members (extract, to stdout or to disk, list or test) or write one from files, and
# the single-file (de)compressors. Any of them naming a KB path reads a note. One that reads an archive in the vault,
# or one whose path the gate can't place, may read notes no file name shows; one that writes an archive reads its
# inputs, which are judged as a recursive read's roots (`tar -cf - .` prints every note).
_ARCHIVERS = {"unzip", "funzip", "zipinfo", "zipgrep", "zip", "tar", "bsdtar", "gtar", "7z", "7za", "7zz", "7zr",
              "ditto", "cpio", "bsdcpio", "pax", "xar", "pkgbuild", "productbuild", "aa", "hdiutil", "pkgutil",
              "jar", "zipsplit", "zipcloak"}  # fmt: skip
# Python's own archive tools, run as ``python -m MODULE`` (``python3 -m zipfile -c ../x.zip .`` archives a folder as
# ``zip -r`` does, ``python3 -m tarfile -e kb.tgz out`` extracts as ``tar -x`` does): :func:`archive_tool` names
# each by its module, and the models below judge it as the tool it stands for.
_PYTHON_ARCHIVERS = {"zipfile", "tarfile", "zipapp", "gzip"}
# Python modules that run another module (``python3 -m runpy zipfile -c …``, ``-m cProfile -m zipfile …``):
# :func:`_runs_module` finds the one each runs, so an archiver behind one (or behind several) is judged the same.
_PYTHON_RUNNERS = {"runpy", "cProfile", "profile", "pdb", "trace"}
_COMPRESSORS = {"gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "lzma", "unlzma", "zstd", "unzstd", "lz4",
                "unlz4", "brotli", "lzip", "lunzip", "compress", "uncompress", "pigz", "unpigz", "pbzip2",
                "lbzip2"}  # fmt: skip
# The ones that always decompress.
_DECOMPRESSORS = {"gunzip", "bunzip2", "unxz", "unlzma", "unzstd", "unlz4", "lunzip", "uncompress", "unpigz"}
_STDIN = None  # an archive read from stdin, or from a path the command doesn't show
_UNSEEN = "\0unknown"  # (_UNKNOWN) an input the gate can't see (`tar -T list`): a recursive root it can't place
# tar's short options that take a value (old-style keys take theirs from the words after the keys, in order).
_TAR_KEY_VALUES = "bfCTX"
_TAR_READS = {"x", "t", "d"}
_TAR_WRITES = {"c", "r", "u"}
_TAR_READ_LONG = {"--extract", "--get", "--list", "--diff", "--compare"}
_TAR_WRITE_LONG = {"--create", "--append", "--update"}
_TAR_LONG_VALUES = {"--file", "--directory", "--files-from", "--exclude", "--exclude-from", "--format", "--newer",
                    "--use-compress-program", "--label", "--transform", "--strip-components", "--owner", "--group",
                    "--mode", "--mtime", "--blocking-factor", "--record-size", "--options", "--to-command",
                    "--newer-mtime", "--after-date", "--suffix", "--index-file", "--null"}  # fmt: skip
_REDIRECT_IN = re.compile(r"(?<![<\d])\d?<(?![<(&])\s*(\S+)")


def _plain_args(args: list[str]) -> list[str]:
    """``args`` unquoted, without redirections and their targets (``< kb.cpio``, ``2>/dev/null``)."""
    out: list[str] = []
    skip = False
    for a in args:
        if skip:
            skip = False
        elif _REDIRECT.match(a):
            skip = _REDIRECT.sub("", a) == ""
        else:
            out.append(_unquoted(a))
    return out


class _Tar:
    """A ``tar``/``bsdtar`` call read: its mode, its ``-f`` archive, the files it archives (each after the ``-C``
    folder before it), the ``@archive`` operands bsdtar copies, and the ``-T`` file lists."""

    def __init__(self, args: list[str]) -> None:
        self.reads = self.writes = False
        self.archive: str | None = None
        self.found = False  # an -f was given
        self.inputs: list[str] = []
        self.copied: list[str] = [a[1:] for a in args if a.startswith("@") and len(a) > 1]
        self.lists: list[str] = []  # -T/--files-from values ("-": stdin)
        chdir: str | None = None
        i = 0
        if args and not args[0].startswith("-") and re.fullmatch(r"[A-Za-z]+", args[0]):  # old style: `tar xOf kb`
            keys, values = args[0], args[1:]
            self._modes(keys)
            for k in [k for k in keys if k in _TAR_KEY_VALUES][: len(values)]:
                chdir = self._value(k, values[i], chdir)
                i += 1
            i += 1
        ended = False
        while i < len(args):
            a = args[i]
            i += 1
            if ended or not a.startswith("-") or a == "-":
                if not a.startswith("@") or ended:
                    self.inputs.append(a if chdir is None or a.startswith("/") else posixpath.join(chdir, a))
                continue
            if a == "--":
                ended = True
            elif a.startswith("--"):
                flag, eq, value = a.partition("=")
                self.reads = self.reads or flag in _TAR_READ_LONG
                self.writes = self.writes or flag in _TAR_WRITE_LONG
                if flag in _TAR_LONG_VALUES and flag != "--null":
                    if not eq and i < len(args):
                        value, i = args[i], i + 1
                    chdir = self._value({"--file": "f", "--directory": "C", "--files-from": "T"}.get(flag, "-"), value,
                                        chdir)  # fmt: skip
            else:
                for j, ch in enumerate(a[1:], 1):
                    self._modes(ch)
                    if ch in _TAR_KEY_VALUES:
                        value = a[j + 1 :]
                        if not value and i < len(args):
                            value, i = args[i], i + 1
                        chdir = self._value(ch, value, chdir)
                        break

    def _modes(self, keys: str) -> None:
        self.reads = self.reads or any(k in _TAR_READS for k in keys)
        self.writes = self.writes or any(k in _TAR_WRITES for k in keys)

    def _value(self, key: str, value: str, chdir: str | None) -> str | None:
        if key == "f":
            self.archive, self.found = value, True
        elif key == "C":
            return value if chdir is None or value.startswith("/") else posixpath.join(chdir, value)
        elif key == "T":
            self.lists.append(value)
        return chdir


def _other_models(name: str) -> bool:
    """Whether :mod:`scout.kb.other_reads` judges what this archive or copy tool writes from (its sources, a stdin
    list, a recursive root) and into (a copy into the KB reads nothing out of it)."""
    from scout.kb.other_reads import NAMES

    return name in NAMES


def archive_tool(name: str, args: list[str]) -> tuple[str, list[str]] | None:
    """The archive or compression tool a command runs, and its arguments: ``(name, args)`` for one of
    :data:`_ARCHIVERS` or :data:`_COMPRESSORS`; for ``python [options] -m MODULE ARGS`` with a module of
    :data:`_PYTHON_ARCHIVERS`, the module's name and ARGS (unquoted; ``gzip``'s are gzip's own, so the compressor's
    model judges them), ``ipython -m MODULE -- ARGS`` too. None for anything else."""
    if name in _ARCHIVERS or name in _COMPRESSORS:
        return name, args
    if re.fullmatch(r"ipython[0-9.]*", name):
        module = _ipython_module(_plain_args(args))
    elif name.startswith(("python", "pypy")):
        from scout.kb.live_run import _python_module  # live_run imports this module

        module = _python_module(_plain_args(args))
    else:
        return None
    # runpy running cProfile running zipfile, nested any depth: each runner takes at least one word, so this ends.
    while module is not None:
        # `-m zipfile.__main__` runs zipfile's CLI as `-m zipfile` does (zipfile is a package on 3.12+)
        module = (module[0].removesuffix(".__main__"), module[1])
        if module[0] not in _PYTHON_RUNNERS:
            break
        module = _runs_module(*module)
    if module is None or module[0] not in _PYTHON_ARCHIVERS:
        return None
    tool, rest = module
    if tool == "gzip":  # `python -m gzip [-d|--decompress] [--fast|--best] [file…]`; argparse takes `--dec`
        rest = ["-d" if len(w) > 2 and "--decompress".startswith(w) else w for w in rest]
    return tool, rest


# The options of each runner that take a value, and how each names the module it runs: cProfile, profile and pdb
# by `-m` (their first operand after it is the module), trace by `--module` (and any unique prefix of it); runpy
# takes none, its first word is the module.
_PY_RUNNER_VALUES = {
    "cProfile": {"-o", "-s", "--outfile", "--sort"},
    "profile": {"-o", "-s", "--outfile", "--sort"},
    "pdb": {"-c", "-p", "--command", "--pid"},
    "trace": {"-f", "-C", "--file", "--coverdir", "--ignore-module", "--ignore-dir"},
}
_TRACE_LONG = ["--count", "--trace", "--listfuncs", "--trackcalls", "--file", "--coverdir", "--missing", "--summary",
               "--no-report", "--report", "--timing", "--ignore-module", "--ignore-dir", "--module", "--help",
               "--version"]  # fmt: skip


def _ipython_module(words: list[str]) -> tuple[str, list[str]] | None:
    """The module ``ipython [options] -m MODULE [-- ARGS]`` runs, and the arguments it gets: the words after ``--``
    (ipython takes the others as its own), or, with no ``--``, every word after the module."""
    for i, w in enumerate(words):
        if w == "--":
            return None
        flag, eq, value = w.partition("=")
        if flag in ("-m", "--m"):
            module = value if eq else (words[i + 1] if i + 1 < len(words) else "")
            after = words[i + (1 if eq else 2) :]
            rest = after[after.index("--") + 1 :] if "--" in after else after
            return (module, rest) if module else None
    return None


def _runs_module(runner: str, words: list[str]) -> tuple[str, list[str]] | None:
    """The module a runner module runs and its arguments (``runpy zipfile -c …``, ``cProfile -s time -m zipfile
    …``, ``trace --trace --module zipfile …``); None when it runs a script instead, or nothing."""
    if runner == "runpy":
        return (words[0], words[1:]) if words else None
    values = _PY_RUNNER_VALUES[runner]
    module = False
    i = 0
    while i < len(words):
        w = words[i]
        i += 1
        if w == "--":
            break
        if w.startswith("--"):
            flag, eq, _value = w.partition("=")
            longs = _TRACE_LONG if runner == "trace" else [v for v in values if v.startswith("--")]
            full = flag if flag in values else _long_option(flag, longs)
            if full in values and not eq:
                i += 1
            module = module or (runner == "trace" and full == "--module")
        elif w.startswith("-") and w != "-":
            for j, ch in enumerate(w[1:], 1):
                if f"-{ch}" in values:  # its value is the rest of the cluster, or the next word
                    i += 0 if w[j + 1 :] else 1
                    break
                module = module or (ch == "m" and runner != "trace")  # trace's -m is --missing
        else:
            i -= 1
            break
    if not module or i >= len(words):
        return None
    return words[i], words[i + 1 :]


# Values of xar's options (`xar -cf x.xar --exclude re .`); -C and -s are extract-side, --dump-toc lists.
_XAR_SHORT_VALUES = "fCs"
_XAR_LONG_VALUES = {"--compression", "--compression-args", "--dump-toc", "--extract-subdoc", "--toc-cksum",
                    "--file-cksum", "--exclude", "--rsize", "--no-compress", "--prop-include",
                    "--prop-exclude"}  # fmt: skip
# The options whose value pkgbuild or productbuild packs: a folder or file read whole into the package it writes.
_PKG_INPUTS = {
    "pkgbuild": {"--root", "--component", "--scripts"},
    "productbuild": {"--root", "--component", "--content", "--package", "--package-path", "--resources", "--scripts",
                     "--plugins"},
}  # fmt: skip


def _xar(words: list[str]) -> tuple[str, str | None, list[str]]:
    """A ``xar`` call read: its mode letters (``c``, ``x``, ``t``; ``--dump-toc`` counts as ``t``), its ``-f``
    archive, and its operands (what ``-c`` archives, from the folder it runs in)."""
    modes = ""
    archive: str | None = None
    operands: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        i += 1
        if w == "--":
            operands += words[i:]
            break
        if w.startswith("--"):
            flag, eq, _value = w.partition("=")
            if flag in _XAR_LONG_VALUES and not eq:
                i += 1
            modes += "t" if flag == "--dump-toc" else ""
        elif w.startswith("-") and w != "-":
            for j, ch in enumerate(w[1:], 1):
                if ch in _XAR_SHORT_VALUES:
                    value = w[j + 1 :]
                    if not value and i < len(words):
                        value, i = words[i], i + 1
                    archive = value if ch == "f" else archive
                    break
                modes += ch
        else:
            operands.append(w)
    return modes, archive, operands


def _option_values(words: list[str], options: set[str]) -> list[str]:
    """The values ``words`` gives any of ``options``, as ``--opt value`` or ``--opt=value``."""
    out: list[str] = []
    for i, w in enumerate(words):
        flag, eq, value = w.partition("=")
        if flag in options:
            if eq:
                out.append(value)
            elif i + 1 < len(words):
                out.append(words[i + 1])
    return out


# Apple Archive's `aa VERB [options]`: archive, append and manifest pack the `-d` (or `-D`) folder, the folder it
# runs in without one, and patch its `-src` folder; extract, list, convert, verify, check-and-fix and patch read the
# `-i` archive (stdin without one). Its options, all of them, as `aa -h` lists them: one the gate doesn't know may
# take a value (`aa archive -src -d -D . -o x.aar` archives `-D .`), so any other option denies (aa_unknown_option).
_AA_WRITES = {"archive", "append", "manifest", "patch"}
_AA_READS = {"extract", "list", "convert", "verify", "check-and-fix", "patch"}
_AA_VALUES = {"-d", "-D", "-i", "-o", "-subdir", "-a", "-b", "-t", "-wt", "-imanifest", "-omanifest", "-list-format",
              "-afsc", "-src", "-dst", "-password", "-password-value", "-key", "-key-value", "-recipient-pub",
              "-recipient-pub-value", "-recipient-priv", "-recipient-priv-value", "-sign-pub", "-sign-pub-value",
              "-sign-pub-auth-key", "-sign-priv", "-sign-priv-value", "-padding", "-checksum", "-include-path",
              "-exclude-path", "-include-path-list", "-exclude-path-list", "-include-regex", "-exclude-regex",
              "-exclude-name", "-include-field", "-exclude-field", "-include-type", "-exclude-type",
              "--include-type", "--password-value"}  # fmt: skip
_AA_TWO_VALUES = {"-rename"}  # `-rename from to`
_AA_FLAGS = {"-v", "-h", "-p", "-x", "-enable-dedup", "-no-enable-dedup", "-enable-holes", "-no-enable-holes",
             "-ignore-eperm", "-no-ignore-eperm", "-ignore-cpio-hlc", "-no-ignore-cpio-hlc", "-manifest", "-afsc-none",
             "-afsc-all", "-keychain", "-password-gen", "-key-gen"}  # fmt: skip


def _aa(words: list[str]) -> tuple[str, list[str], str | None, bool]:
    """An ``aa`` call read: its verb (its first word that is neither an option nor an option's value: `aa -v
    archive …`), its ``-d``/``-D``/``-src`` folders, its ``-i`` archive (None without one), and whether it gives
    an option ``aa -h`` doesn't list."""
    verb = ""
    folders: list[str] = []
    sources: list[str] = []  # -src: what patch reads its input variant from
    archive = None
    unknown = False
    i = 0
    while i < len(words):
        w = words[i]
        i += 1
        if w in _AA_VALUES:
            if i < len(words):
                folders += [words[i]] if w in ("-d", "-D") else []
                sources += [words[i]] if w == "-src" else []
                archive = words[i] if w == "-i" else archive
            i += 1
        elif w in _AA_TWO_VALUES:
            i += 2
        elif w.startswith("-") and w != "-":
            unknown = unknown or w not in _AA_FLAGS
        elif not verb:
            verb = w
    return verb, folders + (sources if verb == "patch" else []), archive, unknown


def aa_unknown_option(words: list[str]) -> bool:
    """``aa`` given an option it may take a value with that the gate doesn't know: what it packs can't be told."""
    return _aa(words)[3]


def _hdiutil_inputs(words: list[str]) -> list[str]:
    """What ``hdiutil create`` (its ``-srcfolder``/``-srcdir``/``-srcdevice`` values) or ``hdiutil makehybrid``
    (every operand but the ``-o`` image: its options' values can't be told from its source, so each counts) copies
    into the image it writes."""
    verb, rest = (words[0].lower(), words[1:]) if words else ("", [])
    if verb == "create":
        return [rest[i + 1] for i, w in enumerate(rest[:-1]) if w.lower() in ("-srcfolder", "-srcdir", "-srcdevice")]
    if verb == "makehybrid":
        out, skip = [], False
        for w in rest:
            if skip:
                skip = False
            elif w == "-o":
                skip = True
            elif not w.startswith("-"):
                out.append(w)
        return out
    return []


def _pkgutil(words: list[str]) -> tuple[list[str], list[str]]:
    """``pkgutil --flatten[-full] DIR PKG`` packs DIR; ``--expand[-full] PKG DIR`` opens PKG: (packed, opened)."""
    packed: list[str] = []
    opened: list[str] = []
    for i, w in enumerate(words[:-1]):
        if w in ("--flatten", "--flatten-full"):
            packed.append(words[i + 1])
        elif w in ("--expand", "--expand-full"):
            opened.append(words[i + 1])
    return packed, opened


# hdiutil's verbs that read an image's contents (mount it, copy it into another, read or rewrite its blocks), and the
# options of theirs that take a value. Every other operand counts as an image (one an unknown option's value
# would be is over-read, never missed), but a device URL (`ram://2048`).
_HDIUTIL_READS = {"attach", "mount", "convert", "imageinfo", "segment", "verify", "checksum", "compact", "resize",
                  "udifderez", "burn", "makehybrid"}  # fmt: skip
_HDIUTIL_VALUES = {"-mountpoint", "-mountroot", "-mountrandom", "-format", "-type", "-o", "-size", "-sectors",
                   "-imagekey", "-shadow", "-segmentsize", "-segmentcount", "-segmentname", "-volname",
                   "-fs", "-srcimagekey", "-tgtimagekey", "-drivekey", "-section", "-cacert", "-certificate",
                   "-pubkey", "-recover", "-align", "-layout", "-partitiontype", "-uid", "-gid", "-mode",
                   "-fsargs", "-owners"}  # fmt: skip
# makehybrid's own options that take a value: a name, a label, a number or a glob, never an image. Its path-valued
# ones (`-copyright-file`, `-eltorito-boot`, …) name a file it copies in, which _hdiutil_inputs judges as packed.
_HYBRID_VALUES = {"-hfs-volume-name", "-iso-volume-name", "-joliet-volume-name", "-udf-volume-name",
                  "-default-volume-name", "-application", "-preparer", "-publisher", "-system-id", "-udf-version",
                  "-hfs-startupfile-size", "-hide-hfs", "-hide-iso", "-hide-joliet", "-hide-udf", "-hide-all",
                  "-only-hfs", "-only-iso", "-only-joliet", "-only-udf"}  # fmt: skip
_HYBRID_FILES = {"-abstract-file", "-bibliography-file", "-copyright-file", "-eltorito-boot", "-hfs-blessed-directory",
                 "-hfs-openfolder"}  # fmt: skip


# `-encryption [AES-128|AES-256]`: its value is optional, so the next word is the image unless it names a cipher.
_HDIUTIL_CIPHERS = {"aes-128", "aes-256"}


def _hdiutil_images(words: list[str]) -> list[str | None]:
    """The images an hdiutil read verb opens: every operand after the verb that is no option's value (option names
    compare in any case, as hdiutil reads them). A ``file://`` URL is the path it names (:func:`_file_url_path`);
    ``ram://``, ``http://`` and ``https://`` name no file; a URL of any other scheme is judged as the path it
    spells. None is an image the gate can't place."""
    out: list[str | None] = []
    values = _HDIUTIL_VALUES | (_HYBRID_VALUES | _HYBRID_FILES if words and words[0].lower() == "makehybrid" else set())
    skip = False
    for i, w in enumerate(words[1:], 1):
        if skip:
            skip = False
        elif w.startswith("-"):
            nxt = words[i + 1].lower() if i + 1 < len(words) else ""
            skip = w.lower() in values or (w.lower() == "-encryption" and nxt in _HDIUTIL_CIPHERS)
        else:
            scheme, sep, rest = w.partition("://")
            if not sep:
                out.append(w)  # `file:/abs/kb.dmg` (one slash) is a relative name to hdiutil, as spelled
            elif scheme.lower() == "file":
                out.append(_file_url_path(rest))
            elif scheme.lower() not in ("ram", "http", "https"):
                out.append(w)
    return out


# What the shell may fill in or glob in a word, so a URL's host, path and query may end anywhere in what it becomes.
_EXPANDS = re.compile(r"[$`{}\\*?\[\]]")


# A jar call's text that the shell may turn into a word starting with `@` (an argfile): any expansion (`$a`, `$(…)`
# and backquotes, which may also split into new words), or a word that starts with a brace or a glob (`{@l,}`, `?l`).
_JAR_BUILT = re.compile(r"""[$`]|(?:^|\s)["']*[{*?\[]""")


# What in a command may feed a program's stdin: a redirect or a pipe (`<`, `<<`, `<<<`, `|`, `|&`), a process
# substitution written to (`cat p > >(hdiutil …)`), or a coprocess (`coproc hdiutil …; print -p …`).
_FEEDS_STDIN = re.compile(r"[<|]|>\(|coproc")


def _file_url_path(rest: str) -> str | None:
    """The file a ``file://`` URL names to hdiutil, given what follows ``file://``. hdiutil ignores the host
    (``file://foo/abs/kb.dmg`` and ``file://127.0.0.1/abs`` open ``/abs/kb.dmg``), drops a fragment
    (``kb.dmg#/../../x`` opens kb.dmg) and a query, decodes the path and stops at its first NUL
    (``kb.dmg%00/../x``). A URL the shell may fill in or glob (``file://x$V/kb.dmg``, ``file:///$V``,
    ``file:///v/kb.dmg?q``) may name any file once it has: None, which the gate can't place. A URL with no path
    (``file://kb.dmg``) is judged as the name it spells."""
    if _EXPANDS.search(rest):
        return None
    host, slash, path = rest.partition("/")
    path = (slash + path if slash else host).split("#", 1)[0]
    path = urllib.parse.unquote(path).split("\0", 1)[0]
    return "/" + path.lstrip("/") if path.startswith("/") else path


# zipsplit and zipcloak, which write a zip's members into new zips: their options that take a value.
_ZIP_TOOL_VALUES = {"zipsplit": {"-n", "-b"}, "zipcloak": {"-O", "--output-file", "-b", "--temp-path"}}


def _skip_values(words: list[str], values: set[str]) -> list[str]:
    """``words``' operands: every word that is no option and no option's value."""
    out: list[str] = []
    skip = False
    for w in words:
        if skip:
            skip = False
        elif w in values:
            skip = True
        elif not w.startswith("-"):
            out.append(w)
    return out


# jar's options, old style (`jar cvfm x.jar manifest dir`: keys first, their values after in order) or new
# (`jar --create --file x.jar -C dir .`); c and u write, x, t and d (--describe-module) read.
_JAR_KEY_VALUES = "fme"
_JAR_LONG = {"--create": "c", "--update": "u", "--extract": "x", "--list": "t", "--describe-module": "d",
             "--file": "f", "--manifest": "m", "--main-class": "e", "--module-version": "-", "--hash-modules": "-",
             "--module-path": "-", "--release": "-", "--date": "-", "--dir": "-"}  # fmt: skip


def _jar(words: list[str]) -> tuple[str, str | None, list[str]]:
    """A ``jar`` call read: its mode letters, its ``f`` archive, and what it packs (each ``-C`` folder's file joined
    to it, and the ``m`` manifest)."""
    modes = ""
    archive: str | None = None
    inputs: list[str] = []
    pending: list[str] = []  # the keys whose values come next, in order

    def value(key: str, v: str) -> None:
        nonlocal archive
        if key == "f":
            archive = v
        elif key == "m":
            inputs.append(v)

    i = 0
    if words and not words[0].startswith("-") and re.fullmatch(r"[A-Za-z0-9]+", words[0]):  # old style
        modes, i = words[0], 1
        pending = [k for k in words[0] if k in _JAR_KEY_VALUES]
    chdir: str | None = None
    while i < len(words):
        w = words[i]
        i += 1
        if pending:
            value(pending.pop(0), w)
        elif w == "-C" and i < len(words):
            chdir, i = words[i], i + 1
        elif w.startswith("--"):
            flag, eq, v = w.partition("=")
            key = _JAR_LONG.get(flag if flag in _JAR_LONG else (_long_option(flag, _JAR_LONG) or ""), "")
            if key in ("f", "m", "e", "-"):
                if not eq and i < len(words):
                    v, i = words[i], i + 1
                value(key, v)
            else:
                modes += key
        elif w.startswith("-") and w != "-":
            for j, ch in enumerate(w[1:], 1):
                if ch in _JAR_KEY_VALUES or ch == "p":  # -p: --module-path
                    v = w[j + 1 :]
                    if not v and i < len(words):
                        v, i = words[i], i + 1
                    value(ch, v)
                    break
                modes += ch
        else:
            inputs.append(w if chdir is None or w.startswith("/") else posixpath.join(chdir, w))
            chdir = None
    return modes, archive, inputs


# The CLIs of Python's zipfile and tarfile modules: a mode option (`-c`/`--create NAME FILE…`, `-e`/`--extract`,
# `-l`/`--list`, `-t`/`--test`), long options by any unique prefix (argparse's), and the options that take a value.
_PY_ARCHIVE_MODES = {"--create": "c", "--extract": "e", "--list": "l", "--test": "t"}
_PY_ARCHIVE_VALUES = {"--metadata-encoding", "--filter"}
# zipapp's: `python -m zipapp SOURCE [-o OUT] [-p PY] [-m MAIN] [-c] [--info]`.
_ZIPAPP_VALUES = {"-o": "--output", "-p": "--python", "-m": "--main"}


def _long_option(flag: str, names: Iterable[str]) -> str | None:
    """The long option ``flag`` spells, argparse-style: itself or a unique prefix of one of ``names``."""
    found = [n for n in names if n.startswith(flag)] if len(flag) > 2 else []
    return found[0] if len(found) == 1 else None


def _python_archive(words: list[str]) -> tuple[str, list[str]]:
    """``python -m zipfile|tarfile ARGS`` read: its mode letter (``c``, ``e``, ``l``, ``t``; empty with none) and
    its operands, in order (for ``c`` the archive it writes, then what it archives; else the archive first)."""
    mode = ""
    operands: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        i += 1
        if w == "--":
            operands += words[i:]
            break
        if w.startswith("--"):
            flag, eq, value = w.partition("=")
            full = _long_option(flag, [*_PY_ARCHIVE_MODES, *_PY_ARCHIVE_VALUES])
            if full in _PY_ARCHIVE_MODES:
                mode = mode or _PY_ARCHIVE_MODES[full]
                operands += [value] if eq else []
            elif full in _PY_ARCHIVE_VALUES and not eq:
                i += 1
        elif w.startswith("-") and w != "-":
            for j, ch in enumerate(w[1:], 1):
                if ch in "celt":  # a mode: the rest of the cluster is its first value (`-cx.zip`)
                    mode = mode or ch
                    operands += [w[j + 1 :]] if w[j + 1 :] else []
                    break
        else:
            operands.append(w)
    return mode, operands


def _zipapp_source(words: list[str]) -> str | None:
    """The source ``python -m zipapp`` packs (a folder, or an archive it copies); None for ``--info`` or none."""
    i = 0
    source: str | None = None
    while i < len(words):
        w = words[i]
        i += 1
        flag, eq, _value = w.partition("=")
        if w == "--":
            return words[i] if source is None and i < len(words) else source
        if flag.startswith("--"):
            full = _long_option(flag, [*_ZIPAPP_VALUES.values(), "--compress", "--info", "--help"])
            if full == "--info":
                return None
            i += 1 if full in _ZIPAPP_VALUES.values() and not eq else 0
        elif w.startswith("-") and w != "-":
            for j, ch in enumerate(w[1:], 1):  # `-co x.pyz`, `-cm a:b`, `-ox.pyz`: o, p and m take a value
                if f"-{ch}" in _ZIPAPP_VALUES:
                    i += 0 if w[j + 1 :] else 1
                    break
        elif source is None:
            source = w
    return source


# Programs that never print or pass on what is in a file their operands name: they make, remove, rename or stamp
# it, test or print its name, or print text they are given. Every other program the gate has no model for may read
# any operand it is given (unmodelled_program).
_NO_CONTENT = frozenset({
    "echo", "printf", "print", "true", "false", ":", "test", "[", "[[", "mkdir", "rmdir", "rm", "unlink", "touch",
    "chmod", "chown", "chgrp", "chflags", "truncate", "shred", "basename", "dirname", "realpath",
    "readlink", "pwd", "sleep", "wait", "kill", "pkill", "pgrep", "ps", "which", "whence", "where", "type",
    "hash", "command", "printenv", "env", "id", "whoami", "hostname", "uname", "sw_vers", "seq", "yes", "expr",
    "tput", "clear", "mktemp", "umask", "ulimit", "pathchk", "getconf", "nproc", "uptime", "tee",
    "tr",  # reads only stdin: its operands are character sets, and a here-document it gets is data, not a program
})  # fmt: skip
# The programs live_run judges by name on top of raw_read's readers and scout.kb.other_reads' models.
_JUDGED_ELSEWHERE = frozenset({"git", "scoutctl", "security", "ssh", "mosh", "xargs", "find", "bfs", "sqlite3",
                               "sqlite", "git-safe-commit.sh"})  # fmt: skip


# Programs no read model covers whose only reads of a file's content go through some options: their values are
# judged as unmodelled operands, and nothing else they are given (`date -r F` only looks at F's time).
_OPTION_READS: dict[str, frozenset[str]] = {"date": frozenset({"-f", "--file"})}


def option_reads(name: str, args: list[str]) -> list[str] | None:
    """The words of an unmodelled program's call that it may read, when it reads only through some options
    (:data:`_OPTION_READS`): each option's value (`-f F`, `-fF`, `--file=F`); None for any other program."""
    options = _OPTION_READS.get(program_name(name))
    if options is None:
        return None
    out: list[str] = []
    for i, word in enumerate(args):
        plain = word.replace("\ue005", "$")
        if plain in options and i + 1 < len(args):
            out.append(args[i + 1])
        for option in options:
            if option.startswith("--") and plain.startswith(option + "="):
                out.append(word[len(option) + 1 :])
            elif not option.startswith("--") and plain.startswith(option) and len(plain) > len(option):
                out.append(word[len(option) :])
    return out


def unmodelled_program(name: str) -> bool:
    """Whether ``name`` (a command word's program, as :func:`_command_name` reads it) is one no read model covers:
    not one of this module's readers, archivers or compressors, not one :mod:`scout.kb.other_reads` models (copies,
    moves, senders, interpreters, sed, awk, perl, sqlite), not a shell word or prefix, and not one known to read no
    file's content (:data:`_NO_CONTENT`). Such a program (`aa archive -d DIR`, `hdiutil create -srcfolder DIR`) may
    read every operand it is given, so live_run judges each one (live_run.UNMODELLED)."""
    from scout.kb.other_reads import _MOVES, COPY_PROGRAMS, NAMES
    from scout.kb.program_reads import INTERPRETER

    folded = program_name(name)
    if not folded or folded in SHELL_ONLY or name in SHELL_ONLY or folded in _PREFIX_WORDS or folded in _KEYWORDS:
        return False
    known = (_READ_COMMANDS, _ARCHIVERS, _COMPRESSORS, NAMES, _MOVES, COPY_PROGRAMS, _NO_CONTENT, _JUDGED_ELSEWHERE)
    if any(folded in table for table in known) or _ALIASES.get(folded, folded) in _READ_COMMANDS:
        return False
    return INTERPRETER.fullmatch(folded) is None and re.fullmatch(r"perl[0-9.]*", folded) is None


def _archive_reads(name: str, args: list[str]) -> list[str | None]:
    """The archives (or compressed files that may hold one) whose members this command reads; :data:`_STDIN` for one
    it reads from stdin or from where it doesn't say. Empty for a call that reads no archive (``tar -czf out docs``,
    ``7z a``, ``gzip x.log``)."""
    words = _plain_args(args)
    flags, plain = _split_args(words)
    if name in ("unzip", "zipinfo"):
        archive, skip = None, False
        for w in words:
            if skip:
                skip = False
            elif w in ("-d", "-P"):
                skip = True
            elif w == "-x":
                break
            elif not w.startswith("-"):
                archive = w
                break
        return [archive] if archive else []
    if name == "zipgrep":  # `zipgrep [egrep options] PATTERN FILE [members]`
        return [plain[1] if len(plain) > 1 else _STDIN]
    if name == "funzip":
        return [plain[0] if plain else _STDIN]
    if name in ("tar", "bsdtar", "gtar"):
        tar = _Tar(words)
        out: list[str | None] = list(tar.copied)
        if tar.reads:
            out.append(tar.archive if tar.found and tar.archive != "-" else _STDIN)
        return out
    if name in ("7z", "7za", "7zz", "7zr"):
        if not plain or plain[0].lower() not in ("x", "e", "l", "t", "h"):  # 7z lower-cases its command
            return []
        archives: list[str | None] = [p for p in plain[1:] if not p.startswith("-")]
        return archives[:1] or [_STDIN]
    if name == "ditto":
        if not _ditto_extracts(flags):
            return []
        sources: list[str | None] = list(plain[:-1])
        return sources or [_STDIN]
    if name in ("cpio", "bsdcpio"):
        if not any(re.fullmatch(r"-[A-Za-z]*[it][A-Za-z]*", f) or f in ("--extract", "--list") for f in flags):
            return []
        archive = _flag_value(words, {"-F", "-I", "--file"})
        return [archive or _STDIN]
    if name == "pax":
        if "w" in _pax_modes(flags):
            return []  # -w writes an archive from files, -rw copies them: see _archive_inputs
        return [_flag_value(words, {"-f"}) or _STDIN]  # -r extracts (`-s` can send members anywhere), none lists
    if name == "xar":
        modes, archive, _operands = _xar(words)
        return [archive or _STDIN] if "x" in modes or "t" in modes else []
    if name in ("zipfile", "tarfile"):  # python -m: -e extracts, -l lists, -t tests (`-l` prints members' names)
        mode, operands = _python_archive(words)
        return [] if mode in ("", "c") else [operands[0] if operands else _STDIN]
    if name == "aa":
        verb, _folders, aa_archive, _unknown = _aa(words)
        return [aa_archive or _STDIN] if verb in _AA_READS else []
    if name == "pkgutil":  # `pkgutil --expand kb.pkg out`
        return list(_pkgutil(words)[1])
    if name == "hdiutil":  # `hdiutil attach|convert|… IMAGE …`: its images
        images = _hdiutil_images(words)  # makehybrid's: an image, or a folder the judge leaves to _archive_inputs
        return images if words and words[0].lower() in _HDIUTIL_READS else []
    if name in _ZIP_TOOL_VALUES:  # `zipsplit -b out kb.zip`, `zipcloak -O out.zip kb.zip`: copies its members
        zip_operands: list[str | None] = list(_skip_values(words, _ZIP_TOOL_VALUES[name]))
        return zip_operands[:1] or [_STDIN]
    if name == "jar":
        modes, jar_archive, _inputs = _jar(words)
        return [jar_archive or _STDIN] if any(m in modes for m in "xtd") else []
    if name == "zipapp":  # a source that is an archive is copied into the new one, members and all
        source = _zipapp_source(words)
        return [source] if source is not None and (_archive(source) or source.lower().endswith(".pyz")) else []
    if name in _COMPRESSORS:
        if not _compressor_decompresses(name, flags):
            return []
        files: list[str | None] = [p for p in plain if p != "-" and not _one_file(p)]
        return files if any(p != "-" for p in plain) else [_STDIN]  # `kb.tgz` holds an archive; `x.log.gz` x.log
    return []


def _ditto_extracts(flags: list[str]) -> bool:
    return any(re.fullmatch(r"-[A-Za-z]*x[A-Za-z]*", f) for f in flags)


def _pax_modes(flags: list[str]) -> str:
    return "".join(f[1:] for f in flags if re.fullmatch(r"-[A-Za-z]+", f))


def _compressor_decompresses(name: str, flags: list[str]) -> bool:
    return name in _DECOMPRESSORS or any(
        re.fullmatch(r"-[A-Za-z0-9]*[dtl][A-Za-z0-9]*", f) or f in ("--decompress", "--uncompress", "--test", "--list")
        for f in flags
    )


_ZIP_VALUES = {"-b", "-n", "-t", "-tt", "-P", "-Z", "-O", "--out", "-s", "-sp", "-ll", "--temp-path", "--suffixes",
               "--password", "--compression-method"}  # fmt: skip
_PAX_VALUES = {"-f", "-s", "-x", "-b", "-o", "-p", "-U", "-G", "-T", "-B", "-E"}


def _archive_inputs(name: str, args: list[str]) -> tuple[list[str], bool]:
    """The files a command reads to write an archive or compress, judged as a recursive read's roots, and whether it
    takes a list of files on stdin (``| cpio -o``, ``| pax -w``, ``tar -T -``, ``zip -@``): fed, as by xargs. A
    file list the gate can't see (``tar -T list``) is :data:`_UNSEEN`. ``([], False)`` for a call that writes none."""
    words = _plain_args(args)
    flags, plain = _split_args(words)
    if name in ("tar", "bsdtar", "gtar"):
        tar = _Tar(words)
        if not tar.writes:
            return [], False
        unseen = [_UNSEEN for t in tar.lists if t != "-"]
        return [i for i in tar.inputs if i != "-"] + unseen, "-" in tar.lists
    if name == "zip":
        out, skip, archive_seen = [], False, False
        for w in words:
            if skip:
                skip = False
            elif w in _ZIP_VALUES:
                skip = True
            elif w in ("-x", "-i", "--exclude", "--include"):
                break  # the patterns that follow only narrow what is added
            elif w.startswith("-"):
                continue
            elif not archive_seen:
                archive_seen = True  # the archive it writes
            else:
                out.append(w)
        return out, "-@" in flags or any(re.fullmatch(r"-[A-Za-z]*@[A-Za-z]*", f) for f in flags)
    if name in ("7z", "7za", "7zz", "7zr"):
        if not plain or plain[0].lower() not in ("a", "u"):
            return [], False
        return [p for p in plain[2:] if not p.startswith("@")] + [_UNSEEN for p in plain[2:] if p.startswith("@")], \
            False  # fmt: skip
    if name == "ditto":  # `ditto [-c -k] src… dst`: copies or archives its sources
        return ([] if _ditto_extracts(flags) else plain[:-1]), False
    if name in ("cpio", "bsdcpio"):
        lists = any(re.fullmatch(r"-[A-Za-z]*[op][A-Za-z]*", f) or f in ("--create", "--pass-through") for f in flags)
        return [], lists
    if name == "pax":
        modes = _pax_modes(flags)
        if "w" not in modes:
            return [], False
        operands, skip = [], False
        for w in words:
            if skip:
                skip = False
            elif w in _PAX_VALUES:
                skip = True
            elif not w.startswith("-"):
                operands.append(w)
        if "r" in modes:
            operands = operands[:-1]  # -rw: the last is the folder it copies into
        return operands, not operands
    if name == "xar":  # `xar -cf x.xar .`: what it archives, from the folder it runs in
        modes, _archive, operands = _xar(words)
        return (operands if "c" in modes else []), False
    if name in _PKG_INPUTS:  # `pkgbuild --root . …`, `productbuild --root . / x.pkg`: the folders it packs
        return _option_values(words, _PKG_INPUTS[name]), False
    if name == "aa":  # `aa archive -d . -o x.aar`: the folder it packs, the one it runs in without -d
        verb, folders, _aa_archive, _unknown = _aa(words)
        return ((folders or ["."]) if verb in _AA_WRITES else []), False
    if name == "hdiutil":  # `hdiutil create -srcfolder . x.dmg`, `hdiutil makehybrid -o x.iso .`
        return _hdiutil_inputs(words), False
    if name == "pkgutil":  # `pkgutil --flatten . x.pkg`
        return _pkgutil(words)[0], False
    if name == "jar":  # `jar cf x.jar .`, `jar --create --file x.jar -C knowledge-base .`
        modes, _jar_archive, jar_inputs = _jar(words)
        return (jar_inputs if "c" in modes or "u" in modes else []), False
    if name in ("zipfile", "tarfile"):  # python -m zipfile -c x.zip FILE…: the files and folders it archives
        mode, operands = _python_archive(words)
        return (operands[1:] if mode == "c" else []), False
    if name == "zipapp":  # python -m zipapp SOURCE: the folder it packs
        source = _zipapp_source(words)
        return ([source] if source is not None else []), False
    if name in _COMPRESSORS:
        return [p for p in plain if p != "-"], False
    return [], False


def _one_file(path: str) -> bool:
    """A compressed file that holds one plain file, by its name: ``<stem>.<ext>.<compression>`` with ``ext`` no
    archive's (``x.log.gz``, ``notes.md.bz2``). Anything else a decompressing read opens (``kb.tgz``, ``kb.gz``, a
    tarball named ``backup/kbdump``, a glob) may be an archive."""
    name = posixpath.basename(_unquoted(path)).lower()
    if _GLOB_CHARS.search(name) or "$" in name or "`" in name:
        return False
    suffix = next((c for c in _COMPRESSED_SUFFIXES if name.endswith("." + c)), None)
    if suffix is None:
        return False
    stem, dot, ext = name[: -len(suffix) - 1].rpartition(".")
    return bool(dot and stem and ext) and ext not in _ARCHIVE_SUFFIXES and ext not in _COMPRESSED_SUFFIXES


def _archive_in_vault(path: str | None, here: str | None, vault: str | None, env: Mapping[str, str],
                      local: Mapping[str, str]) -> bool:  # fmt: skip
    """Whether an archive may hold notes: it is in the vault, or the gate can't place it (stdin, ``$VAR``, a
    relative path from an unknown folder, no vault known, a path that won't resolve). Placed as the gate places a
    ``cat`` operand: by its real path and by file identity, so a link into the vault spelled from outside it
    (``~/link.zip`` → ``Vault/kb.zip``) and another letter case of the vault's name count as in it. A glob is
    placed by the folder it expands in, and counts when the vault is below that folder."""
    if path is None or vault is None:
        return True
    word = _expand(path, env, local)
    if word == _UNKNOWN:
        return True
    folder = _root_folder(word) if _GLOB_CHARS.search(word) else word
    if not folder.startswith("/"):
        if here is None:
            return True
        folder = posixpath.join(here, folder)
    folder = posixpath.normpath(folder)
    norm = posixpath.normpath(vault)
    if folder == norm or folder.startswith(norm.rstrip("/") + "/") or norm.startswith(folder.rstrip("/") + "/"):
        return True
    try:
        target, root = Path(folder).resolve(), Path(vault).resolve()
        if target == root or root in target.parents or target in root.parents:
            return True
        return any(anc.exists() and os.path.samefile(anc, root) for anc in (target, *target.parents))
    except (OSError, RuntimeError):  # a link loop, a folder it may not look in: can't place it
        return True


def _plain_folder(path: str, here: str | None, env: Mapping[str, str], local: Mapping[str, str]) -> bool:
    """Whether ``path`` is an existing folder that is no disk image. makehybrid opens anything else as an image,
    whatever its name (a dmg named ``kb.dat``, or ``kbnoext``, or a link to one), and a sparse bundle (a folder
    named ``.sparsebundle``, or holding its ``bands`` and ``Info.plist``) is an image too. False for what the
    gate can't place."""
    word = _expand(path, env, local)
    if word == _UNKNOWN or _GLOB_CHARS.search(word):
        return False
    if not word.startswith("/"):
        if here is None:
            return False
        word = posixpath.join(here, word)
    try:
        bundle = word.rstrip("/").lower().endswith(".sparsebundle") or any(
            os.path.lexists(posixpath.join(word, part)) for part in ("bands", "Info.plist")
        )
        return os.path.isdir(word) and not bundle
    except OSError:
        return False


def _bare(word: str) -> str:
    """A command word's own program name, folded but not read through an alias (``zgrep`` stays ``zgrep``)."""
    return program_name(posixpath.basename(_unquoted(word)))


def _stdin_source(segment: str) -> str | None:
    """The file a segment's ``< file`` reads stdin from, unquoted; None when there is none."""
    m = _REDIRECT_IN.search(segment)
    return _unquoted(m.group(1)) if m else None


def _filtered(rec: _Recursive, filters: list[str], types: list[str] | None = None) -> _Recursive | None:
    """None when a file filter keeps the search out of the KB, root or no root: ``--include=*.py``,
    ``-g '*.py'``, ``-g 'docs/*.md'``, ``rg -t py``. A filter bounds the search only if it can't
    match a KB file (``*people*``, ``*.m?``, ``*.{md,txt}``, ``*.MD`` and ``*.yaml`` all can).
    ripgrep ignores ``-t`` when an include glob is given (``rg -t py -g '*.md'`` searches notes), so
    the types bound the search only when there is no include glob."""
    if filters and not any(_kb_filter(f) for f in filters):
        return None
    if types and not filters and not any(t.strip("\"'") in _KB_RG_TYPES for t in types):
        return None
    return rec


def _glob_regex(glob: str) -> re.Pattern[str]:
    """A ripgrep-style glob as a regex, ignoring case: ``**`` crosses folders, ``*`` and ``?`` don't,
    ``{a,b}`` is either."""
    out, i, depth = [], 0, 0
    while i < len(glob):
        c = glob[i]
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
            if glob.startswith("/", i):
                i += 1
                out.append("/?")
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            end = glob.find("]", i + 1)
            if end < 0:
                out.append(re.escape(c))
            else:
                body = glob[i + 1 : end].replace("\\", "\\\\")
                out.append("[" + ("^" + body[1:] if body.startswith("!") else body) + "]")
                i = end
        elif c == "{":
            depth += 1
            out.append("(?:")
        elif c == "}" and depth:
            depth -= 1
            out.append(")")
        elif c == "," and depth:
            out.append("|")
        else:
            out.append(re.escape(c))
        i += 1
    try:
        return re.compile("".join(out) + ")" * depth, re.IGNORECASE)
    except re.error:
        return re.compile(".*")  # a glob the gate can't read bounds nothing


def _may_match_kb(glob: str) -> bool:
    """Whether a file filter could match a KB file: tried on file names built from its own words
    (``*people*`` → ``people.md``), in each format the KB keeps (:data:`KB_FILE_EXTENSIONS`), under
    each KB folder; by file name for a glob with no ``/``."""
    g = glob.strip("\"'").removeprefix("!")
    words = [w for w in re.findall(r"[A-Za-z0-9_-]+", g) if w.lower() not in KB_FILE_EXTENSIONS]
    stems = {"x", *(s for w in words for s in (w, f"{w}x", f"x{w}", f"x{w}x"))}
    names = {f"{stem}.{ext}" for stem in stems for ext in KB_FILE_EXTENSIONS}
    rx = _glob_regex(g)
    if "/" not in g:
        return any(rx.fullmatch(n) for n in names)
    paths = (f"{kb}/{sub}{n}" for kb in KB_DIRS for sub in ("", "x/", "projects/x/") for n in names)
    return any(rx.fullmatch(p) for p in paths)


def _split_args(args: list[str]) -> tuple[list[str], list[str]]:
    """``(flags, positionals)``: after ``--`` every word is a positional (``grep -r -- --no-verify x``)."""
    flags: list[str] = []
    plain: list[str] = []
    ended = False
    for a in args:
        if ended or not a.startswith("-"):
            plain.append(a)
        elif a == "--":
            ended = True
        else:
            flags.append(a)
    return flags, plain


def _flag_values(args: list[str], takes_value: set[str]) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args[:-1]) if a in takes_value]


_UNKNOWN = "\0unknown"


def _expand(word: str, env: Mapping[str, str], local: Mapping[str, str]) -> str:
    """``word`` with quotes gone and ``~``, ``$HOME``, ``$VAR`` put in from the command's own
    assignments or the run's environment; :data:`_UNKNOWN` when part of it can't be known."""
    word = word.strip("\"'")
    if word == "~" or word.startswith("~/"):
        home = env.get("HOME")
        if not home:
            return _UNKNOWN
        word = home + word[1:]

    def put(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(2)
        return local.get(name) or env.get(name) or _UNKNOWN

    word = re.sub(r"\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)", put, word)
    return _UNKNOWN if _UNKNOWN in word or "$" in word or "`" in word else word


def _root_folder(word: str) -> str:
    """A root argument as a folder: a glob stands for the folder it expands in (``*`` → ``.``)."""
    parts = word.split("/")
    for i, part in enumerate(parts):
        if any(c in part for c in "*?["):
            return "/".join(parts[:i]) or ("/" if word.startswith("/") else ".")
    return word


def _cd(
    cwd: str | None, target: str, env: Mapping[str, str] | None = None, local: Mapping[str, str] | None = None
) -> str | None:
    """The shell's folder after ``cd target`` from ``cwd``; None when the gate can't tell."""
    target = _expand(target, env or {}, local or {})
    if target == _UNKNOWN or not target or target == "-" or "\x01" in target:  # \x01: a substitution's output
        return None
    if target.startswith("/"):
        return posixpath.normpath(target)
    return None if cwd is None else posixpath.normpath(posixpath.join(cwd, target))


def _spelling(name: str) -> str:
    return name.replace("_", "-")


def _reaches_kb(folder: str, vault: str, rec: _Recursive) -> bool:
    """Whether a recursive read rooted at ``folder`` (absolute) gets to a KB note, as the Grep
    tool's rule has it (``_covers_kb``): rooted at the vault or above, at a KB folder's parent
    (``action-items`` holds ``context/``), or inside the KB. A read of names only counts from
    the vault or above, or inside the KB."""
    folder = posixpath.normpath(folder)
    for kb_dir in KB_DIRS:
        target = posixpath.join(vault, kb_dir)
        # `knowledge-base` and `knowledge_base` are two spellings of one folder: excluding either excludes both.
        names = {_spelling(kb_dir), _spelling(posixpath.basename(kb_dir))}
        if any(ex and _spelling(ex.rstrip("/*")) in names for ex in rec.excluded):
            continue
        if folder == target or folder.startswith(target + "/"):
            return rec.depth is None or rec.depth >= 1
        if not (target.startswith(folder.rstrip("/") + "/")):
            continue
        at_or_above_vault = vault == folder or vault.startswith(folder.rstrip("/") + "/")
        if not rec.content and not at_or_above_vault:
            continue  # a name listing from a KB folder's parent (`find action-items`)
        # The note files sit one level below the KB folder.
        below = len(posixpath.relpath(target, folder).split("/")) + 1
        if rec.depth is None or rec.depth >= below:
            return True
    return False


_STATEMENTS = re.compile(r"&&|\|\||;|\n|(?<![<>&|])&(?![>&])")
_PIPE = re.compile(r"(?<!\|)\|(?!\|)")
_GIT_GLOBAL_VALUES = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix"}
_GIT_READS = {"show", "diff", "grep", "blame", "annotate", "cat-file", "whatchanged", "difftool"}


def _git(args: list[str]) -> tuple[str | None, list[str], list[str]]:
    """``(subcommand, its args, -C folders)`` of a ``git`` call, past git's own options
    (``--no-pager``, ``-P``, ``-c k=v``, ``-C dir``, ``--git-dir=…``). The subcommand is folded to lower case:
    git itself refuses ``git SHOW``, so a gate that reads it as ``show`` only ever over-denies."""
    chdirs: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in _GIT_GLOBAL_VALUES and i + 1 < len(args):
            if a == "-C":
                chdirs.append(args[i + 1])
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            return fold(a), args[i + 1 :], chdirs
    return None, [], chdirs


def _git_reads(sub: str | None, args: list[str]) -> bool:
    if sub in _GIT_READS:
        return True
    return sub == "log" and any(a in ("-p", "-u", "--patch") or a.startswith("--patch") for a in args)


def raw_kb_read(
    command: str,
    *,
    in_kb: bool = False,
    cwd: str | None = None,
    vault: str | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Does this shell command read ``knowledge-base/`` or ``action-items/context/`` around ``scoutctl kb``?

    Each shell segment is judged by its command word, after prefixes (``xargs``, ``sudo``,
    ``timeout -s KILL 10``), assignments and shell keywords (``do``, ``then``): a reading command
    (``/bin/cat`` too) with a KB path among its operands, quoted or not, or run after ``cd``,
    ``pushd`` or ``env -C`` into the KB (``in_kb``: the shell starts there); one that reads a
    variable the command filled with a KB path or with ``scoutctl kb``'s output (``f=knowledge-base/x;
    wc -c $f``, ``for f in $(scoutctl kb files); do wc -c "$f"``), or a command substitution that
    runs it (``cat $(scoutctl kb files)``); one ``xargs`` feeds from a pipe that carries KB paths;
    ``git show|diff|grep|blame|log -p`` with a KB path, past git's own options; an input
    redirection from a KB path (``wc -c <knowledge-base/x``); ``sh -c``/``eval`` of a program
    that does any of this; and the readers :mod:`scout.kb.other_reads` knows (a copy or an archive out
    of the KB, ``diff -r``, ``dd if=``, ``source``, sed's ``r``, awk's ``getline <``, perl's ``open``).
    With ``cwd`` and ``vault`` (absolute, as the gate knows them), a recursive read that gets to a KB
    note (``rg x``, ``grep -r x action-items``, ``git grep x``, ``find .``, ``tar cf - .``) counts too;
    ``env`` puts in ``~`` and ``$VAR``. ``scoutctl …`` segments and quoted commit messages never count.

    Known gaps, none of which main denied: ``xargs`` fed by a command that prints no KB path
    (``ls | xargs rg x`` from the vault); ``cd action-items && cat context/x.md`` (the shell
    pre-filter sees no KB word); and a vault reached through a symlink, spelled with ``~``.
    """
    env = env or {}
    # The command as written, with each `\<newline>` joined as zsh joins it (`ca\<NL>t knowledge-base/a.md` is
    # `cat`), and with `$'…'` decoded (`$'gr\x65p' -r TODO .` is grep): a read any of them makes counts. The
    # written form stays judged, since a join inside a comment or a quoted here-document would hide what follows.
    # Each also with a separator after a `[[ … ]]` test that a command follows with none (`if [[ -n x ]] rg x`).
    from scout.kb.live_run import zsh_ended_tests  # live_run imports this module

    joined = join_continuations(command)
    texts = (command, joined, _decode_ansi_c(joined))
    for text in dict.fromkeys((*texts, *(zsh_ended_tests(t)[0] for t in texts))):
        if _raw_kb_read(text, in_kb, cwd, vault, env):
            return True
    return False


def _raw_kb_read(command: str, in_kb: bool, cwd: str | None, vault: str | None, env: Mapping[str, str]) -> bool:
    command = _MESSAGE_ARG.sub(r"\1 ''", command)
    if _judge(command, in_kb, cwd, vault, env):
        return True
    # As zsh ends each substitution, and as bash 3.2 does.
    for expanded in {_with_kb_paths(command), _with_kb_paths(command, bash=True)} - {command}:
        if _judge(expanded, in_kb, cwd, vault, env):
            return True
    return _judge_recursive(command, in_kb, cwd, vault, env) or _judge_other(command, in_kb, cwd, vault, env)


_COMMENT_STARTS = ("", " ", "\t", "\n", ";", "&", "|", "(")  # what may come before a `#` that starts a word


def _comment_after(chunks: list[str]) -> bool:
    """Whether a ``#`` after ``chunks`` (what the word or line holds so far) starts a comment: nothing yet, or one of
    :data:`_COMMENT_STARTS` no backslash escapes (``echo \\ #x; cat …`` has none: #911 review, round 8, B2)."""
    if not chunks:
        return True
    last = chunks[-1]
    return last[-1:] in _COMMENT_STARTS and not (len(last) == 2 and last[0] == "\\")


def join_continuations(command: str) -> str:
    """``command`` with each backslash-newline outside single quotes (and ``$'…'``) removed, as zsh reads a line
    continuation: ``gr\\<NL>ep`` is ``grep``. A ``#`` comment is left as written up to its raw newline (a backslash
    in it is literal). Here-documents are not told apart, so callers judge the written command too."""
    if "\\\n" not in command:
        return command
    out: list[str] = []
    i, n = 0, len(command)
    quote: str | None = None
    while i < n:
        c = command[i]
        if quote == "'":
            out.append(c)
            quote = None if c == "'" else quote
            i += 1
        elif quote == "$'":
            if c == "\\" and i + 1 < n:
                out.append(command[i : i + 2])
                i += 2
                continue
            out.append(c)
            quote = None if c == "'" else quote
            i += 1
        elif c == "\\" and i + 1 < n:
            if command[i + 1] != "\n":
                out.append(command[i : i + 2])
            i += 2  # `\<newline>`: both go, in double quotes too
        else:
            if quote is None and c == "#" and _comment_after(out):
                # A comment ends at the next raw newline, a backslash before it and all: zsh's lexer cuts it
                # before any continuation, so `true # \<NL>cat x` runs cat.
                end = command.find("\n", i)
                end = n if end < 0 else end
                out.append(command[i:end])
                i = end
                continue
            if quote == '"':
                quote = None if c == '"' else quote
            elif command.startswith("$'", i):
                quote = "$'"
                out.append("$")
                i += 1
                c = "'"
            elif c in "'\"":
                quote = c
            out.append(c)
            i += 1
    return "".join(out)


def _decode_ansi_c(command: str) -> str:
    """``command`` with each ``$'…'`` outside other quotes decoded into a plain single-quoted word (``$'gr\\x65p'``
    → ``'grep'``), as live_run reads them. An even run of ``$`` before it (bash's ``$$``) is left as written."""
    if "$'" not in command:
        return command
    from scout.kb.live_run import _unescape  # live_run imports this module

    out: list[str] = []
    i, n = 0, len(command)
    quote: str | None = None
    while i < n:
        c = command[i]
        if quote is not None:
            if c == "\\" and quote == '"' and i + 1 < n:
                out.append(command[i : i + 2])
                i += 2
                continue
            out.append(c)
            quote = None if c == quote else quote
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(command[i : i + 2])
            i += 2
            continue
        if command.startswith("$'", i):
            run = len(command[: i + 1]) - len(command[: i + 1].rstrip("$"))
            if run % 2 == 1:
                j = i + 2
                while j < n and command[j] != "'":
                    j += 2 if command[j] == "\\" else 1
                decoded = _unescape(command[i + 2 : j])
                out.append("'" + decoded.replace("'", "'\\''") + "'")
                i = j + 1
                continue
        if c in "'\"":
            quote = c
        out.append(c)
        i += 1
    return "".join(out)


_FED_PROBE = "knowledge-base/x.md"  # a KB path, for what xargs hands a sender from a pipe that carries them


def _fed_sender_reads(name: str, raw: list[str], args: list[str]) -> bool:
    """Whether a sender (:data:`scout.kb.other_reads.SENDERS`) that ``xargs`` feeds reads the file it is handed:
    ``raw`` is the segment's words, ``args`` the sender's. A KB path goes where ``-I``'s word is, or last."""
    from scout.kb.other_reads import SENDERS, other_reads

    if name not in SENDERS:
        return False
    marker = None
    for i, word in enumerate(raw[:-1]):
        if word in ("-I", "-J"):
            marker = raw[i + 1]
        elif re.fullmatch(r"-[IJ].+", word):
            marker = word[2:]
        elif word in ("-i", "--replace"):
            marker = "{}"
        if marker is not None:
            break
    words = [_unquoted(a) for a in args]
    words = [w.replace(marker, _FED_PROBE) for w in words] if marker else [*words, _FED_PROBE]
    found = other_reads(name, words)
    return found is not None and any(_names_kb(w) for w in [*(w for w, _ in found.reads), *found.literal])


def _scoutctl_reads_kb(args: list[str]) -> bool:
    """A scoutctl call whose ``--file``/``--<what>-file`` names the KB (:func:`scout.kb.other_reads.scoutctl_reads`):
    scoutctl reads that path raw, past ``scoutctl kb``'s labels (review of #913)."""
    from scout.kb.other_reads import scoutctl_reads

    return any(_names_kb(word) for word in scoutctl_reads(args))


def _judge(command: str, in_kb: bool, cwd: str | None, vault: str | None, env: Mapping[str, str]) -> bool:
    """Every rule but the recursive-read one, on main's split (which also splits inside quotes, so
    every command main denied is still denied)."""
    tainted = _kb_variables(command)
    local = _local_values(command)
    here = posixpath.normpath(cwd) if cwd else None
    for statement in _STATEMENTS.split(command):
        upstream_kb = False
        for piece in _PIPE.split(statement):
            for segment in _SEGMENTS.split(piece):
                raw = segment.split()
                if raw and raw[0].rsplit("/", 1)[-1] == "scoutctl":
                    if _scoutctl_reads_kb(raw[1:]):
                        return True
                    continue
                if _KB_REDIRECT.search(segment):
                    return True
                stripped = _strip(raw)
                words = stripped.words
                if not words:
                    continue
                name, args = _command_name(words[0]), words[1:]
                rest = " ".join(args)
                if name == "scoutctl":
                    if _scoutctl_reads_kb(args):
                        return True
                    continue
                seg_in_kb = in_kb if stripped.chdir is None else _names_kb(stripped.chdir)
                if name in ("cd", "pushd"):
                    in_kb = _names_kb(rest)
                    here = _cd(here, args[0], env, local) if args else None
                elif name in _READ_COMMANDS:
                    if name == "du" and _du_summary(args):
                        continue  # one total per folder named: no note's name or text
                    models = run_models(words[0], name, args)
                    if seg_in_kb or _names_kb(rest) or any(_uses_operand(m, a, tainted) for m, a in models):
                        return True
                    if any(_glob_names_kb(a) for m, m_args in models for a in _operands(m, m_args)):
                        return True
                    if _decompresses(words[0], name, args) and not _searches_folders(name, args):
                        # An archive's members, which the gate can't name (`grep -Z x kb.tgz`, `zcat kb.tgz`).
                        files = read_operands(name, _plain_args(args)) or []  # `< file` is stdin, not a file
                        if not files and (name in _DECOMPRESSING_READERS or _bare(words[0]) in _DECOMPRESSING):
                            files = [_stdin_source(segment) or "\0stdin"]  # `zcat < kb.tgz`, `… | zcat`
                        always = name in _DECOMPRESSING_READERS or _bare(words[0]) in _DECOMPRESSING
                        for f in files:
                            if f == "\0stdin" or _may_hold_archive(f, always, env, local):
                                if _archive_in_vault(None if f == "\0stdin" else f, here, vault, env, local):
                                    return True
                    if stripped.fed and upstream_kb:
                        return True
                elif stripped.fed and upstream_kb and _fed_sender_reads(name, raw, args):
                    return True  # `echo knowledge-base/x | xargs -I{} sh -c 'curl -T {} URL'`
                elif (tool := archive_tool(name, args)) is not None:
                    # What a copy or archive tool writes from, and into, is scout.kb.other_reads' (`tar -czf
                    # knowledge-base/b.tgz knowledge-base/a.md` writes into the KB and reads nothing out of it). A
                    # tool it doesn't model naming the KB reads a note (`unzip -p knowledge-base/x.zip`, `7z a`).
                    # `python -m zipfile …` is judged as its module's tool (archive_tool).
                    tool_name, tool_args = tool
                    unmodelled = not _other_models(tool_name)
                    if unmodelled and (seg_in_kb or _names_kb(rest) or _uses_operand(tool_name, tool_args, tainted)):
                        return True
                    if any(_glob_names_kb(a) for a in _operands(tool_name, tool_args)) or stripped.fed:
                        return True  # fed by xargs: an archive, or files, the gate can't see (`… | xargs unzip -p`)
                    if tool_name == "jar" and any(w.startswith("@") for w in _plain_args(tool_args)):
                        return True  # `jar @args`, `jar cf x.jar @list`: options and files in a file the gate can't see
                    if tool_name == "jar" and _JAR_BUILT.search(piece):
                        return True  # `a=@list; jar cf x.jar $a`: a word the shell builds may be an @argfile
                    if tool_name == "hdiutil" and any(w.lower() == "-plistin" for w in _plain_args(tool_args)):
                        return True  # `hdiutil makehybrid -plistin < p.plist`: its source is in a plist, unseen here
                    if tool_name == "hdiutil" and _FEEDS_STDIN.search(command) and _EXPANDS.search(piece):
                        # `o=-plistin; hdiutil makehybrid $o < p.plist`: a built word may be -plistin. Stdin may be
                        # fed from another statement (`exec < p`, `{ …; } < p`, `f < p`), so the whole command counts.
                        return True
                    if tool_name == "aa" and aa_unknown_option(_plain_args(tool_args)):
                        return True  # `aa archive -src -d -D . …`: an option it may take a value with, unknown here
                    _inputs, lists = _archive_inputs(tool_name, tool_args)
                    if lists and upstream_kb:
                        return True  # a file list on stdin that names notes (`echo knowledge-base/a.md | cpio -o`)
                    verb = [w.lower() for w in _plain_args(tool_args)[:1]]
                    hybrid = tool_name == "hdiutil" and verb == ["makehybrid"]
                    for archive in _archive_reads(tool_name, tool_args):
                        source = archive if archive is not _STDIN else _stdin_source(segment)
                        if hybrid and source is not None and _plain_folder(source, here, env, local):
                            continue  # `hdiutil makehybrid -o x.iso docs` packs a folder: _archive_inputs judged it
                        if tool_name in _COMPRESSORS and source is not None and _one_file(source):
                            continue  # `gunzip -c < x.log.gz` holds x.log, which is no note
                        if _archive_in_vault(source and source.removeprefix("@"), here, vault, env, local):
                            return True  # `unzip -p kb.zip`, `tar -xOf kb.tgz`, `7z e -so kb.7z`, `cpio -i < kb.cpio`
                elif name == "git":
                    sub, sub_args, _chdirs = _git(args)
                    names_kb = _names_kb(rest) or _uses(rest, tainted)
                    if names_kb and (_GIT_READ.search(rest) or _GIT_READ.search(_unquoted(rest))):
                        return True
                    if names_kb and _git_reads(sub, sub_args):
                        return True
            upstream_kb = upstream_kb or bool(_KB_SOURCE.search(piece))
    return False


def _command_name(word: str) -> str:
    """A command word's program: quotes and backslashes a shell removes (`bash -c 'cat …'`, `\rg`, `NO''HUP`,
    `gr''ep`, `"gr"ep`, `g\rep`) gone, its folder (`/usr/bin/grep`) dropped, its letters folded to lower case
    (:func:`program_name`), and an alias (`ug`, `fdfind`, `ack-grep`, `zgrep`) read as the program it names."""
    name = program_name(_unquoted(word).rsplit("/", 1)[-1])
    return _ALIASES.get(name, name)


# Builtins and keywords a shell knows only as spelled. `EXEC rg x` is "command not found", and `CD x` runs
# /usr/bin/cd in a child shell, which leaves this one where it was: neither is the builtin.
SHELL_ONLY = frozenset({
    "cd", "pushd", "popd", "exec", "eval", "builtin", "source", ".", "export", "unset", "local", "declare",
    "typeset", "readonly", "read", "mapfile", "readarray", "set", "shift", "return", "exit", "trap", "alias",
    "unalias", "let", "shopt", "setopt", "unsetopt", "disown", "for", "select", "while", "until", "if", "then",
    "elif", "else", "fi", "do", "done", "case", "esac", "function",
})  # fmt: skip


def program_name(name: str) -> str:
    """The program a command name runs, in lower case. On a case-insensitive disk (macOS's default) the shell
    finds a program in any letter case: `FIND`, `Rg`, `NOHUP` and `XARGS` run find, rg, nohup and xargs. So a
    gate compares program names folded, always (an odd-cased name in a run may be over-denied, never let
    through). A builtin or keyword in :data:`SHELL_ONLY` keeps its spelling. `command` and `time` are not
    there: /usr/bin/command and /usr/bin/time run the word after them, as the builtins do."""
    folded = fold(name)
    return name if folded in SHELL_ONLY else folded


def fold(text: str) -> str:
    """``text`` as a case-insensitive disk compares a name: Unicode-normalised and fully case-folded. APFS folds
    with full Unicode case folding, so ``ﬁnd`` (the ﬁ ligature), ``xargſ`` and ``ſh`` (long s) and ``ßh`` run
    find, xargs, sh and ssh, which ``str.lower()`` leaves alone. NFKC before and after ``casefold()`` also makes
    an NFD spelling and a compatibility form (``ｆｉｎｄ``) read the same; one that folds where the disk wouldn't
    is only over-denied."""
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", text).casefold())


def _du_summary(args: list[str]) -> bool:
    flags = _split_args(args)[0]
    return any(re.match(r"^-[A-Za-z]*s", f) or f == "--summarize" for f in flags) and not any(
        re.match(r"^-[A-Za-z]*a", f) or f == "--all" for f in flags
    )


_GLOB_CHARS = re.compile(r"[*?\[]")


def _glob_names_kb(word: str) -> bool:
    """A glob that spells a KB folder (``know*/people.md``, ``action-items/con*/x``): it matches the
    folder's name, and a run of three or more of its plain letters comes from that name. ``*/x``,
    ``*.md`` and ``action-items/*.md`` spell nothing in particular."""
    parts = _unquoted(word).split("/")
    for kb in KB_DIRS:
        want = kb.split("/")
        for i in range(len(parts) - len(want) + 1):
            got = parts[i : i + len(want)]
            globbed = [(g, w) for g, w in zip(got, want, strict=True) if _GLOB_CHARS.search(g)]
            if not globbed or not all(fnmatch.fnmatchcase(w, python_glob(g)) for g, w in zip(got, want, strict=True)):
                continue
            if any(_stem_letters(g, w) for g, w in globbed):
                return True
    return False


def _stem_letters(glob: str, name: str) -> bool:
    """A run of 3+ plain characters in ``glob`` that is part of ``name`` (``know*`` → ``knowledge-base``)."""
    return any(len(run) >= 3 and run.lower() in name.lower() for run in re.split(r"[*?\[\]]+", glob))


# ----- the recursive-read rule, on a split that keeps quotes whole ---------------------------------

_SUBST = "\x01"  # marks a command substitution's output (`\x01<n>\x01`): files the gate can't see
_SUBST_INDEX = re.compile("\x01(\\d+)\x01")


def _restored(text: str, substitutions: list[str]) -> str:
    """``text`` with each :data:`_SUBST` marker put back as the substitution it stands for, so a program judged
    again on its own (``bash -c "cat $(find .)"``) splits its own substitutions: a marker indexes only the list
    of the split that made it. A marker that list doesn't hold (the command spelled one itself) stays as it is."""

    def put(m: re.Match[str]) -> str:
        i = int(m.group(1))
        return f"$({substitutions[i]})" if i < len(substitutions) else m.group(0)

    return _SUBST_INDEX.sub(put, text)


_SUBSHELL_OPEN, _SUBSHELL_CLOSE = "\x02(", "\x02)"  # a `(` and a `)` of the command, each a statement of its own


def _shell_split(command: str) -> tuple[list[list[str]], list[str]]:
    """``(statements, substitutions)``: each statement a list of pipe pieces, split only where the
    shell splits (``rg -n "TODO|FIXME" scripts/`` is one piece). Each outermost ``$(…)`` or
    backtick, outside single quotes, is cut out and stands as :data:`_SUBST` in its piece. Each ``(``
    and ``)`` is a statement holding only :data:`_SUBSHELL_OPEN` or :data:`_SUBSHELL_CLOSE`."""
    statements, _joins, substitutions = _shell_split_joined(command)
    return statements, substitutions


# How a statement is joined to the one before it. A run of empty statements (`a &&\n b`, `a && (b)`) passes on
# the strongest join in it.
_JOIN_RANK = {"": 0, "(": 1, ")": 1, ";": 2, "&": 3, "&&": 4, "||": 5}


def _shell_split_joined(command: str) -> tuple[list[list[str]], list[str], list[str]]:
    """:func:`_shell_split`'s statements, each with the operator that joins it to the statement before it
    (``""`` first, ``;`` for a newline too, ``&&``, ``||``, ``&``; ``(`` for a subshell's first statement and
    ``)`` for the one after it), and the substitutions."""
    statements: list[list[str]] = [[]]
    joins: list[str] = [""]
    substitutions: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i, n = 0, len(command)

    def piece() -> None:
        statements[-1].append("".join(buf))
        buf.clear()

    def statement(join: str = ";") -> None:
        piece()
        statements.append([])
        joins.append(join)

    while i < n:
        c = command[i]
        if quote == "'":
            buf.append(c)
            quote = None if c == "'" else quote
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            if command[i + 1] != "\n":  # `\<newline>` joins the words around it (`gr\<NL>ep`)
                buf.append(command[i : i + 2])
            i += 2
            continue
        if quote is None and c == "#" and _comment_after(buf):
            end = command.find("\n", i)  # a comment, to the raw newline: a backslash in it continues nothing
            i = n if end < 0 else end
            continue
        if command.startswith("$(", i) or c == "`":
            end = _substitution_end(command, i)
            substitutions.append(command[i + (1 if c == "`" else 2) : end - 1])
            buf.append(f"{_SUBST}{len(substitutions) - 1}{_SUBST}")
            i = end
            continue
        if quote == '"':
            buf.append(c)
            quote = None if c == '"' else quote
            i += 1
            continue
        if c in "'\"":
            quote = c
            buf.append(c)
        elif command.startswith(("&&", "||"), i):
            statement(command[i : i + 2])
            i += 1
        elif c in "()":  # a subshell: a statement of its own, between markers
            statement("")
            statements[-1].append(_SUBSHELL_OPEN if c == "(" else _SUBSHELL_CLOSE)
            statements.append([])
            joins.append(c)
        elif c in ";\n":
            statement(";")
        elif c == "&" and not (buf and buf[-1].endswith((">", "<"))) and not command.startswith((">", "&"), i + 1):
            statement("&")
        elif c == "|" and not (buf and (buf[-1] == ">" or buf[-2:] == [">", "&"])):
            # `>|`, `>>|`, `&>|`, `>&|`, `>>&|`: a clobbering redirection
            piece()
        else:
            buf.append(c)
        i += 1
    piece()
    kept: list[list[str]] = []
    kept_joins: list[str] = []
    carried = ""
    for pieces, join in zip(statements, joins, strict=True):
        carried = join if _JOIN_RANK[join] > _JOIN_RANK[carried] else carried
        pieces = [p for p in pieces if p.strip()]
        if pieces:
            kept.append(pieces)
            kept_joins.append(carried)
            carried = ""
    return kept, kept_joins, substitutions


def _substitution_end(command: str, start: int) -> int:
    """The index just past the ``$(…)`` or backtick that starts at ``start``."""
    if command[start] == "`":
        end = command.find("`", start + 1)
        return len(command) if end < 0 else end + 1
    depth, j, quote = 1, start + 2, None
    while j < len(command) and depth:
        c = command[j]
        if quote:
            quote = None if c == quote else quote
        elif c in "'\"":
            quote = c
        elif command.startswith("$(", j):
            depth += 1
            j += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        j += 1
    return j


# A word that starts with a redirection operator, as zsh lexes it: longest operator first (`>&` before `>`), a
# one-digit or named fd before it (`10>f` is the command `10`, and only an ASCII digit counts: `٢>f` runs `٢`), the
# clobbering and read-write forms included. The fd and the operators are scout.kb.shell_syntax's table, which
# live_run's own redirection regex is built from too.
_REDIRECT = re.compile(rf"^{REDIRECT_FD}?(?:{REDIRECT_OPS})")
# The blanks zsh splits words on: a carriage return is part of a word (shlex would split there).
_BLANKS = " \t\n"


def _posix_words(text: str) -> list[str]:
    """``text``'s words as zsh splits them (on :data:`_BLANKS` only), quotes removed; ValueError on an open quote."""
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace = _BLANKS
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _raw_words(piece: str) -> list[str] | None:
    """``piece``'s words as typed, quotes and backslashes kept, split on an unquoted blank (:data:`_BLANKS`);
    None for an unclosed quote or a trailing backslash."""
    out: list[str] = []
    word: list[str] = []
    quote = ""
    escaped = started = False
    for c in piece:
        if escaped:
            escaped = False
        elif quote:
            if c == quote:
                quote = ""
            elif c == "\\" and quote == '"':
                escaped = True
        elif c == "\\":
            escaped = True
        elif c in "'\"":
            quote = c
        elif c in _BLANKS:
            if started:
                out.append("".join(word))
                word, started = [], False
            continue
        word.append(c)
        started = True
    if quote or escaped:
        return None
    if started:
        out.append("".join(word))
    return out


def _shell_words(piece: str) -> list[str]:
    """A piece's words as the shell reads them, quotes removed, redirections dropped. A redirection is told from
    the word as typed: a quoted ``'<'/x`` or ``"2>"/x`` is a word the shell runs, not a redirection."""
    raw = _raw_words(piece)
    if raw is None:
        pairs = [(w, w) for w in re.split(r"[ \t\n]+", piece) if w]
    else:  # each raw word's quotes are closed and it holds no unquoted blank: one word
        pairs = [(r, "".join(_posix_words(r))) for r in raw]
    out: list[str] = []
    skip = False
    for r, w in pairs:
        if skip:
            skip = False
        elif _REDIRECT.match(r):
            skip = _REDIRECT.sub("", r) == ""  # a bare `>`: its target is the next word
        else:
            out.append(w)
    return out


def _loop_words(command: str) -> dict[str, list[str]]:
    """Each ``for x in …`` loop variable and the words it takes (``for f in scripts/*.py``)."""
    out: dict[str, list[str]] = {}
    for m in _FOR.finditer(command):
        out[m.group(1)] = _shell_words(m.group(2).split(";")[0])
    return out


_LONE_VAR = re.compile(r"^\$\{?([A-Za-z_]\w*)\}?$")


_BLOCK_OPEN = {"if", "while", "until", "for", "case", "select"}
_BLOCK_CLOSE = {"fi", "done", "esac", "}"}


def _union(*lists: Iterable[str | None]) -> list[str | None]:
    return list(dict.fromkeys(f for one in lists for f in one))


def _judged_piece(
    name: str,
    words: list[str],
    args: list[str],
    stripped: _Stripped,
    where: str | None,
    reaches: Callable[[_Recursive, str | None], bool],
    read: bool,
    env: Mapping[str, str],
    local: Mapping[str, str],
    vault: str,
    loops: Mapping[str, list[str]] | None = None,
) -> bool:
    """The recursive-read rule for one command run from ``where``: a reading command's recursive read (each way a
    run's shell may run it), a bare grep's substitution operands (ugrep reads a folder it's given one level deep:
    ``grep -l x $(ls)``), or ``git grep``."""
    if name in _READ_COMMANDS:
        for model, model_args in run_models(words[0], name, args):
            rec = _recursive(model, model_args, words[0])
            folder_read = (
                rec is None and model == "ugrep" and not stripped.fed and not _grep_recursive(model, model_args)
            )
            if folder_read:
                # ugrep reads a folder it's given one level deep: each operand, judged from every folder the
                # shell may be in (`cd nosuchdir; grep TODO *`), a substitution's output and a glob included.
                # A variable's value is judged file by file where the run's shell fills it in (live_run); a loop's
                # over words the command spells (`for f in *; do grep x $f`) is its words.
                operands = [
                    o
                    for o in read_operands(model, model_args) or []
                    if "$" not in o.replace(_SUBST, "") or _loop_over_words(o, loops or {})
                ]
                rec = _Recursive(operands, True, 1) if operands else None
            if rec is None or (stripped.fed and not rec.roots):
                continue  # not recursive, or xargs hands it the files to read
            if read:
                rec.content = True
            if reaches(rec, where):
                return True
            if (
                not folder_read
                and _decompresses(words[0], model, model_args)
                and any(_archive_in_vault(r, where, vault, env, local) for r in rec.roots or ["."])
            ):
                return True  # opens every archive below a vault folder (`grep -rZ -a TODO backup`, `rg -za x .`)
    elif (tool := archive_tool(name, args)) is not None and not _other_models(tool[0]):
        inputs, _lists = _archive_inputs(*tool)  # (tar, zip, pax, cpio, gzip: _judge_other's)
        rec = _Recursive(inputs, True)
        rec.follows = _archive_follows(*tool)
        if inputs and reaches(rec, where):
            return True  # `tar -cf - .`, `zip -qr ~/x.zip .`, `pax -w context` from action-items/, `xar -cf x.xar .`
    elif name == "git":
        sub, sub_args, chdirs = _git(args)
        if sub != "grep":
            return False
        for c in chdirs:
            where = _cd(where, c, env, local)
        _flags, plain = _split_args(_operands("grep", sub_args))
        paths = plain if any(a in ("-e", "-f") for a in sub_args) else plain[1:]
        if not (stripped.fed and not paths) and reaches(_Recursive(paths, True), where):
            return True
    return False


def _listed_by(inner: str, where: str | None = None, vault: str | None = None) -> list[tuple[str, int | None]] | None:
    """What a command prints when it prints paths the gate can place, each as ``(root, levels)``: the paths are
    ``root`` itself (``levels`` 0) or up to ``levels`` below it (None: any depth); a root may be a glob, which
    stands for what it matches. ``echo``/``printf`` print their words, ``pwd`` the folder, ``ls`` its operands'
    entries (``-d``: the operands; ``-R``: all below), ``find`` the paths under its roots, ``git ls-files`` the
    files under its pathspecs (all of them with none; a glob pathspec that can't match a KB note lists none of
    it). None for anything else: what it prints can't be known here, so it covers anything."""
    statements, _substitutions = _shell_split(inner)
    if len(statements) != 1 or len(statements[0]) != 1 or _SUBST in inner:
        return None
    words = _strip(_shell_words(statements[0][0])).words
    if not words:
        return None
    name, args = _command_name(words[0]), words[1:]
    if any("$" in w or "`" in w for w in args):
        return None  # a word the shell fills in (`$(echo $PWD)`): not one the gate can place
    if name in ("echo", "printf"):
        if name == "echo":
            while args and re.fullmatch(r"-[neE]+", args[0]):
                args = args[1:]
        elif args[:1] == ["--"]:
            args = args[1:]
        if name == "printf":  # `printf FORMAT ARGS`: the args, when the format only places them as words
            if not args:
                return None
            fmt, rest = args[0], args[1:]
            if not rest:
                printed = [fmt] if "%" not in fmt and "\\" not in fmt else None
            else:
                printed = rest if re.fullmatch(r"(?:%s|\\n|\\t| )+", fmt) else None
            if printed is None:
                return None
            args = printed
        # `~+`, `~-`, `~name` and a brace list `{a,b}` are rewritten by the shell: not placed here. A glob stands
        # for what it matches (`echo */*.md`).
        if any(w.startswith("~") or ("{" in w and ("," in w or ".." in w)) for w in args):
            return None
        return [(w, 0) for w in args]
    if name == "pwd":
        return [(".", 0)]
    if name == "ls":
        flags, plain = _split_args(args)
        letters = "".join(f[1:] for f in flags if not f.startswith("--"))
        levels = None if "R" in letters or "--recursive" in flags else 0 if "d" in letters else 1
        return [(w, levels) for w in plain or ["."]]
    if name == "find":
        depth = _int(_flag_value(args, {"-maxdepth"}))
        return [(w, depth) for w in _find_roots(args, bfs=True) or ["."]]
    if name == "git":
        sub, sub_args, chdirs = _git(args)
        if sub != "ls-files" or chdirs or any(a.startswith(("--git-dir", "--work-tree")) for a in args):
            return None  # `git -C dir ls-files`, another work tree: paths relative to a folder not followed here
        return _git_ls_files(sub_args, where, vault)
    return None


# git ls-files options that take the next word (an exclude pattern or file, a format): not a pathspec.
_LS_FILES_VALUES = {"-x", "--exclude", "-X", "--exclude-from", "--exclude-per-directory", "--format", "--abbrev"}


def _git_ls_files(args: list[str], where: str | None = None, vault: str | None = None) -> list[tuple[str, int | None]]:
    """The roots ``git ls-files args`` lists files under (tracked, untracked with ``-o``: either way the KB may be
    among them), relative to the folder it runs in (``where``). A pathspec glob matches the whole path (git's ``*``
    crosses ``/``), placed from that folder (``'../*.md'`` from ``docs/``): one that can't match a KB note lists
    none of it; a literal pathspec is a folder or file it lists under; a magic one (``:/``) covers the vault."""
    specs: list[str] = []
    i = 0
    ended = False
    while i < len(args):
        a = args[i].strip("\"'")
        i += 1
        if not ended and a == "--":
            ended = True
        elif not ended and a in _LS_FILES_VALUES:
            i += 1
        elif ended or not a.startswith("-"):
            specs.append(a)
    if not specs:
        return [(".", None)]
    out: list[tuple[str, int | None]] = []
    for spec in specs:
        if spec.startswith(":"):
            out.append(("/", None))  # a magic pathspec (`:/`, `:(glob)…`, `:!x`): not read here, so anything
        elif _GLOB_CHARS.search(spec):
            parts = spec.split("/")
            first = next(i for i, part in enumerate(parts) if _GLOB_CHARS.search(part))
            prefix, rest = "/".join(parts[:first]), "/".join(parts[first:])
            pattern = spec
            if where is not None and vault is not None:
                base = _real(posixpath.normpath(posixpath.join(where, prefix or ".")))
                rel = posixpath.relpath(base, vault)
                if rel == ".." or rel.startswith("../"):
                    out.append((prefix or ".", None))  # it lists above the vault: whatever it matches there
                    continue
                pattern = rest if rel == "." else f"{rel}/{rest}"
            elif prefix.startswith("..") or spec.startswith("/"):
                out.append((prefix or ".", None))
                continue
            if _may_match_kb(re.sub(r"\*+", "**", pattern)) or _names_kb(pattern):
                out.append((prefix or ".", None))
        else:
            out.append((spec, None))
    return out


def _glob_reaches_kb(path: str, vault: str, rec: _Recursive) -> bool:
    """A depth-bounded read of a glob root (``ls -d k*`` handed to a one-level read, ``cat $(echo */*.md)``): the
    glob's components are matched against each KB folder's path, so ``*`` from the vault counts and ``*.yaml``
    doesn't. A glob that goes on below a KB folder it matches (``*/*.md``) matches inside the KB."""
    parts = posixpath.normpath(path).split("/")
    first = next(i for i, part in enumerate(parts) if _GLOB_CHARS.search(part))
    prefix, pattern = _real("/".join(parts[:first]) or "/"), parts[first:]
    for kb_dir in KB_DIRS:
        target = posixpath.join(vault, kb_dir)
        if (prefix + "/").startswith(target + "/"):
            return True  # the glob is inside a KB folder
        if not (target + "/").startswith(prefix.rstrip("/") + "/"):
            continue
        rel = posixpath.relpath(target, prefix).split("/")
        if not all(
            fnmatch.fnmatchcase(fold(name), python_glob(fold(glob))) for name, glob in zip(rel, pattern, strict=False)
        ):
            continue
        if len(pattern) > len(rel):
            return True  # its matches are inside the KB folder
        if _reaches_kb(posixpath.join(prefix, *rel[: len(pattern)]), vault, rec):
            return True
    return False


def _real(path: str) -> str:
    """``path`` with its symlinks resolved, as far as it exists (a run's `cd docs/kblink` is in the KB)."""
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return posixpath.normpath(path)


LINK_WALK_CAP = 4000  # entries a link-following read's root is searched for symlinks before the gate gives up


def _links_reach_kb(root: str, vault: str, cap: int = LINK_WALK_CAP) -> bool:
    """Whether a read that follows symlinks (``find -L``, ``grep -R``, ``rg -L``) from ``root`` (resolved) may get
    into the KB through one: a link under it to a KB folder, into one or above one, or to a folder outside that
    leads on to such a link. True when the walk can't finish (over ``cap`` entries, an error): it fails closed."""
    kb = [posixpath.join(vault, d) for d in KB_DIRS]

    def into_kb(target: str) -> bool:
        return any(target == k or target.startswith(k + "/") or k.startswith(target.rstrip("/") + "/") for k in kb)

    seen: set[str] = set()
    todo = [root]
    count = 0
    while todo:
        top = todo.pop()
        if top in seen or not os.path.isdir(top):
            continue
        seen.add(top)
        try:
            for here, dirs, files in os.walk(top, followlinks=False):
                for name in (*dirs, *files):
                    count += 1
                    if count > cap:
                        return True
                    path = posixpath.join(here, name)
                    if not os.path.islink(path):
                        continue
                    target = _real(path)
                    if into_kb(target):
                        return True
                    if os.path.isdir(target) and not (target + "/").startswith(root.rstrip("/") + "/"):
                        todo.append(target)  # a folder outside the root: its links count too
        except OSError:
            return True
    return False


_UNPLACED = "\x00unplaced"  # a cd to a folder the gate can't place
# A function or alias that may move the shell, `cd` redefined, autocd, a global alias (it can rewrite any word).
_MOVES_UNSEEN = re.compile(
    r"(?:^|[\s;&|({])(?:function\s+[\w.-]+|[\w.-]+\s*\(\s*\))\s*(?:\{|\()[^}]*?\b(?:cd|pushd|popd|chdir)\b"
    r"|(?:^|[\s;&|({])(?:function\s+(?:cd|pushd|popd|chdir)\b|(?:cd|pushd|popd|chdir)\s*\(\s*\))"
    r"|\balias\b[^;&|\n]*(?:-g\b|\b(?:cd|pushd|popd|chdir)=)|\bauto_?cd\b"
    # zsh's tables of functions and aliases written as arrays: `functions[c]='cd x'`, `set -A aliases …`
    r"|\b(?:functions|g?aliases|dis_\w+)(?:\[[^]]*\])?\+?=|-A\s+(?:functions|g?aliases)\b",
    re.IGNORECASE,
)


# The programs a here-document body is data for (`cat <<EOF > f`, `git commit -F - <<EOF`): its lines don't run.
_HEREDOC_DATA = frozenset({
    "cat", "tee", "wc", "head", "tail", "sort", "uniq", "tr", "cut", "base64", "xxd", "od", "gh", "git", "jq", "yq",
    "column", "fold", "fmt", "nl", "rev", "paste", "read", "mapfile", "readarray", "grep", "egrep", "fgrep",
    "ugrep", "rg", "diff", "cmp", "comm", "md5", "md5sum", "shasum", "sha256sum", "pbcopy", "true", ":",
})  # fmt: skip
# A command that surely runs nothing a here-document body could hold, so its data bodies stay data: a positive
# grammar, character by character (:func:`_quiet_text`), everything else counts as running its bodies. Its text
# is plain words (letters, digits and :data:`_QUIET_PUNCTUATION`, quoted runs of those and blanks), `|`, `||`,
# `&&` and `;` between them, `>`/`>>` (after a digit too: `2>/dev/null`) before a plain word, and `<<`/`<<-`
# before a delimiter word. So no `$` (parameters, arithmetic, substitutions), backtick, backslash, `=` (an
# assignment, `PATH=x cat`), `[` (a subscript is arithmetic: `$PWD[PATH=5]`), parentheses or braces, glob or
# tilde characters, `#`, `!`, a lone `&`, a control character, or any other operator (`<`, `<>`, `<<<`, `>&`,
# `>|`, `>!`), whose target a reader could take for the command word. Every statement starts with an external
# program from :data:`_QUIET_PROGRAMS` (no builtin: `:`, `true`, `echo`, `printf`, `read` expand a body or their
# arguments in the shell itself, and `printf %d PATH=5` assigns), no keyword (`for PATH in x`, `if`, `while`,
# `function`). An external program expands an unquoted body in its own process, after the fork, so the shell's
# names don't move.
_QUIET_PROGRAMS = frozenset({"cat", "tee", "wc", "head", "tail", "sort", "uniq", "tr", "cut", "mkdir"})
_QUIET_PUNCTUATION = frozenset("_/.,:@%+-")
# git and gh read a body as a message (`git commit -F - <<EOF`, `gh pr create --body-file -`) and run nothing of it,
# but they do run hooks, aliases and extensions: they count as quiet only when every body goes to one of them
# (none is written to a file) and only for these subcommands, named straight after the program.
_MESSAGE_TAKERS = {
    "git": frozenset({"commit", "add", "tag", "notes", "status", "log", "diff", "show", "push", "fetch", "pull"}),
    "gh": frozenset({"pr", "issue", "api", "release", "gist"}),
}
_DELIMITER_END = " \t\n;&|)<>"


def _quiet_char(c: str) -> bool:
    return c.isalnum() or c in _QUIET_PUNCTUATION


def _quiet_word(command: str, i: int) -> int:
    """The index just past the plain word at ``i`` (after spaces or tabs), or -1 for none: letters, digits,
    :data:`_QUIET_PUNCTUATION`, and closed quotes holding only those and blanks. A quoted `<`, `>` or `&` counts
    against it too (`cat 'x>y' <<'EOF' > f` has its body judged): a word that reads like an operator is the shape
    readers have mistaken for a redirection (`'<'/../bin/sh`)."""
    n = len(command)
    while i < n and command[i] in " \t":
        i += 1
    start = i
    while i < n:
        c = command[i]
        if _quiet_char(c):
            i += 1
        elif c in "'\"":
            end = command.find(c, i + 1)
            if end < 0 or not all(_quiet_char(q) or q in _BLANKS for q in command[i + 1 : end]):
                return -1
            i = end + 1
        else:
            break
    return i if i > start else -1


def _quiet_text(command: str) -> bool:
    """``command``'s text is in the quiet grammar (see :data:`_QUIET_PROGRAMS`), read character by character."""
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if c in _BLANKS:
            i += 1
        elif _quiet_char(c) or c in "'\"":
            i = _quiet_word(command, i)
        elif command.startswith(("&&", "||"), i):
            i += 2
        elif c in "|;":
            i += 1
        elif c == ">":
            i = _quiet_word(command, i + (2 if command.startswith(">>", i) else 1))
        elif command.startswith("<<", i):
            i = _quiet_word(command, i + (3 if command.startswith("<<-", i) else 2))
        else:
            return False
        if i < 0:
            return False
    return True


def _runs_nothing(command: str, message_takers: bool) -> bool:
    """``command`` is in the quiet grammar (:data:`_QUIET_PROGRAMS`): its text barred nothing, and every statement
    is an external program of that set (`sort` without an option, which may name a file to write or a program to
    run), or with ``message_takers`` git or gh with a subcommand of :data:`_MESSAGE_TAKERS`."""
    if not _quiet_text(command):
        return False
    statements, _substitutions = _shell_split(command)
    for pieces in statements:
        for piece in pieces:
            words = _shell_words(piece)
            if not words:
                continue
            first, rest = words[0], words[1:]
            takes = _MESSAGE_TAKERS.get(first) if message_takers else None
            if takes is not None and rest and rest[0] in takes:
                continue
            if first not in _QUIET_PROGRAMS or (first == "sort" and any(w.startswith("-") for w in rest)):
                return False
    return True


def _heredoc_parts(command: str) -> tuple[str, list[str]]:
    """``command`` with the here-document bodies the shell only reads as data taken out, and the bodies something
    may run as a program (a shell, `source /dev/stdin`, `python3 -`, a pipe into one, or a file the command then
    runs), to judge on their own. A body is cut only where it is sure: the operator outside quotes, comments and
    arithmetic, its delimiter the whole word after it, the delimiter line found, and both readings of `$$'`
    agreeing (live_run's reader); otherwise the command stays whole, every line walked as a command. A data body
    under an unquoted delimiter keeps its substitutions, which the shell runs, each as a statement."""
    from scout.kb.live_run import _heredocs, heredoc_text

    docs = _heredocs(command, even_dollars_escape=False)
    if "$" in command and "'" in command:
        agreed = set(_heredocs(command, even_dollars_escape=True))
        docs = [doc if doc in agreed else (*doc[:3], -1, -1, -1) for doc in docs]
    # (operator start, body start, body end, after the delimiter line, expands)
    cut: list[tuple[int, int, int, int, bool]] = []
    for at, op_end, expands, body, body_end, after in docs:
        if body < 0 or (op_end < len(command) and command[op_end] not in _DELIMITER_END):
            continue  # unterminated, unsure, or a delimiter joined to more (`<<"E"OF`, `<<EOF+X`)
        cut.append((at, body, body_end, after, expands))
    outer, kept = "", 0
    for _at, body, _body_end, after, _expands in cut:
        outer += command[kept:body]
        kept = after
    outer += command[kept:]
    consumers = []
    for at, *_rest in cut:
        start = max(command.rfind(c, 0, at) for c in "\n;&|(") + 1
        words = _shell_words(command[start:at])
        while words and (_ASSIGNMENT.match(words[0]) or words[0] in _KEYWORDS):
            words = words[1:]
        consumers.append(words[0] if words else "")
    # A body stays data only when its reader takes it as data and nothing the command runs can run a file.
    quiet = _runs_nothing(outer, message_takers=all(c in _MESSAGE_TAKERS for c in consumers))
    run_bodies: list[str] = []
    text, kept = "", 0
    for (at, body, body_end, after, expands), consumer in zip(cut, consumers, strict=True):
        text += command[kept:body]
        kept = after
        content = heredoc_text(command, at, body, body_end)
        if not quiet or consumer not in _HEREDOC_DATA:
            run_bodies.append(content)
        elif expands:
            _statements, inner = _shell_split(content)
            text += "".join(f": $({sub})\n" for sub in inner)
    return text + command[kept:], run_bodies


def _moves_unseen(command: str) -> bool:
    """:data:`_MOVES_UNSEEN`, and zsh's options that move the shell or change how `cd` resolves, as zsh reads an
    option name (any case, `_` ignored): autocd (`setopt auto_c_d`, `set -J`, `options[autocd]=on`), chaselinks,
    chasedots."""
    if _MOVES_UNSEEN.search(command):
        return True
    squashed = command.lower().replace("_", "")
    if any(o in squashed for o in ("autocd", "chaselinks", "chasedots")):
        return True
    return bool(re.search(r"(?:^|[\s;&|(])(?:set|setopt)\b[^;&|\n]*\s[-+][A-Za-z]*[JwW]", command))


def _loop_over_words(word: str, loops: Mapping[str, list[str]]) -> bool:
    """``word`` is a lone loop variable whose loop is over words the command spells (no substitution)."""
    m = _LONE_VAR.match(word)
    return bool(m and m.group(1) in loops and not any(_SUBST in w or "$" in w or "`" in w for w in loops[m.group(1)]))


def _archive_follows(name: str, args: list[str]) -> bool:
    """An archiver that stores what a link points to: ``tar -h``/``-L``/``--dereference`` (clustered too, `chf`),
    ``zip`` without ``-y``/``--symlinks``, ``cpio -L``, ``pax -L``."""
    words = [a.strip("\"'") for a in args]
    if name in ("tar", "gtar", "bsdtar"):
        first = words[0] if words else ""
        return (
            any(w in ("-h", "-L", "--dereference") for w in words)
            or bool(re.fullmatch(r"-?[A-Za-z]*[hL][A-Za-z]*", first) and not first.startswith("--"))
            or any(re.fullmatch(r"-[A-Za-z]*[hL][A-Za-z]*", w) for w in words)
        )
    if name == "zip":
        return not any(w == "--symlinks" or re.fullmatch(r"-[A-Za-z]*y[A-Za-z]*", w) for w in words)
    if name in ("cpio", "pax"):
        return any(re.fullmatch(r"-[A-Za-z]*L[A-Za-z]*", w) for w in words)
    # python's zipfile follows links it walks into (tarfile stores them); so does jar
    return name in ("zipfile", "zipapp", "jar")


def _cd_target(args: list[str], command: str, name: str = "cd") -> str:
    """Where ``cd args`` (``pushd``, ``chdir``) goes, as written, or :data:`_UNPLACED` when the gate can't place
    it: a flag it may take as the target (`-P`, `-q`, `-`, `-1`), a stack entry (`+1`, `-0`), a bare `pushd` (it
    swaps the top two), two operands (`cd OLD NEW` swaps OLD for NEW in the folder), a `~` form other than `~`
    and `~/…` (`~+`, `~-`, `~0`, a named folder), a relative target while the command sets CDPATH."""
    if args[:1] == ["--"]:
        args = args[1:]
    elif args and args[0].startswith("-"):
        return _UNPLACED
    if (name == "pushd" and not args) or len(args) > 1 or any(re.fullmatch(r"[+-]\d+", a) for a in args):
        return _UNPLACED
    target = args[0] if args else "~"  # a bare `cd` goes home
    if target.startswith("~") and target != "~" and not target.startswith("~/"):
        return _UNPLACED
    if "CDPATH" in command and not target.startswith(("/", "~", "./", "../")) and target not in (".", ".."):
        return _UNPLACED
    return target


def _cd_real(here: str | None, target: str, env: Mapping[str, str], local: Mapping[str, str]) -> str | None:
    """The folder ``cd target`` from ``here`` lands in, as zsh keeps it: logically (``cd lnk; cd ..`` is back where
    it started, not in the link target's parent), its links resolved only when a read is judged; None when it
    isn't a folder the gate can see (a missing one may be made, or linked, by the command itself)."""
    folder = _cd(here, target, env, local)
    if folder is None or not os.path.isdir(folder):
        return None
    return folder


_TOPLEVEL, _HERE = "\x00toplevel", "\x00here"  # a cd to `$(git rev-parse --show-toplevel)`, or to `$(pwd)`


def _placed_substitution(args: list[str], substitutions: list[str]) -> str | None:
    """A cd whose only operand is a substitution the gate can place: the repository's top (``git rev-parse
    --show-toplevel``) or the folder itself (``pwd``)."""
    m = re.fullmatch(f"{_SUBST}(\\d+){_SUBST}", args[0]) if len(args) == 1 else None
    if m is None or int(m.group(1)) >= len(substitutions):
        return None
    inner = " ".join(substitutions[int(m.group(1))].split())
    return {"git rev-parse --show-toplevel": _TOPLEVEL, "pwd": _HERE}.get(inner)


# What makes `$(git rev-parse --show-toplevel)` or `$(pwd)` print something else: git's or the shell's
# environment set by the command, or `git`/`pwd` redefined as a function or an alias.
_REDEFINES_PLACERS = re.compile(
    r"\bGIT_\w+=|(?:^|[\s;&|({])(?:export\s+)?(?:PATH|cdpath|path)=|"
    r"(?:^|[\s;&|({])(?:function\s+(?:git|pwd)\b|(?:git|pwd)\s*\(\s*\))|\balias\b[^;&|\n]*\b(?:git|pwd)="
)
_POP = "\x00pop"  # a popd: back to a folder a pushd ran in
_MOVERS = frozenset({"cd", "pushd", "popd", "chdir", "eval", "source", "."})


def _moved_to(
    here: str | None,
    target: str,
    env: Mapping[str, str],
    local: Mapping[str, str],
    vault: str,
    command: str,
) -> list[str | None]:
    """The folders a cd to ``target`` from ``here`` may land in: the logical one (:func:`_cd_real`), and the
    physical one beside it when a link makes them differ (`setopt chase_links`, however it is spelt, or a `..`
    past a link with `chase_dots`). A cd to `$(pwd)` stays; one to `$(git rev-parse --show-toplevel)` lands at
    the vault only when that is the repository git finds walking the physical path, else where the gate can't
    place it (None)."""
    if target == _UNPLACED:
        return [None]
    if target in (_TOPLEVEL, _HERE):
        if here is None or _REDEFINES_PLACERS.search(command):
            return [None]
        if target == _HERE:
            return [here]
        folder: str | None = _real(here)
        while folder and not os.path.exists(posixpath.join(folder, ".git")):
            folder = None if folder == "/" else posixpath.dirname(folder)
        if folder is None:
            return [here]  # no repository: git prints nothing, and `cd ""` stays where it is
        return [folder] if folder == _real(vault) and _plain_repository(folder) else [None]
    logical = _cd_real(here, target, env, local)
    out: list[str | None] = [logical]
    word = _expand(target, env, local)
    if logical is not None and here is not None and word != _UNKNOWN and _SUBST not in word:
        physical = _real(word if word.startswith("/") else posixpath.join(_real(here), word))
        if os.path.isdir(physical) and physical != _real(logical):
            out.append(physical)
    return out


def _plain_repository(folder: str) -> bool:
    """``folder``/.git is a repository directory git uses as found: a HEAD, and no core.worktree moving the work
    tree elsewhere."""
    git = posixpath.join(folder, ".git")
    try:
        if not os.path.isfile(posixpath.join(git, "HEAD")):
            return False
        with open(posixpath.join(git, "config"), encoding="utf-8", errors="replace") as fh:
            return "worktree" not in fh.read().lower()
    except OSError:
        return False


def _lister_reaches(
    piece: str, name: str, where: str | None, reaches: Callable[[_Recursive, str | None], bool], vault: str
) -> bool:
    """A command whose output is a reader's files (``cat $(…)``): what a printer or lister prints counts as read,
    and a printer whose output the gate can't place (``echo ~+``) counts as reading anything."""
    if name not in ("echo", "printf", "ls", "git", "pwd"):
        return False
    listed = _listed_by(piece, where, vault)
    if listed is None:
        return name != "git" or " ls-files" in piece
    return any(reaches(_Recursive([root], True, levels), where) for root, levels in listed)


def _trap_code(args: list[str]) -> str:
    """What ``trap`` given ``args`` (their own quotes gone) runs later (``trap 'rm -f x' EXIT``), or "" when it sets
    nothing."""
    from scout.kb.live_run import zsh_ended_tests  # live_run imports this module

    args = args[1:] if args[:1] == ["--"] else args
    return zsh_ended_tests(args[0])[0] if len(args) > 1 and args[0] not in ("-", "-l", "-p") else ""


def _judge_recursive(
    command: str,
    in_kb: bool,
    cwd: str | None,
    vault: str | None,
    env: Mapping[str, str],
    depth: int = 0,
    read: bool = False,
) -> bool:
    """The recursive-read rule: a search that gets to a KB note from the folder it starts in. ``read``: what
    ``command`` prints is handed to a reader as its files (``cat $(find .)``), so a name listing counts as a read
    of what it lists."""
    from scout.kb.live_run import zsh_ended_tests  # live_run imports this module

    if vault is None or depth > 4:
        return False
    command, run_bodies = _heredoc_parts(command)
    statements, joins, substitutions = _shell_split_joined(command)
    local = _local_values(command)
    loops = _loop_words(command)
    vault = _real(vault)  # every folder below is judged with its symlinks resolved
    here = posixpath.normpath(cwd) if cwd else None  # logical, as the shell keeps it: links resolved when judged
    start = here
    judged: set[int] = set()
    # Something in the command that can move the shell where the gate can't follow: a function or alias that
    # cd's, `cd` itself redefined, autocd, a global alias. After each statement the folder may then be any.
    wobbly = _moves_unseen(command)

    def substituted(piece: str, folder: str | None) -> bool:
        """The substitutions in ``piece``, each judged from the folder the shell is in when it runs it
        (after the command's own ``cd``: ``cd docs; cat $(find .)`` lists ``docs/``). One a reading command
        takes among its arguments hands it files to read: their names are their contents then."""
        words = _strip(_shell_words(piece)).words
        reader = bool(words) and _command_name(words[0]) in _READ_COMMANDS
        for i in map(int, _SUBST_INDEX.findall(piece)):
            if i >= len(substitutions):
                continue  # a marker the command spelled itself: no substitution of this split
            judged.add(i)
            marker = f"{_SUBST}{i}{_SUBST}"
            fed_words = [w for w in words[1:] if marker in w] if reader else []
            if _judge_recursive(substitutions[i], in_kb, folder, vault, env, depth + 1, bool(fed_words)):
                return True
            listed = _listed_by(substitutions[i], folder, vault) if fed_words else None
            if listed is None:
                continue
            for word in fed_words:
                # Text around it (`cat $(ls -d k*)/*`) makes the reader's paths: what it lists, joined with it.
                if word != marker and word.count(_SUBST) == 2:
                    joined = [word.replace(marker, root) for root, _levels in listed]
                    if any(_names_kb(j) or reaches(_Recursive([j], True, 0), folder) for j in joined):
                        return True
        return False

    def reaches(rec: _Recursive, where: str | None) -> bool:
        roots = rec.roots or ["."]
        for root in roots:
            loop = _LONE_VAR.match(root)
            if loop and loop.group(1) in loops:
                if reaches(_Recursive(loops[loop.group(1)] or ["."], rec.content, rec.depth, rec.excluded), where):
                    return True
                continue
            if _SUBST in root:
                # A root a command prints: what a printer or lister prints is placed (`$(echo .)`, `$(ls)`,
                # `$(find .. -maxdepth 1)`), anything else is a root the gate can't place, and the search is
                # counted as reaching the KB.
                found = _SUBST_INDEX.findall(root)
                listed = (
                    _listed_by(substitutions[int(found[0])], where, vault)
                    if len(found) == 1 and int(found[0]) < len(substitutions)
                    else None
                )
                if listed is None:
                    return True
                marker = f"{_SUBST}{found[0]}{_SUBST}"
                for printed, extra in listed:
                    deeper = None if rec.depth is None or extra is None else rec.depth + extra
                    one = _Recursive([root.replace(marker, printed)], rec.content, deeper, rec.excluded)
                    if reaches(one, where):
                        return True
                continue
            word = _expand(root, env, local)
            if word == _UNKNOWN:
                if rec.content:
                    return True  # a content search the gate can't place: it may well be the vault
                continue
            folder = _root_folder(word)
            if not folder.startswith("/"):
                if where is None:
                    return True  # run from a folder the gate can't place: any relative root may be in the KB
                folder = posixpath.join(where, folder)
            folder = _real(folder)
            if rec.follows and _links_reach_kb(folder, vault):
                return True  # it follows a symlink below its root into the KB
            if rec.depth is not None and _GLOB_CHARS.search(word):  # a glob a few levels from the KB: match it
                if _glob_reaches_kb(word if word.startswith("/") else posixpath.join(where or "/", word), vault, rec):
                    return True
                continue
            if _reaches_kb(folder, vault, rec):
                return True
        return False

    # The folders the shell may be in. A `cd` narrows them only when it surely runs and lands (top level, not after
    # `||` or a command that may fail, not in an `if`, a loop, a `{ … }` or a function, not backgrounded or in a
    # pipeline, to a folder that exists): otherwise the old folders stay possible beside the new ones.
    after: list[str | None] = [here]  # where a statement that follows unconditionally runs
    chain: list[str | None] = [here]  # where one joined by `&&` runs: the last statement succeeded
    tried: list[str | None] = [here]  # where the last statement ran: one joined by `||` runs there too
    sure = True  # the last statement surely ran
    landed = False  # ... and surely succeeded (a `cd` that landed)
    block = 0  # open `if`/loop/`case`/`{` blocks: what runs inside may not
    stack: list[tuple[list[str | None], bool]] = []  # each open subshell: `after` and `sure` at its `(`
    # A popd lands where a pushd ran (or, under `setopt autopushd`, a cd): a folder some statement before it may have
    # run in. Not a stack the walk pops: a popd in `( … )`, a pipe, after `&&`, in a loop or with a flag pops what
    # the walk can't follow. `dirs` with operands writes the stack itself.
    stack_written = bool(re.search(r"\bdirstack\b", command))  # `dirstack=(…)`, `set -A dirstack`, `read -A dirstack`
    visited: list[str | None] = [here]  # every folder a statement may run in: where a body that runs is judged
    trapped: list[str] = []  # the code each `trap` sets
    for index, (pieces, join) in enumerate(zip(statements, joins, strict=True)):
        if join == "&&":
            folders, certain = chain, sure and landed
        elif join == "||":
            folders, certain = _union(tried, chain), False
        elif join == "(":
            folders, certain = after, sure
        else:
            folders, certain = after, block == 0 and (not stack or stack[-1][1])
        backgrounded = index + 1 < len(joins) and joins[index + 1] == "&"
        visited.extend(folders)
        if pieces == [_SUBSHELL_OPEN]:
            stack.append((after, certain))
            after, sure, landed = folders, certain, False
            continue
        if pieces == [_SUBSHELL_CLOSE]:  # a `cd` inside `( … )` ends at its `)`
            if stack:
                after, sure = stack.pop()
            chain = tried = after
            landed = False
            continue
        first = (_shell_words(pieces[0]) or [""])[0]
        if first in _BLOCK_CLOSE:
            block = max(0, block - 1)
        if first == "{":
            block += 1
            certain = False
        cd_to: str | None = None
        for piece in pieces:
            for here_now in folders:
                if substituted(piece, here_now):
                    return True
            raw = (_shell_words(piece) or [""])[0]
            if raw in ("eval", "source", "."):
                cd_to = _UNPLACED  # what it runs may cd anywhere (its own reads are judged below)
            stripped = _strip(_shell_words(piece))
            words = stripped.words
            if not words:
                continue
            if any(c.isspace() for c in words[0]):  # a program a shell prefix runs: `bash -c 'rg x'`
                text = zsh_ended_tests(_restored(" ".join(words), substitutions))[0]
                if any(_judge_recursive(text, in_kb, f, vault, env, depth + 1) for f in folders):
                    return True
                continue
            name, args = _command_name(words[0]), words[1:]
            if name == "trap":
                trapped.append(_restored(_trap_code(args), substitutions))
            if name == "dirs" and args:
                stack_written = True  # `dirs ../x /y`: the stack is what it says
            spelled = _expand(words[0], env, local)
            if (
                _SUBST in words[0]
                or spelled == _UNKNOWN
                or (spelled != _unquoted(words[0]) and _command_name(spelled) in _MOVERS)
            ):
                cd_to = _UNPLACED  # `$p`, `c=cd; $c docs`, `$(echo cd) docs`: a cd or a popd the gate can't place
            if name in ("cd", "pushd", "chdir", "popd"):
                if name == "popd":
                    cd_to = _POP if cd_to != _UNPLACED else _UNPLACED
                else:
                    cd_to = _cd_target(args, command, name) if cd_to != _UNPLACED else _UNPLACED
                    placed = _placed_substitution(args, substitutions)
                    if placed is not None and cd_to != _UNPLACED:
                        cd_to = placed  # `cd "$(git rev-parse --show-toplevel)"`, `cd $(pwd)`
                continue
            for here_now in folders:
                where = here_now if stripped.chdir is None else _cd(here_now, stripped.chdir, env, local)
                if read and _lister_reaches(piece, name, where, reaches, vault):
                    return True  # what it prints is handed to a reader as its files (`cat $(echo */*.md)`)
                if _judged_piece(name, words, args, stripped, where, reaches, read, env, local, vault, loops):
                    return True
        if first in _BLOCK_OPEN:
            block += 1
        tried = folders
        if cd_to is not None and not backgrounded:
            moved: list[str | None]
            if cd_to == _POP:
                moved = [None] if stack_written else _union(visited)
            else:
                moved = _union(*(_moved_to(f, cd_to, env, local, vault, command) for f in folders))
            lands = len(pieces) == 1 and all(m is not None for m in moved)
            chain = moved
            after = moved if certain and lands else _union(after, folders, moved)
            sure, landed = certain, lands
        else:
            chain = folders
            sure, landed = certain, False
        if wobbly:
            after, chain = _union(after, [None]), _union(chain, [None])
    # A here-document body something runs as a program, judged on its own (its `cd` stays inside it) from every
    # folder a statement of the command may run in.
    for body in run_bodies:
        if any(_judge_recursive(body, in_kb, f, vault, env, depth + 1) for f in _union(visited)):
            return True
    # A trap's code runs later, in whatever folder the shell is in by then.
    for code in trapped:
        if any(_judge_recursive(code, in_kb, f, vault, env, depth + 1) for f in _union(visited, after)):
            return True
    # A substitution no piece holds (none should be): judged from where the command starts, as before.
    rest = [s for i, s in enumerate(substitutions) if i not in judged]
    return any(_judge_recursive(s, in_kb, start, vault, env, depth + 1) for s in rest)


def _edits(other: OtherReads, kb: Callable[[str], bool], where: str | None) -> bool:
    """Whether what a program writes is an edit, as live_run's ``_kb_edit_count`` has it: every file in the KB, or
    one it reads and writes back when all it reads is spelled out and each KB file it reads it writes back too. One
    that does anything else an edit could hide (sends, runs code or a command, links, names the KB where the scan
    judged no path, reads a KB file it doesn't write back) is no edit (live_run's ``_edit_alone``)."""
    if other.sends or other.evals or other.links or other.links_built or other.runs_built or other.programs:
        return False
    if other.unaccounted or other.opaque:
        return False

    def at(path: str) -> str:
        return posixpath.normpath(path if path.startswith("/") or where is None else posixpath.join(where, path))

    written = {at(w) for w in other.writes}
    if other.operand_writes or other.argv_writes:
        written |= {at(w) for w, _how in other.reads}
    written |= {at(src) for src, dst in other.copies if kb(dst)}  # a copy into the KB (live_run._edit_alone)

    def back(path: str) -> bool:  # one it writes, or below a folder whose listed files it writes back
        return at(path) in written or any(at(path).startswith(w.rstrip("/") + "/") for w in written)

    reads = [*other.literal, *(p for p, _how, _live in other.spelled), *(w for w, _how in other.reads)]
    if any(kb(p) and not back(p) for p in reads):
        return False  # a KB file it reads and doesn't write back (live_run._edit_alone)
    for start in other.writes_pre:  # a path it builds in a folder spelled outside the KB (live_run._kb_edit_count)
        folder = start.rstrip("/") if start.endswith("/") else posixpath.dirname(start)
        if folder and not kb(folder):
            return False
    if other.writes_built and not (other.writes or other.operand_writes or other.argv_writes):
        return False  # only a path it builds (live_run._kb_edit_count)
    if other.argv_writes and not (other.reads and all(kb(w) for w, _how in other.reads)):
        return False  # an operand outside the KB may be where it writes what it read
    if other.operand_writes or other.argv_writes:
        if any(not kb(w) for w in other.writes):
            return False  # and writes a file outside the KB by name (live_run._kb_edit_count)
        if all(kb(w) for w, _how in other.reads):
            return True
        if other.built or other.spelled or other.unaccounted or other.writes:
            return False
        rewritten = {posixpath.normpath(w) for w, _how in other.reads}
        return all(posixpath.normpath(p) in rewritten for p in other.literal if kb(p))
    if all(kb(w) for w in other.writes):
        return True
    if other.built or other.spelled or other.reads or other.unaccounted:
        return False
    read = {at(p) for p in other.literal}
    return all(kb(w) or at(w) in read for w in other.writes) and all(at(p) in written for p in other.literal if kb(p))


def _copies_out_text(other: OtherReads, in_kb: bool) -> bool:
    """Whether a script given a KB note also names a path outside the KB (live_run._copies_out, by spelling)."""
    ops = [w for w, _how in other.reads if w != other.script and not w.startswith("-")]
    kb = _lands_in_kb(in_kb)
    return any(kb(w) for w in ops) and any(not kb(w) and ("/" in w or re.search(r"\.\w{1,8}$", w)) for w in ops)


def _scouts_own(
    script: str, where: str | None, vault: str | None, env: Mapping[str, str], local: Mapping[str, str]
) -> bool:
    """Whether the script file an interpreter runs, spelled ``script`` from ``where``, is Scout's own
    (:func:`scout.kb.trusted_scripts.trusted_script`); False for one whose path the text can't settle."""
    from scout.kb.trusted_scripts import trusted_script

    if vault is None or where is None or re.search(r"[$`*?\[]", script):
        return False
    path = _cd(where, script, env, local)
    return path is not None and trusted_script(path, Path(vault), env)


def _runs_own_script(
    script: str, where: str | None, vault: str | None, env: Mapping[str, str], local: Mapping[str, str]
) -> bool:
    """Whether the script file an interpreter runs is a run's own: outside the vault and the plugin (live_run's
    RUN_SCRIPT_RUN); False for one whose path the text can't settle."""
    from scout.kb.trusted_scripts import plugin_roots

    if vault is None or where is None or re.search(r"[$`*?\[]", script):
        return False
    path = _cd(where, script, env, local)
    if path is None:
        return False
    here = Path(path).resolve()
    return not here.is_relative_to(Path(vault).resolve()) and not any(here.is_relative_to(r) for r in plugin_roots(env))


def _judge_other(
    command: str, in_kb: bool, cwd: str | None, vault: str | None, env: Mapping[str, str], depth: int = 0
) -> bool:
    """The readers :mod:`scout.kb.other_reads` knows (copies and archives, ``diff -r``, ``dd``, ``source``, the
    files a sed, awk or perl program names), on the split that keeps quotes whole: a path they read that spells
    the KB, or any relative one run from inside it; a recursive one rooted where it reaches a KB note (``cwd``
    and ``vault`` given); a stdin list from a pipe that carries KB paths (``find knowledge-base | cpio -o``); and
    the shell commands such a program runs. A copy into the KB reads nothing out of it."""
    from scout.kb.live_run import zsh_ended_tests  # live_run imports this module
    from scout.kb.other_reads import into_kb_counts, other_reads

    if depth > 4:
        return False
    statements, substitutions = _shell_split(command)
    if any(_judge_other(s, in_kb, cwd, vault, env, depth + 1) for s in substitutions):
        return True
    local = _local_values(command)
    here = posixpath.normpath(cwd) if cwd else None
    for pieces in statements:
        previous = ""
        for piece in pieces:
            stripped = _strip(_shell_words(piece))
            words, upstream, previous = stripped.words, previous, piece
            if not words:
                continue
            if any(c.isspace() for c in words[0]):  # a program a shell prefix runs: `bash -c 'tar cf - .'`
                text = " ".join(words)
                ended = zsh_ended_tests(text)[0]
                if ended != text and _judge(ended, in_kb, here, vault, env):  # it splits inside quotes, not at a `]]`
                    return True
                if _judge_other(ended, in_kb, here, vault, env, depth + 1):
                    return True
                continue
            name, args = _command_name(words[0]), words[1:]
            if name == "trap" and (code := _trap_code(args)):
                if _judge(code, in_kb, here, vault, env) or _judge_other(code, in_kb, here, vault, env, depth + 1):
                    return True
            if name in ("cd", "pushd"):
                in_kb = _names_kb(" ".join(args))
                here = _cd(here, args[0] if args else "~", env, local)
                continue
            from scout.kb.program_reads import PIPED

            # What an interpreter reading its program from stdin is fed: `echo` prints it; anything else is unseen.
            echoed = upstream and re.match(r"\s*(?:echo|printf)\s", upstream)
            fed = [] if not upstream else [upstream] if echoed else [PIPED + command]
            other = other_reads(name, args, fed)
            if other is None:
                continue
            seg_in_kb = in_kb if stripped.chdir is None else _names_kb(stripped.chdir)
            where = here if stripped.chdir is None else _cd(here, stripped.chdir, env, local)
            if (
                other.script is not None
                and other.script_bare
                and not upstream
                and not any(n.startswith(("PYTHON", "LD_", "DYLD_")) or n == "PATH" for n, _v in stripped.assignments)
                and not _copies_out_text(other, seg_in_kb)
                and _scouts_own(other.script, where, vault, env, local)
            ):
                continue  # Scout's own script, run bare, as scoutctl (scout.kb.trusted_scripts; live_run._bare_run)
            kb = _lands_in_kb(seg_in_kb)
            if other.writes_something and _edits(other, kb, where):
                # Writes only into the KB: an edit when it reads there (the gate records it), else no read at all.
                if any(raw_kb_read(p, in_kb=seg_in_kb, cwd=where, vault=vault, env=env) for p in other.programs):
                    return True
                continue
            if other.unaccounted or other.links_built:
                return True  # it names the KB where no judged call spells a path, or links where it can't be judged
            dests = [*other.dests, *compressor_stdout_dests(name, args, _stdout_targets(piece))]
            relative = [d for d in dests if not d.startswith(("/", "~"))]
            into_kb = into_kb_counts(other) and (any(_names_kb(d) for d in dests) or (seg_in_kb and bool(relative)))
            # `ln -s T DIR`'s DIR/T only when DIR is spelled as a folder (the text can't look)
            not_dirs = {w for w, dest in other.in_dest if not dest.endswith("/")}
            reads = [] if into_kb else [(w, how) for w, how in other.reads if w not in not_dirs]
            if other.script is not None and _runs_own_script(other.script, where, vault, env, local):
                reads = [(w, how) for w, how in reads if w == other.script]  # its operands: recorded (live_run)
            if other.links:  # a link's target read from its folder: `knowledge-base/../docs/a.md` is docs/a.md
                reads = [(posixpath.normpath(w) if "/" in w else w, how) for w, how in reads]
            spelled = [(p, how) for p, how, _live in other.spelled]  # a program's own paths
            if any(_names_kb(w) or _glob_names_kb(w) for w, _how in [*reads, *spelled]) or any(
                _names_kb(p) for p in [*other.literal, *other.folders]
            ):
                return True
            near = [w for w in [*(w for w, _ in [*reads, *spelled]), *other.literal] if not w.startswith(("/", "~"))]
            if seg_in_kb and near:
                return True
            if other.stdin_list and not into_kb and _KB_SOURCE.search(upstream):
                return True
            if (
                vault is not None
                and where is not None
                and _covers([*reads, *spelled], where, vault, env, local, follows=_archive_follows(name, args))
            ):
                return True
            for program in other.programs:
                if raw_kb_read(program, in_kb=seg_in_kb, cwd=where, vault=vault, env=env):
                    return True
    return False


def _lands_in_kb(seg_in_kb: bool) -> Callable[[str], bool]:
    """Whether a path a program writes lands in the KB, by its spelling: it names a KB folder, or it's relative
    and the command runs in one."""
    return lambda word: _names_kb(word) or (seg_in_kb and not word.startswith(("/", "~")))


# `>& 2`, `>& 1` and `>& -` duplicate or close a descriptor, with or without the space: no file is named, so the
# output still reaches the run. Only the clobbering `>&! 2` writes a file called `2`.
_STDOUT_TO = re.compile(r"(?:^|(?<=\s))(?:1|&)?>>?(?:&(?!\s*[0-9-]))?[|!]?\s*([^\s;&|<>]+)")


def _stdout_targets(piece: str) -> list[str]:
    """The files a piece's standard output goes to (``> f``, ``>> f``, ``1> f``, ``&> f``, and zsh's
    clobbering ``>! f``, ``>>| f``, ``>&! f``), unquoted."""
    return [_unquoted(m.group(1)) for m in _STDOUT_TO.finditer(piece)]


def compressor_stdout_dests(name: str, args: list[str], stdout: list[str]) -> list[str]:
    """Where a compressor writing to stdout (``gzip -c``, ``--stdout``) puts its copy: the files stdout goes to, so
    ``gzip -c knowledge-base/a.md > knowledge-base/a.md.gz`` is a copy into the KB, as tar's and zip's are."""
    if name not in _COMPRESSORS:
        return []
    to_stdout = any(re.fullmatch(r"-[A-Za-z0-9]*c[A-Za-z0-9]*", a) or a in ("--stdout", "--to-stdout") for a in args)
    return stdout if to_stdout else []


def _covers(
    reads: list[tuple[str, str]],
    where: str,
    vault: str,
    env: Mapping[str, str],
    local: Mapping[str, str],
    follows: bool = False,
) -> bool:
    """Whether a recursive copy or ``diff -r`` rooted at one of ``reads`` gets to a KB note, as a recursive search
    does (:func:`_reaches_kb`), its root's links resolved; one that stores what a link points to (``tar -h``,
    ``zip`` without ``-y``) also through a link below it. A root the gate can't place is the path judge's to
    record, not a deny here."""
    from scout.kb.other_reads import COVERS

    vault = _real(vault)
    for word, how in reads:
        root = _expand(word, env, local)
        if how != COVERS or root == _UNKNOWN or _SUBST in root:
            continue
        folder = _root_folder(root)
        folder = _real(folder if folder.startswith("/") else posixpath.join(where, folder))
        if (follows and _links_reach_kb(folder, vault)) or _reaches_kb(folder, vault, _Recursive([], True)):
            return True
    return False


def filter_reaches_kb(tool_name: str, tool_input: Mapping[str, Any]) -> bool:
    """A Grep/Glob rooted at the vault reaches the KB: Glob's pattern or Grep's ``glob`` names the KB
    or is a whole-vault pattern (``**``, ``*.md``); Grep with no ``glob`` searches everything."""
    target = str(tool_input.get("pattern" if tool_name == "Glob" else "glob") or "").strip()
    if not target:
        return tool_name == "Grep"
    return bool(KB_PATH.search(" " + target)) or target in WHOLE_VAULT_GLOBS


def search_reads_kb(tool_name: str, tool_input: Mapping[str, Any]) -> bool:
    """A Grep/Glob call aimed at the KB, judged on its arguments alone: its path is in it, or it has
    no path (the vault) and :func:`filter_reaches_kb`."""
    path = str(tool_input.get("path") or "")
    if path:
        return bool(KB_PATH.search(" " + path))
    return filter_reaches_kb(tool_name, tool_input)


def is_kb_path(path: str) -> bool:
    """A path string (absolute, or relative to the vault) in the KB: under one of :data:`KB_DIRS`, or
    the index ``knowledge-base.md``. The one path rule the gate, the label hook and the eval share."""
    return bool(KB_PATH.search(" " + path))


def is_kb_note_path(path: str) -> bool:
    """A path string in the KB that isn't ontology tooling (what a Read of the KB means)."""
    return is_kb_path(path) and not ONTOLOGY_TOOLING.search(posixpath.normpath(path))
