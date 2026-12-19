"""Readers whose files aren't simply their operands: what else counts as reading a file around ``scoutctl kb``.

:mod:`scout.kb.raw_read` judges a reader's operands (``cat x``, ``grep -r y dir``). The commands here read
files another way, and both of the gate's judges ask this module about them (the shell's spelling in
:func:`scout.kb.raw_read.raw_kb_read`, the path the shell hands over in :mod:`scout.kb.live_run`):

- a copy or an archive reads its sources, all of them below a folder when it is recursive (``cp -r``,
  ``rsync -a``, ``ditto``, ``tar c``, ``zip -r``, ``pax -w``, ``cpio -o``, ``split``, ``gzip -c``); a copy
  into the KB is a write there, not a read out of it;
- a move or a link out of the KB (``mv``, ``ln``, ``ln -s``, ``link``) leaves a note where a later call reads it
  (a hard link is the note's own inode, which no path check sees through); one into the KB reads nothing;
- an interpreter's inline program (``python3 -c``, ``ruby -e``, ``node -e``, ``php -r``, ``lua -e``,
  ``Rscript -e``, or one read from stdin) reads the files its text names: :mod:`scout.kb.program_reads`;
- ``diff -r`` reads every file below each folder it compares;
- ``dd if=FILE``, ``source FILE`` and ``. FILE``;
- a program names files in its own text: sed's ``r FILE`` / ``R FILE``, awk's ``getline < "FILE"`` (and
  ``getline < f`` with ``f`` set in the program or by ``-v``), perl's ``open(F, "<", "FILE")`` and the files
  ``-n``/``-p``/``<>`` read. Such a path is opened as written: no glob, ``~`` or ``$``. One the program builds
  at run time (``"kn" "owledge-base"``, ``open(F, $x)``) can't be read here: :attr:`OtherReads.built`. And the
  shell commands a program runs (awk's ``system("…")`` and ``"cmd" | getline``, perl's ``system``, backticks
  and piped ``open``, sed's ``e``) are commands of their own: :attr:`OtherReads.programs`;
- jq reads the modules and data files its program imports (``import "p" as $d;``, ``include "p";``), looked for
  in its ``-L`` folders too, and the files ``--slurpfile``, ``--rawfile`` and ``--argfile`` name.
- a program that sends a file over the network reads it (``curl -d @FILE``, ``wget --post-file``, ``http … @FILE``):
  :data:`SENDERS`, judged by :mod:`scout.kb.network_reads`.

Pure: it judges words and does no I/O.
"""

from __future__ import annotations

import json
import posixpath
import re
import shlex
import string
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from scout.kb.copy_options import KNOWN

# How a path is read (scout.kb.live_run.KB_READ_HOW): "file" opens it, "covers" reads every file below it.
FILE, COVERS = "file", "covers"


@dataclass
class OtherReads:
    """What one command reads beyond its operands."""

    reads: list[tuple[str, str]] = field(default_factory=list)  # (word as the shell hands it, FILE | COVERS)
    literal: list[str] = field(default_factory=list)  # paths a program opens exactly as written
    folders: list[str] = field(default_factory=list)  # folders a program lists exactly as written (opendir)
    requires: list[str] = field(default_factory=list)  # relative files `do`/`require` look for in each @INC folder
    dests: list[str] = field(default_factory=list)  # where a copy writes: one in the KB makes ``reads`` none
    # Paths a program's text reads another way (scout.kb.program_reads.ProgramReads.spelled): (path, how, what of
    # it is live).
    spelled: list[tuple[str, str, str]] = field(default_factory=list)
    built: bool = False  # a program opens a path it builds at run time
    stdin_list: bool = False  # it reads the files named on its stdin (``find . | cpio -o``)
    programs: list[str] = field(default_factory=list)  # shell commands a program runs
    # Its data passes through a program it names (tar's `-I`, `--to-command`): a copy into the KB still reads
    # what it copies, since that program sees it on the way.
    piped: bool = False
    # Paths a program takes from the environment (awk's `ENVIRON["F"]`): the variable's name, judged as `$F`.
    environ: list[str] = field(default_factory=list)
    # What a program writes (scout.kb.program_reads.ProgramReads.writes, writes_built, operand_writes), so the gate
    # can tell an edit of KB notes (read there, written only there: recorded as kb_edit) from a copy out of the KB.
    writes: list[str] = field(default_factory=list)
    writes_built: bool = False
    operand_writes: bool = False
    argv_writes: bool = False  # it writes to one of its several operands (ProgramReads.argv_writes)
    writes_pre: list[str] = field(default_factory=list)  # built writes from a spelled start (ProgramReads.writes_pre)
    # Its text names the KB where no judged call spells a path (scout.kb.program_reads): denied, unless an edit.
    unaccounted: bool = False
    opaque: bool = False  # its program is text the shell fills in (`-c "$(…)"`): denied when the command names the KB
    # The script file an interpreter runs (`python3 x.py`, `perl x.pl`), as the shell hands it: what it reads isn't in
    # the command, so the gate judges the file itself (Scout's own scripts are trusted, any other recorded).
    script: str | None = None
    script_bare: bool = False  # `python3 <script> args`, no interpreter flag (ProgramReads.script_bare)
    runs_built: bool = False  # it starts a process from a list it builds (ProgramReads.runs_built)
    # It makes links (`ln`, `link`, `cp -l`/`-s`): a link to a KB note is a way to read it later, wherever it lands, so
    # its sources are reads even when the link goes into the KB.
    links: bool = False
    # A program's sends, code it runs, prints and links it can't place (scout.kb.program_reads.ProgramReads): an edit
    # of KB notes that sends, runs built code or links is no edit; one that prints is recorded as such.
    sends: bool = False
    evals: bool = False
    prints: bool = False
    links_built: bool = False
    # A program's argv and its imports (scout.kb.program_reads.ProgramReads): a KB note it's handed but doesn't read
    # in its text is recorded, and denied when it imports a module from a folder the run may have written.
    operands: list[str] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    no_local_path: bool = False
    no_env_path: bool = False
    copies: list[tuple[str, str]] = field(default_factory=list)  # literal (source, destination) (ProgramReads.copies)
    # Folders it copies or links whole (`cp -R`, `rsync -r`, `ditto`, `ln -s`): one holding a link into the KB plants
    # that link where it lands (the gate walks them: live_run, kb_read_gate).
    trees: list[str] = field(default_factory=list)
    # Archives it extracts (`tar -x`, `unzip`), each with the folder it extracts into: a link inside lands there.
    archives: list[tuple[str, str]] = field(default_factory=list)
    # A symbolic link's target as read from inside its destination, and that destination: what `ln -s T DIR` makes
    # (DIR/T's name, pointing at DIR/T). Only a read when DIR is a folder (live_run asks the gate).
    in_dest: list[tuple[str, str]] = field(default_factory=list)
    # The program expands a leading `~` in its ``literal`` paths itself (jq's -L and search folders), so it names
    # HOME there however the shell quoted it.
    home: bool = False
    # sqlite3 (sqlite_call): something in its input the gate can't check (refused with its own text), and whether
    # it runs what its stdin holds (a `<` script is one the gate can't read).
    sqlite_refused: bool = False
    sqlite_stdin: bool = False
    sqlite_no_stdin: bool = False  # it never reads its stdin (SqliteCall.no_stdin)

    @property
    def writes_something(self) -> bool:
        return bool(self.writes or self.writes_built or self.operand_writes or self.argv_writes)


def into_kb_counts(other: OtherReads) -> bool:
    """Whether a copy whose target is in the KB reads nothing out of it: true unless its data is piped, or it makes
    links (a link to a note is a later read of it wherever it lands)."""
    return not (other.piped or other.links)


# ----- options ---------------------------------------------------------------------------------------------


_Event = tuple[str | None, str | None]  # (option, its value) or (None, an operand), in the order given


# A long option abbreviated so it could be more than one of a program's options (``tar --fil``: --file or
# --files-from). The program refuses it; the gate, which can't be sure its table is the program's, fails closed.
AMBIGUOUS = "--\0ambiguous"


def _long(flag: str, longs: frozenset[str]) -> str:
    """``flag`` as getopt_long reads it against ``longs``: itself when listed, else the one option it is a prefix
    of (``--dir`` is ``--directory``), :data:`AMBIGUOUS` when it is a prefix of several, else itself."""
    if not longs or flag in longs:
        return flag
    matches = [o for o in longs if o.startswith(flag)]
    if len(matches) == 1:
        return matches[0]
    return AMBIGUOUS if matches else flag


def _events(
    args: list[str], takes: set[str], longs: frozenset[str] = frozenset(), *, bsd_w: bool = False
) -> list[_Event]:
    """``args`` read getopt-style, in order: ``-xVALUE``, ``-x VALUE``, ``--long=VALUE`` and ``--long VALUE``
    for an option in ``takes``, bundles (``-avz``), and ``--`` ending the options. Options and operands mix
    (GNU). With ``longs`` (a program's long options, :data:`_LONGS`), an abbreviated long option is the one it
    stands for, as GNU getopt_long and bsdtar read it.

    ``bsd_w`` (tar): a word starting ``-W`` is bsdtar's ``-W NAME=VALUE``, read as the ``--NAME=VALUE`` it is
    (review of #842, round 5: ``-W directory=DIR``). It is read here, as an option, so a ``-W`` that is another
    option's value (``--exclude -W``) stays that value (round 6). GNU tar's -W (--verify) takes no value: a -W
    inside a bundle, or with no word after it, is that, and its letter fails closed (copy_options' ``unclear``)."""
    out: list[_Event] = []
    longs = longs | {t for t in takes if t.startswith("--")} if longs else longs
    i, ended = 0, False
    while i < len(args):
        a = args[i]
        i += 1
        if ended or a == "-" or not a.startswith("-"):
            out.append((None, a))
        elif a == "--":
            ended = True
        elif a.startswith("--"):
            flag, eq, value = a.partition("=")
            flag = _long(flag, longs)
            if eq:
                out.append((flag, value))
            elif flag in takes and i < len(args):
                out.append((flag, args[i]))
                i += 1
            else:
                out.append((flag, None))
        else:
            for j, ch in enumerate(a[1:], 1):
                flag = "-" + ch
                if bsd_w and ch == "W":
                    word = a[2:] if j == 1 else ""
                    if j == 1 and not word and i < len(args) and not args[i].startswith("-"):
                        word = args[i]
                        i += 1
                    if not word:
                        out.append((flag, None))
                        continue
                    name, eq, value = word.partition("=")
                    flag = _long("--" + name, longs)
                    if eq:
                        out.append((flag, value))
                    elif flag in takes and i < len(args):
                        out.append((flag, args[i]))
                        if args[i].startswith("-"):  # GNU tar's -W is --verify: this word is an option to gtar
                            out.append(("-W", None))
                        i += 1
                    else:
                        out.append((flag, None))
                    break
                if flag not in takes:
                    out.append((flag, None))
                    continue
                if j < len(a) - 1:
                    out.append((flag, a[j + 1 :]))
                elif i < len(args):
                    out.append((flag, args[i]))
                    i += 1
                else:
                    out.append((flag, None))
                break
    return out


def _getopt(
    args: list[str], takes: set[str], longs: frozenset[str] = frozenset()
) -> tuple[list[tuple[str, str | None]], list[str]]:
    """``(options, operands)`` of :func:`_events`."""
    events = _events(args, takes, longs)
    return [(f, v) for f, v in events if f is not None], [v for f, v in events if f is None and v is not None]


def _has(opts: list[tuple[str, str | None]], *flags: str) -> bool:
    return any(f in flags for f, _ in opts)


def _values(opts: list[tuple[str, str | None]], *flags: str) -> list[str]:
    return [v for f, v in opts if f in flags and v is not None]


# ----- copies and archives ---------------------------------------------------------------------------------

_CP_VALUES = {"-t", "--target-directory", "-S", "--suffix"}
_INSTALL_VALUES = {"-m", "-o", "-g", "-t", "-S", "-B", "-f", "--mode", "--owner", "--group", "--target-directory",
                   "--suffix"}  # fmt: skip
_RSYNC_VALUES = {"-e", "--rsh", "-f", "--filter", "--exclude", "--include", "--files-from", "--exclude-from",
                 "--include-from", "--link-dest", "--compare-dest", "--copy-dest", "--backup-dir", "--suffix",
                 "--chmod", "--log-file", "--partial-dir", "-T", "--temp-dir", "-B", "--block-size", "--max-size",
                 "--min-size", "--bwlimit", "--port", "--password-file", "--out-format", "--timeout",
                 "--modify-window", "-M", "--remote-option", "--usermap", "--groupmap", "--chown", "--iconv",
                 "--rsync-path"}  # fmt: skip
_SCP_VALUES = {"-P", "-i", "-o", "-F", "-c", "-l", "-S", "-J", "-D", "-X"}
_DITTO_VALUES = {"--arch", "--bom", "--keepBinariesList", "--outBom", "--lang"}
_SPLIT_VALUES = {"-l", "-b", "-n", "-a", "-C", "-p", "-t", "--lines", "--bytes", "--number", "--suffix-length",
                 "--additional-suffix", "--filter", "--line-bytes", "--separator"}  # fmt: skip
_CSPLIT_VALUES = {"-f", "-n", "-b", "--prefix", "--digits", "--suffix-format"}
_COMPRESS_VALUES = {"-S", "--suffix", "-o", "-D", "-T", "-M", "--memlimit", "--threads", "--format", "-F"}
_COMPRESSORS = {"gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "lzma", "unlzma", "zstd", "unzstd", "lz4",
                "unlz4", "compress", "uncompress", "pigz", "unpigz", "pbzip2", "brotli"}  # fmt: skip
_TAR_VALUES = {"-f", "--file", "-C", "--directory", "-T", "--files-from", "-X", "--exclude-from", "--exclude",
               "-b", "--blocking-factor", "-H", "--format", "-I", "--use-compress-program", "-K", "-N", "--newer",
               "-L", "-V", "--label", "-F", "-g", "--listed-incremental", "--transform", "--owner", "--group",
               "--mode", "--mtime", "--strip-components", "--options", "--include", "--to-command",
               "--checkpoint-action", "--cd"}  # fmt: skip
# bsdtar's --cd is -C.
_TAR_DIRECTORY = ("-C", "--directory", "--cd")
# Old-style tar (`tar cvf out.tar dir`): the bundle's letters that take the next words, in order.
_TAR_LETTER_VALUES = set("fCTXbHIKNLVFg")
_ZIP_VALUES = {"-b", "-n", "-t", "-P", "-O", "--out", "--output-file", "--output", "--temp-path", "-Z", "-s"}
_ZIP_OUT = ("-O", "--out", "--output-file", "--output")
_PAX_VALUES = {"-f", "-s", "-x", "-o", "-b", "-B", "-G", "-T", "-U"}
_CPIO_VALUES = {"-F", "-O", "-I", "-H", "-C", "-E", "-M", "-R", "-D", "--file", "--format", "--pattern-file",
                "--directory", "--owner"}  # fmt: skip
# Each copy or extract program's options (scout.kb.copy_options): an abbreviated long option is matched against
# all of a program's long options, as the program does, and each value table above also holds every option the
# program takes a value for. An option outside them fails closed (_unknown_option).
_LONGS: dict[str, frozenset[str]] = {kind: known.longs for kind, known in KNOWN.items()}
for _kind, _table in (("cp", _CP_VALUES), ("install", _INSTALL_VALUES), ("rsync", _RSYNC_VALUES),
                      ("scp", _SCP_VALUES), ("ditto", _DITTO_VALUES), ("tar", _TAR_VALUES), ("pax", _PAX_VALUES),
                      ("cpio", _CPIO_VALUES), ("zip", _ZIP_VALUES), ("split", _SPLIT_VALUES),
                      ("csplit", _CSPLIT_VALUES)):  # fmt: skip
    _table |= KNOWN[_kind].values()


def _recursive(opts: list[tuple[str, str | None]], letters: str, longs: tuple[str, ...]) -> bool:
    return any((f[1:] in letters and len(f) == 2) or f in longs for f, _ in opts)


def _copy(name: str, args: list[str]) -> OtherReads:
    """cp, install, rsync, scp, ditto: sources, then the target (or ``-t DIR``)."""
    takes = {"cp": _CP_VALUES, "install": _INSTALL_VALUES, "rsync": _RSYNC_VALUES, "scp": _SCP_VALUES}.get(
        name, _DITTO_VALUES
    )
    opts, plain = _getopt(args, takes, _LONGS.get(name, frozenset()))
    if name == "ditto":
        how = COVERS
    elif name == "rsync":
        how = COVERS if _recursive(opts, "ra", ("--recursive", "--archive")) else FILE
    elif name in ("cp", "scp"):
        how = COVERS if _recursive(opts, "rRa", ("--recursive", "--archive")) else FILE
    else:
        how = FILE
    target = _values(opts, "-t", "--target-directory")
    if target:
        sources, dests = plain, target
    elif len(plain) >= 2:
        sources, dests = plain[:-1], plain[-1:]
    else:
        sources, dests = (plain if name == "rsync" else []), []  # `rsync -r src` lists what it would copy
    links = name == "cp" and (
        _has(opts, "--link", "--symbolic-link")
        or any(f.startswith("-") and not f.startswith("--") and ("l" in f or "s" in f) for f, _v in opts)
    )  # `cp -l`, `cp -s`, `cp -al`: links, not copies
    trees = sources if how == COVERS else []
    return OtherReads(reads=[(s, how) for s in sources], dests=dests, links=links, trees=trees)


def _split(name: str, args: list[str]) -> OtherReads:
    """split / csplit: the file it cuts up (``-`` or none is stdin), and the prefix it writes."""
    split = name in ("split", "gsplit")
    opts, plain = _getopt(args, _SPLIT_VALUES if split else _CSPLIT_VALUES, _LONGS["split" if split else "csplit"])
    source = [p for p in plain[:1] if p != "-"]
    dests = plain[1:2] if name in ("split", "gsplit") else _values(opts, "-f", "--prefix")
    # GNU split's --filter runs a shell command per chunk, with the chunk's name in $FILE: a command of its own,
    # $FILE in it the prefix (copy_writes judges the names the prefix starts), when that is a plain path.
    programs = _values(opts, "--filter") if split else []
    # Only in a simple filter, where $FILE starts a word: `> ~/.zsh$FILE` or `FILE=x; … $FILE` stays unresolved.
    stem = (plain[1:2] or ["x"])[0]
    if _PLAIN_STEM.fullmatch(stem):
        programs = [_FILE_WORD.sub(stem, p) if _simple_filter(p) else p for p in programs]
    return OtherReads(reads=[(s, FILE) for s in source], dests=dests, programs=programs)


_PLAIN_STEM = re.compile(r"[A-Za-z0-9_./~+-]+")
# $FILE starting a word, the rest of the word with no `/`: a name in the prefix's folder that starts with its name.
_FILE_WORD = re.compile(
    r"(?:^|(?<=[\s<>=\"'|&;(]))(?:\$\{FILE\}|\$FILE(?![A-Za-z0-9_]))(?=[^\s/\"';|&)]*(?:[\s\"';|&)]|$))"
)
# A folder change inside the filter: $FILE would then be a name in another folder.
_CHANGES_FOLDER = re.compile(r"(?<![\w-])(?:cd|pushd|popd|eval)(?![\w-])|(?<![\w-])-C(?![\w-])|--chdir")
# What a simple filter holds once its $FILE words are gone: one command, no quoting, no other variable.
_SIMPLE_FILTER = re.compile(r"[A-Za-z0-9_./~+=<>,:%@ \t-]*")
_FILE_NAME_WORD = re.compile(r"(?<![\w$])FILE(?!\w)")


def _simple_filter(program: str) -> bool:
    """Whether split's ``--filter`` is one simple command whose ``$FILE`` can be filled in: no ``;&|()``, backtick,
    backslash or quote but around ``$FILE``, no ``$`` but ``$FILE``'s, no ``FILE`` it could set (``FILE=x``,
    ``read FILE``), and no folder change (review of #842, round 4)."""
    rest = _FILE_WORD.sub("", program).replace('""', "").replace("''", "")
    simple = _SIMPLE_FILTER.fullmatch(rest) is not None
    return simple and not _FILE_NAME_WORD.search(rest) and not _CHANGES_FOLDER.search(rest)


_PRINTF_CONVERSION = re.compile(r"%[-#0 +'.0-9]*[diouxXcs%]")


