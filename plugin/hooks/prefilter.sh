{ # Scout hook pre-filters: the shell stage of every tool hook in hooks.json. POSIX sh.
#
#   /bin/sh prefilter.sh <filter> <program> [args...]
#
# Lint it with `shellcheck -s sh` (CI does): a shell directive would have to come before the `{`.
#
# The whole file is one `{ ... }` group, opened on line 1 and closed on the last line, and it has no
# shebang (it is only ever run as `/bin/sh <path>`). The shell reads a group whole before running any of
# it, so a copy cut off anywhere (a partial write during a plugin update) is a syntax error that runs
# nothing. With a shebang first, a copy cut to that one line would be a comment-only script.
#
# THE VERDICT PROTOCOL. A syntax error exits 2, which is also a hook's "block"; an empty, comment-only,
# NUL-filled or no-op copy exits 0, which is "allow". So neither code can be trusted from this script.
# Every filter ends with `verdict <code>`, which exits 200 + <code>; the hooks.json entry trusts only an
# exit of 200 or more, and hands Claude Code <exit> - 200. Anything else means this copy did not do its
# job, and the entry starts the Python stage itself, as when the file is missing. A copy killed by a
# signal (128 + n) may have read the payload already, so for a gate a run's call is blocked instead.
#
# hooks.json calls this once per matching tool call. <filter> names one block of the `case` at the
# bottom; <program> [args...] is the Python stage (`.../engine/bin/scoutctl hook <name>`), which this
# script starts only when the filter cannot decide by itself. The tool call's JSON payload is on stdin.
#
# Why a shell stage at all: starting Python costs about 40 ms, and these hooks fire on every tool call
# of every Claude Code session on the machine. An owner's interactive session, and a scheduled run's
# harmless call, must leave here without starting it.
#
# What that makes this file: a security control. For a scheduled run, a call this script lets through
# is a call the Python gate never judges. So:
#   - Widening a pattern is safe (Python decides; it costs time). Narrowing one opens a hole.
#   - When the Python stage of a gate cannot run, a run's call is blocked (exit 2), never allowed.
#   - The hooks.json entry guards this script in turn (the verdict protocol above): a copy that is
#     missing, empty or broken is bypassed for the Python stage, and one that is killed blocks a run's
#     gated call. So a filter here ends only through `verdict`, and `verdict 0` only on purpose.
#   - A tool that fails (cat, grep, tr or cmp missing or erroring: any status but 0 or 1) means
#     "cannot decide": the call goes to Python, or, when the payload itself could not be read, a run's
#     call is blocked.
#   - tests/unit/test_hook_prefilter_differential.py pins the decisions against the inline commands
#     this file replaced. Change a pattern on purpose, and say so there.
#
# Rules for editing (tests/unit/test_relative_path_entries.py checks them):
#   - POSIX sh only: /bin/sh is dash on Linux and bash 3.2 in POSIX mode on macOS.
#   - The PATH filter below runs before any external command. Hooks run in any cwd (a cloned repo,
#     the vault), and a relative or empty PATH entry would let a planted grep, cat or tr run as the
#     user. Nothing is looked up in the working directory; no dirname (parameter expansion instead).
#     The filters' own tools come from /usr/bin or /bin first (see `tool`), so a PATH without them
#     (PATH=/opt/homebrew/bin) neither breaks the filter nor changes which grep decides.
#   - Hook codes, as `verdict` takes them: 0 allow or done, 2 block (PreToolUse), anything else is a
#     non-blocking error. Never `exit` or `exec` directly.

# >>> path-filter
# Keep only absolute PATH entries. A leading `~` becomes $HOME, as the shell's own PATH search reads
# it. An empty result falls back to the system dirs. `set -f` keeps glob characters literal.
sp=; oi=$IFS; IFS=:; set -f; for pe in $PATH; do case "$pe" in \~|\~/*) [ -z "$HOME" ] || pe="$HOME${pe#"~"}" ;; esac; case "$pe" in /*) sp="${sp:+$sp:}$pe" ;; esac; done; set +f; IFS=$oi; PATH="${sp:-/usr/bin:/bin}"; export PATH
# <<< path-filter

# Ends the filter with hook exit code $1, under the verdict protocol (see the top). A code above 55
# (the Python stage killed, say) is reported as 55: still neither "allow" nor "block".
verdict() {
    if [ "$1" -le 55 ]; then exit $((200 + $1)); fi
    exit 255
}

# A scheduled run, by #517's rule: SCOUT_MODE set, or SCOUT_READER set to anything but exactly `owner`.
is_run() {
    [ -n "$SCOUT_MODE" ] || { [ -n "${SCOUT_READER+set}" ] && [ "$SCOUT_READER" != owner ]; }
}

# Sets $d to the vault: SCOUT_DATA_DIR, else the nearest directory at or above this process's cwd
# that holds scout-config.yaml, else `/`. `${d%/*}` in place of dirname. Only for a payload that could
# not be read, or has no cwd: the Python hooks go by the payload's cwd (each_vault), which need not be this one.
find_vault() {
    d="$SCOUT_DATA_DIR"
    if [ -z "$d" ]; then
        d="$PWD"
        case "$d" in /*) ;; *) d=/ ;; esac
        while [ "$d" != / ] && [ ! -f "$d/scout-config.yaml" ]; do
            d="${d%/*}"
            d="${d:-/}"
        done
    fi
}

# Sets $n to the length of $1 in bytes, whatever the locale (in a UTF-8 one, ${#x} counts characters).
# LC_ALL is put back as it was, set or unset, so nothing started later sees a different locale.
bytes() {
    if [ -n "${LC_ALL+set}" ]; then
        ol=$LC_ALL
        LC_ALL=C
        n=${#1}
        LC_ALL=$ol
    else
        LC_ALL=C
        n=${#1}
        unset LC_ALL
    fi
}

# Adds one alternative to $re.
alt() { re="${re:+$re|}$1"; }

# Sets $re: the extended regex that sends a run's Bash call to Python. It is matched against the
# payload's `"command": "..."` value as JSON spells it, so a newline or tab in the command is the two
# characters `\n` or `\t` (hence `\\[nt]` beside the other word boundaries) and a double quote is `\"`.
# One block per concern. The order of alternatives does not matter to grep -q; it is kept as it was
# in the inline command so the differential test can compare the assembled string.
bash_pattern() {
    re=
    # Word boundaries. `word`: start of the command, or after a character that cannot be part of a
    # program name. `word_or_path` also refuses `/` on either side, so a path component is not the
    # program (and a launcher called by its full path is not matched by that group).
    word='(^|[^A-Za-z0-9_.-]|\\[nt])'
    word_or_path='(^|[^A-Za-z0-9_./-]|\\[nt])'

    # -- Run identity: any mention of the variables that say "this is a run" (#595).
    alt 'SCOUT_(MODE|READER)'

    # -- A glob that could expand to a KB path without spelling it (kno*, *-base, action-items/c*).
    alt '(kno|ledge|-base|_base)[^ ;&|]*[*?[]'
    alt '[*?[][^ ;&|/]*(ledge|-base|_base)'
    alt 'action-items/[^ ;&|/]*[*?[]'

    # -- `scoutctl kb` output fed onward as a list of paths: to xargs or a read loop, ...
    alt 'scoutctl kb .*(xargs|while |mapfile|readarray)'
    alt '(for [A-Za-z_][A-Za-z0-9_]* in |mapfile|readarray).*scoutctl kb '

    # -- Recursive reads, which reach the KB from any directory above it.
    alt "$word"'(rg|find|tree|du|ag|ack|ack-grep|fd|fdfind|ugrep|ug)([^A-Za-z0-9_./-]|$)'
    alt "$word"'[ef]?grep[^;&|]* (-[A-Za-z]*[rR]|--(dereference-)?recursive|-d *recurse|--directories=recurse)'
    # A run's bare grep is Claude Code's ugrep (its shell snapshot's function), which reads a folder it's given
    # without -r and turns -r on for -NUM, --depth, --index or a glob with a `/`: every grep goes to Python.
    alt "$word"'[ef]?grep([^A-Za-z0-9_./-]|$)'
    alt 'git[^;&|]* grep'

    # -- ... or `scoutctl kb` inside a command substitution.
    alt '(\$\(|`)[^;]*scoutctl kb '

    # -- Recursive ls.
    alt "$word"'ls[^;&|]* -[A-Za-z]*R'

    # -- Detaching from the run, or changing its environment through a launcher (#595).
    alt "$word_or_path"'(env|nohup|setsid|disown|launchctl|osascript|open|tmux|screen|script|at|batch|ssh|mosh|systemd-run)([^A-Za-z0-9_./-]|$)'
    alt '(^|[^&>|])&([^&>]|$)' # a lone & (not &&, >&, &>, |&)

    # -- Skipping or redirecting the commit hooks (#607).
    alt '--no-v'
    alt '--config-env'
    alt 'GIT_CONFIG'
    alt '[Hh][Oo][Oo][Kk][Ss][Pp][Aa][Tt][Hh]'
    alt 'commit-tree'
    alt 'update-ref'
    alt 'fast-import'
    alt 'filter-(branch|repo)'
    alt 'hash-object'
    alt '[Aa][Ll][Ii][Aa][Ss]\.'
    alt '[Ii][Nn][Cc][Ll][Uu][Dd][Ee]([Ii][Ff])?\.'
    alt '\.git/(hooks|config)'

    # -- Any output redirection (not >&): the target may be a protected path (#637).
    alt '>([^&]|$)'

    # -- Names of what decides which hooks run: agent settings, git config, launchd, shell profiles.
    alt '[Cc][Ll][Aa][Uu][Dd][Ee]'
    alt '[Gg][Ii][Tt][^;&|]*[Cc][Oo][Nn][Ff][Ii][Gg]'
    alt '[Ll][Aa][Uu][Nn][Cc][Hh][Aa][Gg][Ee][Nn][Tt][Ss]'
    alt '\.(zsh|bash|profile|mcp)'

    # -- Programs that write, move or delete files, fetch, or run an inline program (#637). A python's name may
    #    end in d, m, t or w (python3.13t, python3.7m, pythonw) and a build suffix (python3-intel64, as macOS
    #    installs it); python3-config too, which Python lets through with its own flags only (a copy of python
    #    under that name runs code); ipython runs modules too (`ipython -m zipfile -- -c …`).
    alt '(^|[^A-Za-z0-9_.-])g?(tee|rm|rmdir|unlink|trash|mv|cp|ln|install|rsync|split|csplit|touch|truncate|chmod|chown|chflags|shred|dd|sed|perl|curl|wget|tar|python[0-9.]*[dmtw]*[0-9.]*(-(intel64|arm64|dbg|config))?|pypy[0-9.]*(-(intel64|arm64|dbg|config))?|ipython[0-9.]*|node|nodejs|ruby|php|deno|bun)([^A-Za-z0-9_.-]|$)'

    # -- More protected paths: the user's git config, agent settings and plugin store, other agent CLIs.
    alt '\.[Gg][Ii][Tt][Cc][Oo][Nn][Ff][Ii][Gg]'
    alt '\.[Cc][Oo][Nn][Ff][Ii][Gg]/[Gg][Ii][Tt]'
    alt '\.[Cc][Ll][Aa][Uu][Dd][Ee]/([Ss][Ee][Tt][Tt][Ii][Nn][Gg][Ss]|[Pp][Ll][Uu][Gg][Ii][Nn][Ss])'
    alt '\.([Cc][Oo][Dd][Ee][Xx]|[Gg][Ee][Mm][Ii][Nn][Ii]|[Aa][Gg][Ee][Nn][Tt][Ss]|[Gg][Rr][Oo][Kk]|[Cc][Uu][Rr][Ss][Oo][Rr])([^A-Za-z0-9_-]|$)'

    # -- Scout's secrets.
    alt '[Ss][Cc][Oo][Uu][Tt]-[Ss][Ee][Cc][Rr][Ee][Tt][Ss]'
    alt 'SCOUT_SECRETS'
    # -- The owner's credential files (hook_paths.credential_paths), spelled from ~ (`cd; cat .ssh/id_rsa`).
    alt '\.([Ss][Ss][Hh]|[Aa][Ww][Ss]|[Gg][Nn][Uu][Pp][Gg]|[Nn][Ee][Tt][Rr][Cc]|[Dd][Oo][Cc][Kk][Ee][Rr]|[Kk][Uu][Bb][Ee]|[Gg][Ii][Tt]-[Cc][Rr][Ee][Dd][Ee][Nn][Tt][Ii][Aa][Ll][Ss])'
    alt '[Gg][Cc][Ll][Oo][Uu][Dd]' # ~/.config/gcloud (~/.config/git is sent above)
    alt '[Kk][Ee][Yy][Cc][Hh][Aa][Ii][Nn][Ss]' # ~/Library/Keychains (hook_paths.keychain_dirs)

    # -- The delegate inbox: .scout-inbox, an agents/ folder, and the inbox subcommands that write.
    alt '[Ss][Cc][Oo][Uu][Tt]-[Ii]'
    alt '[Aa][Gg][Ee][Nn][Tt][Ss]/'
    alt 'inbox([[:space:]]|\\[nt])+(pull|apply|revert|sync|review)'
    alt 'delegate([[:space:]]|\\[nt])+inbox'

    # -- A shell that runs a quoted program or its stdin, by a versioned name too (`bash5`, `zsh-5.9`).
    alt "$word"'((ba|z|da|k)?sh(-?[0-9][0-9.]*)?|eval|source)([^A-Za-z0-9_.-]|$)'

    # -- git forms that reach the hooks another way.
    alt 'cd [^;&|]*\.git'
    alt 'git[^;&|]* -c '
    alt 'git[^;&|]*(commit|am).*([^A-Za-z0-9_-]|\\[nt])-[A-Za-z]*n' # -n as --no-verify
    alt 'git +(\\")?\$'                                             # git "$var": the subcommand is hidden

    # -- A word the shell rewrites before the program sees it, so its text need not spell the path it
    #    becomes: `cat k*/a/a.md`, `cat ${K}-base/x.md`, `cat "$(printf …)"`, `less $HOME/Vault/kn*`,
    #    `cat kn{o,}wledge-base/a.md`. Quotes are not parsed here (a quote-aware scan in sh could be
    #    fooled into calling a glob quoted); each test below over-matches instead. In order: a `*`; a `?`
    #    that is not `$?`; a `[` that can open a bracket expression (not `[ ` or `[[ `, the test
    #    commands); a `$` that is not `$?`, `$#`, `$!` or `$$`; a backtick; a brace list or range; a
    #    leading `~`; an absolute path (it can name the vault, or a link into it, from anywhere).
    alt '\*'
    alt '(^|[^$])\?'
    alt '(^|[^[])\[[^ []'
    alt '\[\[[^ ]'
    # shellcheck disable=SC2016 # a literal $: the pattern is for grep, not the shell
    alt '\$([^?#!$]|$)'
    alt '`'
    alt '\{[^}]*(,|\.\.)'
    alt '(^|[^A-Za-z0-9_.}^@/~-]|\\[nt])~'
    alt '(^|[^A-Za-z0-9_.~-]|\\[nt])/'
    # -- A program that takes its paths from another program's output, and a change of directory into
    #    action-items/ (then `context/x.md` names a KB note without the KB's name in it).
    alt "$word"'(xargs|parallel)([^A-Za-z0-9_.-]|$)'
    alt '(cd|pushd|-C|--directory|--git-dir|--work-tree)[^;&|]*action-items'
    # -- Any `(`: zsh reads a group glued to a word as alternation, so `cat kn(o|)wledge-base/a.md` and
    #    `cat (a|b)(c|d)/x.md` name a note with no glob character in them.
    alt '\('
    # -- A git call that picks its repository or top itself: `git --git-dir=~/V/.git --work-tree=/tmp/w -C
    #    /tmp/w/a show HEAD:./context/x.md` reads a note from the vault's history without naming the KB.
    alt '--git-dir|--work-tree|GIT_DIR|GIT_WORK_TREE'
    #    And any git call at all: in a run git is judged by an allowlist of subcommands and options (Python's
    #    scout.kb.git_allow, review of #817, round 6), so every call goes to Python. `git` as a word or a
    #    path's last part (`/usr/bin/git`), and the dashed forms (`git-upload-pack`); not `.git/`, `digit`.
    git_word='(^|[^A-Za-z0-9_.-])git($|[^A-Za-z0-9_])'
    alt "$git_word"
    # -- HOME. The gates expand `~` and `$HOME` with the run's own HOME, so a command that points HOME
    #    elsewhere first (`HOME=x cmd`, `unset HOME`, `export HOME=…`) names files they never check.
    #    Every mention goes to Python, which denies a change and lets `HOME=$HOME` or a read through.
    #    A quoted or escaped name (`HO''ME=x`, `H\OME=x`) is matched below, once quotes are removed;
    #    arithmetic (`(( H$v = 1 ))`) and zsh's `${(P)v::=…}` are the `(` and `$` alternatives above.
    alt 'HOME'
    # -- A quote or backslash inside a word (`gr''ep`, `"gr"ep`, `g\rep`, `fi''nd`): the shell runs the word
    #    without them, so a program the rules above look for by name need not spell it. Python judges the word
    #    unquoted. A quote at a word's edge (`'grep'`, `\grep`) leaves the name whole for the rules above. In
    #    JSON a double quote is \" and a backslash \\ (so a \n or \t in the command does not count). The single
    #    quote is `[^ -&(-~]`, every printable ASCII character but it (the pattern itself holds no quote); a
    #    non-ASCII letter between two word characters matches too, and Python judges it.
    alt '[A-Za-z0-9_]([^ -&(-~]|\\"|\\\\)+[A-Za-z0-9_]'
    # -- A read that decompresses (zgrep and the like, zcat's kin, a grep with -z, -Z or --decompress): an
    #    archive's members are notes it reads that no file name shows.
    alt "$word"'((z|bz|xz|lz|lz4|zstd)[ef]?grep|(z|gz|bz|xz|lz|lz4|zstd)cat|(z|bz|xz)(less|more|diff|cmp))([^A-Za-z0-9_./-]|$)'
    alt "$word"'[ef]?grep[^;&|]* (-[A-Za-z]*[zZ]|--decompress)'
    # -- A program that reads an archive's members (unzip -p, bsdtar -xO, 7z e -so, cpio -i, ditto -x) or a
    #    file whole (gzip and kin). tar is the write rule's above.
    alt "$word"'(unzip|funzip|zipinfo|zipgrep|zip|bsdtar|gtar|7z|7za|7zz|7zr|ditto|cpio|bsdcpio|pax|gzip|gunzip|bzip2|bunzip2|xz|unxz|lzma|unlzma|zstd|unzstd|lz4|unlz4|brotli|lzip|lunzip|compress|uncompress|pigz|unpigz|pbzip2|lbzip2)([^A-Za-z0-9_./-]|$)'
    # -- A link maker the write rule doesn't name (link, GNU's gln and kin): a link into the KB is a later read.
    alt "$word"'(link|g(mv|cp|ln|link|install))([^A-Za-z0-9_./-]|$)'
    # -- A launcher that runs the word after it (xcrun, arch, gstdbuf, caffeinate): Python strips it.
    alt "$word_or_path"'(gstdbuf|xcrun|arch|caffeinate)([^A-Za-z0-9_./-]|$)'
    # -- A backslash-newline (JSON \\\n): zsh joins the words around it (`gr\<NL>ep`), so no rule above need
    #    match the program or path it spells. Python judges the joined command.
    alt '\\\\\\n'

    # -- A recursive copy, archive or compare from a folder that holds the KB, spelling no path that names
    #    it: `diff -rN . e`, `pax -w .`, `zip -qr - .`, `ditto . x`, `gzip -rc .`, macOS's own archivers
    #    (`xar -cf x.xar .`, `pkgbuild --root . …`, `productbuild --root . / x.pkg`, `pkgutil --flatten . x.pkg`,
    #    `hdiutil create -srcfolder . x.dmg`, `aa archive -o x.aar`) and `jar cf x.jar .`; and every sqlite3,
    #    whose dot commands and SQL read files and run commands no file name shows (#911 review, round 3).
    #    (cp, rsync, tar, find, sed, perl and dd are matched above; any other reader needs a KB name, a glob,
    #    a `$` or a cd.)
    alt "$word"'(pax|zip|cpio|ditto|scp|gzip|zstd|lz4|xar|pkgbuild|productbuild|pkgutil|hdiutil|aa|jar|zipsplit|zipcloak|sqlite3?)([^A-Za-z0-9_.-]|$)'
    alt "$word"'g?diff[^;&|]* (-[A-Za-z]*r|--recursive)'

    # -- Where the shell looks for a program: PATH, zsh's `path`, and the table `hash`, `rehash` or
    #    `commands[…]` fill. After a change a bare word may run a file of the run's own, so Python judges
    #    each command word (`PATH=tmp evil.sh`, `path=tmp; x`, `hash ls=tmp/evil; ls`). And zsh's
    #    `emulate … -c 'code'`, which runs its code as `eval` does, and `enable -a`/`-f` (aliases turned
    #    back on, builtins loaded from a file), which the gate refuses as `hash -d` is. PATH may follow a JSON \n or \t
    #    (`ls\nPATH=tmp\nls`), and `commands` be set whole (`commands=(…)`, `set -A commands …`). bash's
    #    tables are BASH_CMDS and BASH_ALIASES.
    #    A value read as arithmetic sets PATH too (`x=PA''TH=1; let x`): an `=` beside a builtin that
    #    reads a number, or a numeric test (`[[ 1 -eq x ]]`).
    alt '(^|[^A-Za-z0-9_]|\\[nt])PATH([^A-Za-z0-9_]|$)'
    alt "$word_or_path"'path([^A-Za-z0-9_./-]|$)'
    alt "$word"'(hash|rehash|emulate|enable)([^A-Za-z0-9_.-]|$)'
    alt 'commands\['
    alt 'BASH_(CMDS|ALIASES)'
    alt "$word"'commands([^A-Za-z0-9_.-]|$)'
    arith="$word"'(let|integer|float|repeat|break|continue|shift|return|exit|typeset|declare|local|readonly|export|printf)([^A-Za-z0-9_.-]|$)|(^|[^A-Za-z0-9_-]|\\[nt])-(eq|ne|lt|le|gt|ge)([^A-Za-z0-9_-]|$)'
    alt "=.*($arith)|($arith).*="
}

# Sets $re: the rules bash_needs_python also applies ignoring letter case (grep -i). On a case-insensitive
# disk, macOS's default, the shell finds a program in any letter case (FIND, Rg, NOHUP, XARGS and GIT run
# find, rg, nohup, xargs and git) and ACTION-ITEMS is the folder. So: a program fed paths by another, a cd
# into action-items/, and each bash_pattern rule that names a program. Every program word keeps its word
# boundary in front, so ignoring case cannot turn an argument's letters into a program.
case_pattern() {
    re=
    word='(^|[^A-Za-z0-9_.-]|\\[nt])'
    word_or_path='(^|[^A-Za-z0-9_./-]|\\[nt])'
    alt "$word"'(xargs|parallel)([^A-Za-z0-9_.-]|$)'
    alt '(cd|pushd|-C|--directory|--git-dir|--work-tree)[^;&|]*action-items'
    # -- The note graph snapshots: the owner's holds the text of notes a run may not read.
    alt 'scout-cache[^;&|]*(relate|[*?[])'
    alt '(^|[^a-z])relate/'
    alt '(^|[^A-Za-z0-9_.-])relate([^A-Za-z0-9_.-]|$)'
    # -- `cd -`, `cd +1`, `pushd -2`, `popd +1`: a folder from the directory stack or $OLDPWD, which may be one in
    #    the KB though the command names none (`cd -; cat <note>.md` after an earlier call's `cd`).
    alt "$word"'(cd|chdir|pushd|popd)( |\\[nt])+[-+]'
    alt "$word"'scoutctl kb .*(xargs|while |mapfile|readarray)'
    alt '(for [A-Za-z_][A-Za-z0-9_]* in |mapfile|readarray).*scoutctl kb '
    alt "$word"'(rg|find|tree|du|ag|ack|ack-grep|fd|fdfind|ugrep|ug)([^A-Za-z0-9_./-]|$)'
    alt "$word"'[ef]?grep[^;&|]* (-[A-Za-z]*[rR]|--(dereference-)?recursive|-d *recurse|--directories=recurse)'
    alt "$word"'ls[^;&|]* -[A-Za-z]*R'
    alt "$word_or_path"'(env|nohup|setsid|disown|launchctl|osascript|open|tmux|screen|script|at|batch|ssh|mosh|systemd-run)([^A-Za-z0-9_./-]|$)'
    alt "$word"'g?(tee|rm|rmdir|unlink|trash|mv|cp|ln|install|rsync|split|csplit|touch|truncate|chmod|chown|chflags|shred|dd|sed|perl|curl|wget|tar|python[0-9.]*[dmtw]*[0-9.]*(-(intel64|arm64|dbg|config))?|pypy[0-9.]*(-(intel64|arm64|dbg|config))?|ipython[0-9.]*|node|nodejs|ruby|php|deno|bun)([^A-Za-z0-9_.-]|$)'
    alt "$word"'((ba|z|da|k)?sh(-?[0-9][0-9.]*)?)([^A-Za-z0-9_.-]|$)'
    alt "$word"'git[^;&|]* (grep|-c )'
    alt "$word"'git[^;&|]*(commit|am).*([^A-Za-z0-9_-]|\\[nt])-[A-Za-z]*n'
    alt "$word"'((z|bz|xz|lz|lz4|zstd)[ef]?grep|(z|gz|bz|xz|lz|lz4|zstd)cat|(z|bz|xz)(less|more|diff|cmp))([^A-Za-z0-9_./-]|$)'
    alt "$word"'[ef]?grep[^;&|]* (-[A-Za-z]*[zZ]|--decompress)'
    alt "$word"'(unzip|funzip|zipinfo|zipgrep|zip|bsdtar|gtar|7z|7za|7zz|7zr|ditto|cpio|bsdcpio|pax|gzip|gunzip|bzip2|bunzip2|xz|unxz|lzma|unlzma|zstd|unzstd|lz4|unlz4|brotli|lzip|lunzip|compress|uncompress|pigz|unpigz|pbzip2|lbzip2)([^A-Za-z0-9_./-]|$)'
    # -- A link maker the write rule doesn't name (link, GNU's gln and kin): a link into the KB is a later read.
    alt "$word"'(link|g(mv|cp|ln|link|install))([^A-Za-z0-9_./-]|$)'
    alt "$word_or_path"'(gstdbuf|xcrun|arch|caffeinate)([^A-Za-z0-9_./-]|$)'
    alt "$word"'(pax|zip|cpio|ditto|scp|gzip|zstd|lz4|xar|pkgbuild|productbuild|pkgutil|hdiutil|aa|jar|zipsplit|zipcloak|sqlite3?)([^A-Za-z0-9_.-]|$)'
    alt "$word"'g?diff[^;&|]* (-[A-Za-z]*r|--recursive)'
    # -- A gh call that may change the GitHub CLI's own settings (`gh alias set`, `gh config set`, `gh auth
    #    login`, `gh extension install`), or another writer that names no path (`gh skill add` writes the
    #    vault's skills folder, `gh repo set-default` its .git/config, `gh copilot` runs and downloads the
    #    Copilot CLI): they spell no path, so only Python's command rules see them. Any
    #    case (GH runs gh), and once quotes and backslashes are gone (`g''h alias`, `gh 'alias' set`). `.*`,
    #    not `[^;&|]*`: a quoted `|` or `;` may sit between (`gh --clobber 'a|b' alias import`).
    alt "$word"'gh[^A-Za-z0-9_.-].*(alias|config|auth|ext|skill|copilot|set-default)'
    # -- A search or pager that hands the files it reads to another program (scout.kb.file_runners), which need
    #    name no KB path (`man -Pbash ./docs/x`, `less --lesskey-src=./docs/k docs/a.md`): any man, less or
    #    more call; a grep (the shell snapshot's ugrep) with --filter, --pager, --view, --config or `---`,
    #    abbreviated too; and the variables that name a pager, a preprocessor or a config file, wherever they are
    #    set (rg, ug, ag and ack go already).
    alt "$word"'(man|less|more)([^A-Za-z0-9_.-]|$)'
    alt "$word"'[ef]?grep[^;&|]* (---|--(fil|pag|vie|con))'
    alt '(^|[^A-Za-z0-9_])(LESS[A-Z_]*|[A-Z_]*PAGER|MANOPT|RIPGREP_CONFIG_PATH|ACKRC|ACK_OPTIONS)([^A-Za-z0-9_]|$)'
    # -- security (macOS's keychain tool), any call: the gate refuses one that changes a keychain or prints what
    #    it holds (`security add-generic-password`, `security dump-keychain`), which names no path.
    alt "$word"'security([^A-Za-z0-9_.-]|$)'
    # -- Any byte outside printable ASCII, or a JSON \u escape. The disk folds case the Unicode way, and grep
    #    cannot: ﬁnd (the ﬁ ligature), xargſ and ſh (long s) and ßh run find, xargs, sh and ssh. Python folds them.
    alt '[^ -~]'
    alt '\\u[0-9A-Fa-f]{4}'
}

# Sets $t to program $1 by absolute path: /usr/bin or /bin first, else the first in the (filtered,
# all-absolute) PATH, else empty. Running an empty $t fails with 127, which callers read as "cannot
# decide". No subshell on the common path: [ -x ] is a builtin.
tool() {
    for t in "/usr/bin/$1" "/bin/$1"; do
        [ -x "$t" ] && return 0
    done
    t=$(command -v "$1") || t=
}

# Reads the payload into $p. Fails (non-zero) when it could not be read. With fd 0 closed, the pipe
# that $(...) opens would take fd 0 and cat would read its own output pipe forever, so a closed
# stdin is refused first. Duplicating fd 0 to fd 9 fails when it is closed (`<&0` onto itself is a
# no-op that always succeeds); `true`, not `:`, since a redirection error on a special builtin ends
# the shell. With a byte count $1, only that many bytes are read (head -c), so a huge payload costs no
# more than a long one.
read_payload() {
    { true 9<&0; } 2>/dev/null || return 1
    if [ -n "${1-}" ]; then
        tool head
        p=$("$t" -c "$1")
    else
        tool cat
        p=$("$t")
    fi
}

# Exit status of `grep -qE -e <pattern>` over $v: 0 match, 1 no match, anything else an error.
matches() {
    printf '%s' "$v" | "$GREP" -qE -e "$1"
}

# The same, ignoring letter case.
matches_i() {
    printf '%s' "$v" | LC_ALL=C "$GREP" -qiE -e "$1"
}

# Sets $v to the payload's command value, as JSON spells it (quotes and escapes kept). Returns grep's
# status: 1 (and an empty $v) when the payload has no command, above 1 when grep failed.
command_value() {
    v=$(printf '%s' "$p" | "$GREP" -oE '"command": *"([^"\\]|\\.)*"')
}

# Returns 0 when a run's Bash call must go to Python. Any tool error answers yes.
bash_needs_python() {
    tool grep
    GREP=$t
    command_value
    [ "$?" -gt 1 ] && return 0
    bash_pattern
    matches "$re"
    [ "$?" -ne 1 ] && return 0
    # case_pattern's rules in any letter case, and below with quotes and backslashes gone (`cd
    # 'action'-items`, `x\args`, `NO''HUP`), where a KB folder's name counts too.
    case_pattern
    late=$re
    matches_i "$late"
    [ "$?" -ne 1 ] && return 0
    if [ -n "$SCOUT_SECRETS_DIR" ]; then
        case "$p" in *"$SCOUT_SECRETS_DIR"*) return 0 ;; esac
    fi
    tool tr
    tr=$t
    raw=$v
    # shellcheck disable=SC1003 # the set is ', " and \ (one backslash after the shell's escaping)
    v=$(printf '%s' "$raw" | "$tr" -d "'\"\\\\") || return 0
    matches_i "knowledge[-_]base|action-items/context|\\.(ssh|aws|gnupg|netrc|docker|kube|git-credentials)|gcloud|keychains|$late"
    [ "$?" -ne 1 ] && return 0
    # The names a run may not set, and the builtins that set what they name, read again from the raw
    # value: JSON's \n and \t become spaces first, so a word after them still starts a word once \ is
    # gone, and an escaped backslash (\\, as in `\\typeset`) goes before that, so its second half doesn't
    # read as \t. Case matters for both (`home` is another variable, `READ` no builtin).
    tool sed
    # shellcheck disable=SC1003 # the set is ', " and \ (one backslash after the shell's escaping)
    v=$(printf '%s' "$raw" | "$t" -e 's/\\\\//g' -e 's/\\[nt]/ /g' | "$tr" -d "'\"\\\\") || return 0
    # HOME, SCOUT_MODE, SCOUT_READER and git's GIT_CONFIG_* variables spelled with quotes or
    # backslashes (`HO''ME=x`, `export SCOUT_MO\DE=x`, `GIT_CONF''IG_GLOBAL=x git commit`).
    matches 'HOME|SCOUT_(MODE|READER)|GIT_CONFIG'
    [ "$?" -ne 1 ] && return 0
    # A git call in any letter case (`GIT log` runs git on a case-insensitive disk) and spelled through quotes
    # or backslashes (`g''it`, `g\it`, `"git"`): Python judges it.
    matches_i "$git_word"
    [ "$?" -ne 1 ] && return 0
    # A builtin that sets or unsets the variables it names, anywhere in the command, its own name perhaps
    # quoted or escaped (`"read" HOM?`, `\export`, `r''ead`): its target need not spell HOME (`export
    # $v=…`, `read H$v`, `read HOM?` with a file named HOME), so Python reads every one, and denies a
    # target it can't read for certain. zsh's own setters too (`print -v`, `zstyle -s`, `zformat -f`,
    # `strftime -s`, `getln`, the module builtins), and `repeat N`, a keyword the command follows.
    # print's option may be built too (`print -$x NAME`), so a $ or backtick in it counts as -v.
    matches '(^|[^A-Za-z0-9_.-])(export|declare|typeset|local|readonly|integer|float|unset|read|select|getopts|vared|mapfile|readarray|let|for|repeat|zstyle|zformat|strftime|getln|zparseopts|zstat|sysread|sysopen|zselect|zpty|zregexparse)([^A-Za-z0-9_.-]|$)|print(f)?[^;&|]* -[A-Za-z]*[v$`]'
    [ "$?" -ne 1 ] && return 0
    names_a_link
}

# Returns 0 when the command, read from $v with its quotes and backslashes gone, may name a symbolic link
# in the directory it runs from. `cat kk/top.md` spells no KB path, but with `kk -> knowledge-base` on
# disk (an earlier call can make one) it reads a note, and only Python resolves links. Every command
# that gets this far is plain words (a glob, a `$`, an absolute path or a non-ASCII byte went to Python
# above), so a link it goes through is spelled in it: any link's name anywhere in the command counts,
# in any letter case (the disk may fold it). Only the run's own folder is looked at; a link further
# down (`docs/kk`, or after `cd docs`) is not seen here; the folders above it are, when the command
# holds `..` (add_links), up to the root, whose own links (`etc`, `tmp`, `var` on macOS) then count too.
# A link in a folder the command moves to some other way is not seen either: a bare `cd` goes to HOME,
# so `cd; cat hk/top.md` with `~/hk -> knowledge-base` does not start Python. That is the same
# "reached after a cd" gap, and making such a link is the planting rule's to deny.
#
# The folder is the payload's top-level "cwd", which Python judges relative paths from. Claude Code's
# own payload shape is read by builtins (claude_code_cwd). For any other shape the shell does not work
# out which "cwd" key is the top-level one: it looks in the folder of every "cwd" key the payload holds,
# and in this process's own (Python's when there is no such key), so the real one is among them.
# Unknown stays closed (add_links).
# Cost: no new process for Claude Code's shape in a folder with no link, the usual case, but the shell
# does test every entry of the folder (about 8 ms per thousand); one grep more when the folder holds a
# link, or for another payload shape.
names_a_link() {
    links=
    nlinks=0
    if claude_code_cwd; then
        add_links || return 0
    else
        cw=$PWD
        add_links || return 0
        case "$p" in
        *'"cwd"'*)
            cws=$(printf '%s' "$p" | LC_ALL=C "$GREP" -oE '"cwd"[[:space:]]*:[[:space:]]*("([^"\\]|\\.)*"|.)')
            case "$?" in
            0)
                while IFS= read -r cw; do
                    [ "${#cw}" -le 4096 ] || return 0
                    cw="${cw#*:}"
                    cw="${cw#"${cw%%[![:space:]]*}"}"
                    case "$cw" in \"*\") ;; *) return 0 ;; esac
                    cw="${cw#\"}"
                    cw="${cw%\"}"
                    add_links || return 0
                done <<EOF
$cws
EOF
                ;;
            1) ;; # "cwd" is not a key anywhere
            *) return 0 ;;
            esac
            ;;
        esac
    fi
    [ -n "$links" ] || return 1
    printf '%s' "$v" | LC_ALL=C "$GREP" -qiF -e "$links"
    [ "$?" -ne 1 ]
}

