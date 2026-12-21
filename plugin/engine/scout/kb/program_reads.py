"""What an interpreter's inline program reads and writes: Python, Ruby, Node (and Bun, Deno), PHP, Lua and R, with
a lexer near enough for ipython, groovy, jshell, swift, tclsh and expect.

:mod:`scout.kb.other_reads` asks this module about ``python3 -c``, ``ruby -e``, ``node -e``, ``php -r``,
``lua -e``, ``Rscript -e``, a program read from stdin (``python3 - <<EOF``), and a script file or a module, so both
of the gate's judges see what such a program opens. Perl, sed and awk are other_reads' own.

A program's text is read for the calls that open a file (``open()``, ``Path(…).read_text()``, ``File.read``,
``fs.readFileSync``, ``file_get_contents``, ``io.open``, ``readLines`` and their kin), each judged by the path
its arguments spell:

- a string literal (its escapes decoded), or literals joined by ``+``, ``..``, ``.``, ``os.path.join``,
  ``Path(a) / b``, ``File.join``, ``path.join``, ``file.path``, ``paste0``, or a variable the program sets to one
  of those, is a path opened as written (:attr:`ProgramReads.literal`);
- a path that starts with a literal and goes on with something built at run time (``"knowledge-base/" + n``,
  ``f"knowledge-base/{n}"``) reads in the folder the literal names (:data:`FOLDER`), and is built too;
- anything else is built at run time (:attr:`ProgramReads.built`), which the gate records as ``program_path``;
- ``sys.argv``, ``ARGV``, ``ARGF``, ``process.argv``, ``$argv``, ``arg[n]`` and ``commandArgs()`` read the
  program's operands, as ``ruby -n``/``-p`` loops and a script's or a module's operands do. So does the variable
  of a loop over that list (``for p in sys.argv[1:]``, ``ARGV.each { |p| … }``, ``for (const p of
  process.argv.slice(2))``, ``foreach ($argv as $p)``, ``for _, p in ipairs(arg)``): each item is an operand.

The files it writes (an open with a mode that writes, ``write_text``, ``File.write``, ``fs.writeFileSync``,
``file_put_contents``, a copy's target, ``ruby -i``'s operands) are :attr:`ProgramReads.writes`: a program that
reads a KB note and writes only into the KB is an edit, which the gate records rather than denies. A listing
(``os.listdir``, ``os.walk``, ``glob.glob``, ``fs.readdirSync``…) reads the folder it lists, as ``ls`` does, so
listing a KB folder is a KB read. A test (``os.path.exists``) gives a name only, as ``test -e`` does, and is no
read. The shell commands a program runs
(``subprocess.run``, ``os.system``, backticks, ``execSync``, ``os.execute``, ``system()``) are commands of their own
(:attr:`ProgramReads.programs`).

It fails closed: the program's text naming the KB anywhere no judged call spells a path with (an alias, ``exec``,
code in an f-string or a template, a comment, a literal behind an escape, a lexer the program fools) is
:attr:`ProgramReads.unaccounted`, which the gate denies.

Pure: it judges text and does no I/O. The gate only denies a path that resolves into the KB.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scout.kb.python_text import PythonText

# How a path is read (scout.kb.live_run.KB_READ_HOW): "folder" reads in a folder (a KB folder counts, a folder
# holding one doesn't). other_reads has FILE and COVERS.
FILE, FOLDER, COVERS = "file", "folder", "covers"
# What of a spelled path is live (scout.kb.live_run shields the rest): nothing, a glob's `*?[`, a leading `~`.
AS_IS, GLOB, TILDE = "as-is", "glob", "tilde"
# Python that names a module which starts programs or runs code: a text literal it writes may be run.
# A `for` loop's names (one, or a tuple of them), up to its `in`.
_FOR_TARGETS = r"\bfor\s+\(?\s*((?:[A-Za-z_]\w*\s*,\s*)*[A-Za-z_]\w*)\s*,?\s*\)?\s+in\s+"
_SPAWNS = (
    r"\b(?:subprocess|_posixsubprocess|pty|pexpect|multiprocessing|asyncio|concurrent|ctypes|cffi|posix|runpy"
    r"|importlib|webbrowser|code|codeop)\b|\bos\.(?:system|popen|spawn\w*|exec\w*|posix_spawn\w*|fork\w*|startfile)"
)
_EXPANDS_HOME = re.compile(r"expanduser|expand_path|path\.expand|homedir|os\.getenv\(\s*['\"]HOME")
_KB_NAME = re.compile(r"knowledge[-_]base|action-items/context")
_GLOB = re.compile(r"[*?\[]")
_MAX_COMBOS = 16
_MAX_DEPTH = 3


@dataclass
class ProgramReads:
    """What one interpreter's programs read (scout.kb.other_reads turns it into an OtherReads)."""

    reads: list[tuple[str, str]] = field(default_factory=list)  # operands, (word as the shell hands it, FILE)
    literal: list[str] = field(default_factory=list)  # paths a program opens exactly as written
    # Paths the program's text reads another way: (path as the program spells it, FILE | FOLDER | COVERS, what of
    # it is live: AS_IS, GLOB, TILDE): a built path's folder, a copy's source, what a listing lists, a `~` path the
    # program expands.
    spelled: list[tuple[str, str, str]] = field(default_factory=list)
    built: bool = False
    programs: list[str] = field(default_factory=list)
    # The files it writes (a write call's path, a copy's target), exactly as written; ``writes_built`` when one is
    # a path it builds; ``operand_writes`` when it rewrites its operands in place (``ruby -i -pe``). A program that
    # reads a KB note and writes only into the KB is an edit (the gate records ``kb_edit``).
    writes: list[str] = field(default_factory=list)
    writes_built: bool = False
    operand_writes: bool = False
    # It writes to one of its operands, and has more than one (``open(sys.argv[2], "w")``): which one isn't in the
    # program. An edit when every operand is in the KB; else what it read may land in the one outside.
    argv_writes: bool = False
    # The written paths it builds from a spelled start (``"other/" + name``): one whose folder is outside the KB is
    # shown to land there, so what it read in the KB may be copied out.
    writes_pre: list[str] = field(default_factory=list)
    # Its text names the KB somewhere the scan didn't judge as a path (an alias, code in an f-string, an escape, a
    # lexer the program fooled): the gate denies it, unless it's an edit.
    unaccounted: bool = False
    # Its program is text the shell fills in (``-c "$(…)"``, ``-c "$P"``): the gate denies it when the command
    # names the KB anywhere, and records it otherwise.
    opaque: bool = False
    # The script file it runs (``python3 x.py``), as the shell hands it: what that reads isn't in the command, so
    # the gate judges the file (Scout's own scripts are trusted; any other is recorded). Also in ``reads``.
    script: str | None = None
    # `python3 <script> args` with no interpreter flag: the only shape a script of Scout's own is trusted in (a flag
    # like `-i`, `-m pdb` or `-X` runs other code around it).
    script_bare: bool = False
    # A process it starts from an argument list it builds at run time (`[x, "push"]`, `"g" + "it"`): a command the gate
    # can't spell, denied when the command names git, a KB path or a protected file, else recorded (built).
    runs_built: bool = False
    # It may send over the network (an HTTP request, a socket), run code it builds (`exec`, `eval`), make a link
    # (`os.symlink`, `os.link`), or print (to stdout or stderr): an edit of KB notes that does any of the first three is
    # no edit (live_run judges it as the read it is); one that prints is recorded as such.
    sends: bool = False
    evals: bool = False
    links: bool = False
    prints: bool = False
    # A symbolic link whose target or link path it builds at run time: where it points can't be judged (denied).
    links_built: bool = False
    # Where its symbolic links point, from the link's own folder: a folder holding a link into the KB plants it there.
    trees: list[str] = field(default_factory=list)
    # Its operands (its argv), whether its program reads them or not: a KB note handed to a program that doesn't
    # read it in its text (it may in a module it imports) is recorded (live_run).
    operands: list[str] = field(default_factory=list)
    # The modules a Python program imports that aren't in the standard library, and where Python won't look for them:
    # `-I`/`-P` put neither the folder it runs in nor its script's on the path, `-I`/`-E` ignore PYTHONPATH.
    imports: list[str] = field(default_factory=list)
    no_local_path: bool = False
    no_env_path: bool = False
    # A copy's source and destination when both are spelled as literals: one that lands in the KB keeps what it read
    # there (an edit, as `cp knowledge-base/a.md knowledge-base/b.md` is allowed), any other is judged as a read.
    copies: list[tuple[str, str]] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(
            self.reads
            or self.literal
            or self.spelled
            or self.built
            or self.script
            or self.programs
            or self.writes
            or self.writes_built
            or self.argv_writes
            or self.unaccounted
            or self.links_built
            or self.operands
            or self.imports
        )


# ----- the interpreters' command lines ---------------------------------------------------------------------


@dataclass
class _Call:
    lang: str
    programs: list[str]
    operands: list[str]  # the program's argv, as the shell hands it
    loops: bool = False  # ruby -n/-p: the operands are read line by line
    chdir: str | None = None  # ruby -C DIR
    files: list[str] = field(default_factory=list)  # files the command line itself reads (a script, `-r`, `-l`)
    operands_read: bool = False  # a script or a module given operands: they are taken as files it reads
    in_place: bool = False  # ruby -i: the operands are rewritten
    piped: str | None = None  # its program comes down a pipe from a command the gate can't read: that text
    script: str | None = None  # the script file it runs (also in ``files``), as the shell hands it
    bare: bool = False  # `python3 <script> args`: no interpreter flag before the script


_PYTHON_VALUES = {"-W", "-X", "--check-hash-based-pycs"}
_RUBY_VALUES = {"-r", "-I", "-C", "-F", "-E", "-x", "--encoding", "--external-encoding", "--internal-encoding"}
_NODE_VALUES = {"-r", "--require", "--import", "--loader", "--experimental-loader", "--input-type", "-C",
                "--conditions", "--env-file", "--title"}  # fmt: skip
_PHP_VALUES = {"-d", "-c", "-z", "--define", "-B", "-R", "-E", "-F", "-f", "--file"}
_LUA_VALUES = {"-l"}
_R_VALUES = {"--encoding", "--file", "-f", "--default-packages", "--args"}
_OTHER_VALUES = {"-f", "--startup", "-R", "-J", "-cp", "--class-path", "-classpath"}
# Option values that are files the interpreter reads: a library it requires, a script, an ini or env file.
_FILE_VALUES = {"ruby": {"-r"}, "js": {"-r", "--require", "--import", "--loader", "--experimental-loader",
                                       "--env-file"},
                "lua": {"-l"}, "php": {"-c", "-F", "-f", "--file", "-z"}, "r": {"--file", "-f"},
                "other": {"-f", "--startup"}}  # fmt: skip
# php.ini settings that name a file php runs before or after the script.
_PHP_FILE_SETTINGS = re.compile(r"\s*(?:auto_prepend_file|auto_append_file|error_log|include_path)\s*=\s*(.*)")

# Matched against a name raw_read.program_name has folded: `PYTHON3`, `Rscript` and `ｒｕｂｙ` run them too, and so
# do the pythons whose names end in d, m, t or w (`python3.13t`, `python3.7m`, `pythonw`) or a build suffix
# (`python3-intel64`, as macOS installs it; `-config`, which a copy of python may be named).
INTERPRETER = re.compile(
    r"(?:python[0-9.]*[dmtw]*[0-9.]*(?:-(?:intel64|arm64|dbg|config))?|pypy[0-9.]*(?:-(?:intel64|arm64|dbg|config))?"
    r"|ipython[0-9.]*|ruby[0-9.]*|node|nodejs|bun|deno|php[0-9.]*|lua[0-9.]*|luajit"
    r"|rscript|r|tclsh[0-9.]*|wish|expect|jshell|groovy|swift)"
)
# What a piped-in program came from when it wasn't `echo`/`printf` (live_run marks it): the gate can't read it.
PIPED = "\x00scout-piped\x00"
# Running code the program builds or reads at run time: what that code reads, the gate can't see.
_RUNS_CODE = {
    "python": r"(?<![\w.])(?:exec|eval|compile|__import__)\s*\(|\bimportlib\.|\brunpy\.",
    "ruby": r"(?<![\w.])(?:eval|instance_eval|class_eval|module_eval|send|public_send)\b|\bBinding\b",
    "js": r"(?<![\w$.])(?:eval|Function)\s*\(|\bnew\s+Function\b|\bvm\.run|\bimport\s*\(",
    "php": r"(?<![\w$>:])(?:eval|create_function|assert|call_user_func\w*)\s*\(",
    "lua": r"(?<![\w.])(?:load|loadstring|loadfile|dofile)\s*\(",
    "r": r"(?<![\w.])(?:eval|parse|source|do\.call|get)\s*\(",
}
# What sends over the network, by its code (strings blanked): a module, class or call. JS's `require("https")` is
# in a string, so its own pattern reads the text as written (_SENDS_TEXT).
_SENDS = {
    "python": r"\b(?:urllib\w*|http\.client|httplib\w*|requests|httpx|aiohttp|socket|ssl|ftplib|smtplib|telnetlib"
    r"|xmlrpc|websockets?|paramiko|imaplib|poplib|nntplib|asyncio\.open_connection|webbrowser)\b",
    "ruby": r"\b(?:Net::\w+|TCPSocket|UDPSocket|UNIXSocket|Socket|OpenURI|URI\.open|HTTParty|Faraday|RestClient"
    r"|Excon)\b",
    "js": r"(?<![\w$.])(?:fetch|XMLHttpRequest|WebSocket|EventSource|axios|undici)\b|\bDeno\.(?:connect\w*|listen\w*)"
    r"|\bBun\.(?:connect|listen|serve)\b",
    "php": r"(?<![\w$>:])(?:curl_\w+|fsockopen|pfsockopen|stream_socket_\w+|socket_\w+|stream_context_create|mail"
    r"|ftp_\w+)\b",
    "lua": r"\bsocket\b|\bhttp\.request\b",
    "r": r"(?<![\w.:])(?:url|download\.file|socketConnection|make_socket|curl\w*|POST|PUT)\s*\(|\b(?:httr2?|RCurl)\b",
}
_SENDS_TEXT = {
    "js": r"\b(?:require|import)\s*\(?\s*[\"'`](?:node:)?(?:https?|http2|net|dgram|tls)[\"'`]"
    r"|\bfrom\s*[\"'`](?:node:)?(?:https?|http2|net|dgram|tls)[\"'`]",
    "ruby": r"\brequire\s*\(?\s*[\"'](?:open-uri|net/\w+|socket)[\"']",
    "lua": r"\brequire\s*\(?\s*[\"']socket",
}
# What prints (stdout, stderr, an exception's message). ``in_place``: under `ruby -i` the program's own `print`
# writes into the file, so only what reaches the real stdout or stderr counts.
_PRINTS = {
    "python": r"(?<![\w.])(?:print|input|breakpoint)\s*\(|\bsys\.(?:stdout|stderr|__stdout__|__stderr__|exit)\b"
    r"|\bos\.write\s*\(|\b(?:logging|pprint|warnings|traceback)\b|(?<![\w.])(?:raise|assert)\b|\bSystemExit\b",
    "ruby": r"\$stderr|\$stdout|\bSTD(?:ERR|OUT)\b|(?<![\w.:])(?:warn|abort|raise|fail|puts|print|pp|printf|putc"
    r"|display)\b",
    "js": r"\bconsole\.|\bprocess\.(?:stdout|stderr)\b|(?<![\w$.])throw\b",
    "php": r"(?<![\w$>:])(?:echo|print|printf|vprintf|print_r|var_dump|var_export|error_log|trigger_error|die|exit"
    r"|debug_zval_dump)\b|\bSTD(?:OUT|ERR)\b",
    "lua": r"(?<![\w.])(?:print|error)\s*\(|\bio\.(?:write|stdout|stderr)\b",
    "r": r"(?<![\w.:])(?:print|cat|message|warning|stop|writeLines|show|str)\s*\(",
}
_PRINTS_IN_PLACE = {"ruby": r"\$stderr|\bSTD(?:ERR|OUT)\b|(?<![\w.:])(?:warn|abort|raise|fail)\b"}
# Symbolic links: (call head, target argument, link argument). The target is read from the link's folder.
_SYMLINKS: dict[str, list[tuple[str, int, int]]] = {
    "python": [(r"\bos\.symlink", 0, 1)],
    "ruby": [(r"\bFile\.symlink|\bFileUtils\.(?:ln_sf?|symlink)", 0, 1)],
    "js": [(r"(?<![\w$])(?:[\w$]+\.)*(?:symlinkSync|symlink)", 0, 1)],
    "php": [(r"(?<![\w$>:])symlink", 0, 1)],
    "lua": [(r"\blfs\.link", 0, 1)],
    "r": [(r"(?<![\w.])(?:file\.symlink|Sys\.junction)", 0, 1)],
}
# Every call that makes a link, symbolic or hard (the hard ones are copies too: _COPIES).
_LINKS = {
    "python": r"\bos\.(?:symlink|link)\s*\(|\.(?:symlink_to|hardlink_to|link_to)\s*\(",
    "ruby": r"\bFile\.(?:symlink|link)\b|\bFileUtils\.(?:ln\w*|symlink)\b",
    "js": r"(?<![\w$])(?:[\w$]+\.)*(?:symlinkSync|symlink|linkSync|link)\s*\(",
    "php": r"(?<![\w$>:])(?:symlink|link)\s*\(",
    "lua": r"\blfs\.link\b",
    "r": r"(?<![\w.])(?:file\.symlink|file\.link|Sys\.junction)\s*\(",
}


