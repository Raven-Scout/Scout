"""PreToolUse hook — scheduled runs read the knowledge base only through ``scoutctl kb``.

``scoutctl kb`` is the one place that applies a note's privacy label (#453): it
labels private notes, denies what a reader may not see and logs non-owner
reads. A shell ``cat``/``grep``/``ls``/``find`` into ``knowledge-base/`` skips
all of that, and the phase rule saying so lost in 30 of 34 privacy eval runs
(hard-rule audit 2026-10, row 2). This gate makes it mechanical:

  - **Bash**: a command :func:`raw_kb_read` flags is denied, judged with the session's cwd and
    vault so a recursive read rooted at the vault (``rg x``, ``grep -r x .``) counts. ``scoutctl``
    segments (so ``scripts/scoutctl kb …``), the engine's scripts, ``git
    add``/``commit`` and quoted commit messages are never flagged. So is one
    that sets, unsets or blanks ``SCOUT_MODE``/``SCOUT_READER`` or clears the
    environment (``env -i``), or one that detaches (``nohup``, ``setsid``,
    ``disown``, a trailing ``&``, ``launchctl``, ``osascript``, ``open``,
    ``tmux``/``screen``, ``script``, ``at``/``batch``, ``ssh``):
    :func:`scout.kb.live_run.run_escape`, #595. The commit hook knows a run's
    commits from the process table either way; the denial makes the attempt
    fail in the open and leaves it in the transcript. The same function flags
    a git call that skips or redirects the commit hooks, which the hook can't
    see because it never runs (``--no-verify``, ``-c core.hooksPath``,
    ``commit-tree``, a write into ``.git/hooks``, #607): that deny names the
    form and records the event ``kb_read_gate.hook_skip``. A command that names an
    ``ANTIGRAVITY_*`` variable (agy's local server, ``hook_paths.AGY_SERVER_ENV``) is denied
    before any of that, whatever runtime the run is on.
  - **Grep / Glob**: a search inside ``knowledge-base/`` or
    ``action-items/context/``, or over the whole vault (no path, or the vault
    root, with no file filter or one that reaches the KB), is denied.
  - **Read** stays allowed (Edit needs it, on any Claude Code version): the
    ``kb-read-label`` PostToolUse hook (:mod:`scout.hooks.kb_read_label`)
    tells the session the note's privacy label instead. Only a reader that
    ``scoutctl kb`` shows nothing (an ``agent:*`` reader, #453 v1) is denied a
    Read of a KB note. A ``delegate:<id>`` reader (#550 §4.1) is denied a Read
    of any vault file ``scoutctl kb`` wouldn't show it, KB note or not (trading,
    ``.scout-inbox``, ``.scout-cache``, ``.scout-logs`` included), and of a
    missing one alike; hooks.json sends every delegate Read here. ``knowledge-base/ontology/schema.yaml`` and
    ``parser.py`` are tooling, not notes, and are never gated.

Scope: only scheduled runs, by #517's rule (:func:`scout.kb.reader.is_scheduled`:
``SCOUT_MODE`` set, or a reader other than exactly ``owner``), and only in a
Scout vault (``SCOUT_DATA_DIR``, else the vault containing the session's cwd).
The owner's interactive sessions and sessions in other repos are never gated.
hooks.json checks the run and the KB words in the payload in the shell first,
so Python only starts for a run's call that may touch the KB (and every
Grep/Glob, which can search the vault with no path at all), and for a Read only
when the reader is neither ``owner`` nor ``autonomous``.

In a run this fails closed: a payload that can't be read, or a gate that
errors, denies the call. Outside a run it never denies.

The classifier (:mod:`scout.kb.raw_read`) is shared with the eval harness's ``privacy_hygiene`` check, so
what the gate denies and what the eval counts are one definition.
"""

from __future__ import annotations

import glob
import json
import os
import re
import signal
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any

from scout import paths
from scout.kb.live_run import _DIGIT_PARAMS, _PARAM, _SUBST_NAME, _VAR
from scout.kb.raw_read import KB_DIRS, filter_reaches_kb, is_kb_note_path, is_kb_path, raw_kb_read

GATE = "kb-read-gate"
MARK = f"[scout:{GATE}]"
# Claude Code's file-writing tools: a run's write into hook or agent config is denied (scout.kb.hook_paths).
WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
_REPLACEMENT = (
    "Read the KB through `scripts/scoutctl kb` instead: `kb search <words>`, `kb files [dir]`, "
    "`kb read <path>`, `kb resolve <name>`, `kb name-lookup <name>`, `kb delta` (in place of git log/diff). "
    "`kb read <path> --lines A:B` (or `:B`, `A:`, `-N:`) in place of sed -n, head and tail; "
    "`kb stat <path>…` or `kb stat --glob '<glob>'` (bytes, lines, words) in place of wc, ls -l and stat. "
    "`.scout-cache/session-context.json` already lists personal tasks and KB file dates."
)


# --- the gate -----------------------------------------------------------------------


def session_vault(payload: Mapping[str, Any]) -> Path | None:
    """SCOUT_DATA_DIR, else the vault containing the session's cwd (the payload's, else ours), else None."""
    env = os.environ.get("SCOUT_DATA_DIR")
    if env:
        return paths.resolve_path(env)
    cwd = payload.get("cwd")
    return paths.vault_containing(cwd if isinstance(cwd, str) and cwd else os.getcwd())


def _cwd(payload: Mapping[str, Any], vault: Path) -> Path:
    cwd = payload.get("cwd")
    return paths.resolve_path(cwd) if isinstance(cwd, str) and cwd else vault


def _rel(path: Path, vault: Path) -> str | None:
    """``path`` relative to the vault (posix), or None when it is outside."""
    try:
        return path.relative_to(vault).as_posix()
    except ValueError:
        return None


def _in_kb(path: Path, vault: Path) -> bool:
    rel = _rel(path, vault)
    return rel is not None and is_kb_path(rel)


def _covers_kb(path: Path, vault: Path) -> bool:
    """A search rooted here reaches the KB: it is the vault, a folder above it, or a KB parent."""
    rel = _rel(path, vault)
    if rel is None:
        return vault.is_relative_to(path)
    return rel == "." or any(d.startswith(rel + "/") for d in KB_DIRS)


