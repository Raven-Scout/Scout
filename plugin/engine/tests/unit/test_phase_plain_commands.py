"""The commands a phase tells a run to use are plain single commands (#545).

A permission rule matches a command by its words: `Bash(scripts/*)` or `Bash(git *)` grants
`scripts/git-safe-commit.sh …`, not `SCOUT_LINT_OVERRIDE=x scripts/git-safe-commit.sh …` nor
`GIT_AUTHOR_NAME=x git commit …`. A session run on an allowlist (the eval harness's dontAsk) is denied
every such call, and a multi-line script of `VAR=$(…)` lines, loops or `if` blocks too, and each denial
costs turns: in the #537 eval one denied env-prefixed commit led to eight more denied probes. So a phase
names one helper call instead (`scripts/scout-tz.sh date|local`, `git-safe-commit.sh --lint-override`,
`scoutctl action-items check-continuity`), and this lint keeps it that way.

It reads the commands in `phases/`: every line of an unlabelled, `bash` or `sh` fence and every inline
code span. Prose may still mention a form to forbid it; a `$NAME` placeholder for a value is fine.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[3]

_FENCE = re.compile(r"^\s*(```|~~~)(\w*)")
_SHELL_FENCES = {"", "bash", "sh"}
_SINGLE = re.compile(r"'[^']*'")
_DOUBLE = re.compile(r'"(?:[^"\\]|\\.)*"')
# Where a command word starts: the line, after a separator or `$(`, or after a loop/if keyword.
_SEP = r"(?:^|[;&|({`]\s*|\$\(\s*|\b(?:do|then|else)\s+)"
_ENV_PREFIX = re.compile(_SEP + r"[A-Z_][A-Z0-9_]*=\S*\s+[^\s;&|]")
_ASSIGNMENT = re.compile(r"^\s*(?:export\s+|local\s+|readonly\s+)?[A-Za-z_][A-Za-z0-9_]*=")
_LOOP = re.compile(r"(?:^|[;&|]\s*)(?:for|while|until)\s.*\bdo\b|(?:^|;)\s*do\b|\|\s*while\s+read\b")
_IF = re.compile(r"(?:^|;)\s*(?:then|fi|done)\b|^\s*if\s")
_EXPANSION = re.compile(r"\$\{[A-Za-z_]|\$CLAUDE_")


def violations(command: str, *, fenced: bool) -> list[str]:
    """What makes ``command`` more than a plain single command; [] when it is one."""
    unquoted = _DOUBLE.sub('""', _SINGLE.sub("''", command))
    found = []
    if _ENV_PREFIX.search(unquoted):
        found.append("an environment prefix (`VAR=value command`)")
    if fenced and _ASSIGNMENT.search(unquoted):
        found.append("a shell variable assignment")
    if _LOOP.search(unquoted):
        found.append("a shell loop")
    if fenced and _IF.search(unquoted):
        found.append("an if/then block")
    if _EXPANSION.search(_SINGLE.sub("''", command)):  # double quotes still expand
        found.append("a `${…}` or `$CLAUDE_…` expansion")
    return found


def commands(text: str) -> list[tuple[int, str, bool]]:
    """(line number, command, fenced) for each shell fence line and inline code span."""
    out: list[tuple[int, str, bool]] = []
    fence: str | None = None
    for n, line in enumerate(text.splitlines(), 1):
        m = _FENCE.match(line)
        if m:
            fence = None if fence is not None else m.group(2)
            continue
        if fence is not None:
            if fence in _SHELL_FENCES and not line.lstrip().startswith("#"):
                out.append((n, line, True))
        else:
            out += [(n, span, False) for span in re.findall(r"`([^`\n]+)`", line)]
    return out


def _phase_files() -> list[Path]:
    return sorted((PLUGIN / "phases").rglob("*.md"))


def test_phase_commands_are_plain_single_commands() -> None:
    problems = [
        f"{path.relative_to(PLUGIN)}:{n}: {what}: {command.strip()}"
        for path in _phase_files()
        for n, command, fenced in commands(path.read_text(encoding="utf-8"))
        for what in violations(command, fenced=fenced)
    ]
    assert not problems, "name one helper call instead (#545):\n" + "\n".join(problems)


def test_the_lint_reads_every_phase() -> None:
    rel = {p.relative_to(PLUGIN).as_posix() for p in _phase_files()}
    assert {"phases/core/git-setup.md", "phases/core/action-items.md", "phases/core/write-protocol.md"} <= rel


@pytest.mark.parametrize(
    ("command", "fenced"),
    [
        ("TZ=\"$(scripts/scout-tz.sh)\" date '+%A %b %-d'", False),
        ("TZ=\"$(scripts/scout-tz.sh)\" python3 -I -c 'print(1)' <iso>", False),
        ('GIT_AUTHOR_NAME="Scout Bot" git commit -m x', True),
        ("cd vault && GIT_COMMITTER_EMAIL=a@example.com git commit -m x", True),
        ('SCOUT_LINT_OVERRIDE="<why>" scripts/git-safe-commit.sh "<message>" <paths…>', False),
        ("TZ=UTC date '+%H:%M'", False),
        ("PFX=$(scripts/scoutctl action-items new-prefix)   # random fallback id", True),
        ("export SCOUT_MODE=briefing", True),
        ("prev_open=$(printf '%s\\n' \"$prev_tags\" | grep -c .)", True),
        ("for f in a b; do echo $f; done", True),
        ("gh api x --jq '.[].number' | while read pr; do", True),
        ("do", True),
        ('if [ "${SCOUT_SANDBOX_STATUS:-}" != enforced ]; then', True),
        ("fi", True),
        ('{{SCOUT_DIR}}/scripts/write-session-cost.sh "${CLAUDE_SESSION_TYPE}" 0 0 0', True),
        ("scripts/write-session-cost.sh $CLAUDE_CODE_SESSION_ID", False),
    ],
)
def test_the_lint_catches(command: str, fenced: bool) -> None:
    assert violations(command, fenced=fenced)


@pytest.mark.parametrize(
    ("command", "fenced"),
    [
        ("scripts/scout-tz.sh date '+%Y-%m-%d'", False),
        ("scripts/scout-tz.sh local 2026-04-18T13:05:00Z", False),
        ('scripts/git-safe-commit.sh --lint-override "<why>" "<message>" a.md', False),
        ("scripts/scoutctl action-items check-continuity --data-dir {{SCOUT_DIR}}", False),
        ("{{SCOUT_DIR}}/scripts/write-session-cost.sh", True),
        ('git -c user.name="Scout Bot" log -1', True),
        ("for line in sys.stdin:", True),  # Python in a `python3 -c` program
        ("        d = json.loads(line)", True),
        ("gh api \"/repos/{owner}/{repo}/pulls/comments?sort=updated&since=$(python3 -I -c 'x')\"", True),
        ("slack_read_channel(channel_id=<id>, limit=20)", False),
        ("grep -E 'A=b c' notes.md", True),
        ("git -C ~/.scout-worktrees/$NAME switch -c scout/$NAME", False),  # a placeholder
        ("- [ ] [#TAG] **<bold subject>** <body>", True),
        ("  --data-dir {{SCOUT_DIR}} \\", True),
    ],
)
def test_the_lint_lets_through(command: str, fenced: bool) -> None:
    assert violations(command, fenced=fenced) == []


def test_comment_lines_and_other_fences_are_not_commands() -> None:
    text = "```bash\n# TZ=x date is the old form\nscripts/scout-tz.sh date '+%A'\n```\n```yaml\nA=b c\n```\n"
    assert [c for _, c, _ in commands(text)] == ["scripts/scout-tz.sh date '+%A'"]


def test_inline_spans_are_commands_too() -> None:
    text = 'Commit with `SCOUT_LINT_OVERRIDE="x" scripts/git-safe-commit.sh m a.md` after two tries.\n'
    ((n, command, fenced),) = commands(text)
    assert n == 1 and not fenced and violations(command, fenced=fenced)