def _lang(name: str) -> str:
    """The language whose scan reads ``name``'s program. tclsh, expect, jshell, groovy and swift get a lexer
    near enough (their reads aren't modelled: what they name of the KB is judged by the text alone)."""
    if name.startswith(("python", "pypy", "ipython")):
        return "python"
    if name.startswith("ruby"):
        return "ruby"
    if name in ("node", "nodejs", "bun", "deno"):
        return "js"
    if name.startswith("php"):
        return "php"
    if name.startswith("lua"):
        return "lua"
    if name in ("rscript", "r"):
        return "r"
    return "other"


def _lexer(lang: str, name: str) -> str:
    if lang != "other":
        return lang
    return "ruby" if name.startswith(("tclsh", "wish", "expect")) else "js"


def _call(name: str, args: list[str], stdin: Sequence[str]) -> _Call | None:  # noqa: C901 - one flag at a time
    """What ``name args`` runs: its ``-c``/``-e`` programs (or its stdin when it reads its program there), their
    operands, and the files the command line reads itself (a script file, ``-m MOD``'s operands, ``-r LIB``,
    ``-l LIB``, php's ``-d auto_prepend_file=``). None for a command that runs no program (``bun install``)."""
    lang = _lang(name)
    lexer = _lexer(lang, name)
    if name == "deno":
        if args[:1] == ["eval"]:
            rest = [a for a in args[1:] if not a.startswith("-")]
            return _Call(lexer, rest[:1], rest[1:]) if rest else None
        if args[:1] == ["run"]:
            rest = [a for a in args[1:] if not a.startswith("-")]
            return _Call(lexer, [], rest[1:], files=rest[:1], operands_read=True, script=rest[0]) if rest else None
        return None  # deno task, deno fmt…
    if name == "bun" and args[:1] and not args[0].startswith("-"):
        rest = args[1:] if args[0] == "run" else args if re.search(r"\.[cm]?[jt]sx?$", args[0]) else []
        return _Call(lexer, [], rest[1:], files=rest[:1], operands_read=True, script=rest[0]) if rest else None
    letters = {"python": "c", "ruby": "e", "js": "eEp", "php": "rBRE", "lua": "e", "r": "e", "other": "ce"}[lang]
    takes = {"python": _PYTHON_VALUES, "ruby": _RUBY_VALUES, "js": _NODE_VALUES, "php": _PHP_VALUES,
             "lua": _LUA_VALUES, "r": _R_VALUES, "other": _OTHER_VALUES}[lang]  # fmt: skip
    file_values = _FILE_VALUES.get(lang, set())
    if any(a in ("-V", "-v", "-h", "--help", "--version") for a in args[:1]):
        return None  # a version or a help text: no program runs
    programs: list[str] = []
    files: list[str] = []
    loops = in_place = from_stdin = False
    chdir: str | None = None
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if lang == "python" and programs:
            return _Call(lexer, programs, args[i - 1 :], files=files)  # python -c PROG: the rest is its argv
        if a == "--":
            break
        if a == "-":
            from_stdin = True
            break
        if lang == "python" and a.startswith("-m"):  # a module: what it reads isn't here, but its operands are
            module, rest = (a[2:], args[i:]) if a[2:] else (args[i] if i < len(args) else "", args[i + 1 :])
            if module.split(".")[0] == "scout":
                return None  # Scout's own engine, as scoutctl: the gate judges its commands elsewhere
            while module in WRAPPER_MODULES and "-m" in rest[:-1]:  # `-m cProfile -m timeit …`: the module it runs
                at = rest.index("-m")
                module, rest = rest[at + 1], rest[at + 2 :]
            if module == "timeit":  # `-m timeit -s SETUP STMT…`: Python it runs as written, like a -c program
                return _Call(lexer, timeit_programs(rest), [], files=files)
            if module in STDIN_MODULES:  # `-m code`, `-m asyncio`: a REPL that runs what stdin holds
                from_stdin = True
                break
            return _Call(lexer, [], rest, files=files, operands_read=True)
        if lang == "js" and a in ("--eval", "--print"):
            programs += args[i : i + 1]
            i += 1
            continue
        if lang == "js" and a.startswith(("--eval=", "--print=")):
            programs.append(a.split("=", 1)[1])
            continue
        if not a.startswith("-"):
            if programs:
                i -= 1
                break
            if lang == "r" and a == "CMD":
                return _Call(lexer, [], args[i + 1 :], files=args[i : i + 1], operands_read=True)  # R CMD BATCH x.R
            bare = lang == "python" and i == 1 and not files
            if lang == "python" and any(re.fullmatch(r"-[A-Za-z]*i[A-Za-z]*", x) for x in args[: i - 1]):
                # `-i`: after the script, it runs what stdin holds (a here-string, `< file`) as a program too
                texts = [_printed(t) for t in stdin]
                piped = next((t[len(PIPED) :] for t in texts if t.startswith(PIPED)), "" if not texts else None)
                texts = [t for t in texts if not t.startswith(PIPED)]
                return _Call(lexer, texts, args[i:], files=[*files, a], operands_read=True, script=a, piped=piped)
            return _Call(lexer, [], args[i:], files=[*files, a], operands_read=True, script=a, bare=bare)
        if a.startswith("--"):
            flag, eq, value = a.partition("=")
            if flag in takes and not eq and i < len(args):
                if lang == "r" and flag == "--args":
                    from_stdin = True  # the rest is the program's argv; R reads its program from stdin
                    i -= 1
                    break
                value, i = args[i], i + 1
            if flag in file_values and value:
                files.append(value)
            if lang == "php" and flag == "--define" and value and (m := _PHP_FILE_SETTINGS.match(value)):
                files.append(m[1].strip("'\""))
            continue
        flag = a[:2]
        if lang == "ruby":
            for j, ch in enumerate(a[1:], 1):
                if ch in "np":
                    loops = True
                if ch == "i":
                    in_place = True
                    break  # `-i.bak`: the rest is a suffix
                if "-" + ch in _RUBY_VALUES:
                    value = a[j + 1 :] or (args[i] if i < len(args) else "")
                    if not a[j + 1 :]:
                        i += 1
                    if ch == "C":
                        chdir = value
                    if ch == "r" and value:
                        files.append(value)
                    break
                if ch == "e":
                    if a[j + 1 :]:
                        programs.append(a[j + 1 :])
                    elif i < len(args):
                        programs.append(args[i])
                        i += 1
                    break
            continue
        last = a[-1]
        if (
            len(a) >= 2
            and last in letters
            and all(c.isalpha() for c in a[1:])
            and flag not in takes - {"-B", "-R", "-E"}
        ):
            if i < len(args):
                programs.append(args[i])
                i += 1
            continue
        if lang == "php" and flag in ("-B", "-R", "-E"):  # php code run before, per line, after
            programs.append(a[2:] or (args[i] if i < len(args) else ""))
            i += 0 if a[2:] else 1
            continue
        if flag[1:] in letters and len(a) > 2 and lang != "js":
            programs.append(a[2:])  # -cPROG, -ePROG
            continue
        if flag in takes:
            value = a[2:]
            if not value and i < len(args):
                value, i = args[i], i + 1
            if flag in file_values and value:
                files.append(value)
            if lang == "php" and flag == "-d" and (m := _PHP_FILE_SETTINGS.match(value)):
                files.append(m[1].strip("'\""))
            if lang in ("php", "r", "other") and flag == "-f" and value:
                return _Call(lexer, [], args[i:], files=files, operands_read=True, script=value)  # php -f, R -f
    operands = args[i:]
    if lang == "python" and programs:
        return _Call(lexer, programs, operands, files=files)
    if not programs:
        if not (from_stdin or not operands):
            return _Call(lexer, [], operands[1:], files=[*files, operands[0]], operands_read=True, script=operands[0])
        if not stdin:  # `python3 < file`, a terminal: a program the gate can't see
            return _Call(lexer, [], operands, files=files, piped="")
        texts = [_printed(t) for t in stdin]
        piped = next((t[len(PIPED) :] for t in texts if t.startswith(PIPED)), None)
        texts = [t for t in texts if not t.startswith(PIPED)]
        return _Call(lexer, texts, operands, loops, chdir, files, in_place=in_place, piped=piped)
    return _Call(lexer, programs, operands, loops, chdir, files, in_place=in_place)


def _writes_a_file(scan: _Scan, m: re.Match[str]) -> bool:
    """Whether an R print call writes a file instead (``writeLines(x, p)``, ``cat(x, file = p)``): no print."""
    if scan.lang != "r" or not re.match(r"(?:writeLines|cat)\b", m[0]):
        return False
    args = scan.args(m.end() - 1)
    if not args:
        return False
    named = any(re.match(r"\s*(?:con|file)\s*=", scan.masked[a:b]) for a, b in args)
    return named or (m[0].startswith("writeLines") and len(args) >= 2)


# Modules that run another module (`python3 -m cProfile -m timeit …`): judged as the module they run.
WRAPPER_MODULES = frozenset({"cProfile", "profile", "trace", "pdb"})
# Modules that run what stdin holds as Python, a line at a time (`python3 -m code <<X`).
STDIN_MODULES = frozenset({"code", "asyncio"})


# Python's names for the folder it runs in.
_CURDIR = re.compile(r"os\.(?:path\.)?curdir|os\.getcwdb?\(\s*\)|(?:pathlib\.)?Path\.cwd\(\s*\)")


def timeit_programs(args: list[str]) -> list[str]:
    """``python -m timeit``'s inline Python: each ``-s``/``--setup`` value and every statement after the options
    (getopt: ``-n``/``-r``/``-u`` take a value, ``-sX`` is ``-s X``, ``--`` ends them). Python run as written, like
    a ``-c`` program."""
    programs: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return programs + args[i + 1 :]
        if not a.startswith("-") or a == "-":
            return programs + args[i:]
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            takes = any(o.startswith(name) for o in ("--setup", "--number", "--repeat", "--unit"))
            if name != "--" and "--setup".startswith(name) and len(name) > 2:
                programs.append(value if eq else (args[i + 1] if i + 1 < len(args) else ""))
            i += 1 if eq or not takes else 2
            continue
        for j, letter in enumerate(a[1:], 1):
            if letter in "snru":
                value = a[j + 1 :] or (args[i + 1] if i + 1 < len(args) else "")
                if letter == "s":
                    programs.append(value)
                i += 0 if a[j + 1 :] else 1
                break
        i += 1
    return programs