def _target(raw: str, cwd: Path) -> Path:
    p = Path(raw).expanduser()
    return paths.resolve_path(p if p.is_absolute() else cwd / p)


def _deny_bash() -> str:
    return (
        f"{MARK} Scheduled runs don't read knowledge-base/ or action-items/context/ with shell commands "
        f"(cat, grep, ls, find, head, tail, sed, awk, wc, git show …), directly or through a variable, a loop, "
        f"xargs or a recursive search from the vault: that skips the privacy labels. {_REPLACEMENT} "
        "To change a note, Read it and Edit it. To search other folders, name one outside the KB "
        "(e.g. `rg x scripts/`)."
    )


def _deny_search(tool: str) -> str:
    return (
        f"{MARK} Scheduled runs don't {tool} inside knowledge-base/ or action-items/context/, or across the whole "
        f"vault: that skips the privacy labels. {_REPLACEMENT} To search other folders, give {tool} that folder "
        "as its path (or a file filter outside the KB)."
    )


def _deny_run_env() -> str:
    return (
        f"{MARK} A scheduled run doesn't set, unset or blank SCOUT_MODE or SCOUT_READER, or clear its environment: "
        "they say this session is a scheduled run and not the owner. Commit with `scripts/git-safe-commit.sh` as "
        "usual; if a check refuses the commit, follow what it says."
    )


def _deny_home() -> str:
    return (
        f"{MARK} A scheduled run doesn't set, unset or export HOME, or set a variable whose name it builds at run "
        "time (`export $v=…`, `read $v`): what `~` and `$HOME` name decides which files this gate protects. Use the "
        "paths as they are, and name the variables you set; Scout's commands find their own folders."
    )


def _deny_agy_server() -> str:
    return (
        f"{MARK} A scheduled run doesn't use the ANTIGRAVITY_* variables (the agent CLI's local server address, "
        "token and helpers): that server isn't proven to go through Scout's checks. Use the session's own tools."
    )


def _deny_detach() -> str:
    return (
        f"{MARK} A scheduled run runs its commands in the foreground: it doesn't background them (a trailing &) or "
        "hand them to another process (nohup, setsid, disown, launchctl, osascript, open, tmux, screen, script, at, "
        "batch, ssh). Run the command directly."
    )


def _deny_delegate_write() -> str:
    return (
        f"{MARK} A scheduled run doesn't link, unlink or re-trust the owner's agents' mirrors, change their deploy "
        "keys (`scoutctl delegate link|unlink|key|trust-state`), or pull, apply, revert or review their "
        "inboxes (`scoutctl inbox pull|apply|revert|sync|review`): those are the owner's, or the schedule "
        "tick's own step between runs. `scoutctl delegate sync` and `status` are fine. If one of these is "
        "needed, say so in the run notes."
    )


def _deny_hook_skip(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't skip or redirect git's commit hooks ({form}): their checks are what keep "
        "private and shared notes apart. Commit the normal way: `scripts/git-safe-commit.sh` in the vault, plain "
        "`git commit` in any other repo. If a hook refuses the commit, fix what it reports; if you can't, leave the "
        "file uncommitted and say so in the run notes."
    )


def _deny_agent_settings(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't write the agent's settings or hook config ({form}): those files decide "
        "which of Scout's checks run, for this run and every later one. Leave them as they are; if they need a "
        "change, say so in the run notes for the owner."
    )


def _deny_engine(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't change {form}, which start each run and run Scout's checks. If something "
        "there needs a change, say so in the run notes for the owner; engine changes go through the engine repo."
    )


def _deny_git_dir(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't write into the vault's git folder or git's own files ({form}) with a file "
        "tool or the shell: git's hooks and config live there. Use git commands, and commit with "
        "`scripts/git-safe-commit.sh`."
    )


def _deny_built_command(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, a program doesn't start {form} (an argument list from variables, joins or its "
        "operands) when the command names git, a knowledge-base/ path or a file that decides Scout's checks: the gate "
        "can't tell what it runs. Spell the command out as a list of literals, or run it from the shell."
    )


def _deny_python_startup(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't write {form} (Python's user site-packages: a usercustomize.py or .pth file "
        "there runs in every python3, outside Scout's checks). Install nothing there; say in the run notes what you "
        "need."
    )


def _deny_startup(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't write {form} (the shell's login and rc files, LaunchAgents): they run "
        "outside Scout's checks. If one needs a change, say so in the run notes for the owner."
    )


def _deny_hard_link(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't write {form}: another name for the same file may be one Scout's checks "
        "depend on. Write a new file instead."
    )


def _deny_too_many(form: str) -> str:
    return (
        f"{MARK} This shell command names more files than Scout's gate checks in one call ({form}). Split it into "
        "smaller commands."
    )


def _deny_unresolved(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, a shell command writes only paths Scout's gate can read: this one writes "
        f"{form} (a command substitution, a backtick, or a variable set elsewhere). Write the path out in full, "
        "or set the variable in the same command (`d=notes; echo x > $d/a.md`)."
    )