def _compressor(args: list[str]) -> OtherReads:
    """gzip and kin: each operand, every file below it with ``-r``; ``-c`` prints it, otherwise it is rewritten."""
    opts, plain = _getopt(args, _COMPRESS_VALUES)
    how = COVERS if _recursive(opts, "r", ("--recursive",)) else FILE
    return OtherReads(reads=[(p, how) for p in plain if p != "-"])


def _tar_events(args: list[str]) -> list[_Event]:
    """tar's ``args`` read getopt-style, after an old-style bundle (``tar cvf out.tar dir``) whose letters take the
    words after it in order."""
    words = list(args)
    events: list[_Event] = []
    if words and not words[0].startswith("-"):
        bundle, words = words[0], words[1:]
        for ch in bundle:
            events.append(("-" + ch, words.pop(0) if ch in _TAR_LETTER_VALUES and words else None))
    return events + _events(words, _TAR_VALUES, _LONGS["tar"], bsd_w=True)


def _tar(args: list[str]) -> OtherReads:
    """tar: what ``c``/``r``/``u`` put in the archive (each from the folder ``-C`` names before it), the archive
    ``x``/``t`` read, and the archive written (its dest)."""
    events = _tar_events(args)
    opts = [(f, v) for f, v in events if f is not None]
    # In order, so `-C dir` moves the sources after it.
    base = ""
    sources: list[str] = []
    for flag, value in events:
        if flag in _TAR_DIRECTORY and value is not None:
            base = value if value.startswith(("/", "~")) else posixpath.join(base, value)
        elif (flag is None or flag == "--add-file") and value is not None:  # GNU's --add-file=X is the operand X
            sources.append(posixpath.join(base, value) if base and not value.startswith(("/", "~", "@")) else value)
    creates = _has(opts, "-c", "-r", "-u", "--create", "--append", "--update")
    archive = _values(opts, "-f", "--file")
    out = OtherReads()  # what its options run (-I, --to-command…) is copy_commands', added by other_reads
    for listed in _values(opts, "-T", "--files-from"):
        if listed == "-":
            out.stdin_list = True
        else:
            out.reads.append((listed, FILE))
            out.built = True  # the names in a list file aren't in the command
    if creates:
        out.reads += [(s.lstrip("@"), FILE if s.startswith("@") else COVERS) for s in sources]
        out.dests = [a for a in archive if a != "-"]
    else:  # extract or list: it reads the archive
        out.reads += [(a, FILE) for a in archive if a != "-"]
        extracts = any(
            f in ("-x", "--extract", "--get") or (f.startswith("-") and not f.startswith("--") and "x" in f)
            for f, _v in opts
        )
        if extracts:  # a link inside lands where it extracts
            out.archives = [(a, base) for a in (archive or ["-"])]
    return out


# zip's options of more than one letter (`-lf PATH` is one, not -l and -f), and those of them that take a value.
_ZIP_MULTI = {"-tt", "-lf", "-la", "-li", "-ds", "-dd", "-dg", "-du", "-dv", "-db", "-dc", "-sc", "-sd", "-sf",
              "-so", "-sp", "-su", "-sv", "-sb", "-ws", "-FS", "-FF", "-MM", "-nw", "-ic", "-AC", "-AS", "-TT",
              "-TU", "-UN"}  # fmt: skip
_ZIP_MULTI_VALUES = {"-tt", "-TT", "-ds", "-lf"}
_ZIP_LISTS = ("-x", "-i", "--exclude", "--include")


def _zip_parse(args: list[str]) -> tuple[list[tuple[str, str | None]], list[str]]:
    """zip's ``args`` read as zip reads them: ``(options, operands)``. An option of more than one letter is one
    option (``-tt DATE`` is not -t with the value t: review of #842, round 5); an option that takes a value takes
    the rest of its word or else the next word, whatever it is (``-n -tt``, ``-qn -x``: round 6), and one of two
    letters is matched inside a bundle too (``-qtt DATE``: round 7). ``-x``/``-i`` alone take the next word and
    the patterns after it, up to the next option or a lone ``@``; with the pattern in their own word
    (``-xPAT``, ``--exclude=PAT``) they take that one only. ``--`` ends the options. Nothing is dropped or
    rewritten before this reads it, so a word that is an option's value is never read as an option."""
    letters = {f[1] for f in _ZIP_VALUES if len(f) == 2}
    opts: list[tuple[str, str | None]] = []
    plain: list[str] = []
    listing = False  # after -x/-i: patterns, up to the next option
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            plain += args[i:]
            break
        if a == "-" or not a.startswith("-"):
            if a == "@" and listing:  # a lone @ ends a -x/-i list
                listing = False
            elif not listing:
                plain.append(a)
            continue
        listing = False
        name, eq, value = a.partition("=")
        if a.startswith("--"):
            name = _long(name, _LONGS["zip"])
            if name not in _ZIP_LISTS and name not in _ZIP_VALUES:
                opts.append((name, None))
                continue
        elif name in _ZIP_MULTI:
            if name not in _ZIP_MULTI_VALUES:
                opts.append((name, None))
                continue
        else:
            j = 1
            while j < len(a):
                # zip matches an option of two letters inside a bundle too: `-qtt DATE` is -q and -tt DATE.
                flag = "-" + (a[j : j + 2] if "-" + a[j : j + 2] in _ZIP_MULTI else a[j])
                j += len(flag) - 1
                takes = flag in _ZIP_MULTI_VALUES if len(flag) == 3 else flag[1] in letters or flag in _ZIP_LISTS
                if not takes:
                    opts.append((flag, None))
                    continue
                if j < len(a):  # a value glued to it, `-xnope` too: no list follows
                    opts.append((flag, a[j:]))
                elif flag in _ZIP_LISTS:  # `-x` alone takes the next word, whatever it is, and the words after it
                    listing = True
                    opts.append((flag, args[i] if i < len(args) else None))
                    i += 1
                elif i < len(args):
                    opts.append((flag, args[i]))
                    i += 1
                else:
                    opts.append((flag, None))
                break
            continue
        listing = name in _ZIP_LISTS and not eq  # `--exclude=PAT` takes that one pattern
        if eq:
            opts.append((name, value))
        elif i < len(args):
            opts.append((name, args[i]))
            i += 1
        else:
            opts.append((name, None))
    return opts, plain


def _zip(args: list[str]) -> OtherReads:
    """zip ARCHIVE FILES…: the files (every file below each with ``-r``), ``-@`` names from stdin."""
    opts, plain = _zip_parse(args)
    how = COVERS if _recursive(opts, "rR", ("--recurse-paths", "--recurse-patterns")) else FILE
    archive, sources = plain[:1], plain[1:]
    return OtherReads(
        reads=[(s, how) for s in sources if s != "-"],
        dests=[a for a in archive if a != "-"],
        stdin_list=_has(opts, "-@", "--names-stdin"),
    )


def _pax(args: list[str]) -> OtherReads:
    """pax -w [FILE…] archives them (stdin's names when none), -rw copies them into the last; -r reads -f."""
    opts, plain = _getopt(args, _PAX_VALUES)
    writes, reads = _has(opts, "-w"), _has(opts, "-r")
    how = FILE if _has(opts, "-d") else COVERS
    archive = _values(opts, "-f")
    if writes:
        sources, dests = (plain[:-1], plain[-1:]) if reads else (plain, archive)
        return OtherReads(reads=[(s, how) for s in sources], dests=dests, stdin_list=not sources)
    return OtherReads(reads=[(a, FILE) for a in archive if a != "-"])


def _cpio(args: list[str]) -> OtherReads:
    """cpio -o / -p: the files named on stdin; -i reads the archive (-I / -F)."""
    opts, plain = _getopt(args, _CPIO_VALUES, _LONGS["cpio"])
    if _has(opts, "-o", "-p", "--create", "--pass-through"):
        dests = plain[:1] if _has(opts, "-p", "--pass-through") else _values(opts, "-O", "-F", "--file")
        return OtherReads(dests=dests, stdin_list=True)
    return OtherReads(reads=[(a, FILE) for a in _values(opts, "-I", "-F", "--file") if a != "-"])


# ----- diff -r, dd, source ---------------------------------------------------------------------------------

DIFF_VALUES = {"-x", "--exclude", "-X", "--exclude-from", "-I", "--ignore-matching-lines", "-S", "--starting-file",
               "-L", "--label", "-U", "-C", "-W", "--width", "-F", "--show-function-line", "-D", "--ifdef",
               "--horizon-lines", "--line-format", "--old-line-format", "--new-line-format",
               "--unchanged-line-format", "--old-group-format", "--new-group-format", "--changed-group-format",
               "--unchanged-group-format", "--tabsize", "--palette"}  # fmt: skip


def _diff(args: list[str]) -> OtherReads | None:
    """diff -r compares every file below each folder: each operand covers what is below it."""
    opts, plain = _getopt(args, DIFF_VALUES)
    if not _recursive(opts, "r", ("--recursive",)):
        return None
    return OtherReads(reads=[(p, COVERS) for p in plain if p != "-"])


# ----- programs: sed, awk, perl ----------------------------------------------------------------------------


def _scripts(args: list[str], script_flags: set[str], file_flags: set[str]) -> tuple[list[str], list[str], list[str]]:
    """``(inline programs, program files, operands)`` of sed/awk-style ``args``: ``-e``/``--expression`` values,
    else the first operand."""
    takes = script_flags | file_flags | {"-v", "--assign", "-F", "--field-separator", "-l", "--line-length"}
    opts, plain = _getopt(args, takes)
    programs = _values(opts, *script_flags)
    files = _values(opts, *file_flags)
    if not programs and not files and plain:
        programs, plain = plain[:1], plain[1:]
    return programs, files, plain


def _sed(args: list[str]) -> OtherReads:
    """sed's ``r FILE`` and ``R FILE`` read a file named in its script (to the end of the line, as written);
    ``e COMMAND`` runs one; ``-f FILE`` reads its script from a file."""
    args = [a for i, a in enumerate(args) if not (i and args[i - 1] == "-i" and (not a or a.startswith(".")))]
    programs, files, _plain = _scripts(args, {"-e", "--expression"}, {"-f", "--file"})
    # A script file's text isn't in the command: what its `r` commands read is unknown (as tar's -T list is).
    out = OtherReads(reads=[(f, FILE) for f in files if f != "-"], built=bool(files))
    for program in programs:
        for line in program.split("\n"):
            _sed_line(line, out)
    return out


_SED_ADDR = r"(?:\d+(?:~\d+)?|\$|/(?:[^/\\\n]|\\.)*/I?M?|\\(.)(?:(?!\1).)*\1)"
_SED_HEAD = re.compile(rf"\s*(?:{_SED_ADDR}(?:\s*,\s*(?:{_SED_ADDR}|[+~]\d+))?)?\s*!*\s*")


def _sed_line(line: str, out: OtherReads) -> None:
    i = 0
    while i < len(line):
        m = _SED_HEAD.match(line, i)
        i = m.end() if m else i
        if i >= len(line):
            return
        c = line[i]
        if c in ";{}":
            i += 1
        elif c in "rR":
            path = line[i + 1 :].strip()
            if path and path not in ("/dev/stdin", "-"):
                out.literal.append(path)
            return
        elif c == "e":
            command = line[i + 1 :].strip()
            if command:
                out.programs.append(command)
            return
        elif c in "wWaic":  # to the end of the line: a file it writes, or text
            return
        elif c in "sy" and i + 1 < len(line):
            delim, j, parts = line[i + 1], i + 2, 0
            while j < len(line) and parts < 2:  # the opening delimiter's two partners
                if line[j] == "\\":
                    j += 2
                    continue
                if line[j] == delim:
                    parts += 1
                j += 1
            flags = re.match(r"[gpIiMme0-9]*", line[j:])
            j += flags.end() if flags else 0
            if j < len(line) and line[j] == "w":  # `s/a/b/w file`: writes, to the end of the line
                return
            i = j
        elif c in "btT:":  # a label, to the next `;`
            end = line.find(";", i)
            i = len(line) if end < 0 else end + 1
        else:
            i += 1


_AWK_STRING = r'"(?:[^"\\\n]|\\.)*"'
_GETLINE_FROM = re.compile(r"\bgetline\b\s*(?:\$?[A-Za-z_][A-Za-z0-9_]*(?:\s*\[[^\]]*\])?)?\s*<(?!=)\s*")
_AWK_PIPE_GETLINE = re.compile(r"\|&?\s*getline\b")
_AWK_SYSTEM = re.compile(r"\bsystem\s*\(")
_AWK_PRINT_PIPE = re.compile(r"\bprintf?\b")
_AWK_SETS_ARGV = re.compile(r"\bARGV\s*\[(?:[^\[\]]|\[[^\]]*\])*\]\s*=(?!=)\s*")
# One piece of an awk string expression: a literal, ENVIRON["NAME"], or a variable.
_AWK_TOKEN = re.compile(rf'\s*(?:({_AWK_STRING})|ENVIRON\s*\[\s*"([A-Za-z_]\w*)"\s*\]|([A-Za-z_][A-Za-z0-9_]*))')
# What ENVIRON["NAME"] stands for in a value: the shell's `$NAME` (see OtherReads.environ).
_ENV_MARK = re.compile("\0env:([A-Za-z_][A-Za-z0-9_]*)\0")
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
_AWK_LIMIT = 16  # values an expression may take before it counts as built


_AWK_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "a": "\a", "\\": "\\", '"': '"',
                "/": "/"}  # fmt: skip


def _awk_unescape(literal: str) -> str | None:
    """A string literal's text as awk decodes it: ``\\n`` and the other POSIX escapes, ``\\/``, ``\\ooo`` octal,
    and ``\\xHH`` hex (gawk, and BSD/macOS awk). None for any other escape: awks differ there, and a name the gate
    can't spell for certain is one it won't guess."""
    text, out, i = literal[1:-1], [], 0
    while i < len(text):
        c = text[i]
        if c != "\\" or i + 1 == len(text):
            out.append(c)
            i += 1
            continue
        after = text[i + 1]
        octal = re.match(r"[0-7]{1,3}", text[i + 1 :])
        hexa = re.match(r"x([0-9A-Fa-f]{1,2})", text[i + 1 :])
        if after in _AWK_ESCAPES:
            out.append(_AWK_ESCAPES[after])
            i += 2
        elif octal is not None:
            out.append(chr(int(octal[0], 8)))
            i += 1 + len(octal[0])
        elif hexa is not None:
            out.append(chr(int(hexa[1], 16)))
            i += 1 + len(hexa[0])
        else:
            return None
    return "".join(out)


def _awk(args: list[str]) -> OtherReads:
    """awk's ``getline < FILE`` reads that file; a command it pipes into ``getline``, out of ``print``, or runs
    with ``system()`` is a command of its own (and what it prints into a shell is too). A file or a command is
    worked out from string literals, the variables the program, ``-v`` or an ``x=y`` operand set to them, and
    ``ENVIRON["NAME"]``, joined as awk joins them; anything else is built at run time. ``-f FILE`` reads its
    program from a file."""
    opts, _ = _getopt(args, {"-f", "--file", "-v", "--assign", "-F", "--field-separator", "-e", "--source"})
    programs, files, plain = _scripts(args, {"-e", "--source"}, {"-f", "--file"})
    out = OtherReads(reads=[(f, FILE) for f in files if f != "-"], built=bool(files))  # its program isn't here
    assigned = [v for v in _values(opts, "-v", "--assign") if "=" in v]
    assigned += [p for p in plain if re.match(r"^[A-Za-z_]\w*=", p)]  # `awk '…' f=x file`: an assignment
    given = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in assigned}
    for program in programs:
        _awk_program(program, given, out)
    return out


def _awk_layout(program: str) -> tuple[list[bool], list[int]]:
    """For each character of ``program``: whether it is inside a string literal, and its paren depth."""
    in_string, depth = [False] * len(program), [0] * len(program)
    level, quoted, i = 0, False, 0
    while i < len(program):
        c = program[i]
        in_string[i], depth[i] = quoted, level
        if quoted and c == "\\" and i + 1 < len(program):
            in_string[i + 1], depth[i + 1] = True, level
            i += 2
            continue
        if c == '"':
            quoted = not quoted
            in_string[i] = True
        elif not quoted and c == "(":
            level += 1
        elif not quoted and c == ")":
            level -= 1
            depth[i] = level
        i += 1
    return in_string, depth


def _awk_forward(program: str, at: int, layout: tuple[list[bool], list[int]], *, commas: bool = False) -> int:
    """Where the expression that starts at ``at`` ends: at a top-level `;`, `}`, newline, `|`, `>`, `&&`, `,`
    (unless ``commas``: a print's arguments), or the `)` that closes the parens it sits in."""
    in_string, depth = layout
    base = depth[at] if at < len(program) else 0
    stops = ";}\n|>" if commas else ";}\n,|>"
    for i in range(at, len(program)):
        if in_string[i]:
            continue
        if depth[i] < base or (depth[i] == base and (program[i] in stops or program.startswith("&&", i))):
            return i
    return len(program)


def _awk_backward(program: str, at: int, layout: tuple[list[bool], list[int]]) -> int:
    """Where the expression that ends just before ``at`` (a `|`) starts: after a top-level `;`, `{`, `}`,
    newline, `,`, `=` or `(` of its own level, or the start."""
    in_string, depth = layout
    base = depth[at - 1] if at else 0
    i = at - 1
    while i >= 0:
        if not in_string[i]:
            c = program[i]
            if c == "(" and depth[i] < base or (depth[i] == base and c in ";{}\n,"):
                return i + 1
            if depth[i] == base and c == "=" and (i == 0 or program[i - 1] not in "=!<>") and program[i + 1] != "=":
                return i + 1
            if depth[i] < base:
                return i + 1
        i -= 1
    return 0


def _awk_eval(expr: str, program: str, given: dict[str, str], depth: int = 0) -> list[str] | None:
    """The strings an awk expression can be (see :func:`_awk`), or None when any part is something else."""
    expr = expr.strip()
    while expr.startswith("(") and expr.endswith(")") and _awk_layout(expr)[1][-1] == 0:
        expr = expr[1:-1].strip()
    if not expr or depth > 3:
        return None
    values, i = [""], 0
    while i < len(expr):
        m = _AWK_TOKEN.match(expr, i)
        if m is None or m.end() == i:
            return None
        if m[1] is not None:
            text = _awk_unescape(m[1])
            part: list[str] | None = None if text is None else [text]
        elif m[2] is not None:
            part = [f"\0env:{m[2]}\0"]
        else:
            part = _awk_values(program, m[3], given, depth + 1)
        if part is None:
            return None
        values = [v + p for v in values for p in part]
        if len(values) > _AWK_LIMIT:
            return None
        i = m.end()
        while i < len(expr) and expr[i].isspace():
            i += 1
    return values


def _awk_values(program: str, name: str, given: dict[str, str], depth: int = 0) -> list[str] | None:
    """The values variable ``name`` takes in ``program`` (and from ``-v``); None when one is built, or when it
    is never set (an awk builtin such as ``ARGV``, or a name the gate can't see filled), or changed in place
    (``sub(/x/, "k", f)``, ``split(…, f)``, ``getline f``, ``f++``, ``f[…]``)."""
    n = re.escape(name)
    changed = (
        rf"\b(?:g?sub|gensub|split|patsplit|match)\s*\((?:[^()]|\([^()]*\))*\b{n}\b"
        rf"|\bgetline\s+{n}\b|(?<![\w$]){n}\s*(?:\+\+|--|[-+*/%^]=|\[)|(?:\+\+|--)\s*{n}\b"
    )
    if re.search(changed, program):
        return None
    values = [given[name]] if name in given else []
    layout = _awk_layout(program)
    for m in re.finditer(rf"(?<![\w$.\"]){re.escape(name)}\s*=(?!=)", program):
        if layout[0][m.start()]:
            continue  # inside a string
        found = _awk_eval(program[m.end() : _awk_forward(program, m.end(), layout)], program, given, depth)
        if found is None:
            return None
        values += found
    return values or None