def program_reads(name: str, args: list[str], stdin: Sequence[str] = ()) -> ProgramReads | None:
    """What ``name args`` reads and writes when ``name`` is one of this module's interpreters (see the module's
    docstring), with ``stdin`` the programs it would get there (here-documents, here-strings, a pipe's text); None
    for another command, or a program that does neither."""
    from scout.kb.raw_read import program_name

    name = program_name(name)  # on a case-insensitive disk `PYTHON3` runs python3
    if not INTERPRETER.fullmatch(name):
        return None
    call = _call(name, args, stdin)
    if call is None:
        return None
    out = ProgramReads()
    text = "\n".join(call.programs)
    scan = _Scan(text, call.lang)
    reads_operands = call.loops or call.operands_read or scan.reads_operands()
    scan.judge(out)
    if reads_operands or scan.argv_read or scan.argv_listed:
        out.reads += [(o, scan.argv_listed or FILE) for o in call.operands if o not in ("-", "--")]
    out.reads += [(f, FILE) for f in call.files]
    # `ruby -i`, or a program writing to its one operand (`open(sys.argv[1], "w")`): it rewrites what it's given. With
    # more operands, which one it writes isn't known (`open(sys.argv[2], "w")` may be a copy out): argv_writes. With
    # none it gets (xargs, a feed), the path is nowhere the gate can see: a built write.
    out.operand_writes = bool(call.operands) and (call.in_place or (scan.argv_write and len(call.operands) == 1))
    out.argv_writes = scan.argv_write and len(call.operands) > 1 and not call.in_place
    out.writes_built = out.writes_built or (scan.argv_write and not call.operands)
    if call.piped is not None:  # `cmd | python3`, `python3 < f`: a program the gate can't read
        out.built = True
        out.unaccounted = out.unaccounted or bool(_KB_NAME.search(call.piped))
    if call.script is not None:  # a script: what it reads isn't in the command, so the gate judges the file
        out.script = call.script  # Scout's own, or one it records
        out.script_bare = call.bare
    elif call.operands_read and not call.programs:  # a module: what it reads isn't in the command either
        out.built = True
    if re.search(r"\$__scout_\w+__", text):  # live_run's placeholder for what the shell fills in
        out.built = out.opaque = True
    if re.search(_RUNS_CODE.get(call.lang, r"(?!)"), scan.masked):  # code it builds or reads, then runs
        out.built = out.evals = True
    out.sends = bool(
        re.search(_SENDS.get(call.lang, r"(?!)"), scan.masked) or re.search(_SENDS_TEXT.get(call.lang, r"(?!)"), text)
    )
    out.links = out.links or bool(re.search(_LINKS.get(call.lang, r"(?!)"), scan.masked))
    prints = (_PRINTS_IN_PLACE if call.in_place else _PRINTS).get(call.lang)
    out.prints = prints is not None and any(not _writes_a_file(scan, m) for m in re.finditer(prints, scan.masked))
    out.operands = [o for o in call.operands if o not in ("-", "--")]
    if call.lang == "python":
        out.imports = _python_imports(scan.masked)
        letters = "".join(a[1:] for a in _python_flags(args))
        out.no_local_path = "I" in letters or "P" in letters
        out.no_env_path = "I" in letters or "E" in letters
    if call.chdir:

        def into(p: str) -> str:
            if p.startswith(("/", "~")):
                return p
            return (call.chdir or "") if p == "." else posixpath.join(call.chdir or "", p)

        out.literal = [into(p) for p in out.literal]
        out.writes = [into(p) for p in out.writes]
        out.spelled = [(p if live == TILDE else into(p), how, live) for p, how, live in out.spelled]
        out.trees = [into(p) for p in out.trees]
    out.literal = list(dict.fromkeys(out.literal))
    out.spelled = list(dict.fromkeys(out.spelled))
    out.writes = list(dict.fromkeys(out.writes))
    return out or None


def _python_imports(masked: str) -> list[str]:
    """The top-level modules a Python program imports (``import a.b, c as d``, ``from e.f import g``) that aren't in
    the standard library: code Python finds on its path, which may be a file the run wrote."""
    import sys

    names: list[str] = []
    for statement in re.split(r"[\n;]", masked):
        statement = statement.strip()
        found = re.match(r"from\s+([A-Za-z_]\w*)[\w.]*\s+import\b", statement)
        if found is not None:
            names.append(found[1])
            continue
        found = re.match(r"import\s+(.+)", statement)
        if found is not None:
            names += [m[1] for m in (re.match(r"\s*([A-Za-z_]\w*)", part) for part in found[1].split(",")) if m]
    return list(dict.fromkeys(n for n in names if n not in sys.stdlib_module_names and n != "__future__"))


def _python_flags(args: list[str]) -> list[str]:
    """The single-dash flags before a Python command's program (``-I``, ``-Ec``), up to its ``-c``, ``-m`` or script."""
    flags: list[str] = []
    for a in args:
        if not a.startswith("-") or a in ("-", "--") or a.startswith("--"):
            break
        flags.append(a)
        if "c" in a[1:] or a.startswith("-m"):
            break
    return flags


def _printed(text: str) -> str:
    """A program piped in by ``echo`` or ``printf`` (``echo 'print(1)' | python3``): what it prints. Text from any
    other command is marked :data:`PIPED` (live_run's), and stays so."""
    if text.startswith(PIPED) or not re.match(r"\s*(?:echo|printf)\s", text):
        return text
    try:
        words = shlex.split(text)
    except ValueError:
        return text
    return " ".join(w for w in words[1:] if not re.fullmatch(r"-[neE]+", w))


# ----- reading a program's text ----------------------------------------------------------------------------

_COMMENT = {"python": "#", "ruby": "#", "r": "#", "php": "#|//", "js": "//", "lua": "--"}


_ESCAPE = re.compile(
    r"\\(?:x([0-9A-Fa-f]{2})|u\{([0-9A-Fa-f]{1,6})\}|u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8})|([0-9]{1,3})|(.))", re.S
)


def _unescape(text: str, lang: str) -> str | None:
    r"""A string literal's escapes decoded as ``lang`` reads them (``\x6b``, ``\u006b``, ``\u{6b}``, ``\153``;
    Lua's ``\107`` is decimal); None for one it can't decode (Python's ``\N{…}``)."""

    def one(m: re.Match[str]) -> str:
        hex2, brace, u4, u8, digits, other = m.groups()
        code = hex2 or brace or u4 or u8
        if code is not None:
            return chr(int(code, 16))
        if digits is not None:
            if lang == "lua":
                return chr(int(digits) % 256)
            octal = re.match(r"[0-7]+", digits)
            if octal is None:
                return "\\" + digits
            return chr(int(octal[0], 8)) + digits[octal.end() :]
        if other == "N" and lang == "python":
            raise ValueError("a named escape")
        return {"n": "\n", "t": "\t", "r": "\r"}.get(other, other)

    try:
        return _ESCAPE.sub(one, text)
    except (ValueError, OverflowError):
        return None


def _spans(text: str, lang: str) -> tuple[list[tuple[int, int]], str]:
    """The string literals in ``text`` (start, end) and ``text`` with their insides and its comments blanked."""
    spans: list[tuple[int, int]] = []
    masked = list(text)
    comment = re.compile(_COMMENT[lang])
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if lang == "python" and text.startswith(('"""', "'''"), i):
            quote, j, end = text[i : i + 3], i + 3, n
            while j < n:  # a backslash keeps the next character in the string, a raw string's too (`\"""`)
                if text[j] == "\\":
                    j += 2
                elif text.startswith(quote, j):
                    end = j + 3
                    break
                else:
                    j += 1
        elif lang == "lua" and (m := re.match(r"\[(=*)\[", text[i:])):
            close = "]" + m[1] + "]"
            end = text.find(close, i + len(m[0]))
            end = n if end < 0 else end + len(close)
        elif c in "'\"" or (c == "`" and lang in ("js", "ruby", "php")):
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            end = min(j + 1, n)
        elif comment.match(text, i) and not (lang == "ruby" and text.startswith("#{", i)):
            end = text.find("\n", i)
            end = n if end < 0 else end
            masked[i:end] = " " * (end - i)
            i = end
            continue
        else:
            i += 1
            continue
        spans.append((i, end))
        masked[i + 1 : end - 1] = " " * max(0, end - i - 2)
        i = end
    return spans, "".join(masked)


_PAIRS = {"(": ")", "[": "]", "{": "}"}


def _open_paren(masked: str, close: int) -> int | None:
    """The ``(`` that the ``)`` at ``close`` closes, else None."""
    depth = 0
    for i in range(close, -1, -1):
        if masked[i] == ")":
            depth += 1
        elif masked[i] == "(":
            depth -= 1
            if depth == 0:
                return i
    return None


def _close(masked: str, at: int) -> int:
    """The index just past the bracket that closes the one at ``at``."""
    want: list[str] = []
    for j in range(at, len(masked)):
        c = masked[j]
        if c in _PAIRS:
            want.append(_PAIRS[c])
        elif want and c == want[-1]:
            want.pop()
            if not want:
                return j + 1
    return len(masked)


def _split_top(masked: str, start: int, end: int, seps: str) -> list[tuple[int, int]]:
    """``masked[start:end]`` split at top-level separators (any of ``seps``)."""
    parts, depth, at = [], 0, start
    for j in range(start, end):
        c = masked[j]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and c in seps:
            parts.append((at, j))
            at = j + 1
    parts.append((at, end))
    return [(a, b) for a, b in parts if masked[a:b].strip()]


def _statement_end(masked: str, at: int, lang: str) -> int:
    """Where an expression that starts at ``at`` ends: a top-level newline, ``;``, a closing bracket or ``,``, or
    (Lua, Ruby, R without parentheses) a word that follows a complete operand."""
    depth, j, n = 0, at, len(masked)
    while j < n:
        c = masked[j]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return j
            depth -= 1
        elif depth == 0 and c in "\n;,":
            return j
        elif depth == 0 and c.isspace() and lang in ("lua", "ruby", "python", "r"):
            before = masked[at:j].rstrip()
            after = masked[j:].lstrip()
            ends_operand = bool(before) and (before[-1].isalnum() or before[-1] in "_'\")]`")
            if ends_operand and after and (after[0].isalpha() or after[0] == "_"):
                word = re.match(r"\w+", after)
                if word is None or word[0] not in ("and", "or", "not", "in"):
                    return j
        j += 1
    return n


@dataclass
class _Value:
    # "lit": a whole path; "pre": a path that starts with ``text``; "built"; "argv": the operands; "under": a path a
    # listing of folder ``text`` gives (glob.glob, Path.glob, os.walk's folder); "name": a name in folder ``text``
    # (os.listdir), a path only once joined to a folder
    kind: str
    text: str = ""


_BUILT = _Value("built")


def _join(parts: list[_Value], sep: str) -> _Value:
    """Parts joined as a path (``sep`` "/") or a string (``sep`` "")."""
    text = ""
    for k, part in enumerate(parts):
        if part.kind == "argv" and k == 0:
            return part  # the operand itself
        rest = parts[k + 1 :]
        climbs = any(  # a part that may leave the folder: built, absolute, or with `..` (a listed name can't)
            r.kind not in ("lit", "name") or r.text.startswith("/") or ".." in r.text.split("/") for r in rest
        )
        if part.kind == "under" and k == 0:
            return _BUILT if climbs else part  # below the folder a listing gave it (unless what follows climbs out)
        if part.kind == "name" and k and sep and text and ".." not in text.split("/"):
            return _BUILT if climbs else _Value("under", text)  # a listed name joined to a folder: below it
        if part.kind not in ("lit", "pre"):
            return _Value("pre", text) if text else _BUILT
        if sep and k and part.text.startswith("/"):
            text = part.text
        elif sep and k:
            text = posixpath.join(text, part.text) if text else part.text
        else:
            text += part.text
        if part.kind == "pre":
            return _Value("pre", text)
    return _Value("lit", text)


# Calls whose result is a path made of their arguments: joined as path parts, or passed through (the first).
_JOINS = {
    "python": r"(?:os\.path\.join|posixpath\.join|(?:pathlib\.)?(?:Pure(?:Posix)?)?Path|PosixPath)",
    "ruby": r"(?:File\.join|Pathname(?:\.new)?)",
    "js": r"(?:[\w$]+\.(?:posix\.)?)?(?:join|resolve)",
    "php": r"(?!)",
    "lua": r"(?!)",
    "r": r"(?:file\.path)",
}
_PASS = {
    "python": r"(?:os\.path\.(?:expanduser|abspath|realpath|normpath|expandvars)|os\.fspath|str)",
    "ruby": r"(?:File\.(?:expand_path|absolute_path|realpath))",
    "js": r"(?:path\.normalize|String)",
    "php": r"(?:realpath)",
    "lua": r"(?!)",
    "r": r"(?:normalizePath|path\.expand)",
}
_CONCAT = {"python": "+", "ruby": "+", "js": "+", "php": ".", "lua": "..", "r": "\0"}
_ARGV = {
    "python": r"\bsys\.argv\b",
    "ruby": r"\bARGV\b|\$\*",
    "js": r"\bprocess\.argv\b|\bDeno\.args\b|\bBun\.argv\b",
    "php": r"\$argv\b|\$_SERVER\s*\[\s*['\"]argv",
    "lua": r"\barg\s*\[|\.\.\.",
    "r": r"\bcommandArgs\s*\(",
}
# The operand list itself, whole, sliced or reordered: what a loop goes over when its variable is an operand
# (`for p in sys.argv[1:]`, `ARGV.each { |p| … }`, `for (const p of process.argv.slice(2))`). Anything made from the
# operands another way (`open(sys.argv[1]).read().split()`) is no operand list: its items are built at run time.
_INDEX = r"(?:\s*\[[^\[\]()]*\])?"
_OPERAND_LIST = {
    "python": rf"sys\.argv{_INDEX}",
    "ruby": rf"(?:ARGV|\$\*){_INDEX}"
    r"(?:\.(?:drop|take|first|last|sort|uniq|reverse|compact|to_a|dup)(?:\(\s*\d*\s*\))?)*"
    r"(?:\.(?:each|each_with_index|each_entry|map|flat_map|collect|select|filter|reject)\b)?",
    "js": r"(?:process\.argv|Deno\.args|Bun\.argv)"
    r"(?:\.(?:slice|sort|reverse|toSorted|toReversed|entries|values)\(\s*[\d\s,-]*\))*",
    "php": r"\$argv|array_(?:slice|reverse|unique|values)\(\s*\$argv\s*(?:,[\s\d,-]*)?\)",
    "lua": r"(?:ipairs|pairs)\(\s*(?:arg|\{\s*\.\.\.\s*\})\s*\)",
    "r": rf"commandArgs\(\s*(?:(?:trailingOnly\s*=\s*)?(?:TRUE|T|FALSE|F))?\s*\){_INDEX}",
}
# The operand list's own name, for a program that adds to it (`sys.argv += …`, `ARGV << …`): no operand list then.
_ARGV_NAME = {
    "python": r"\bsys\.argv",
    "ruby": r"\bARGV|\$\*",
    "js": r"\b(?:process\.argv|Deno\.args|Bun\.argv)",
    "php": r"\$argv\b",
    "lua": r"\barg\b",
    "r": r"(?!)",
}
# Python calls that give the list they're handed back, reordered, counted or as paths: `sorted(sys.argv[1:])`,
# `enumerate(sys.argv[1:], 1)`, `map(Path, sys.argv[1:])`.
_PY_SAME_ITEMS = r"(?:sorted|list|tuple|set|reversed|iter|enumerate)\s*\("
_PY_MAPS_PATHS = r"map\s*\(\s*(?:(?:pathlib\.)?(?:Pure(?:Posix)?)?Path|PosixPath|str|os\.fspath)\s*,"
# Where a JS callback or a Ruby block takes each item of the list it's called on: group 1 is its parameters.
_JS_EACH = (
    r"\.(?:forEach|map|flatMap|filter|some|every|find|findLast)\s*\(\s*(?:async\s+)?(?:function\b\s*[\w$]*\s*)?"
    r"\(?\s*([\w$\s,]*?)\s*\)?\s*(?:=>|\{)"
)
_RUBY_BLOCK = r"(?:\{|\bdo\b)[ \t]*(?:\|([^|\n]*)\|)?"
# A program that reads the files its operands name without naming them: fileinput, ARGF and kin.
_READS_OPERANDS = {
    "python": r"\bfileinput\.input\s*\(\s*\)",
    "ruby": r"\bARGF\b|\$<|(?<![\w.:])(?:gets|readlines|readline)\b",
    "js": r"(?!)",
    "php": r"(?!)",
    "lua": r"(?!)",
    "r": r"(?!)",
}
# Assignments a variable's value can come from.
_ASSIGN = {
    "python": r"(?<![\w.]){name}\s*(?::\s*[\w.\[\]]+\s*)?=(?!=)\s*",
    "ruby": r"(?<![\w.@$]){name}\s*=(?![=~])\s*",
    "js": r"(?<![\w.$]){name}\s*=(?![=>])\s*",
    "php": r"\${name}\s*=(?![=>])\s*",
    "lua": r"(?<![\w.]){name}\s*=(?!=)\s*",
    "r": r"(?<![\w.]){name}\s*(?:<<?-|=(?!=))\s*",
}
_IDENT = {"python": r"[A-Za-z_]\w*", "ruby": r"[a-z_]\w*", "js": r"[A-Za-z_$][\w$]*", "php": r"\$[A-Za-z_]\w*",
          "lua": r"[A-Za-z_]\w*", "r": r"[A-Za-z.][\w.]*"}  # fmt: skip