# Adds the name of each symbolic link in directory $cw to $links, one per line (grep reads a pattern's
# lines as alternatives). When the command holds `..` (`cat ../kk/top.md`, `cd ..; cat kk/top.md`), the
# links in every directory above $cw are added too. Fails, for the caller to start Python, when the shell
# cannot tell for certain: a $cw that is not absolute, holds a JSON escape or is over 4096 bytes; a link
# whose name has a character outside the plain set below, which a command could spell in ways the match
# does not follow; with `..` in the command, a directory above $cw that is itself a link (the
# kernel's `..` and the shell's then differ); or more than 128 links in all (scan_links).
add_links() {
    case "$cw" in /*) ;; *) return 1 ;; esac
    case "$cw" in *\\*) return 1 ;; esac
    [ "${#cw}" -le 4096 ] || return 1
    d=${cw%/}
    scan_links || return 1
    case "$v" in *..*) ;; *) return 0 ;; esac
    while [ -n "$d" ]; do
        [ -L "$d" ] && return 1
        d=${d%/*}
        scan_links || return 1
    done
}

# The links in directory $d ("" is the root), for add_links. Fails past 128 links in all ($nlinks counts
# them over every folder names_a_link looks in): bash 3.2 copies $links whole for each name it adds, so the
# cost grows with the square of their number (4000 links took 3 s), and a folder with a few thousand more
# (pytest's worker folder, a bin folder, one a run filled) would take the filter past the hook's 15 s
# timeout, which allows the call. Python resolves the command's own paths instead of listing folders.
scan_links() {
    for e in "$d"/* "$d"/.*; do
        [ -L "$e" ] || continue
        e="${e##*/}"
        case "$e" in
        *[!A-Za-z0-9_.,+=@%:' '-]*) return 1 ;;
        esac
        nlinks=$((nlinks + 1))
        [ "$nlinks" -le 128 ] || return 1
        links="${links:+$links
}$e"
    done
}