def _awk_program(program: str, given: dict[str, str], out: OtherReads) -> None:
    layout = _awk_layout(program)

    def paths(expr: str) -> None:
        """A file it reads: judged by each value, ENVIRON's as the shell's `$NAME`."""
        found = _awk_eval(expr, program, given)
        if found is None:
            out.built = True
            return
        for value in found:
            names = _ENV_MARK.findall(value)
            if names and _ENV_MARK.fullmatch(value):
                out.environ.append(names[0])
            elif names:
                out.built = True
            else:
                out.literal.append(value)

    def commands(expr: str) -> None:
        """A command it runs: each value, judged as a command; one it builds (or takes from ENVIRON) is built."""
        found = _awk_eval(expr, program, given)
        if found is None or any(_ENV_MARK.search(v) for v in found):
            out.built = True
        else:
            out.programs += found

    for m in _GETLINE_FROM.finditer(program):
        if layout[0][m.start()]:
            continue
        at = m.end()
        primary = re.match(rf"\s*(?:{_AWK_STRING}|ENVIRON\s*\[[^\]]*\]|[A-Za-z_]\w*)", program[at:])
        if program[at : at + 1] == "(":  # a parenthesised file name
            end = at + 1
            while end < len(program) and (layout[1][end] > layout[1][at] or layout[0][end]):
                end += 1
            paths(program[at : end + 1])
        elif primary is not None and primary[0].strip() in ("ARGV", "FILENAME"):
            continue  # the operands, which are judged as files already
        elif primary is not None:
            paths(primary[0])
            rest = program[at + primary.end() :]
            if re.match(r"\s*(?:\[|" + _AWK_STRING + r"|[A-Za-z_(])", rest):
                out.built = True  # `getline < "a" x`: what follows may make the name longer
        else:
            out.built = True
    for m in _AWK_SETS_ARGV.finditer(program):  # `ARGV[ARGC++] = "x"`: a file it reads as its input
        if not layout[0][m.start()]:
            paths(program[m.end() : _awk_forward(program, m.end(), layout)])
    for m in _AWK_PIPE_GETLINE.finditer(program):
        if not layout[0][m.start()]:
            commands(program[_awk_backward(program, m.start(), layout) : m.start()])
    for m in _AWK_SYSTEM.finditer(program):
        if layout[0][m.start()]:
            continue
        end = m.end()
        while end < len(program) and (layout[1][end] >= layout[1][m.end() - 1] + 1 or layout[0][end]):
            end += 1
        commands(program[m.end() : end])
    for m in _AWK_PRINT_PIPE.finditer(program):
        if layout[0][m.start()]:
            continue
        printed_end = _awk_forward(program, m.end(), layout, commas=True)
        if not program.startswith("|", printed_end) or program.startswith("||", printed_end):
            continue
        target_at = printed_end + 1 + (program[printed_end + 1 : printed_end + 2] == "&")
        target = program[target_at : _awk_forward(program, target_at, layout)]
        commands(target)
        runs = _awk_eval(target, program, given)
        if runs is not None and any(r.split()[:1] and posixpath.basename(r.split()[0]) in _SHELLS for r in runs):
            if not any("-c" in r.split() for r in runs):  # `print "cat x" | "sh"`: what it prints is a command
                commands(program[m.end() : printed_end].replace(",", " "))


_PERL_OPEN = re.compile(r"\bopen\s*\(?\s*(?:(?:my|our|local)\s+)?(?:\$\w+|\*?\w+)\s*,\s*")
# `shift` and `pop` with no array of their own take an operand off `@ARGV`. Not a hash key (`$h{shift}`), a method
# (`$q->shift`) or a variable of that name; and in a sub's body they take the sub's arguments, not an operand
# (`_perl_outside_subs`: the scalar is still a path built at run time, `_perl_operand`).
_PERL_SHIFT = re.compile(r"(?<![\w$@%&{])(?<!->)(?:shift|pop)\b(?!\s*(?:->|=>|\(?\s*[@$]))")
_PERL_READS_ARGV = re.compile(r"<<?>>?|<ARGV>|\bARGV\b|\$ARGV\b|\breadline\s*\(?\s*\)?\s*;|\beof\s*\(\s*\)")
_PERL_SUB = re.compile(r"(?<![$@%&])\bsub\b(?:\s+\w+)?\s*\{")
# What may hold a brace that is no block's: a string, a comment, a regex, a quote-like operator, a here-document.
_PERL_MAY_HIDE_BRACE = re.compile(r"""['"`/#\\]|<<|\b(?:q[qwxr]?|m|s|tr|y)\s*[^\w\s;,)=]""")


def _perl_outside_subs(text: str) -> str:
    """``text`` without the bodies of its subs (``sub f { … }``, ``sub { … }``), by brace depth. A body is dropped
    only when its braces are plainly blocks': one that never closes, or that holds anything a brace may hide in
    (``sub f { print "{" } open(F, shift)``), is kept, so a ``shift`` in it or after it still counts."""
    kept: list[str] = []
    at = 0
    for m in _PERL_SUB.finditer(text):
        if m.start() < at:
            continue  # a sub inside a body already dropped
        depth, end = 1, m.end()
        while end < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            end += 1
        if depth or _PERL_MAY_HIDE_BRACE.search(text, m.end(), end):
            continue  # kept whole
        kept += [text[at : m.end()], "}"]
        at = end
    return "".join(kept) + text[at:]


_PERL_SYSTEM = re.compile(r"\b(?:system|exec)\b\s*")
_PERL_BACKTICK = re.compile(r"`([^`]*)`")
_PERL_QX = re.compile(r"\bqx\s*(?=[^\w\s])")
# `@ARGV = (…)`, `local @ARGV = …`, `push @ARGV, …`, `unshift(@ARGV, …)`: the files `<>` will read.
_PERL_SETS_ARGV = re.compile(r"@ARGV\s*=(?!=)\s*|\b(?:push|unshift)\s*\(?\s*@ARGV\s*,\s*")
_PERL_ARGV_WORDS = re.compile(r"\$ARGV(?:\[\d+\])?|shift(?:\s*\(?\s*@ARGV\s*\)?)?|\$_")
# An operand as a scalar's whole value: `$ARGV[0]`, `shift`, `shift @ARGV`, `pop`, up to the end of the statement.
_PERL_OPERAND_VALUE = re.compile(
    r"(\$ARGV\s*\[[^\]]*\]|(?:shift|pop)\b\s*\(?\s*@ARGV\s*\)?)\s*(?=[;)}]|$)"
    r"|(?:shift|pop)\b\s*(?:\(\s*\))?\s*(?=[;)}]|$)"
)
_PAIRS = {"(": ")", "{": "}", "[": "]", "<": ">"}


_PERL_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "f": "\f", "b": "\b", "a": "\a", "e": "\x1b"}


def _perl_unescape(text: str) -> str | None:
    """A double-quoted Perl string's text as Perl decodes it: ``\\n`` and kin, ``\\e``, ``\\xHH``, ``\\x{…}``,
    ``\\ooo``, ``\\o{…}``, ``\\N{U+…}``, ``\\cX``, and a backslashed punctuation character as itself. None for any
    other escape (``\\L``, ``\\u``, ``\\Q``, ``\\N{NAME}``…): the gate won't guess a name it can't spell."""
    out, i = [], 0
    try:
        while i < len(text):
            c = text[i]
            if c != "\\" or i + 1 == len(text):
                out.append(c)
                i += 1
                continue
            after, rest = text[i + 1], text[i + 2 :]
            braced = re.match(r"\{([^}]*)\}", rest)
            if after in _PERL_ESCAPES:
                out.append(_PERL_ESCAPES[after])
                i += 2
            elif after == "x" and braced is not None:
                out.append(chr(int(braced[1].replace("_", "") or "0", 16)))
                i += 2 + len(braced[0])
            elif after == "x":
                digits = re.match(r"[0-9A-Fa-f]{0,2}", rest)
                assert digits is not None
                out.append(chr(int(digits[0] or "0", 16)))
                i += 2 + len(digits[0])
            elif after == "o" and braced is not None and re.fullmatch(r"[0-7]+", braced[1]):
                out.append(chr(int(braced[1], 8)))
                i += 2 + len(braced[0])
            elif after in "01234567":
                digits = re.match(r"[0-7]{1,3}", text[i + 1 :])
                assert digits is not None
                out.append(chr(int(digits[0], 8)))
                i += 1 + len(digits[0])
            elif after == "N" and braced is not None and re.fullmatch(r"U\+[0-9A-Fa-f]+", braced[1]):
                out.append(chr(int(braced[1][2:], 16)))
                i += 2 + len(braced[0])
            elif after == "c" and rest:
                out.append(chr(ord(rest[0].upper()) ^ 64))
                i += 3
            elif after.isalnum():
                return None
            else:
                out.append(after)
                i += 2
    except (ValueError, OverflowError):  # a code point past Unicode
        return None
    return "".join(out)


def _perl_quoted(text: str, at: int, interpolates: bool) -> tuple[int, str, bool] | None:
    """The quote-like string whose delimiter sits at ``text[at]`` (``q{…}``, ``qq(…)``, ``qx/…/``): where it
    ends, its text, and whether it interpolates."""
    if at >= len(text):
        return None
    opener = text[at]
    closer = _PAIRS.get(opener, opener)
    depth, i, out = 1, at + 1, []
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            keep = not interpolates and text[i + 1] in (opener, closer, "\\")
            out.append(text[i + 1] if keep else text[i : i + 2])
            i += 2
            continue
        if c == closer and opener != closer:
            depth -= 1
        elif c == opener and opener != closer:
            depth += 1
        elif c == closer:
            depth = 0
        if depth == 0:
            body = "".join(out)
            if not interpolates:
                return i + 1, body, False
            decoded = _perl_unescape(body)  # an escape it can't decode: as unknown as an interpolation
            live = decoded is None or bool(re.search(r"(?<!\\)[$@]", body))
            return i + 1, decoded if decoded is not None else body, live
        out.append(c)
        i += 1
    return None


def _perl_string_end(text: str, at: int) -> int:
    """The index just past the ``'…'`` or ``"…"`` string that starts at ``text[at]``, else ``len(text) + 1``."""
    quote, i = text[at], at + 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == quote:
            return i + 1
        i += 1
    return len(text) + 1


def _perl_concatenation(arg: str) -> list[str]:
    """``arg`` split at its top-level ``.`` operators (outside strings and brackets); one part if it has none."""
    parts, depth, at, i = [], 0, 0, 0
    while i < len(arg):
        c = arg[i]
        if c in "'\"":
            i = _perl_string_end(arg, i)
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "." and depth == 0 and not (arg[i - 1 : i].isdigit() or arg[i + 1 : i + 2].isdigit()):
            parts.append(arg[at:i].strip())
            at = i + 1
        i += 1
    parts.append(arg[at:].strip())
    return [p for p in parts if p] if len(parts) > 1 else [arg]


def _perl_literal(token: str) -> tuple[str | None, bool]:
    """A Perl string literal's text (``'…'``, ``"…"``, ``q{…}``, ``qq{…}``), and whether it interpolates (``$``
    or ``@`` in a double-quoted one). ``(None, False)`` for anything else."""
    token = token.strip()
    if token[:1] in ("'", '"') and _perl_string_end(token, 0) != len(token):
        return None, False  # more after the string (`"kn"."owledge"`): not one literal
    if token.startswith("'") and len(token) > 1 and token.endswith("'"):
        return re.sub(r"\\([\\'])", r"\1", token[1:-1]), False
    if token.startswith('"') and len(token) > 1 and token.endswith('"'):
        text = token[1:-1]
        decoded = _perl_unescape(text)
        if decoded is None:
            return None, False  # an escape the gate doesn't decode: no literal it can judge
        return decoded, bool(re.search(r"(?<!\\)[$@]", text))
    m = re.match(r"(qq|q)\s*(?=[^\w\s,;])", token)
    if m is not None:
        found = _perl_quoted(token, m.end(), m[1] == "qq")
        if found is not None and found[0] == len(token):
            return found[1], found[2]
    return None, False


def _perl_args(text: str) -> list[str]:
    """The comma-separated arguments of a call, up to where it ends (a `;`, an unmatched `)`, `or`/`and`)."""
    args, depth, buf, quote, i = [], 0, [], None, 0
    while i < len(text):
        c = text[i]
        if quote:
            buf.append(c)
            if c == "\\" and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 2
                continue
            quote = None if c == quote else quote
        elif c == "\\" and i + 1 < len(text):  # `q{a\}b}`: an escaped bracket opens or closes nothing
            buf.append(text[i : i + 2])
            i += 2
            continue
        elif c in "'\"":
            quote = c
            buf.append(c)
        elif c in "([{":
            depth += 1
            buf.append(c)
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
            buf.append(c)
        elif c == ";" or (depth == 0 and re.match(r"\s+(?:or|and|\|\||&&)\b", text[i:])):
            break
        elif c == "," and depth == 0:
            args.append("".join(buf).strip())
            buf = []
        else:
            buf.append(c)
        i += 1
    args.append("".join(buf).strip())
    return [a for a in args if a]


def _perl_values(arg: str, text: str, depth: int = 0) -> list[str] | None:
    """The strings an argument can be: a literal that doesn't interpolate, or a scalar the program sets to
    one (``$f = q{…}; open(F, $f)``); None for anything else."""
    value, live = _perl_literal(arg)
    if value is not None:
        return None if live else [value]
    parts = _perl_concatenation(arg)
    if len(parts) > 1:  # `"kn" . "owledge-base/a.md"`: each part one value, joined
        joined = [""]
        for part in parts:
            found = _perl_values(part, text, depth + 1)
            if found is None or len(found) != 1:
                return None
            joined = [joined[0] + found[0]]
        return joined
    name = re.fullmatch(r"\$([A-Za-z_]\w*)", arg.strip())
    if name is None or name[1] in ("ARGV", "_") or depth > 3:
        return None
    values: list[str] = []
    for m in re.finditer(rf"(?:\b(?:my|our|local)\s+)?\${re.escape(name[1])}\s*=(?![=~])\s*", text):
        rhs = _perl_args(text[m.end() :])
        found = _perl_values(rhs[0], text, depth + 1) if rhs else None
        if found is None:
            return None
        values += found
    return values or None


def _perl_operand(arg: str, text: str) -> bool:
    """Whether scalar ``arg`` only ever holds one of the program's operands, so the path it gives is judged as they
    are (as ``$ARGV[0]`` is): the variable of a loop over ``@ARGV`` (``for my $p (@ARGV)``), one of a list set to
    it (``my ($p, $q) = @ARGV``), or a scalar every value of which is ``$ARGV[n]``, ``shift`` or ``pop``
    (``while (my $p = shift)``). A bare ``shift`` in a program with a ``sub`` may be that sub's argument: no
    operand. Nor is a scalar the program changes where it stands (``$p =~ s/…/…/``, ``$p .= "…"``)."""
    name = re.fullmatch(r"\$([A-Za-z_]\w*)", arg.strip())
    if name is None or name[1] in ("ARGV", "_"):
        return False
    var = re.escape(name[1])
    if re.search(rf"\${var}\s*(?:=~\s*(?:s|tr|y)\b|[-+*/.|x]{{1,2}}=)", text):
        return False  # changed where it stands (`$p =~ s/…/…/`, `$p .= "…"`): no longer the operand
    has_sub = re.search(r"\bsub\b", text) is not None
    sets = list(re.finditer(rf"\${var}\s*=(?![=~])\s*", text))
    for m in sets:
        value = _PERL_OPERAND_VALUE.match(text, m.end())
        if value is None or (has_sub and value[1] is None):
            return False
    if sets:
        return True
    listed = rf"\(\s*(?:\$\w+\s*,\s*)*\${var}\s*(?:,\s*\$\w+\s*)*\)\s*=\s*@ARGV\s*;"
    looped = rf"\bfor(?:each)?\s+(?:(?:my|our)\s+)?\${var}\s*\(\s*(?:(?:sort|reverse)\s+)?@ARGV\s*\)"
    return re.search(rf"{listed}|{looped}", text) is not None


def _perl_argv_word(arg: str, text: str, out: OtherReads) -> bool:
    """Whether ``arg`` is an operand by name (``$ARGV[0]``, ``shift``, ``$_``): judged with the operands. A bare
    ``shift`` in a program with a ``sub`` may be the sub's own argument, so it's a path built at run time too."""
    word = arg.strip()
    if not _PERL_ARGV_WORDS.fullmatch(word):
        return False
    if word.startswith("shift") and "ARGV" not in word and re.search(r"\bsub\b", text):
        out.built = True
    return True


def _perl_open(args: list[str], text: str, out: OtherReads) -> None:
    if not args:
        return
    if len(args) >= 2:
        mode, live = _perl_literal(args[0])
        if mode is None or live:
            out.built = True
            return
        mode = mode.strip()
        if "|" in mode:  # `open(F, "-|", "cat", "x")`: runs a command
            _perl_command(args[1:], text, out)
            return
        if not mode.startswith(("<", "+<")) and mode:
            if "&" not in mode:  # `open(O, ">&", STDOUT)` dups a handle
                _perl_write(args[1], text, out)  # it writes
            return
        _perl_path(args[1], text, out)
        return
    if _perl_argv_word(args[0], text, out):
        return  # the files ARGV names are judged as operands
    found = _perl_values(args[0], text)
    if found is None:
        out.built = out.built or not _perl_operand(args[0], text)  # a scalar holding an operand: judged as they are
        return
    for value in (v.strip() for v in found):
        if value.startswith("|") or value.endswith("|"):
            out.programs.append(value.strip("|").strip())
        elif value.startswith((">", "+>")):  # `open(O, ">docs/o.txt")`: it writes
            path = re.sub(r"^\+?>>?\s*", "", value)
            if path and path != "-" and not path.startswith("&"):
                out.writes.append(path)
        else:
            path = re.sub(r"^\+?<\s*", "", value)
            if path and path != "-":
                out.literal.append(path)


def _perl_write(arg: str, text: str, out: OtherReads) -> None:
    """A file a perl program writes (``open(O, ">", "docs/o.txt")``, File::Copy's target): one it builds at run time,
    or the file ``ARGV`` is on, is a write the gate can't place."""
    found = None if _PERL_ARGV_WORDS.fullmatch(arg.strip()) else _perl_values(arg, text)
    if found is None:
        out.writes_built = True
    else:
        out.writes += [v for v in found if v and v != "-"]


# `symlink OLD, NEW`, `link OLD, NEW`: a link at NEW to OLD (a symbolic one's OLD is read from NEW's folder).
_PERL_LINK = re.compile(r"(?<![\w$@%&>:])(symlink|link)\b\s*")


def _perl_links(text: str, out: OtherReads) -> None:
    """perl's links: a hard link is a copy (its source read, its link a write); a symbolic link's target, read from
    the link's folder and from here, is a read of all below it and a folder the gate walks for links into the KB
    (as program_reads judges `os.symlink`). One whose target or link is built at run time can't be judged."""
    spans = _perl_string_spans(text)
    for m in _PERL_LINK.finditer(text):
        if any(a < m.start() <= b for a, b in spans):
            continue  # a word inside a string
        rest = text[m.end() :]
        args = _perl_args(rest[1:] if rest.startswith("(") else rest)
        out.links = True
        targets = _perl_values(args[0], text) if len(args) >= 2 else None
        links = _perl_values(args[1], text) if len(args) >= 2 else None
        if m[1] == "link":
            if targets is None:
                out.built = True
            else:
                out.literal += targets
            if links is None:
                out.writes_built = True
            else:
                out.writes += links
            continue
        if targets is None or links is None:
            out.links_built = True
            continue
        for target in targets:
            for link in links:
                folder = posixpath.dirname(link.rstrip("/"))
                spots = [target] if target.startswith(("/", "~")) or not folder else [f"{folder}/{target}", target]
                for spot in dict.fromkeys(spots):
                    out.spelled.append((spot, COVERS, "tilde" if spot.startswith("~") else "as-is"))
                    out.trees.append(spot)


# What sends over the network, runs code it builds, or prints, in a perl program. Under `-i` a plain `print` writes
# into the file: only STDOUT, STDERR, `warn` and `die` reach the real ones.
_PERL_SENDS = re.compile(
    r"\b(?:IO::Socket\w*|LWP\b|LWP::\w+|HTTP::(?:Tiny|Request)|Net::\w+|Mojo::UserAgent|WWW::\w+|Socket)\b"
    r"|(?<![\w$@%&>:])(?:socket|connect|send)\s*\("
)
_PERL_EVALS = re.compile(r"(?<![\w$@%&>:])eval\b(?!\s*\{)")
_PERL_PRINTS = re.compile(r"(?<![\w$@%&>:])(?:print|printf|say|warn|die)\b|\bSTD(?:OUT|ERR)\b")
_PERL_PRINTS_IN_PLACE = re.compile(r"(?<![\w$@%&>:])(?:warn|die)\b|\bSTD(?:OUT|ERR)\b")


def _perl_path(arg: str, text: str, out: OtherReads) -> None:
    if _perl_argv_word(arg, text, out):
        return  # the files ARGV names are judged as operands
    found = _perl_values(arg, text)
    if found is None:
        out.built = out.built or not _perl_operand(arg, text)  # a scalar holding an operand: judged as they are
    else:
        out.literal += [v for v in found if v and v != "-"]


