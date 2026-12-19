"""Local git repositories as ``scoutctl try`` items: the user's own recent TODOs and unmerged branches.

Repos come from the working directories of recent Claude Code sessions plus a few conventional code
folders under the home directory. Only repos with a commit by the user in the last 30 days count.
Every git call is bounded (5 s) and read-only; a repo that misbehaves is skipped, never fatal.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scout.first_run.model import Item, MineContext, SourceReport
from scout.first_run.redact import clip, redact
from scout.first_run.sources.sessions import _excluded

CODE_DIRS = ("code", "src", "projects", "dev", "Developer", "GitHub", "repos", "work")
GIT_DAYS = 30
MAX_REPOS = 25
_MAX_COMMITS = 300
_MAX_TODOS_PER_REPO = 50
_MAX_FILE_BYTES = 2_000_000
_SKIP_DIRS = {"node_modules", "venv", "site-packages", "target", "build", "dist"}
_TODO = re.compile(r"\b(TODO|FIXME|XXX|HACK)\b[:\s]*(.*)")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_COMMIT_MARK = "scout-commit-time:"
_COMMENT_TAIL = re.compile(r"\s*(?:\*/|-->)\s*$")


def _git(repo: Path, *args: str) -> str | None:
    """Stdout of a read-only git command run in ``repo``; None on any failure."""
    cmd = ["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args]
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(cmd, timeout=5, capture_output=True, text=True, errors="replace", env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _horizon(ctx: MineContext) -> datetime:
    return ctx.now - timedelta(days=GIT_DAYS)


def _email(repo: Path) -> str:
    return (_git(repo, "config", "user.email") or "").strip()


def _scan_candidates(ctx: MineContext) -> list[Path]:
    """Directories holding a ``.git`` entry, one or two levels below each conventional code folder."""
    found: list[Path] = []
    for name in CODE_DIRS:
        base = ctx.home / name
        try:
            level1 = sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            continue
        for d in level1:
            if (d / ".git").exists():
                found.append(d)
                continue
            if d.name in _SKIP_DIRS:
                continue
            try:
                found.extend(
                    sorted(
                        c for c in d.iterdir() if c.is_dir() and not c.name.startswith(".") and (c / ".git").exists()
                    )
                )
            except OSError:
                continue
    return found


def _last_commit(repo: Path, ctx: MineContext) -> float | None:
    """Unix time of the user's newest commit in the window (any author when no email is configured)."""
    args = ["log", "-1", "--format=%ct", f"--since={_horizon(ctx).isoformat()}"]
    email = _email(repo)
    if email:
        args += ["--fixed-strings", f"--author={email}"]
    out = _git(repo, *args)
    if out is None or not out.strip().isdigit():
        return None
    return float(out.strip())


def discover_repos(ctx: MineContext, extra_roots: list[Path]) -> list[Path]:
    """Repo toplevels the user committed to in the last 30 days, most recently committed first, at most 25."""
    if shutil.which("git") is None:
        return []
    seen: set[Path] = set()
    ranked: list[tuple[float, Path]] = []
    for root in [*extra_roots, *_scan_candidates(ctx)]:
        if time.monotonic() > ctx.deadline:
            break
        try:
            if not root.is_dir():
                continue
        except OSError:
            continue
        top = _git(root, "rev-parse", "--show-toplevel")
        if not top or not top.strip():
            continue
        repo = Path(top.strip()).resolve()
        if repo in seen:
            continue
        seen.add(repo)
        if _excluded(repo, ctx.vault):
            continue
        last = _last_commit(repo, ctx)
        if last is not None:
            ranked.append((last, repo))
    ranked.sort(key=lambda t: t[0], reverse=True)
    return [repo for _, repo in ranked[:MAX_REPOS]]


def _shown(path: Path, ctx: MineContext) -> str:
    """``path`` with the home directory as ``~``, then redacted."""
    for home in (ctx.home, ctx.home.resolve()):
        try:
            return redact("/".join(["~", *path.relative_to(home).parts]), home=ctx.home)
        except ValueError:
            continue
    return redact(str(path), home=ctx.home)


