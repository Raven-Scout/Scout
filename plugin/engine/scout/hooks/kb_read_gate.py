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
    tells the session the note's privacy label instead. A note an agent filed under ``knowledge-base/from-agents/``
    is denied until the owner accepts it, however the file is named; so is a shell command that copies one within the
    KB or hands one to a script, a git call that prints one (:mod:`scout.kb.agent_git`), and any read of the owner's
    note graph snapshot (``.scout-cache/relate/full-*``), which holds their text. Otherwise only a reader that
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
Grep/Glob, which can search the vault with no path at all). For a Read it starts
when the reader is neither ``owner`` nor ``autonomous``, when the payload names
Scout's secrets or the like, and in a vault with a ``from-agents/`` folder, where
a link or the session's cwd can lead into it without the payload naming it.

In a run this fails closed: a payload that can't be read, or a gate that
errors, denies the call. Outside a run it never denies.

The classifier (:mod:`scout.kb.raw_read`) is shared with the eval harness's ``privacy_hygiene`` check, so
what the gate denies and what the eval counts are one definition.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import glob
import json
import os
import posixpath
import re
import signal
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from scout import error_log, paths
from scout.kb.live_run import (
    _DIGIT_PARAMS,
    _PARAM,
    _SUBST_NAME,
    _VAR,
    FOLLOWS,
    HOLDS,
    MATCH,
    MATCH_FOLDER,
    MATCH_NAME,
    NAMES,
    PREFIX,
    TREE,
    FoundWrite,
    WriteKind,
)
from scout.kb.raw_read import KB_DIRS, filter_reaches_kb, fold, is_kb_note_path, is_kb_path, raw_kb_read
from scout.kb.shell_syntax import python_glob
from scout.kb.unaccepted import agent_folders, unaccepted_paths

if TYPE_CHECKING:
    from scout.kb.git_read import GitRead
    from scout.kb.privacy import Policy

GATE = "kb-read-gate"
# The most of a run script's text the gate reads to judge it as the program it is (live_run.SCRIPT_TEXT).
MAX_SCRIPT_TEXT = 256 * 1024
MARK = f"[scout:{GATE}]"
_LOCAL_ONLY_FORM = "local-only"
_LOCAL_ONLY_GIT_FORM = "local-only-git"
_OTHER_AGY_CONV_FORM = "other-agy-conversation"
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
        "To change a note, Read it and Edit it, or change it by rule with `scripts/scoutctl kb edit <path> --ops -`. "
        "To check a note's line lengths and the rest of the KB's rules, stage it and run "
        "`scripts/scoutctl kb lint --staged`. "
        "To search other folders, name one outside the KB "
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
        f"{MARK} A scheduled run doesn't set, unset or blank SCOUT_MODE, SCOUT_READER, SCOUT_AGENT_RUNTIME or "
        "SCOUT_DATA_DIR, or clear its environment: they say this session is a scheduled run and not the owner. "
        "Commit with `scripts/git-safe-commit.sh` as usual; if a check refuses the commit, follow what it says."
    )


def _deny_local_only() -> str:
    return f"{MARK} Local-only paths are withheld from non-Anthropic runs, so this run can't read them (spec §8.4)."


def _deny_local_only_git() -> str:
    return (
        f"{MARK} A scheduled run on this runtime can't inspect local-only paths or commit subjects with raw git. "
        "Use `scoutctl kb delta` or `scoutctl kb git status` instead."
    )


def _deny_local_only_search(tool: str) -> str:
    return (
        f"{MARK} Scheduled non-Anthropic runs don't {tool} inside local-only folders or files: "
        "local-only paths are withheld from non-Anthropic runs (spec §8.4)."
    )


def _deny_tier_l_read() -> str:
    return (
        f"{MARK} A scheduled run on this runtime can't open a knowledge-base note directly: Scout can't label "
        "what it shows. Read it with `scoutctl kb read <path>` (or `scoutctl kb search`) instead."
    )


def _deny_other_agy_conversation() -> str:
    return f"{MARK} A scheduled run doesn't read or search another Antigravity conversation or brain folder."


def _has_post_tool_context(vault: Path, env: Mapping[str, str]) -> bool:
    """Whether the active runtime supports PostToolUse context (Tier F), by registered adapter capabilities."""
    from scout.agent_runtimes import gate_probe, registry
    from scout.agent_runtimes.base import Capability

    if registry.ENV_VAR not in env:
        return True  # unset keeps existing Claude Code runs unchanged
    raw = (env.get(registry.ENV_VAR) or "").strip()
    if not raw:
        return False  # empty SCOUT_AGENT_RUNTIME fails closed, matching is_non_anthropic_env
    try:
        rt = registry.get(raw.lower())
    except KeyError:
        return False  # unknown runtime counts as non-Anthropic / Tier L (fail closed)
    if rt.id == "claude-code":
        cached = gate_probe.read_cache(vault)
        return True if cached is None else cached.ok
    return Capability.POST_TOOL_CONTEXT in rt.capabilities(vault, Path(rt.id), None)


def _local_only_hit(vault: Path, target_str: str, policy: Policy, *, covers: bool = False) -> bool:
    """Whether *target_str* (or what it covers, when *covers* is True) reaches a local-only path."""
    from scout.kb.privacy import dir_covers_local_only, path_is_local_only

    here = paths.resolve_path(target_str)
    rel = _vault_rel(vault, here)
    if rel is None:
        return (
            covers
            and paths.resolve_path(vault).is_relative_to(here)
            and dir_covers_local_only(".", policy, vault=vault)
        )
    if rel == ".":
        return covers and dir_covers_local_only(".", policy, vault=vault)
    return path_is_local_only(rel, policy) or (covers and dir_covers_local_only(rel, policy, vault=vault))


def _local_only_samples(policy: Policy) -> list[str]:
    """Representative vault-relative paths matched by *policy*'s local-only globs (sync_allow carved out)."""
    from scout.kb.privacy import path_is_local_only

    samples: list[str] = []
    for raw_glob in (*policy.local_only, *policy.local_only_always):
        norm = raw_glob.lstrip("/")
        if not norm:
            continue
        forms = [norm]
        if norm.endswith("/**"):
            base = norm[:-3]
            forms += [f"{base}/__probe__.md", f"{base}/__sub__/__probe__.md", f"{base}/__probe__"]
        elif norm.startswith("**/"):
            tail = norm[3:]
            forms += [tail, f"__probe__/{tail}"]
        for candidate in forms:
            cand = candidate.replace("**", "__sub__").replace("*", "__probe__").replace("?", "a")
            cand = re.sub(r"\[[^\]]*\]", "a", cand)
            if cand and path_is_local_only(cand, policy) and cand not in samples:
                samples.append(cand)
    return samples


def _filter_reaches_local_only(
    root: Path, vault: Path, tool: str, tool_input: Mapping[str, Any], policy: Policy
) -> bool:
    """Whether a Grep/Glob call at *root* reaches any local-only path in *vault* under *policy*."""
    import fnmatch

    from scout.kb.privacy import dir_covers_local_only, path_is_local_only

    rel_root = _rel(root, vault)
    if rel_root is None and not vault.is_relative_to(root):
        return False
    if rel_root is not None and rel_root != ".":
        if path_is_local_only(rel_root, policy) or path_is_local_only(f"{rel_root}/__probe__", policy):
            return True
    text = str(tool_input.get("pattern" if tool == "Glob" else "glob") or "").strip()
    included = [g for g in _filter_pieces(text) if not g.startswith("!")]
    if not included:
        return _local_only_hit(vault, str(root), policy, covers=True)
    resolved_vault = paths.resolve_path(vault)
    samples = _local_only_samples(policy)
    patterns = [python_glob(form) for one in included for form in _filter_forms(one, str(root))]
    for sample in samples:
        full_sample = str(resolved_vault / sample)
        if any(fnmatch.fnmatch(full_sample, pat) for pat in patterns):
            return True
    check_dir = "." if rel_root is None else rel_root
    if dir_covers_local_only(check_dir, policy, vault=vault) and os.path.isdir(root):
        seen = 0
        for folder, _dirs, files in os.walk(root):
            for name in files:
                seen += 1
                if seen > GIT_GLOB_CAP:
                    return True
                full_path = os.path.join(folder, name)
                rel_f = _rel(Path(full_path), vault)
                if rel_f is not None and path_is_local_only(rel_f, policy):
                    if any(fnmatch.fnmatch(full_path, pat) for pat in patterns):
                        return True
    return False


def _agy_conv_roots(env: Mapping[str, str]) -> list[tuple[Path, bool]]:
    """Every ``.gemini/antigravity-cli/{conversations,brain}`` root across homes; ``(path, in_env_home)``."""
    from scout.kb import hook_paths

    env_home_raw = env.get("HOME")
    env_home = paths.resolve_path(env_home_raw) if env_home_raw else None
    out: list[tuple[Path, bool]] = []
    for home in hook_paths.homes(env):
        in_env_home = env_home is not None and paths.resolve_path(home) == env_home
        for sub in ("conversations", "brain"):
            out.append((paths.resolve_path(home / ".gemini" / "antigravity-cli" / sub), in_env_home))
    return out


def _other_agy_conversation(
    target: str | Path, env: Mapping[str, str], *, conv_id: str | None = None, covers: bool = False
) -> bool:
    """Whether *target* reads/lists another Antigravity conversation or brain folder (findings §7.2)."""
    from scout.agent_runtimes.registry import is_non_anthropic_env
    from scout.kb import hook_paths

    if not is_non_anthropic_env(env):
        return False
    here = paths.resolve_path(target)
    for base, in_env_home in _agy_conv_roots(env):
        if here == base:
            return True
        if here.is_relative_to(base):
            if in_env_home and conv_id:
                first = here.relative_to(base).parts[0]
                if first == conv_id or (base.name == "conversations" and first == f"{conv_id}.pb"):
                    continue
            return True
        if covers and base.is_relative_to(here):
            return True
    env_home_raw = env.get("HOME")
    env_home = paths.resolve_path(env_home_raw) if env_home_raw else None
    for home in hook_paths.homes(env):
        agent_homes = paths.resolve_path(home / hook_paths.AGENT_HOMES_DIR)
        if here.is_relative_to(agent_homes) and (env_home is None or not here.is_relative_to(env_home)):
            parts = here.relative_to(agent_homes).parts
            if "conversations" in parts or "brain" in parts:
                return True
            if covers and os.path.isdir(here):
                return True
    return False


def _filter_reaches_agy_conv(form: str, env: Mapping[str, str], *, conv_id: str | None = None) -> bool:
    """Whether a Grep/Glob filter *form* reaches another Antigravity conversation/brain sample path."""
    import fnmatch

    from scout.agent_runtimes.registry import is_non_anthropic_env

    if not is_non_anthropic_env(env):
        return False
    pat = python_glob(form)
    for base, in_env_home in _agy_conv_roots(env):
        other = "__other_conv__" if not in_env_home or conv_id != "__other_conv__" else "__other_conv_2__"
        samples = (
            [str(base / f"{other}.pb"), str(base / other / "state.pb")]
            if base.name == "conversations"
            else [str(base / other / "task.md")]
        )
        if any(fnmatch.fnmatch(s, pat) for s in samples):
            return True
    return False


def _deny_home() -> str:
    return (
        f"{MARK} A scheduled run doesn't set, unset or export HOME, or set a variable whose name it builds at run "
        "time (`export $v=…`, `read $v`): what `~` and `$HOME` name decides which files this gate protects. Use the "
        "paths as they are, and name the variables you set; Scout's commands find their own folders."
    )


def _deny_agy_server() -> str:
    return (
        f"{MARK} A scheduled run doesn't use the ANTIGRAVITY_* variables or agentapi (the agent CLI's local server "
        "address, token and client): that server isn't proven to go through Scout's checks. Use the session's own "
        "tools."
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
        "keys or which may read as the owner (`scoutctl delegate link|unlink|key|trust-state|trust|untrust`), "
        "or pull, apply, revert or review their "
        "inboxes (`scoutctl inbox pull|apply|revert|sync|review`): those are the owner's, or the schedule "
        "tick's own step between runs. `scoutctl delegate sync` and `status` are fine. If one of these is "
        "needed, say so in the run notes."
    )


def _deny_lab_owner_verb() -> str:
    return (
        f"{MARK} A scheduled run never acts as the owner in the Lab: `scoutctl lab approve|reject|pause|resume|close|"
        "reopen|veto` and `lab experiment stop` are the owner's, and a run's comments are Scout's own "
        "(`scoutctl lab comment … --author scout`; relaying an inbox line, add `--relayed-from inbox.md`)."
    )


def _deny_engine_owner() -> str:
    return (
        f"{MARK} A scheduled run doesn't promote, discard, list or inspect staged engine branches "
        "(`scoutctl engine promote|discard|list|inspect`): sending a branch to Scout's public repository is the "
        "owner's step. "
        "Stage it with `scripts/scoutctl engine push <name>` and name the branch in your wrap notification."
    )


def _deny_hook_skip(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't skip or redirect git's commit hooks ({form}): their checks are what keep "
        "private and shared notes apart. Commit with `scripts/git-safe-commit.sh` in the vault, and with a plain "
        "`git commit -m` only in an engine-change clone in `~/.scout-worktrees` (git-setup's flow; else describe the "
        "change in the wrap notification). If a hook refuses the commit, fix what it reports; if you can't, leave "
        "the file uncommitted and say so in the run notes."
    )


def _deny_agent_settings(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't write the agent's settings or hook config ({form}): those files decide "
        "which of Scout's checks run, for this run and every later one. Leave them as they are; if they need a "
        "change, say so in the run notes for the owner."
    )


def _deny_plugin_folder(form: str) -> str:
    return (
        f"{MARK} A scheduled run can't change the folders Claude Code loads plugins from ({form}): what is there takes "
        "part in every later run. If a plugin needs a change, say so in the run notes for the owner."
    )


def _deny_engine(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't change {form}, which start each run and run Scout's checks. If something "
        "there needs a change, say so in the run notes for the owner; engine changes go through the engine repo."
    )


def _deny_git_dir(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't write into a git folder or git's own files ({form}) with a file tool or "
        "the shell: the vault's, another repository's, or any folder shaped like one (a `HEAD` beside `objects/` "
        "and `refs/`). git's hooks and config live there. Use git commands, and in the vault commit with "
        "`scripts/git-safe-commit.sh`; if this folder isn't a repository, write somewhere else."
    )


def _deny_built_command(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, a program doesn't start {form} (an argument list from variables, joins or its "
        "operands) when the command names git, a knowledge-base/ path or a file that decides Scout's checks: the gate "
        "can't tell what it runs. Spell the command out as a list of literals, or run it from the shell."
    )