# A run's read of a path the gate can't work out (a command's output, a variable set elsewhere, xargs input from a
# command the gate can't follow) may be a KB note. True denies it, as a write of one is (#637 round 3). Off for
# now: in a replay of real runs every such read was a false deny (most read the engine checkout), so each is
# allowed and recorded as a `kb_read_gate.unresolved_read` event with its categories (UNRESOLVED_CATEGORIES)
# until there's data to decide on. The KB reads the gate can work out are denied either way.
DENY_UNRESOLVED_READS = False
# A run's interpreter program (python, ruby, node, php, perl…) that reads a KB note and writes only into the KB: an
# edit in place (read the note, change it, write it back; `ruby -i -pe`, `perl -pi -e`). True denies it as the read
# it also is. Off for now (Jordan's call, #824's review): a replay of real runs found about one per run, keeping the
# KB up to date, and runs have no sanctioned edit path yet. So each is allowed and recorded as a
# `kb_read_gate.kb_edit` event, once per command: {"mode": <SCOUT_MODE>, "targets": <how many KB files it
# writes>, "non_kb_targets": <how many files outside the KB it rewrites in place alongside them>}, counts only, no
# paths. A program that edits a KB note and a vault file in place (each file it reads it writes back, each file it
# writes outside the KB it read) is one too: non_kb_targets > 0 tells it apart, since what it read in the KB may
# now be in that file. What the program does with what it read isn't followed: a file name, an exit code or an
# exception carries data, so the record is the safety net until runs get a sanctioned edit command. Neither switch
# touches the other's reads. Every other interpreter read of a KB note is denied either way: read-only, or read
# there and written outside the KB (a copy out).
DENY_INTERPRETER_KB_EDITS = False
# What made a read unresolved, by the placeholder live_run left in its word.
# program_path: a file a program's text opens by a path it builds at run time (awk, perl; scout.kb.other_reads), or a
# script or module run from outside the vault that isn't Scout's own. program_path:vault_script: a script in the vault
# that isn't Scout's own (scout.kb.trusted_scripts; a run may have written it). program_path:trusted_script: a script
# of Scout's own, allowed as scoutctl is but still recorded (what a script reads isn't in the command). Each script is
# recorded once per run, as long as its content stays the same (_first_in_run).
VAULT_SCRIPT = "program_path:vault_script"
TRUSTED_SCRIPT_RUN = "program_path:trusted_script"
UNRESOLVED_CATEGORIES = (
    "xargs_input", "command_output", "unset_variable", "program_path", VAULT_SCRIPT, TRUSTED_SCRIPT_RUN,
)  # fmt: skip
_SCRIPTS_SEEN_RUNS = 64


def _unresolved_category(raw: str) -> str:
    from scout.kb.live_run import PROGRAM_PATH, SUBST, UNSEEN_INPUT

    if UNSEEN_INPUT in raw:
        return "xargs_input"
    if PROGRAM_PATH in raw:
        return "program_path"
    if SUBST in raw or "`" in raw:
        return "command_output"  # a substitution, a backtick, `read`/`mapfile`, `$OLDPWD`
    return "unset_variable"


def _deny_unresolved_read() -> str:
    return (
        f"{MARK} In a scheduled run, a shell command doesn't read a file whose path Scout's gate can't work out: "
        "this one reads a path built from a command substitution, a backtick, a variable the command doesn't set, "
        "or xargs input it can't see (it follows echo, printf, git ls-files, find, grep -l and rg -l piped straight "
        "in), and it may be a knowledge-base/ note. Write the "
        "path out, or set the variable in the same command (`d=docs; cat $d/a.md`); `$(date +%F)` in a file name "
        f"is fine. {_REPLACEMENT}"
    )


# A run's command word the gate can't name as written but can see the shape of (live_run.COMMAND_WORD_KINDS: a `for`
# loop over words that aren't plain, a variable assigned a substitution or other variables, `$@` or `$1` as a
# function body's program, whose calls are judged with their arguments put in). True denies it, as every other
# command word built at run time is. Off for now: in 288 scheduled runs these were the only such command words, in
# 12 runs, so each is allowed and recorded as a `kb_read_gate.unresolved_command_word` event with its kinds until a
# replay shows what denying them would cost.
DENY_UNRESOLVED_COMMAND_WORDS = False


def _deny_command_word(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, a shell command names its program in plain text: this one's is {form}, a glob, "
        "a command substitution or backtick, or a variable that isn't set to a plain word once earlier in the same "
        "command, so Scout's gate can't tell what runs. Write the program out (`git status`, `scripts/scoutctl kb "
        "…`), or set the variable to it in the same command (`S=scripts/scoutctl; $S kb …`)."
    )


def _deny_inline_write(form: str) -> str:
    return (
        f"{MARK} This command runs {form}: a program that writes files and names a file that decides which of "
        "Scout's checks run. Write ordinary files with the Write or Edit tool or a plain shell command; leave those "
        "files as they are and say so in the run notes if one needs a change."
    )


def _deny_secrets(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't read or change {form} (~/.scout-secrets): API keys and tokens. The "
        "scoutctl commands that need a key read it themselves; Telegram's token and chat id are the exception."
    )


def _deny_delegate_state(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't change {form} (.scout-state/delegate-mirrors.json, "
        ".scout-state/delegate-scan/, .scout-state/delegate-inbox/): they decide what each delegate's mirror "
        "holds and which of its proposals were taken. Use `scoutctl delegate` or `scoutctl inbox`, outside a run."
    )


def _deny_telegram_inbound(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't change {form} (.scout-state/telegram-inbound/): it records which of the "
        "owner's Telegram messages arrived and which were answered, and only the 5-minute tick and Scout's Telegram "
        "send (trusted code) write it, outside a run. Read the messages with `scoutctl telegram pending --json`; a "
        "reply sent with `scoutctl notify telegram --reply-to` marks them answered."
    )


def _deny_agent_text(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't read or change {form} (.scout-inbox/agents/): what the owner's agents "
        "proposed is untrusted text, which only the owner reviews (`scoutctl inbox review`). What they changed "
        "is in pre-session data's `delegate_changes`."
    )


def _deny_agent_notes(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't create, change or move {form} (knowledge-base/from-agents/): they hold "
        "the owner's agents' text exactly as the owner accepted it, and only `scoutctl inbox review` writes them. "
        "Read them (they are marked [from-agent]); put anything new in another note."
    )


def _deny_title_rewrites(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't change {form} (.scout-state/title-rewrites.jsonl): they decide which "
        "edits keep an action item's 60-day stale clock. Only the owner's `scoutctl action-items retitle` writes them."
    )