def _perl_command(args: list[str], text: str, out: OtherReads) -> None:
    """``system LIST``, ``exec LIST``, a piped ``open``'s command: one string is a shell command, a list is the
    program and its arguments (judged as that command). Anything it builds at run time is built."""
    words: list[str] = []
    for arg in args:
        found = _perl_values(arg, text)
        if found is None or len(found) != 1:
            out.built = out.runs_built = True
            return
        words.append(found[0])
    if words:
        out.programs.append(words[0] if len(words) == 1 else shlex.join(words))
        argv = words if len(words) > 1 else words[0].split()
        if argv and posixpath.basename(argv[0]) in _SHELLS and "-c" not in argv:
            out.built = True  # `open(P, "|-", "sh")`: what the program writes into it runs, and that isn't here


def _perl(args: list[str]) -> OtherReads | None:
    """perl -e/-E: the files ``open`` names and those ``@ARGV`` is set to, its operands when it reads ``ARGV``
    (``-n``, ``-p``, ``<>``, a bare ``shift`` or ``pop``); the commands ``system``, ``exec``, backticks, ``qx`` and a
    piped ``open`` run. A path or a command built at run time is built. A script file is its own business."""
    programs: list[str] = []
    operands: list[str] = []
    inc: list[str] = []  # folders `-I DIR` and `-Mlib=DIR` put in @INC
    script: str | None = None
    loops = embedded = False
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if programs and (a == "--" or not a.startswith("-")):
            operands += args[i:] if a == "--" else [a, *args[i:]]
            break
        if a == "--":
            script = args[i] if i < len(args) else None
            break
        if not a.startswith("-"):
            script = a
            break
        if a == "-I" and i < len(args):
            inc.append(args[i])
            i += 1
            continue
        lib = re.fullmatch(r"-M-?lib=(.*)", a)
        if a.startswith("-I") or lib is not None:
            inc += [a[2:]] if lib is None else [d for d in lib[1].split(",") if d]
            continue
        embedded = embedded or a.startswith("-x")
        if a.startswith(("-i", "-M", "-m", "-0", "-l", "-x", "-C", "-d", "-D")) and not re.fullmatch(
            r"-[a-zA-Z]*[eE]", a
        ):
            continue  # attached values: `-i.bak`, `-MJSON`, `-0777`
        letters = a[1:]
        loops = loops or "n" in letters or "p" in letters
        if letters.endswith(("e", "E")) and i < len(args):
            programs.append(args[i])
            i += 1
    if not programs:
        if script is None and not embedded and any(re.fullmatch(r"-[vVhc]\S*", a) for a in args):
            return None  # `perl -v`, `perl -V`: no program runs
        # A program from a file (`perl x.pl`, `-x`) or from stdin: what it reads isn't in the command.
        reads = [(script, FILE)] if script not in (None, "-") else []
        if reads and not embedded:
            return OtherReads(reads=reads, folders=inc, script=script)
        return OtherReads(reads=reads, folders=inc, built=True)
    out = OtherReads(folders=list(inc))
    text = "\n".join(programs)
    # `shift` is looked for in the text as perl reads it: quoted, the command's `{` and `$` come here shielded.
    as_read = _perl_outside_subs(text.translate(_JQ_UNSHIELD))
    if loops or _PERL_READS_ARGV.search(text) or _PERL_SHIFT.search(as_read):
        out.reads += [(o, FILE) for o in operands if o != "-"]
    for m in _PERL_OPEN.finditer(text):
        _perl_open(_perl_args(text[m.end() :]), text, out)
    for m in _PERL_SETS_ARGV.finditer(text):
        rest = text[m.end() :]
        qw = re.match(r"\s*qw\s*(?=[^\w\s])", rest)
        if qw is not None:  # `@ARGV = qw(a b)`
            words = _perl_quoted(rest, qw.end(), False)
            if words is None:
                out.built = True
            else:
                out.literal += words[1].split()
            continue
        listed = _perl_args(rest[1:] if rest.startswith("(") else rest)
        for arg in listed:
            _perl_path(arg, text, out)
    for m in _PERL_SYSTEM.finditer(text):
        rest = text[m.end() :]
        block = re.match(r"\{\s*(['\"])([^'\"$@\\]*)\1\s*\}\s*", rest)  # `exec {"git"} "git", "push"`
        if block is not None:  # the program is the block's, then the list is its argv (from argv0)
            argv: list[str] = []
            for arg in _perl_args(rest[block.end() :]):
                values = _perl_values(arg, text)
                if values is None or len(values) != 1:
                    out.built = out.runs_built = True
                    break
                argv.append(values[0])
            else:
                out.programs.append(shlex.join([block[2], *argv[1:]]))
            continue
        _perl_command(_perl_args(rest[1:] if rest.startswith("(") else rest), text, out)
    for m in _PERL_BACKTICK.finditer(text):
        command = _perl_unescape(m[1])
        if command is None or re.search(r"(?<!\\)[$@]", m[1]):
            out.built = out.runs_built = True  # a command it builds at run time
        else:
            out.programs.append(command)
    for m in _PERL_QX.finditer(text):
        found = _perl_quoted(text, m.end(), text[m.end()] != "'")
        if found is None or found[2]:
            out.built = out.runs_built = True
        else:
            out.programs.append(found[1])
    _perl_rest(text, any("File::Copy" in a for a in args), inc, out)
    _perl_links(text, out)
    out.sends = _PERL_SENDS.search(text) is not None
    if _PERL_EVALS.search(text):
        out.evals = out.built = True  # a string it evaluates as code: what that reads isn't in the command
    return out


# Every other construct that opens, lists, reads or runs something: each is judged by its argument, which must be
# one literal (or a scalar set to one) to be read; anything else is built. So a form the handlers above don't
# know is recorded, never silent: `open FH => …`, `sysopen`, `opendir`, `glob`, `<*.md>`, `do FILE`,
# `require FILE`, `readpipe`, File::Copy's `copy`/`move`. And what moves where a relative path is looked for:
# `chdir DIR` (every later relative path is under it), and `use lib`, `push`/`unshift @INC`, `@INC = …` (a
# relative `do`/`require` file is looked for in each folder there).
_PERL_TRIGGER = re.compile(
    r"\b(open|sysopen|opendir|glob|do|require|readpipe|copy|move|syscopy|chdir)\b|<(?![\s=<>]|\$?\w+>|>)([^<>\n]+)>"
    r"|\buse\s+(lib)\b\s*|\b(?:unshift|push)\s*\(?\s*(@INC)\s*,\s*|(@INC)\s*=(?!=)\s*"
)


def _perl_string_spans(text: str) -> list[tuple[int, int]]:
    spans, i = [], 0
    while i < len(text):
        if text[i] in "'\"":
            quote, j = text[i], i + 1
            while j < len(text) and text[j] != quote:
                j += 2 if text[j] == "\\" else 1
            spans.append((i, j))
            i = j + 1
        else:
            i += 1
    return spans


def _perl_list(rest: str, text: str) -> list[str] | None:
    """The literal strings a list argument holds (``qw(a b)``, ``("a", "b")``, ``"a", $b``…); None when one isn't."""
    qw = re.match(r"\s*qw\s*(?=[^\w\s])", rest)
    if qw is not None:
        words = _perl_quoted(rest, qw.end(), False)
        return None if words is None else words[1].split()
    values: list[str] = []
    for arg in _perl_args(rest.lstrip()[1:] if rest.lstrip().startswith("(") else rest):
        found = _perl_values(arg, text)
        if found is None:
            return None
        values += found
    return values


def _perl_rest(text: str, file_copy: bool, inc: list[str], out: OtherReads) -> None:
    spans = _perl_string_spans(text)
    chdirs: list[str] = []  # folders `chdir` moves to: every later relative path is under one of them
    required: list[str] = []  # relative `do`/`require` files: looked for in each @INC folder
    inc = list(inc)
    for m in _PERL_TRIGGER.finditer(text):
        if any(a < m.start() <= b for a, b in spans):
            continue  # a word inside a string
        word, rest = m[1], text[m.end() :]
        args = _perl_args(rest.lstrip()[1:] if rest.lstrip().startswith("(") else rest)
        if m[3] or m[4] or m[5]:  # `use lib …`, `push @INC, …`, `@INC = …`: folders a `do`/`require` looks in
            found = _perl_list(rest, text)
            if found is None:
                out.built = True
            else:
                inc += found
            continue
        if word == "chdir":
            found = _perl_values(args[0], text) if args else None  # a bare `chdir` goes home
            if found is None:
                out.built = True
            else:
                chdirs += found
            continue
        if word is None:  # `<*.md>`, `<$dir/*>`: a glob
            if re.search(r"(?<!\\)[$@]", m[2]):
                out.built = True
            else:
                out.reads.append((m[2], FILE))
        elif word == "open":
            if _PERL_OPEN.match(text, m.start()) is None:
                out.built = True  # a form `_PERL_OPEN` doesn't parse (`open FH => …`, `open(FH)`)
        elif word in ("do", "require"):
            head = rest.lstrip()
            if not head or head[0] in "{;" or re.match(r"[A-Za-z_][\w:]*(?:\s|;|$)|v?\d", head):
                continue  # a block, a module name or a version: no file
            found = _perl_values(args[0], text) if args else None
            if found is None:
                out.built = True
            else:
                out.literal += found
                required += [f for f in found if not f.startswith("/")]
        elif word == "glob":
            found = _perl_values(args[0], text) if args else None
            if found is None:
                out.built = True
            else:
                out.reads += [(pattern, FILE) for pattern in found]
        elif word == "sysopen":
            _perl_path(args[1] if len(args) > 1 else "", text, out)
        elif word == "opendir":
            found = _perl_values(args[1], text) if len(args) > 1 else None
            if found is None:
                out.built = True
            else:
                out.folders += found
        elif word == "readpipe":
            _perl_command(args[:1], text, out)
        elif file_copy:  # File::Copy's copy, move, syscopy: the source is read, the target written
            _perl_path(args[0] if args else "", text, out)
            _perl_write(args[1] if len(args) > 1 else "", text, out)
    # Every folder @INC gains is read for its files; a relative `do`/`require` file is in one of them.
    out.folders += [d for d in inc if d not in out.folders]
    out.literal += [posixpath.join(d, f) for d in inc for f in required]
    out.requires += required  # PERL5LIB's folders, which the caller knows, are looked in too
    # After a `chdir`, a relative path is under the folder it moved to (one it can't work out made `built`).
    out.folders += chdirs
    relative = [p for p in out.literal if not p.startswith("/")]
    out.literal += [posixpath.join(d, p) for d in chdirs for p in relative]
    out.reads += [(posixpath.join(d, w), how) for d in chdirs for w, how in list(out.reads) if not w.startswith("/")]


# ----- moves and links --------------------------------------------------------------------------------------

_MOVE_VALUES = {"-t", "--target-directory", "-S", "--suffix"}


def _move(name: str, args: list[str]) -> OtherReads:
    """mv, ln and link take a file out of where it was: a move or a hard link out of the KB leaves a copy of a
    note for a later read (a hard link is the note's own inode, which no path check sees through), and a symbolic
    link one that a reader following links (``grep -R``) reads. Their sources are reads, as a copy's are, unless
    the target is in the KB. A symbolic link's target is relative to the link's folder, not the command's, so it
    is judged from both (and from the target as a folder)."""
    opts, plain = _getopt(args, _MOVE_VALUES)
    target = _values(opts, "-t", "--target-directory")
    symbolic = name == "ln" and _has(opts, "-s", "--symbolic")
    if target:
        sources, dests = plain, target
    elif len(plain) >= 2:
        sources, dests = plain[:-1], plain[-1:]
    else:  # `ln -s ../x`: a link in this folder
        sources, dests = (plain if name == "ln" else []), []
    how = COVERS if name == "mv" or symbolic else FILE
    reads = [(s, how) for s in sources]
    links = name in ("ln", "link")
    in_dest: list[tuple[str, str]] = []
    if symbolic and not _has(opts, "-r", "--relative"):
        for s in sources:
            if s.startswith(("/", "~")):
                continue
            for dest in dests:
                inside = posixpath.join(dest, s)
                reads += [(inside, how), (posixpath.join(posixpath.dirname(dest), s), how)]
                in_dest.append((inside, dest))
    trees = [w for w, _how in reads] if symbolic else []
    return OtherReads(
        reads=list(dict.fromkeys(reads)),
        dests=dests,
        links=links,
        trees=list(dict.fromkeys(trees)),
        in_dest=in_dest,
    )


def _with_stdin(name: str, args: list[str], stdin: Sequence[str]) -> OtherReads | None:
    """perl reading its program from stdin (``perl <<EOF``, ``perl - FILE <<EOF``): as ``perl -e``."""
    if not stdin or any(a == "-e" or re.fullmatch(r"-[a-zA-Z]*[eE]", a) for a in args):
        return None
    flags = [a for a in args if a.startswith("-") and a != "-"]
    rest = [a for a in args if not a.startswith("-") or a == "-"]
    if rest and rest[0] != "-":
        return None  # a script file
    return _perl([*flags, "-e", "\n".join(stdin), *rest[1:]])


def _interpreter(name: str, args: list[str], stdin: Sequence[str]) -> OtherReads | None:
    from scout.kb.program_reads import program_reads

    found = program_reads(name, args, stdin)
    if found is None:
        return None
    return OtherReads(
        reads=found.reads,
        literal=found.literal,
        spelled=found.spelled,
        built=found.built,
        programs=found.programs,
        writes=found.writes,
        writes_built=found.writes_built,
        operand_writes=found.operand_writes,
        argv_writes=found.argv_writes,
        writes_pre=found.writes_pre,
        unaccounted=found.unaccounted,
        opaque=found.opaque,
        script=found.script,
        script_bare=found.script_bare,
        runs_built=found.runs_built,
        links=found.links,
        sends=found.sends,
        evals=found.evals,
        prints=found.prints,
        links_built=found.links_built,
        trees=found.trees,
        operands=found.operands,
        imports=found.imports,
        no_local_path=found.no_local_path,
        no_env_path=found.no_env_path,
        copies=found.copies,
    )


# sqlite3's own options (`sqlite3 -help` of 3.51 and 3.53, and shell.c's unlisted ones): those that take a value,
# the two that take two, and the rest a run may pass. Any other (`-unsafe-testing`, `-key`, one a later sqlite3
# adds) is refused, and `-init` is (#911 review, round 5: an allowlist, since `-sorterref N` took the database's place).
_SQLITE_VALUES = {"-cmd", "-init", "-separator", "-newline", "-nullvalue", "-vfs", "-mmap", "-heap", "-maxsize",
                  "-nonce", "-escape", "-sorterref", "-screenwidth", "-threadsafe"}  # fmt: skip
_SQLITE_PAIRS = {"-lookaside", "-pagecache"}
_SQLITE_FLAGS = {"-append", "-ascii", "-bail", "-batch", "-box", "-column", "-csv", "-deserialize", "-echo", "-help",
                 "-html", "-ifexists", "-interactive", "-json", "-line", "-list", "-markdown", "-memtrace",
                 "-nofollow", "-noinit", "-no-rowid-in-view", "-pcachetrace", "-quote", "-readonly", "-safe", "-stats",
                 "-table", "-tabs", "-version", "-vfstrace", "-zip", "-header", "-noheader", "-singlethread",
                 "-multithread", "-serialized", "-utf8", "-no-utf8", "-multiplex"}  # fmt: skip
# Every dot command sqlite3's shell has (3.41's `.help`, and the aliases and later ones; `.crlf`, and macOS's
# `.rekey`, `.hex-rekey` and `.text-rekey`: #911 review, round 6): a word names each command it is a prefix of, as
# shell.c matches them (`.rea` is `.read`, `.he` may be `.hex-rekey`). None of those four is one a run may use.
_SQLITE_DOTS = ("archive", "ar", "auth", "backup", "bail", "binary", "cd", "changes", "check", "clone", "connection",
                "crlf", "crnl", "databases", "dbconfig", "dbinfo", "dbtotxt", "dump", "echo", "eqp", "excel", "exit",
                "expert", "explain", "filectrl", "fullschema", "headers", "help", "hex-rekey", "import", "imposter",
                "indexes", "indices", "intck", "iotrace", "limit", "lint", "load", "log", "mode", "nonce", "nullvalue",
                "once", "open", "output", "parameter", "print", "progress", "prompt", "quit", "read", "recover",
                "rekey", "restore", "save", "scanstats", "schema", "selftest", "separator", "session", "sha3sum",
                "shell", "show", "stats", "system", "tables", "testcase", "testctrl", "text-rekey", "timeout", "timer",
                "trace", "unmodule", "user", "version", "vfsinfo", "vfslist", "vfsname", "width", "www")  # fmt: skip
# The ones a run may use: they touch no file, or one the gate judges (_sqlite_dot). Any other (`.shell`, `.read`,
# `.load`, `.cd`, `.backup`, …), and an abbreviation that could be one, is refused (#911 review, round 3).
_SQLITE_HARMLESS = frozenset({"tables", "schema", "fullschema", "dump", "mode", "headers", "separator", "nullvalue",
                              "width", "indexes", "indices", "databases", "changes", "echo", "bail", "eqp", "explain",
                              "print", "timer", "show", "stats", "version", "help", "quit", "exit", "limit", "timeout",
                              "dbinfo", "binary", "parameter", "lint", "scanstats", "vfsinfo", "vfslist",
                              "vfsname"})  # fmt: skip
_SQLITE_FILES = frozenset({"import", "open", "once", "output", "archive", "ar"})
# A dot command's own options, with one dash (shell.c takes `-csv` and `--csv` alike, anywhere among the words):
# those that take a value, and the rest it knows. Another is refused.
_SQLITE_DOT_OPTIONS = {
    "import": ({"-skip", "-schema", "-colsep", "-rowsep"}, {"-ascii", "-csv", "-v"}),
    "open": (
        {"-maxsize"},
        {"-append", "-deserialize", "-hexdb", "-new", "-nofollow", "-readonly", "-zip", "-ifexists"},
    ),  # fmt: skip
    "once": (set(), {"-bom", "-plain"}),
    "output": (set(), {"-bom", "-plain"}),
}
# `.parameter`'s subcommands that only name parameters. `.parameter set NAME VALUE` runs VALUE as SQL: refused.
_SQLITE_PARAMETER = frozenset({"init", "list", "clear", "unset"})
# `.archive`'s options in shell.c's order (a long one is matched by its prefix, the first that fits), each with its
# letter and whether it takes a value.
_SQLITE_AR = (("create", "c", False), ("extract", "x", False), ("insert", "i", False), ("list", "t", False),
              ("remove", "r", False), ("update", "u", False), ("help", "h", False), ("file", "f", True),
              ("append", "a", True), ("directory", "C", True), ("dryrun", "n", False), ("glob", "g", False),
              ("verbose", "v", False))  # fmt: skip
# SQL functions and statements that touch files or run code (the shell's own: readfile, writefile, edit, fsdir,
# zipfile, sha3_query; SQLite's load_extension and fts3_tokenizer).
_SQLITE_READ_FUNCS = {"readfile": FILE, "fsdir": COVERS, "zipfile": FILE}
# Any function whose name ends in `_query` is refused too: sha3_query and sha1_query run the SQL in their string
# (#911 review, round 6, F2), and a later shell may add another.
_SQLITE_REFUSED_FUNCS = frozenset({"edit", "load_extension", "fts3_tokenizer", "sha3_query", "sha1_query", "eval"})
# C's isspace(), which shell.c and SQLite's tokenizer split at (str.isspace() takes U+00A0, U+2028, \x1c, …).
_SQLITE_SPACE = " \t\n\v\f\r"
# The table-valued ones: named anywhere but as `name('literal')` (`from fsdir where path='F'`), refused.
_SQLITE_TABLES = frozenset({"fsdir", "zipfile"})
# Text on stdin the shell may change before sqlite3 reads it (#911 review, round 4: B4, B5): an expansion anywhere
# (`$X`, `$(…)`, a backquote, shielded or not), or an escape echo or printf turns into other characters (`\056` is
# `.`). A `\n` is split at, so it stays.
_SQLITE_FILLED = re.compile("[$`\ue005\ue006]|\\\\(?!n)")