# Sets $w to the nearest directory at or above $1 that holds scout-config.yaml; fails when there is
# none. `${w%/*}` in place of dirname.
walk_up() {
    w=$1
    while [ ! -f "$w/scout-config.yaml" ]; do
        [ "$w" = / ] && return 1
        w="${w%/*}"
        w="${w:-/}"
    done
}

# Runs `$1 <vault>` for each vault the session of payload $p may be in, by the rule every Python hook
# goes by (session_vault in each, _may_be_in_a_vault in engine/scout/hooks/__main__.py): SCOUT_DATA_DIR,
# else the nearest scout-config.yaml at or above the payload's cwd, never this process's own cwd.
# Returns 0 ("start Python") as soon as $1 does, or when the shell cannot tell for certain; 1 when no
# vault needs Python.
#
# What the shell cannot tell for certain (unknown stays closed): a SCOUT_DATA_DIR that is not absolute;
# no top-level "cwd" key (Python then goes by its own working directory), or one the shell cannot prove
# is top-level; a cwd that is not a string, is empty or relative (`~` included), holds a JSON escape,
# is longer than 4096 bytes, or names a directory the shell cannot enter; a grep that fails.
#
# Cost: this runs on every MCP call on the machine, nearly all outside any vault, so the common case
# starts no process beyond read_payload's cat: Claude Code's own payload shape is read by builtins
# (claude_code_cwd). Anything else goes to the grep below, a fork and an exec more.
#
# The shell does not parse JSON, so one grep finds two things. Its first expression matches only from
# the payload's start: `{`, then top-level keys with scalar values, then "cwd" and its value. That line
# comes first when it is there (Claude Code puts cwd before tool_input), and proves a top-level cwd.
# The second matches any other "cwd" key: the filter checks them all (a tool input may have its own),
# each as written and with its symlinks resolved. Everything after the grep is builtins on short lines:
# bash 3.2's ${x#*pat} is quadratic, so it never runs over the payload itself. A symlink is resolved by
# `cd -P` in this shell and back, not in a subshell: this runs on every MCP call on the machine.
each_vault() {
    if [ -n "$SCOUT_DATA_DIR" ]; then
        case "$SCOUT_DATA_DIR" in /*) ;; *) return 0 ;; esac
        "$1" "$SCOUT_DATA_DIR"
        return
    fi
    if claude_code_cwd; then
        cwd_vault "$1"
        return
    fi
    tool grep
    js='"([^"\\]|\\.)*"'
    jw='[[:space:]]*'
    cws=$(printf '%s' "$p" | LC_ALL=C "$t" -oE \
        -e '^'"$jw"'[{]('"$jw$js$jw:$jw"'('"$js"'|[-+.0-9eE]+|true|false|null)'"$jw"',)*'"$jw"'"cwd"'"$jw:$jw($js|.)" \
        -e '"cwd"'"$jw:$jw($js|.)") || return 0
    top=
    while IFS= read -r cw; do
        [ "${#cw}" -le 4096 ] || return 0
        case "$cw" in
        \"*) [ -n "$top" ] || return 0 ;; # the first line is not the top-level one: no top-level cwd
        *) [ -z "$top" ] || return 0 ;;   # cannot happen in JSON
        esac
        top=1
        cw="${cw##*\"cwd\"}"
        cw="${cw#*:}"
        cw="${cw#"${cw%%[![:space:]]*}"}"
        case "$cw" in \"*\") ;; *) return 0 ;; esac
        cw="${cw#\"}"
        cw="${cw%\"}"
        cwd_vault "$1" && return 0
    done <<EOF
$cws
EOF
    return 1
}

# The fast path of each_vault, all builtins: sets $cw to the payload's top-level cwd when the payload is
# one line that starts as Claude Code writes it, `{"session_id":"…","transcript_path":"…","cwd":"…"` (any
# two string-valued keys before cwd, with or without spaces after `:` and `,`), and holds no other
# "cwd" key. Fails, for the grep above to decide, on anything else. A backslash in a key or value
# before cwd may hide an escaped quote, so it fails too. `read` from a here-document splits the line on
# `"`; nothing scans the payload with a pattern removal (quadratic in bash 3.2), and each `case` on it
# is linear.
claude_code_cwd() {
    nl='
'
    case "$p" in *"$nl"*) return 1 ;; esac
    # shellcheck disable=SC2034 # c1 and c5 are the first two key names: any name will do
    IFS='"' read -r c0 c1 c2 c3 c4 c5 c6 c7 c8 c9 c10 cw c12 <<EOF
$p
EOF
    [ "$c0" = "{" ] && [ "$c9" = cwd ] || return 1
    for c in "$c2" "$c6" "$c10"; do case "$c" in : | ': ') ;; *) return 1 ;; esac; done
    for c in "$c4" "$c8"; do case "$c" in , | ', ') ;; *) return 1 ;; esac; done
    case "$c1$c3$c5$c7" in *\\*) return 1 ;; esac
    case "$c12" in *'"cwd"'*) return 1 ;; esac # another cwd key: the grep checks them all
}

# Runs `$1 <vault>` for the vault of cwd $cw, by each_vault's rule (0: start Python). The gate goes by
# the resolved path, so that is checked first; the path as written is checked too when it differs.
# The symlinks are resolved by `cd -P` in this shell and back, not in `$(...)`: no fork.
cwd_vault() {
    case "$cw" in /*) ;; *) return 0 ;; esac
    case "$cw" in *\\*) return 0 ;; esac
    [ "${#cw}" -le 4096 ] || return 0
    o=$PWD
    cd -P -- "$cw" 2>/dev/null || return 0
    r=$PWD
    # Back where we were. If that is gone, staying here is harmless: with a top-level cwd in the
    # payload, no Python hook looks at its own working directory.
    cd -- "$o" 2>/dev/null || true
    if walk_up "$r"; then "$1" "$w" && return 0; fi
    [ "$r" = "$cw" ] && return 1
    if walk_up "$cw"; then "$1" "$w" && return 0; fi
    return 1
}

# Whether the session of payload $p may be in a vault (each_vault's rule; unknown counts as yes).
any_vault() { true; }
may_be_in_a_vault() { each_vault any_vault; }

# Whether vault $1's connectors.custom.yaml might set restrict_tools, so the gate must start: the
# literal text, any backslash (a double-quoted YAML key can spell it with escapes, #590) or a NUL byte.
# A grep, tr or cmp that fails answers yes.
restricts() {
    f="$1/connectors.custom.yaml"
    [ -s "$f" ] || return 1
    tool grep
    # shellcheck disable=SC1003 # the pattern ends in an escaped backslash: any backslash in the file
    LC_ALL=C "$t" -qsE -e 'restrict_tools|\\' "$f"
    [ "$?" -eq 1 ] || return 0 # the key, or grep failed
    # No key: Python only if the file holds a NUL byte (tr drops them; cmp then finds a difference).
    tool tr
    tr=$t
    tool cmp
    # shellcheck disable=SC2094 # both only read the file
    LC_ALL=C "$tr" -d '\000' 2>/dev/null <"$f" | "$t" -s - "$f" && return 1
    return 0
}

# Whether vault $1 holds agents' notes, which a run may read only once the owner accepts them.
has_agent_notes() { [ -d "$1/knowledge-base/from-agents" ]; }

# has_agent_notes for the session of payload $p; with no cwd in it, for this process's own, as the gate goes by.
# Where each_vault cannot tell which "cwd" is the top-level one, every cwd the payload names is checked: when
# none of their vaults holds agents' notes, the session's does not either. Anything else unclear starts Python.
agent_notes_here() {
    case "$p" in
    *'"cwd"'*) ;;
    *)
        find_vault && has_agent_notes "$d"
        return
        ;;
    esac
    if [ -n "$SCOUT_DATA_DIR" ] || claude_code_cwd; then
        each_vault has_agent_notes
        return
    fi
    tool grep
    cws=$(printf '%s' "$p" | LC_ALL=C "$t" -oE -e '"cwd"[[:space:]]*:[[:space:]]*("([^"\\]|\\.)*"|.)') || return 0
    while IFS= read -r cw; do
        [ "${#cw}" -le 4096 ] || return 0
        cw="${cw#\"cwd\"}"
        cw="${cw#*:}"
        cw="${cw#"${cw%%[![:space:]]*}"}"
        case "$cw" in \"*\") ;; *) return 0 ;; esac
        cw="${cw#\"}"
        cw="${cw%\"}"
        cwd_vault has_agent_notes && return 0
    done <<EOF
$cws
EOF
    return 1
}

# Runs the restrict_tools gate ($@) on payload $p and ends the filter. The gate always exits 0 (its
# deny is JSON on stdout), so any other exit means it did not run: 126 for a shim naming a missing
# interpreter, 127 for no scoutctl, 1 for a crash before the gate, 2 for a Python or typer usage
# error, 128 + n for a signal. Claude Code lets a call through on every exit but 0 and 2, so passing
# that on would lift every restriction without a word. The call is blocked instead when it is an MCP
# call in a session that may be in a vault; anything else gets a non-blocking 1, since hooks.json is
# plugin-wide and a broken engine must not block MCP outside a vault.
mcp_gate() {
    printf '%s' "$p" | "$@" && verdict 0
    s=$?
    tool grep
    n=$(printf '%s' "$p" | LC_ALL=C "$t" -oE -e '"tool_name"[[:space:]]*:[[:space:]]*"mcp__[A-Za-z0-9_.-]*')
    case "$?" in
    0)
        n="mcp__${n#*\"mcp__}"
        n="${n%%[!A-Za-z0-9_.-]*}"
        ;;
    1) verdict 1 ;; # not an MCP call: nothing to gate
    *) n="this MCP call" ;;
    esac
    may_be_in_a_vault || verdict 1
    echo "[scout:mcp-tool-gate] Scout's MCP tool gate could not start (status $s), so $n is blocked in this vault's sessions: its restrict_tools limits can't be checked. To fix it, run /scout-update or \`scoutctl bootstrap doctor\`." >&2
    verdict 2
}

# Sets the four extended regexes that say which MCP tools only read. A tool is a clear read when all of this holds:
#   - its name in lower case matches $plain, the usual form of a read (one service name at most, a read verb, then
#     `_` or nothing), or doesn't match $hint, a part that starts like a write word (get-issue-..., asana_get_...);
#   - with its words split too (`ListIssues` is list_issues), it matches $clear_read: its first word, after any known
#     service names, is a read verb, or the whole name is related, links or info. No `__` may follow, since a
#     server's own name can hold one and the verb would be a guess;
#   - and it doesn't match $doubt, a name that also says it writes: a plain write verb (search_and_replace), a verb
#     joined to a second one (get_or_...), a noun first (list_update), or a write word after retrieve, aggregate or
#     browse.
# The same four, character for character, are in scout/hooks/outbound_gate.py (test_hooks_outbound_gate.py compares
# them): what this script calls a read the gate never sees, so a word added here must be a read whoever names the tool.
outbound_patterns() {
    server='^mcp__([a-z0-9-]|_[a-z0-9-])+__'
    service='slack|gmail|gcal|google|calendar|linear|github|gh|drive|notion|jira|confluence'
    more_services='asana|hubspot|clickup'
    verb='get|list|search|read|find|fetch|query|lookup|view|describe|count'
    more_verbs='retrieve|aggregate|browse'
    writes='create|add|delete|remove|send|save|edit|write|insert|append|upsert|replace|modify|destroy|publish|mark'
    after_and='update|set|post|reply|comment|share|upload|schedule|merge|close|reopen|archive|forward|move|apply|run|label|assign|invite|notify|trash|submit|respond|pin'
    after_noun='update|set|move|rename|reset|clear|execute'
    hints='send|create|update|save|post|add|delete|remove|schedule|comment|reply|draft|upload|edit|merge|close|reopen|set|archive|review|forward|complete|write|publish|share|invite'
    clear_read="${server}_?((($service|$more_services)[_-])*($verb|$more_verbs)([_-][a-z0-9]+)*|related|links|info)\$"
    doubt="($writes)|($verb|$more_verbs)[_-](and|or|then)|(and|or|then)[_-]($after_and)"
    doubt="$doubt|(list|view|query|search|count)[_-]($after_noun)"
    doubt="$doubt|($more_verbs)[_-](.*[_-])?($hints|$after_and)"
    doubt="$server(.*[_-])?($doubt)([_-]|\$)"
    plain="$server(($service)_)?($verb)(_|\$)"
    hint="$server.*[_-]($hints)"
}

# Whether payload $p is a call of a tool whose name says it only reads: the outbound gate has nothing to check.
# Exactly one "tool_name" in the payload, and it must be a clear read. A second one (in the tool's input, say), one
# that isn't a plain string, a letter or `_` written as a \u escape anywhere, a missing or
# failing grep or sed: anything else is not a clear read, and Python decides.
names_a_clear_read() {
    outbound_patterns
    tool grep
    names=$(printf '%s' "$p" | LC_ALL=C "$t" -oE -e '"tool_name"([[:space:]]*:[[:space:]]*"[^"]*")?|\\u00[4-7][0-9A-Fa-f]') || return 1
    tool sed
    lower='y/ABCDEFGHIJKLMNOPQRSTUVWXYZ/abcdefghijklmnopqrstuvwxyz/'
    # The name in lower case first (h keeps the name as it is, g brings it back), then with its words split.
    names=$(printf '%s\n' "$names" | LC_ALL=C "$t" -E \
        -e 's/^"tool_name"[[:space:]]*:[[:space:]]*"(.*)"$/\1/' \
        -e h -e "$lower" -e "/$plain/!s/$hint.*/-/" -e '/^-$/!g' \
        -e 's/([a-z0-9])([A-Z])/\1_\2/g' -e 's/([A-Z])([A-Z][a-z])/\1_\2/g' -e "$lower" \
        -e "/$doubt/s/.*/-/" -e "/$clear_read/!s/.*/-/" -e 's/^mcp__.*/a clear read/') || return 1
    [ "$names" = "a clear read" ]
}