def _deny_skip_form(form: str) -> str:
    from scout.kb import hook_paths as hp
    from scout.kb.live_run import BUILT_COMMAND

    by_form = {
        hp.TOO_MANY: _deny_too_many,
        hp.UNRESOLVED: _deny_unresolved,
        hp.INLINE_WRITE: _deny_inline_write,
        hp.SECRETS: _deny_secrets,
        hp.DELEGATE_STATE: _deny_delegate_state,
        hp.TELEGRAM_INBOUND: _deny_telegram_inbound,
        hp.TITLE_REWRITES: _deny_title_rewrites,
        hp.AGENT_TEXT: _deny_agent_text,
        hp.AGENT_NOTES: _deny_agent_notes,
        hp.AGENT_SETTINGS: _deny_agent_settings,
        hp.ENGINE: _deny_engine,
        hp.RUNNER_SCRIPTS: _deny_engine,
        hp.INSTALLED_SCRIPTS: _deny_engine,
        BUILT_COMMAND: _deny_built_command,
        hp.PYTHON_STARTUP: _deny_python_startup,
        hp.STARTUP: _deny_startup,
        hp.HARD_LINK: _deny_hard_link,
        hp.GIT_DIR: _deny_git_dir,
    }
    return by_form.get(form, _deny_hook_skip)(form)


# Audit rows wait here until the decision is out (main prints the deny first): writing a log can never delay it.
_PENDING_AUDIT: list[tuple[Path, str, dict[str, Any]]] = []


def _record_hook_skip(vault: Path, form: str, mode: str | None) -> None:
    """Queue the form and the run's mode, never the command: its text can quote a note."""
    _PENDING_AUDIT.append((vault, "kb_read_gate.hook_skip", {"form": form, "mode": mode}))


def _record_unresolved_read(vault: Path, categories: list[str], mode: str | None) -> None:
    """Queue an allowed read the gate couldn't work out: what kind of word it was and the run's mode, never the
    command or the path (see :data:`DENY_UNRESOLVED_READS`)."""
    _PENDING_AUDIT.append((vault, "kb_read_gate.unresolved_read", {"categories": categories, "mode": mode}))


def _first_in_run(env: Mapping[str, str], run: object, scripts: dict[str, set[str]]) -> set[str]:
    """The categories in ``scripts`` (category -> the scripts' resolved paths) with a script this run hasn't had
    recorded yet, as it is now: keyed on the script's path and a hash of its content, so a script the run edits
    after its first record is recorded again. Kept as hashes, never names, in the owner's store
    (``~/.local/state/scout/``, :data:`scout.kb.hook_paths.KB_GATE_SCRIPTS_NAME`: protected, so a run can't
    poison it), for the last :data:`_SCRIPTS_SEEN_RUNS` runs. Fails toward recording: without a run id, a file it
    can't read, a script it can't hash, or a store it can't write, every category is recorded."""
    import hashlib

    from scout.kb.hook_paths import KB_GATE_SCRIPTS_NAME

    if not isinstance(run, str) or not run:
        return set(scripts)
    keys: dict[str, set[str]] = {}
    always: set[str] = set()
    for category, found in scripts.items():
        for script in found:
            try:
                content = hashlib.sha256(Path(script).read_bytes()).hexdigest()
            except OSError:
                always.add(category)  # one it can't hash: recorded every time
                continue
            key = hashlib.sha256(f"{category}\0{script}\0{content}".encode("utf-8", "surrogateescape"))
            keys.setdefault(category, set()).add(key.hexdigest()[:24])
    path = Path(env.get("HOME") or Path.home()) / ".local" / "state" / "scout" / KB_GATE_SCRIPTS_NAME
    try:
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.is_file() and not path.is_symlink() else {}
    except (OSError, ValueError):
        loaded = {}
    runs = loaded.get("runs", {}) if isinstance(loaded, dict) else {}
    if not isinstance(runs, dict):
        runs = {}
    seen = set(runs.get(run) or [])
    fresh = {category for category, ks in keys.items() if not ks <= seen}
    every = set().union(*keys.values()) if keys else set()
    if every - seen:
        runs.pop(run, None)
        runs[run] = sorted(seen | every)
        runs = dict(list(runs.items())[-_SCRIPTS_SEEN_RUNS:])
        try:
            from scout import safe_write

            path.parent.mkdir(parents=True, exist_ok=True)
            safe_write.atomic_write_text(path, json.dumps({"runs": runs}, sort_keys=True) + "\n", fsync=False)
        except Exception:  # noqa: BLE001 - it can't keep what it recorded: record every one this time and next
            return set(scripts)
    return fresh | always


def _record_kb_edit(vault: Path, targets: int, non_kb_targets: int, mode: str | None) -> None:
    """Queue an allowed interpreter edit of KB notes (see :data:`DENY_INTERPRETER_KB_EDITS`): how many KB files the
    command writes, how many files outside the KB it rewrites in place alongside them, and the run's mode, never the
    command or a path."""
    payload = {"mode": mode, "targets": targets, "non_kb_targets": non_kb_targets}
    _PENDING_AUDIT.append((vault, "kb_read_gate.kb_edit", payload))


def _record_unresolved_command_word(vault: Path, kinds: list[str], mode: str | None) -> None:
    """Queue an allowed command word the gate couldn't name: its kinds and the run's mode, never the command (see
    :data:`DENY_UNRESOLVED_COMMAND_WORDS`)."""
    _PENDING_AUDIT.append((vault, "kb_read_gate.unresolved_command_word", {"kinds": kinds, "mode": mode}))


def flush_audit() -> None:
    """Write the queued rows, best effort: the event writer refuses anything but a regular file (scout.events)."""
    from scout.events import append_event

    while _PENDING_AUDIT:
        vault, kind, payload = _PENDING_AUDIT.pop(0)
        try:
            append_event(paths.logs_dir(vault), kind=kind, source=f"hook:{GATE}", payload=payload)
        except Exception:  # noqa: BLE001, S110 - the deny stands without the event
            pass


def _deny_delegate_read() -> str:
    return f"{MARK} This delegate session may not read that file. {_REPLACEMENT}"


def _deny_read() -> str:
    return f"{MARK} This session's reader may not read knowledge-base/ or action-items/context/ files. {_REPLACEMENT}"