@dataclass
class SqliteCall:
    """What one sqlite3 command reads, writes and refuses (:func:`sqlite_call`)."""

    reads: list[tuple[str, str]] = field(default_factory=list)  # (path, FILE | COVERS), as written
    writes: list[str] = field(default_factory=list)  # files it writes: .output/.once, writefile, VACUUM INTO, …
    refused: bool = False  # something the gate can't check (see _deny text: kb_read_gate._deny_sqlite)
    stdin: bool = False  # it runs what its stdin holds (no SQL operand, not archive mode)
    no_stdin: bool = False  # it never reads its stdin: a SQL operand, or `-version`/`-help`, which exit first
    readonly: bool = False  # -readonly: the databases it opens aren't written
    text: str = ""  # all its SQL and dot commands, for the KB-name check


def _sqlite_options(args: list[str]) -> tuple[list[tuple[str, str | None]], list[str], list[str] | None]:
    """sqlite3's command line: one-dash and two-dash long options (``-cmd X``, ``--cmd X``), never bundled
    letters (``-cmd`` isn't ``-c -m -d``), the operands, and ``-A``'s words (``-Acf F x`` is ``.archive cf F x``:
    every word after it is the archive command's), or None without ``-A``."""
    opts: list[tuple[str, str | None]] = []
    plain: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "-" or not a.startswith("-"):
            plain.append(a)
            continue
        if a == "--":  # what follows is never an option
            plain += args[i:]
            break
        name = "-" + a.lstrip("-")
        if name.startswith("-A"):
            return opts, plain, ([name[2:]] if name[2:] else []) + args[i:]
        if name in _SQLITE_VALUES and i < len(args):
            opts.append((name, args[i]))
            i += 1
        elif name in _SQLITE_PAIRS:
            opts.append((name, None))
            i += 2
        else:
            opts.append((name, None))
    return opts, plain, None


def _sqlite_lines(text: str, fed: bool) -> list[list[str]] | None:
    """The lines sqlite3 may read from one piece of input, for each way the shell may write it. A here-document's
    text as it is. ``fed``: text an ``echo`` or ``printf`` pipes in, as that command line: echo's words after its
    flags (and zsh's ``-``), joined by spaces; printf's format, which may be any one of its words, or all of them; each
    with ``\\n`` a newline (zsh's echo, ``echo -e``, printf) and as written (bash's echo). Only ``\\n`` gets here: any
    other escape is refused first (:data:`_SQLITE_FILLED`). Each word is no line of its own (#911 review, round 6):
    ``echo "select 1;" "# x"`` is one line. None: a command line it can't split into words."""
    if not fed:
        outputs = [text]
    else:
        try:
            words = shlex.split(text)
        except ValueError:
            return None
        program, words = words[:1], words[1:]
        if program == ["printf"]:
            outputs = [*words, " ".join(words)]
        else:
            while words and re.fullmatch(r"-[neE]+", words[0]):
                words = words[1:]
            outputs = [" ".join(words), " ".join(words[1:] if words[:1] == ["-"] else words)]
        outputs = [form for output in outputs for form in (output.replace("\\n", "\n"), output)]
    return [output.split("\n") for output in dict.fromkeys(outputs)]


# shell.c's quickscan() state after a line, carried while SQL is pending: the quote or comment it waits to close
# ("" none, "*" a /* comment), whether it has seen anything but space and comments, whether it ends with `;`.
_SQLITE_START = ("", False, False)
# sqlite3_complete()'s state machine (complete.c): state × token (; space other EXPLAIN CREATE TEMP TRIGGER END),
# state 1 is a statement's end. Its keywords, as tokens.
_SQLITE_COMPLETE = ((1, 0, 2, 3, 4, 2, 2, 2), (1, 1, 2, 3, 4, 2, 2, 2), (1, 2, 2, 2, 2, 2, 2, 2),
                    (1, 3, 3, 2, 4, 2, 2, 2), (1, 4, 2, 2, 2, 4, 5, 2), (6, 5, 5, 5, 5, 5, 5, 5),
                    (6, 6, 5, 5, 5, 5, 5, 7), (1, 7, 5, 5, 5, 5, 5, 5))  # fmt: skip
_SQLITE_COMPLETE_WORDS = {"explain": 3, "create": 4, "temp": 5, "temporary": 5, "trigger": 6, "end": 7}


def _sqlite_scan(line: str, state: tuple[str, bool, bool]) -> tuple[str, bool, bool]:
    """shell.c's ``quickscan()``: the state (:data:`_SQLITE_START`) after ``line``, from ``state``."""
    wait, dark, semi = state
    i, n = 0, len(line)
    while i < n:
        c, i = line[i], i + 1
        if wait == "*":
            if c == "*" and line.startswith("/", i):
                wait, i = "", i + 1
        elif wait:
            if c == wait and wait != "]" and line.startswith(wait, i):
                i += 1  # a doubled quote
            elif c == wait:
                wait = ""
        elif c in _SQLITE_SPACE:
            continue
        elif c == "-" and line.startswith("-", i):
            break  # a comment, to the end of the line
        elif c == ";":
            semi = True
        elif c == "/" and line.startswith("*", i):
            wait, i = "*", i + 1
        elif c in "[`'\"":
            wait, dark, semi = "]" if c == "[" else c, True, False
        else:
            dark, semi = True, False
    return wait, dark, semi


def _sqlite_complete(sql: str) -> bool:
    """SQLite's ``sqlite3_complete()``: whether ``sql`` ends a statement, a ``;`` past any string, comment or CREATE
    TRIGGER body."""
    state, i, n = 0, 0, len(sql)
    while i < n:
        c = sql[i]
        if c == ";":
            token = 0
        elif c in " \r\t\n\f":
            token = 1
        elif c == "/" and sql.startswith("*", i + 1):
            i = sql.find("*/", i + 2) + 1
            if i == 0:
                return False
            token = 1
        elif c == "-" and sql.startswith("-", i + 1):
            i = sql.find("\n", i)
            if i < 0:
                return state == 1
            token = 1
        elif c in "[`'\"":
            i = sql.find("]" if c == "[" else c, i + 1)
            if i < 0:
                return False
            token = 2
        elif _sqlite_idchar(c):
            j = i
            while j < n and _sqlite_idchar(sql[j]):
                j += 1
            word = sql[i:j]
            token = _SQLITE_COMPLETE_WORDS.get(word.lower(), 2) if word.isascii() else 2
            i = j - 1
        else:
            token = 2
        state = _SQLITE_COMPLETE[state][token]
        i += 1
    return state == 1


def _sqlite_terminator(line: str) -> bool:
    """shell.c's ``line_is_command_terminator()``: a line that is only ``go`` or ``/``, space and comments aside."""
    rest = line.lstrip(_SQLITE_SPACE)
    if rest.startswith("/"):
        rest = rest[1:]
    elif rest[:1] in ("g", "G") and rest[1:2] in ("o", "O"):
        rest = rest[2:]
    else:
        return False
    return _sqlite_scan(rest, _SQLITE_START) == _SQLITE_START


def _sqlite_input(lines: list[str]) -> list[tuple[bool, str]]:
    """What sqlite3 makes of the lines it reads, as shell.c's ``process_input()`` does (#911 review, round 6): ``(True,
    line)`` a dot command, its ``.`` dropped; ``(False, sql)`` SQL it runs. A line starting with ``.`` is a dot command
    and one starting with ``#`` a comment only while no SQL is pending; any other line, those included, adds to the
    SQL, which runs once a line ends it with ``;`` (:func:`_sqlite_complete`) or a ``go`` or ``/`` line does. SQL
    left at the end, which sqlite3 may run, is judged too."""
    out: list[tuple[bool, str]] = []
    pending: str | None = None
    state = _SQLITE_START
    for line in lines:
        if not state[0] and _sqlite_terminator(line) and _sqlite_complete((pending or "") + ";"):
            line = ";"
        state = _sqlite_scan(line, state)
        if pending is None and not state[0] and not state[1]:
            state = _SQLITE_START  # only space and comments
            continue
        if pending is None and line[:1] in (".", "#"):
            if line[0] == ".":
                out.append((True, line[1:]))
            state = _SQLITE_START
            continue
        pending = line.lstrip(_SQLITE_SPACE) if pending is None else pending + "\n" + line
        if state[2] and not state[0] and _sqlite_complete(pending):
            out.append((False, pending))
            pending, state = None, _SQLITE_START
        elif not state[0] and not state[1]:
            pending, state = None, _SQLITE_START  # space and comments that closed
    if pending is not None:
        out.append((False, pending))
    return out


def _sqlite_idchar(c: str) -> bool:
    """A character SQLite's tokenizer takes in a name: an ASCII letter or digit, ``_``, ``$``, any non-ASCII one."""
    return (c.isascii() and (c.isalnum() or c in "_$")) or ord(c) > 127


def _sqlite_variable(sql: str, i: int) -> int:
    """Where a variable that starts at ``sql[i]`` (``$``, ``@``, ``#`` or ``:``) ends, as SQLite's tokenizer reads
    one: its name, each ``::`` in it, and after the name a ``(`` and everything up to a ``)`` or a space, quotes
    included (Tcl's ``$a(x)``, which SQLite takes after any of the four). ``i + 1``: none, the character is itself."""
    j, named, n = i + 1, False, len(sql)
    while j < n:
        if _sqlite_idchar(sql[j]):
            named, j = True, j + 1
        elif sql[j] == "(" and named:
            j += 1
            while j < n and sql[j] not in _SQLITE_SPACE and sql[j] != ")":
                j += 1
            return j + 1 if j < n and sql[j] == ")" else j
        elif sql[j] == ":" and sql.startswith("::", j):
            j += 2
        else:
            break
    return j if named else i + 1


def _sqlite_tokens(sql: str) -> list[tuple[str, str]]:
    """SQL as sqlite reads it, comments dropped: ``("str", v)`` a '…' string, ``("qid", v)`` a "…" name (a string
    where no column has it), ``("id", v)`` a bare, [bracketed] or `backquoted` name, ``("var", v)`` a parameter
    (:func:`_sqlite_variable`), ``("op", c)`` anything else.
    The gate's quoted words shield a quoted ``*``, ``$``, …: read as the characters they are (``/**/``), the values
    keep them."""
    out: list[tuple[str, str]] = []
    raw, sql = sql, sql.translate(_JQ_UNSHIELD)
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c in _SQLITE_SPACE:
            i += 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j + 1
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c in "'\"`[":
            close = "]" if c == "[" else c
            j, value = i + 1, []
            while j < n:
                if sql[j] == close:
                    if close != "]" and sql.startswith(close * 2, j):
                        value.append(close)
                        j += 2
                        continue
                    break
                value.append(raw[j])
                j += 1
            out.append(({"'": "str", '"': "qid"}.get(c, "id"), "".join(value)))
            i = j + 1
        elif c in "$@#:" and _sqlite_variable(sql, i) > i + 1:
            j = _sqlite_variable(sql, i)
            out.append(("var", raw[i:j]))  # `@x(')` is one token: its quote opens no string (#911 review, round 6)
            i = j
        elif _sqlite_idchar(c):
            j = i
            while j < n and _sqlite_idchar(sql[j]):
                j += 1
            out.append(("id", raw[i:j]))
            i = j
        else:
            out.append(("op", c))
            i += 1
    return out


def _sqlite_uri(name: str) -> tuple[str, bool]:
    """A database name as sqlite opens it: a ``file:`` URI's path, percent-decoded, its query and fragment dropped
    (``file:F?mode=ro``, ``file:///F``, ``file://localhost/F``), and whether it asks for read-only; any other name
    as it is (#911 review, round 4, N2)."""
    if not name.lower().startswith("file:"):
        return name, False
    raw, plain = name[5:], name[5:].translate(_JQ_UNSHIELD)  # the gate's quoted parse shields a quoted `?`
    cut = min((i for i in (plain.find("?"), plain.find("#")) if i >= 0), default=len(plain))
    path, query = raw[:cut], plain[cut + 1 :].partition("#")[0] if plain[cut : cut + 1] == "?" else ""
    if plain.startswith("//"):
        slash = plain.find("/", 2)
        path = path[slash:] if 0 <= slash < cut else ""
    readonly = any(part.lower() in ("mode=ro", "immutable=1") for part in query.split("&"))
    return urllib.parse.unquote(path), readonly


def _sqlite_database(name: str, out: SqliteCall, *, readonly: bool) -> None:
    """A database sqlite3 opens (its own, ATTACH's, ``.open``'s): read, and written unless it opens read-only, as
    opening one makes it (#911 review, round 4, N3: `sqlite3 ~/.zshenv "create table t(a)"`)."""
    path, ro = _sqlite_uri(name)
    if path in ("", ":memory:"):
        return
    out.reads.append((path, FILE))
    if not (readonly or ro):
        out.writes.append(path)


def _sqlite_sql(sql: str, out: SqliteCall) -> None:
    """The files SQL reads and writes: ``readfile``, ``fsdir``, ``zipfile`` and ``writefile`` with a path given as
    a string (whatever comments or quotes name the function: ``"readfile"/**/('F')``), ``ATTACH 'F'`` and
    ``VACUUM INTO 'F'`` (ATTACH's database is written too, unless read-only). ``fsdir``/``zipfile`` named any other
    way than that call (a table, ``USING``), a path SQL builds, and ``edit()``, ``load_extension()``,
    ``fts3_tokenizer()``, ``sha3_query()``, ``sha1_query()`` or any other ``…_query()`` (SQL in a string) or
    ``eval()``, are refused."""
    tokens = _sqlite_tokens(sql)

    def at(k: int) -> tuple[str, str]:
        return tokens[k] if k < len(tokens) else ("", "")

    def path(k: int) -> str | None:  # one string as a whole argument or statement operand, else None
        kind, value = at(k)
        after = at(k + 1)
        ends = after in (("op", ")"), ("op", ","), ("op", ";"), ("", "")) or after[1].lower() == "as"
        return value if kind in ("str", "qid") and ends else None

    for k, (kind, value) in enumerate(tokens):
        word = value.lower()
        called = at(k + 1) == ("op", "(") and at(k - 1)[1].lower() not in ("into", "table", "references")
        if word in _SQLITE_TABLES and kind != "op" and not called:
            out.refused = True  # `from fsdir where path='F'`, `using zipfile`: the path is a constraint (round 4, B2)
            continue
        if kind not in ("id", "qid") and word not in _SQLITE_TABLES:
            continue
        first = k == 0 or at(k - 1) == ("op", ";")
        if called:
            if word in _SQLITE_REFUSED_FUNCS or word.endswith("_query"):
                out.refused = True
            elif word in _SQLITE_READ_FUNCS or word == "writefile":
                found = path(k + 2)
                if found is None:
                    out.refused = True
                elif word == "writefile":
                    out.writes.append(found)
                else:
                    out.reads.append((found, _SQLITE_READ_FUNCS[word]))
                    if word == "fsdir" and at(k + 3) == ("op", ","):
                        out.refused = True  # fsdir(PATH, DIR) reads DIR/PATH
                    if word == "zipfile":
                        out.writes.append(found)  # a zipfile table writes the archive it's made on
        elif first and word == "attach":
            j = k + 2 if at(k + 1)[0] == "id" and at(k + 1)[1].lower() == "database" else k + 1
            found = path(j)
            if found is None:
                out.refused = True
            else:
                _sqlite_database(found, out, readonly=out.readonly)
        elif first and word == "vacuum":
            j = k + 1
            while at(j)[0] == "id" and at(j)[1].lower() != "into":
                j += 1
            if at(j)[0] == "id":
                found = path(j + 1)
                if found is None:
                    out.refused = True
                else:
                    out.writes.append(_sqlite_uri(found)[0])


def _sqlite_archive(words: list[str], db: str | None, out: SqliteCall) -> None:
    """``.archive`` (``-A``'s words): ``-c``/``-u``/``-i`` read each operand (every file below it), from ``-C
    DIR``'s folder when it has one, and write the archive (``-f F``/``-a F``, else the database); ``-t`` reads the
    archive. ``-x`` extracts files the gate can't place, and an option it doesn't know is refused."""
    letters: list[str] = []
    values: dict[str, list[str]] = {}
    operands: list[str] = []
    take: list[str] = []  # letters waiting for the words that follow (`.ar cf F`, `-c -f F`)
    by_letter = {letter: has for _name, letter, has in _SQLITE_AR}
    for j, word in enumerate(words):
        if take:
            values.setdefault(take.pop(0), []).append(word)
        elif word.startswith("--") and len(word) > 2:
            name, eq, value = word[2:].partition("=")
            match = next((o for o in _SQLITE_AR if o[0].startswith(name)), None)
            if match is None:
                out.refused = True
                return
            letters.append(match[1])
            if match[2]:
                (values.setdefault(match[1], []).append(value) if eq else take.append(match[1]))
        elif word.startswith("-") and len(word) > 1 or (j == 0 and not word.startswith("-")):
            bundle = word[1:] if word.startswith("-") else word
            for m, letter in enumerate(bundle):
                if letter not in by_letter:
                    out.refused = True
                    return
                letters.append(letter)
                if by_letter[letter]:
                    rest = bundle[m + 1 :]
                    if rest and word.startswith("-"):
                        values.setdefault(letter, []).append(rest)
                        break
                    take.append(letter)
        else:
            operands.append(word)
    if take or "x" in letters:
        out.refused = True  # a value missing, or an extract: where it writes isn't in the command
        return
    base = (values.get("C") or [""])[-1]
    archives = [*values.get("f", []), *values.get("a", [])] or ([db] if db else [])
    if any(letter in letters for letter in "cui"):
        # shell.c reads DIR + "/" + NAME (fsdir's base), so `-C D /x` is D//x, not /x (round 4, B3).
        out.reads += [(f"{base}/{o}" if base else o, COVERS) for o in operands or ["."]]
        out.writes += archives
    if "r" in letters:
        out.writes += archives
    out.reads += [(a, FILE) for a in archives]


def _sqlite_dot_words(line: str) -> list[str] | None:
    """A dot command's words as shell.c's ``do_meta_command`` splits them (#911 review, round 5), not as a shell
    would: a word is a '…' or "…" run, which ends at its closing quote (`'F'x` is ``F`` then ``x``), or a run of
    non-space characters taken as written (a quote or ``\\`` inside it is itself). shell.c decodes the escapes of a
    "…" word (``"\\057"`` is ``/``): one with a ``\\`` is None, refused, and so is a quote never closed."""
    words: list[str] = []
    h, n = 0, len(line)
    while True:
        while h < n and line[h] in _SQLITE_SPACE:
            h += 1
        if h >= n:
            return words
        if line[h] in "'\"":
            delim = line[h]
            end = line.find(delim, h + 1)
            if end < 0 or (delim == '"' and "\\" in line[h + 1 : end]):
                return None
            words.append(line[h + 1 : end])
            h = end + 1
        else:
            start = h
            while h < n and line[h] not in _SQLITE_SPACE:
                h += 1
            words.append(line[start:h])


def _sqlite_dot(line: str, out: SqliteCall, db: str | None) -> None:
    """One dot command: its name is every command it's a prefix of (shell.c's matching, case set aside), and
    each must be one a run may use (:data:`_SQLITE_HARMLESS`, :data:`_SQLITE_FILES`)."""
    words = _sqlite_dot_words(line)
    if words is None:
        out.refused = True
        return
    if not words:
        out.refused = True  # a lone `.`
        return
    word = words[0].lower()
    named = [d for d in _SQLITE_DOTS if d.startswith(word)]
    if not named or any(d not in _SQLITE_HARMLESS | _SQLITE_FILES for d in named):
        out.refused = True
        return
    rest = words[1:]
    for command in named:
        if command in ("archive", "ar"):
            _sqlite_archive(rest, db, out)
            continue
        if command == "parameter" and rest and rest[0] not in _SQLITE_PARAMETER:
            out.refused = True
            return
        if command not in _SQLITE_DOT_OPTIONS:
            continue
        takes, known = _SQLITE_DOT_OPTIONS[command]
        targets: list[str] = []
        flags: set[str] = set()
        i = 0
        while i < len(rest):
            word = rest[i]
            i += 1
            if not word.startswith("-") or word == "-":
                targets.append(word)
                continue
            option = word[1:] if word.startswith("--") else word
            if option not in takes and option not in known:
                out.refused = True  # `.once -e`, `.once -x`: an editor or a spreadsheet; any option it doesn't know
                return
            flags.add(option)
            i += option in takes
        if command == "import":
            targets = targets[:1]  # then the table
        for target in targets:
            if target.startswith("|"):
                out.refused = True  # `.import |cmd`, `.output |cmd`: a shell command
            elif command in ("once", "output"):
                out.writes.append(target)
            elif command == "import":
                out.reads.append((target, FILE))
            else:  # `.open`: the connection is this one now, read-only only if `.open` says so
                out.readonly = "-readonly" in flags
                _sqlite_database(target, out, readonly=out.readonly)