# (call head, path argument, mode argument or None, mode keyword or None, how): each call reads a path.
_Read = tuple[str, int, int | None, str | None]
_READS: dict[str, list[_Read]] = {
    "python": [
        (r"(?<![\w.])(?:io\.|codecs\.|builtins\.|gzip\.|bz2\.|lzma\.|tokenize\.)?open", 0, 1, "mode"),
        (r"\bos\.open", 0, None, None),  # flags: judged below
        (
            r"\b(?:linecache\.getlines?|np\.(?:loadtxt|genfromtxt|load|fromfile)|numpy\.(?:loadtxt|genfromtxt|load)"
            r"|(?:pd|pandas)\.read_\w+|runpy\.run_path|imp\.load_source)",
            0,
            None,
            None,
        ),
        (r"\bfileinput\.input", 0, None, None),
    ],
    "ruby": [
        (r"\b(?:File|IO)\.(?:open|new)", 0, 1, "mode"),
        (
            r"\b(?:File|IO)\.(?:read|readlines|foreach|binread|readlink)|\bCSV\.(?:read|foreach|open|table)"
            r"|\bYAML\.(?:load_file|safe_load_file|unsafe_load_file)|\bJSON\.load_file"
            r"|(?<![\w.:])(?:load|require_relative)",
            0,
            None,
            None,
        ),
        (r"(?<![\w.:])open", 0, 1, "mode"),
    ],
    "js": [
        (
            r"(?<![\w$])(?:[\w$]+\.)*(?:readFileSync|readFile|createReadStream|readTextFile|readTextFileSync)",
            0,
            None,
            None,
        ),
        (
            r"(?<![\w$])(?:[\w$]+\.)*openSync|(?<![\w$])(?:fs|fsp|promises)(?:\.promises)?\.open|\bDeno\.open",
            0,
            1,
            "flag",
        ),
        (r"\bBun\.file", 0, None, None),
        (r"(?<![\w$.])require|(?<![\w$.])import", 0, None, None),
    ],
    "php": [
        (r"(?<![\w$>:])(?:fopen|gzopen|SplFileObject)", 0, 1, None),
        (
            r"(?<![\w$>:])(?:file_get_contents|file|readfile|highlight_file|show_source|php_strip_whitespace"
            r"|parse_ini_file|simplexml_load_file|md5_file|sha1_file|gzfile|readgzfile|include|include_once|require"
            r"|require_once)",
            0,
            None,
            None,
        ),
        (r"(?<![\w$>:])hash_file", 1, None, None),
    ],
    "lua": [
        (r"\bio\.open", 0, 1, None),
        (r"\bio\.(?:lines|input)|(?<![\w.])(?:dofile|loadfile)", 0, None, None),
    ],
    "r": [
        (r"(?<![\w.])file", 0, 1, "open"),
        (
            r"(?<![\w.:])(?:(?:readr|vroom|data\.table|jsonlite|yaml|readxl)::)?(?:readLines|readRDS|readChar|readBin"
            r"|scan|source|sys\.source|load|fread|read_(?:csv2?|tsv|file|lines|delim|rds|yaml|json|excel|table)"
            r"|read\.(?:csv2?|table|delim2?|fwf|dcf)|fromJSON|vroom)",
            0,
            None,
            None,
        ),
    ],
}
# Copies and moves: (call head, source argument, target argument).
_COPIES: dict[str, list[tuple[str, int, int]]] = {
    "python": [(r"\bshutil\.(?:copy\w*|move)|\bos\.(?:rename|replace|renames|link)", 0, 1)],
    "ruby": [(r"\b(?:FileUtils\.(?:cp\w*|copy\w*|mv|move|ln\w*|install)|File\.(?:rename|link))", 0, 1)],
    "js": [(r"(?<![\w$])(?:[\w$]+\.)*(?:copyFileSync|copyFile|cpSync|cp|renameSync|rename|linkSync|link)", 0, 1)],
    "php": [(r"(?<![\w$>:])(?:copy|rename|link)", 0, 1)],
    "lua": [(r"\bos\.rename", 0, 1)],
    "r": [(r"(?<![\w.])file\.(?:copy|rename|link|append)", 0, 1)],
}
# The read heads of each language, one pattern: a call to one is judged by its path.
_READ_HEADS = {lang: "|".join(head for head, *_ in reads) or r"(?!)" for lang, reads in _READS.items()}
# Listings: (call head, root argument, recursive?) — None for "recursive when its pattern has `**`".
_LISTS: dict[str, list[tuple[str, int, bool | None]]] = {
    "python": [
        (r"\bos\.(?:listdir|scandir)|\.iterdir", 0, False),
        (r"\bos\.walk|\.rglob", 0, True),
        (r"\bglob\.i?glob|(?<![\w.])i?glob|\.glob", 0, None),
    ],
    "ruby": [
        (r"\bDir\.(?:entries|children|each_child|foreach)", 0, False),
        (r"\bDir\.glob", 0, None),
        (r"\bDir\[", 0, None),
    ],
    "js": [
        (r"(?<![\w$])(?:[\w$]+\.)*(?:readdirSync|readdir|opendirSync|opendir)", 0, False),
        (r"(?<![\w$])(?:[\w$]+\.)*(?:globSync|glob)", 0, None),
    ],  # fmt: skip
    "php": [
        (r"(?<![\w$>:])(?:scandir|opendir)", 0, False),
        (r"(?<![\w$>:])glob", 0, None),
        (r"\bRecursiveDirectoryIterator", 0, True),
    ],  # fmt: skip
    "lua": [(r"\blfs\.dir", 0, False)],
    "r": [(r"(?<![\w.])(?:list\.files|dir|list\.dirs)", 0, False), (r"(?<![\w.])Sys\.glob", 0, None)],
}
# Writes: (call head, path argument). A read call with a mode that writes (``open(p, "w")``) is one too.
_WRITES: dict[str, list[tuple[str, int]]] = {
    "python": [(r"\b(?:json|yaml|pickle|toml|tomli_w)\.(?:safe_)?dump_?file", 0)],
    "ruby": [(r"\b(?:File|IO)\.(?:write|binwrite)|\bFileUtils\.(?:touch|mkdir_p)", 0)],
    "js": [(r"(?<![\w$])(?:[\w$]+\.)*(?:writeFileSync|writeFile|appendFileSync|appendFile|createWriteStream"
            r"|writeTextFileSync|writeTextFile|truncateSync)|\bBun\.write", 0)],
    "php": [(r"(?<![\w$>:])(?:file_put_contents|touch|tempnam)", 0)],
    "lua": [(r"\bio\.output", 0)],
    "r": [(r"(?<![\w.:])(?:writeLines|saveRDS|write\.(?:csv2?|table)|write_(?:csv|tsv|lines|file|rds)|write)", 1),
          (r"(?<![\w.:])sink", 0), (r"(?<![\w.:])(?:cat|save)", 99)],  # cat(…, file=p): only by name
}  # fmt: skip
# Methods whose receiver is the path written: Path(p).write_text(…).
_WRITE_METHODS = r"\.(?:write_text|write_bytes|touch|binwrite)\s*\("
# Calls that use a path's name only (a listing's, a test, a size): judged as names, never as reads.
_NAMES: dict[str, list[tuple[str, int]]] = {
    "python": [(r"\bos\.(?:path\.(?:exists|isfile|isdir|islink|getsize|getmtime|getctime|lexists|basename"
                r"|dirname|split|splitext)|stat|lstat|access|makedirs|mkdir)|\bshutil\.disk_usage", 0)],
    "ruby": [(r"\b(?:File|Dir|FileTest)\.(?:exist\?|exists\?|file\?|directory\?|size\??|mtime|basename|dirname"
              r"|extname|stat|mkdir)|\bFileUtils\.mkdir", 0)],
    "js": [(r"(?<![\w$])(?:[\w$]+\.)*(?:existsSync|statSync|lstatSync|accessSync|mkdirSync|basename|dirname"
            r"|extname)", 0)],
    "php": [(r"(?<![\w$>:])(?:file_exists|is_file|is_dir|filesize|filemtime|basename|dirname|pathinfo|mkdir"
             r"|realpath)", 0)],
    "lua": [],
    "r": [(r"(?<![\w.:])(?:file\.exists|dir\.exists|file\.info|file\.size|basename|dirname|dir\.create)", 0)],
}  # fmt: skip
# Methods whose receiver is a path tested or named only: Path(p).exists().
_NAME_METHODS = r"\.(?:exists|is_file|is_dir|is_symlink|stat|lstat|mkdir|name|stem|suffix|parent)\b"


# Shell commands: (call head, kind) — "shell": its first argument is a command line; "argv": a program and its
# arguments (a list, or the rest of the call's arguments).
_RUNS: dict[str, list[tuple[str, str]]] = {
    "python": [(r"\bos\.(?:system|popen)|\bsubprocess\.(?:getoutput|getstatusoutput)|\bcommands\.getoutput", "shell"),
               (r"\bsubprocess\.(?:run|call|check_call|check_output|Popen)|\bos\.(?:exec\w+|spawn\w+|posix_spawnp?)"
                r"|\bpty\.spawn", "argv")],
    "ruby": [(r"(?<![\w.:])(?:system|exec|spawn)|\bIO\.popen|\bOpen3\.(?:capture\w*|popen\w*)", "argv")],
    "js": [(r"(?<![\w$])(?:[\w$]+\.)*(?:execSync|exec)", "shell"),
           (r"(?<![\w$])(?:[\w$]+\.)*(?:execFileSync|execFile|spawnSync|spawn)|\bBun\.spawn(?:Sync)?", "argv")],
    "php": [(r"(?<![\w$>:])(?:shell_exec|system|exec|passthru|popen|proc_open)", "shell")],
    "lua": [(r"\bos\.execute|\bio\.popen", "shell")],
    "r": [(r"(?<![\w.])(?:system|shell|pipe)", "shell"), (r"(?<![\w.])system2", "argv")],
}  # fmt: skip
_CHDIR = {
    "python": r"\bos\.chdir",
    "ruby": r"\bDir\.chdir",
    "js": r"\bprocess\.chdir|\bDeno\.chdir",
    "php": r"(?<![\w$>:])chdir",
    "lua": r"\blfs\.chdir",
    "r": r"(?<![\w.])setwd",
}
# Python's calls that open, list, copy, change folder or run (the heads above, Path's read methods, exec and kin):
# in an f-string's code they make the program build what it opens (_Scan.judge).
_PY_HEADS = "|".join(
    [
        *(head for head, *_ in _READS["python"]),
        *(head for head, *_ in _LISTS["python"]),
        *(head for head, *_ in _COPIES["python"]),
        *(head for head, _kind in _RUNS["python"]),
        _CHDIR["python"],
        r"\bPath",
    ]
)
_PY_METHODS = r"\.(?:read_text|read_bytes|open|read|readlines|iterdir|glob|rglob)"
# The dotted names of the calls the scan judges itself (reads, lists, copies, runs, folder changes, writes, tests).
_JUDGED = re.compile("|".join([_PY_HEADS, *(h for h, _i in _WRITES["python"]), *(h for h, _i in _NAMES["python"])]))
_ACTS = rf"(?:{_PY_HEADS}|{_PY_METHODS})\s*\(|{_RUNS_CODE['python']}"