def decide(
    payload: Mapping[str, Any], *, reader: str, mode: str | None = None, env: Mapping[str, str] | None = None
) -> str | None:
    """The deny reason for one run's tool call, or None to allow it. May raise: the caller fails closed."""
    env = os.environ if env is None else env
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool, str) or not isinstance(tool_input, dict):
        raise ValueError("not a tool-call payload")
    if tool in WRITE_TOOLS:
        return _decide_write(payload, tool, tool_input, mode, env)
    if tool not in ("Bash", "Read", "Grep", "Glob"):
        return None
    vault = session_vault(payload)
    if tool != "Bash":
        given = payload.get("cwd")
        here = _cwd(payload, vault) if vault is not None else Path(given if isinstance(given, str) and given else ".")
        secret_form = _secret_tool_read(tool, tool_input, here, env)
        if secret_form is not None:
            if vault is not None:
                _record_hook_skip(vault, secret_form, mode)
            return _deny_skip_form(secret_form)
    if vault is None:
        return None  # not a Scout vault: nothing here is the KB
    cwd = _cwd(payload, vault)
    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            raise ValueError("Bash call without a command")
        from scout.kb import hook_paths
        from scout.kb.live_run import (
            ARCHIVE,
            COMMAND_WORD_FORM,
            DELEGATE_FORM,
            HOME_FORM,
            IS_DIR,
            KB_READ,
            PLANTED,
            RESOLVED,
            SCRIPT,
            SCRIPT_PLAIN,
            TREE,
            TRUSTED_SCRIPT,
            UNRESOLVED_READ,
            denied_word,
            even_dollar_escape,
            expansion_escape,
            run_escape,
        )

        if hook_paths.names_agy_server_env(command):
            return _deny_agy_server()  # before the path checks (runtime-agnostic Phase 2A.3)

        def resolve(raw: str) -> str | None:
            """The path a word names, with the environment's variables put in; None when the shell fills in
            part of it the gate can't know (a substitution, a variable neither the command nor the run sets)."""
            text = _PARAM.sub(lambda m: _env_param(m, env), raw)
            text = _DIGIT_PARAMS.sub("0", _VAR.sub(lambda m: _env_value(m, env), text))
            if _LEFT_VAR.search(text) or "`" in text:
                return None
            expanded = hook_paths._expand(text, env)
            joined = expanded if os.path.isabs(expanded) else str(cwd / expanded)
            # `*/` is folders only: keep the slash a join drops, or the glob would match files too.
            return joined + "/" if text.endswith("/") and not joined.endswith("/") else joined

        def protect(raw: str, removes: bool) -> str | None:
            target = resolve(raw)
            if target is None:
                return hook_paths.UNRESOLVED  # round 3, must-fix 1: a run writes only paths the gate can read
            check = hook_paths.removes_protected if removes else hook_paths.protected_write
            # A glob writes (or removes) whatever it matches: judge each match, and the literal spelling.
            targets = _glob_targets(target)
            if targets is None:
                return hook_paths.TOO_MANY  # fail closed: a hook that times out allows the call
            for one in targets:
                found = check(one, vault, env)
                if found is not None:
                    return found
            return None

        def secret(raw: str) -> str | None:
            target = resolve(raw)
            if target is None:
                return None
            # A glob reads whatever it matches: judge each match, and the literal spelling (`.scout-in*/agents/*`).
            targets = globs(target)
            if targets is None:
                return hook_paths.TOO_MANY  # fail closed: a hook that times out allows the call
            for one in targets:
                found = hook_paths.secret_read(one, env) or hook_paths.agent_text_read(one, vault, env)
                if found is not None:
                    return found
            return None

        def kb_read(raw: str, how: str) -> str | None:
            """A reading command's file, as the shell hands it over: a KB note (after its glob, if any), or a path
            the gate can't work out (a substitution, a variable the command doesn't set, unseen xargs input).
            ``how`` (live_run.KB_READ_HOW): a "file" reader never reads a KB folder it's given (``cat action-items/*``
            only prints an error for ``context/``), a "folder" reader does, and for "covers" (an xargs lister's root)
            a folder holding the KB counts too. "dest" is no read: KB_READ when a copy's target is in the KB, and
            None for one outside it or one the gate can't work out (nothing is recorded)."""
            target = resolve(raw)
            if how == "dest":
                if target is None:
                    return None
                rels = (_vault_rel(vault, paths.resolve_path(one)) for one in globs(target) or [target])
                return KB_READ if any(rel is not None and rel != "." and is_kb_path(rel) for rel in rels) else None
            if how == IS_DIR:  # whether a word names a folder (live_run.IS_DIR)
                return IS_DIR if target is not None and os.path.isdir(target) else None
            if how == TREE:  # a folder a command copies or links whole (live_run.TREE)
                return _judge_tree(target)
            if how == ARCHIVE:  # an archive a command extracts, and where (live_run.ARCHIVE)
                return _judge_archive(raw)
            if how in (SCRIPT, SCRIPT_PLAIN):  # the script file an interpreter runs (live_run.SCRIPT)
                return _judge_script(target, trustable=how == SCRIPT)
            if how == "kb_edit":  # an interpreter's edit of KB notes (live_run.KB_EDIT); ``raw``: how many it writes
                if DENY_INTERPRETER_KB_EDITS:
                    return KB_READ
                kb, _, outside = raw.partition(":")
                edits.append((int(kb) if kb.isdigit() else 1, int(outside) if outside.isdigit() else 0))
                return None
            if target is None:
                if DENY_UNRESOLVED_READS:
                    return UNRESOLVED_READ
                unresolved.add(_unresolved_category(raw))
                return None
            targets = globs(target)
            if targets is None:
                # Too many matches to judge: refused wherever the glob starts, since a match past the cap may be a
                # symlink into the vault (`/tmp/x/*/*/*` behind decoys).
                return hook_paths.TOO_MANY
            for one in targets:
                here = paths.resolve_path(one)
                rel = _vault_rel(vault, here)
                if rel is None:
                    if how == "covers" and vault.resolve().is_relative_to(here):
                        return KB_READ  # a folder above the vault
                elif rel != "." and is_kb_path(rel):
                    if how != "file" or not os.path.isdir(here):
                        return KB_READ
                elif how == "covers" and (rel == "." or any(d.startswith(rel + "/") for d in KB_DIRS)):
                    return KB_READ
            return None

        def _judge_tree(target: str | None) -> str | None:
            """KB_READ for a copy or link of a folder that holds a link into or above a KB folder
            (scout.kb.planted_links); PLANTED when it can't tell (the rest of the command reads nothing below where
            it lands); else None."""
            from scout.kb.planted_links import tree_reaches_kb

            if target is None:
                return PLANTED
            found = tree_reaches_kb(paths.resolve_path(target), vault)
            return KB_READ if found else PLANTED if found is None else None

        def _judge_archive(raw: str) -> str | None:
            """As _judge_tree, for an archive extracted into a folder (``raw``: the archive, NUL, the folder)."""
            from scout.kb.planted_links import archive_reaches_kb

            word, _, dest = raw.partition("\0")
            target = resolve(word)
            if target is None or word.rstrip("/").endswith("/-") or not dest:
                return PLANTED
            found = archive_reaches_kb(paths.resolve_path(target), Path(dest), vault)
            return KB_READ if found else PLANTED if found is None else None

        def _judge_script(target: str | None, *, trustable: bool) -> str | None:
            """TRUSTED_SCRIPT for Scout's own script run bare (``trustable``: live_run._bare_run;
            scout.kb.trusted_scripts), noted as a trusted run; else None, noting the run of it: one in the vault (not a
            KB file: that one's read is judged as a file) as a vault script, any other as a program_path.
            DENY_UNRESOLVED_READS denies one that isn't Scout's own."""
            from scout.kb.trusted_scripts import trusted_script

            here = None if target is None else paths.resolve_path(target)
            if here is not None and trustable and trusted_script(here, vault, env):
                scripts.setdefault(TRUSTED_SCRIPT_RUN, set()).add(str(here))
                return TRUSTED_SCRIPT
            if DENY_UNRESOLVED_READS:
                return UNRESOLVED_READ
            rel = None if here is None else _vault_rel(vault, here)
            if rel is None:
                unresolved.add("program_path")
            elif rel != "." and not is_kb_path(rel):
                scripts.setdefault(VAULT_SCRIPT, set()).add(str(here))
            return None

        memo: dict[str, list[str] | None] = {}
        unresolved: set[str] = set()
        scripts: dict[str, set[str]] = {}  # category -> the scripts it runs, resolved (_judge_script)
        # each interpreter edit of KB notes the command runs: how many KB files it writes, and how many files outside
        # the KB it rewrites in place alongside them
        edits: list[tuple[int, int]] = []
        unresolved_words: set[str] = set()

        def command_word(kind: str) -> str | None:
            if DENY_UNRESOLVED_COMMAND_WORDS:
                return denied_word(kind)
            unresolved_words.add(kind)
            return None

        def globs(target: str) -> list[str] | None:
            if target not in memo:
                memo[target] = _literal_globs(target)
            return memo[target]

        escape = (
            expansion_escape(command)
            or run_escape(command, protect=protect, secret=secret, kb_read=kb_read, command_word=command_word)
            or even_dollar_escape(command)
        )
        if escape == "env":
            return _deny_run_env()
        if escape == HOME_FORM:
            return _deny_home()
        if escape == KB_READ:
            return _deny_bash()
        if escape == UNRESOLVED_READ:
            return _deny_unresolved_read()
        if escape == DELEGATE_FORM:
            return _deny_delegate_write()
        if escape == "detach":
            return _deny_detach()
        if escape is not None and escape.startswith(COMMAND_WORD_FORM):
            _record_hook_skip(vault, escape, mode)
            return _deny_command_word(escape)
        if escape is not None:
            _record_hook_skip(vault, escape, mode)
            return _deny_skip_form(escape)
        flagged = raw_kb_read(command, in_kb=_in_kb(cwd, vault), cwd=str(cwd), vault=str(vault), env=env) or any(
            raw_kb_read(text, in_kb=_in_kb(cwd, vault), cwd=str(cwd), vault=str(vault), env=env)
            for text in list(RESOLVED)  # a program named at run time, as the gate filled it in
        )
        if flagged:
            return _deny_bash()
        if scripts:
            unresolved |= _first_in_run(env, payload.get("session_id"), scripts)
        if unresolved:
            _record_unresolved_read(vault, sorted(unresolved), mode)
        if edits:
            _record_kb_edit(vault, sum(kb for kb, _ in edits), sum(outside for _, outside in edits), mode)
        if unresolved_words:
            _record_unresolved_command_word(vault, sorted(unresolved_words), mode)
        return None
    if tool in ("Grep", "Glob"):
        raw = tool_input.get("path")
        root = _target(raw, cwd) if isinstance(raw, str) and raw else cwd
        if _in_kb(root, vault) or (_covers_kb(root, vault) and filter_reaches_kb(tool, tool_input)):
            return _deny_search(tool)  # the KB's own rule speaks first: it covers the copies too
        return _deny_agent_text_read(tool, tool_input, cwd, vault, env, mode)
    raw = tool_input.get("file_path")
    if not isinstance(raw, str) or not raw:
        raise ValueError("Read call without a file_path")
    target = _target(raw, cwd)
    agent_deny = _deny_agent_text_read(tool, tool_input, cwd, vault, env, mode)
    if agent_deny is not None:
        return agent_deny
    from scout.kb.reader import delegate_id

    if delegate_id(reader) is not None:
        return _delegate_read(vault, target, reader)
    rel = _rel(target, vault)
    if rel is None or not is_kb_note_path(rel):
        return None
    from scout.kb.privacy import FULL_READERS

    return None if reader in FULL_READERS else _deny_read()