def _sqlite_operand(text: str, out: SqliteCall, db: str | None) -> None:
    """An SQL operand or ``-cmd``'s value, as shell.c runs it: one starting with ``.`` is one dot command (its
    newlines are spaces), any other is SQL. One starting with what the shell fills in may be a dot command: refused,
    and so is SQL with a line starting with ``.`` (3.41 stops at it with a syntax error; #1001 refused it first)."""
    if text.startswith("."):
        _sqlite_dot(text[1:].replace("\n", " "), out, db)
    elif text[:1] in ("$", "`") or re.search(r"\n[ \t]*\.", text):
        out.refused = True
    else:
        _sqlite_sql(text, out)
    out.text += "\n" + text


def _sqlite_expands(command: str) -> bool:
    """Whether an echo or printf command line has a character outside quotes that the shell expands into other
    words or a path: ``{`` (brace expansion), ``*``, ``?``, ``[`` (globs) or ``~`` (a home folder). Its words are then
    not what the gate reads (#911 review, round 7, B2)."""
    quote, i = "", 0
    while i < len(command):
        c = command[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            quote = "" if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c in "{*?[~":
            return True
        i += 1
    return False


def _sqlite_text(text: str, out: SqliteCall, db: str | None, *, fed: bool = False) -> None:
    """What sqlite3 reads on stdin (a here-document, a here-string, what echo or printf pipes in), each way the shell
    may write it (:func:`_sqlite_lines`), line by line as shell.c reads it (:func:`_sqlite_input`): its dot commands
    and its SQL. Text the shell or printf may change is refused before this (:data:`_SQLITE_FILLED`,
    :func:`sqlite_call`)."""
    variants = _sqlite_lines(text, fed)
    if variants is None:
        out.refused = True
    for lines in variants or []:
        for dot, chunk in _sqlite_input(lines):
            if dot:
                _sqlite_dot(chunk, out, db)
            else:
                _sqlite_sql(chunk, out)
    out.text += "\n" + text


def sqlite_call(args: list[str], stdin: Sequence[str] | None = ()) -> SqliteCall:
    """What ``sqlite3 args`` reads and writes, and whether it does anything the gate can't check (#911 review,
    round 3: an allowlist, since sqlite3's shell has too many ways to read a file or run a command to list them).
    Its database; ``-A``'s archive command; each SQL operand, or with none, what it reads on stdin (``stdin``: the
    here-documents, here-strings or echoed text the shell hands it; text from another command, marked
    :data:`scout.kb.program_reads.PIPED`, is unseen and refused); ``-cmd``'s values; ``-init`` (a script the gate
    can't read: refused). Round 4: a database it opens is written unless ``-readonly`` (or a ``mode=ro`` URI), and
    stdin text with an expansion or an escape anywhere, or a printf format, is refused. ``stdin`` None: the command
    line alone (:func:`copy_writes`)."""
    from scout.kb.program_reads import PIPED

    opts, plain, archive = _sqlite_options(args)
    db = plain[0] if plain else None
    out = SqliteCall()
    out.readonly = any(name == "-readonly" for name, _ in opts)
    if db is not None:
        _sqlite_database(db, out, readonly=out.readonly)
    if _values(opts, "-init") or any(o not in _SQLITE_VALUES | _SQLITE_PAIRS | _SQLITE_FLAGS for o, _ in opts):
        out.refused = True
    for command in _values(opts, "-cmd"):
        _sqlite_operand(command, out, db)
    if archive is not None:
        _sqlite_archive(archive, db, out)
        return out
    for operand in plain[1:]:
        _sqlite_operand(operand, out, db)
    out.no_stdin = bool(plain[1:]) or any(name in ("-version", "-help") for name, _ in opts)
    if out.no_stdin or stdin is None:
        return out
    out.stdin = True
    if not stdin:
        # No text the gate found for it (a group's or a subshell's here-document, an earlier `exec 0<F`): unseen.
        out.refused = True
    seen = SqliteCall()
    seen.readonly = out.readonly
    for text in stdin:
        printf = re.match(r"\s*printf\s", text) is not None
        fed = re.match(r"\s*(?:echo|printf)\s", text) is not None
        if text.startswith(PIPED) or _SQLITE_FILLED.search(text) or (printf and "%" in text):
            out.refused = True  # unseen, or text the shell or printf may change (`%s%s` of `.` and `shell …`)
            continue
        if fed and _sqlite_expands(text):
            out.refused = True  # `echo {.shell,} …` writes `.shell …` (round 7, B2)
            continue
        _sqlite_text(text, seen, db, fed=fed)
    # A write in what stdin holds is nowhere the write gate looks (it reads the command line).
    out.refused = out.refused or seen.refused or bool(seen.writes)
    out.reads += seen.reads
    out.text += seen.text
    return out


def _sqlite(args: list[str], stdin: Sequence[str]) -> OtherReads:
    """sqlite3 (:func:`sqlite_call`): what it reads, as judged reads (each string path SQL spells, exactly as
    written); and any other KB name in its text, which the gate denies (``unaccounted``)."""
    call = sqlite_call(args, stdin)
    # Its writes go to the write gate (copy_writes), never to the edit rule (OtherReads.writes): a database it opens
    # is a write, yet `.dump` of it prints every row (round 4).
    out = OtherReads(reads=list(dict.fromkeys(call.reads)))
    out.sqlite_refused = call.refused
    out.sqlite_stdin = call.stdin
    out.sqlite_no_stdin = call.no_stdin
    named = " ".join(w for w, _ in call.reads)
    kb = r"knowledge[-_]base|action-items/context"
    out.unaccounted = bool(re.search(kb, call.text)) and not re.search(kb, named)
    return out


def _sqlite_writes(args: list[str]) -> CopyWrites | None:
    """Where sqlite3's command line writes (:func:`sqlite_call`): its database and ATTACH's (unless read-only),
    ``.output F``/``.once F``, ``writefile('F', …)``, ``VACUUM INTO 'F'``, an archive it makes."""
    # As sqlite3 writes them: a quoted `*?[{~` the gate marked (_JQ_UNSHIELD) is that character (round 7, nit).
    writes = [w.translate(_JQ_UNSHIELD) for w in sqlite_call(args, None).writes]
    return CopyWrites(files=writes) if writes else None


# ----- aa, hdiutil ---------------------------------------------------------------------------------------------


_AA_READS = ("archive", "append", "manifest", "verify", "check-and-fix")
# Options that read a file whatever the verb: keys, passwords, path lists, a manifest (`aa -h`).
_AA_FILES = ("-i", "-password", "-key", "-recipient-priv", "-recipient-pub", "-sign-priv", "-sign-pub",
             "-include-path-list", "-exclude-path-list", "-imanifest")  # fmt: skip


def _aa(args: list[str]) -> OtherReads | None:
    """macOS's Apple Archive tool: ``aa archive|append|manifest -d DIR`` (or ``-D DIR``, the folder and subfolder in
    one) reads every file below it (``-subdir`` only narrows ``-d``, so all of ``-d`` is judged), and without
    ``-d``/``-D`` the folder it runs in; so do ``verify`` and ``check-and-fix``; ``patch`` reads its ``-src``
    folder. Every verb reads ``-i FILE`` and the key, password, path-list and manifest files it's given
    (:data:`_AA_FILES`). Its verbs and options are case-sensitive (#911 review, round 2: measured). The verb and
    its folders are raw_read's reading (its first word that is no option or option's value: `aa -v archive -d .`),
    and an option `aa -h` doesn't list may take a value the gate can't tell, so it reads the folder it runs in too."""
    from scout.kb.raw_read import _aa as aa_call

    if not args:
        return None
    verb, folders, _archive, unknown = aa_call(args)
    reads = [(v, FILE) for o in _AA_FILES for v in _aa_values(args, o)]
    if verb == "patch":  # `aa patch -src DIR -dst DIR -i P`: every file of the source folder (#911 review, round 3)
        folders = _aa_values(args, "-src")
    if verb in _AA_READS or verb == "patch" or unknown:
        reads = [(f, COVERS) for f in folders or ["."]] + reads
    return OtherReads(reads=reads)


def _aa_values(args: list[str], option: str, *, fold: bool = False) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args[:-1]) if (a.lower() if fold else a) == option]


def _hdiutil(args: list[str]) -> OtherReads | None:
    """``hdiutil create -srcfolder DIR`` (``-srcdir`` the same) puts every file below DIR into the image it writes;
    ``makehybrid`` puts in its source operand, so every word that isn't an option or ``-o``'s value counts (a volume
    name read as a path is only a name). hdiutil reads its verbs and options in any letter case (#911 review,
    round 2: measured). ``-srcdevice`` reads a device the gate can't judge."""
    if not args or args[0].lower() not in ("create", "makehybrid"):
        return None
    rest = args[1:]
    out = OtherReads(reads=[(v, COVERS) for o in ("-srcfolder", "-srcdir") for v in _aa_values(rest, o, fold=True)])
    if args[0].lower() == "makehybrid":
        out.reads += [
            (a, COVERS) for i, a in enumerate(rest) if not a.startswith("-") and (i == 0 or rest[i - 1].lower() != "-o")
        ]
    out.built = any(a.lower() == "-srcdevice" for a in rest)
    return out


# ----- jq ---------------------------------------------------------------------------------------------------

_JQ_STRING = r'"(?:[^"\\\n]|\\.)*"'
# `import "p" as $d;`, `import "p" as m {search: "./lib"};`, `include "p";`: the path, and what is left to the `;`.
_JQ_IMPORT = re.compile(rf"\b(?:import|include)\s+({_JQ_STRING})([^;]*);")
_JQ_LITERAL = re.compile(_JQ_STRING)
_JQ_STDIN = ("/dev/stdin", "/dev/fd/0", "/proc/self/fd/0")
# Where jq looks for a relative module besides its -L folders and an import's own `search`: the folder it runs in,
# and its default list (`~/.jq`, `$ORIGIN/../lib/jq`, `$ORIGIN/lib`; some builds place `$ORIGIN` at that folder).
_JQ_DEFAULT_FOLDERS = ("", "lib", "lib/jq", "../lib/jq", "~/.jq")


def _jq_string(literal: str) -> str | None:
    try:
        value = json.loads(literal)
    except ValueError:
        return None
    return value if isinstance(value, str) else None


def _jq(args: list[str], stdin: list[str] | None) -> OtherReads:
    """jq reads more than its operands: ``--slurpfile``/``--rawfile``/``--argfile NAME FILE`` read FILE, and its
    program's ``import "p" as $d;`` reads ``p.json`` and ``import "p" as m;`` / ``include "p";`` read ``p.jq`` or
    ``p/p.jq``, each looked for in the folder jq runs in, its default folders, every ``-L``/``--library-path``
    folder and the import's own ``{search: …}``. The program is the first operand, or ``-f FILE``: its text is
    ``stdin`` when FILE is stdin and the caller has it, else it isn't in the command, and it may import anything
    below its ``-L`` folders."""
    out = OtherReads()
    libs: list[str] = []
    files: list[str] = []
    plain: list[str] = []
    i, options = 0, True
    while i < len(args):
        a = args[i]
        value = args[i + 1] if i + 1 < len(args) else None
        if not options or not a.startswith("-") or a == "-":
            plain.append(a)
        elif a == "--":
            options = False
        elif a in ("-L", "--library-path", "-f", "--from-file", "--indent"):
            if value is not None and a in ("-L", "--library-path"):
                libs.append(value)
            elif value is not None and a in ("-f", "--from-file"):
                files.append(value)
            i += 1
        elif a.startswith(("--library-path=", "--from-file=")):
            (libs if a.startswith("--l") else files).append(a.split("=", 1)[1])
        elif a.startswith("-L"):
            libs.append(a[2:])
        elif a in ("--arg", "--argjson"):
            i += 2
        elif a in ("--slurpfile", "--rawfile", "--argfile"):
            if i + 2 < len(args):
                out.reads.append((args[i + 2], FILE))
            i += 2
        elif re.fullmatch(r"-[A-Za-z]*f", a):  # `-nf prog.jq`: the last letter of a cluster takes the file
            if value is not None:
                files.append(value)
            i += 1
        i += 1
    libs = [part for lib in libs for part in dict.fromkeys([lib, *lib.split(":")]) if part]
    programs: list[str] | None
    if files:
        seen = [f for f in files if f not in _JQ_STDIN]
        out.reads += [(f, FILE) for f in seen]
        programs = None if seen or not stdin else stdin
    else:
        programs = plain[:1]
    if programs is None or any("$__scout_" in program or "`" in program for program in programs):
        # A program the command doesn't hold (a file, a substitution): what it imports is unknown, and may be
        # anything below a folder it looks in.
        out.built = True
        out.reads += [(lib, COVERS) for lib in libs]
        return out
    for program in programs:
        # Matched on the text as jq reads it (a shielded `{` is a `{`, a comment is gone), the strings taken from
        # the words as given, so a `$` the shell fills in stays live. Both are the same length.
        text = _jq_blank_comments(program)
        as_read = _jq_blank_comments(program.translate(_JQ_UNSHIELD))
        for m in _JQ_IMPORT.finditer(as_read):
            path = _jq_string(text[m.start(1) : m.end(1)])
            if path is None:
                out.built = True
                continue
            meta = _jq_fold(text[m.start(2) : m.end(2)])
            found = [_jq_string(lit) for lit in _JQ_LITERAL.findall(meta)] if "search" in meta else []
            if None in found or not _jq_constant(_jq_fold(m[2])):
                # jq works the metadata out at run time: any string in it may still be a search folder.
                out.built = True
            search = [folder for folder in found if folder and folder != "search"]
            base = path.rstrip("/").rsplit("/", 1)[-1]
            names = [f"{path}.json", f"{path}.jq", f"{path}/{base}.jq", f"{path}/{base}.json"]
            for folder in dict.fromkeys([*_JQ_DEFAULT_FOLDERS, *libs, *search]):
                out.literal += [posixpath.join(folder, name) for name in names]
    out.home = True  # jq expands `~` and `~/` in its search folders itself
    return out


# live_run's shields (`*?[{~`, a literal `$`, backtick and backslash), read back as the characters jq sees.
_JQ_UNSHIELD = str.maketrans(dict(zip("\ue000\ue001\ue002\ue003\ue004\ue005\ue006\ue007", "*?[{~$`\\", strict=True)))


def _jq_blank_comments(program: str) -> str:
    """``program`` with each ``#`` comment (outside a string, to the end of its line) turned into spaces."""
    out = list(program)
    i, quoted = 0, False
    while i < len(out):
        c = out[i]
        if quoted and c == "\\":
            i += 2
            continue
        if c == '"':
            quoted = not quoted
        elif c == "#" and not quoted:
            while i < len(out) and out[i] != "\n":
                out[i] = " "
                i += 1
            continue
        i += 1
    return "".join(out)


def _jq_fold(rest: str) -> str:
    """An import's metadata with the string sums jq works out itself (``"./a" + "b"``, ``("./a")``) joined."""
    while True:
        folded = re.sub(rf"\(\s*({_JQ_STRING})\s*\)", r"\1", rest)
        folded = re.sub(
            rf"({_JQ_STRING})\s*\+\s*({_JQ_STRING})",
            lambda m: json.dumps((_jq_string(m[1]) or "") + (_jq_string(m[2]) or "")),
            folded,
        )
        if folded == rest:
            return rest
        rest = folded


def _jq_constant(rest: str) -> bool:
    """Whether an import's ``as NAME {…}`` holds only literals: strings, numbers, keys and brackets. jq works out
    a constant expression there, so anything else (once :func:`_jq_fold` has joined string sums) builds its
    search folders at run time."""
    rest = re.sub(r"^\s*as\s+[^\s{]+", "", _JQ_LITERAL.sub('""', rest))
    return re.fullmatch(r'[\s\w.\-\[\],:{}"]*', rest) is not None


# ----- what a copy or an extract writes --------------------------------------------------------------------


@dataclass(frozen=True)
class CopyProgram:
    """One row of :data:`COPY_PROGRAMS`: how a copy or extract program is read."""

    kind: str  # the parse both its sources and its destinations come from (cp, tar, unzip, …)
    # Whether this module judges its sources (``other_reads``); else raw_read's archive readers judge what it reads
    # (an archive's members), and only its destinations are this module's (``copy_writes``).
    sources: bool
    # Its options whose value is a command it runs (``copy_commands``): ``"-e"``, the value whole; ``"-o=KEY"``, a
    # value ``KEY=cmd`` or ``KEY cmd`` (the key in any letter case), its ``cmd``.
    commands: tuple[str, ...] = ()


# What tar's options run: a compressor, a program each member is piped to, a checkpoint's `exec=` action, a
# script at each volume's end, the remote shell and rmt for a `host:archive`, and GNU tar's mtime command.
_TAR_COMMANDS = ("-I", "--use-compress-program", "--to-command", "--checkpoint-action=exec", "-F", "--info-script",
                 "--new-volume-script", "--rsh-command", "--rmt-command", "--set-mtime-command")  # fmt: skip
# ssh's options that run a command: `scp -o ProxyCommand=…` (and LocalCommand, KnownHostsCommand, `Match exec`).
_SSH_COMMANDS = ("-o=ProxyCommand", "-o=LocalCommand", "-o=KnownHostsCommand", "-o=Match exec")

# The copy and extract programs, for both gates: what each reads (``other_reads``, and raw_read's archive readers
# for the rows without ``sources``), where it writes (``copy_writes``, which scout.kb.live_run judges by the
# protected-write rules every write goes through) and the commands its options run (``copy_commands``, which both
# judge as commands of their own). A program added here is judged every way.
COPY_PROGRAMS: dict[str, CopyProgram] = {
    **{name: CopyProgram("cp", True) for name in ("cp", "gcp")},
    **{name: CopyProgram("install", True) for name in ("install", "ginstall")},
    "rsync": CopyProgram("rsync", True, ("-e", "--rsh", "--rsync-path")),
    "scp": CopyProgram("scp", True, ("-S", *_SSH_COMMANDS)),
    "ditto": CopyProgram("ditto", True),
    **{name: CopyProgram("tar", True, _TAR_COMMANDS) for name in ("tar", "gtar", "bsdtar")},
    "pax": CopyProgram("pax", True),
    "cpio": CopyProgram("cpio", True, ("--rsh-command",)),
    "bsdcpio": CopyProgram("cpio", False),
    "zip": CopyProgram("zip", True, ("-TT", "--unzip-command")),
    **{name: CopyProgram("split", True) for name in ("split", "gsplit")},  # --filter: other_reads' programs
    **{name: CopyProgram("csplit", True) for name in ("csplit", "gcsplit")},
    "unzip": CopyProgram("unzip", False),
    **{name: CopyProgram("7z", False) for name in ("7z", "7za", "7zz", "7zr")},
}


@dataclass
class CopyWrites:
    """Where one copy or extract command writes."""

    files: list[str] = field(default_factory=list)  # a target file, or a source's name inside a target folder
    # Folders it may write anywhere below (an extract's folder, ditto's target, a recursive copy's landing place):
    # one that is, or holds, a protected path is a protected write. "." is the folder the command runs in.
    trees: list[str] = field(default_factory=list)
    # Names it writes files that start with (split's PREFIX makes PREFIXaa, PREFIXab…): a protected name it could
    # complete in that folder is a protected write. "x" in the folder it runs in, by default.
    stems: list[str] = field(default_factory=list)
    # Sources it removes once they are copied (zip -m, rsync --remove-source-files, 7z -sdel, tar --remove-files):
    # judged as rm's operands are.
    removed: list[str] = field(default_factory=list)
    # The trees whose folder links the program writes through (``ditto -x`` with ``S/d -> ~/.claude`` in place
    # writes ``~/.claude/x`` for a member ``d/x``: review of #842, F7): judged by what those links resolve to.
    follows: list[str] = field(default_factory=list)


# What an extract that may write any path at all stands for (tar -P, bsdcpio --insecure, unzip -:, 7z -spf).
EVERYWHERE = "/"