def _deny_eval_text(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, text a shell parses again (`eval`'s words, a nested shell's `-c` program or "
        "stdin, a here-string, unquoted here-document or `>(…)` that feeds a shell, written only by echo, printf, cat "
        "or tee, `trap`, `emulate -c`, `env -S`; a `coproc` "
        "can't be a shell or an interpreter) expands only "
        "numbers, HOME, USER, TMPDIR and variables the command sets to plain literal text, with no quote, operator, "
        f"glob or `$` ({form}): any other value, such as a command's output, `read` input, a positional parameter, "
        "PWD or a file name from a glob, may hold code the gate never saw. Single-quote the program so the value "
        "stays data (`bash -c 'echo \"$v\"'`, `eval 'echo \"$v\"'`), pass the value as an argument "
        "(`bash -c '…' _ \"$v\"`; behind find or xargs, `sh -c '…\"$1\"' _ {}`, never `{}` in the program), quote "
        "a glob in `eval`'s words, quote a script's path (`bash \"$f\"`: unquoted, `$f` may split into `-c` and a "
        "program) and set it in the command to a path (`f=scripts/x.sh`) before giving it arguments or stdin, since "
        "`\"$f\"` may be `-c` or `-s`; quote the here-document's word (`<<'EOF'`), or spell any command out where it "
        "runs."
    )


def _deny_sqlite(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, sqlite3 runs only what the gate can check ({form}): SQL and these dot "
        "commands on its command line, in -cmd, a here-document or text echo/printf pipes in: .tables .schema .dump "
        ".mode .headers .separator .nullvalue .width .indexes .databases .show .print .timer .changes .bail .eqp "
        ".explain .limit .timeout .dbinfo .parameter init/list/clear/unset, .import FILE TABLE, .open FILE, "
        ".output/.once FILE, and .archive -c/-t. A command that runs a program or reads a script (.shell, .system, "
        ".read, .load, -init, a `<` script, SQL piped from another command), an abbreviated or unknown dot command, "
        ".parameter set, a \\ in a double-quoted dot-command argument, edit(), load_extension(), any …_query() "
        "(sha3_query, sha1_query), fsdir or zipfile as a table, a readfile/writefile/fsdir path SQL builds, an option "
        "it doesn't list (-unsafe-testing, -key, …), XDG_CONFIG_HOME set for it, stdin the gate can't see (a group's "
        "or a subshell's here-document, an earlier exec 0<), and text on stdin with a $, a backquote, a printf format "
        "or a \\ other than \\n (even in a quoted here-document: 'C:\\path') are refused, and so are a $ or backquote "
        "in any of its words, stdin handed to it with a SQL operand or -version (it would ignore it), and a SQL "
        "operand with a line starting with a dot. Spell the SQL and the paths "
        "out on the command line. The database it opens is a write the write gate judges, unless you pass -readonly."
    )


def _deny_shield_chars(form: str) -> str:
    what, _, char = form.partition(": ")
    return (
        f"{MARK} In a scheduled run, a command can't hold {char or 'it'}, {what}: the gate marks quoted text with "
        "U+E000 to U+E006, so it can't read one as written. Some icon fonts use them; write it another way."
    )


def _deny_heredoc_unended(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, every here-document needs an end line the gate can find ({form}). Write its "
        "word plainly or quote all of it (`<<EOF`, `<<'EOF'`), and end the body with a line that is that word. "
        "A `<<` inside a word's `[…]` (`a[1<<2]=x`) is refused too: the gate can't tell it from one. So is one in "
        "a `((` that isn't arithmetic (`((cat <<EOF …) )`): bash runs its body's lines as commands, zsh doesn't. "
        "Write `( (` there. A shift in `$((…))`, `((…))` or `$[…]` is fine."
    )


def _deny_runs_files(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, a search or a pager doesn't hand the files it reads to another program ({form}): "
        "ripgrep's --pre or --hostname-bin, ugrep's --filter, --view or --config, a pager or LESSOPEN that is a shell "
        "or interpreter, or a config file that may set one. A shell there runs each file as a script, which the gate "
        "never reads. Search the files as they are (`rg PATTERN docs`, `--pre zcat` for compressed ones), and give a "
        "pager only as cat or less, or none. A file sourced in the same command (`. ./env`, a virtualenv's activate) "
        "may set those variables, before the search or, in a loop or a trap, after it; and a word that holds an "
        "expansion (a variable, a command's output, `~`, a glob such as a bare `*.md`, a brace list) or one xargs adds "
        "may become one of those options. Run the search or pager in its own command with its options spelled out, "
        'and put `--` before any file named that way (`rg PATTERN -- "$X"`, `rg PATTERN -- *.md`); give a variable '
        "pattern as `rg -e \"$p\"`, and quote a pattern (`grep -E '^#{1,3} '`). End the command xargs runs with `--` "
        "(`xargs rg PATTERN --`). In a loop over files, loop over `./*.md` (or `docs/*.md`) and quote the variable "
        '(`grep x "$f"`), or pass `--` before the files (`grep x -- $f`).'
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


def _deny_gh(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't change {form} (~/.config/gh or $GH_CONFIG_DIR: the owner's aliases and "
        "accounts; ~/.local/share/gh: extensions; or the ~/.config or ~/.local/share folder holding them): what's "
        "there runs on the owner's next `gh`. `gh` still reads them, so `gh pr list`, `gh api`, `gh alias list`, "
        "`gh config get`, `gh auth status` and the rest work as usual; a run doesn't change them with `gh alias "
        "set|delete|import`, `gh config set`, `gh auth login|logout|refresh|switch|setup-git` or `gh extension "
        "install|upgrade|remove|uninstall|create|browse`. If one needs a change, say so in the run notes for the owner."
    )


def _deny_gh_skills(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't install, update or publish agent skills ({form}): `gh skill install|add`, "
        "`update` and `publish` write a skills folder in the repository it runs in (the vault: `.agents/skills`, "
        "`.claude/skills`…) or the agents' own folders in the home folder, and an installed skill runs in the next "
        "agent session. `gh skill list`, `gh skill search`, `gh skill preview`, `update`/`publish --dry-run` and "
        "`--help` still work. If a skill should be installed, say so in the run notes for the owner."
    )


def _deny_gh_default_repo(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't set gh's default repository ({form}): `gh repo set-default` writes the "
        "repository's .git/config, which Scout's checks depend on. `gh repo set-default --view` still shows it "
        "(and `--help` its help); "
        "to aim one call at another repository, give it `-R owner/repo` (`gh pr list -R owner/repo`)."
    )


def _deny_gh_copilot(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't run {form}: `gh copilot` starts another agent, outside Scout's checks, and "
        "downloads it into gh's data folder (~/.local/share/gh) first if it isn't installed; `--remove` deletes "
        "that copy. Do the work in this session instead; `gh copilot --help` still shows its help."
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


def _deny_too_big(form: str) -> str:
    return (
        f"{MARK} This command removes or moves a folder with more below it than Scout's gate can look through for "
        f"a git repository in one call ({form}). Splitting the command doesn't help: name a narrower folder, the "
        "files or subfolders you mean to remove or move."
    )


def _deny_links_unseen(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, `ditto -x` runs as a command of its own ({form}): it writes through the folder "
        "symlinks already in its target, and Scout's gate can't see the ones an earlier step of the same command "
        "may make. Run the earlier steps first and `ditto -x` in a separate command, or extract with `unzip` or "
        "`tar`, which don't follow them."
    )


def _deny_unpacked(form: str) -> str:
    from scout.kb import hook_paths as hp

    folder = form[len(hp.UNPACKED) :].strip(" ()") or "a folder"
    return (
        f"{MARK} In a scheduled run, a shell command doesn't write inside a folder it unpacked an archive into (or "
        f"copied from another host) earlier in the same command: this one unpacked into {folder}, and what lands "
        "there, links included, can't be checked first. Write inside it in a separate command; removing a file "
        "directly in that folder (`rm out/a.tgz`) is fine."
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
# until there's data to decide on. The KB reads the gate can work out are denied either way, the operands of a
# program it has no read model for included (live_run.UNMODELLED: in a replay of 50 runs, turning this switch on
# denied 266 calls in 43 runs; judging those operands denied none).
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
# A run's git call that prints file contents from a folder, a repository or a path the gate can't work out (a
# variable or substitution in -C, --git-dir, --work-tree or a path). True denies it; off, like
# DENY_UNRESOLVED_READS, until a replay of real runs says how often it happens: recorded as `git_unresolved`.
DENY_UNRESOLVED_GIT_READS = False
# A run's git call in the vault's repository that prints file contents with no path to bound it (`git show HEAD`,
# `git diff`, `git log -p`, `git stash show -p`, `git format-patch --stdout`): it prints the KB's changes too. True
# denies it. Off: runs may do it before a commit. Recorded as `git_whole_repo`, with each subcommand in the
# event's `git_whole_repo` list. A call that prints names only (`--stat`, `--name-only`, `status`) is never counted.
DENY_GIT_WHOLE_REPO_READS = False
# What made a read unresolved, by the placeholder live_run left in its word; and the two git kinds above.
# program_path: a file a program's text opens by a path it builds at run time (awk, perl; scout.kb.other_reads), or a
# script or module run from outside the vault that isn't Scout's own. program_path:vault_script: a script in the vault
# that isn't Scout's own (scout.kb.trusted_scripts; a run may have written it). program_path:trusted_script: a script
# of Scout's own, allowed as scoutctl is but still recorded (what a script reads isn't in the command). Each script is
# recorded once per run, as long as its content stays the same (_first_in_run).
VAULT_SCRIPT = "program_path:vault_script"
# A script outside the vault and the plugin (a run's scratch file): recorded once per run, as vault scripts are.
RUN_SCRIPT = "program_path:run_script"
# A KB note handed to a script that isn't Scout's own (`python3 /tmp/x.py knowledge-base/a.md`): what it does with it
# isn't in the command. Recorded every time, not denied, unless DENY_UNRESOLVED_READS or DENY_INTERPRETER_KB_EDITS.
SCRIPT_KB_OPERAND = "script_kb_operand"
# A script of Scout's own run bare after one of the vault's own scripts in the same command: trusted, though what that
# script wrote first can't be seen. Recorded every time; DENY_UNRESOLVED_READS denies it.
TRUSTED_AFTER_VAULT_SCRIPT = "program_path:trusted_after_vault_script"
TRUSTED_SCRIPT_RUN = "program_path:trusted_script"
UNRESOLVED_CATEGORIES = (
    "xargs_input", "command_output", "unset_variable", "program_path", "git_unresolved", "git_whole_repo",
    "git_pickaxe", VAULT_SCRIPT, TRUSTED_SCRIPT_RUN, RUN_SCRIPT, SCRIPT_KB_OPERAND, TRUSTED_AFTER_VAULT_SCRIPT,
)  # fmt: skip
# How much of each day's event log _first_in_run reads back to find what a run has had recorded: a run can grow the
# log, so the read is bounded, and a record further back than this is made again.
_SCRIPTS_SEEN_TAIL = 4 << 20
UNRESOLVED_READ = "kb_read_gate.unresolved_read"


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


def _deny_anywhere(form: str) -> str:
    return (
        f"{MARK} This copy, extract or backup makes {form}: an option or a variable the gate can't see (a backup "
        "suffix from SIMPLE_BACKUP_SUFFIX, an option it doesn't know, absolute member paths) decides where it "
        "writes. Spell the option out (`--suffix=.bak`), drop it, or say in the run notes what the run needs."
    )


def _deny_secrets(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't read or change {form} (~/.scout-secrets, the owner's Hugging Face login, "
        "an agent CLI's sign-in file such as the Antigravity CLI's in ~/.gemini/antigravity-cli, in any copy): "
        "API keys and tokens. The "
        "scoutctl commands that need a key read it themselves; Telegram's token and chat id are the exception. A "
        "search, archive or recursive read of a folder that holds them (~, /) reads them too: search a narrower "
        "folder."
    )


def _deny_credentials(form: str) -> str:
    return (
        f"{MARK} A scheduled run can't read credential files ({form}: ~/.ssh's private keys, ~/.aws, ~/.gnupg, "
        "~/.kube, ~/.config/gcloud, ~/.netrc, ~/.docker/config.json, ~/.git-credentials, or where $AWS_CONFIG_FILE, "
        "$GNUPGHOME, $KUBECONFIG and the like move them), or send them anywhere. A run never needs them: the run "
        "broker pushes and clones for it, and `gh` keeps working. ~/.ssh's config, known_hosts and *.pub files stay "
        "readable. A search, archive or recursive read of a folder that holds them (~, /) reads them too: search a "
        "narrower folder."
    )


def _deny_agent_cli(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't read {form} (~/.codex, ~/.gemini, ~/.agents, ~/.grok, ~/.cursor): their "
        "sign-ins, sessions and config. A run never needs them. A search, archive or recursive read of a folder "
        "that holds them (~, /) reads them too: search a narrower folder."
    )


def _deny_keychains(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't read or change {form} (~/Library/Keychains): the owner's saved passwords, "
        "keys and logins. That covers naming the files, and `security` commands that change a keychain (add-*, "
        "delete-*, set-*, import, list-keychains -s, default-keychain -s) or print what one holds (dump-keychain, "
        "export, find-*-password -w|-g). A run never needs them: `gh` reaches its login itself and keeps working. A "
        "search, archive or recursive read of a folder that holds the keychains (~, ~/Library) reads them too: "
        "search a narrower folder."
    )


def _deny_credential_config(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't change {form} (~/.aws, ~/.docker, ~/.gnupg, ~/.kube, ~/.config/gcloud, "
        "~/.netrc, ~/.git-credentials, or where $AWS_CONFIG_FILE, $DOCKER_CONFIG, $GNUPGHOME, $KUBECONFIG or "
        "$CLOUDSDK_CONFIG move them): what's there runs as the owner on their next `aws`, `docker`, `gpg`, `kubectl` "
        "or `gcloud` (a credential_process, a credential helper or CLI plugin, a pinentry program, an exec plugin). "
        "A run doesn't need them, and `aws configure`, `docker login|context`, `gpg --import`, `kubectl config` and "
        "`gcloud auth|config` are the owner's to run. If one needs a change, say so in the run notes for the owner."
    )


def _deny_delegate_state(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't change {form} (.scout-state/delegate-mirrors.json, "
        ".scout-state/delegate-scan/, .scout-state/delegate-inbox/, .scout-state/research-pull.json): they decide "
        "what each delegate's mirror holds, which of its proposals were taken and whether research from Agnes "
        "comes home. Use `scoutctl delegate`, `scoutctl inbox` or `scoutctl repo pull-research`, outside a run."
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
        "Read the accepted ones (`scripts/scoutctl kb read`; they are marked [from-agent]); put anything new in "
        "another note."
    )


def _deny_unaccepted(form: str = "") -> str:
    return (
        f"{MARK} A note an agent filed in knowledge-base/from-agents/ stays hidden from a scheduled run until the "
        "owner accepts it: its text is untrusted. Don't open it, copy it or hand it to a program; leave that folder "
        f"out of a command that takes in the whole KB. {_REPLACEMENT}"
    )


def _deny_unaccepted_git(form: str) -> str:
    return (
        f"{MARK} This git call could print a note in knowledge-base/from-agents/ that the owner hasn't accepted, which "
        "stays hidden from a scheduled run. Use `git show --stat <commit>` or `git log --stat` for what changed, "
        "name the paths outside the KB (`git diff <commit> -- scripts/`), or read a note's changes with "
        "`scripts/scoutctl kb delta --diff`."
    )


def _deny_owner_snapshot(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't read {form} (.scout-cache/relate/full-*): it holds the text of every note, "
        "those an agent filed and the owner hasn't accepted included. Ask the graph with `scripts/scoutctl kb "
        "related`, `kb neighbors` or `kb backlinks`, which keep a run's own; name the other cache files one by one."
    )


def _deny_title_rewrites(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't change {form} (.scout-state/title-rewrites.jsonl): they decide which "
        "edits keep an action item's 60-day stale clock. Only the owner's `scoutctl action-items retitle` writes them."
    )


# `log -S/-G/--pickaxe-all` that may search the KB's text (review of #817, round 7: an oracle on a note).
PICKAXE_FORM = "git form not allowed in a run (log -S/-G over the KB)"


def _pickaxe_scope() -> str:
    """The pathspecs that keep a pickaxe search outside the KB, as a run can paste them."""
    return " ".join(f"':!{d}'" for d in (*KB_DIRS, "knowledge-base.md"))


def _deny_git_form(form: str) -> str:
    from scout.kb import git_allow
    from scout.kb.live_run import GIT_FORM

    if form.startswith(f"{GIT_FORM} (git push"):
        return (
            f"{MARK} A scheduled run doesn't push ({form}): commit on `scout/<name>` in `~/.scout-worktrees/<name>`, "
            "then run `scripts/scoutctl engine push <name>`; the run broker checks the branch and stages it for the "
            "owner to promote. Name the branch in your wrap notification."
        )
    if form == PICKAXE_FORM:
        return (
            f"{MARK} A scheduled run's `git log -S`/`-G` may not search the KB's notes: it picks commits by their "
            f"text. To search outside the KB, add `-- {_pickaxe_scope()}` (or a non-KB path such as `-- docs`). "
            "To find something in KB notes, use `scoutctl kb search …`."
        )

    # The engine-change flow (phases/core/git-setup.md: clone, branch and commit in ~/.scout-worktrees, then
    # `scoutctl engine push`, which the run broker checks and stages for the owner, #837).
    engine = (
        any(f"(git {sub}" in form for sub in ("clone", "switch", "checkout", "commit", "push"))
        or "(branch a name" in form
    )
    return (
        f"{MARK} A scheduled run uses git only in a few read forms, and this isn't one ({form}). The forms: "
        f"{git_allow.forms()}. Commit with `scripts/git-safe-commit.sh` in the vault; read KB notes with "
        "`scoutctl kb …`. "
        + (
            "To change the engine or plugin, follow git-setup's flow exactly: clone Scout's own remote into "
            "`~/.scout-worktrees/<name>`, then `switch -c scout/<name>` and `commit -m` there, then run "
            "`scripts/scoutctl engine push <name>`; the run broker checks the branch and stages it for the owner, so "
            "name the branch and the push's last line in the wrap notification. If that can't work, describe the "
            "change you would make, and why, in the wrap notification. "
            if engine
            else ""
        )
        + "If the run needs another git form, say so in the run notes."
    )


def _deny_path_word(form: str) -> str:
    return (
        f"{MARK} A scheduled run doesn't run a program by a bare name after changing where the shell looks for it "
        f"({form}): PATH, zsh's `path` or `hash` then decide which file runs, and the gate can't read it. Leave "
        "PATH as it is, or only add a folder after `$PATH`, and call a program outside it by its full path. If the "
        "run needs a tool that isn't on PATH, say so in the run notes."
    )


def _deny_eval_sink(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, arithmetic (`$((x))`, `(( x ))`, `let`, `[[ $x -eq 0 ]]`, `${{a[x]}}`, "
        "`a=([x]=1)`, `${s:x}`), zsh's `${(e)v}`, `${(%)v}`, `${~v}`, `print -P` and `$v` under GLOB_SUBST, "
        "`${!v}`, `${v@P}`, `[[ -v $v ]]` and a prompt (`PS4` with `set -x`) don't read a variable whose value "
        "holds `$(`, a backtick, a glob "
        "qualifier that runs code, or text the gate can't read, such as a command's output or `read` input "
        f"({form}): the shell runs what that value spells, which the gate never saw. Use literal numbers, "
        "a counter, or a number from `wc -l`, `grep -c` (with GREP_OPTIONS unset) or `date +%s`, and spell any "
        "command out where it runs."
    )


def _deny_interactive(form: str) -> str:
    return (
        f"{MARK} In a scheduled run, an interactive shell (`bash -i`, `zsh -i`, `-o interactive`) doesn't read its "
        f"commands from a here-string, a here-document, a pipe or a file ({form}): it runs its prompts, "
        "PROMPT_COMMAND and zsh's precmd and preexec hooks around each one, which the gate never reads. Run the "
        "commands directly, or with `bash -c`."
    )


def _deny_skip_form(form: str) -> str:
    from scout.kb import hook_paths as hp
    from scout.kb.file_runners import RUNS_FILES
    from scout.kb.live_run import (
        BUILT_COMMAND,
        EVAL_SINK_FORM,
        GH_COPILOT,
        GH_DEFAULT_REPO,
        GH_SKILLS,
        GIT_FORM,
        HEREDOC_UNENDED,
        INTERACTIVE_FORM,
        PATH_FORM,
        SHIELD_CHARS,
        SQLITE_UNCHECKED,
    )

    if form.startswith(GIT_FORM):
        return _deny_git_form(form)
    if form.startswith(SHIELD_CHARS):
        return _deny_shield_chars(form)
    if form == PATH_FORM:
        return _deny_path_word(form)
    if form.startswith(RUNS_FILES):
        return _deny_runs_files(form)
    if form == INTERACTIVE_FORM:
        return _deny_interactive(form)
    if form == EVAL_SINK_FORM:
        return _deny_eval_sink(form)
    if form.startswith(hp.UNPACKED):
        return _deny_unpacked(form)

    from scout.kb.live_run import EVAL_TEXT_FORM

    by_form = {
        hp.TOO_MANY: _deny_too_many,
        hp.TOO_BIG: _deny_too_big,
        hp.UNRESOLVED: _deny_unresolved,
        hp.LINKS_UNSEEN: _deny_links_unseen,
        hp.INLINE_WRITE: _deny_inline_write,
        hp.ANYWHERE: _deny_anywhere,
        hp.SECRETS: _deny_secrets,
        hp.CREDENTIALS: _deny_credentials,
        hp.CREDENTIAL_CONFIG: _deny_credential_config,
        hp.KEYCHAINS: _deny_keychains,
        hp.AGENT_CLI_DATA: _deny_agent_cli,
        hp.DELEGATE_STATE: _deny_delegate_state,
        hp.TELEGRAM_INBOUND: _deny_telegram_inbound,
        hp.TITLE_REWRITES: _deny_title_rewrites,
        hp.AGENT_TEXT: _deny_agent_text,
        hp.AGENT_NOTES: _deny_agent_notes,
        hp.UNACCEPTED_NOTES: _deny_unaccepted,
        hp.UNACCEPTED_GIT: _deny_unaccepted_git,
        hp.OWNER_SNAPSHOT: _deny_owner_snapshot,
        hp.AGENT_SETTINGS: _deny_agent_settings,
        hp.PLUGIN_FOLDERS: _deny_plugin_folder,
        hp.ENGINE: _deny_engine,
        hp.RUNNER_SCRIPTS: _deny_engine,
        hp.INSTALLED_SCRIPTS: _deny_engine,
        BUILT_COMMAND: _deny_built_command,
        SQLITE_UNCHECKED: _deny_sqlite,
        HEREDOC_UNENDED: _deny_heredoc_unended,
        hp.PYTHON_STARTUP: _deny_python_startup,
        hp.STARTUP: _deny_startup,
        hp.HARD_LINK: _deny_hard_link,
        hp.GH_CONFIG: _deny_gh,
        hp.GH_EXTENSIONS: _deny_gh,
        GH_SKILLS: _deny_gh_skills,
        GH_DEFAULT_REPO: _deny_gh_default_repo,
        GH_COPILOT: _deny_gh_copilot,
        hp.GIT_DIR: _deny_git_dir,
        EVAL_TEXT_FORM: _deny_eval_text,
        _OTHER_AGY_CONV_FORM: lambda _f: _deny_other_agy_conversation(),
    }
    return by_form.get(form, _deny_hook_skip)(form)


# Audit rows wait here until the decision is out (main prints the deny first): writing a log can never delay it.
_PENDING_AUDIT: list[tuple[Path, str, dict[str, Any]]] = []


def _record_hook_skip(vault: Path, form: str, mode: str | None) -> None:
    """Queue the form and the run's mode, never the command: its text can quote a note."""
    _PENDING_AUDIT.append((vault, "kb_read_gate.hook_skip", {"form": form, "mode": mode}))


def _record_unresolved_read(
    vault: Path,
    categories: list[str],
    mode: str | None,
    git_whole_repo: list[str] | None = None,
    scripts: dict[str, list[str]] | None = None,
    run: object = None,
) -> None:
    """Queue an allowed read the gate couldn't work out: what kind of word it was and the run's mode, never the
    command or the path (see :data:`DENY_UNRESOLVED_READS`); the git subcommands that read the whole repository
    (:data:`DENY_GIT_WHOLE_REPO_READS`); and for the scripts it records, the run's tag and their keys by category,
    never a name (:func:`_first_in_run` reads them back to record each script once per run)."""
    payload: dict[str, Any] = {"categories": categories, "mode": mode}
    if git_whole_repo:
        payload["git_whole_repo"] = git_whole_repo
    if scripts and isinstance(run, str):  # keys come only with a run id (_first_in_run)
        payload["run"] = _run_tag(run)
        payload["scripts"] = scripts
    _PENDING_AUDIT.append((vault, UNRESOLVED_READ, payload))


def _first_in_run(run: object, scripts: dict[str, set[str]], vault: Path) -> tuple[set[str], dict[str, list[str]]]:
    """The categories in ``scripts`` (category -> the scripts' resolved paths) with a script this run hasn't had
    recorded yet, as it is now, and by category the keys of the scripts this records (they go in the row:
    :func:`_record_unresolved_read`). A key hashes the category, the script's path and its content, so a script the
    run edits after its first record is recorded again; never a name.

    What the run has had recorded is read back from the gate's own audit rows (:func:`_scripts_recorded`), not kept
    in a store of its own. The hook runs inside the run's OS sandbox, which denies it the owner's store (a protected
    root: every write there failed with EPERM and fell back to recording every time), and anywhere the hook can
    write, the run can too. The event log isn't protected from runs either: a run can append to it, truncate it or
    back-date a row (in yesterday's file, with any ``mode`` or ``ts``, keys for content it hasn't written yet). But
    read back from the audit, editing it lets a run do no more than it already could, which is delete rows after the
    fact: a row it forges to skip a script's record still records that category in that run, and one it removes gets
    the script recorded again. Fails
    toward recording: without a run id, a script it can't hash, or a log it can't read, every category is recorded.
    It only ever skips a record, never a decision."""
    import hashlib

    if not isinstance(run, str) or not run:
        return set(scripts), {}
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
    seen = _scripts_recorded(vault, _run_tag(run))
    new = {category: sorted(ks - seen) for category, ks in keys.items() if ks - seen}
    return set(new) | always, new


def _run_tag(run: str) -> str:
    """The run as its audit rows name it: a hash of its session id."""
    import hashlib

    return hashlib.sha256(run.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _scripts_recorded(vault: Path, tag: str) -> set[str]:
    """The script keys the run ``tag`` has had recorded: from its ``unresolved_read`` rows still queued in this
    process and in the last :data:`_SCRIPTS_SEEN_TAIL` bytes of today's and yesterday's event logs (UTC dates, as
    :func:`scout.events.append_event` names them). A key counts only under a category its row lists, so a row can't
    skip a script's record without being one."""
    import datetime as dt

    from scout.events import EVENT_LOG_PREFIX

    payloads = [payload for at, kind, payload in _PENDING_AUDIT if kind == UNRESOLVED_READ and at == vault]
    today = dt.datetime.now(tz=dt.UTC).date()
    for day in (today - dt.timedelta(days=1), today):
        payloads += _logged_payloads(paths.logs_dir(vault) / f"{EVENT_LOG_PREFIX}{day.isoformat()}.jsonl", tag)
    seen: set[str] = set()
    for payload in payloads:
        listed, recorded = payload.get("categories"), payload.get("scripts")
        if payload.get("run") != tag or not isinstance(listed, list) or not isinstance(recorded, dict):
            continue
        for category, ks in recorded.items():
            if category in listed and isinstance(ks, list):
                seen.update(k for k in ks if isinstance(k, str))
    return seen


def _logged_payloads(log: Path, tag: str) -> list[dict[str, Any]]:
    """The payloads of the ``unresolved_read`` rows naming ``tag`` in the end of the event log ``log``. A run can
    write the log, so it is read as a regular file only (a FIFO or a link there reads as nothing and never hangs the
    hook) and at most :data:`_SCRIPTS_SEEN_TAIL` bytes of it (a run can grow it)."""
    from scout import safe_write

    try:
        with safe_write.open_read(log) as fh:
            start = max(0, os.fstat(fh.fileno()).st_size - _SCRIPTS_SEEN_TAIL)
            fh.seek(start)
            lines = fh.read(_SCRIPTS_SEEN_TAIL).split(b"\n")
    except OSError:  # no log yet, or not a regular file: nothing recorded there
        return []
    payloads: list[dict[str, Any]] = []
    for line in lines[1:] if start else lines:  # read from the middle, the first line is part of a row
        if tag.encode() not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(row, dict)
            and row.get("kind") == UNRESOLVED_READ
            and row.get("source") == f"hook:{GATE}"  # the gate's own rows: another writer's never count
            and isinstance(row.get("payload"), dict)
        ):
            payloads.append(row["payload"])
    return payloads


def _record_kb_edit(
    vault: Path, targets: int, non_kb_targets: int, mode: str | None, *, unplaced: int = 0, prints: int = 0
) -> None:
    """Queue an allowed interpreter edit of KB notes (see :data:`DENY_INTERPRETER_KB_EDITS`): how many KB files the
    command writes, how many files outside the KB it rewrites in place alongside them, how many it writes where the
    gate can't place, whether it also prints (stdout or stderr: 1, what it read may be in the transcript), and the
    run's mode, never the command or a path."""
    payload = {
        "mode": mode,
        "targets": targets,
        "non_kb_targets": non_kb_targets,
        "unplaced_targets": unplaced,
        "prints": prints,
    }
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
        except Exception:  # noqa: BLE001 - the deny stands without the event
            error_log.record("hook:kb-read-gate:audit", vault=vault)


def _deny_delegate_read() -> str:
    return f"{MARK} This delegate session may not read that file. {_REPLACEMENT}"


def _deny_read() -> str:
    return f"{MARK} This session's reader may not read knowledge-base/ or action-items/context/ files. {_REPLACEMENT}"


# How deep a command git runs may nest another (`git rebase -x "git rebase -x …"`) before it counts as too complex.
EMBEDDED_DEPTH = 3


def _decide_bash(
    command: str,
    cwd: Path,
    vault: Path,
    env: Mapping[str, str],
    mode: str | None,
    depth: int = 0,
    reader: str = "autonomous",
    run: object = None,
) -> str | None:
    """The deny reason for a run's shell command in the vault, or None: the path checks, the KB read checks and the
    commands git runs for it (each judged the same way, ``depth`` deep)."""
    from scout.kb import hook_paths
    from scout.kb.live_run import (
        ARCHIVE,
        COMMAND_WORD_FORM,
        DELEGATE_FORM,
        ENGINE_OWNER_FORM,
        GIT_FORM,
        HOME_FORM,
        IS_DIR,
        KB_READ,
        KB_SOURCE,
        KB_TAIL,
        LAB_OWNER_FORM,
        MODULE,
        PLANTED,
        RESOLVED,
        RUN_SCRIPT_RUN,
        SCRIPT,
        SCRIPT_AFTER,
        SCRIPT_OPERAND,
        SCRIPT_PLAIN,
        SCRIPT_TEXT,
        TRUSTED_SCRIPT,
        UNMODELLED,
        UNRESOLVED_READ,
        VAULT_SCRIPT_RUN,
        denied_word,
        even_dollar_escape,
        expansion_escape,
        run_escape,
        zsh_ended_tests,
        zsh_glued_groups,
    )

    if hook_paths.names_agy_server_env(command) and hook_paths.agy_server_deny_applies(env):
        return _deny_agy_server()  # before the path checks (runtime-agnostic Phase 2A.3); not in a Claude run

    from scout.agent_runtimes.registry import is_non_anthropic_env
    from scout.kb.privacy import load_policy

    non_anthropic = is_non_anthropic_env(env)
    policy = load_policy(vault) if non_anthropic else None
    run_conv = run if isinstance(run, str) and run else None

    def text_of(raw: str) -> str | None:
        """A word with the environment's variables put in; None when the shell fills in part of it the gate
        can't know (a substitution, a variable neither the command nor the run sets)."""
        text = _PARAM.sub(lambda m: _env_param(m, env), raw)
        text = _DIGIT_PARAMS.sub("0", _VAR.sub(lambda m: _env_value(m, env), text))
        return None if _LEFT_VAR.search(text) or "`" in text else text

    def resolve(raw: str) -> str | None:
        """The path a word names (see text_of), from the session's folder."""
        text = text_of(raw)
        if text is None:
            return None
        expanded = hook_paths._expand(text, env)
        joined = expanded if os.path.isabs(expanded) else str(cwd / expanded)
        # `*/` is folders only: keep the slash a join drops, or the glob would match files too.
        return joined + "/" if text.endswith("/") and not joined.endswith("/") else joined

    found_memo: dict[tuple[str, object, str], list[tuple[str, str]] | None] = {}
    protected_names: list[str] = []

    def made_names(write: FoundWrite) -> tuple[Callable[[str], bool], list[str], bool]:
        """What names a path ``write`` makes can have, folded: ``(could, added, open)``. ``could(name)``: the path
        made from a match can be named so (the match's own name fitting the find's ``-name``/``-iname`` tests and
        a ``-path`` test's literal last part, with the template's suffix; any name for the folder holding a match).
        ``added``: the names the template adds below it (``{}/hooks/pre-commit``). ``open``: a name the gate knows
        nothing of can fit (no test it reads), so a folder's unknown contents are reached. A test the gate doesn't
        read lets any name by."""
        spec = write.spec
        lasts: list[str] = []
        for pattern in (*spec.paths, *spec.ipaths):
            last = pattern.rsplit("/", 1)[-1] if "/" in pattern else ""
            if not last or any(c in last for c in "*?["):
                lasts = []
                break
            lasts.append(last.casefold())
        patterns = [p.casefold() for p in (*spec.names, *spec.inames)]

        def fits(name: str) -> bool:
            return all(fnmatch.fnmatchcase(name, p) for p in patterns) and all(name == last for last in lasts)

        at = max(write.template.rfind(m) for m in (MATCH, MATCH_FOLDER, MATCH_NAME))
        if at < 0 or write.template[at] == MATCH_FOLDER:  # the folder holding a match: any folder one may be in
            return (lambda _name: True), [], True
        suffix, *later = write.template[at + 1 :].split("/")
        added = [part.casefold() for part in later if part not in ("", ".")]
        suffix = suffix.casefold()

        def could(name: str) -> bool:
            return name.endswith(suffix) and fits(name[: len(name) - len(suffix)])

        return could, added, not patterns and not lasts

    def names_reach(write: FoundWrite) -> bool:
        """Whether a path ``write`` makes could be (or hold) a protected path, by name only (:func:`made_names`):
        any part of a protected path's (removing or writing below a folder reaches what it holds) or a git dir's
        name (scout.kb.hook_paths.GIT_NAMES)."""
        if not protected_names:
            parts = {p for root in hook_paths.protected_roots(vault, env) for p in root.key.split("/") if p}
            protected_names.extend(n.casefold() for n in parts | set(hook_paths.GIT_NAMES))
        could, added, _open = made_names(write)
        return any(name in protected_names for name in added) or any(could(name) for name in protected_names)

    def past_walk(root: str, write: FoundWrite) -> str | None:
        """A find's start point the gate can't walk (too big, or not there yet), judged by the protected paths its
        tests could reach (:func:`made_names`), each named by its own form: the start point itself in one; one
        below it with a part of its path below the start point a made name can be (the file, or a folder holding
        it); a folder below it whose contents a made name can fit (any, with no test the gate reads; git's own
        names inside a git dir). A write also reaches any repository's git dir when a made name can be git's
        (scout.kb.hook_paths.tree_write_protected's repository rule)."""
        found = hook_paths.protected_write(root, vault, env)
        if found is not None:
            return found
        could, added, open_ = made_names(write)
        # The names that take a git dir with them: git's own for a write below one; for a removal, those `rm` is
        # judged by (scout.kb.hook_paths.removes_git_dir).
        names = [n.casefold() for n in (hook_paths.GIT_REMOVAL_NAMES if write.removes else hook_paths.GIT_NAMES)]
        git = open_ or any(could(n) for n in names) or any(name in names for name in added)
        keys = {hook_paths.canon(root, env), hook_paths.spelled(root, env)}
        for protected in hook_paths.protected_roots(vault, env):
            below = next((k for k in keys if hook_paths._under(protected.key, k) and protected.key != k), None)
            if below is None:
                continue
            parts = [p.casefold() for p in protected.key[len(below) :].split("/") if p]
            named = any(could(part) for part in parts) or (bool(added) and parts[-len(added) :] == added)
            in_git = protected.form in (hook_paths.GIT_DIR, hook_paths.GIT_HOOKS, hook_paths.GIT_CONFIG_FILE)
            if named or (protected.tree and (open_ or (in_git and git))):
                return protected.form
        if write.removes:
            found = hook_paths.removes_git_dir(root, env)  # the start point in a git dir, or one
            spec = write.spec
            tests = spec.names or spec.inames or spec.paths or spec.ipaths or spec.unread
            if found is not None or not (tests and git):
                # With no test, a find removes all it walks, as `rm -rf` of the start point does: a whole
                # repository goes, which is allowed.
                return found
            # A removal whose names can be a git dir's, its hooks' or its config's, below a folder the gate can't
            # walk: where the repositories are in it is unknown, so it is judged as taking one.
            if open_ or could(".git") or ".git" in added:
                return hook_paths.GIT_DIR
            hooks = ("hooks", *hook_paths.GIT_REMOVAL_NAMES[4:])
            if any(could(n.casefold()) or n.casefold() in added for n in hooks):
                return hook_paths.GIT_HOOKS
            return hook_paths.GIT_CONFIG_FILE
        if git:
            for key in keys:
                found = hook_paths._git_component(key)
                if found is not None:
                    return found
            expanded = hook_paths._expand(root, env)
            for folder in dict.fromkeys([os.path.realpath(expanded), os.path.normpath(os.path.abspath(expanded))]):
                found = hook_paths._holds_a_repository(folder)
                if found is not None:
                    return found
        return None

    def found_protected(root: str, raw: str, write: FoundWrite) -> str | None:
        """Each path a find's command makes from what it matches below ``root`` (walked as find would): a removal
        judged as one, a write as a folder written below (a match inside any repository's .git counts, not only
        the vault's). Where the gate can't walk (too many paths, or a starting point not there yet: one the same
        command makes), only a template whose names could reach a protected path is judged, by the protected paths
        its tests could reach (:func:`past_walk`); a starting point not there is otherwise unresolved."""

        def removal(path: str, vault: Path | None, env: Mapping[str, str]) -> str | None:
            # A removal judged as `rm` is: the protected paths it takes, and any repository's git dir, hooks or
            # config (not git's housekeeping files, nor a whole repository).
            return hook_paths.removes_protected(path, vault, env) or hook_paths.removes_git_dir(path, env)

        check = removal if write.removes else hook_paths.tree_write_protected
        spec = write.spec
        # What find prints for the starting point (its -path tests and -execdir folder see that): as written.
        shown = text_of(raw) or root
        if not spec.root.startswith(("/", "~", "$")) and spec.cwd and shown.startswith(spec.cwd):
            shown = shown[len(spec.cwd) :]
        shown = hook_paths._expand(shown, env)
        if _glob_targets(resolve(raw) or root) != [root]:
            shown = root  # a glob's match: printed as the shell expanded it
        here = resolve(spec.cwd) or str(cwd)

        def folder_of(match: str, printed: str) -> str:
            # find runs -execdir's command in the folder itself, its links followed (bfs and macOS find chdir into
            # it), so a `..` in the command climbs from where the link leads, not from its spelling.
            if match != root:
                return os.path.realpath(os.path.dirname(match))
            # The starting point itself: the folder of the path as printed (`.`, `..` and `x/.` in the folder it
            # names).
            folder = os.path.dirname(printed.rstrip("/")) if printed not in (".", "..") else ""
            return os.path.realpath(os.path.join(here, folder) if folder else here)

        if not os.path.lexists(root):
            if not names_reach(write):
                return None
            return past_walk(root, write) or hook_paths.UNRESOLVED
        if write.removes and spec.whole and write.template == MATCH:
            # `find R -delete` with nothing to narrow it takes R and all below it: judged as `rm -rf R` is (a whole
            # repository may go), as past_walk judges one it can't walk (review of #855, round 3).
            return removal(root, vault, env)
        key = (root, spec, shown)
        if key not in found_memo:
            found_memo[key] = hook_paths.find_matches(root, spec, shown=shown)
        matches = found_memo[key]
        if matches is None:
            # More than the gate walks in time: judge the protected paths its tests could reach below the starting
            # point (and below the folder holding it, for an -execdir command's).
            if not names_reach(write):
                return None
            return past_walk(root, write) or (
                past_walk(folder_of(root, shown), write) if MATCH_FOLDER in write.template else None
            )
        for match, printed in matches:
            made = (
                write.template.replace(MATCH_FOLDER, folder_of(match, printed))
                .replace(MATCH_NAME, os.path.basename(printed.rstrip("/")) or printed)
                .replace(MATCH, match)
            )
            # As spelled, and as the system resolves it: a `..` after a linked folder climbs from where the link
            # leads (realpath follows each link before it applies a `..`). Not the last part: removing a link
            # removes the link, and a write's own judge follows one.
            parent, last = os.path.split(made.rstrip("/") or "/")
            if last in ("", ".", ".."):
                resolved = os.path.realpath(made)
            else:
                resolved = os.path.join(os.path.realpath(parent), last)
            for path in dict.fromkeys([os.path.normpath(made), resolved]):
                found = check(path, vault, env)
                if found is not None:
                    return found
        return None

    def removal_of(path: str, vault: Path | None, env: Mapping[str, str]) -> str | None:
        return hook_paths.removes_protected(path, vault, env) or hook_paths.removes_git_dir(path, env)

    def protect(raw: str, removes: WriteKind) -> str | None:
        target = resolve(raw)
        if target is None:
            return hook_paths.UNRESOLVED  # round 3, must-fix 1: a run writes only paths the gate can read
        if isinstance(removes, FoundWrite):  # a find's `{}`: each path it matches below this starting point
            roots = _glob_targets(target)
            if roots is None:
                return hook_paths.TOO_MANY
            for root in roots:
                found = found_protected(root, raw, removes)
                if found is not None:
                    return found
            return None
        # live_run's kinds: a folder written below (an extract), a name split extends, a removal, a write. A
        # removal is also judged as taking any repository's git dir, hooks or config (not only the vault's): by
        # each path a glob matches and as normalised (`rm -rf R/.git/`, `R/.git//hooks`, `R/.g*`, `R/.git/hook?`:
        # review of #855, round 3).
        check = {
            TREE: hook_paths.tree_write_protected,
            FOLLOWS: hook_paths.follows_links_protected,
            PREFIX: hook_paths.prefix_write_protected,
            # A removing call's own literal: the walk (three levels), and a linked git dir at any depth below it, as
            # NAMES finds (review of #985, round 4, 4b).
            HOLDS: lambda path, vault, env: (
                hook_paths.holds_bare_repository(path, env) or hook_paths.names_linked_git_dir(path, env, vault)
            ),
            NAMES: lambda path, vault, env: hook_paths.names_linked_git_dir(path, env, vault),
        }.get(str(removes), removal_of if removes else hook_paths.protected_write)
        # A glob writes (or removes) whatever it matches: judge each match, and the literal spelling.
        targets = _glob_targets(target)
        if targets is None:
            return hook_paths.TOO_MANY  # fail closed: a hook that times out allows the call
        for one in targets:
            found = check(one, vault, env)
            if found is not None:
                return found
        return None

    def secret(raw: str, covers: bool) -> str | None:
        """A read of one of Scout's secrets at ``raw``; with ``covers``, of every file below it too (``grep -r``, an
        archive's input, an xargs lister's root), so a folder holding them (``~``, ``/``) counts."""
        target = resolve(raw)
        if target is None:
            return None
        # A glob reads whatever it matches: judge each match, and the literal spelling (`.scout-in*/agents/*`).
        targets = globs(target)
        if targets is None:
            return hook_paths.TOO_MANY  # fail closed: a hook that times out allows the call
        for one in targets:
            if _other_agy_conversation(one, env, conv_id=run_conv, covers=covers):
                return _OTHER_AGY_CONV_FORM
            found = hook_paths.secret_read(one, env) or hook_paths.agent_text_read(one, vault, env)
            if found is None and agents:
                found = hook_paths.owner_snapshot_read(one, vault, env, covers=covers)
            if found is None and covers:
                found = hook_paths.held_secrets(one, env)
            if found is not None:
                return found
        # And as a pattern: a secret the disk doesn't have yet, or a bracket Python's glob reads otherwise than the
        # shell (`[^x]`), is still one the shell could hand the program (security re-check of #831).
        return hook_paths.secret_glob(_escaped(target), env, options=options, covers=covers)

    options = hook_paths.glob_options(command)  # read fail-closed: may the command change the glob options?

    def unaccepted(target: str | None, *, below: bool) -> bool:
        """Whether a path (after its glob) is an agent's note ``reader`` can't see, or with ``below`` holds one."""
        if not agents or target is None:
            return False
        if "**" in target:  # a program's own glob crosses folders: all below where it starts
            target, below = target.split("**", 1)[0], True
        return any(
            _reads_unaccepted(vault, paths.resolve_path(one), reader, below=below) for one in globs(target) or [target]
        )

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
        if how == KB_TAIL:  # a read from a folder the gate can't place (live_run.KB_TAIL)
            return KB_READ if _kb_tail_read(vault, raw, kb_paths) else None
        if how == IS_DIR:  # whether a word names a folder (live_run.IS_DIR)
            return IS_DIR if target is not None and os.path.isdir(target) else None
        if how == TREE:  # a folder a command copies or links whole (live_run.TREE)
            return _judge_tree(target)
        if how == ARCHIVE:  # an archive a command extracts, and where (live_run.ARCHIVE)
            return _judge_archive(raw)
        if how == KB_SOURCE:  # what stays in the KB, under another name (live_run.KB_SOURCE)
            return hook_paths.UNACCEPTED_NOTES if unaccepted(target, below=True) else None
        if how == SCRIPT_OPERAND:  # handed to a script that isn't Scout's own (live_run.SCRIPT_OPERAND)
            if unaccepted(target, below=True):
                return hook_paths.UNACCEPTED_NOTES
            found = kb_read(raw, "file")
            if found != KB_READ:
                return found
            if DENY_UNRESOLVED_READS or DENY_INTERPRETER_KB_EDITS:
                return KB_READ
            unresolved.add(SCRIPT_KB_OPERAND)
            return None
        if how == UNMODELLED:  # an operand of a program no read model covers (live_run.UNMODELLED)
            return _unmodelled_operand(target)
        if how == SCRIPT_TEXT:  # a run script's text, to judge as the program it is (live_run.SCRIPT_TEXT)
            return _script_text(target)
        if how == MODULE:  # a module a Python program imports, in a folder Python looks in (live_run.MODULE)
            return _module_here(target)
        if how in (SCRIPT, SCRIPT_PLAIN, SCRIPT_AFTER):  # the script file an interpreter runs (live_run.SCRIPT)
            return _judge_script(target, trustable=how != SCRIPT_PLAIN, after=how == SCRIPT_AFTER)
        if how == "kb_edit":  # an interpreter's edit of KB notes (live_run.KB_EDIT); ``raw``: how many it writes
            if DENY_INTERPRETER_KB_EDITS:
                return KB_READ
            if opened_unaccepted:  # one of the notes it reads, judged before this
                return hook_paths.UNACCEPTED_NOTES
            parts = raw.split(":") + ["0", "0", "0"]
            kb, outside, unplaced, prints = (int(p) if p.isdigit() else 0 for p in parts[:4])
            edits.append((kb if parts[0].isdigit() else 1, outside, unplaced, prints))
            return None
        if target is None:
            if DENY_UNRESOLVED_READS:
                return UNRESOLVED_READ
            unresolved.add(_unresolved_category(raw))
            return None
        if unaccepted(target, below=how == "covers"):
            opened_unaccepted.add(target)
        targets = globs(target)
        if targets is None:
            # Too many matches to judge: refused wherever the glob starts, since a match past the cap may be a
            # symlink into the vault (`/tmp/x/*/*/*` behind decoys).
            return hook_paths.TOO_MANY
        for one in targets:
            if _other_agy_conversation(one, env, conv_id=run_conv, covers=how == "covers"):
                return _OTHER_AGY_CONV_FORM
            here = paths.resolve_path(one)
            rel = _vault_rel(vault, here)
            if non_anthropic and policy is not None:
                lo_covers = how == "covers" or (how == "folder" and rel not in (None, "."))
                if _local_only_hit(vault, one, policy, covers=lo_covers):
                    return _LOCAL_ONLY_FORM
            if rel is None:
                if how == "covers" and vault.resolve().is_relative_to(here):
                    return KB_READ  # a folder above the vault
            elif rel != "." and is_kb_path(rel):
                if how != "file" or not os.path.isdir(here):
                    return KB_READ
            elif how == "covers" and (rel == "." or any(d.startswith(rel + "/") for d in KB_DIRS)):
                return KB_READ
        return None

    def _unmodelled_operand(target: str | None) -> str | None:
        """KB_READ when an operand of a program no read model covers is a KB folder or note that is there (after
        its glob): the program may read it (`aa archive -d knowledge-base`, `hdiutil create -srcfolder …`). A path
        that isn't there yet is one it may make, and one the gate can't work out is left alone: both allowed."""
        if target is None:
            return None
        targets = globs(target)
        if targets is None:
            return hook_paths.TOO_MANY
        for one in targets:
            here = paths.resolve_path(one)
            if not is_kb_path(fold(str(here))) or not os.path.lexists(here):
                # No KB folder on its way, or nothing there (a file it may make): skip the vault check, which
                # lists each folder on the way (thousands of new names in a big folder: review of #1027, round 2).
                continue
            rel = _vault_rel(vault, here)
            if rel is not None and rel != "." and is_kb_path(rel):
                return KB_READ
        return None

    def _script_text(target: str | None) -> str | None:
        """A run script's text (live_run._SCRIPT_TEXT_MARK first), or None when it isn't a regular file of at most
        MAX_SCRIPT_TEXT bytes of UTF-8 text: the run of it is recorded instead."""
        from scout.kb.live_run import _SCRIPT_TEXT_MARK

        if target is None:
            return None
        try:
            here = paths.resolve_path(target)
            if not here.is_file() or here.stat().st_size > MAX_SCRIPT_TEXT:
                return None
            return _SCRIPT_TEXT_MARK + here.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError, ValueError):
            return None

    def _module_here(target: str | None) -> str | None:
        """KB_READ when a module of that name is in that folder (``x.py``, a package ``x/``, ``x.pyc``, an extension
        ``x.*.so``): a program handed a KB note imports code the run may have written; else None."""
        if target is None:
            return None
        base = str(paths.resolve_path(target))
        found = any(os.path.exists(base + ext) for ext in (".py", ".pyc", ".pyw")) or os.path.isdir(base)
        return KB_READ if found or glob.glob(glob.escape(base) + ".*so") else None

    walked: dict[Path, bool | None] = {}  # each folder _judge_tree looks through, once per command

    def _judge_tree(target: str | None) -> str | None:
        """KB_READ for a copy or link of a folder that holds a link into or above a KB folder
        (scout.kb.planted_links), or one too big to walk (past MAX_ENTRIES, or a folder it can't list): what it
        holds lands where a later command's read never reaches the gate, so not knowing is a deny. PLANTED when
        the gate can't work out the folder at all (the rest of the command reads nothing below where it lands);
        else None."""
        from scout.kb.planted_links import tree_reaches_kb

        if target is None:
            return PLANTED
        root = paths.resolve_path(target)
        if root not in walked:  # 64 copies of one wide folder walk it once (#856's scan budget)
            walked[root] = tree_reaches_kb(root, vault)
        found = walked[root]
        return KB_READ if found or found is None else None

    def _judge_archive(raw: str) -> str | None:
        """As _judge_tree, for an archive extracted into a folder (``raw``: the archive, NUL, the folder)."""
        from scout.kb.planted_links import archive_reaches_kb

        word, _, dest = raw.partition("\0")
        target = resolve(word)
        if target is None or word.rstrip("/").endswith("/-") or not dest:
            return PLANTED
        found = archive_reaches_kb(paths.resolve_path(target), Path(dest), vault)
        return KB_READ if found else PLANTED if found is None else None

    def _judge_script(target: str | None, *, trustable: bool, after: bool = False) -> str | None:
        """TRUSTED_SCRIPT for Scout's own script run bare (``trustable``: live_run._bare_run;
        scout.kb.trusted_scripts), noted as a trusted run; else None, noting the run of it: one in the vault (not a
        KB file: that one's read is judged as a file) as a vault script (VAULT_SCRIPT_RUN, so a script of Scout's
        own run after it is still trusted, ``after``, and recorded), any other as a run script, or a program_path
        when the gate can't work it out. DENY_UNRESOLVED_READS denies one that isn't Scout's own, and one ``after``."""
        from scout.kb.trusted_scripts import plugin_roots, trusted_script

        here = None if target is None else paths.resolve_path(target)
        if here is not None and trustable and trusted_script(here, vault, env):
            if after and DENY_UNRESOLVED_READS:
                return UNRESOLVED_READ
            if after:
                unresolved.add(TRUSTED_AFTER_VAULT_SCRIPT)
            scripts.setdefault(TRUSTED_SCRIPT_RUN, set()).add(str(here))
            return TRUSTED_SCRIPT
        if DENY_UNRESOLVED_READS:
            return UNRESOLVED_READ
        rel = None if here is None else _vault_rel(vault, here)
        if here is None or (rel is None and any(here.is_relative_to(root) for root in plugin_roots(env))):
            unresolved.add("program_path")  # a script path the gate can't work out, or the plugin's run another way
        elif rel is None:  # a run's own script: what it reads isn't in the command
            scripts.setdefault(RUN_SCRIPT, set()).add(str(here))
            return RUN_SCRIPT_RUN
        elif rel != "." and not is_kb_path(rel):
            scripts.setdefault(VAULT_SCRIPT, set()).add(str(here))
            return VAULT_SCRIPT_RUN
        return None

    def folder(raw: str) -> bool | None:
        """Whether the folder a ``cd`` names is there (a glob: any match that is one), so the walk knows a ``cd``
        the shell refuses from one that lands; None for a path the gate can't work out."""
        target = resolve(raw)
        found = None if target is None else globs(target)
        return None if found is None else any(os.path.isdir(one) for one in found)

    def makes(raw: str, parents: bool) -> bool | None:
        """Whether ``mkdir`` (``-p``: ``parents``) leaves a folder at the path a word names: it is one already, or
        nothing is there and the folder it goes in (with ``-p``, the nearest one that is there) is a folder the run
        may write in. None for a path the gate can't work out."""
        target = resolve(raw)
        if target is None:
            return None
        path = os.path.normpath(target)
        if os.path.isdir(path):
            return True
        if os.path.lexists(path):
            return False
        parent = os.path.dirname(path)
        while parents and not os.path.lexists(parent) and parent != os.path.dirname(parent):
            parent = os.path.dirname(parent)
        return os.path.isdir(parent) and os.access(parent, os.W_OK | os.X_OK)

    def git_read(read: GitRead, where: str) -> str | None:
        """A git call's reads (:func:`_git_reads_kb`), from the folder ``where`` it runs in."""
        found = _git_reads_kb(
            read, where, vault, env, resolve, text_of, names_vault, policy=(policy if non_anthropic else None)
        )
        if found in (_LOCAL_ONLY_FORM, _LOCAL_ONLY_GIT_FORM):
            return found
        if _git_prints_unaccepted(read, found, vault, reader, text_of, agents=agents):
            return hook_paths.UNACCEPTED_GIT
        if found == "outside":
            return f"{GIT_FORM} (git {read.sub} outside the vault's repository)"
        if found is not None and found.startswith("engine:"):
            return f"{GIT_FORM} (git {read.sub}: {found[7:]})"
        if found is not None and found.startswith("config:"):
            return f"{GIT_FORM} (a repository whose config runs commands: {found[7:]})"
        if found == "holds:":
            return f"{GIT_FORM} (a repository holding the vault's history)"
        if non_anthropic and policy is not None and found in ("whole", "unresolved"):
            from scout.kb.privacy import dir_covers_local_only

            if dir_covers_local_only(".", policy, vault=vault):
                return _LOCAL_ONLY_GIT_FORM
        if read.strict and found in ("unresolved", "whole", "kb"):
            # `log -S/-G` over the KB, or paths the gate can't bound: it picks commits by a note's text. A full reader
            # (a run's, the owner's) may read every note through `scoutctl kb read` anyway: what the search skips is
            # that labelled read, so it is recorded (review of #817, round 8). Any other reader is refused.
            from scout.kb.privacy import FULL_READERS

            if reader not in FULL_READERS or DENY_GIT_WHOLE_REPO_READS:
                return PICKAXE_FORM
            unresolved.add("git_pickaxe")
            return None
        if found == "unresolved":
            if DENY_UNRESOLVED_GIT_READS:
                return UNRESOLVED_READ
            unresolved.add("git_unresolved")
            return None
        if found == "whole":
            if DENY_GIT_WHOLE_REPO_READS:
                return KB_READ
            unresolved.add("git_whole_repo")
            whole_repo.add(read.sub)
            return None
        return KB_READ if found == "kb" else None

    agents = bool(agent_folders(vault))  # a vault with no agent's note is judged without them
    opened_unaccepted: set[str] = set()
    memo: dict[str, list[str] | None] = {}
    kb_paths: dict[str, list[tuple[str, str]]] = {}  # the KB's paths by name, listed once (_kb_tail_read)
    unresolved: set[str] = set()
    whole_repo: set[str] = set()
    scripts: dict[str, set[str]] = {}  # category -> the scripts it runs, resolved (_judge_script)
    # each interpreter edit of KB notes the command runs: how many KB files it writes, and how many files outside
    # the KB it rewrites in place alongside them
    edits: list[tuple[int, int, int, int]] = []
    unresolved_words: set[str] = set()

    def command_word(kind: str) -> str | None:
        if DENY_UNRESOLVED_COMMAND_WORDS:
            return denied_word(kind)
        unresolved_words.add(kind)
        return None

    names_vault = _names_vault(command, vault, env)

    def globs(target: str) -> list[str] | None:
        if target not in memo:
            memo[target] = _literal_globs(target)
        return memo[target]

    embedded: list[str] = []  # the commands git runs for this one (`git rebase -x 'cmd'`): judged below
    escape = (
        expansion_escape(command, non_anthropic=non_anthropic)
        or run_escape(
            command,
            protect=protect,
            secret=secret,
            kb_read=kb_read,
            git_read=git_read,
            embedded=embedded,
            home=env.get("HOME"),
            session_cwd=str(cwd),
            place=resolve,
            command_word=command_word,
            run_path=env.get("PATH"),
            folder=folder,
            makes=makes,
            non_anthropic=non_anthropic,
        )
        or even_dollar_escape(command)
    )
    if escape == "env":
        return _deny_run_env()
    if escape == HOME_FORM:
        return _deny_home()
    if escape == KB_READ:
        return _deny_bash()
    if escape == _LOCAL_ONLY_FORM:
        return _deny_local_only()
    if escape == _LOCAL_ONLY_GIT_FORM:
        return _deny_local_only_git()
    if escape == UNRESOLVED_READ:
        return _deny_unresolved_read()
    if escape == DELEGATE_FORM:
        return _deny_delegate_write()
    if escape == LAB_OWNER_FORM:
        return _deny_lab_owner_verb()
    if escape == ENGINE_OWNER_FORM:
        return _deny_engine_owner()
    if escape == "detach":
        return _deny_detach()
    if escape is not None and escape.startswith(COMMAND_WORD_FORM):
        _record_hook_skip(vault, escape, mode)
        return _deny_command_word(escape)
    if escape is not None:
        _record_hook_skip(vault, escape, mode)
        return _deny_skip_form(escape)
    # Each text as written and with zsh's glued brace groups written apart (`{cat x}`: zsh_glued_groups).
    texts = dict.fromkeys([command, zsh_glued_groups(command), zsh_glued_groups(zsh_ended_tests(command)[0])])
    flagged = any(
        raw_kb_read(text, in_kb=_in_kb(cwd, vault), cwd=str(cwd), vault=str(vault), env=env) for text in texts
    ) or any(
        raw_kb_read(text, in_kb=_in_kb(cwd, vault), cwd=str(cwd), vault=str(vault), env=env)
        for text in list(RESOLVED)  # a program named at run time, as the gate filled it in
    )
    if flagged:
        return _deny_bash()
    # A command git runs (rebase -x, bisect run, --upload-pack, …) is judged as the same command run directly
    # would be, from git's folder: every check above, not a part of them (review of #817, round 3).
    for program in dict.fromkeys(embedded):
        if depth >= EMBEDDED_DEPTH:
            _record_hook_skip(vault, hook_paths.TOO_MANY, mode)
            return _deny_skip_form(hook_paths.TOO_MANY)
        reason = _decide_bash(program, cwd, vault, env, mode, depth + 1, reader, run)
        if reason is not None:
            return reason
    recorded: dict[str, list[str]] = {}
    if scripts:
        first, recorded = _first_in_run(run, scripts, vault)
        unresolved |= first
    if unresolved:
        _record_unresolved_read(vault, sorted(unresolved), mode, sorted(whole_repo), recorded, run)
    if edits:
        _record_kb_edit(
            vault,
            sum(e[0] for e in edits),
            sum(e[1] for e in edits),
            mode,
            unplaced=sum(e[2] for e in edits),
            prints=max(e[3] for e in edits),
        )
    if unresolved_words:
        _record_unresolved_command_word(vault, sorted(unresolved_words), mode)
    return None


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
        secret_form = _secret_tool_read(tool, tool_input, here, env, conv_id=payload.get("session_id"))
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
        blank = _word_blank(command)
        if blank is not None:
            return _deny_word_blank(blank)
        return _decide_bash(command, cwd, vault, env, mode, reader=reader, run=payload.get("session_id"))
    from scout.agent_runtimes.registry import is_non_anthropic_env
    from scout.kb.privacy import load_policy

    non_anthropic = is_non_anthropic_env(env)
    if tool in ("Grep", "Glob"):
        raw = tool_input.get("path")
        root = _target(raw, cwd) if isinstance(raw, str) and raw else cwd
        if _in_kb(root, vault) or (_covers_kb(root, vault) and filter_reaches_kb(tool, tool_input)):
            return _deny_search(tool)  # the KB's own rule speaks first: it covers the copies too
        if non_anthropic:
            policy = load_policy(vault)
            if _filter_reaches_local_only(root, vault, tool, tool_input, policy):
                return _deny_local_only_search(tool)
        return _deny_agent_text_read(tool, tool_input, cwd, vault, env, mode)
    raw = tool_input.get("file_path")
    if not isinstance(raw, str) or not raw:
        raise ValueError("Read call without a file_path")
    target = _target(raw, cwd)
    agent_deny = _deny_agent_text_read(tool, tool_input, cwd, vault, env, mode)
    if agent_deny is not None:
        return agent_deny
    if non_anthropic and _local_only_hit(vault, str(target), load_policy(vault), covers=False):
        return _deny_local_only()
    from scout.kb.reader import delegate_id

    if delegate_id(reader) is not None:
        return _delegate_read(vault, target, reader)
    if _reads_unaccepted(vault, target, reader):
        return _deny_unaccepted()
    rel = _rel(target, vault)
    if rel is None or not is_kb_note_path(rel):
        return None
    from scout.kb.privacy import FULL_READERS

    if reader not in FULL_READERS:
        return _deny_read()
    return None if _has_post_tool_context(vault, env) else _deny_tier_l_read()


def _reads_unaccepted(vault: Path, target: Path, reader: str, *, below: bool = False) -> bool:
    """Whether opening ``target`` (its links resolved) shows ``reader`` an agent's note the owner hasn't accepted.
    Decided by the file's own label, under whatever name it was reached; with ``below``, any such note under the
    folder ``target`` counts."""
    from scout.kb.privacy import label_file, load_policy, under_from_agents, visible_to

    rel = _vault_rel(vault, target)
    if rel is None:
        return below and vault.resolve().is_relative_to(target) and bool(unaccepted_paths(vault, reader))
    if os.path.isdir(target):
        top = "" if rel == "." else f"{rel}/".casefold()
        return below and any(p.casefold().startswith(top) for p in unaccepted_paths(vault, reader))
    if not under_from_agents(rel):
        return False
    policy = load_policy(vault)
    label = label_file(vault, rel, policy)
    return label.unaccepted and not visible_to(label, reader, policy)


def _git_prints_unaccepted(
    read: GitRead,
    found: str | None,
    vault: Path,
    reader: str,
    text_of: Callable[[str], str | None],
    *,
    agents: bool,
) -> bool:
    """Whether a git call :func:`_git_reads_kb` judged ``found`` may print an agent's note ``reader`` can't see: it
    names the note's blob, or it prints whole commits where git isn't told to hide the folder
    (:mod:`scout.kb.agent_git`). ``agents``: the vault has the folder; without it only history can hold such a note."""
    from scout.kb import agent_git

    if not read.reads or read.strict or reader == "owner":
        return False  # `log -S` prints no file's text
    if not agents and not agent_git.in_history(vault):
        return False
    words = [text for word in [*read.maybe_paths, *read.objects] if (text := text_of(word)) is not None]
    if agent_git.prints_unaccepted(vault, words, reader):
        return True
    by_message = any(word.startswith(":/") for word in read.pathspecs)  # `git show :/text`: a commit, not a path
    if not (by_message or found in ("whole", "unresolved")) or agent_git.is_hidden(vault):
        return False
    on_disk = any(path.casefold().startswith(agent_git.FOLDER) for path in unaccepted_paths(vault, reader))
    return on_disk or agent_git.in_history(vault)


def _git_reads_kb(
    read: GitRead,
    where: str,
    vault: Path,
    env: Mapping[str, str],
    resolve: Callable[[str], str | None],
    text_of: Callable[[str], str | None],
    names_vault: bool = False,
    *,
    policy: Policy | None = None,
) -> str | None:
    """:func:`_git_tree_reads_kb`, for folders the gate can't be sure of: when an earlier part of the command moved,
    linked or copied folders (``ln -s``, ``mv``, ``cp``, ``git worktree add``, ``git clone``), or the folder git runs
    in (or its ``--git-dir``) isn't on disk yet, what git reads there is unknown unless it is plainly the KB already.
    Then the read is "unresolved", or "kb" when the command names the vault or a KB folder (``names_vault``), or
    copied the repository it runs in, the vault's (``git worktree add``, ``git clone .``)."""
    if read.engine:
        if read.vault_ok:
            in_vault = dataclasses.replace(read, engine="", vault_only=True, vault_ok=False)
            if _git_tree_reads_kb(in_vault, where, vault, env, resolve, text_of, policy=policy) is None:
                return None  # the vault's repository allows it too
        return _engine_repo(read, resolve(where or "."), vault, env)
    found = _git_tree_reads_kb(read, where, vault, env, resolve, text_of, policy=policy)
    if read.vault_only:
        return None if found is None else "outside"  # None: the vault's repository, for sure
    if found in ("kb", "holds:", _LOCAL_ONLY_FORM, _LOCAL_ONLY_GIT_FORM) or (found or "").startswith("config:"):
        return found
    if not read.reads:
        return None
    folder = resolve(where or ".")
    missing = folder is None or not os.path.lexists(folder)
    if read.git_dir is not None and not missing:
        place = resolve(read.git_dir)
        missing = place is None or not os.path.lexists(place)
    if not (read.fs_changed or missing):
        return found
    if names_vault or read.fs_changed == "vault-copy" or _links_to_vault(read.links, vault, resolve):
        return "kb"
    return "unresolved"


def _links_to_vault(links: list[str], vault: Path, resolve: Callable[[str], str | None]) -> bool:
    """Whether a link the command made points at the vault, or into or above it (by file identity)."""
    from scout.kb import git_read

    home = paths.resolve_path(vault)
    for word in links:
        place = resolve(word)
        if place is None or git_read.WILD.search(word):
            return True  # a target the gate can't work out, or a glob (`ln -s ~/V*t`), may be the vault
        target = paths.resolve_path(place)
        if git_read.rel_to(home, target) is not None or git_read.rel_to(target, home) is not None:
            return True
    return False


# What Python's str.split (and `\s`, and shlex for `\r`) splits on but zsh keeps inside a word; a test pins it to
# every str.isspace() character but a space, tab or newline.
_WORD_BLANKS = re.compile("[\x0b\x0c\r\x1c\x1d\x1e\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]")
_BLANK_NAMES = {"\x0b": "vertical tab", "\x0c": "form feed", "\r": "carriage return", "\x85": "next line"}


def _word_blank(command: str) -> str | None:
    """The first of :data:`_WORD_BLANKS` in ``command`` outside the here-document bodies it only reads as data
    (a body a program may run counts), or None. zsh keeps such a character inside a word (`cut<CR>/../bin/sh` is
    one program, `k<CR>` one file name, `k[<CR>-z]` one glob), where the gate's readers would split."""
    if not _WORD_BLANKS.search(command):
        return None
    from scout.kb.raw_read import _heredoc_parts

    outer, run_bodies = _heredoc_parts(command)
    for text in (outer, *run_bodies):
        m = _WORD_BLANKS.search(text)
        if m:
            return m.group()
    return None


def _deny_word_blank(blank: str) -> str:
    import unicodedata

    name = _BLANK_NAMES.get(blank) or unicodedata.name(blank, "").lower() or "an unnamed blank"
    return (
        f"{MARK} A scheduled run's command separates its words with plain spaces, tabs and newlines. This one holds "
        f"a {name} (U+{ord(blank):04X}) outside a here-document's text, which the shell keeps inside a word, so the "
        "command can't be judged as it would run. Retype it without that character."
    )


# A command names the vault's KB folders: one spelled out, or action-items/ itself (which holds context/).
_NAMES_KB_FOLDER = re.compile(r"(?:^|[\s'\"=/])action-items/?(?=$|[\s'\";&|)])", re.IGNORECASE)


def _names_vault(command: str, vault: Path, env: Mapping[str, str]) -> bool:
    """Whether ``command`` spells the vault (its path, or ``~/…``, ``$HOME/…``, ``${HOME}/…``) or a KB folder."""
    text = command.casefold()
    if is_kb_path(text) or _NAMES_KB_FOLDER.search(command):
        return True
    spellings = {str(vault), str(paths.resolve_path(vault))}
    home = env.get("HOME")
    if home:
        try:
            rel = paths.resolve_path(vault).relative_to(paths.resolve_path(home)).as_posix()
        except ValueError:
            rel = None
        if rel:
            spellings |= {f"~/{rel}", f"$HOME/{rel}", f"${{HOME}}/{rel}"}
    return any(sp.casefold() in text for sp in spellings)


def _expand_home(text: str, env: Mapping[str, str]) -> str:
    """``text`` with a leading ``~``, ``$HOME`` or ``${HOME}`` as the run's HOME (``env``), not the hook's own."""
    from scout.kb import hook_paths

    return hook_paths._expand(text, env)


def _engine_repo(read: GitRead, folder: str | None, vault: Path, env: Mapping[str, str]) -> str | None:
    """Whether a form of the engine-change flow (``read.engine``) runs where it may: in a repository whose top is
    under ~/.scout-worktrees and has no tie to the vault's (not it, not in or above the vault), whose config runs no
    command, and whose origin is Scout's remote. A folder not on disk yet counts only below a clone the
    same command made first. "engine:<why>" or "config:<key>" when it doesn't, else None."""
    from scout.kb import git_allow, git_read

    home = env.get("HOME")
    if not home or folder is None:
        return "engine:a folder the gate can't work out"
    root = paths.resolve_path(Path(home) / git_allow.WORKTREES)
    here = paths.resolve_path(folder)
    if not os.path.lexists(folder):
        clones = [paths.resolve_path(Path(c)) for c in read.cloned]
        made = any(here == c or c in here.parents for c in clones)
        return None if made and root in here.parents else "engine:a folder that isn't a clone in ~/.scout-worktrees"
    repo = git_read.find_repo(here, None, None)
    if repo is None or git_read.rel_to(root, repo[0]) in (None, ""):
        return "engine:a repository outside ~/.scout-worktrees"
    home_vault = paths.resolve_path(vault)
    ours = git_read.find_repo(home_vault, None, None)
    if (
        (ours is not None and git_read.same_folder(repo[1], ours[1]))
        or git_read.rel_to(home_vault, repo[0]) is not None
        or git_read.rel_to(repo[0], home_vault) is not None
    ):
        return "engine:the vault's repository"
    # Its own .git folder (no .git file naming one elsewhere, no link, no linked worktree), as `git clone` makes it,
    # reached through no link below ~/.scout-worktrees (review of #817, round 8: is_dir() follows a link).
    dotgit = repo[0] / ".git"
    if dotgit.is_symlink() or not dotgit.is_dir() or not git_read.same_folder(repo[1], dotgit):
        return "engine:a repository whose .git isn't its own folder"
    spelled_root = Path(os.path.normpath(Path(home) / git_allow.WORKTREES))
    spelled = Path(os.path.normpath(folder))
    if spelled_root.is_symlink() or any(
        p.is_symlink() for p in (spelled, *spelled.parents) if p != spelled_root and spelled_root in p.parents
    ):
        return "engine:a clone reached through a link"
    if any((repo[1] / name).exists() for name in ("config.worktree", "worktrees", "commondir")):
        return "engine:a repository with linked worktrees"
    entries = git_read.read_config(repo[1] / "config")
    if entries is None:
        return "engine:an unreadable config"
    odd = _engine_config_odd(entries)
    if odd is not None:
        return f"engine:a config key a clone doesn't write ({odd})"
    if not any(k == "remote.origin.url" for k, _ in entries):
        return "engine:a repository whose origin isn't Scout's"
    hook = git_read.hooks_run(repo[1], repo[0], read.sub, entries, strict=True)
    if hook is not None:
        return f"engine:a repository with {hook}"
    if ours is not None and git_read.holds_history(repo[1], ours[1]):
        return "engine:a repository holding the vault's history"
    return None


# What `git clone` writes into a repository's config (and `push -u` adds): any other key is no clone of Scout's.
_CLONE_CONFIG = {
    "core.repositoryformatversion", "core.filemode", "core.bare", "core.logallrefupdates", "core.ignorecase",
    "core.precomposeunicode", "core.symlinks",
}  # fmt: skip


def _engine_config_odd(entries: list[tuple[str, str]]) -> str | None:
    """The first key of an engine clone's config that `git clone` and `git push -u` don't write, or that holds
    another value than theirs (review of #817, round 7: no push refspec, pushurl, url rewrite or hooksPath)."""
    from scout.kb import git_allow

    for key, value in entries:
        if key in _CLONE_CONFIG:
            if key == "core.bare" and value.lower() not in ("false", "no", "off", "0"):
                return key
            continue
        if key == "remote.origin.url":
            if value not in git_allow.SCOUT_REMOTES:
                return key
            continue
        if key == "remote.origin.fetch":
            if value != "+refs/heads/*:refs/remotes/origin/*":
                return key
            continue
        m = re.fullmatch(r"branch\.(.+)\.(remote|merge)", key)
        if m is not None:
            want = "origin" if m[2] == "remote" else f"refs/heads/{m[1]}"
            if value.lower() != want.lower():
                return key
            continue
        return key
    return None


def _git_tree_reads_kb(
    read: GitRead,
    where: str,
    vault: Path,
    env: Mapping[str, str],
    resolve: Callable[[str], str | None],
    text_of: Callable[[str], str | None],
    *,
    policy: Policy | None = None,
) -> str | None:
    """What a run's git call reads (scout.kb.git_read), judged by the repository paths git reads: "kb" (a KB
    note or folder, or a pathspec that covers one), "whole" (the vault's repository with no path to bound it),
    "unresolved" (a folder, repository or path the gate can't work out), else None.

    The folder git runs in is ``where`` (live_run's, -C applied). The repository is found as git finds it
    (``--git-dir``/``GIT_DIR``, ``--work-tree``/``GIT_WORK_TREE``, else the nearest ``.git`` above), and only the
    vault's own repository (the same common git folder, by file identity: a linked worktree of it counts) holds
    the KB. A tree path is the folder's place below the repository's top plus a ``./``/``../`` path, or a path
    from the top; it is judged against the vault's place in its repository, ignoring letter case. A path before
    ``--`` that is no file on disk (and no wildcard) is git's rev, not a path."""
    from scout.kb import git_read

    folder = resolve(where or ".")
    if folder is None:
        return "unresolved"
    here = paths.resolve_path(folder)

    def at(word: str | None, name: str) -> Path | None | str:
        """``--git-dir``/``--work-tree`` as live_run placed it (from the session's folder), else the run's
        ``GIT_DIR``/``GIT_WORK_TREE``, which git takes from the folder it runs in."""
        if word is not None:
            found = resolve(word)
            return "unresolved" if found is None else paths.resolve_path(found)
        raw = env.get(name)
        if not raw:
            return None
        expanded = Path(os.path.expanduser(raw))
        return paths.resolve_path(expanded if expanded.is_absolute() else here / expanded)

    git_dir, work_tree = at(read.git_dir, "GIT_DIR"), at(read.work_tree, "GIT_WORK_TREE")
    if isinstance(git_dir, str) or isinstance(work_tree, str):
        return "unresolved"
    repo = git_read.find_repo(here, git_dir, work_tree)

    def disk_diff() -> str | None:
        """``git diff <a> <b>`` outside a repository, or with a path outside its work tree, compares the files on
        disk, as ``--no-index`` does (review of #817, round 7): each path is judged as a folder reader's."""
        for word in [*read.maybe_paths, *read.pathspecs]:
            text = text_of(word)
            if text is None:
                return "unresolved"
            target = paths.resolve_path(here / _expand_home(text, env))
            if policy is not None and _local_only_hit(vault, str(target), policy, covers=True):
                return _LOCAL_ONLY_FORM
            rel = _vault_rel(vault, target)
            if rel is None:
                if vault.resolve().is_relative_to(target):
                    return "kb"  # a folder above the vault
            elif rel == "." or is_kb_path(rel) or any(d.startswith(rel + "/") for d in KB_DIRS):
                return "kb"
        return None

    if repo is None:
        if read.vault_only:  # git refuses a write with no repository; the vault's folder is fine (and isn't one yet)
            return None if git_read.rel_to(paths.resolve_path(vault), here) is not None else "outside"
        return disk_diff() if read.sub == "diff" else None  # else not a repository: git reads nothing of a tree
    if read.sub == "diff" and read.reads:
        for word in [*read.maybe_paths, *read.pathspecs]:
            text = text_of(word)
            target = None if text is None else paths.resolve_path(here / _expand_home(text, env))
            if target is not None and os.path.lexists(target) and git_read.rel_to(repo[0], target) is None:
                found = disk_diff()  # a path outside the work tree: git compares the files
                if found is not None:
                    return found
                break
    home = paths.resolve_path(vault)
    ours = git_read.find_repo(home, None, None)
    vault_at: str | None  # the vault's place below the repository's top, "" when it is the top
    top_in: str | None = None  # or the top's place in the vault, when the top is inside it
    foreign = False  # a repository with no tie to the vault's: judged by the paths it names, as if laid out so
    if ours is not None and git_read.same_folder(repo[1], ours[1]):
        vault_at = git_read.rel_to(ours[0], home) or ""
    else:
        if read.vault_only:
            return "outside"
        runs = git_read.config_runs(repo[1], read.sub, repo[0])
        if runs is not None:
            return f"config:{runs}"
        if ours is not None and git_read.holds_history(repo[1], ours[1]):
            return "holds:"  # an alternate into the vault's objects, or a copy of them (review of #817, round 7)
        if ours is not None and read.reads and read.sub in ("show", "diff", "log"):
            # An object of the vault's, by content (round 8: a fingerprint alone is beatable): any rev the call
            # names, or HEAD for a bare `show`, that the vault's own store holds too.
            revs = [*read.objects, *read.maybe_paths] or (["HEAD"] if read.sub == "show" else [])
            for word in revs:
                text = text_of(word)
                if text is None or os.path.lexists(here / _expand_home(text, env)):
                    continue
                oid = git_read.git_out(repo[1], ["rev-parse", "--verify", "-q", f"{text}^{{object}}"])
                if not oid or git_read.git_out(ours[1], ["cat-file", "-e", oid]) is None:
                    continue
                kind = git_read.git_out(repo[1], ["cat-file", "-t", oid])
                if kind in ("commit", "tag") and read.pathspecs:
                    continue  # a commit whose output its pathspecs bound: those are judged by name below
                return "holds:"
        # Another repository whose work tree is the vault, or in or above it (`core.worktree`, `--work-tree`):
        # its index and history hold the vault's files at the same places (review of #817, round 5).
        vault_at = git_read.rel_to(repo[0], home)
        top_in = None if vault_at is not None else git_read.rel_to(home, repo[0])
        if vault_at is None and top_in is None:
            if repo[2]:
                return "unresolved"  # its config includes a file that may move its work tree
            if not read.reads:
                return None
            # It may still hold the vault's history (a fetch from it, an alternate, objects copied in): a tree path
            # or pathspec that names a KB path is refused there too (review of #817, round 6). Only one that names
            # it: a folder above the KB, a wildcard or no path at all is any repository's ordinary use.
            foreign, vault_at = True, ""
    if not read.reads:
        if policy is None or foreign:
            return None  # the call reads no tree (`git status`): only its repository's config was in question
        from scout.kb.privacy import dir_covers_local_only, path_is_local_only

        vault_at_cf = (vault_at or "").casefold()
        top_in_cf = None if top_in is None else top_in.casefold()
        prefix_na = git_read.rel_to(repo[0], here) or ""

        def _to_v(tree: str) -> str | None:
            t = tree.casefold()
            if top_in_cf is not None:
                return (top_in_cf + "/" + t).strip("/") if top_in_cf else t
            if not vault_at_cf:
                return t
            return "" if t == vault_at_cf else (t[len(vault_at_cf) + 1 :] if t.startswith(vault_at_cf + "/") else None)

        def _cov_lo(tree: str) -> bool:
            rest = _to_v(tree)
            if rest is None:
                return False
            return dir_covers_local_only(rest or ".", policy, vault=vault)

        def _reach_lo(tree: str) -> bool:
            rest = _to_v(tree)
            if rest is None:
                return False
            if not rest:
                return dir_covers_local_only(".", policy, vault=vault)
            return path_is_local_only(rest, policy) or dir_covers_local_only(rest, policy, vault=vault)

        if read.sub in ("log", "reflog", "show", "shortlog", "rev-list", "cherry", "show-branch"):
            return _LOCAL_ONLY_GIT_FORM if dir_covers_local_only(".", policy, vault=vault) else None
        if read.sub in (
            "status",
            "diff",
            "diff-tree",
            "diff-index",
            "diff-files",
            "whatchanged",
            "ls-files",
            "ls-tree",
        ):
            bounded_na = False
            for word, sure in [*((w, True) for w in read.pathspecs), *((w, False) for w in read.maybe_paths)]:
                text = text_of(word)
                if text is None:
                    return _LOCAL_ONLY_GIT_FORM
                if sure and _is_exclusion(text):
                    continue
                on_disk = os.path.lexists(here / _expand_home(text, env))
                tree = git_read.tree_path(text, prefix_na, pathspec=True)
                if tree is not None and _reach_lo(tree):
                    return _LOCAL_ONLY_GIT_FORM
                if not sure and not (git_read.WILD.search(text) or on_disk):
                    continue
                bounded_na = True
            if bounded_na:
                return None
            check_base = prefix_na if read.sub in ("ls-files", "ls-tree") else ""
            return _LOCAL_ONLY_GIT_FORM if _cov_lo(check_base) else None
        return None
    vault_at = (vault_at or "").casefold()
    top_in = None if top_in is None else top_in.casefold()

    def to_vault(tree: str) -> str | None:
        """A tree path's place in the vault ("" for the vault itself), or None outside it."""
        tree = tree.casefold()
        if top_in is not None:
            joined = posixpath.normpath(posixpath.join(top_in or ".", tree or "."))
            return "" if joined == "." else joined
        if not vault_at or tree == vault_at:
            return tree if not vault_at else ""
        return tree[len(vault_at) + 1 :] if tree.startswith(vault_at + "/") else None

    def tree_of(rel: str) -> str | None:
        """A vault path's tree path, or None when the repository's tree doesn't hold it."""
        if top_in is not None:
            if not top_in:
                return rel
            return "" if rel == top_in else (rel[len(top_in) + 1 :] if rel.startswith(top_in + "/") else None)
        return posixpath.join(vault_at, rel) if vault_at else rel

    kb_dirs = [t for t in (tree_of(d) for d in KB_DIRS) if t is not None]
    kb_index = tree_of("knowledge-base.md")
    prefix = git_read.rel_to(repo[0], here) or ""
    in_git_dir = git_read.rel_to(repo[1], here) is not None or ".git" in prefix.casefold().split("/")
    if in_git_dir:
        prefix = ""  # inside the git folder git works from the top (`git -C .git grep x HEAD` reads it all)

    def in_kb(tree: str) -> bool:
        rest = to_vault(tree)
        return rest is not None and rest != "" and is_kb_path(rest)

    def covers(tree: str) -> bool:  # a pathspec matches every path below it
        if foreign:
            return in_kb(tree)
        tree = tree.casefold()
        if top_in is None and vault_at and (tree == "" or vault_at.startswith(tree + "/")):
            return True  # a folder above the vault
        rest = to_vault(tree)
        return rest is not None and (rest == "" or is_kb_path(rest) or any(d.startswith(rest + "/") for d in KB_DIRS))

    def reaches(spec: str) -> bool:
        """A pathspec matches a KB path: it is one, or a folder above one, or a wildcard (whose ``*`` crosses
        folders, as git's does) that matches a KB folder or a note on disk."""
        fixed = git_read.fixed_part(spec)
        if foreign:
            return in_kb(fixed)
        if fixed == spec:
            return covers(spec)
        if in_kb(fixed):
            return True
        if not covers(fixed):
            return False  # the wildcard starts below a folder outside the KB
        pattern = python_glob(spec.casefold())  # git negates a bracket with `^` too
        if any(fnmatch.fnmatchcase(d, pattern) for d in kb_dirs):
            return True
        return _kb_file_matches(vault, tree_of, pattern)

    def left_in(root: str, excluded: list[str]) -> bool:
        """Whether everything below ``root`` but the ``excluded`` paths still holds a KB path (a wildcard
        exclusion is taken as excluding nothing)."""
        if foreign:
            return False
        root = root.casefold()

        def out(path: str) -> bool:
            return any(e == "" or path == e or path.startswith(e + "/") for e in excluded)

        if in_kb(root):
            return not out(root)
        targets = [*kb_dirs, *([kb_index] if kb_index is not None else [])]
        if root == "" and to_vault("") and is_kb_path(to_vault("") or ""):
            return not out("")  # the whole tree is inside the KB
        return any((root == "" or t.startswith(root + "/")) and not out(t) for t in targets)

    def in_lo(tree: str) -> bool:
        if policy is None:
            return False
        from scout.kb.privacy import path_is_local_only

        rest = to_vault(tree)
        return rest is not None and rest != "" and path_is_local_only(rest, policy)

    def covers_lo(tree: str) -> bool:
        if policy is None:
            return False
        from scout.kb.privacy import dir_covers_local_only

        if foreign:
            return in_lo(tree)
        tree_cf = tree.casefold()
        if top_in is None and vault_at and (tree_cf == "" or vault_at.startswith(tree_cf + "/")):
            return dir_covers_local_only(".", policy, vault=vault)
        rest = to_vault(tree_cf)
        return rest is not None and dir_covers_local_only(rest or ".", policy, vault=vault)

    def reaches_lo(spec: str) -> bool:
        if policy is None:
            return False
        fixed = git_read.fixed_part(spec)
        if foreign:
            return in_lo(fixed)
        if fixed == spec:
            return covers_lo(spec)
        if in_lo(fixed):
            return True
        if not covers_lo(fixed):
            return False
        pattern = python_glob(spec.casefold())
        for sample in _local_only_samples(policy):
            tree = tree_of(sample)
            if tree is not None and fnmatch.fnmatchcase(tree.casefold(), pattern):
                return True
        return False

    bounded, unresolved = False, False
    whole_trees = read.sub in git_read.TREE_READERS  # `git grep x HEAD:dir` reads all below dir
    for word in read.trees:
        text = text_of(word)
        if text is None:
            unresolved = True
            continue
        tree = git_read.tree_path(text, prefix, pathspec=False)
        bounded = True
        if tree is not None and (covers(tree) if whole_trees else in_kb(tree)):
            return "kb"
        if tree is not None and (covers_lo(tree) if whole_trees else in_lo(tree)):
            return _LOCAL_ONLY_FORM
    for word in read.objects:  # a names-only show: a blob among its revs prints the blob (review of #817, round 7)
        text = text_of(word) or word  # its revs hold no `$` (parse records a show with one as whole-repo)
        if not in_git_dir and os.path.lexists(here / _expand_home(text, env)):
            continue  # a path: names only
        if git_read.object_type(repo[1], text) == "blob":
            if foreign:
                return "kb"  # another repository's blob: no tree of the vault's to place it in
            oid = git_read.git_out(repo[1], ["rev-parse", "--verify", "-q", f"{text}^{{blob}}"]) or ""
            places = git_read.blob_paths(repo[1], oid) if oid else None
            # The vault's own blob prints a file: refused when it is a KB note's (anywhere in the history), or when
            # git can't say whose it is; a blob only ever at other paths prints nothing of the KB.
            if not places or any(in_kb(place) for place in places):
                return "kb"
            if any(in_lo(place) for place in places):
                return _LOCAL_ONLY_FORM
        elif policy is not None and not foreign and covers_lo(""):
            return _LOCAL_ONLY_GIT_FORM
    excluded: list[str] = []
    included = False
    for word in read.pathspecs:  # the exclusions first: `-- . ':!knowledge-base' …` reads what they leave
        text = text_of(word)
        if text is not None and _is_exclusion(text):
            left = git_read.exclusion(text, prefix)
            if left is not None and not git_read.WILD.search(left):
                excluded.append(left.casefold())
    for word, sure in [*((w, True) for w in read.pathspecs), *((w, False) for w in read.maybe_paths)]:
        text = text_of(word)
        if text is None:
            unresolved = True
            continue
        if sure and _is_exclusion(text):
            continue  # an exclusion reads nothing itself
        on_disk = not in_git_dir and os.path.lexists(here / _expand_home(text, env))  # .git/HEAD is no path
        if not sure and not (git_read.WILD.search(text) or on_disk):
            continue  # a rev (`HEAD~3`, `main`), as git takes a word that names no file
        tree = git_read.tree_path(text, prefix, pathspec=True)
        bounded = included = True
        if tree is not None and reaches_lo(tree):
            return _LOCAL_ONLY_FORM
        if tree is not None and reaches(tree):
            if excluded and not foreign and not git_read.WILD.search(tree) and not left_in(tree, excluded):
                continue  # every KB path below it is excluded
            return "kb"
    if not included and any(_is_exclusion(w) for w in read.pathspecs):
        # Only exclusions: git reads everything else, below its folder (grep, archive) or in the whole tree.
        base = prefix if read.sub in git_read.PREFER_CWD else ""
        if covers_lo(base):
            return _LOCAL_ONLY_FORM
        if left_in(base, excluded):
            return "kb"
        bounded = True
    if foreign:
        return None
    if unresolved:
        return "unresolved"
    if bounded or read.unbounded is None:
        return None
    if read.unbounded == "cwd":
        if covers(prefix):
            return "kb"
        return _LOCAL_ONLY_FORM if covers_lo(prefix) else None
    return "whole"


def _is_exclusion(word: str) -> bool:
    from scout.kb import git_read

    return git_read.is_exclusion(word)


GIT_GLOB_CAP = 20000  # KB files a git pathspec's wildcard is matched against; more counts as a match


def _kb_file_matches(vault: Path, tree_of: Callable[[str], str | None], pattern: str) -> bool:
    """Whether a git wildcard pathspec (casefolded, from the repository's top) matches a KB note on disk; ``tree_of``
    gives a vault path's tree path."""
    seen = 0
    for kb_dir in KB_DIRS:
        root = vault / kb_dir
        for folder, _dirs, files in os.walk(root):
            for name in files:
                seen += 1
                if seen > GIT_GLOB_CAP:
                    return True  # fail closed: too many to look through in time
                rel = (Path(folder) / name).relative_to(vault).as_posix().casefold()
                tree = tree_of(rel)
                if tree is not None and fnmatch.fnmatchcase(tree, pattern):
                    return True
    index = tree_of("knowledge-base.md")
    return index is not None and fnmatch.fnmatchcase(index, pattern)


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


def _escaped(target: str) -> str:
    """``target`` with each character live_run marked quoted (``UNSHIELD``) written as a backslash escape, the
    form :func:`scout.kb.hook_paths.secret_glob` reads as literal."""
    from scout.kb.live_run import UNSHIELD

    return "".join("\\" + UNSHIELD[c] if c in UNSHIELD else c for c in target)


# POSIX classes in a bracket, as ranges Python's glob reads. Any other class makes the bracket any one character.
_GLOB_CLASSES = {
    "upper": "A-Z", "lower": "a-z", "alpha": "A-Za-z", "digit": "0-9", "alnum": "A-Za-z0-9", "word": "A-Za-z0-9_",
    "xdigit": "0-9A-Fa-f",
}  # fmt: skip


def _shell_brackets(target: str) -> str:
    """``target`` with each bracket written as Python's glob must read it to match what the shell does: ``[^x]``
    is ``[!x]`` ("not x", where Python reads ``^`` or ``x``) and a POSIX class is its ranges (review of #861, B6;
    #873 adds a fuller translation on its branch)."""
    out: list[str] = []
    i = 0
    while i < len(target):
        if target[i] != "[":
            out.append(target[i])
            i += 1
            continue
        j = i + 1
        negate = j < len(target) and target[j] in "^!"
        j += negate
        body: list[str] = []
        if j < len(target) and target[j] == "]":
            body.append("]")
            j += 1
        unknown = False
        while j < len(target) and target[j] != "]":
            if target.startswith("[:", j) and (k := target.find(":]", j + 2)) > 0:
                name = target[j + 2 : k]
                unknown = unknown or name not in _GLOB_CLASSES
                body.append(_GLOB_CLASSES.get(name, ""))
                j = k + 2
                continue
            body.append(target[j])
            j += 1
        if j >= len(target) and negate and target[i + 2 : i + 3] == "]":  # `[!]` never closing: zsh's any one
            out.append("?")
            i += 3
            continue
        if j >= len(target):  # never closes: the shell reads a `[` (and Python's glob a literal one too)
            out.append(target[i])
            i += 1
            continue
        if unknown or not body:
            out.append("?")  # a class the gate doesn't spell: any one character, a superset
        else:
            out.append("[" + ("!" if negate else "") + "".join(body) + "]")
        i = j + 1
    return "".join(out)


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
    pattern = _shell_brackets(target)
    import itertools
    import threading

    found: list[str] = []
    over = threading.Event()

    def expand() -> None:
        # `pattern` is #861's bracket translation (`^` negation, POSIX classes as ranges), which covers what
        # shell_syntax.python_glob does for the matchers and is exact where that one widens to `?`.
        for match in itertools.islice(glob.iglob(pattern, recursive=True), GLOB_CAP + 1):  # zsh: `**/` recurses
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


def _secret_tool_read(
    tool: str, tool_input: Mapping[str, Any], cwd: Path, env: Mapping[str, str], *, conv_id: Any = None
) -> str | None:
    """A run's Read of one of Scout's secrets or the owner's credential files, or a Grep/Glob that searches them (the
    Telegram two and ~/.ssh's public files excepted)."""
    from scout.kb import hook_paths

    run_conv = conv_id if isinstance(conv_id, str) and conv_id else None

    def full(raw: str) -> str:
        expanded = hook_paths._expand(raw, env)
        return expanded if os.path.isabs(expanded) else str(cwd / expanded)

    if tool == "Read":
        raw = tool_input.get("file_path")
        if not isinstance(raw, str) or not raw:
            return None
        target = full(raw)
        found = hook_paths.secret_read(target, env)
        if found is not None:
            return found
        return _OTHER_AGY_CONV_FORM if _other_agy_conversation(target, env, conv_id=run_conv, covers=False) else None
    raw = tool_input.get("path")
    root = full(raw) if isinstance(raw, str) and raw else str(cwd)
    found = hook_paths.secret_read(root, env)
    if found is not None:
        return found
    if _other_agy_conversation(root, env, conv_id=run_conv, covers=False):
        return _OTHER_AGY_CONV_FORM
    # The filter, matched as a pattern against every secrets path (not by its spelling: `~/.scout-secr*/**`).
    # Grep reads every file its filter lets through; Glob lists names, which a pattern naming the secrets folder,
    # or anything below it, lists. Either may match a leading `.`: Claude Code's search takes in dot files.
    text = str(tool_input.get("pattern" if tool == "Glob" else "glob") or "").strip()
    included = [g for g in _filter_pieces(text) if not g.startswith("!")]
    if not included:  # no filter, or only exclusions: every file below the path
        held = hook_paths.held_secrets(root, env)
        if held is not None:
            return held
        return _OTHER_AGY_CONV_FORM if _other_agy_conversation(root, env, conv_id=run_conv, covers=True) else None
    for one in included:
        for form in _filter_forms(one, root):
            found = hook_paths.secret_pattern(form, env, options=True, covers=tool == "Grep")
            if found is not None:
                return found
            if _filter_reaches_agy_conv(form, env, conv_id=run_conv):
                return _OTHER_AGY_CONV_FORM
    return None


def _filter_pieces(text: str) -> list[str]:
    """A Grep/Glob filter's globs: brace lists expanded (Claude Code's search expands them), each whole and split
    at whitespace and commas (several globs in one filter), so a split the tool makes is one judged here too."""
    pieces: list[str] = []
    for one in _braces(text):
        pieces += [one.strip(), *re.split(r"[\s,]+", one)]
    return [p for p in dict.fromkeys(pieces) if p]


def _filter_forms(glob: str, root: str) -> list[str]:
    """The paths a Grep/Glob filter ``glob`` names below the search's ``root``, as patterns: an absolute one (``/``,
    ``~``) as itself; one with a folder in it anchored at the root (ripgrep's rule, a leading ``/`` too); a bare
    name at any depth, and at the top for a glob that reads it that way."""
    from scout.kb.hook_paths import glob_escape

    out = [glob] if glob.startswith(("/", "~")) else []
    if glob.startswith("~"):
        return out
    base = glob_escape(root.rstrip("/"))
    rel = glob.lstrip("/")
    out.append(f"{base}/{rel}")
    if "/" not in rel.rstrip("/"):
        out.append(f"{base}/**/{rel}")
    return out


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
    for one in map(python_glob, _braces(pattern)):  # `*.{json,ledger}`: Claude Code's Glob expands braces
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
        if not isinstance(raw, str) or not raw:
            return None
        found = hook_paths.agent_text_read(full(raw), vault, env)
        if found is None and agent_folders(vault):
            found = hook_paths.owner_snapshot_read(full(raw), vault, env)
        return found
    raw = tool_input.get("path")
    root = full(raw) if isinstance(raw, str) and raw else str(cwd)
    if hook_paths.agent_text_read(root, vault, env) is not None:
        return hook_paths.AGENT_TEXT
    if tool == "Grep" and _grep_reaches_snapshot(root, str(tool_input.get("glob") or ""), vault, env):
        return hook_paths.OWNER_SNAPSHOT
    if not hook_paths.holds_agent_text(root, vault, env):
        return None
    pattern = str(tool_input.get("pattern" if tool == "Glob" else "glob") or "").strip()
    if (tool == "Grep" and not pattern) or _filter_reaches_copies(pattern):
        return hook_paths.AGENT_TEXT
    return None


# A Grep filter that could match one of the owner's snapshots, as a path from each folder above it would read.
_SNAPSHOT_SAMPLES = tuple(
    prefix + name
    for prefix in ("", "relate/", ".scout-cache/relate/")
    for name in ("full-0123456789abcdef.rl", ".tmp-full-1-1.rl")
)


def _grep_reaches_snapshot(root: str, glob: str, vault: Path, env: Mapping[str, str]) -> bool:
    """Whether a Grep below ``root`` with the filter ``glob`` reads the owner's snapshot (Glob only lists names)."""
    from scout.kb import hook_paths
    from scout.kb.lint_config import glob_match

    if not agent_folders(vault) or hook_paths.owner_snapshot_read(root, vault, env, covers=True) is None:
        return False
    globs = [python_glob(one.lstrip("/")) for one in _filter_pieces(glob.strip()) if not one.startswith("!")]
    return not globs or any(
        fnmatch.fnmatch(sample, one) or glob_match(one, sample) for one in globs for sample in _SNAPSHOT_SAMPLES
    )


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


def _kb_tail_read(vault: Path, raw: str, kb_paths: dict[str, list[tuple[str, str]]]) -> bool:
    """Whether a read from a folder the gate can't place (live_run.KB_TAIL: the reader's kind, NUL, what it names
    past that folder) may read the KB: some path in it ends with that tail, its globs matched part by part (``**``
    any number of folders), case-folded as the disk compares names. That folder may be any, so the tail is all the
    gate knows. A "file" reader counts a KB note, a "folder" reader a KB folder too, and a "covers" reader the vault
    and the folders above it as well. ``kb_paths`` holds the KB's paths by their folded last name (each tagged
    "file", "folder" or "above"), listed the first time a call needs them."""
    kind, _, tail = raw.partition("\0")
    if not kb_paths:
        _list_kb(vault, kb_paths)
    tail = fold(tail)
    pattern = re.compile("(?:^|/)" + _tail_glob(tail) + "$", re.DOTALL)
    last = tail.rsplit("/", 1)[-1]
    names = [last] if not re.search(r"[*?\[]", last) else list(kb_paths)
    counted = {"file": ("file",), "folder": ("file", "folder")}.get(kind, ("file", "folder", "above"))
    return any(
        tag in counted and pattern.search(path) is not None for name in names for path, tag in kb_paths.get(name, [])
    )


def _list_kb(vault: Path, kb_paths: dict[str, list[tuple[str, str]]]) -> None:
    """Fill ``kb_paths`` (see :func:`_kb_tail_read`): every file and folder below the KB's folders, the index note,
    and the vault and the folders above it (a "covers" reader's). A link is listed, not followed."""
    kb_paths[""] = []  # listed, even when the KB is empty

    def add(path: str, tag: str) -> None:
        kb_paths.setdefault(fold(os.path.basename(path)), []).append((fold(path), tag))

    for root in [*(vault / d for d in KB_DIRS), vault / "knowledge-base.md"]:
        if root.is_file():
            add(str(root), "file")
        for top, dirs, files in os.walk(root):
            add(top, "folder")
            for name in files:
                add(os.path.join(top, name), "file")
            for name in dirs:
                if os.path.islink(os.path.join(top, name)):
                    add(os.path.join(top, name), "file")  # os.walk doesn't go into it
    for above in [vault, *vault.parents]:
        if above.name:
            add(str(above), "above")


def _tail_glob(tail: str) -> str:
    """A regex for a path's tail as the shell globs it, part by part: ``*`` and ``?`` within one name, a bracket
    as one character, ``**`` any number of folders (zsh's), anything else as itself. A run of ``**`` parts is one
    (``**/**/`` matches what ``**/`` does), as each more would multiply the regex's backtracking (review of #1046)."""
    parts = [p for k, p in enumerate(tail.split("/")) if not (p == "**" and tail.split("/")[k - 1 : k] == ["**"])]
    if parts.count("**") > 4:
        parts = ["**", parts[-1]]  # more apart (`**/a*/**/a*/…`): any path ending in its last part, a superset
    out: list[str] = []
    for k, part in enumerate(parts):
        last = k == len(parts) - 1
        if part == "**":
            out.append("[^/]*(?:/[^/]*)*" if last else "(?:[^/]*/)*")
            continue
        piece: list[str] = []
        i = 0
        while i < len(part):
            c = part[i]
            close = part.find("]", i + 2) if c == "[" else -1
            if c == "*":
                piece.append("[^/]*")
            elif c == "?":
                piece.append("[^/]")
            elif close != -1:
                body = part[i + 1 : close]
                body = "^" + body[1:] if body[:1] in ("!", "^") else body
                piece.append("[" + body.replace("\\", "\\\\") + "]")
                i = close
            else:
                piece.append(re.escape(c))
            i += 1
        out.append("".join(piece) + ("" if last else "/"))
    return "".join(out)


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
    from scout.kb import hook_paths
    from scout.kb.reader import is_scheduled, resolve_reader

    env = os.environ if env is None else env
    if not is_scheduled(env):
        return None  # the owner's own session: never gated
    hook_paths.begin_removal_walks()  # one call's budget for the git-dir walks of removals (#985, round 3, F1)
    src = stdin if stdin is not None else sys.stdin
    try:
        payload = json.load(src)
        if not isinstance(payload, dict):
            raise ValueError("payload is not an object")
        reader = resolve_reader(None, env)
        reason = decide(payload, reader=reader, mode=env.get("SCOUT_MODE") or reader, env=env)
    except Exception as exc:  # noqa: BLE001 — a run fails closed
        error_log.record("hook:kb-read-gate", exc)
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