def _literal_globs(target: str) -> list[str] | None:
    """:func:`_glob_targets` for a path whose quoted characters live_run marked (``UNSHIELD``): each is matched as
    itself, and the spelling judged is the literal one."""
    from scout.kb.live_run import UNSHIELD

    if not any(c in UNSHIELD for c in target):
        return _glob_targets(target)
    literal = "".join(UNSHIELD.get(c, c) for c in target)
    if not glob.has_magic(target):
        return [literal]
    escaped = "".join(glob.escape(UNSHIELD[c]) if c in UNSHIELD else c for c in target)
    found = _glob_targets(escaped)
    return None if found is None else [literal, *found[1:]]


GLOB_BUDGET_S = 2.0  # how long a glob in a command may take to expand; the hook itself times out at 15 s
GLOB_CAP = 256  # matches judged per glob; more refuses the call
GLOB_WILD_PARTS = 3  # wildcard path components a glob may have before it is refused unexpanded


def _glob_targets(target: str) -> list[str] | None:
    """The literal spelling and every match of ``target``, or None when it can't be judged in time: more than
    :data:`GLOB_WILD_PARTS` wildcard components (``/*/*/*/*/*/zz`` walks the whole disk without matching), more
    than :data:`GLOB_CAP` matches, or longer than :data:`GLOB_BUDGET_S` to expand. None is a refusal: a hook that
    runs past its timeout lets the call through, so the gate must never wait that long."""
    if not glob.has_magic(target):
        return [target]
    if sum(1 for part in target.split("/") if glob.has_magic(part)) > GLOB_WILD_PARTS:
        return None
    import itertools
    import threading

    found: list[str] = []
    over = threading.Event()

    def expand() -> None:
        for match in itertools.islice(glob.iglob(target, recursive=True), GLOB_CAP + 1):  # zsh: `**/` recurses
            found.append(match)
        if len(found) > GLOB_CAP:
            over.set()

    worker = threading.Thread(target=expand, daemon=True)  # a walk that never yields can't hold the hook
    worker.start()
    worker.join(GLOB_BUDGET_S)
    if worker.is_alive() or over.is_set():
        return None
    return [target, *sorted(found)]