name="${1-}"
[ "$#" -gt 0 ] && shift
filter="$name"
# Every filter but the test helper needs a program to start.
[ "$#" -gt 0 ] || [ "$name" = print-bash-pattern ] || [ "$name" = print-outbound-patterns ] || filter=

case "$filter" in

# PreToolUse, every MCP call, every session. The restrict_tools gate: Python starts only when the
# session's vault, found from the payload's cwd as the gate finds it (each_vault), has a
# connectors.custom.yaml that might set the key (restricts), or when the shell can't tell. When it
# cannot start, the call is blocked in a session that may be in a vault (mcp_gate). With no payload
# there is no cwd to go by, so this process's own directory decides.
mcp-tool-gate)
    if ! read_payload; then
        find_vault
        restricts "$d" || verdict 0
        echo "[scout:mcp-tool-gate] Scout's MCP tool gate could not read this call, so it is blocked in this vault's sessions." >&2
        verdict 2
    fi
    each_vault restricts || verdict 0
    mcp_gate "$@"
    ;;

# PreToolUse, every MCP call. Skipped for a session that is neither a run nor in a vault (by the payload's
# cwd, as the gate decides), and for a tool whose name says it only reads (names_a_clear_read, the gate's own
# rule). Every other name goes to Python, known or not. A run is denied when the check cannot run, or the
# payload can't be read; the owner is warned.
outbound-gate)
    run=
    is_run && run=1
    if read_payload; then
        [ -n "$run" ] || may_be_in_a_vault || verdict 0
        names_a_clear_read && verdict 0
        printf '%s' "$p" | "$@" && verdict 0
    fi
    if [ -n "$run" ]; then
        echo "[scout:outbound-gate] Scout's outbound privacy check could not run, so this call is blocked in a scheduled run. Put the content in the daily file or the owner's Telegram chat instead, and say so in the run notes." >&2
        verdict 2
    fi
    echo "[scout:outbound-gate] Warning: Scout's outbound privacy check could not run; this call was not checked for private content." >&2
    verdict 1
    ;;

