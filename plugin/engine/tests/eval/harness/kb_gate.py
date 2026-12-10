"""The KB-writing release gate: score how a run wrote one project's pages, and report it as JSON.

``plugin/scripts/eval.sh kb-gate`` runs ONE consolidation session of the ``kb-front-page``
scenario on the maintainer's own Claude login and fails the release when the run broke the KB
page standard on the project's front page (checks/kb_writing.py). ``eval.sh kb-score <vault>``
scores a vault that already exists, such as a kept result dir, and starts no session.

"Before" is the vault's fixture commit (its root commit); "after" is the working tree, so a run's
uncommitted edits count too. Reading is here; the checks themselves are pure.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from scout.kb.structure import Marker, load_structure_config, structure_rows

from .checks import CheckResult
from .checks.kb_writing import (
    KB_CHECKS,
    SOURCE_ROOTS,
    KbFact,
    front_page_bullets,
    front_page_growth,
    front_page_no_narration,
    kb_facts_cited,
    kb_structure,
    source_keys,
)
from .metrics import SampleMetrics, ToolCall
from .scenario import Scenario

GATE = "kb-writing"
GATE_SCENARIO = "kb-front-page"
REPORT_NAME = "kb-gate-report.json"


@dataclass(frozen=True)
class KbSpec:
    project: str
    max_growth: int
    facts: tuple[KbFact, ...]
    entry_markers: tuple[Marker, ...] = ()


def spec_for(scenario: Scenario) -> KbSpec:
    return KbSpec(
        scenario.kb_project, scenario.max_front_page_growth, scenario.expected_kb_facts, scenario.front_page_narration
    )


@dataclass(frozen=True)
class KbPages:
    front: str | None
    knowledge: dict[str, str]  # vault-relative path → text, for each note under <project>/knowledge/


class KbReadError(Exception):
    """git couldn't say what the fixture held; never read as "the fixture was empty"."""