# A `$` the shell would still expand: before a name, `{`, `(` or `[`. One before `]`, `/` or the end, or inside a
# glob bracket (`[a$]`), is the character itself.
_LEFT_VAR = re.compile(r"\$(?=[A-Za-z_{(\[])")


def _env_param(m: re.Match[str], env: Mapping[str, str]) -> str:
    """``${NAME:-word}``, ``${NAME%pattern}`` … for a NAME live_run left: from the run's environment, unset if not
    there. A placeholder's name, or a form the gate can't work out, stays as written (unresolved)."""
    from scout.kb.live_run import param_value

    name = m[1]
    if name.startswith("__scout_"):
        return m[0]
    found = param_value(env.get(name), m[2] or m[4], m[3] if m[2] else m[5])
    return m[0] if found is None else found


def _env_value(m: re.Match[str], env: Mapping[str, str]) -> str:
    """A ``$NAME`` live_run left as written: the run's environment value, when it has one."""
    name = m[1] or m[2]
    return env[name] if name != _SUBST_NAME and name in env else m[0]


def _secret_tool_read(tool: str, tool_input: Mapping[str, Any], cwd: Path, env: Mapping[str, str]) -> str | None:
    """A run's Read of one of Scout's secrets, or a Grep/Glob that searches them (the Telegram two excepted)."""
    from scout.kb import hook_paths

    def full(raw: str) -> str:
        expanded = hook_paths._expand(raw, env)
        return expanded if os.path.isabs(expanded) else str(cwd / expanded)

    if tool == "Read":
        raw = tool_input.get("file_path")
        return hook_paths.secret_read(full(raw), env) if isinstance(raw, str) and raw else None
    raw = tool_input.get("path")
    root = full(raw) if isinstance(raw, str) and raw else str(cwd)
    if hook_paths.secret_read(root, env) is not None:
        return hook_paths.SECRETS
    filters = " ".join(str(tool_input.get(k) or "") for k in ("glob", "pattern"))
    if hook_paths.holds_secrets(root, env) and "scout-secrets" in filters.casefold():
        return hook_paths.SECRETS
    return None


# What a Grep/Glob filter must not be able to match: a copy, its crash-temp, or a ledger, as paths under the
# searched folder would read. A filter is judged by matching these, never by spelling (``*.js?n`` is ``*.json``).
_AGENT_TEXT_SAMPLES = (
    ".scout-inbox/agents/d/01JD5Z0000000000000000ABCD.json",
    ".scout-inbox/agents/d/.01JD5Z0000000000000000ABCD.json.1.tmp",
    ".scout-inbox/agents/d/taken.ledger",
    "agents/d/01JD5Z0000000000000000ABCD.json",
    "d/01JD5Z0000000000000000ABCD.json",
    "01JD5Z0000000000000000ABCD.json",
    "taken.ledger",
)


def _filter_reaches_copies(pattern: str) -> bool:
    import fnmatch

    from scout.kb.lint_config import glob_match

    if re.search(r"inbox|agents", pattern, re.IGNORECASE):
        return True
    for one in _braces(pattern):  # `*.{json,ledger}`: Claude Code's Glob expands braces
        for sample in _AGENT_TEXT_SAMPLES:
            name = sample.rsplit("/", 1)[-1]
            if fnmatch.fnmatch(sample, one) or fnmatch.fnmatch(name, one) or glob_match(one, sample):
                return True
    return False


def _braces(pattern: str, limit: int = 64) -> list[str]:
    """``a{b,c}d`` as ``abd`` and ``acd``, nested braces included, at most ``limit`` alternatives (the rest are
    dropped: a filter with more than that is judged by what fits, the first ones)."""
    m = re.search(r"\{([^{}]*)\}", pattern)
    if m is None:
        return [pattern]
    out: list[str] = []
    for alt in m[1].split(","):
        out += _braces(pattern[: m.start()] + alt + pattern[m.end() :], limit)
        if len(out) >= limit:
            break
    return out[:limit]


def _deny_agent_text_read(
    tool: str, tool_input: Mapping[str, Any], cwd: Path, vault: Path, env: Mapping[str, str], mode: str | None
) -> str | None:
    form = _agent_text_tool_read(tool, tool_input, cwd, vault, env)
    if form is None:
        return None
    _record_hook_skip(vault, form, mode)
    return _deny_skip_form(form)


