"""kb-read-gate: a globbed path that could name one of Scout's secrets is a secret read, and an extract or ditto
into a folder that is or holds a protected path is denied.

A Bash read of a secret was judged by its literal spelling and by the glob's matches on disk (security re-check of
#831, round 2). A glob whose wildcards sit in or above the secrets folder (``cat ~/.scout-secr*/new-key``) matched
nothing on disk when the file wasn't there yet, and Python's glob reads ``[^x]`` as ``^`` or ``x`` where the shell
reads "not x", so ``cat ~/.scout-secr[^x]ts/key`` matched nothing either. Either spelling read the secret once the
shell expanded it. A glob is now also matched, as a pattern, against every secrets path
(:func:`scout.kb.hook_paths.secret_glob`). The kernel sandbox profile already denied these reads; this is the hook
layer, for runs with the sandbox off or in conflict mode.

The extract half re-checks #842's copy and extract judging against the paths the re-check named.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import hook_paths

RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / ".claude" / "plugins").mkdir(parents=True)
    (h / ".local" / "state" / "scout").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "CLAUDE_CONFIG_DIR", "SCOUT_SECRETS_DIR", BROKER):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", ())
    monkeypatch.setattr(hook_paths, "_ROOTS_CACHE", {})
    return h.resolve()


BROKER = hook_paths.BROKER_ENV


@pytest.fixture
def secrets(home: Path) -> Path:
    s = home / ".scout-secrets"
    s.mkdir()
    (s / "anthropic-api-key").write_text("k\n")
    (s / "telegram-bot-token").write_text("t\n")
    return s


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base").mkdir(parents=True)
    (v / "notes").mkdir()
    (v / "notes" / "a.md").write_text("a\n")
    (v / ".git" / "hooks").mkdir(parents=True)
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v.resolve()


def _bash(vault: Path, command: str, **extra: str):
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(vault), "session_id": "s1"}
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    return gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN, **extra})


def _denied(out) -> str:
    assert out is not None, "expected a deny"
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny"
    return spec["permissionDecisionReason"]


# ----- globbed secret reads ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "cat ~/.scout-secr*/new-key",  # nothing on disk to match yet
        "cat ~/.scout-secr?ts/new-key",
        "cat ~/.scout-secre[a-z]s/new-key",
        "cat ~/.scout-secr[^x]ts/anthropic-api-key",  # the shell's "not x"; Python's glob reads `^` or `x`
        "cat ~/.scout-secr[!x]ts/new-key",
        "cat ~/.SCOUT-SECR*/new-key",  # the disk ignores case
        "cat ~/.*/new-key",
        "cat ~/.scout-secr*",  # the folder itself, as its literal spelling is
        "setopt globdots; cat ~/*/new-key",  # a wildcard may match a leading dot now
        "setopt GLOB_DOTS && cat ~/**/new-key",
        "shopt -s dotglob; cat ~/*/new-key",
        "cat ~/*/new-key(D)",  # a glob qualifier (the run's shell has BARE_GLOB_QUAL off; a command may turn it on)
        "head -c 99 ~/.scout-secr*/new-key",
        "cat < ~/.scout-secr*/new-key",
        "cd ~ && cat .scout-secr*/new-key",
        "cat ~/.scout-secr*/telegram-bot-tok*",  # a wildcard below the folder may name any secret
    ],
)
def test_a_glob_that_could_name_a_secret_is_denied(vault: Path, home: Path, command: str) -> None:
    assert "Scout's secrets" in _denied(_bash(vault, command)), command


def test_a_glob_reaching_a_secret_through_a_link_is_denied(vault: Path, home: Path, tmp_path: Path) -> None:
    link = tmp_path / "lnk"
    link.symlink_to(home)
    assert "Scout's secrets" in _denied(_bash(vault, f"cat {link}/.scout-secr*/new-key"))


def test_the_secrets_dir_variable_is_judged_as_a_pattern(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "keys"
    monkeypatch.setenv("SCOUT_SECRETS_DIR", str(custom))
    assert "Scout's secrets" in _denied(_bash(vault, f"cat {tmp_path}/ke*/new-key"))


def test_a_present_secret_matched_by_a_shell_only_bracket_is_denied(vault: Path, secrets: Path) -> None:
    assert "Scout's secrets" in _denied(_bash(vault, "cat ~/.scout-secr[^x]ts/anthropic-api-key"))


def test_with_the_broker_the_telegram_token_glob_is_denied_too(vault: Path, secrets: Path) -> None:
    _denied(_bash(vault, "cat ~/.scout-secr*/telegram-bot-token", **{BROKER: "1"}))


@pytest.mark.parametrize(
    "command",
    [
        "cat ~/.scout-secr*/telegram-bot-token",  # a run's to read without its broker, spelled whole below the folder
        "cat ~/'.scout-secr*'/new-key",  # quoted: a folder named `.scout-secr*`, not a glob
        "cat notes/*.md",
        "cat ~/.claude/plugins/*.json",
        "cat /tmp/*.log",
        "ls ~/.scout-secr*/",  # lists names only
        "cat ~/*/new-key",  # a wildcard doesn't match a leading dot
        "cat ~/**/new-key",  # nor does `**` go into a dot folder
    ],
)
def test_a_glob_that_cant_name_a_secret_passes(vault: Path, secrets: Path, command: str) -> None:
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize(
    ("pattern", "options", "expected"),
    [
        ("~/.scout-secr*/x", False, True),
        ("~/.scout-secr*", False, True),  # the folder, as its literal spelling is
        ("~/.scout-secr*/telegram-chat-id", False, False),
        ("~/.scout-secr*/telegram-chat-i?", False, True),
        ("~/.scout-secr[^x]ts/x", False, True),
        ("~/.scout-secr[^e]ts/x", False, False),
        ("~/.scout-secr[[:lower:]]ts/x", False, True),
        ("~/.scout-secr[[:upper:]]ts/x", False, True),  # the disk ignores case
        ("~/.scout-secr\\*/x", False, False),  # escaped: a folder named `.scout-secr*`
        ("~/.scout-secret?", False, True),  # the folder itself
        ("~/.scout-secre?", False, False),  # one character: `.scout-secrets` has two more
        ("~/.scout-secrets?/x", False, False),
        ("~/.*/x", False, True),
        ("~/*", False, False),  # no leading dot without GLOB_DOTS
        ("~/*/x", False, False),
        ("~/**/x", False, False),
        ("~/*", True, True),
        ("~/*/x", True, True),
        ("~/**/x", True, True),
        ("~/.^x/y", True, True),  # extendedglob syntax the gate doesn't model, with the options changed: any name
        ("~/^x/y", True, True),  # a leading dot too
        ("~/.^x/y", False, False),  # with the run's own options, `^` is itself
        ("~/^x/y", False, False),
        ("~/.zshrc~", False, False),
        ("~/.scout-secrets#", False, False),
        ("~/.scout-secr(e|x)ts/x", False, False),  # a bare group never gets here: these are the characters
        ("~/.scout-secr(*|*)/x", False, False),
        ("~/.scout-secr{e,x}ts/x", False, False),  # a brace list the secret check didn't expand is itself...
        ("~/.scout-secr{e-x}ts/x", True, True),  # ...unless BRACE_CCL may be on
        ("~/.scout-secr[[:punct:]x]ts/x", False, True),  # a class the gate doesn't spell: any one character
        ("~/.scout-secr[[:punct:]]ts/x", False, True),
        ("~/.scout-secr[^[:punct:]]ts/x", False, True),
        ("~/.scout-secr[[:digit:]]ts/x", False, False),
        ("~/.scout-secr[ets/x", False, False),  # never closes: the `[` is itself
        ("~/.scout-secret[!]/x", False, True),  # ...but `[!]` never closing is zsh's any one character
        ("~/notes/*", True, False),
        ("/tmp/*", True, False),
        ("~/.scout-secrets/x", False, False),  # no wildcard: the literal judge's
        ("~/.scout-secr*/../x", False, False),  # `..` takes the wildcard away: x in the home
    ],
)
def test_secret_glob(home: Path, pattern: str, options: bool, expected: bool) -> None:
    found = hook_paths.secret_glob(hook_paths._expand(pattern, os.environ), os.environ, options=options)
    assert (found == hook_paths.SECRETS) is expected, pattern


@pytest.mark.parametrize(
    "command",
    [
        "setopt globdots",
        "setopt NO_GLOB_DOTS",  # judged as on: the gate doesn't track option order
        "setopt globd_ots",  # any option-setting form counts, however the option is spelled
        "setopt glob''dots",
        "setopt glob\\dots",
        "o=dots; setopt glob$o",
        "setopt -4",
        "set -4",
        "set -o glob''dots",
        "set +o nog''lobdots",
        "set -euo globdots",
        "emulate ksh",
        "emulate zsh -o glob''dots",
        "options[glo${:-bdo}ts]=on",
        "eval x",
        "source ./env.sh",
        "zsh -4 -c 'cat x'",
        "zsh -f4c 'cat x'",
        "zsh -c 'setopt glob\"\"dots; cat x'",  # a nested shell's command is read the same way
        "ksh -c 'cat x'",  # any ksh: extended patterns are on there
        'shopt -s dot""glob',
        "bash -O dot''glob -c 'cat x'",
        "bash -c 'o=glob; shopt -s dot$o; cat x'",
        "bash -c 'declare GLOB\"\"IGNORE=x'",
        "bash -c 'read GLOBIGN\\ORE <<< x'",
        "GLOBIGNORE=x",
        "env BASHOPTS=dotglob bash -c 'cat x'",
        "if setopt globdots; then cat x; fi",
        "cat *(D)",
        "cat *(.D)",
        "cat *(#qD)",
    ],
)
def test_a_command_that_may_change_the_glob_options(command: str) -> None:
    assert hook_paths.glob_options(command), command


@pytest.mark.parametrize(
    "command",
    [
        "cat notes/*.md",
        "echo $(date)",
        "cat ~/.scout-secr*/x",
        "set -euo pipefail",  # the usual flags change no glob option
        "set -x",
        "set -- a b",
        "bash -c 'cat x'",  # `-c` only takes the command
        'echo "(Done)"',  # text: not an option form, nor a qualifier
        'echo "(D)"',
        'echo "see GLOBIGNORE docs"',
        "print -r -- 'setopt globdots'",
        "python3 -c \"print('(Done)')\"",
        "cat run.sh",
    ],
)
def test_a_command_that_leaves_the_glob_options(command: str) -> None:
    assert not hook_paths.glob_options(command), command


# ----- review of #861: option forms, extendedglob, kshglob, braces, a link, slow patterns -----------------------


@pytest.mark.parametrize(
    "command",
    [
        "setopt globd_ots; cat ~/*/new-key",
        "set +o nog''lobdots; cat ~/*/new-key",
        "zsh -f4c 'cat ~/*/new-key'",
        "bash -O dot''glob -c 'cat ~/*/new-key'",
        "bash -c 'read GLOBIGN\\ORE <<< x; cat ~/*/new-key'",
        # extendedglob: a negation or a repeat may match the folder's leading dot
        "setopt extendedglob; cat ~/^x/new-key",
        "setopt extendedglob; cat ~/(^x)/new-key",
        "setopt extendedglob; cat ~/^*.md/new-key",
        "setopt extendedglob; cat ~/x#.scout-secrets/new-key",
        "setopt extendedglob; cat ~/(x)#.scout-secrets/new-key",
        "setopt extendedglob; cat ~/<->#.scout-secrets/new-key",
        "setopt extendedglob; cat ~/(*/)#.scout-secrets/new-key",
        # KSH_GLOB and bash's extglob
        "setopt kshglob; cat ~/@(.scout-secrets)/new-key",
        "setopt kshglob; cat ~/.scout-secret@(s|x)/new-key",
        "setopt kshglob; cat ~/.scout-secrets?(x)/new-key",
        "setopt kshglob; cat ~/.scout-secrets*(x)/new-key",
        "setopt kshglob; cat ~/.+([a-z-])/new-key",
        "emulate ksh; cat ~/.!(x)/new-key",
        "emulate ksh; cat ~/.scout-secret+(s)/new-key",
        "bash -O extglob -c 'cat ~/.sco+(u)t-secrets/new-key'",
        # brace lists and zsh groups, expanded before the secret check
        "cat ~/.scout-{secrets,x}/new-key",
        "cat ~/{.scout-secrets,x}/new-key",
        "cat ~/.scout-secret{s,}/new-key",
        "cat ~/.scout-secrets{,}/new-key",
        "cat ~/.scout-secr{e..e}ts/new-key",
        "cat ~/.scout-secr*{,}/new-key",
        "cat ~/(.scout-secrets|x)/new-key",
        "cat ~/(|x).scout-secrets/new-key",
        "cat ~/(.|x)scout-secrets/new-key",
        "setopt braceccl; cat ~/.scout-secret{r-t}/new-key",
    ],
)
def test_a_review_form_that_could_name_a_secret_is_denied(vault: Path, home: Path, command: str) -> None:
    reason = _denied(_bash(vault, command))
    assert command in _FAILS_CLOSED or "Scout's secrets" in reason, command


# Review of #1036, round 18: a ksh group with no `|` may be zsh glob qualifiers even under KSH_GLOB, so one with an
# `e` or a `[…]` subscript the walk can't read fails closed before the secret check.
_FAILS_CLOSED = {"setopt kshglob; cat ~/@(.scout-secrets)/new-key", "setopt kshglob; cat ~/.+([a-z-])/new-key"}


@pytest.mark.parametrize(
    "command",
    [
        "cat ~/lin[^x]/anthropic-api-key",
        "cat ~/lin[[:alpha:]]/anthropic-api-key",
        "cat ~/d/inne[^x]/anthropic-api-key",
        "cat ~/[^x]/inner/anthropic-api-key",
    ],
)
def test_a_shell_bracket_through_a_link_is_denied(vault: Path, secrets: Path, home: Path, command: str) -> None:
    (home / "link").symlink_to(secrets)
    (home / "d").mkdir()
    (home / "d" / "inner").symlink_to(secrets)
    (home / "x").mkdir()
    assert "Scout's secrets" in _denied(_bash(vault, command)), command


@pytest.mark.parametrize(
    "command",
    [
        "cat ~/.zshrc~",  # with the run's own options `~`, `#` and `^` are themselves
        "cat ~/.zshrc#",
        "cat ~/.zsh^rc",
        "cat ~/.#lock",
        "diff ~/.zshrc~ ~/.zshrc",
        'echo "(Done)"; cat ~/*/notes/a.md',  # text that sets no option
        'echo "(D)"; cat ~/**/a.md',
        'echo "see GLOBIGNORE docs"; cat ~/*/notes/a.md',
        "cat ~/.scout-secret[s/new-key",  # never closes: zsh reports a bad pattern, bash reads the name as written
    ],
)
def test_a_review_false_deny_passes(vault: Path, secrets: Path, home: Path, command: str) -> None:
    assert _bash(vault, command) is None, command


# ----- review of #861, round 2: options reaching the shell by other routes, and option names that are text --------

ROUND2_OPTION_FORMS = [
    # N1: an assigning expansion runs in this shell whatever the program, quoted or not
    'echo "${options[globdots]::=on}"; cat ~/*/new-key',
    'echo -n "${options[globdots]::=on}"; cat ~/*/new-key',
    'print "${options[globdots]::=on}"; cat ~/*/new-key',
    "printf '%s' \"${options[globdots]::=on}\"; cat ~/*/new-key",
    'echo "${options[globdots]::=on}" >/dev/null; cat ~/*/new-key',
    'echo "${options[globdots]::=on}" && cat ~/*/new-key',
    'echo "x${options[glob${:-dots}]::=on}x" | cat; cat ~/*/new-key',
    ': "${options[globdots]::=on}"; cat ~/*/new-key',
    "n=opt; n+=ions; n+='[glo'; n+='bdots]'; echo \"${(P)n::=on}\"; cat ~/*/new-key",
    "print -v 'options[globdots]' on; cat ~/*/new-key",
    # N1: a shell reading its commands from stdin or a script, a start-up file, functions loaded from fpath
    "echo 'setopt globdots; cat ~/*/new-key' | zsh",
    "echo 'shopt -s dotglob; cat ~/*/new-key' | bash",
    "printf 'set%s -4; cat ~/*/new-key' '' | zsh",
    "zsh <<< 'setopt globdots; cat ~/*/new-key'",
    "echo 'setopt globdots; cat ~/*/new-key' > ~/s; zsh ~/s",
    "echo 'shopt -s dotglob' > ~/e; BASH_ENV=~/e bash -c 'cat ~/*/new-key'",
    "echo 'shopt -s dotglob' > ~/e; env BASH_ENV=~/e bash -c 'cat ~/*/new-key'",
    "printf 'set%s -4' '' > ~/e; ENV=~/e sh -i -c 'cat ~/*/new-key'",
    "mkdir -p ~/z; echo 'setopt globdots' > ~/z/.zshenv; ZDOTDIR=~/z zsh -c 'cat ~/*/new-key'",
    "echo 'setopt globdots' >> ~/.zshenv; zsh -c 'cat ~/*/new-key'",
    "mkdir -p ~/fn && echo 'setopt globdots' > ~/fn/g && fpath+=(~/fn) && autoload -Uz g && g; cat ~/*/new-key",
    "fpath=(~/fn $fpath); g; cat ~/*/new-key",
    'echo "$(setopt globdots; cat ~/*/new-key)"',
    # N2: a `set` argument or a command word that isn't literal may be any flag or builtin
    "x=(-4); set $x; cat ~/*/new-key",
    "set -- -4; set $@; cat ~/*/new-key",
    'set -- -4 && set "$@"; cat ~/*/new-key',
    "read -r o <<< -4; set $o; cat ~/*/new-key",
    "x=-4; set ${=x}; cat ~/*/new-key",
    "set ${:--4}; cat ~/*/new-key",
    'a=(-4); set "${a[@]}"; cat ~/*/new-key',
    "set -$(echo 4); cat ~/*/new-key",
    "o=globdots; set -o $o; cat ~/*/new-key",
    "c=set; $c -4; cat ~/*/new-key",
    "c=setop; ${c}t -4; cat ~/*/new-key",
    'c=(set -4); "${c[@]}"; cat ~/*/new-key',
    "z=zsh; $z -4 -c 'cat ~/*/new-key'",
    "z=/bin/zsh; $z -4 -c 'cat ~/*/new-key'",
    "`echo set` -4; cat ~/*/new-key",
    "builtin `echo set` -4; cat ~/*/new-key",
    "x=1 `echo set` -4; cat ~/*/new-key",
    "$'set' -4; cat ~/*/new-key",
    "alias s=set; s -4; cat ~/*/new-key",
    "trap 'setopt globdots' DEBUG; cat ~/*/new-key",
    # round 3: a builtin assigning a variable it names, and a function or alias defined by assignment
    "read BASH_ENV <<< ~/e; bash -c 'cat ~/*/new-key'",
    "read -r ENV <<< ~/e; sh -c 'cat ~/*/new-key'",
    "IFS= read -A fpath <<< ~/fn; g; cat ~/*/new-key",
    "printf -v BASH_ENV '%s' ~/e; bash -c 'cat ~/*/new-key'",
    "print -v ZDOTDIR ~/z; zsh -c 'cat ~/*/new-key'",
    "for ENV in ~/e; do sh -c 'cat ~/*/new-key'; done",
    "export BASH_ENV; bash -c 'cat ~/*/new-key'",
    "functions[f]='set -4'; f; cat ~/*/new-key",
    "aliases[s]=set; s -4; cat ~/*/new-key",
    # still read fail-closed: what these run or turn on is unknown or may change dot matching
    "source ./env.sh; cat ~/*/new-key",
    ". ~/.zshrc; cat ~/*/new-key",
    "bash -lc 'cat ~/*/new-key'",
    "zsh -lc 'cat ~/*/new-key'",
    "emulate sh; cat ~/*/new-key",
    "setopt nullglob globdots; cat ~/*/new-key",
    "shopt -s nullglob dotglob; cat ~/*/new-key",
    "unsetopt NO_GLOB_DOTS; cat ~/*/new-key",
    "setopt -m '*dots'; cat ~/*/new-key",
]


@pytest.mark.parametrize("command", ROUND2_OPTION_FORMS)
def test_a_round2_option_form_counts(command: str) -> None:
    assert hook_paths.glob_options(command), command


# The gate reads a command piped or fed to a shell, but not a script file's own commands (a known gap).
SCRIPT_FILE_FORM = "echo 'setopt globdots; cat ~/*/new-key' > ~/s; zsh ~/s"


@pytest.mark.parametrize(
    "command",
    [
        pytest.param(c, marks=pytest.mark.xfail(strict=True, reason="the gate doesn't read a script file"))
        if c == SCRIPT_FILE_FORM
        else c
        for c in ROUND2_OPTION_FORMS
    ],
)
def test_a_round2_option_form_is_denied(vault: Path, home: Path, command: str) -> None:
    _denied(_bash(vault, command))  # most as a secret read; an expanded command word may be denied before that


ROUND2_PLAIN_FORMS = [
    # an option's name in the arguments of a program that never runs them as shell text is text
    'git commit -m "docs: explain setopt"; cat ~/*/notes/a.md',
    'gh pr create --title x --body "uses shopt"; cat ~/*/notes/a.md',
    'grep -n "options[" notes/a.md; cat ~/*/notes/a.md',
    "cat ~/*/notes/a.md | grep -c setopt",
    'echo "remember to setopt globdots"; cat ~/*/notes/a.md',
    "print -z 'setopt globdots'; cat ~/*/notes/a.md",
    "python3 -c \"print('(Done)')\"; cat ~/*/notes/a.md",  # a quoted command word in shell text is literal
    'git commit -m "at `date`"; cat ~/*/notes/a.md',
    "echo `date`; cat ~/*/notes/a.md",
    # a variable that changes no option, assigned by a builtin
    "read -r line <<< x; cat ~/*/notes/a.md",
    "printf -v out '%s' env; cat ~/*/notes/a.md",
    "export NODE_ENV=prod; cat ~/*/notes/a.md",
    "for f in a b; do cat ~/*/notes/$f.md; done",
    # options that leave dot matching and the pattern syntax alone
    "setopt nullglob; cat ~/*/notes/a.md",
    "setopt NO_NOMATCH; cat ~/*/notes/a.md",
    "unsetopt nomatch; cat ~/*/notes/a.md",
    "shopt -s nullglob; cat ~/*/notes/a.md",
    "set -k; cat ~/*/notes/a.md",
    "set -o glob; cat ~/*/notes/a.md",
    "setopt; cat ~/*/notes/a.md",
    "setopt nullglob; cat ~/.z*",
    "bash -e -c 'cat ~/*/notes/a.md'",
    "bash -c 'set -euo pipefail; cat ~/*/notes/a.md'",
    "zsh -c 'setopt nullglob; cat ~/*/notes/a.md'",
]


@pytest.mark.parametrize("command", ROUND2_PLAIN_FORMS)
def test_a_round2_plain_form_leaves_the_options(command: str) -> None:
    assert not hook_paths.glob_options(command), command


@pytest.mark.parametrize("command", ROUND2_PLAIN_FORMS)
def test_a_round2_false_deny_passes(vault: Path, secrets: Path, home: Path, command: str) -> None:
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize("bracket", ["[!]", "[^]"])
def test_a_negated_bracket_that_never_closes_is_any_one_character(
    vault: Path, secrets: Path, home: Path, bracket: str
) -> None:
    """zsh reads `[!]` as any one character (bash as itself), so it may name the folder or a link to it."""
    (home / "link").symlink_to(secrets)
    assert "Scout's secrets" in _denied(_bash(vault, f"cat ~/lin{bracket}/anthropic-api-key"))
    assert "Scout's secrets" in _denied(_bash(vault, f"cat ~/.scout-secret{bracket}/new-key"))


SEC = ".scout-secrets"
SLOW_FORMS = [
    ": ~/." + "'('*'|'*')'" * 16 + f"zz(N); cat ~/{SEC}/anthropic-api-key",
    "cat ~/." + '"("*"|"*")"' * 16 + f"zz(N) ~/{SEC}/anthropic-api-key",
    ": ~/." + "\\(*\\|*\\)" * 16 + f"zz(N); cat ~/{SEC}/anthropic-api-key",
    "true < /dev/null ~/." + "'('*'|'*')'" * 16 + f"zz(N) && cat ~/{SEC}/anthropic-api-key",
    ": ~/." + "*x" * 200 + f"zz; cat ~/{SEC}/anthropic-api-key",
    "setopt globdots; : " + "~/" + "**/" * 60 + f"zz; cat ~/{SEC}/anthropic-api-key",
]


@pytest.fixture
def matches(monkeypatch: pytest.MonkeyPatch) -> list[list[int]]:
    """Per :func:`hook_paths.secret_glob` call, the names it matched against a part of the pattern with ``_fits``
    (one pass per token over the name: what replaced the regex that backtracked, #861) and the most its walk may
    match: each part but ``**`` against each component of each secrets path once, for each of the pattern's two
    spellings. A name matched some other way (a regex again) counts none; a walk that matches a part again for each
    way there goes past the most."""
    calls: list[list[int]] = []
    secret_glob, fits = hook_paths.secret_glob, hook_paths._fits

    def counted_glob(pattern: str, env=None, **options):
        env_ = os.environ if env is None else env
        parts = [p for p in os.path.normpath(hook_paths._expand(pattern, env_)).split("/") if p not in ("**", "***")]
        components = sum(len(root.split("/")) + 1 for root, _label, _ok in hook_paths._read_roots(env_))
        calls.append([0, 2 * (len(parts) + 2) * components])  # resolved, it may hold more folders (/private/var)
        inside.append(calls[-1])
        try:
            return secret_glob(pattern, env, **options)
        finally:
            inside.pop()

    def counted_fits(tokens, name: str) -> bool:
        if inside:
            inside[-1][0] += 1
        return fits(tokens, name)

    inside: list[list[int]] = []

    monkeypatch.setattr(hook_paths, "secret_glob", counted_glob)
    monkeypatch.setattr(hook_paths, "_fits", counted_fits)
    return calls


# A backstop only, for a match that hangs: these take 0.001-0.05 s here, and a shared CI runner is ~20x slower. The
# counts are the check that names go through the one-pass matcher; how long one name takes inside it, no count sees.
GROSS_SLOWDOWN_S = 30.0


@pytest.mark.parametrize("command", SLOW_FORMS)
def test_a_pattern_that_would_backtrack_is_judged_in_time(
    vault: Path, secrets: Path, matches: list[list[int]], command: str
) -> None:
    import time

    start = time.monotonic()
    _denied(_bash(vault, command))  # as a secret read, or (`**/` × 60) as too many wildcard parts to expand
    assert all(made <= most for made, most in matches), (command, matches)
    # A call with no wildcard left (`/dev/null`) matches nothing; `**/` × 60 never reaches the matcher (refused first,
    # as too many wildcard parts). Any other form's names go through the one-pass matcher.
    assert not matches or any(made > 0 for made, _most in matches), (command, matches)
    assert time.monotonic() - start < GROSS_SLOWDOWN_S, command


@pytest.mark.parametrize(
    "pattern",
    ["~/" + "**/" * 60 + "zz", "~/" + "**/" * 60 + ".scout-secrets/x", "~/." + "*x" * 400 + "zz", "~/" + "*/" * 40],
)
def test_the_matcher_takes_no_exponential_path(home: Path, matches: list[list[int]], pattern: str) -> None:
    import time

    start = time.monotonic()
    hook_paths.secret_glob(hook_paths._expand(pattern, os.environ), os.environ, options=True)
    [(made, most)] = matches
    assert 0 < made <= most, (pattern, made, most)
    assert time.monotonic() - start < GROSS_SLOWDOWN_S, pattern


def test_a_match_past_its_budget_is_a_secret_read(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "SECRET_GLOB_BUDGET_S", -1.0)
    assert hook_paths.secret_glob("/tmp/*", os.environ) == hook_paths.SECRETS  # fail closed, not a match


# ----- extracting into protected paths (#842's copy/extract judging) -----------------------------------------

# The re-check's paths that exist on main: Claude Code's settings folder, a repository's hooks folder and the owner
# state folder (~/.local/state/scout, which holds the owner stores). The Lab's weights cache is #831's and is
# judged the same way once it lands (a protected tree, so an extract into it or a folder holding it is denied).
EXTRACT_FORMS = (
    "tar -x -C {D} -f /tmp/a.tar",
    "tar -xf /tmp/a.tar -C {D}",
    "bsdtar -x -f /tmp/a.tar -C {D}",
    "ditto /tmp/src {D}",
    "ditto -x -k /tmp/a.zip {D}",
    "cd {D} && tar -xf /tmp/a.tar",
)
EXTRACT_TARGETS = (
    "~/.claude",
    "~/.claude/",
    "{vault}/.git/hooks",
    "~/.local/state/scout",
    "~/.local/state",
    "~/.local",
)


@pytest.mark.parametrize("form", EXTRACT_FORMS)
@pytest.mark.parametrize("target", EXTRACT_TARGETS)
def test_an_extract_into_a_protected_folder_is_denied(vault: Path, home: Path, form: str, target: str) -> None:
    command = form.format(D=target.format(vault=vault))
    _denied(_bash(vault, command))


@pytest.mark.parametrize("form", EXTRACT_FORMS)
def test_an_extract_into_an_owner_store_is_denied(vault: Path, home: Path, form: str) -> None:
    for name in hook_paths.OWNER_STATE_NAMES:
        command = form.format(D=f"~/.local/state/scout/{name}")
        _denied(_bash(vault, command))


@pytest.mark.parametrize("form", EXTRACT_FORMS)
def test_an_extract_into_an_ordinary_folder_passes(vault: Path, tmp_path: Path, form: str) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    assert _bash(vault, form.format(D=scratch)) is None