# The options a program reads from the environment before its command line's (Info-ZIP's unzip and zip, GNU tar):
# judged as options on the command line (review of #842, F6).
ENV_OPTIONS: dict[str, tuple[str, ...]] = {
    "unzip": ("UNZIP", "UNZIPOPT"),
    "zip": ("ZIPOPT", "ZIP"),
    "tar": ("TAR_OPTIONS",),
}
# Where rsync keeps a partial file when no --partial-dir says.
ENV_PARTIAL_DIR = "RSYNC_PARTIAL_DIR"
# Every variable a copy or extract program takes an option from that this module reads. (RSYNC_RSH is live_run's
# _other_programs'. SIMPLE_BACKUP_SUFFIX is not read: a backup with no suffix given is denied whatever it holds,
# see _backups.)
ENV_NAMES = frozenset({n for names in ENV_OPTIONS.values() for n in names} | {ENV_PARTIAL_DIR})
Env = Mapping[str, list[str]]  # a variable's name -> each value it may hold
# An option word as unzip, zip and tar split a variable into them: no quoting, no variable, no pattern.
_ENV_WORD = re.compile(r"[A-Za-z0-9_./~+=:,@%^-]+")
# More values than this are not read one by one.
_MAX_ENV_VARIANTS = 32


def _unread(value: str) -> bool:
    """Whether a variable's value is one the gate can't read: set by a command (``$(…)``, ``read``) or from a
    variable it doesn't know."""
    return "$" in value or "`" in value


def _tar_new_style(args: list[str]) -> list[str]:
    """tar's ``args`` with an old-style bundle (``xvf a.tar``) spelled as the options it is (``-x -v -f a.tar``):
    GNU tar reads TAR_OPTIONS before them."""
    if not args or args[0].startswith("-"):
        return args
    rest = list(args[1:])
    out: list[str] = []
    for ch in args[0]:
        out.append("-" + ch)
        if ch in _TAR_LETTER_VALUES and rest:
            out.append(rest.pop(0))
    return [*out, *rest]


def _env_args(kind: str, args: list[str], env: Env) -> tuple[list[list[str]], bool]:
    """``args`` as the program reads them, with each value its option variables may hold put first (unzip and zip
    read the first of their two that is set: each is tried), and whether a value can't be read (quoted, built at
    run time, or too many of them): the call then writes anywhere."""
    variants: list[list[str]] = []
    unread = False
    for name in ENV_OPTIONS.get(kind, ()):
        for value in env.get(name, []):
            words = value.split()
            if not words:
                continue
            if _unread(value) or not all(_ENV_WORD.fullmatch(w) for w in words) or len(variants) >= _MAX_ENV_VARIANTS:
                unread = True
            else:
                variants.append([*words, *(_tar_new_style(args) if kind == "tar" else args)])
    return variants or [args], unread


# `[::1]:path`, `user@[fe80::1%en0]:path`: a bracketed host, which a `:` inside doesn't end.
_BRACKET_HOST = re.compile(r"(?:[^/:@\[\]]*@)?\[[^\]/]*\]:(.*)", re.S)
# scp's `scp://[user@]host[:port][/path]`.
_SCP_URI = re.compile(r"scp://[^/]*(?:/(.*))?", re.S)


def _remote(path: str) -> str:
    """A local spelling of an scp/rsync remote operand (``host:x`` is ``~/x`` on a host that may be this one), or
    ``path`` when it is local: a ``:`` before any ``/``. A bracketed host (``[::1]:x``) is a host too, and scp's
    ``scp://host/x`` is ``~/x`` (:func:`_remotes` also gives ``/x``: security review of #842, F9)."""
    if path.startswith("rsync://"):
        rest = path[len("rsync://") :].partition("/")[2]
        return "~/" + rest
    uri = _SCP_URI.fullmatch(path)
    if uri is not None:
        return "~/" + (uri[1] or "").lstrip("/")
    bracket = _BRACKET_HOST.fullmatch(path)
    if bracket is not None:
        rest = bracket[1]
    else:
        head, colon, rest = path.partition(":")
        if not colon or "/" in head or not head:
            return path
    return rest if rest.startswith(("/", "~")) else "~/" + rest


def _remotes(path: str) -> list[str]:
    """Every local spelling of a remote target: :func:`_remote`'s, and for ``scp://host/x``, whose path some scp
    builds read from the remote's home and others from its root, ``/x`` too."""
    local = _remote(path)
    if _SCP_URI.fullmatch(path) is not None:
        return [local, "/" + local.removeprefix("~/")]
    return [local]


def _inside(dest: str, source: str) -> str:
    return f"{dest.rstrip('/')}/{posixpath.basename(source.rstrip('/'))}"


def _contents(source: str) -> bool:
    """A source spelled to copy its contents, not itself (``dir/``, ``dir/.``): BSD cp -R, rsync and scp put
    what is inside it straight into the target."""
    return source.endswith("/") or source.endswith("/.") or source == "."


def _relative(kind: str, source: str) -> list[str]:
    """Where cp ``--parents`` or rsync ``-R`` puts ``source`` below the target: its whole path, less a leading
    ``/``, and for rsync also what follows a ``/./`` in it (upstream rsync cuts the path there; openrsync keeps the
    whole: review of #842, round 6)."""
    if kind == "rsync" and _remote(source) != source:
        source = _remote(source).removeprefix("~/")  # the path on the host, as given
    paths = [source]
    if kind == "rsync":
        paths += [source[k + 3 :] for k in range(len(source)) if source.startswith("/./", k)]
    return [posixpath.normpath(p).lstrip("/") or "." for p in paths]


# The options that give the suffix a backup adds to the name of each file it replaces.
_BACKUP_SUFFIX = {"cp": ("-S", "--suffix"), "install": ("-S", "--suffix", "-B"), "rsync": ("--suffix",),
                  "mv": ("-S", "--suffix"), "ln": ("-S", "--suffix")}  # fmt: skip


def _backups(kind: str, opts: list[tuple[str, str | None]]) -> tuple[list[str], bool]:
    """The suffixes ``kind``'s backups add to each file it replaces (``-b``/``--backup``; for GNU cp, install, mv
    and ln a suffix turns them on too; rsync's ``--backup-dir`` puts them below that folder), none when it makes
    none, and whether the environment may choose the suffix: GNU's SIMPLE_BACKUP_SUFFIX, when no suffix is given.
    ``--suffix=rc`` over ``~/.zsh`` renames it ``~/.zshrc`` (review of #842, round 6)."""
    if kind not in _BACKUP_SUFFIX:
        return [], False
    given = _values(opts, *_BACKUP_SUFFIX[kind])
    if kind == "rsync":  # with --backup-dir the backups go below that folder, which is judged as a tree
        on = _has(opts, "-b", "--backup") and not _has(opts, "--backup-dir")
        return (given or ["~"]) if on else [], False
    on = _has(opts, "-b", "--backup") or bool(given)
    return (given or ["~"]) if on else [], on and not given


def _backup_files(replaced: list[str], suffixes: list[str], from_env: bool) -> CopyWrites:
    """Each replaced file's backup; any name at all when the environment chooses the suffix or a suffix holds a
    ``/``."""
    out = CopyWrites(files=[f + s for f in replaced for s in suffixes])
    if from_env or any("/" in s for s in suffixes):
        out.trees.append(EVERYWHERE)
    return out


def _copy_writes(kind: str, args: list[str], env: Env) -> CopyWrites:
    """cp, install, rsync, scp: the target (``-t DIR`` or the last operand), and each source's name inside it, or
    its whole path with cp ``--parents`` and rsync ``-R``; the target itself with ``-T``; each replaced file's
    backup; and the sources ``rsync --remove-source-files`` removes."""
    takes = {"cp": _CP_VALUES, "install": _INSTALL_VALUES, "rsync": _RSYNC_VALUES, "scp": _SCP_VALUES}[kind]
    opts, plain = _getopt(args, takes, _LONGS.get(kind, frozenset()))
    out = CopyWrites()
    if kind == "install" and _has(opts, "-d", "--directory"):
        out.files += plain  # `install -d DIR…` makes each folder
        return out
    if kind == "rsync":
        if _has(opts, "--daemon"):
            out.trees.append(EVERYWHERE)  # its config's modules, pid file and log are never in the command
        out.files += _values(opts, "--log-file")
        for batch in _values(opts, "--write-batch", "--only-write-batch"):
            out.files += [batch, f"{batch}.sh"]  # the batch and the script that replays it
        partial = list(env.get(ENV_PARTIAL_DIR, []))  # as --partial-dir is, when the environment names it
        if any(_unread(d) for d in partial):
            out.trees.append(EVERYWHERE)  # a value the gate can't read (appended to, set by a command)
        out.trees += [*_values(opts, "--backup-dir", "--partial-dir"), *partial]
        out.files += map(_temp_file, _values(opts, "-T", "--temp-dir"))
    else:
        partial = []
    target = _values(opts, "-t", "--target-directory")
    if target:
        dests, sources = target, plain
    elif len(plain) >= 2:
        dests, sources = plain[-1:], plain[:-1]
    else:
        return out  # `rsync -r src` lists what it would copy
    dests = [local for d in dests for local in _remotes(d)] if kind in ("rsync", "scp") else dests
    # rsync's -R is --relative, not a recursive copy.
    recursive = kind != "install" and _recursive(opts, "ra" if kind == "rsync" else "rRa", ("--recursive", "--archive"))
    relative = kind == "cp" and _has(opts, "--parents")
    if kind == "rsync":  # the last of -R and --no-R counts
        for flag, _value in opts:
            if flag in ("-R", "--relative", "--no-relative", "--no-R"):
                relative = flag in ("-R", "--relative")
    whole = kind in ("cp", "install") and _has(opts, "-T", "--no-target-directory")  # the target is the copy
    suffixes, from_env = _backups(kind, opts)
    # A relative --backup-dir or --partial-dir is below the destination folder, not where rsync runs.
    below = [d for d in [*_values(opts, "--backup-dir", "--partial-dir"), *partial] if not d.startswith(("/", "~"))]
    for dest in dests:
        out.files.append(dest)
        if kind == "rsync":  # (and beside a file destination: `--backup-dir=.claude x ~/f` writes ~/.claude/f)
            parent = posixpath.dirname(dest.rstrip("/")) or "."
            out.trees += [f"{folder}/{d}" for d in below for folder in (dest.rstrip("/"), parent)]
            if _has(opts, "--files-from"):  # the names it lists, which the command doesn't show, land below
                out.trees.append(dest)
        if whole:
            landed = [dest]
        elif relative:
            landed = [f"{dest.rstrip('/')}/{path}" for s in sources for path in _relative(kind, s)]
        else:
            landed = [_inside(dest, s) for s in sources]
        if recursive:  # the copied folder's files land below it
            out.trees += landed
            if not relative and any(_contents(s) for s in sources):
                out.trees.append(dest)
        else:
            out.files += landed
        if suffixes:
            backups = _backup_files([dest, *landed], suffixes, from_env)
            out.files += backups.files
            out.trees += backups.trees
    # live_run names these from the words as written; read from the parse, an abbreviation counts too
    # (openrsync takes `--remove-source`).
    if kind == "rsync" and _has(opts, "--remove-source-files", "--remove-sent-files"):
        out.removed += [local for s in sources for local in _remotes(s)]
    return out


# GNU mv's and ln's long options (gmv, gln): only their backups are read here.
_MOVE_LONGS = {
    "mv": frozenset({"--backup", "--context", "--debug", "--exchange", "--force", "--help", "--interactive",
                     "--no-clobber", "--no-copy", "--no-target-directory", "--strip-trailing-slashes", "--suffix",
                     "--target-directory", "--update", "--verbose", "--version"}),
    "ln": frozenset({"--backup", "--directory", "--force", "--help", "--interactive", "--logical",
                     "--no-dereference", "--no-target-directory", "--physical", "--relative", "--suffix",
                     "--symbolic", "--target-directory", "--verbose", "--version"}),
}  # fmt: skip


def backup_writes(name: str, args: list[str]) -> CopyWrites:
    """The backups GNU mv or ln makes of each file it replaces (the target, and each source's name inside it),
    under the suffix it adds: ``gmv -S rc x ~/.zsh`` renames ``~/.zsh`` to ``~/.zshrc`` (review of #842, round 6).
    cp's, install's and rsync's are :func:`copy_writes`'."""
    if name not in _MOVE_LONGS:
        return CopyWrites()
    opts, plain = _getopt(args, {"-S", "--suffix", "-t", "--target-directory"}, _MOVE_LONGS[name])
    suffixes, from_env = _backups(name, opts)
    target = _values(opts, "-t", "--target-directory")
    if target:
        dests, sources = target, plain
    elif len(plain) >= 2:
        dests, sources = plain[-1:], plain[:-1]
    else:
        dests, sources = ["."], plain  # `ln -s x` links in the folder it runs in
    if not suffixes:
        return CopyWrites()
    return _backup_files([*dests, *(_inside(d, s) for d in dests for s in sources)], suffixes, from_env)


def _tar_writes(args: list[str]) -> CopyWrites:
    """tar, gtar, bsdtar: an extract writes below each ``-C`` folder (else where it runs), the archive written by
    ``c``/``r``/``u`` (and its backup, with GNU's ``--backup``), and an incremental snapshot file. ``-P`` (or
    bsdtar's ``--insecure``) extracts any path. GNU's ``--remove-files`` removes what it archived."""
    events = _tar_events(args)
    opts = [(f, v) for f, v in events if f is not None]
    out = CopyWrites(files=_values(opts, "-g", "--listed-incremental", "--index-file", "--volno-file"))
    archive = [a for a in _values(opts, "-f", "--file") if a != "-"]
    if _has(opts, "-c", "-r", "-u", "-A", "--create", "--append", "--update", "--catenate", "--concatenate",
            "--delete"):  # fmt: skip
        out.files += archive
        if _has(opts, "--backup", "--suffix"):  # GNU tar renames the archive it replaces, as cp -b does
            given = _values(opts, "--suffix")
            backups = _backup_files(archive, given or ["~"], not given)
            out.files += backups.files
            out.trees += backups.trees
        if _has(opts, "--remove-files"):
            read = _tar(args)
            lists = _values(opts, "-T", "--files-from")
            out.removed += [word for word, _how in read.reads if word not in lists]
            if read.built or read.stdin_list:  # the names are in a list file, or on stdin
                out.trees.append(EVERYWHERE)
        return out
    if not _has(opts, "-x", "--extract", "--get") or _has(opts, "-O", "--to-stdout", "--to-command"):
        return out
    # Each -C moves from the folder the one before it chose (`-C S -C ../home` is S/../home): every folder it
    # passes through is judged, since members may follow any of them.
    bases: list[str] = []
    for flag, value in opts:
        if flag in _TAR_DIRECTORY and value is not None:
            here = bases[-1] if bases else None
            bases.append(value if here is None or value.startswith(("/", "~")) else posixpath.join(here, value))
    bases = bases or ["."]
    out.trees += bases
    # GNU tar's --one-top-level=DIR extracts into DIR (below the -C folder when relative).
    for top in _values(opts, "--one-top-level"):
        out.trees += [top] if top.startswith(("/", "~")) else [posixpath.join(b, top) for b in bases]
    if _has(opts, "-P", "--absolute-names", "--absolute-paths", "--insecure"):
        out.trees.append(EVERYWHERE)
    return out


def _ditto_writes(args: list[str]) -> CopyWrites:
    """ditto SRC… DST copies each source's contents into DST, and ``-x`` extracts there: below DST. ``-c`` writes
    the archive DST. An extract follows the folder links already in DST (checked on macOS: a member ``d/x`` whose
    archive has no entry for ``d`` itself is written through ``DST/d -> elsewhere``, and through a chain of links);
    a copy stops at one ("Not a directory"), and neither writes through a link to a file."""
    opts, plain = _getopt(args, _DITTO_VALUES, _LONGS["ditto"])
    if len(plain) < 2 or plain[-1] == "-":
        return CopyWrites()
    boms = _values(opts, "--outBom", "--keepBinariesList")  # files it writes
    if _has(opts, "-c") and not _has(opts, "-x"):
        return CopyWrites(files=[*plain[-1:], *boms])
    return CopyWrites(files=boms, trees=plain[-1:], follows=plain[-1:] if _has(opts, "-x") else [])


def _pax_writes(args: list[str]) -> CopyWrites:
    """pax -rw FILE… DIR copies below DIR, -r extracts below where it runs, -w writes the archive ``-f``."""
    opts, plain = _getopt(args, _PAX_VALUES)
    reads, writes = _has(opts, "-r"), _has(opts, "-w")
    if reads and writes:
        return CopyWrites(trees=plain[-1:])
    if reads:
        return CopyWrites(trees=["."])
    return CopyWrites(files=[a for a in _values(opts, "-f") if a != "-"] if writes else [])


def _cpio_writes(args: list[str]) -> CopyWrites:
    """cpio -p DIR copies below DIR, -i extracts below where it runs (or ``-D DIR``), -o writes ``-O``/``-F``.
    bsdcpio's ``--insecure`` extracts any path."""
    opts, plain = _getopt(args, _CPIO_VALUES, _LONGS["cpio"])
    out = CopyWrites()
    if _has(opts, "-o", "--create"):
        out.files += [a for a in _values(opts, "-O", "-F", "--file") if a != "-"]
    elif _has(opts, "-p", "--pass-through"):
        out.trees += plain[:1]
    elif _has(opts, "-i", "--extract") and not _has(opts, "-t", "--list"):
        out.trees += _values(opts, "-D", "--directory") or ["."]
    if out.trees and _has(opts, "--insecure"):
        out.trees.append(EVERYWHERE)
    return out


# unzip's options that print or test an archive instead of extracting it.
_UNZIP_NO_WRITE = set("pcltvzZ")


def _unzip_writes(args: list[str]) -> CopyWrites:
    """unzip extracts below ``-d DIR`` (else where it runs), unless it lists, tests or prints (-l, -t, -p, …);
    ``-:`` lets members climb out with ``../``."""
    dests: list[str] = []
    letters = ""
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a.startswith("-") and len(a) > 1 and not a.startswith("--"):
            body = a[1:]
            at = body.find("d")
            if at < 0:
                letters += body
                continue
            letters += body[:at]
            if body[at + 1 :]:
                dests.append(body[at + 1 :])  # `-dDIR`
            elif i < len(args):
                dests.append(args[i])  # `-d DIR`, `-qd DIR`
                i += 1
    if set(letters) & _UNZIP_NO_WRITE:
        return CopyWrites()
    trees = dests or ["."]
    return CopyWrites(trees=[*trees, EVERYWHERE] if ":" in letters else trees)


_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _7z_words(args: list[str]) -> tuple[list[str], list[str]]:
    """``(switches, operands)`` as 7-Zip's CommandLineParser splits them: a word that starts with ``-`` is a
    switch until a ``--``, after which every word is an operand (``7z x a.7z -- -so`` extracts the member named
    ``-so``). A switch's value is glued to it (``-oDIR``); the next word is never one."""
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


def _7z_switch(flag: str, name: str) -> bool:
    """Whether ``flag`` is the switch ``name``, as 7-Zip matches it: by its start, ASCII letter case ignored
    (IsString1PrefixedByString2_NoCase_Ascii, so ``-O``, ``-SPF`` and ``-So`` are ``-o``, ``-spf`` and ``-so``:
    review of #842, F8). No other switch starts with ``o``, ``w`` or ``spf``."""
    return flag.translate(_ASCII_LOWER).startswith(name)


def _7z_writes(args: list[str]) -> CopyWrites:
    """7z x|e extracts below ``-oDIR`` (else where it runs), unless ``-so`` prints it; a|u|d|rn write the archive
    (its working folder ``-wDIR`` too). ``-spf`` keeps absolute paths; ``-sdel`` deletes what a|u archived.
    Switches and commands in any letter case. After ``--`` every word is a name, so ``-- -oDIR`` names no folder
    (review of #842, round 6)."""
    flags, plain = _7z_words(args)
    command = plain[0].translate(_ASCII_LOWER) if plain else ""
    if command in ("x", "e"):
        if any(f.translate(_ASCII_LOWER) == "-so" for f in flags):
            return CopyWrites()
        trees = [f[2:] for f in flags if _7z_switch(f, "-o") and len(f) > 2] or ["."]
        if any(_7z_switch(f, "-spf") for f in flags):
            trees.append(EVERYWHERE)
        return CopyWrites(trees=trees)
    if command in ("a", "u", "d", "rn"):
        out = CopyWrites(files=plain[1:2], trees=[f[2:] for f in flags if _7z_switch(f, "-w") and len(f) > 2])
        if command in ("a", "u") and any(_7z_switch(f, "-sdel") for f in flags):
            # -sdel deletes what it archived: the names given, else everything in the folder it runs in. A list
            # file (@FILE) or an include switch (-i!PATH) names files the gate doesn't read.
            out.removed += plain[2:] or ["."]
            if any(p.startswith("@") for p in plain[2:]) or any(_7z_switch(f, "-i") for f in flags):
                out.trees.append(EVERYWHERE)
        return out
    return CopyWrites()


