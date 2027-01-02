#!/usr/bin/env python3
"""Check an engine or plugin change before you push it: one command, a couple of minutes.

    scripts/check.py             # check the change on this branch
    scripts/check.py --fix       # let ruff fix the import order and formatting first
    scripts/check.py --no-tests  # everything but the tests
    scripts/check.py --setup     # make plugin/engine/.venv first (needs uv)

It runs what CI's lint and contract jobs run on a pull request and are quick (ruff, mypy, versions,
changelog fragments, snapshots, shellcheck if you have it), then the tests closest to what you changed
(``scripts/affected-tests.py --direct``). Every check runs even when an earlier one fails, and the summary
at the end gives the command for each failure. CI runs the whole suite, so it can still find a test this
missed. Swift changes are not checked here: see CONTRIBUTING.md for the app's tests.

It compares your branch with ``upstream/main`` if you have that remote, else ``origin/main``, and counts
uncommitted edits. It needs only the standard library, git and plugin/engine/.venv.
"""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

SETUP = 'cd plugin/engine && uv venv --python 3.12 && uv pip install -e ".[dev]"'
# From this many test files on, starting pytest's workers costs less than it saves.
PARALLEL_FROM = 6


@dataclass
class Report:
    failed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def run(self, name: str, cmd: list[str], cwd: Path, *, advice: str | None = None) -> bool:
        print(f"\n== {name}", flush=True)
        ok = subprocess.run(cmd, cwd=cwd).returncode == 0
        if not ok:
            self.failed.append(f"{name}: {advice or shlex.join(cmd)}")
        return ok


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def default_base(repo: Path) -> str:
    """In a fork's clone, origin/main is the fork's own main, which may be weeks old."""
    for ref in ("upstream/main", "origin/main"):
        try:
            git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
            return ref
        except subprocess.CalledProcessError:
            continue
    return "main"


def changed_paths(repo: Path, base: str) -> list[str]:
    """Everything that differs from the merge base, uncommitted and untracked files included."""
    diff = git(repo, "diff", "--name-only", "--no-renames", git(repo, "merge-base", base, "HEAD"))
    new = git(repo, "ls-files", "--others", "--exclude-standard")
    return sorted({*diff.splitlines(), *new.splitlines()})


def needs_changelog_note(paths: list[str]) -> bool:
    if any("/changelog.d/" in p for p in paths):
        return False
    return any(p.startswith(("plugin/", "apps/macos/Scout/")) and "/tests/" not in p for p in paths)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--base", help="branch or commit to compare with (default upstream/main, else origin/main)")
    ap.add_argument("--fix", action="store_true", help="let ruff fix import order and formatting first")
    ap.add_argument("--no-tests", action="store_true", help="skip the tests")
    ap.add_argument("--setup", action="store_true", help="make plugin/engine/.venv first (needs uv)")
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1], help=argparse.SUPPRESS)
    args = ap.parse_args(argv)

    repo: Path = args.repo
    engine = repo / "plugin" / "engine"
    python = engine / ".venv" / "bin" / "python"
    if args.setup:
        for cmd in (["uv", "venv", "--allow-existing", "--python", "3.12"], ["uv", "pip", "install", "-e", ".[dev]"]):
            if not shutil.which("uv") or subprocess.run(cmd, cwd=engine).returncode:
                print("check: setup failed. It needs uv: https://docs.astral.sh/uv/", file=sys.stderr)
                return 2
    if not (python.exists() and (python.parent / "ruff").exists()):
        print(f"check: plugin/engine/.venv is missing or has no dev tools. Run:\n  {SETUP}", file=sys.stderr)
        return 2

    base = args.base or default_base(repo)
    try:
        paths = changed_paths(repo, base)
    except subprocess.CalledProcessError as exc:
        print(f"check: git can't compare with {base}: {exc.stderr.strip()}", file=sys.stderr)
        return 2
    print(f"Checking {len(paths)} changed files against {base}.")

    report = Report()
    ruff = str(python.parent / "ruff")
    fix = "scripts/check.py --fix"
    if args.fix:
        subprocess.run([ruff, "check", "--fix", "--quiet", "scout", "tests"], cwd=engine)
        subprocess.run([ruff, "format", "--quiet", "scout", "tests"], cwd=engine)
    report.run("ruff check", [ruff, "check", "scout", "tests"], engine, advice=f"{fix} fixes most of these")
    report.run("ruff format", [ruff, "format", "--check", "scout", "tests"], engine, advice=fix)
    if any(p.startswith("plugin/engine/") and p.endswith((".py", ".toml")) for p in paths):
        report.run("mypy", [str(python.parent / "mypy"), "scout"], engine)
    module = [str(python), "-m"]
    report.run("one version everywhere", [*module, "scout.scripts.versioning", "check"], engine)
    report.run("changelog fragments", [*module, "scout.scripts.changelog", "check"], engine)
    for name in ("connectors", "schedule"):
        cmd = [*module, f"scout.scripts.{name}_snapshot", "--check", "--target", f"scout/{name}.snapshot.json"]
        report.run(f"{name} snapshot", cmd, engine, advice="regenerate it, never edit it by hand: see CLAUDE.md")
    scripts = [p for p in paths if p.endswith((".sh", ".sh.tmpl")) and (repo / p).is_file()]
    if scripts and shutil.which("shellcheck"):
        report.run("shellcheck", ["shellcheck", "-S", "error", *scripts], repo)
    elif scripts:
        report.notes.append("Shell scripts changed, and shellcheck isn't installed. CI runs it.")

    if not args.no_tests:
        picker = [sys.executable, str(repo / "scripts" / "affected-tests.py"), "--direct", "--repo", str(repo), base]
        picked = subprocess.run(picker, capture_output=True, text=True, check=True).stdout.split()
        if picked == ["tests/"]:
            report.notes.append(
                "A conftest.py changed, which every test uses, so no tests ran here. To run them all (about half "
                "an hour), from plugin/engine: .venv/bin/pytest tests/ -n auto -m 'not perf'"
            )
        elif picked:
            workers = ["-n", "auto"] if len(picked) >= PARALLEL_FROM else []
            cmd = [*module, "pytest", *picked, "-q", "-m", "not perf", *workers]
            # 5 is pytest's "nothing collected": only performance tests were picked.
            print(f"\n== {len(picked)} test files closest to the change", flush=True)
            if subprocess.run(cmd, cwd=engine).returncode not in (0, 5):
                report.failed.append("tests: the FAILED lines above name them; run one with .venv/bin/pytest <name>")
        else:
            report.notes.append("No engine test imports or names what you changed.")

    if any(p.startswith("apps/macos/") and p.endswith(".swift") for p in paths):
        report.notes.append("Swift files changed. Run their test suite in Xcode: see CONTRIBUTING.md.")
    if needs_changelog_note(paths):
        report.notes.append(
            "No changelog fragment. If users will notice this change, add one: plugin/changelog.d/README.md."
        )
    print("\n== Summary")
    for line in report.failed:
        print(f"FAILED  {line}")
    for line in report.notes:
        print(f"note    {line}")
    if not report.failed:
        print("All good. CI runs the whole suite when you open the pull request.")
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
