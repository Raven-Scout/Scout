"""Local git repositories as ``scoutctl try`` items: the user's own recent TODOs and unmerged branches.

Repos come from the working directories of recent Claude Code sessions plus a few conventional code
folders under the home directory. Only repos with a commit in the last 30 days count: anyone's for a
session's repo, the user's own for one found in a code folder. TODOs count only when the user added them, never in a
Markdown file (the notes source reads those) or a private file (:mod:`scout.first_run.privacy`).
Every git call is bounded (5 s) and read-only; a repo that misbehaves is skipped, never fatal. A repo's own
config is untrusted: no program it names is run, and no object is fetched from its remote.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scout.first_run.model import Item, MineContext, SourceReport, cannot_list
from scout.first_run.privacy import in_private, is_private
from scout.first_run.redact import clip, head, redact, redact_path, scrub
from scout.first_run.sources.sessions import HOME_PROJECT, _excluded, same_folder

CODE_DIRS = ("code", "src", "projects", "dev", "Developer", "GitHub", "repos", "work")
GIT_DAYS = 30
OWN_DAYS = 365
MAX_REPOS = 25
_MAX_COMMITS = 300
_MAX_TODOS_PER_REPO = 50
_MAX_BRANCHES_PER_REPO = 10
_MAX_FILE_BYTES = 2_000_000
_SKIP_DIRS = {"node_modules", "venv", "site-packages", "target", "build", "dist"}
# Notes: the notes source reads these, with the same privacy rules, so a TODO in one is never found twice.
_NOTE_SUFFIXES = (".md", ".markdown")
_TODO = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b[:\s]*(.*)")
_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_COMMIT_MARK = "scout-commit-time:"
# Settings a repo's own .git/config could use to have a read run a program. (An external diff and a textconv filter
# are turned off by option, where the command that would use them is built.)
_SAFE_CONFIG = ("core.fsmonitor=false", "core.quotepath=false", "core.hooksPath=/dev/null", "log.showSignature=false")
# In a partial clone, reading a missing object fetches it. GIT_NO_LAZY_FETCH needs git 2.44; on an older git, allowing
# no transport stops the same fetch.
_NO_FETCH = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "none"}


def _git(repo: Path, *args: str, deadline: float | None = None) -> str | None:
    """Stdout of a read-only git command run in ``repo``; None on any failure.

    The timeout is 5 s, or the time left before ``deadline`` if that is less (no time left: not run).
    """
    timeout = 5.0 if deadline is None else min(5.0, deadline - time.monotonic())
    if timeout <= 0:
        return None
    cmd = ["git", *(a for c in _SAFE_CONFIG for a in ("-c", c)), "-C", str(repo), *args]
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", **_NO_FETCH}
    try:
        done = subprocess.run(
            cmd,
            timeout=timeout,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _horizon(ctx: MineContext) -> datetime:
    return ctx.now - timedelta(days=GIT_DAYS)


def _since(ctx: MineContext) -> str:
    """``--since`` argument: the window start as whole-second UTC."""
    return "--since=" + _horizon(ctx).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S +0000")


def _author(email: str) -> list[str]:
    """Author filter that matches exactly this address (git's header is ``Name <email>``)."""
    return ["--extended-regexp", "--author=<" + re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", email) + ">"]


def _email(repo: Path, ctx: MineContext) -> str:
    return (_git(repo, "config", "user.email", deadline=ctx.deadline) or "").strip()


def _subfolders(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if os.path.isdir(p) and not p.name.startswith("."))
    except OSError:
        return []


def _scan_candidates(ctx: MineContext) -> list[Path]:
    """Directories holding a ``.git`` entry, one or two levels below each conventional code folder.

    ``os.path`` tests throughout: ``Path.is_dir`` and ``Path.exists`` raise on an entry behind a locked folder, and
    one such entry must not hide its neighbours.
    """
    found: list[Path] = []
    for name in CODE_DIRS:
        for d in _subfolders(ctx.home / name):
            if os.path.exists(d / ".git"):
                found.append(d)
                continue
            if d.name not in _SKIP_DIRS:
                found.extend(c for c in _subfolders(d) if os.path.exists(c / ".git"))
    return found


def _stamp(out: str | None) -> float | None:
    return float(out.strip()) if out is not None and out.strip().isdigit() else None


def _last_commit(repo: Path, ctx: MineContext, *, mine_only: bool) -> float | None:
    """Unix time of the newest commit in the window on any local branch (or HEAD), or None.

    ``mine_only`` counts only the user's commits (any author when no email is configured). A repo a recent session
    ran in qualifies on anyone's commit: agents commit under a bot identity and squash merges land under a noreply
    address, so the user's own address would hide most of them.
    """
    args = ["log", "-1", "--format=%ct", _since(ctx), "--branches", "HEAD"]
    email = _email(repo, ctx) if mine_only else ""
    if email:
        args += _author(email)
    return _stamp(_git(repo, *args, "--", deadline=ctx.deadline))


def has_own_commit(repo: Path, ctx: MineContext) -> bool:
    """Whether the user committed to ``repo`` in the last year; False when no address is configured."""
    email = _email(repo, ctx)
    since = f"--since={(ctx.now - timedelta(days=OWN_DAYS)).astimezone(UTC):%Y-%m-%d}"
    args = ["log", "-1", "--format=%ct", since, *_author(email), "--branches", "HEAD"]
    return bool(email) and _stamp(_git(repo, *args, "--", deadline=ctx.deadline)) is not None


def _common_dir(repo: Path, deadline: float | None) -> Path | None:
    out = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir", deadline=deadline)
    return Path(out.strip()) if out and out.strip() else None


def repo_name(repo: Path, deadline: float | None = None, *, home: Path | None = None) -> str:
    """The repository's own name, the same for every checkout of it.

    A linked worktree (``.claude/worktrees/<random>``, ``~/.scout-worktrees/x``) is named after its main repo, as
    the sessions source names it: the parent of a ``.git`` common dir, or a bare common dir minus ``.git``. Falls
    back to the folder name when git can't say. A repo that is ``home`` itself (dotfiles) gets a neutral name: the
    folder's own name is the account name.
    """
    common = _common_dir(repo, deadline)
    if common is not None:
        name = common.parent.name if common.name == ".git" else common.name.removesuffix(".git")
        if common.name == ".git" and home is not None and same_folder(common.parent, home):
            return HOME_PROJECT
        if name:
            return name
    return repo.name


def discover_repos(ctx: MineContext, extra_roots: list[Path]) -> list[Path]:
    """Repo toplevels with a commit in the last 30 days, most recently committed first, at most 25.

    ``extra_roots`` (the working directories of recent sessions) qualify on anyone's commit; a repo found only by
    scanning the code folders needs one of the user's own. Several checkouts of one repository count once, as the
    one whose HEAD moved last.
    """
    if shutil.which("git") is None:
        return []
    from_sessions = len(extra_roots)
    seen: set[Path] = set()
    best: dict[Path, tuple[float, float, Path]] = {}  # git common dir -> (last commit, HEAD time, checkout)
    for n, root in enumerate([*extra_roots, *_scan_candidates(ctx)]):
        if time.monotonic() > ctx.deadline:
            break
        try:
            if not root.is_dir():
                continue
        except OSError:
            continue
        top = _git(root, "rev-parse", "--show-toplevel", deadline=ctx.deadline)
        if not top or not top.strip():
            continue
        repo = Path(top.strip()).resolve()
        if repo in seen:
            continue
        seen.add(repo)
        if _excluded(repo, ctx.vault) or in_private(repo, ctx):
            continue
        last = _last_commit(repo, ctx, mine_only=n >= from_sessions)
        if last is None:
            continue
        head = _stamp(_git(repo, "log", "-1", "--format=%ct", "HEAD", "--", deadline=ctx.deadline)) or 0.0
        common = _common_dir(repo, ctx.deadline)
        key = common.resolve() if common is not None else repo
        kept_last, kept_head, kept = best.get(key, (last, head, repo))
        if head > kept_head:
            kept_head, kept = head, repo
        best[key] = (max(last, kept_last), kept_head, kept)
    ranked = sorted(best.values(), key=lambda t: t[0], reverse=True)
    return [repo for _, _, repo in ranked[:MAX_REPOS]]


def _shown(path: Path, ctx: MineContext) -> str:
    """``path`` with the home directory as ``~``, then redacted."""
    for home in (ctx.home, ctx.home.resolve()):
        try:
            return redact_path(["~", *path.relative_to(home).parts], home=ctx.home)
        except ValueError:
            continue
    return redact_path([*path.parts], home=ctx.home)


def shown_unreadable(folders: list[Path], ctx: MineContext) -> list[str]:
    """The ``folders`` that are there but can't be listed, each once (``notes`` and ``Notes`` can be one folder)."""
    out: list[Path] = []
    for folder in folders:
        if cannot_list(folder) and not any(same_folder(folder, seen) for seen in out):
            out.append(folder)
    return [_shown(folder, ctx) for folder in out]


def _default_branch(repo: Path, ctx: MineContext) -> str | None:
    head = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", deadline=ctx.deadline)
    if head and head.strip():
        return head.strip()
    for name in ("main", "master"):
        if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", deadline=ctx.deadline):
            return name
    return None


def _todo_text(text: str) -> str:
    """The rest of a TODO line without the comment's closing ``*/`` or ``-->``."""
    text = text.strip()
    for end in ("*/", "-->"):
        text = text.removesuffix(end).rstrip()
    return text


def _added_todos(repo: Path, ctx: MineContext, email: str) -> list[tuple[str, int, str, float]]:
    """(file, line, text, commit time) for each TODO-like line the user added in the window."""
    out = _git(
        repo,
        "log",
        _since(ctx),
        *_author(email),
        f"-n{_MAX_COMMITS}",
        "-p",
        "-U0",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--submodule=short",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        f"--format={_COMMIT_MARK}%ct",
        deadline=ctx.deadline,
    )
    if not out:
        return []
    found: list[tuple[str, int, str, float]] = []
    when, path, line, old_left, new_left = 0.0, "", 0, 0, 0
    for raw in out.splitlines():
        if old_left > 0 or new_left > 0:  # inside a hunk body: only +/-/\ lines, never a header
            if raw.startswith("+"):
                new_left -= 1
                m = _TODO.search(raw[1:]) if path else None
                if m:
                    text = _todo_text(head(m.group(2))) or raw[1:].strip()
                    found.append((path, line, text, when))
                line += 1
            elif raw.startswith("-"):
                old_left -= 1
            continue
        if raw.startswith(_COMMIT_MARK):
            when = float(raw[len(_COMMIT_MARK) :] or 0)
            path = ""
        elif raw.startswith("+++ "):
            path = raw[6:].rstrip("\t") if raw.startswith("+++ b/") else ""
        elif raw.startswith("@@"):
            m = _HUNK.match(raw)
            if m:
                old_left = int(m.group(1) or 1)
                line = int(m.group(2))
                new_left = int(m.group(3) or 1)
    return found


def _still_present(repo: Path, rel: str, cache: dict[str, list[str]], deadline: float) -> list[str]:
    """Lines of ``rel`` at HEAD (empty when the file is gone, binary or huge)."""
    if rel not in cache:
        body = _git(repo, "cat-file", "blob", f"HEAD:{rel}", deadline=deadline)
        cache[rel] = body.splitlines() if body is not None and len(body) <= _MAX_FILE_BYTES else []
    return cache[rel]


def _todo_items(repo: Path, ctx: MineContext, name: str) -> list[Item]:
    email = _email(repo, ctx)
    if not email:
        return []
    items: list[Item] = []
    heads: dict[str, list[str]] = {}
    for rel, _line, text, when in _added_todos(repo, ctx, email):
        if len(items) >= _MAX_TODOS_PER_REPO or time.monotonic() > ctx.deadline:
            break
        if rel.lower().endswith(_NOTE_SUFFIXES) or in_private(repo / rel, ctx):
            continue
        lines = _still_present(repo, rel, heads, ctx.deadline)
        if is_private(repo / rel, ctx, "\n".join(lines)):
            continue
        now_at = [n for n, cur in enumerate(lines, 1) if text in cur and _TODO.search(cur)]
        if not now_at:
            continue  # removed or rewritten since
        kept = scrub(text, home=ctx.home)
        if kept is None:
            continue
        current = now_at[0]
        shown = _shown(repo / rel, ctx)
        items.append(
            Item(
                project=name,
                kind="todo",
                text=kept,
                ref=f"{shown}:{current}",
                at=datetime.fromtimestamp(when, tz=UTC),
                path=shown,
            )
        )
    return items


def _branch_items(repo: Path, ctx: MineContext, name: str) -> list[Item]:
    default = _default_branch(repo, ctx)
    if default is None:
        return []
    out = _git(
        repo,
        "for-each-ref",
        "--sort=-committerdate",
        f"--no-merged={default}",
        "refs/heads",
        "--format=%(refname:short)%09%(committerdate:unix)%09%(subject)",
        deadline=ctx.deadline,
    )
    if not out:
        return []
    horizon = _horizon(ctx).timestamp()
    items: list[Item] = []
    for row in out.splitlines():
        if len(items) >= _MAX_BRANCHES_PER_REPO or time.monotonic() > ctx.deadline:
            break
        branch, _, rest = row.partition("\t")
        stamp, _, subject = rest.partition("\t")
        if not stamp.isdigit() or float(stamp) < horizon:
            continue
        count = (
            _git(repo, "rev-list", "--count", "--end-of-options", f"{default}..{branch}", "--", deadline=ctx.deadline)
            or ""
        ).strip()
        if not count.isdigit() or int(count) == 0:
            continue
        n = int(count)
        # Each by itself: in "fix/password-reset: 3 commits" the number is no password.
        name_kept, last = scrub(branch, home=ctx.home, limit=80), scrub(subject, home=ctx.home)
        if name_kept is None or last is None:
            continue
        into = redact(default, home=ctx.home)
        kept = clip(f'{name_kept}: {n} commit{"s" if n != 1 else ""} ahead of {into}, last "{last}"')
        items.append(
            Item(
                project=name,
                kind="branch",
                text=kept,
                ref=f"branch {clip(redact(branch, home=ctx.home), 80)}",
                at=datetime.fromtimestamp(float(stamp), tz=UTC),
                path=_shown(repo, ctx),
            )
        )
    return items


def _enclosing_repo(folder: Path) -> Path | None:
    """The nearest folder at or above ``folder`` that has a ``.git`` entry, found without reading the ``.git``."""
    for d in (folder, *folder.parents):
        if os.path.lexists(d / ".git"):
            return d
    return None


def _locked(ctx: MineContext, session_roots: list[Path]) -> list[Path]:
    """What discovery had to pass over: code folders, folders in them, session folders and the repos holding them (or
    their ``.git``) that can't be listed."""
    level1 = [d for name in CODE_DIRS for d in _subfolders(ctx.home / name)]
    level2 = [c for d in level1 if d.name not in _SKIP_DIRS and not os.path.exists(d / ".git") for c in _subfolders(d)]
    places = [*(ctx.home / name for name in CODE_DIRS), *level1, *level2, *session_roots]
    places += [repo for root in session_roots if (repo := _enclosing_repo(root)) is not None]
    out: list[Path] = []
    for path in (p for place in places for p in (place, place / ".git")):
        if time.monotonic() > ctx.deadline:
            break
        if cannot_list(path) and not any(seen in path.parents for seen in out):
            out.append(path)
    return out


def mine_git(ctx: MineContext, repos: list[Path], session_roots: list[Path] | None = None) -> SourceReport:
    """TODOs the user added in the last 30 days and local branches ahead of the default branch."""
    if shutil.which("git") is None:
        return SourceReport(
            name="git", items=[], counts={"repos": 0, "todos": 0, "branches": 0}, skipped="git not found"
        )
    items: list[Item] = []
    for repo in repos:
        if time.monotonic() > ctx.deadline:
            break
        name = clip(redact(repo_name(repo, ctx.deadline, home=ctx.home), home=ctx.home), 80)
        items += _todo_items(repo, ctx, name)
        items += _branch_items(repo, ctx, name)
    items.sort(key=lambda i: i.at, reverse=True)
    return SourceReport(
        name="git",
        items=items,
        counts={
            "repos": len(repos),
            "todos": sum(i.kind == "todo" for i in items),
            "branches": sum(i.kind == "branch" for i in items),
        },
        unreadable=shown_unreadable(_locked(ctx, session_roots or []), ctx),
    )