def _agent_text_tool_read(
    tool: str, tool_input: Mapping[str, Any], cwd: Path, vault: Path, env: Mapping[str, str]
) -> str | None:
    """A run's Read of an agent's copy, or a Grep/Glob that searches the copies (spec §7.1b: agent text never
    reaches a run). A search from a folder above them counts when it has no filter or one that could reach them."""
    from scout.kb import hook_paths

    def full(raw: str) -> str:
        expanded = hook_paths._expand(raw, env)
        return expanded if os.path.isabs(expanded) else str(cwd / expanded)

    if tool == "Read":
        raw = tool_input.get("file_path")
        return hook_paths.agent_text_read(full(raw), vault, env) if isinstance(raw, str) and raw else None
    raw = tool_input.get("path")
    root = full(raw) if isinstance(raw, str) and raw else str(cwd)
    if hook_paths.agent_text_read(root, vault, env) is not None:
        return hook_paths.AGENT_TEXT
    if not hook_paths.holds_agent_text(root, vault, env):
        return None
    pattern = str(tool_input.get("pattern" if tool == "Glob" else "glob") or "").strip()
    if (tool == "Grep" and not pattern) or _filter_reaches_copies(pattern):
        return hook_paths.AGENT_TEXT
    return None


def _decide_write(
    payload: Mapping[str, Any], tool: str, tool_input: Mapping[str, Any], mode: str | None, env: Mapping[str, str]
) -> str | None:
    """A run's file write into what decides which hooks run (Phase 1b; scout.kb.hook_paths) is denied."""
    from scout.kb.hook_paths import _expand, protected_write

    key = "notebook_path" if tool == "NotebookEdit" else "file_path"
    raw = tool_input.get(key)
    if not isinstance(raw, str) or not raw:
        raise ValueError(f"{tool} call without a {key}")
    vault = session_vault(payload)
    if vault is not None:
        cwd = _cwd(payload, vault)
    else:
        given = payload.get("cwd")
        cwd = paths.resolve_path(given if isinstance(given, str) and given else os.getcwd())
    p = Path(_expand(raw, env))
    form = protected_write(p if p.is_absolute() else cwd / p, vault, env, file_tool=True)  # resolves symlinks itself
    if form is None:
        return None
    if vault is not None:
        _record_hook_skip(vault, form, mode)
    return _deny_skip_form(form)


def _vault_rel(vault: Path, target: Path) -> str | None:
    """``target``'s canonical vault-relative path, ``"."`` for the vault itself, None when outside it.

    Decided by file identity, not spelling: on a case-insensitive disk ``/Users/x/SCOUT/Trading/…``
    is inside ``/Users/x/Scout``, so the ancestor that is the vault is found with ``samefile``, and
    the rest takes each existing component's on-disk name (``normalize_rel``), so ``.GIT`` is ``.git``.
    """
    from scout.kb.privacy import normalize_rel

    for anc in (target, *target.parents):
        try:
            if os.path.samefile(anc, vault):
                tail = target.relative_to(anc).parts
                break
        except OSError:
            continue
    else:
        return None
    if not tail:
        return "."
    try:
        return normalize_rel(vault, vault.joinpath(*tail))
    except ValueError:
        return "."


def _delegate_read(vault: Path, target: Path, reader: str) -> str | None:
    """A delegate (#550 §4.1) Reads only a vault file ``scoutctl kb`` would show it, KB note or not.

    The vault itself, ``.git/``, a missing file and a hidden one get the same deny, so a deny
    never says whether a file exists. A path outside the vault isn't this gate's to decide.
    """
    from scout.kb.privacy import label_file, load_policy, visible_to

    rel = _vault_rel(vault, target)
    if rel is None:
        return None
    if rel == "." or ".git" in rel.split("/") or not (vault / rel).is_file():
        return _deny_delegate_read()
    policy = load_policy(vault)
    return None if visible_to(label_file(vault, rel, policy), reader, policy) else _deny_delegate_read()


def _deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def run(
    *, stdin: IO[str] | None = None, env: Mapping[str, str] | None = None, defer_audit: bool = False
) -> dict[str, Any] | None:
    """Read one PreToolUse payload; return the deny decision, or None to allow.

    The audit rows a deny queues are written before returning, unless ``defer_audit`` (main: it prints the
    decision first, then calls :func:`flush_audit`).
    """
    try:
        return _run(stdin=stdin, env=env)
    finally:
        if not defer_audit:
            flush_audit()


def _run(*, stdin: IO[str] | None, env: Mapping[str, str] | None) -> dict[str, Any] | None:
    from scout.kb.reader import is_scheduled, resolve_reader

    env = os.environ if env is None else env
    if not is_scheduled(env):
        return None  # the owner's own session: never gated
    src = stdin if stdin is not None else sys.stdin
    try:
        payload = json.load(src)
        if not isinstance(payload, dict):
            raise ValueError("payload is not an object")
        reader = resolve_reader(None, env)
        reason = decide(payload, reader=reader, mode=env.get("SCOUT_MODE") or reader, env=env)
    except Exception as exc:  # noqa: BLE001 — a run fails closed
        reason = (
            f"{MARK} Scout's KB read gate could not check this call ({type(exc).__name__}), so it is blocked in "
            f"this scheduled run. {_REPLACEMENT}"
        )
    return None if reason is None else _deny(reason)


# Below every kb-read-gate / kb-write-gate matcher's timeout in hooks.json (15 s; a test keeps it so). Claude Code
# treats a hook that times out as an allow, so a gate a run makes slow (hundreds of paths, a git that blocks on a
# FIFO) must deny before that happens, and so must a hang after the decision was printed.
WATCHDOG_S = 8


def _on_watchdog(_signum: int, _frame: object) -> None:
    os.write(2, f"{MARK} Scout's gate took too long to check this call, so it is blocked.\n".encode())
    os._exit(2)


def main() -> int:
    """CLI entry point: scoutctl hook kb-read-gate (and kb-write-gate). The decision goes out before any audit."""
    armed = hasattr(signal, "SIGALRM")
    previous = signal.signal(signal.SIGALRM, _on_watchdog) if armed else None
    if armed:
        signal.alarm(WATCHDOG_S)
    try:
        decision = run(defer_audit=True)
        if decision is not None:
            sys.stdout.write(json.dumps(decision) + "\n")
            sys.stdout.flush()
        flush_audit()  # still under the watchdog: a hang here ends in a block, not a timeout
    finally:
        if armed:  # disarmed on the way out, so a caller in the same process (a test) isn't killed later
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
    return 0