def _zip_writes(args: list[str]) -> CopyWrites:
    """zip ARCHIVE …: the archive (zip adds ``.zip`` to a name without a suffix), or ``--out``'s, and the log
    ``-lf``/``--logfile-path`` names. ``-m`` removes the files it archived."""
    opts, plain = _zip_parse(args)
    out = _values(opts, *_ZIP_OUT) or [a for a in plain[:1] if a != "-"]
    files = [*out, *(f"{a}.zip" for a in out if "." not in posixpath.basename(a))]
    files += _values(opts, "-lf", "--logfile-path")
    found = CopyWrites(files=[*files, *map(_temp_file, _values(opts, "-b", "--temp-path"))])
    if _has(opts, "-m", "--move"):
        read = _zip(args)
        found.removed += [word for word, _how in read.reads]
        if _has(opts, "-R", "--recurse-patterns"):
            found.removed.append(".")  # its operands are patterns, matched below the folder it runs in
        if read.stdin_list:
            found.trees.append(EVERYWHERE)  # the names are on its stdin
    return found


def _temp_file(folder: str) -> str:
    """The one file zip's ``-b`` or rsync's ``-T`` writes in its folder: a name the program makes up (``ziXXXXXX``,
    ``.NAME.XXXXXX``), so the folder is judged as a place one new file lands, not as a tree (``/tmp`` holding a
    repository's checkout doesn't make ``rsync -T /tmp`` a write into it)."""
    return posixpath.join(folder, ".tmpXXXXXX")


def _split_writes(kind: str, args: list[str]) -> CopyWrites:
    """split FILE [PREFIX] and csplit -f PREFIX write files named PREFIX and a suffix (``x``/``xx`` by default).
    GNU split's ``--filter`` hands each chunk to a command instead, which other_reads judges as one, its $FILE the
    prefix."""
    if kind == "split":
        opts, plain = _getopt(args, _SPLIT_VALUES, _LONGS["split"])
        out = CopyWrites(stems=plain[1:2] or ["x"])  # with --filter too: it is $FILE
        suffixes = _values(opts, "--additional-suffix")
    else:
        opts, _plain = _getopt(args, _CSPLIT_VALUES, _LONGS["csplit"])
        out = CopyWrites(stems=_values(opts, "-f", "--prefix")[-1:] or ["xx"])
        suffixes = _values(opts, "-b", "--suffix-format")
        # A format whose text, after the prefix's name, spells .git (`-f '' -b '.git%.0d'`): a .git pointer file.
        name = posixpath.basename(out.stems[0])
        if any((name + _PRINTF_CONVERSION.sub("", f)).casefold() == ".git" for f in suffixes):
            out.trees.append(EVERYWHERE)
    if any("/" in s for s in suffixes):
        out.trees.append(EVERYWHERE)  # a suffix with a `/` (csplit's -b '/x%d') puts the file anywhere
    return out


def copy_commands(name: str, args: list[str]) -> list[str]:
    """The commands ``name args`` runs through its options, for a :data:`COPY_PROGRAMS` program (its row's
    ``commands``), in the order given: rsync's ``-e 'ssh …'``, scp's ``-o ProxyCommand=…``, zip's ``-TT``, tar's
    ``-I`` (split's ``--filter`` is :func:`other_reads`' already). Each is a shell command of its own, judged as
    one, as awk's ``system()`` is."""
    program = COPY_PROGRAMS.get(name)
    if program is None or not program.commands:
        return []
    if program.kind == "zip":
        opts = _zip_parse(args)[0]  # `-TT cmd`, `-qTTcmd`, `--unzip-command[=]cmd`, each read as zip reads it
    elif program.kind == "tar":
        opts = [(f, v) for f, v in _tar_events(args) if f is not None]
    else:  # an abbreviated long option counts as the one it stands for (`--rsync-p=…`)
        opts, _plain = _getopt(args, _VALUES_OF[program.kind], _LONGS.get(program.kind, frozenset()))
    return _option_commands(opts, program.commands)


def _option_commands(opts: list[tuple[str, str | None]], specs: tuple[str, ...]) -> list[str]:
    """The values of ``opts`` that ``specs`` name as commands (a ``CopyProgram.commands`` row), in order. A keyed
    spec's key may be quoted (``-o '"ProxyCommand" cmd'``), and so may the command (``ProxyCommand="cmd"``)."""
    split = [spec.partition("=") for spec in specs]
    out: list[str] = []
    for flag, value in opts:
        if value is None:
            continue
        for option, keyed, key in split:
            if flag != option:
                continue
            if not keyed:
                out.append(value)
                break
            words = r"\s+".join(re.escape(w) for w in key.split())
            m = re.match(rf"\s*\"?{words}\"?\s*(?:=|\s)\s*(.*)", value, re.I | re.S)
            if m is not None:
                command = m[1].strip()
                quoted = len(command) > 1 and command[0] == command[-1] and command[0] in "\"'"
                out.append(command[1:-1] if quoted else command)
                break
    return out


# ssh's and sftp's options that take a value, their options that run a command on this machine (sftp's `-S`
# program and `-D` server; ssh's `-S` is a socket), and the files they write: ssh's `-E` log, and the known-hosts
# files `-o` names.
_SSH_VALUES = {"-B", "-b", "-c", "-D", "-E", "-e", "-F", "-I", "-i", "-J", "-L", "-l", "-m", "-O", "-o", "-P", "-p",
               "-Q", "-R", "-S", "-W", "-w"}  # fmt: skip
_SFTP_VALUES = {"-B", "-b", "-c", "-D", "-F", "-i", "-J", "-l", "-o", "-P", "-R", "-S", "-s", "-X"}
_SSH_PROGRAMS = {"ssh": _SSH_COMMANDS, "sftp": ("-S", "-D", *_SSH_COMMANDS)}
_KNOWN_HOSTS = re.compile(r"\s*\"?(?:User|Global)KnownHostsFile\"?\s*(?:=|\s)\s*(.*)", re.I | re.S)


def ssh_commands(name: str, args: list[str]) -> list[str]:
    """The commands ``ssh args`` or ``sftp args`` runs on this machine (``-o ProxyCommand=…`` and kin), in order."""
    specs = _SSH_PROGRAMS.get(name)
    if specs is None:
        return []
    opts, _plain = _getopt(args, _SSH_VALUES if name == "ssh" else _SFTP_VALUES)
    return _option_commands(opts, specs)


def ssh_writes(name: str, args: list[str]) -> list[str]:
    """The files ``ssh``, ``sftp`` or ``scp`` writes beside what it copies: ssh's ``-E`` log, and each
    known-hosts file an ``-o UserKnownHostsFile=…`` (or GlobalKnownHostsFile) names, where it adds a host."""
    takes = {"ssh": _SSH_VALUES, "sftp": _SFTP_VALUES, "scp": _SCP_VALUES}.get(name)
    if takes is None:
        return []
    opts, _plain = _getopt(args, takes)
    out = _values(opts, "-E") if name == "ssh" else []
    for value in _values(opts, "-o"):
        m = _KNOWN_HOSTS.match(value)
        if m is not None:
            out += [w.strip("\"'") for w in m[1].split()]
    return out


def copy_writes(name: str, args: list[str], *, guess: bool = False, env: Env | None = None) -> CopyWrites | None:
    """Where ``name args`` writes, and the sources it removes, for a :data:`COPY_PROGRAMS` program (else None).
    What it reads is :func:`other_reads`' (or raw_read's). ``--help`` or ``--version`` changes nothing: bsdcpio
    still copies. ``env`` holds the variables the call sets that a program takes options from (:data:`ENV_NAMES`),
    each with every value it may hold: they are read as the program reads them.
    An option the program doesn't have fails closed, unless ``name`` is only a ``guess`` at a command word the gate
    can't name (live_run judges it as each program it may be): its options are the unknown program's, and every
    operand is judged as a path on its own."""
    from scout.kb.raw_read import program_name

    if program_name(name) in ("sqlite3", "sqlite"):
        return _sqlite_writes(args)
    program = COPY_PROGRAMS.get(name)
    if program is None:
        return None
    env = env or {}
    variants, unread = _env_args(program.kind, args, env)
    out = CopyWrites()
    for one in variants:
        found = _copy_writes_of(program.kind, one, env)
        for mine, more in ((out.files, found.files), (out.trees, found.trees), (out.stems, found.stems),
                           (out.removed, found.removed), (out.follows, found.follows)):  # fmt: skip
            mine += more if len(variants) == 1 else [p for p in more if p not in mine]
        if not guess and _unknown_option(program.kind, one):
            unread = True
    if unread:
        out.trees.append(EVERYWHERE)
    return out


_VALUES_OF = {"cp": _CP_VALUES, "install": _INSTALL_VALUES, "rsync": _RSYNC_VALUES, "scp": _SCP_VALUES,
              "ditto": _DITTO_VALUES, "tar": _TAR_VALUES, "pax": _PAX_VALUES, "cpio": _CPIO_VALUES,
              "zip": _ZIP_VALUES, "split": _SPLIT_VALUES, "csplit": _CSPLIT_VALUES}  # fmt: skip


# zip -h2's letters, and the MS-DOS and Windows ones (-$, -!, -A, -S, -k); -Q is QDOS's only.
_ZIP_SHORTS = set("0123456789@$!ABbcCdDeEfFgGhHiIjJkKlLmMnNoOpPqrRsStTuUvVwWxXyzZ")
_UNZIP_SHORTS = set("ZpflcvtTuznojqdabBCDKLMNsUVWXY:^$2xPIO")
# 7z's switches, by what they start with (case ignored), and its commands.
_7Z_SWITCHES = ("-ai", "-an", "-ao", "-ax", "-bb", "-bd", "-bs", "-bt", "-i", "-m", "-o", "-p", "-r", "-sa", "-scc",
                "-scrc", "-scs", "-sdel", "-seml", "-sfx", "-si", "-slp", "-slt", "-sni", "-sns", "-snh", "-snl",
                "-so", "-spd", "-spe", "-spf", "-ssc", "-ssw", "-stl", "-stm", "-stx", "-t", "-u", "-v", "-w", "-x",
                "-y")  # fmt: skip


def _unknown_option(kind: str, args: list[str]) -> bool:
    """Whether ``args`` hold an option ``kind`` doesn't know (scout.kb.copy_options), one that could be more than
    one (:data:`AMBIGUOUS`), or a letter one implementation reads with a value and another without: the gate can't
    say where such a call writes (review of #842, round 4). Read from the parse, so a ``--`` that is an option's
    value (``--exclude --``) ends nothing."""
    if kind == "unzip":
        return any(
            a.startswith("--") or not set(a[1:]) <= _UNZIP_SHORTS
            for a in args
            if a.startswith("-") and len(a) > 1 and not a.startswith("-d")
        )
    if kind == "7z":
        switches = args[: args.index("--")] if "--" in args else args
        return any(
            not a.translate(_ASCII_LOWER).startswith(_7Z_SWITCHES) for a in switches if a.startswith("-") and len(a) > 1
        )
    if kind == "zip":
        for option, _given in _zip_parse(args)[0]:
            if option.startswith("--"):
                if option not in _LONGS["zip"]:
                    return True  # AMBIGUOUS, or no option of zip's
            elif option not in _ZIP_MULTI and option[1:] not in _ZIP_SHORTS:
                return True
        return False
    known = KNOWN.get(kind)
    if known is None:
        return False
    events = _tar_events(args) if kind == "tar" else _events(args, _VALUES_OF[kind], _LONGS.get(kind, frozenset()))
    for flag, _value in events:
        if flag is None:
            continue
        if flag.startswith("--"):
            if flag not in known.longs and flag not in _VALUES_OF[kind]:
                return True  # AMBIGUOUS, or no option of the program's
        elif flag[1:] in known.unclear or flag[1:] not in known.shorts + known.short_values:
            return True
    return False


def _copy_writes_of(kind: str, args: list[str], env: Env) -> CopyWrites:
    if kind in ("cp", "install", "rsync", "scp"):
        return _copy_writes(kind, args, env)
    if kind == "tar":
        return _tar_writes(args)
    if kind == "ditto":
        return _ditto_writes(args)
    if kind == "pax":
        return _pax_writes(args)
    if kind == "cpio":
        return _cpio_writes(args)
    if kind == "unzip":
        return _unzip_writes(args)
    if kind == "7z":
        return _7z_writes(args)
    if kind in ("split", "csplit"):
        return _split_writes(kind, args)
    return _zip_writes(args)


# ----- the table -------------------------------------------------------------------------------------------

_COPIES = {name for name, p in COPY_PROGRAMS.items() if p.kind in ("cp", "install", "rsync", "scp", "ditto")}
_TARS = {name for name, p in COPY_PROGRAMS.items() if p.kind == "tar"}
NAMES = ({name for name, p in COPY_PROGRAMS.items() if p.sources} | _COMPRESSORS
         | {"diff", "gdiff", "dd", "gdd", "source", ".", "sed", "gsed", "awk", "gawk", "mawk", "nawk", "perl",
            "look", "unzip", "jq", "aa", "hdiutil"})  # fmt: skip
# Programs that send a file over the network (scout.kb.network_reads judges them; scp and rsync are copies).
SENDERS = frozenset({"curl", "curlie", "wget", "wget2", "http", "https", "xh", "xhs", "sftp", "socat", "ncat", "nc",
                     "netcat", "gh"})  # fmt: skip
NAMES |= SENDERS
_MOVES = {"mv", "gmv", "ln", "gln", "link", "glink"}

# A scoutctl option that names a file scoutctl opens: `--file` and every `--<what>-file`.
_SCOUTCTL_FILE_OPTION = re.compile(r"--(?:[a-z][a-z0-9-]*-)?file")
# The options that read stdin for `-` (scout.cli's _read_text_arg). Every other one opens a file named `./-`.
_SCOUTCTL_STDIN_OPTIONS = {(("notify", "telegram"), "--body-file"), (("connectors", "custom"), "--file")}


def scoutctl_reads(args: Sequence[str]) -> list[str]:
    """The files a scoutctl call opens because an option names them (``args``: the words after scoutctl, or
    after ``python -m scout``): the value of every ``--file`` and ``--<what>-file``, as ``--file X`` or
    ``--file=X``, whatever the command.

    The gate trusts scoutctl as a reader (``scoutctl kb`` applies each note's label), but these options read a
    path raw and put its text somewhere: ``lab understanding set``, ``lab standing set`` and ``lab experiment
    plan --file`` and ``lab experiment finish --result-file|--means-file`` write it into a Lab page, ``lab
    experiment call --prompt-file`` sends it to a model, ``notify telegram --body-file`` sends it off the
    machine. So a run handing one a KB note reads that note raw, as ``cat`` would (review of #913). Every
    spelling counts: an option that takes a value swallows the next word even when it looks like an option,
    so ``--text --file`` may be text; reading it as a file only judges one more path. ``-`` is stdin, which the
    gate judges as a redirect or a pipe, only where scoutctl reads it so (``notify telegram --body-file - <<EOF``,
    ``connectors custom add --file -``); elsewhere it is the file ``./-`` (review of #976)."""
    words: list[str] = []
    i = 0
    while i < len(args):  # the command's words, for which options read stdin; `--vault` takes the next one
        if args[i] == "--vault":
            i += 2
            continue
        if not args[i].startswith("-"):
            words.append(args[i])
        i += 1
    command = tuple(words[:2])
    out: list[str] = []
    for i, word in enumerate(args):
        option, eq, value = word.partition("=")
        if not _SCOUTCTL_FILE_OPTION.fullmatch(option):
            continue
        if not eq:
            if i + 1 >= len(args):
                continue  # no value: Typer refuses it
            value = args[i + 1]
        if value == "-" and (command, option) in _SCOUTCTL_STDIN_OPTIONS:
            continue
        out.append(value)
    return out


_PERL_IN_PLACE = re.compile(r"-[aplnswT0-9]*i")  # -i, -pi, -pi.bak; not -Mlib or -I


def other_reads(name: str, args: list[str], stdin: Sequence[str] = ()) -> OtherReads | None:
    """What ``name args`` reads beyond its operands (see the module's docstring), or None for a command that
    reads nothing more. ``stdin``: the programs an interpreter would read there (its here-documents, a pipe's
    text), for one that takes its program from stdin (:mod:`scout.kb.program_reads`), and jq's ``-f /dev/stdin``.
    A copy program's commands (:func:`copy_commands`) are its programs, and see the data it copies on the way
    (``piped``)."""
    out = _other_reads(name, args, stdin)
    commands = copy_commands(name, args)
    if out is not None and commands:
        out.programs += commands
        out.piped = True
    return out


def _other_reads(name: str, args: list[str], stdin: Sequence[str] = ()) -> OtherReads | None:
    from scout.kb.program_reads import INTERPRETER
    from scout.kb.raw_read import program_name

    if name == "find":
        from scout.kb.network_reads import find_exec

        return find_exec(args)  # what it sends
    if re.fullmatch(r"(?:python|pypy)[0-9.]*", name):
        from scout.kb.network_reads import http_server

        served = http_server(args)
        if served is not None:
            return served  # `python3 -m http.server`: what it serves; another program is judged as one below
    if name in SENDERS:  # before the `--help` shortcut: a sender is judged by every word it is given
        from scout.kb.network_reads import network_reads

        return network_reads(name, args)
    # A copy or extract program is read whatever its options (bsdcpio copies with --help); another program
    # given --help or --version only prints.
    if name not in COPY_PROGRAMS and any(a in ("--help", "--version") for a in args):
        return None
    folded = program_name(name)  # `MV`, `Ln` and `PYTHON3` run them on a case-insensitive disk
    if folded in _MOVES:
        return _move(folded.removeprefix("g"), args)
    if folded in ("sqlite3", "sqlite"):
        return _sqlite(args, stdin)
    if INTERPRETER.fullmatch(folded):
        return _interpreter(folded, args, stdin)
    if name not in NAMES and not re.fullmatch(r"perl[0-9.]*", name):
        return None
    if name in _COPIES:
        return _copy(COPY_PROGRAMS[name].kind, args)
    if name in _TARS:
        return _tar(args)
    if name in _COMPRESSORS:
        return _compressor(args)
    if name == "zip":
        return _zip(args)
    if name == "unzip":  # unzip [-o…] ARCHIVE [FILES…] [-d DIR]: a link inside lands in DIR
        opts, plain = _getopt(args, {"-d", "-x", "-P"})
        dest = (_values(opts, "-d") or [""])[0]
        return OtherReads(reads=[(a, FILE) for a in plain[:1]], archives=[(a, dest) for a in plain[:1]])
    if name == "pax":
        return _pax(args)
    if name == "cpio":
        return _cpio(args)
    if name in ("split", "gsplit", "csplit", "gcsplit"):
        return _split(name.removeprefix("g"), args)
    if name in ("diff", "gdiff"):
        return _diff(args)
    if name == "aa":
        return _aa(args)
    if name == "hdiutil":
        return _hdiutil(args)
    if name in ("dd", "gdd"):
        files = [a[3:] for a in args if a.startswith("if=") and a[3:] not in ("", "-", "/dev/stdin")]
        return OtherReads(reads=[(f, FILE) for f in files]) if files else None
    if name == "look":  # look [-df] [-t c] STRING [FILE]: the string first
        _opts, plain = _getopt(args, {"-t", "--terminate"})
        return OtherReads(reads=[(f, FILE) for f in plain[1:2]])
    if name in ("source", "."):
        plain = [a for a in args if a != "--"]
        return OtherReads(reads=[(plain[0], FILE)]) if plain else None
    if name in ("sed", "gsed"):
        return _sed(args)
    if name in ("awk", "gawk", "mawk", "nawk"):
        return _awk(args)
    if name == "jq":
        return _jq(args, list(stdin))
    found = _with_stdin(name, args, stdin) or _perl(args)  # a program on stdin is judged as `perl -e`
    in_place = any(_PERL_IN_PLACE.match(a) for a in args if not a.startswith("--"))
    if found is not None and found.reads and in_place:
        found.operand_writes = True  # `perl -pi -e …`: it rewrites its operands, an edit when they're KB notes
    if found is not None:
        program = "\n".join([*stdin, *args])
        found.prints = (_PERL_PRINTS_IN_PLACE if in_place else _PERL_PRINTS).search(program) is not None
    return found