def _default_branch(repo: Path) -> str | None:
    head = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head and head.strip():
        return head.strip()
    for name in ("main", "master"):
        if _git(repo, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"):
            return name
    return None


def _added_todos(repo: Path, ctx: MineContext, email: str) -> list[tuple[str, int, str, float]]:
    """(file, line, text, commit time) for each TODO-like line the user added in the window."""
    out = _git(
        repo,
        "log",
        f"--since={_horizon(ctx).isoformat()}",
        "--fixed-strings",
        f"--author={email}",
        f"-n{_MAX_COMMITS}",
        "-p",
        "-U0",
        "--no-color",
        "--no-ext-diff",
        f"--format={_COMMIT_MARK}%ct",
    )
    if not out:
        return []
    found: list[tuple[str, int, str, float]] = []
    when, path, line = 0.0, "", 0
    for raw in out.splitlines():
        if raw.startswith(_COMMIT_MARK):
            when = float(raw[len(_COMMIT_MARK) :] or 0)
            path = ""
        elif raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else ""
        elif raw.startswith("@@"):
            m = _HUNK.match(raw)
            line = int(m.group(1)) if m else 0
        elif raw.startswith("+") and path and line:
            m = _TODO.search(raw[1:])
            if m:
                text = _COMMENT_TAIL.sub("", m.group(2)).strip() or raw[1:].strip()
                found.append((path, line, text, when))
            line += 1
    return found


def _still_present(repo: Path, rel: str, cache: dict[str, list[str]]) -> list[str]:
    """Lines of ``rel`` at HEAD (empty when the file is gone, binary or huge)."""
    if rel not in cache:
        body = _git(repo, "show", f"HEAD:{rel}")
        cache[rel] = body.splitlines() if body is not None and len(body) <= _MAX_FILE_BYTES else []
    return cache[rel]


def _todo_items(repo: Path, ctx: MineContext, name: str) -> list[Item]:
    email = _email(repo)
    if not email:
        return []
    items: list[Item] = []
    heads: dict[str, list[str]] = {}
    for rel, _line, text, when in _added_todos(repo, ctx, email):
        if len(items) >= _MAX_TODOS_PER_REPO:
            break
        lines = _still_present(repo, rel, heads)
        now_at = [n for n, cur in enumerate(lines, 1) if text in cur and _TODO.search(cur)]
        if not now_at:
            continue  # removed or rewritten since
        current = now_at[0]
        shown = _shown(repo / rel, ctx)
        items.append(
            Item(
                project=name,
                kind="todo",
                text=clip(redact(text, home=ctx.home)),
                ref=f"{shown}:{current}",
                at=datetime.fromtimestamp(when, tz=UTC),
                path=shown,
            )
        )
    return items


def _branch_items(repo: Path, ctx: MineContext, name: str) -> list[Item]:
    default = _default_branch(repo)
    if default is None:
        return []
    out = _git(
        repo,
        "for-each-ref",
        "--sort=-committerdate",
        "refs/heads",
        "--format=%(refname:short)%09%(committerdate:unix)%09%(subject)",
    )
    if not out:
        return []
    horizon = _horizon(ctx).timestamp()
    items: list[Item] = []
    for row in out.splitlines():
        branch, _, rest = row.partition("\t")
        stamp, _, subject = rest.partition("\t")
        if not stamp.isdigit() or float(stamp) < horizon or branch == default.removeprefix("origin/"):
            continue
        count = (_git(repo, "rev-list", "--count", f"{default}..{branch}") or "").strip()
        if not count.isdigit() or int(count) == 0:
            continue
        n = int(count)
        text = f'{branch}: {n} commit{"s" if n != 1 else ""} ahead of {default}, last "{subject}"'
        items.append(
            Item(
                project=name,
                kind="branch",
                text=clip(redact(text, home=ctx.home)),
                ref=f"branch {clip(redact(branch, home=ctx.home), 80)}",
                at=datetime.fromtimestamp(float(stamp), tz=UTC),
                path=_shown(repo, ctx),
            )
        )
    return items


def mine_git(ctx: MineContext, repos: list[Path]) -> SourceReport:
    """TODOs the user added in the last 30 days and local branches ahead of the default branch."""
    if shutil.which("git") is None:
        return SourceReport(
            name="git", items=[], counts={"repos": 0, "todos": 0, "branches": 0}, skipped="git not found"
        )
    items: list[Item] = []
    for repo in repos:
        if time.monotonic() > ctx.deadline:
            break
        name = clip(redact(repo.name, home=ctx.home), 80)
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
    )