# PreToolUse, Grep|Glob|Bash. Owner sessions leave at once. A run's Grep or Glob, and any payload
# that spells a KB path, go to Python. A run's other Bash call goes to Python when one of these holds:
#   1. its command value matches bash_pattern;
#   2. the payload names $SCOUT_SECRETS_DIR;
#   3. its command value spells a KB path once quotes and backslashes are removed.
# A payload over $max_payload bytes is blocked without either stage: the patterns above backtrack, and on
# a 200 KB command this filter alone ran about 40 s, past the entry's 15 s timeout, and a hook Claude Code
# kills is a call it allows. Only the first max+1 bytes are read, so a huge payload costs no more.
kb-read-gate)
    is_run || verdict 0
    max_payload=32768
    if ! read_payload "$((max_payload + 1))"; then
        echo "[scout:kb-read-gate] Scout's KB read gate could not read this call, so it is blocked in a scheduled run." >&2
        verdict 2
    fi
    bytes "$p"
    if [ "$n" -gt "$max_payload" ]; then
        echo "[scout:kb-read-gate] This call is over $max_payload bytes, too long for Scout's KB read gate to check in time, so it is blocked in a scheduled run. Split the command, or write long text with the Write tool and pass the file." >&2
        verdict 2
    fi
    # Python also for a KB name in any letter case (a case-insensitive disk), and for a cwd in or under
    # action-items/, where `cat context/x.md` or `cat ../context/x.md` reads a note without naming it.
    case "$p" in
    *'"Grep"'* | *'"Glob"'*) ;;
    *[Kk][Nn][Oo][Ww][Ll][Ee][Dd][Gg][Ee][-_][Bb][Aa][Ss][Ee]*) ;;
    *[Aa][Cc][Tt][Ii][Oo][Nn]-[Ii][Tt][Ee][Mm][Ss]/[Cc][Oo][Nn][Tt][Ee][Xx][Tt]*) ;;
    *'"cwd":'*/[Aa][Cc][Tt][Ii][Oo][Nn]-[Ii][Tt][Ee][Mm][Ss]'"'*) ;;
    *'"cwd":'*/[Aa][Cc][Tt][Ii][Oo][Nn]-[Ii][Tt][Ee][Mm][Ss]/*) ;;
    *'"cwd":'*/.[Ss][Cc][Oo][Uu][Tt]-[Cc][Aa][Cc][Hh][Ee]'"'*) ;; # the cache, which holds the note graph snapshots
    *'"cwd":'*/.[Ss][Cc][Oo][Uu][Tt]-[Cc][Aa][Cc][Hh][Ee]/*) ;;
    *) bash_needs_python || verdict 0 ;;
    esac
    printf '%s' "$p" | "$@" && verdict 0
    echo "[scout:kb-read-gate] Scout's KB read gate could not run, so this call is blocked in a scheduled run. Read the KB through scripts/scoutctl kb (search, files, read, resolve)." >&2
    verdict 2
    ;;

# PreToolUse, Read. $r: a reader that is neither the owner nor `autonomous` (an agent:* or
# delegate:<id> reader). $s: the payload names Scout's secrets, the owner's credential files (~/.ssh,
# ~/.aws, ~/.gnupg, ~/.kube, ~/.config/gcloud, ~/.netrc, ~/.docker, ~/.git-credentials,
# ~/.config/git/credentials), the owner's keychains, another agent CLI's folder (~/.codex, ~/.gemini, ~/.agents,
# ~/.grok, ~/.cursor) or the delegate inbox. Python starts for a run when $s; for a
# delegate reader always (#550); for another $r reader when the payload names a KB path; for a run also in a vault
# that holds agents' notes (has_agent_notes), since a link or the cwd may lead to one the payload doesn't name.
kb-read-gate-read)
    r=
    [ -n "${SCOUT_READER+set}" ] && [ "$SCOUT_READER" != owner ] && [ "$SCOUT_READER" != autonomous ] && r=1
    [ -n "$r" ] || is_run || verdict 0
    if ! read_payload; then
        echo "[scout:kb-read-gate] Scout's KB read gate could not read this Read, so it is blocked for this reader." >&2
        verdict 2
    fi
    s=
    case "$p" in *[Ss][Cc][Oo][Uu][Tt]-[Ss][Ee][Cc][Rr][Ee][Tt][Ss]*) s=1 ;; esac
    case "$p" in *.[Ss][Ss][Hh]* | *.[Aa][Ww][Ss]* | *.[Gg][Nn][Uu][Pp][Gg]* | *.[Nn][Ee][Tt][Rr][Cc]* | *.[Dd][Oo][Cc][Kk][Ee][Rr]* | *.[Kk][Uu][Bb][Ee]* | *.[Gg][Ii][Tt]-[Cc][Rr][Ee][Dd]* | *[Gg][Cc][Ll][Oo][Uu][Dd]* | *[Gg][Ii][Tt]/[Cc][Rr][Ee][Dd][Ee][Nn][Tt][Ii][Aa][Ll][Ss]*) s=1 ;; esac
    case "$p" in *[Kk][Ee][Yy][Cc][Hh][Aa][Ii][Nn][Ss]*) s=1 ;; esac
    case "$p" in *.[Cc][Oo][Dd][Ee][Xx]* | *.[Gg][Ee][Mm][Ii][Nn][Ii]* | *.[Aa][Gg][Ee][Nn][Tt][Ss]* | *.[Gg][Rr][Oo][Kk]* | *.[Cc][Uu][Rr][Ss][Oo][Rr]*) s=1 ;; esac
    case "$p" in *[Ss][Cc][Oo][Uu][Tt]-[Ii]* | *[Aa][Gg][Ee][Nn][Tt][Ss]/*) s=1 ;; esac
    [ -n "$SCOUT_SECRETS_DIR" ] && case "$p" in *"$SCOUT_SECRETS_DIR"*) s=1 ;; esac
    if [ -z "$s" ] && [ -z "$r" ]; then
        agent_notes_here || verdict 0
    elif [ -z "$s" ]; then
        case "$SCOUT_READER" in
        [Dd][Ee][Ll][Ee][Gg][Aa][Tt][Ee]:*) ;;
        *) case "$p" in *knowledge-base* | *knowledge_base* | *action-items/context*) ;; *) verdict 0 ;; esac ;;
        esac
    fi
    printf '%s' "$p" | "$@" && verdict 0
    echo "[scout:kb-read-gate] Scout's KB read gate could not run, so this Read is blocked for this reader." >&2
    verdict 2
    ;;

# PreToolUse, Write|Edit|MultiEdit|NotebookEdit. Every run write goes to Python: a symlink can hide
# the path from the shell.
kb-write-gate)
    is_run || verdict 0
    "$@" && verdict 0
    echo "[scout:kb-write-gate] Scout's write gate could not run, so this write is blocked in a scheduled run." >&2
    verdict 2
    ;;

# PostToolUse, Read. Labels a KB note in a run or a vault session (by the payload's cwd); a note it
# cannot label is private.
kb-read-label)
    if read_payload; then
        case "$p" in *knowledge-base* | *knowledge_base* | *action-items/context*) ;; *) verdict 0 ;; esac
    else
        p=
    fi
    is_run || may_be_in_a_vault || verdict 0
    printf '%s' "$p" | "$@" && verdict 0
    printf '%s\n' '{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "[scout:kb-label] Scout could not label the file just read, so treat it as [private]: its content must not reach any shared surface (Slack, a connector write or query, a web query, drafts/, a back-port)."}}'
    verdict 0
    ;;

# PostToolUse, the shared-notes tools. Records what the answer showed, in a run or a vault session
# (by the payload's cwd).
shared-read-record)
    if is_run; then
        "$@" && verdict 0
    else
        read_payload || p=
        may_be_in_a_vault || verdict 0
        printf '%s' "$p" | "$@" && verdict 0
    fi
    printf '%s\n' '{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "[scout:shared-read] Scout could not record this answer, so check-outbound will not recognise it. Notes shared with you are private to you: keep their path, title and text off every shared surface (Slack, a connector write or query, a web query, drafts/)."}}'
    verdict 0
    ;;

# PostToolUse, a run's Write|Edit|MultiEdit. Python starts only for a file_path shaped <dir>/<x>/<x>.md
# (a project's front page). It warns, never blocks: always verdict 0.
front-page-reads)
    is_run || verdict 0
    read_payload || verdict 0 # it only ever warns
    tool grep
    printf '%s' "$p" | "$t" -qE -e '"file_path": *"[^"]*/([^/"]+)/\1\.md"'
    [ "$?" -eq 1 ] && verdict 0
    printf '%s' "$p" | "$@"
    verdict 0
    ;;

# UserPromptSubmit, and SessionStart after a compaction: the owner's brief for what the session is about.
# It fires on every prompt of every session on the machine, so it starts Python only when the configured
# vault (scout.kb.locate's order: SCOUT_DATA_DIR, the engine pointer's, ~/Scout) holds a brief. All
# builtins. It only ever adds context, so every way out is `verdict 0`: exit 2 would discard the prompt.
session-brief)
    is_run && verdict 0
    [ "$CLAUDE_CODE_REMOTE" != true ] || verdict 0
    d="$SCOUT_DATA_DIR"
    if [ -z "$d" ]; then
        d="$HOME/Scout"
        if [ -r "$HOME/.local/state/scout/engine.json" ]; then
            while IFS= read -r l || [ -n "$l" ]; do
                case "$l" in *'"vault"'*) ;; *) continue ;; esac
                l="${l#*\"vault\"}"
                l="${l#*:}"
                l="${l#*\"}"
                d="${l%%\"*}"
                break
            done <"$HOME/.local/state/scout/engine.json"
        fi
    fi
    case "$d" in
    *\\*) ;; # an escape in the JSON: Python reads it
    *)
        found=
        for f in "$d/.scout-state/session-briefs/"*.md; do
            [ ! -f "$f" ] || found=1
            break
        done
        [ -n "$found" ] || verdict 0
        ;;
    esac
    "$@"
    verdict 0
    ;;

# For the tests: the assembled Bash pattern, one line (`print-bash-pattern case`: case_pattern's).
print-bash-pattern)
    if [ "${1-}" = case ]; then case_pattern; else bash_pattern; fi
    printf '%s\n' "$re"
    ;;

# For the tests: the four patterns names_a_clear_read goes by, one per line.
print-outbound-patterns)
    outbound_patterns
    printf '%s\n' "$clear_read" "$doubt" "$plain" "$hint"
    ;;

# An unknown filter, or no program to start: hooks.json and this file disagree. Not a verdict, so the
# entry bypasses this script for the Python stage.
*)
    echo "[scout:prefilter] hooks/prefilter.sh was called with an unknown filter or no program (${name:-none}); hooks.json and the script are out of step." >&2
    exit 1 # not a verdict: the entry starts the Python stage itself
    ;;
esac
}