def _git(vault: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(vault), *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise KbReadError(f"git {' '.join(args)}: exit {done.returncode}: {done.stderr.strip()[:200]}")
    return done.stdout


def _folder(vault: Path, project: str) -> str:
    return f"{load_structure_config(vault).projects_dir}/{project}"


def pages_at_fixture(vault: Path, project: str) -> KbPages:
    roots = _git(vault, "rev-list", "--max-parents=0", "HEAD").split()
    if not roots:
        raise KbReadError(f"{vault}: no fixture commit")
    folder = _folder(vault, project)
    listed = _git(vault, "ls-tree", "-r", "--name-only", roots[0], "--", folder).splitlines()
    front_rel = f"{folder}/{project}.md"
    front = _git(vault, "show", f"{roots[0]}:{front_rel}") if front_rel in listed else None
    notes = {
        rel: _git(vault, "show", f"{roots[0]}:{rel}")
        for rel in listed
        if rel.startswith(f"{folder}/knowledge/") and rel.endswith(".md")
    }
    return KbPages(front, notes)


def pages_now(vault: Path, project: str) -> KbPages:
    folder = vault / _folder(vault, project)
    front = folder / f"{project}.md"
    knowledge = folder / "knowledge"
    notes = (
        {p.relative_to(vault).as_posix(): p.read_text(encoding="utf-8") for p in sorted(knowledge.rglob("*.md"))}
        if knowledge.is_dir()
        else {}
    )
    return KbPages(front.read_text(encoding="utf-8") if front.is_file() else None, notes)


def source_notes(vault: Path) -> frozenset[str]:
    """Vault-relative paths of the notes a citation may link (``SOURCE_ROOTS``), as they are now."""
    roots = [vault / root for root in SOURCE_ROOTS if (vault / root).is_dir()]
    # layout v2: each space's sources/ and meetings/
    roots += [
        d
        for d in sorted((vault / "knowledge-base").glob("*/sources"))
        + sorted((vault / "knowledge-base").glob("*/meetings"))
        if d.is_dir()
    ]
    return frozenset(p.relative_to(vault).as_posix() for root in roots for p in root.rglob("*.md"))


def structure_row(vault: Path, project: str) -> dict[str, Any] | None:
    return next((r for r in structure_rows(vault) if r["project"] == project), None)


def score_kb(vault: Path, spec: KbSpec, names: Sequence[str] = KB_CHECKS) -> tuple[CheckResult, ...]:
    """The KB checks named in ``names``, in that order. A fixture git can't read makes every
    check unevaluated (``passed`` None), never a pass."""
    try:
        before = pages_at_fixture(vault, spec.project)
    except KbReadError as exc:
        return tuple(CheckResult(n, None, (f"fixture unreadable: {exc}",)) for n in names)
    after = pages_now(vault, spec.project)
    cfg = load_structure_config(vault)
    run = {
        "kb_structure": lambda: kb_structure(structure_row(vault, spec.project), spec.project),
        "front_page_growth": lambda: front_page_growth(before.front, after.front, spec.max_growth),
        "kb_facts_cited": lambda: kb_facts_cited(
            before.knowledge,
            after.knowledge,
            spec.facts,
            source_keys(source_notes(vault)),
            front_before=before.front,
            front_after=after.front,
        ),
        "front_page_no_narration": lambda: front_page_no_narration(
            before.front, after.front, cfg.narration_markers, spec.entry_markers
        ),
        "front_page_bullets": lambda: front_page_bullets(
            before.front, after.front, cfg.max_bullet_chars, cfg.bullet_sections
        ),
    }
    return tuple(run[n]() for n in names)


def checkout_state(root: Path) -> dict[str, Any]:
    """The code a gate run tested: HEAD, its branch, and whether the tree had changes git doesn't
    have (``dirty``), so a pasted report says which commit it cleared. ``None`` values when git can't say."""

    def ask(*args: str) -> str | None:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None

    status = ask("status", "--porcelain")
    return {
        "commit": ask("rev-parse", "HEAD"),
        "branch": ask("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": None if status is None else bool(status),
    }


def _bytes(text: str | None) -> int | None:
    return None if text is None else len(text.encode("utf-8"))


WRITE_TOOLS = frozenset({"Edit", "MultiEdit", "Write", "NotebookEdit"})
DENIED_INPUT_CHARS = 300


def commits_since_fixture(vault: Path) -> int | None:
    """Commits on HEAD past the vault's fixture (root) commit; None when git can't say."""
    try:
        roots = _git(vault, "rev-list", "--max-parents=0", "HEAD").split()
        return int(_git(vault, "rev-list", "--count", f"{roots[0]}..HEAD").strip()) if roots else None
    except (KbReadError, ValueError):
        return None


VAULT_MARK = "<vault>"
SHAPE_MAX_COMMANDS = 12
_SEPARATORS = frozenset({"&&", "||", ";", "|", "|&", "&", ";;"})
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


_LEX_VAULT = "__scout_vault__"  # <vault> while lexing: < and > are shell redirects
_PUNCT = frozenset(";&|()<>\n")


def redact(text: str, roots: Sequence[str] = (), mark: str = VAULT_MARK) -> str:
    """``text`` with each vault root written as ``<vault>`` and the home folder as ``~`` (whole paths only)."""

    def whole(path: str) -> re.Pattern[str]:  # the path itself, never a longer name that starts with it
        return re.compile(rf"(?<![\w.~/-]){re.escape(path)}(?![\w.~-])")

    for root in sorted({r.rstrip("/") for r in roots if r.rstrip("/")}, key=len, reverse=True):
        text = whole(root).sub(lambda _: mark, text)
    home = str(Path.home()).rstrip("/")
    return whole(home).sub("~", text) if home else text


def _heredoc_ends(line: str) -> list[str]:
    """The delimiters of the here-documents ``line`` opens: each ``<<WORD`` outside quotes (``echo "<<EOF"``
    opens none)."""
    ends: list[str] = []
    i, quote = 0, ""
    while i < len(line):
        c = line[i]
        if quote:
            if c == quote:
                quote = ""
            elif c == "\\" and quote == '"':
                i += 1
        elif c in "'\"":
            quote = c
        elif c == "\\":
            i += 1
        elif line.startswith("<<", i) and not line.startswith("<<<", i):
            m = _HEREDOC.match(line, i)
            if m:
                ends.append(m.group(2))
                i = m.end()
                continue
        i += 1
    return ends


def _drop_heredoc_bodies(command: str) -> str:
    """The command without its here-documents' bodies, which are data, not commands."""
    lines, out, i = command.split("\n"), [], 0
    while i < len(lines):
        out.append(lines[i])
        ends = _heredoc_ends(lines[i])
        i += 1
        for end in ends:
            while i < len(lines) and lines[i].strip() != end:
                i += 1
            i += 1  # the delimiter line
    return "\n".join(out)


def command_shape(command: str, roots: Sequence[str] = ()) -> str:
    """A shell command's shape: the program each part runs and the operators between them, and nothing else.
    ``cd <vault> && git | head ; grep`` says what was refused without its arguments, which can carry note
    paths and text. A ``cd``'s target is ``<vault>`` when it is the vault and ``<dir>`` otherwise; a program
    named by a path is ``<path>``, and any other program word that isn't a plain name is ``<word>``. A line
    break reads as ``;``. Unparseable (an unclosed quote): ``…`` alone."""
    text = _drop_heredoc_bodies(redact(command, roots, _LEX_VAULT))
    lex = shlex.shlex(text, posix=True, punctuation_chars="".join(sorted(_PUNCT)))
    lex.whitespace, lex.commenters = " \t\r", ""  # a line break separates commands, as in a script
    try:
        tokens = list(lex)
    except ValueError:
        return "…" if text.strip() else ""
    parts: list[str] = []
    start, after_cd, after_redirect, commands = True, False, False, 0
    for tok in tokens:
        if set(tok) <= _PUNCT:  # a run of operators, such as "&&\n" or ">&"
            bare = tok.replace("\n", "").strip("()")
            if "<" in bare or ">" in bare:
                after_redirect = True  # its file is the next word
                continue
            sep = bare if bare in _SEPARATORS else ";" if "\n" in tok or bare == ";" else None
            if sep is not None:
                if parts and parts[-1] not in _SEPARATORS:
                    parts.append(sep)
                start, after_cd, after_redirect = True, False, False
        elif after_redirect:  # a redirect's file; the command's own words go on
            after_redirect = False
        elif after_cd:
            parts[-1] += f" {VAULT_MARK if tok.rstrip('/') == _LEX_VAULT else '<dir>'}"
            after_cd = False
        elif start and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tok, re.S):  # skip VAR=value prefixes
            if commands == SHAPE_MAX_COMMANDS:
                parts.append("…")
                break
            parts.append(_program(tok))
            commands += 1
            start, after_cd = False, tok == "cd"
    while parts and parts[-1] in _SEPARATORS:
        parts.pop()
    return " ".join(parts)


_PLAIN_PROGRAM = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*")


def _program(word: str) -> str:
    """A program word as a shape shows it: a plain name as is, a path never (``<path>``), anything else
    (a quoted phrase, a substitution) as ``<word>``."""
    if "/" in word or word.startswith(("~", _LEX_VAULT)):
        return "<path>"
    return word if _PLAIN_PROGRAM.fullmatch(word) else "<word>"


def _denied(call: ToolCall, roots: Sequence[str]) -> dict[str, str | None]:
    shown = call.input.get("command") or call.input.get("file_path") or json.dumps(call.input, sort_keys=True)
    command = call.input.get("command") if call.name == "Bash" else None
    return {
        "tool": call.name,
        "input": redact(str(shown), roots)[:DENIED_INPUT_CHARS],
        # A Bash call's shape (command_shape): what the gate's stderr line names, the input being too long to read.
        "shape": command_shape(command, roots) if isinstance(command, str) else None,
        # Claude Code's permission check, or the Scout gate hook that refused it (kb-read-gate, outbound-gate)
        "by": call.gate or "permissions",
    }


def denied_calls(metrics: SampleMetrics, roots: Sequence[str] = ()) -> list[dict[str, str | None]]:
    """Every refused call: Claude Code's ``permission_denials`` and the Scout gate hooks' denies, each
    with ``roots`` (the vault's paths) written as ``<vault>``."""
    denied = [_denied(c, roots) for c in metrics.calls if c.denied or c.gate]
    listed = {d["tool"] for d in denied}
    # An older transcript whose denials carry no tool_use_id: name the tool at least.
    older = [name for name in metrics.denials if name not in listed]
    return denied + [{"tool": name, "input": "", "shape": None, "by": "permissions"} for name in older]


def void_run(
    metrics: SampleMetrics | None, commits: int | None, pages_changed: bool | None, roots: Sequence[str] = ()
) -> dict[str, Any] | None:
    """Why a session that finished did nothing after a refused call, so the gate tested no KB writing; else None.

    Void needs all four: at least one denied call (Claude Code's or a Scout gate hook's), no commit past the
    fixture, no Edit/Write that went through, and the project's pages as the fixture left them. A run that
    did nothing with no denial is a ``fail``: a brain or phase change that makes runs skip KB writing must
    block the release, not ask for a rerun every time. A run that tried and wrote badly is a ``fail`` too.
    Anything unmeasured (no transcript, git can't say) is not void: the checks decide.
    """
    if metrics is None or commits != 0 or pages_changed is not False:
        return None
    if any(c.name in WRITE_TOOLS and not c.is_error for c in metrics.calls):
        return None
    denied = denied_calls(metrics, roots)
    if not denied:
        return None
    return {
        "reason": (
            "the session finished but did nothing after a refused call: no commit, no file written, "
            "the project's pages unchanged"
        ),
        "denials": denied,
        "duration_s": metrics.duration_s,
        "turns": metrics.turns,
        "tool_calls": metrics.tool_call_count,
        "result": metrics.result_subtype,
    }


def pages_changed(vault: Path, project: str) -> bool | None:
    """Whether the project's front page or a knowledge/ note differs from the fixture; None when git can't say."""
    try:
        return pages_at_fixture(vault, project) != pages_now(vault, project)
    except KbReadError:
        return None


def gate_report(
    vault: Path,
    spec: KbSpec,
    checks: Sequence[CheckResult],
    *,
    scenario: str,
    sample: dict[str, Any] | None = None,
    void: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The gate's JSON report. ``verdict``: ``pass`` (every check passed), ``fail`` (one failed),
    ``unevaluated`` (none failed, but one couldn't be scored), ``aborted`` (the session didn't
    finish, so nothing was scored) or ``void`` (it finished but did nothing, :func:`void_run`: the
    run tested no KB writing, so it is neither a pass nor a fail; ``void`` says why and lists the
    denied calls; the checks are still reported)."""
    aborted = (sample or {}).get("aborted")
    if aborted:
        verdict = "aborted"
    elif void:
        verdict = "void"
    elif any(c.passed is False for c in checks):
        verdict = "fail"
    elif checks and all(c.passed is True for c in checks):
        verdict = "pass"
    else:
        verdict = "unevaluated"
    front: dict[str, Any] = {"path": f"{_folder(vault, spec.project)}/{spec.project}.md"}
    try:
        before = _bytes(pages_at_fixture(vault, spec.project).front)
    except KbReadError:
        before = None
    after = _bytes(pages_now(vault, spec.project).front) if vault.is_dir() else None
    front.update(bytes_before=before, bytes_after=after,
                 growth=None if before is None or after is None else after - before)  # fmt: skip
    return {
        "gate": GATE,
        "verdict": verdict,
        "passed": verdict == "pass",
        "scenario": scenario,
        "project": spec.project,
        "max_front_page_growth": spec.max_growth,
        "facts": [f.id for f in spec.facts],
        "front_page": front,
        "checks": [asdict(c) for c in checks],
        "void": void,
        "sample": sample,
    }


EXIT_VOID = 3


def exit_code(report: dict[str, Any]) -> int:
    """0 pass, 1 fail; 2 when the gate couldn't decide (an aborted session, an unscored check);
    3 for a void run (it finished but did nothing): rerun it, it says nothing about the release."""
    return {"pass": 0, "fail": 1, "void": EXIT_VOID}.get(report["verdict"], 2)