class _Scan:
    """One program's text in one language."""

    def __init__(self, text: str, lang: str) -> None:
        self.text, self.lang = text, lang
        self.spans, self.masked = _spans(text, lang)
        # pathlib's Path under another name: `from pathlib import Path as P`, `import pathlib as pl` (`pl.Path`)
        self.path_names: set[str] = set()
        if lang == "python":
            for m in re.finditer(r"\bfrom\s+pathlib\s+import\s+([^\n;]+)", self.masked):
                for part in m[1].strip("() ").split(","):
                    got = re.fullmatch(r"\s*(?:Pure(?:Posix)?)?Path\s+as\s+([A-Za-z_]\w*)\s*", part)
                    if got:
                        self.path_names.add(got[1])
            for m in re.finditer(r"\bimport\s+pathlib\s+as\s+([A-Za-z_]\w*)", self.masked):
                self.path_names |= {f"{m[1]}.Path", f"{m[1]}.PurePath"}
        # A name imported under another (`from io import open as oo`, `from builtins import (open as b)`): the
        # dotted names it stands for, so a call through it is judged as the head it is (_heads).
        self.aliases: dict[str, list[str]] = {}
        if lang == "python":
            for m in re.finditer(r"\bfrom\s+([A-Za-z_][\w.]*)\s+import\s+(\([^)]*\)|[^\n;]+)", self.masked):
                for part in m[2].strip("() \t\\").split(","):
                    got = re.fullmatch(r"\s*([A-Za-z_]\w*)\s+as\s+([A-Za-z_]\w*)\s*", part)
                    if got and got[1] != got[2]:
                        names = [f"{m[1]}.{got[1]}", *([got[1]] if m[1] == "builtins" else [])]
                        self.aliases.setdefault(got[2], []).extend(names)
        # A module under another name (`import shutil as s`, `__import__("shutil")`, `importlib.import_module(…)`):
        # its spellings, as regular expressions over the program's text, so a call through one is judged (_heads).
        self.modules: dict[str, list[str]] = {}
        if lang == "python":
            for m in re.finditer(r"\bimport\s+([A-Za-z_][\w.]*)\s+as\s+([A-Za-z_]\w*)", self.masked):
                self.modules.setdefault(m[1], []).append(rf"(?<![\w.]){re.escape(m[2])}")
            for m in re.finditer(r"(?:\b__import__|\bimport_module)\s*\(\s*(['\"])([A-Za-z_][\w.]*)\1\s*\)", text):
                spelled = rf"(?:\b__import__|\bimport_module)\s*\(\s*['\"]{re.escape(m[2])}['\"]\s*\)"
                self.modules.setdefault(m[2], []).append(spelled)
        self.starts = {a: b for a, b in self.spans}
        self.argv_read = False
        # It lists a folder its operands give (`os.walk(sys.argv[1])`): they're read as folders (COVERS when the
        # listing goes down the tree), not as files.
        self.argv_listed: str | None = None
        self.argv_write = False  # it writes to a path its operands give (`open(sys.argv[1], "w")`)
        self.chdirs: list[_Value] = []
        self.used: set[tuple[int, int]] = set()  # the literals a judged call's path arguments spell

    # -- what an expression spells ------------------------------------------------------------------------

    def _literal(self, a: int, b: int) -> _Value:
        """The string literal at ``text[a:b]``: its text, or the part before an interpolation."""
        token = self.text[a:b]
        prefix = ""
        if self.lang == "python":
            m = re.match(r"[rRbBuUfF]{0,2}", self.text[max(0, a - 2) : a][::-1])
            prefix = self.text[a - len(m[0]) : a].lower() if m else ""
        quote = token[:3] if token[:3] in ('"""', "'''") else token[:1]
        if token.startswith("["):  # Lua's long string
            return _Value("lit", re.sub(r"^\[=*\[\n?|\]=*\]$", "", token))
        body = token[len(quote) : len(token) - len(quote)] if len(token) >= 2 * len(quote) else token[len(quote) :]
        live = {
            "python": r"(?<!\{)\{(?!\{)" if "f" in prefix else None,
            "js": r"\$\{" if quote == "`" else None,
            "ruby": r"#\{|#[@$]" if quote == '"' else None,
            "php": r"\$[A-Za-z_{]|\{\$" if quote == '"' else None,
        }.get(self.lang)
        if (self.lang == "ruby" and quote == "`") or (self.lang == "php" and quote == "`"):
            return _BUILT  # a command's output
        cut = re.search(live, body) if live else None
        text = body[: cut.start()] if cut else body
        if self.lang in ("ruby", "php") and quote == "'":
            text = re.sub(r"\\([\\'])", r"\1", text)  # only \\ and \' escape there
        elif "r" not in prefix:
            decoded = _unescape(text, self.lang)
            if decoded is None:
                return _BUILT  # an escape the scan can't decode (`\N{…}` in Python): a path it can't read
            text = decoded
        if cut:
            return _Value("pre", text) if text else _BUILT
        return _Value("lit", text)

    def static_end(self, a: int, b: int) -> int:
        """Where literal ``text[a:b]`` stops being text: its first interpolation (``{``, ``${``, ``#{``, ``$x``),
        else its end."""
        token = self.text[a:b]
        prefix = self.text[max(0, a - 2) : a].lower() if self.lang == "python" else ""
        pattern = {
            "python": r"(?<!\{)\{(?!\{)" if "f" in prefix else None,
            "js": r"\$\{" if token[:1] == "`" else None,
            "ruby": r"#\{|#[@$]" if token[:1] in '"`' else None,
            "php": r"\$[A-Za-z_{]|\{\$" if token[:1] in '"`' else None,
        }.get(self.lang)
        m = re.search(pattern, token) if pattern else None
        return a + m.start() if m else b

    def values(self, a: int, b: int, depth: int = 0) -> list[_Value]:
        """What ``text[a:b]`` can spell as a path: each value it can take (a variable set more than once has
        more than one)."""
        while a < b and self.masked[a].isspace():
            a += 1
        while b > a and self.masked[b - 1].isspace():
            b -= 1
        if a >= b or depth > _MAX_DEPTH:
            return [_BUILT]
        expr = self.masked[a:b]
        if re.search(_ARGV[self.lang], self.text[a:b]):
            return [_Value("argv")]
        if expr[0] == "(" and _close(self.masked, a) == b:
            return self.values(a + 1, b - 1, depth)
        if a in self.starts and self.starts[a] == b:
            self.used.add((a, b))
            return [self._literal(a, b)]
        if self.lang == "python" and re.match(r"[rRbBuUfF]{1,2}['\"]", self.text[a:b]):
            q = a + len(re.match(r"[rRbBuUfF]{1,2}", self.text[a:b])[0])  # type: ignore[index]
            if q in self.starts and self.starts[q] == b:
                self.used.add((q, b))
                return [self._literal(q, b)]
        if self.lang == "python" and _CURDIR.fullmatch(expr):
            return [_Value("lit", ".")]  # `os.curdir`, `os.getcwd()`: the folder it runs in
        # Concatenation: `a + b`, `a .. b`, `a . b`.
        op = _CONCAT[self.lang]
        parts = self._split_op(a, b, op)
        if len(parts) > 1:
            return self._combine([self.values(x, y, depth + 1) for x, y in parts], "")
        if self.lang == "python":
            slash = self._split_op(a, b, "/")
            if len(slash) > 1:
                return self._combine([self.values(x, y, depth + 1) for x, y in slash], "/")
        # A call: a join, a pass-through, R's paste0/paste/sprintf.
        call = re.match(r"([\w.$:]+)\s*\(", expr)
        if call is not None and _close(self.masked, a + call.end() - 1) == b:
            name = call[1]
            args = self.args(a + call.end() - 1)
            if re.fullmatch(_JOINS[self.lang], name) or name in self.path_names:
                return self._combine([self.values(x, y, depth + 1) for x, y in args], "/") if args else [_BUILT]
            if re.fullmatch(_PASS[self.lang], name) and args:
                return self.values(*args[0], depth + 1)
            if self.lang == "r" and name in ("paste0", "paste", "sprintf"):
                plain = [(x, y) for x, y in args if not re.match(r"\s*(?:sep|collapse)\s*=", self.masked[x:y])]
                if name == "sprintf" and plain:
                    first = self.values(*plain[0], depth + 1)
                    return [_Value("pre", v.text.split("%", 1)[0]) if v.kind == "lit" and "%" in v.text else v
                            for v in first]  # fmt: skip
                seps = [_Value("lit", "" if name == "paste0" else " ")]
                for x, y in args:
                    given = re.match(r"\s*sep\s*=\s*", self.masked[x:y])
                    if given is not None:
                        seps = self.values(x + given.end(), y, depth + 1)
                pasted: list[list[_Value]] = []
                for k, (x, y) in enumerate(plain):
                    pasted += [seps] if k else []
                    pasted.append(self.values(x, y, depth + 1))
                return self._combine(pasted, "")
            return [_BUILT]
        tail = re.search(r"\.(?:expanduser|absolute|resolve|as_posix|__str__)\(\)$", expr)
        if self.lang == "python" and tail is not None:  # `Path("x").expanduser()`, `p.resolve()`
            return self.values(a, a + tail.start(), depth + 1)
        # A variable: the values the program assigns it.
        ident = re.fullmatch(_IDENT[self.lang], expr)
        if ident is not None:
            name = expr
            if self.lang == "js" and name in ("__dirname", "__filename"):
                return [_BUILT]
            found: list[_Value] = []
            pattern = _ASSIGN[self.lang].format(name=re.escape(name.lstrip("$")))
            for m in re.finditer(pattern, self.masked):
                if self.lang == "python" and self.masked[: m.start()].rstrip().endswith(","):
                    continue  # the last name of `a, b = …`: below, by its place
                end = _statement_end(self.masked, m.end(), self.lang)
                found += self.values(m.end(), end, depth + 1)
            if self.lang == "python":  # `a, b = x, y`: each name takes the value at its place (else built)
                # at a statement's start: never `f(a, b=1)`'s keyword
                for m in re.finditer(rf"(?:^|(?<=;))[ \t]*({_IDENT['python']}(?:[ \t]*,[ \t]*{_IDENT['python']})+)"
                                     r"[ \t]*,?[ \t]*=(?!=)\s*", self.masked, re.M):  # fmt: skip
                    targets = [t.strip() for t in m[1].split(",")]
                    if name not in targets:
                        continue
                    end = _statement_end(self.masked, m.end(), self.lang)
                    while end < len(self.masked) and self.masked[end] == ",":  # past each top-level comma
                        end = _statement_end(self.masked, end + 1, self.lang)
                    parts = _split_top(self.masked, m.end(), end, ",")
                    if len(parts) == len(targets):
                        found += self.values(*parts[targets.index(name)], depth + 1)
                    else:
                        found.append(_BUILT)  # `a, b = f()`: what each takes isn't spelled out
            for m in re.finditer(_FOR_TARGETS, self.masked):
                targets = [t.strip() for t in m[1].split(",")]
                if name not in targets:
                    continue  # a loop variable: what it takes, from what the loop goes over
                if self._operands(m.end(), self._loop_end(m.end()), depth + 1):
                    found += self._operand(name)  # `for p in sys.argv[1:]`: each operand, as `sys.argv[1]` is
                    continue
                items = self._items(m.end(), self._iter_end(m.end()), depth + 1)
                k = targets.index(name)
                listed = self._listing(m.end(), self._iter_end(m.end()), depth + 1) if items is None else None
                if listed is not None:  # a loop over a listing: below its folder, or names in it
                    found.append(listed[k] if k < len(listed) and (len(targets) > 1 or len(listed) == 1) else _BUILT)
                    continue
                for item in items if items is not None else [None]:
                    if item is None or (len(targets) > 1 and len(item) != len(targets)):
                        found.append(_BUILT)
                    elif len(targets) > 1:
                        found += self.values(*item[k], depth + 1)
                    else:
                        found += self.values(item[0][0], item[-1][1], depth + 1)
            if any(self._operands(x, y, depth + 1) for x, y in self._each(name)):
                found += self._operand(name)
            return found or [_BUILT]
        return [_BUILT]

    # -- a loop over the program's operands ---------------------------------------------------------------

    def _operands(self, a: int, b: int, depth: int = 0) -> bool:
        """Whether ``text[a:b]`` is the program's operand list (:data:`_OPERAND_LIST`): spelled out, inside a Python
        call that hands the same items back (``sorted(…)``, ``enumerate(…)``, ``map(Path, …)``), or a variable the
        program only ever sets to one. Never when the program adds to that list (``sys.argv += …``, ``ARGV << …``,
        ``files.append(…)``): what it adds is no operand."""
        while a < b and self.masked[a].isspace():
            a += 1
        while b > a and self.masked[b - 1].isspace():
            b -= 1
        if a >= b or depth > _MAX_DEPTH + 2:
            return False
        expr = self.masked[a:b]
        if expr[0] == "(" and _close(self.masked, a) == b:
            return self._operands(a + 1, b - 1, depth + 1)
        if re.fullmatch(_OPERAND_LIST[self.lang], expr):
            return not self._grows(_ARGV_NAME[self.lang], argv=True)
        wrap = re.match(rf"{_PY_SAME_ITEMS}|{_PY_MAPS_PATHS}", expr) if self.lang == "python" else None
        if wrap is not None:
            paren = a + expr.index("(")
            args = self.args(paren) if _close(self.masked, paren) == b else []
            index = 1 if expr.startswith("map") else 0
            return index < len(args) and self._operands(*args[index], depth + 1)
        if re.fullmatch(_IDENT[self.lang], expr):
            bare = re.escape(expr.lstrip("$"))
            # (Python's `name: type = …` pattern also reads `for p in name:<NL>    s = …` as one: no assignment)
            sets = [
                m
                for m in re.finditer(_ASSIGN[self.lang].format(name=bare), self.masked)
                if not (self.lang == "python" and "\n" in m[0].rstrip())
            ]
            if not sets or self._grows((r"\$" if self.lang == "php" else r"(?<![\w.$@])") + bare, argv=False):
                return False
            return all(
                self._operands(m.end(), _statement_end(self.masked, m.end(), self.lang), depth + 1) for m in sets
            )
        return False

    def _operand(self, name: str) -> list[_Value]:
        """What a loop's variable over the operand list is: an operand, and a path built at run time too when the
        program changes it where it stands (``p.sub!(…)``, ``p << "…"``, ``p += "…"``, ``$p .= "…"``), which no
        assignment the scan reads shows."""
        ident = (r"\$" if self.lang == "php" else r"(?<![\w.$@])") + re.escape(name.lstrip("$"))
        changes = (
            r"[-+*/.|&^%]{1,2}=|<<|\.\w+!|\.(?:replace|concat|prepend|insert|append|extend)\b|\[[^\]\n]*\]\s*=(?!=)"
        )
        changed = re.search(rf"{ident}\s*(?:{changes})", self.masked) is not None
        return [_Value("argv"), _BUILT] if changed else [_Value("argv")]

    def _grows(self, name: str, *, argv: bool) -> bool:
        """Whether the program puts items of its own into the list ``name`` (a pattern) matches: ``+=``, ``<<``,
        ``.append(…)`` and kin, an item or a slice assigned, ``array_push``/``table.insert``; for the operand list
        itself (``argv``), setting it anew too."""
        adds = (
            r"\+=|<<|\.(?:append|extend|insert|push|unshift|concat|replace|splice|add|update)\b|\[[^\]\n]*\]\s*=(?!=)"
        )
        if argv:
            adds += r"|=(?![=~>])"
        if re.search(rf"(?:{name})\s*(?:{adds})", self.masked):
            return True
        return bool(
            re.search(rf"\b(?:array_push|array_unshift|array_splice|table\.insert)\s*\(\s*(?:{name})", self.masked)
        )

    def _loop_end(self, j: int) -> int:
        """Where the list a ``for … in`` loop goes over, from ``j``, ends: :meth:`_iter_end`, or the ``do`` before a
        Ruby or Lua loop's body."""
        end = self._iter_end(j)
        body = re.search(r"\s+do\b", self.masked[j:end]) if self.lang in ("ruby", "lua") else None
        return j + body.start() if body else end

    def _each(self, name: str) -> list[tuple[int, int]]:
        """The lists the program goes over with ``name`` as each item, where a ``for … in`` loop isn't how: JS's
        ``for (const p of LIST)`` and a callback's parameter (``LIST.forEach(p => …)``), Ruby's block parameter
        (``LIST.each { |p| … }``, ``_1``, ``it``), PHP's ``foreach (LIST as $p)``."""
        out: list[tuple[int, int]] = []
        word = rf"(?<![\w$]){re.escape(name)}(?![\w$])"
        if self.lang == "js":
            for m in re.finditer(
                r"\bfor\s*(?:await\s*)?\(\s*(?:const|let|var)?\s*([\w$]+|[\[{][^()]*?[\]}])\s+of\s+", self.masked
            ):
                if re.search(word, m[1]):
                    out.append((m.end(), _close(self.masked, self.masked.index("(", m.start())) - 1))
            for m in re.finditer(_JS_EACH, self.masked):
                if name in [p.strip() for p in m[1].split(",")]:
                    out.append((self._chain_start(m.start()), m.start()))
        elif self.lang == "ruby":
            for m in re.finditer(_RUBY_BLOCK, self.masked):
                params = [p.strip() for p in m[1].split(",")] if m[1] is not None else ["_1", "it"]
                if name in params:
                    end = len(self.masked[: m.start()].rstrip(" \t"))
                    out.append((self._chain_start(end), end))
        elif self.lang == "php":
            for m in re.finditer(r"\bforeach\s*\(", self.masked):
                inner_end = _close(self.masked, m.end() - 1) - 1
                taken = re.search(r"\s+as\s+", self.masked[m.end() : inner_end])
                if taken is not None and re.search(word, self.masked[m.end() + taken.end() : inner_end]):
                    out.append((m.end(), m.end() + taken.start()))
        return out

    def _chain_start(self, end: int) -> int:
        """Where the expression a method is called on, ending at ``end``, starts: back over names, dots and
        bracketed groups (``process.argv.slice(2)``, ``ARGV[1..]``, ``$*``)."""
        j = end
        while j > 0:
            c = self.masked[j - 1]
            if c in ")]":
                depth, k = 0, j - 1
                while k >= 0:
                    if self.masked[k] in ")]":
                        depth += 1
                    elif self.masked[k] in "([":
                        depth -= 1
                        if depth == 0:
                            break
                    k -= 1
                if k < 0:
                    return end
                j = k
            elif c.isalnum() or c in "_.$" or (c == "*" and self.masked[j - 2 : j - 1] == "$"):
                j -= 1
            else:
                break
        return j

    def _listing(self, a: int, b: int, depth: int = 0) -> list[_Value] | None:
        """What a Python loop over a listing of a folder it spells takes, by position: `glob.glob("kb/*.md")`,
        `Path("kb").glob(…)`/`.rglob(…)`/`.iterdir()` give paths below the folder; `os.walk("kb")` its folders, then
        names; `os.listdir("kb")`/`os.scandir` names. None for anything else (a folder it builds included)."""
        if self.lang != "python" or depth > _MAX_DEPTH + 2:  # a walk's name is a few steps from its folder
            return None
        while a < b and self.masked[a].isspace():
            a += 1
        while b > a and self.masked[b - 1].isspace():
            b -= 1
        expr = self.masked[a:b]
        if re.fullmatch(r"[A-Za-z_]\w*", expr):  # `for f in files`, files one of an os.walk loop's names
            for m in re.finditer(_FOR_TARGETS, self.masked):
                targets = [t.strip() for t in m[1].split(",")]
                if expr in targets and m.end() < a:
                    outer = self._listing(m.end(), self._iter_end(m.end()), depth + 1)
                    k = targets.index(expr)
                    if outer is not None and k < len(outer) and outer[k].kind == "name":
                        return [outer[k]]
            return None
        wrap = re.match(r"(?:sorted|list|tuple|set|reversed|iter|enumerate)\s*\(", expr)
        if wrap is not None and _close(self.masked, a + wrap.end() - 1) == b:
            args = self.args(a + wrap.end() - 1)
            inner = self._listing(*args[0], depth + 1) if len(args) == 1 else None
            if inner is not None and expr.startswith("enumerate"):
                return [_BUILT, *inner[:1]]  # (index, item)
            return inner

        def folder(x: int, y: int, pattern: bool) -> str | None:
            values = self.values(x, y)  # the folder it lists: a literal, or a variable set to one
            if len(values) != 1 or values[0].kind != "lit":
                return None
            text = values[0].text
            if not pattern:
                return text.rstrip("/") or "."
            static = re.split(r"[*?\[]", text)[0]
            return (static.rstrip("/") if static.endswith("/") else posixpath.dirname(static)) or "."

        call = re.match(r"(?:glob\.i?glob|os\.walk|os\.(?:listdir|scandir))\s*\(", expr)
        if call is not None and _close(self.masked, a + call.end() - 1) == b:
            args = self.args(a + call.end() - 1)
            head = call[0]
            root = folder(*args[0], pattern=head.startswith("glob")) if args else "."
            if root is None:
                return None
            if head.startswith("glob"):
                return [_Value("under", root)]
            if head.startswith("os.walk"):
                return [_Value("under", root), _Value("name", root), _Value("name", root)]
            return [_Value("name", root)]
        method = re.search(r"\.(r?glob|iterdir)\s*\(", expr)
        if method is not None and _close(self.masked, a + method.end() - 1) == b:
            receiver = self.values(a, a + method.start(), depth + 1)
            if len(receiver) != 1 or receiver[0].kind != "lit":
                return None
            args = self.args(a + method.end() - 1)
            below = folder(*args[0], pattern=True) if args and method[1] != "iterdir" else "."
            if below is None:
                return None
            return [_Value("under", posixpath.normpath(posixpath.join(receiver[0].text, below)))]
        return None

    def _iter_end(self, j: int) -> int:
        """Where the expression a ``for … in`` loop goes over, from ``j``, ends: a ``:`` (a statement), an ``if`` or
        ``for`` (a comprehension), the bracket closing a comprehension, or the end of the line."""
        depth = 0
        while j < len(self.masked):
            if j in self.starts:
                j = self.starts[j]
                continue
            c = self.masked[j]
            if c in "([{":
                depth += 1
            elif c in ")]}":
                if depth == 0:
                    return j
                depth -= 1
            elif depth == 0 and (c in ":\n" or re.match(r"\s(?:if|for)\b", self.masked[j:])):
                return j
            j += 1
        return j

    def _items(self, a: int, b: int, depth: int, part: str = "") -> list[list[tuple[int, int]]] | None:
        """What a loop over ``text[a:b]`` takes, each item as its elements (one, or a tuple's): a list, tuple or
        set it spells, a dict's keys (``part`` "values", "items": its values, its pairs), ``.keys()``,
        ``.values()``, ``.items()``, ``sorted(…)``/``list(…)`` of one, or a variable the program sets to one.
        None for anything else."""
        while a < b and self.masked[a].isspace():
            a += 1
        while b > a and self.masked[b - 1].isspace():
            b -= 1
        if a >= b or depth > _MAX_DEPTH:
            return None
        expr = self.masked[a:b]
        method = re.search(r"\.(keys|values|items)\(\s*\)$", expr)
        if method is not None:
            return self._items(a, a + method.start(), depth + 1, "" if method[1] == "keys" else method[1])
        call = re.match(r"(?:sorted|list|tuple|set|reversed|iter)\s*\(", expr)
        if call is not None and _close(self.masked, a + call.end() - 1) == b:
            args = self.args(a + call.end() - 1)
            return self._items(*args[0], depth + 1, part) if len(args) == 1 else None
        if expr[0] in "[({" and _close(self.masked, a) == b:
            out: list[list[tuple[int, int]]] = []
            for x, y in _split_top(self.masked, a + 1, b - 1, ","):
                while x < y and self.masked[x].isspace():
                    x += 1
                y = x + len(self.masked[x:y].rstrip())
                if x >= y:
                    continue
                pair = _split_top(self.masked, x, y, ":") if expr[0] == "{" else [(x, y)]
                if len(pair) == 2:  # a dict's entry
                    out.append({"values": [pair[1]], "items": pair}.get(part, [pair[0]]))
                elif self.masked[x] in "([" and _close(self.masked, x) == y:  # a tuple: its elements
                    out.append(_split_top(self.masked, x + 1, y - 1, ","))
                else:
                    out.append([(x, y)])
            return out
        if re.fullmatch(_IDENT[self.lang], expr):
            found: list[list[tuple[int, int]]] = []
            for m in re.finditer(_ASSIGN[self.lang].format(name=re.escape(expr)), self.masked):
                end = _statement_end(self.masked, m.end(), self.lang)
                items = self._items(m.end(), end, depth + 1, part)
                if items is None:
                    return None
                found += items
            return found or None
        return None

    def _split_op(self, a: int, b: int, op: str) -> list[tuple[int, int]]:
        """``text[a:b]`` split at a top-level binary ``op`` (``.`` in PHP only between spaces or quotes)."""
        if op == "\0":
            return [(a, b)]
        out, depth, at, j = [], 0, a, a
        while j < b:
            c = self.masked[j]
            if j in self.starts:
                j = self.starts[j]
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif depth == 0 and self.masked.startswith(op, j):
                if op == "." and not (self.masked[j - 1 : j].isspace() or self.masked[j - 1 : j] in "'\")"):
                    j += 1
                    continue
                if op == "/" and self.masked.startswith("//", j):
                    return [(a, b)]  # floor division: no path
                out.append((at, j))
                at = j + len(op)
                j = at
                continue
            j += 1
        out.append((at, b))
        return out

    def _combine(self, parts: list[list[_Value]], sep: str) -> list[_Value]:
        combos: list[list[_Value]] = [[]]
        for options in parts:
            combos = [c + [o] for c in combos for o in options][: _MAX_COMBOS + 1]
        if len(combos) > _MAX_COMBOS:
            return [_BUILT]
        return [_join(c, sep) for c in combos]

    def args(self, paren: int) -> list[tuple[int, int]]:
        """The top-level arguments of the call whose ``(`` is at ``paren``."""
        end = _close(self.masked, paren)
        return _split_top(self.masked, paren + 1, end - 1, ",")

    def _call_args(self, head_end: int) -> list[tuple[int, int]] | None:
        """The arguments of a call whose head ends at ``head_end``: in parentheses, or (Ruby, Lua, PHP's
        include) a bare string or a list up to the end of the statement."""
        j = head_end
        while j < len(self.masked) and self.masked[j] in " \t":
            j += 1
        if j < len(self.masked) and self.masked[j] == "(":
            return self.args(j)
        if self.lang in ("ruby", "lua", "php") and j > head_end or (j < len(self.text) and self.text[j] in "'\"["):
            if self.lang in ("ruby", "lua", "php"):
                end = _statement_end(self.masked, j, self.lang)
                if self.lang == "ruby":  # `File.read "x" do |l|`, `File.read "x" if y`
                    m = re.search(r"\s(?:do|if|unless|while|until|and|or)\b|\{", self.masked[j:end])
                    end = j + m.start() if m else end
                return _split_top(self.masked, j, end, ",") or None
        return None

    def _heads(self, pattern: str) -> list[tuple[int, int]]:
        """``(start, end)`` of each call head ``pattern`` matches outside strings and comments, a call through a
        name imported as another (``from io import open as oo``; ``oo(p)``) included."""
        found = [(m.start(), m.end()) for m in re.finditer(rf"(?:{pattern})(?=\s*[(\s'\"`\[])", self.masked)]
        for alias in self._aliases_of(pattern):
            found += [(m.start(), m.end()) for m in re.finditer(rf"(?<![\w.]){alias}(?=\s*\()", self.masked)]
        for module, spellings in self.modules.items():  # `import shutil as s; s.copytree`, `__import__("shutil")`
            head = re.escape(module) + r"\."
            if head in pattern:
                other = pattern.replace(r"\b" + head, head).replace(head, rf"(?:{'|'.join(spellings)})\.")
                found += [(m.start(), m.end()) for m in re.finditer(rf"(?:{other})(?=\s*\()", self.text)]
        return sorted(set(found))

    def _aliases_of(self, pattern: str) -> list[str]:
        """The names imported under another that stand for a call ``pattern`` matches, as regular expressions."""
        return [
            re.escape(alias)
            for alias, names in self.aliases.items()
            if any(re.fullmatch(rf"(?:{pattern})", name) for name in names)
        ]

    # -- what the program does ----------------------------------------------------------------------------

    def reads_operands(self) -> bool:
        return bool(re.search(_READS_OPERANDS[self.lang], self.masked))

    def _mode_writes(self, args: list[tuple[int, int]], index: int | None, keyword: str | None) -> bool:
        """Whether a call's mode makes it a write that reads nothing (``"w"``, ``"a"``, ``"x"``, not ``"r+"``
        or ``"a+"``). A mode the program builds counts as a read."""
        mode: tuple[int, int] | None = None
        if keyword is not None:
            for x, y in args:
                m = re.match(rf"\s*:?{keyword}\s*(?:=|:)\s*", self.masked[x:y])
                if m is not None:
                    mode = (x + m.end(), y)
        positional = [(x, y) for x, y in args if not re.match(r"\s*:?\w+\s*(?:=(?!=)|:(?!:))", self.masked[x:y])]
        if mode is None and index is not None and index < len(positional):
            mode = positional[index]
        if mode is None:
            return False
        values = self.values(*mode)
        if self.lang == "js" and re.match(r"\s*\{", self.masked[mode[0] : mode[1]]):
            flag = re.search(r"\bflags?\s*:\s*(['\"])([^'\"]*)\1", self.text[mode[0] : mode[1]])
            values = [_Value("lit", flag[2])] if flag else [_Value("lit", "r")]
        if not all(v.kind == "lit" for v in values):
            return False
        return all(("r" not in v.text and not ("a" in v.text and "+" in v.text)) for v in values)

    def _given(self, args: list[tuple[int, int]], index: int, keyword: str) -> list[_Value] | None:
        """What a call's argument ``keyword=``, else its positional ``index``, can spell as a path; None when the
        call doesn't give it (the callee's default)."""
        for x, y in args:
            m = re.match(rf"\s*{keyword}\s*=(?!=)\s*", self.masked[x:y])
            if m is not None:
                return self.values(x + m.end(), y)
        positional = [(x, y) for x, y in args if not re.match(r"\s*\*{0,2}\w+\s*=(?!=)", self.masked[x:y])]
        if any(self.masked[x:y].lstrip().startswith("*") for x, y in args):
            return [_BUILT]  # `make_archive(*a)`, `**kw`: arguments it builds
        return self.values(*positional[index]) if index < len(positional) else None

    def _archived_trees(self) -> list[_Value]:
        """The folders a Python program archives whole, each read as a copy's source is (all of it): the tree
        ``shutil.make_archive(base, fmt, root_dir, base_dir)`` packs (``root_dir/base_dir``; both default to the
        folder it runs in), and what a ``tarfile`` archive's ``.add(name)`` adds (recursive unless
        ``recursive=False``). A file named in the KB is judged either way; this is for a folder that holds it
        (``"."``, ``".."``, ``action-items``), as ``tar -czf x .`` and ``shutil.copytree(".", …)`` are."""
        trees: list[_Value] = []
        for _start, end in self._heads(r"\bshutil\.make_archive|(?<![\w.])make_archive"):
            args = self._call_args(end)
            if args is None:
                trees.append(_BUILT)
                continue
            roots = self._given(args, 2, "root_dir") or [_Value("lit", ".")]
            bases = self._given(args, 3, "base_dir") or [_Value("lit", ".")]
            for root in roots:
                for base in bases:
                    if base.kind == "lit" and base.text.startswith("/"):
                        trees.append(base)  # an absolute base_dir: os.path.join drops root_dir
                    else:
                        trees.append(_join([root, base], "/") if base.text not in ("", ".") else root)
        if re.search(r"\btarfile\b", self.masked):
            for m in re.finditer(r"\.add\s*\(", self.masked):
                if not self._tar_receiver(m.start()):
                    continue  # `seen = set(); seen.add(".")`: not an archive's
                args = self.args(m.end() - 1)
                if re.search(r"\brecursive\s*=\s*False\b", self.masked[m.end() : _close(self.masked, m.end() - 1)]):
                    continue  # the name only: a folder's entry, none of what it holds
                trees += self._given(args, 0, "name") or [_BUILT]
        # `zipfile.main(["-c", "x.zip", "."])`, `tarfile.main([...])`: `python -m zipfile -c` run from a program
        for _start, end in self._heads(r"\b(?:zipfile|tarfile)\.main"):
            args = self._call_args(end)
            if not args or not self.masked[args[0][0] : args[0][1]].strip().startswith("["):
                trees.append(_BUILT)  # its argv from elsewhere (sys.argv when none): what it packs isn't here
                continue
            inner = args[0][0] + self.masked[args[0][0] : args[0][1]].index("[")
            items = [
                self.values(x, y) for x, y in _split_top(self.masked, inner + 1, _close(self.masked, inner) - 1, ",")
            ]
            words = [v.text for vs in items for v in vs if v.kind == "lit"]
            if any(w in ("-c", "--create") for w in words):
                trees += [v for vs in items for v in vs if not (v.kind == "lit" and v.text.startswith("-"))]
        return trees

    def _tar_receiver(self, dot: int) -> bool:
        """Whether the ``.add`` at ``dot`` may be a ``tarfile`` archive's: called on ``tarfile.open(…)`` itself, on a
        name the program binds to one (``t = tarfile.open(…)``, ``with tarfile.open(…) as t``), or on one it doesn't
        bind (a parameter, an attribute, an expression): only a name it binds to something else only
        (``seen = set()``) is not."""
        modules = ["tarfile", *(m[1] for m in re.finditer(r"\bimport\s+tarfile\s+as\s+([A-Za-z_]\w*)", self.masked))]
        heads = [rf"\b{re.escape(x)}\.(?:open|TarFile(?:\.open)?)" for x in modules]
        heads += [
            rf"(?<![\w.]){re.escape(a)}" for a, of in self.aliases.items() if any(h.startswith("tarfile.") for h in of)
        ]
        for m in re.finditer(r"\bfrom\s+tarfile\s+import\s+([^\n;]+)", self.masked):
            heads += [
                rf"(?<![\w.]){n}(?:\.open)?" for n in ("open", "TarFile") if re.search(rf"\b{n}\b(?!\s+as)", m[1])
            ]
        opener = "|".join(heads)
        before = self.masked[:dot].rstrip()
        if before.endswith(")"):
            start = _open_paren(self.masked, len(before) - 1)
            return start is None or re.search(rf"(?:{opener})\s*$", self.masked[:start]) is not None
        receiver = re.search(r"[A-Za-z_]\w*$", before)
        if receiver is None or before[: receiver.start()].endswith("."):
            return True
        name = re.escape(receiver[0])
        values = [self.masked[m.end() :] for m in re.finditer(rf"(?<![\w.]){name}\s*=(?!=)", self.masked)]
        withs = [self.masked[: m.start()] for m in re.finditer(rf"\bas\s+{name}\b", self.masked)]
        if not values and not withs:
            return True
        return any(re.match(rf"\s*(?:{opener})\s*\(", v) for v in values) or any(
            re.search(rf"(?:{opener})\s*\([^\n]*\)\s*$", w) for w in withs
        )

    def _path_args(self, args: list[tuple[int, int]], index: int) -> list[_Value]:
        positional = [(x, y) for x, y in args if not re.match(r"\s*:?\w+\s*(?:=(?!=)|:(?!:))", self.masked[x:y])]
        if index >= len(positional):
            named = [
                (x, y) for x, y in args if re.match(r"\s*(?:file|path|filename|description|con)\s*=", self.masked[x:y])
            ]
            if not named:
                return []
            x, y = named[0]
            return self.values(x + self.masked[x:y].index("=") + 1, y)
        x, y = positional[index]
        expr = self.masked[x:y].strip()
        if expr.startswith("[") and self.lang in ("python", "ruby", "js"):  # fileinput.input(["a", "b"])
            inner = x + self.masked[x:y].index("[")
            return [v for p in _split_top(self.masked, inner + 1, _close(self.masked, inner) - 1, ",")
                    for v in self.values(*p)]  # fmt: skip
        return self.values(x, y)

    def _mode(self, args: list[tuple[int, int]], index: int | None, keyword: str | None) -> tuple[bool, bool]:
        """``(reads, writes)`` of an open call by its mode: ``"w"``, ``"a"``, ``"x"`` only write; ``"r+"``,
        ``"w+"``, ``"a+"`` do both; ``"r"``, none or one the program builds read."""
        if self._mode_writes(args, index, keyword):
            return False, True
        mode: tuple[int, int] | None = None
        positional = [(x, y) for x, y in args if not re.match(r"\s*:?\w+\s*(?:=(?!=)|:(?!:))", self.masked[x:y])]
        if keyword is not None:
            for x, y in args:
                m = re.match(rf"\s*:?{keyword}\s*(?:=|:)\s*", self.masked[x:y])
                if m is not None:
                    mode = (x + m.end(), y)
        if mode is None and index is not None and index < len(positional):
            mode = positional[index]
        values = self.values(*mode) if mode is not None else []
        return True, any(v.kind == "lit" and "+" in v.text for v in values)

    def _os_open_writes(self, args: list[tuple[int, int]]) -> tuple[bool, bool]:
        """``(reads, writes)`` of ``os.open(p, flags)``: it only writes when its flags are a plain ``|`` join of
        names with ``O_WRONLY`` in it and no ``O_RDWR``; anything else (an expression, ``O_RDWR``) reads."""
        flags = self.masked[args[1][0] : args[1][1]] if len(args) > 1 else ""
        names = re.fullmatch(r"\s*(?:os\.)?O_[A-Z]+(?:\s*\|\s*(?:os\.)?O_[A-Z]+)*\s*", flags)
        if names is not None and "O_WRONLY" in flags and "O_RDWR" not in flags:
            return False, True
        return True, "O_RDWR" in flags

    def judge(self, out: ProgramReads) -> None:  # noqa: C901 - every kind of call a program reads files with
        """Every read, write, copy, listing and command in the program, into ``out``, and whether its text names
        the KB anywhere none of them spells a path (:attr:`ProgramReads.unaccounted`)."""
        paths: list[_Value] = []
        writes: list[_Value] = []
        for head, index, mode_index, keyword in _READS[self.lang]:
            for _start, end in self._heads(head):
                args = self._call_args(end)
                if args is None:
                    continue
                if "os\\.open" in head:
                    reading, writing = self._os_open_writes(args)
                elif mode_index is not None:
                    reading, writing = self._mode(args, mode_index, keyword)
                else:
                    reading, writing = True, False
                found = self._path_args(args, index)
                if "require|" in head and self.lang == "js":  # a module by name is no file
                    found = [v for v in found if v.kind != "lit" or v.text.startswith((".", "/"))]
                if "fileinput" in head and not args:
                    self.argv_read = True
                paths += found if reading else []
                writes += found if writing else []
        for head, index in _WRITES[self.lang]:
            for _start, end in self._heads(head):
                args = self._call_args(end)
                if args is not None:
                    writes += self._path_args(args, index) or ([_BUILT] if index != 99 else [])
        for head, index in _NAMES[self.lang]:  # names only: what they spell is no read
            for _start, end in self._heads(head):
                args = self._call_args(end)
                if args is not None:
                    self._path_args(args, index)
        # Path(…).read_text() and kin: the receiver is the path.
        if self.lang in ("python", "ruby"):
            paren = r"\s*\(" if self.lang == "python" else r"\b\s*\(?"
            method = rf"\.(?:read_text|read_bytes|open|read|readlines|each_line|binread){paren}"
            for m in re.finditer(method, self.masked):
                receiver = self._receiver(m.start())
                if receiver is None:
                    continue
                reading, writing = True, False
                if m[0].startswith(".open") and self._is_module(*receiver):
                    continue  # `gzip.open(p)`, `Kernel.open(p)`: a function, judged by its heads (or the KB rule)
                if m[0].startswith(".open") and m[0].endswith("("):
                    reading, writing = self._mode(self.args(m.end() - 1), 0, "mode")
                values = self.values(*receiver)
                if not m[0].startswith((".read_text", ".read_bytes", ".open")):
                    # `f.read()` on a file object: no new path, unless the receiver is a call naming one that the
                    # heads don't judge (`open("knowledge-base/a.md").read()` is judged as the open it is)
                    judged = re.match(rf"(?:{_READ_HEADS[self.lang]})\s*\(", self.masked[receiver[0] : receiver[1]])
                    values = [v for v in values if v.kind != "built" or (self._names_kb(*receiver) and not judged)]
                paths += values if reading else []
                writes += values if writing else []
            for m in re.finditer(_WRITE_METHODS, self.masked):
                receiver = self._receiver(m.start())
                writes += self.values(*receiver) if receiver is not None else [_BUILT]
            for m in re.finditer(_NAME_METHODS, self.masked):
                receiver = self._receiver(m.start())
                if receiver is not None:
                    self.values(*receiver)
        copied: list[_Value] = []
        for head, src, dst in _COPIES[self.lang]:
            for _start, end in self._heads(head):
                args = self._call_args(end)
                if args is None:
                    continue
                landed = self._path_args(args, dst)
                writes += landed or [_BUILT]  # judged where it lands (live_run, raw_read)
                sources = self._path_args(args, src)
                copied += sources
                out.copies += [(s.text, d.text) for s in sources for d in landed if s.kind == d.kind == "lit"]
        if self.lang == "python":
            copied += self._archived_trees()  # an archive of a folder reads all of it, as a copy of it does
        for head, target, link in _SYMLINKS[self.lang]:
            for _start, end in self._heads(head):
                args = self._call_args(end)
                if args is not None:
                    self._symlink(self._path_args(args, target), self._path_args(args, link), out)
        if self.lang == "python":  # Path(link).symlink_to(target), .hardlink_to(target); Path(target).link_to(link)
            for m in re.finditer(r"\.(symlink_to|hardlink_to|link_to)\s*\(", self.masked):
                receiver = self._receiver(m.start())
                on = self.values(*receiver) if receiver is not None else [_BUILT]
                given = self._path_args(self.args(m.end() - 1), 0) or [_BUILT]
                if m[1] == "symlink_to":
                    self._symlink(given, on, out)
                elif m[1] == "hardlink_to":  # a hard link is a copy: the note's own file under another name
                    copied += given
                    writes += on
                else:
                    copied += on
                    writes += given
        listed: list[tuple[str, str]] = []
        for head, index, recursive in _LISTS[self.lang]:
            for start, end in self._heads(head):
                if head.endswith("\\["):  # Ruby's Dir["pattern"]
                    args = _split_top(self.masked, end, _close(self.masked, end - 1) - 1, ",")
                else:
                    args = self._call_args(end)
                if args is None:
                    continue
                values = self._path_args(args, index)
                if self.masked[start] == ".":  # Path("x").glob("*.md"): below the receiver
                    receiver = self._receiver(start)
                    bases = self.values(*receiver) if receiver is not None else [_BUILT]
                    values = [_join([b, v], "/") for b in bases for v in values or [_Value("lit", "")]]
                for value in values or [_Value("lit", ".")]:
                    if value.kind == "argv":
                        self.argv_listed = COVERS if recursive or self.argv_listed == COVERS else FOLDER
                    if value.kind in ("lit", "pre"):
                        deep = recursive if recursive is not None else "**" in value.text
                        after = self.text[end : end + 200]
                        deep = deep or bool(re.search(r"recursive\s*=\s*(?:True|TRUE|T)\b", after))
                        root = value.text if value.kind == "lit" else posixpath.dirname(value.text)
                        listed.append((root.rstrip("/") or ".", COVERS if deep else FOLDER))
        chdirs = []
        for _start, end in self._heads(_CHDIR[self.lang]):
            args = self._call_args(end)
            chdirs += self._path_args(args, 0) if args else [_BUILT]
        self.chdirs = chdirs
        self._runs(out)
        for value in copied:  # a copy reads all of a folder it's given
            if value.kind == "argv":
                self.argv_read = True
            elif value.kind == "lit":
                out.spelled.append((value.text, COVERS, AS_IS))
            else:
                out.built = True
        for value in paths:
            if value.kind == "under":  # a file below a folder it listed: read in that folder (all of it, at most)
                out.spelled.append((value.text, COVERS, AS_IS))
                continue
            if value.kind == "argv":
                self.argv_read = True
            elif value.kind == "lit" and self.lang == "ruby" and value.text.startswith("|"):
                out.programs.append(value.text[1:])  # open("|cmd"), IO.read("|cmd"): runs it
            elif value.kind == "lit":
                out.literal.append(value.text)
            elif value.kind == "pre":
                out.built = True
                folder = value.text if value.text.endswith("/") else posixpath.dirname(value.text)
                out.spelled.append(((folder.rstrip("/") or "."), FOLDER, AS_IS))
            else:
                out.built = True
        for value in writes:
            if value.kind == "lit":
                out.writes.append(value.text)
            elif value.kind == "under":
                out.writes.append(value.text)  # below the folder it listed: it lands in that folder
            elif value.kind == "argv":
                self.argv_write = True  # `open(sys.argv[1], "w")`: it rewrites its operands
            else:
                out.writes_built = True
                if value.kind == "pre":
                    out.writes_pre.append(value.text)
        for root, how in listed:  # a listing reads the names in a folder, as `ls` does
            pattern = bool(_GLOB.search(root))
            out.spelled.append((root, FILE if pattern and how == FOLDER else how, GLOB if pattern else AS_IS))
        self._chdirs(chdirs, out)
        if _EXPANDS_HOME.search(self.text):  # Path("~/x").expanduser(): the `~` is the home folder
            out.spelled += [(p, FILE, TILDE) for p in out.literal if p.startswith("~")]
        aliased = "|".join(self._aliases_of(_PY_HEADS)) if self.lang == "python" else ""
        acts = rf"{_ACTS}|(?<![\w.])(?:{aliased})\s*\(" if aliased else _ACTS
        if self.lang == "python" and re.search(acts, self._fstring_code()):
            out.built = True  # an f-string's `{…}` opens or runs something: code the scan doesn't follow
        if self.lang == "python" and not out.built:
            from scout.kb.python_text import text_checker

            checker = text_checker(self.text)
            if checker is not None and checker.hides_reads(lambda name: _JUDGED.fullmatch(name) is not None):
                out.built = True  # a call that may open what it's handed, with what the scan can't spell out
        out.unaccounted = self._unaccounted(self._data_literals(out))

    def _is_module(self, a: int, b: int) -> bool:
        """Whether ``text[a:b]`` names a module or a class, not a value: a dotted name the program never assigns
        (``gzip``, ``os.path``), or a constant (``Kernel``, ``Zlib::GzipWriter``)."""
        expr = self.masked[a:b].strip()
        if not re.fullmatch(r"[A-Za-z_][\w.:]*", expr):
            return False
        if expr[0].isupper() and self.lang in ("ruby", "js", "php"):
            return True
        root = re.split(r"[.:]", expr)[0]
        return not re.search(
            _ASSIGN[self.lang].format(name=re.escape(root.lstrip("$"))), self.masked
        ) and not re.search(rf"\bfor\s+{re.escape(root)}\b|\bas\s+{re.escape(root)}\b", self.masked)

    def _data_literals(self, out: ProgramReads) -> PythonText | None:
        """The judge of whether a literal no judged call takes is only text (:mod:`scout.kb.python_text`): Python
        only, and only for a program that opens no path it builds (it could have written the KB path to a file and
        read it back), runs no shell command, and names no module that starts programs or runs code. None when
        none of the program's literals may count as text."""
        if self.lang != "python" or out.built or out.programs:
            return None
        if re.search(_RUNS_CODE["python"], self.masked) or re.search(_SPAWNS, self.masked):
            return None
        from scout.kb.python_text import text_checker

        return text_checker(self.text)

    def _fstring_code(self) -> str:
        """The code in the program's f-strings' ``{…}``, which the scan doesn't read (Python)."""
        return "\n".join(self.text[x:y] for a, b in self.spans for x, y in self._interpolations(a, b))

    def _interpolations(self, a: int, b: int) -> list[tuple[int, int]]:
        """Where a Python f-string token ``text[a:b]`` has code (``{…}``, not ``{{``); none for another literal."""
        prefix = re.search(r"[rRbBuUfF]{0,2}$", self.text[max(0, a - 2) : a])
        if self.lang != "python" or prefix is None or "f" not in prefix[0].lower():
            return []
        quote = 3 if self.text.startswith(('"""', "'''"), a) else 1
        body_start, body_end = a + quote, max(a + quote, b - quote)
        out, i = [], body_start
        while i < body_end:
            if self.text.startswith(("{{", "}}"), i):
                i += 2
            elif self.text[i] == "{":
                depth, j = 1, i + 1
                while j < body_end and depth:
                    depth += {"{": 1, "}": -1}.get(self.text[j], 0)
                    j += 1
                out.append((i, j))
                i = j
            else:
                i += 1
        return out

    def _interpolated(self, a: int, b: int, at: int) -> bool:
        return any(x <= at < y for x, y in self._interpolations(a, b))

    def _names_kb(self, a: int, b: int) -> bool:
        return bool(_KB_NAME.search(self.text[a:b]))

    def _unaccounted(self, data: PythonText | None = None) -> bool:
        """Whether the program names the KB anywhere but in a literal a judged call spells a path with: in code
        (an alias, `getattr`, a name), a comment, a literal no judged call takes (``exec("…")``), the code inside
        an f-string or a template, or behind an escape (``"\x6bnowledge-base"``). That covers what the scan can't
        follow, a lexer the program fools included: fail closed. With ``data`` (:meth:`_data_literals`), a literal
        no judged call takes that ``data`` shows is only ever text names no read (a KB name in an f-string's code
        still does)."""
        inside = sorted(self.spans)
        for m in _KB_NAME.finditer(self.text):
            span = next(((a, b) for a, b in inside if a <= m.start() < b), None)
            if span is None:
                return True
            if span not in self.used:
                if data is not None and not self._interpolated(*span, m.start()) and data.is_text(span[0]):
                    continue
                return True
            if m.start() >= self.static_end(*span):
                return True
        for a, b in self.spans:  # what an escape spells: `"\x6bnowledge-base"`, `"\153nowledge"`
            token = self.text[a:b]
            if (a, b) in self.used or "\\" not in token or (data is not None and data.is_text(a)):
                continue
            decoded = _unescape(token, self.lang)
            if decoded is None or _KB_NAME.search(decoded):
                return True  # one that spells the KB, or one the scan can't decode
        return False

    @staticmethod
    def _chdirs(chdirs: list[_Value], out: ProgramReads) -> None:
        """A program that changes its folder (``os.chdir``, ``Dir.chdir``, ``setwd``) reads its relative paths
        from there too: each is judged from both folders. A literal folder is a folder read when the program reads
        or lists anything after it (``os.chdir("knowledge-base")`` then ``open(…)`` or ``os.listdir(".")``, as
        ``cd knowledge-base && ls`` is); testing a name there (``os.path.exists``) is no read. A folder the program
        builds is a path built at run time."""
        reads = bool(out.literal or out.built or out.spelled)
        for chdir in chdirs:
            if chdir.kind != "lit":
                out.built = True
                continue
            here = chdir.text.rstrip("/") or "/"
            out.literal += [posixpath.join(here, p) for p in out.literal if not p.startswith(("/", "~"))]
            out.writes += [posixpath.join(here, p) for p in out.writes if not p.startswith(("/", "~"))]
            out.spelled += [
                (here if p == "." else posixpath.join(here, p), how, live)
                for p, how, live in list(out.spelled)
                if live != TILDE and not p.startswith(("/", "~"))
            ]
            if reads:
                out.spelled.append((here, FOLDER, AS_IS))

    @staticmethod
    def _symlink(targets: list[_Value], links: list[_Value], out: ProgramReads) -> None:
        """A symbolic link to each of ``targets`` at each of ``links``: the target, read from the link's folder (and
        from here, as `ln -s` is judged), is a read of all below it (a link to a KB folder, or one above it, plants a
        way in for a later read the gate never sees), and a folder the gate walks for links into the KB. Where
        either is built at run time, where it points can't be judged: ``links_built`` (denied)."""
        if not targets or not links:
            out.links_built = True
            return
        for target in targets:
            if target.kind != "lit":
                out.links_built = True
                continue
            for link in links:
                if target.text.startswith(("/", "~")):
                    spots = [target.text]
                elif link.kind == "lit":
                    folder = posixpath.dirname(link.text.rstrip("/"))
                    spots = [posixpath.join(folder, target.text) if folder else target.text, target.text]
                else:
                    out.links_built = True
                    continue
                for spot in dict.fromkeys(spots):
                    out.spelled.append((spot, COVERS, TILDE if spot.startswith("~") else AS_IS))
                    out.trees.append(spot)

    def _receiver(self, dot: int) -> tuple[int, int] | None:
        """The expression a method call at ``dot`` (``.read_text``) is called on: a call (``Path("x")``), a
        parenthesised expression or a variable; None for anything else."""
        j = dot
        if j and self.masked[j - 1] == ")":
            start = j
            while start and self.masked[start - 1] == ")":  # `Path("x").expanduser()`: back over each call
                depth, k = 0, start - 1
                while k >= 0:
                    if self.masked[k] == ")":
                        depth += 1
                    elif self.masked[k] == "(":
                        depth -= 1
                        if depth == 0:
                            break
                    k -= 1
                if k < 0:
                    return None
                head = re.search(r"[\w.]*$", self.masked[:k])
                start = head.start() if head else k
                if not self.masked.startswith(".", start):
                    break
            return (start, j)
        word = re.search(r"[A-Za-z_]\w*$", self.masked[:j])
        if word is None or word[0] in ("self", "sys", "os", "io", "f", "fh", "fp", "file"):
            return None
        return (word.start(), j)

    def _runs(self, out: ProgramReads) -> None:
        for head, kind in _RUNS[self.lang]:
            for _start, end in self._heads(head):
                args = self._call_args(end)
                if not args:
                    continue
                positional = [(x, y) for x, y in args if not re.match(r"\s*(?::?\w+\s*[=:](?!:)|\{)", self.masked[x:y])]
                listed = bool(positional) and self.masked[positional[0][0] : positional[0][1]].strip()[:1] == "["
                if kind == "argv" and self.lang == "python":
                    positional = self._argv_layout(self.masked[_start:end], positional)
                    listed = bool(positional) and self.masked[positional[0][0] : positional[0][1]].strip()[:1] == "["
                if kind == "argv" and self.lang == "ruby" and len(positional) > 1:
                    first = positional[0]
                    pair = re.match(r"\s*\[", self.masked[first[0] : first[1]])
                    if pair is not None:  # system(["git", "argv0"], "commit"): the program, then its arguments
                        at = first[0] + pair.end() - 1
                        inside = _split_top(self.masked, at + 1, _close(self.masked, at) - 1, ",")
                        positional = [*inside[:1], *positional[1:]]
                if kind == "argv" and len(positional) == 1 and not listed:
                    split = self._split_words(*positional[0])
                    if split is not None:  # "git commit -m x".split(), shlex.split("…"): the words it runs
                        out.programs.append(shlex.join(split)) if split else None
                        continue
                if kind == "argv" and (listed or len(positional) > 1):
                    items: list[tuple[int, int]] = []
                    for x, y in positional:  # a list's items, flattened: ["cat", "x"], spawn("cat", ["x"]), c("x")
                        inner = re.match(r"\s*(?:c\s*\(|\[)", self.masked[x:y])
                        if inner is not None:
                            at = x + inner.end() - 1
                            items += _split_top(self.masked, at + 1, _close(self.masked, at) - 1, ",")
                        else:
                            items.append((x, y))
                    parts = [self.values(x, y) for x, y in items]
                    words = [p[0].text if len(p) == 1 and p[0].kind == "lit" else None for p in parts]
                    if any(w is None for w in words):
                        out.built = out.runs_built = True
                    elif words:
                        out.programs.append(" ".join(shlex.quote(w) for w in words if w is not None))
                    continue
                values = self.values(*positional[0]) if positional else [_BUILT]
                for value in values:
                    if value.kind == "lit":
                        out.programs.append(value.text)
                    else:
                        out.built = out.runs_built = True
        if self.lang in ("ruby", "php"):  # backticks and %x(…): commands
            for a, b in self.spans:
                if self.text[a] == "`":
                    command = self._literal_command(a, b)
                    out.programs += [command] if command is not None else []
                    out.built = out.built or command is None
            if self.lang == "ruby":
                for m in re.finditer(r"%x([({\[])", self.masked):
                    close = _close(self.text, m.end() - 1)
                    body = self.text[m.end() : close - 1]
                    if "#{" in body:
                        out.built = True
                    else:
                        out.programs.append(body)
        if self.lang == "js":  # zx / Bun shell: $`cmd`
            for a, b in self.spans:
                if self.text[a] == "`" and re.search(r"\$\s*$", self.masked[:a]):
                    command = self._literal_command(a, b)
                    out.programs += [command] if command is not None else []
                    out.built = out.built or command is None

    @staticmethod
    def _argv_layout(head: str, positional: list[tuple[int, int]]) -> list[tuple[int, int]]:
        """The arguments of a Python process start that make up the command it runs, by its layout: `os.execvp(file,
        argv)`, `os.execl(path, arg0, …)`, `os.spawnv(mode, path, argv)`, `os.spawnl(mode, path, arg0, …)`,
        `os.posix_spawnp(file, argv, env)`; for the rest (`subprocess.run([…])`, `pty.spawn([…])`) all of them."""
        name = head.rsplit(".", 1)[-1]
        env = name.endswith("e") and not name.startswith("posix")
        if re.fullmatch(r"execv(?:p?e?)", name) or name in ("posix_spawn", "posix_spawnp"):
            return positional[1:2] or positional[:1]
        if re.fullmatch(r"execl(?:p?e?)", name):
            return positional[1 : len(positional) - (1 if env else 0)] or positional[:1]
        if re.fullmatch(r"spawnv(?:p?e?)", name):
            return positional[2:3] or positional[1:2]
        if re.fullmatch(r"spawnl(?:p?e?)", name):
            return positional[2 : len(positional) - (1 if env else 0)] or positional[1:2]
        return positional

    def _split_words(self, a: int, b: int) -> list[str] | None:
        """The words ``"git commit -m x".split()`` or ``shlex.split("…")`` gives, from a literal; else None."""
        expr = self.masked[a:b].strip()
        start = a + len(self.masked[a:b]) - len(self.masked[a:b].lstrip())
        m = re.fullmatch(r"(?:shlex\.split\s*\((.*)\))", expr, re.S)
        if m is not None:
            inner = start + expr.index("(") + 1
            values = self.values(inner, inner + len(m[1]))
        else:
            m = re.fullmatch(r"(.*?)\.split\s*\(\s*\)", expr, re.S)
            if m is None:
                return None
            values = self.values(start, start + len(m[1]))
        if len(values) != 1 or values[0].kind != "lit":
            return None
        try:
            return shlex.split(values[0].text)
        except ValueError:
            return None

    def _literal_command(self, a: int, b: int) -> str | None:
        body = self.text[a + 1 : b - 1]
        live = {"ruby": r"#\{", "php": r"\$[A-Za-z_{]", "js": r"\$\{"}[self.lang]
        return None if re.search(live, body) else body
