#!/usr/bin/env python3
"""Show that two refs assemble the same laptop instructions. Standard library only.

  compare-assembled-brain.py <base ref> <head ref>

Checks each ref out into a temporary worktree and assembles SKILL, DREAMING,
RESEARCH and RESPOND there, with that ref's own code and the configuration of its
test_brain_size_budget.py, with SCOUTCTL_BIN and CLAUDE_BIN fixed, and with a
made-up value for each connector setting, so a misspelled {{NAME}} shows. It does
so with every connector on, the same with the wrap sent to Slack only, with none,
and with each one alone, so a section that lost its connector gate shows. Both
refs are assembled for the base ref's connector keys; keys only the head has are
named, and so is what isn't compared. Prints both commit ids, then "same" or the
differing configurations and the first differing line for each file. Exits 0 when
all are the same, 1 on any difference, 2 when a ref can't be assembled.

Run it with the engine's interpreter (plugin/engine/.venv/bin/python): the one
it is started with does the assembling.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from itertools import zip_longest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
KINDS = ("SKILL", "DREAMING", "RESEARCH", "RESPOND")

ASSEMBLE = """
import dataclasses
import json
import sys
from pathlib import Path

engine, out, base_keys = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, str(engine))

from scout.scripts import bootstrap
from tests.unit import test_brain_size_budget as budget

if not Path(bootstrap.__file__).resolve().is_relative_to(engine):
    sys.exit(f"assembling with {bootstrap.__file__}, not the engine in {engine}")

template_vars = bootstrap._template_vars
bootstrap._template_vars = lambda cfg: {**template_vars(cfg), "SCOUTCTL_BIN": "/scoutctl", "CLAUDE_BIN": "/claude"}
own = sorted(budget._shipped_connectors())
(out / "keys.json").write_text(json.dumps(own))
keys = json.loads(base_keys.read_text()) if base_keys.exists() else own
inputs = {"user_slack_id": "U0MARKER", "github_username": "marker-login", "github_repos": "marker-org/marker-repo"}
configurations = {
    "every connector on": (keys, None),
    "every connector on, wrap to slack": (keys, frozenset({"slack"})),
    "no connector": ([], None),
    **{f"only {key}": ([key], None) for key in keys},
}
assembled = {}
for label, (enabled, wrap) in configurations.items():
    cfg = dataclasses.replace(
        budget._config(), enabled_connectors=set(enabled), connector_inputs=inputs, wrap_channels=wrap
    )
    assembled[label] = {kind: bootstrap._assemble(cfg, kind, custom={}) for kind in sys.argv[4:]}
(out / "assembled.json").write_text(json.dumps(assembled))
"""


class CannotAssemble(Exception):
    """A ref that can't be assembled, said in one line."""


def commit_of(ref: str) -> str:
    """The full id of ``ref``, which must be a commit that has the engine."""
    git = ["git", "-C", str(REPO)]
    found = subprocess.run([*git, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], capture_output=True)
    if found.returncode:
        raise CannotAssemble(f"{ref} is not a commit")
    commit = found.stdout.decode().strip()
    if subprocess.run([*git, "cat-file", "-e", f"{commit}:plugin/engine"], capture_output=True).returncode:
        raise CannotAssemble(f"{ref} has no plugin/engine")
    return commit


def assemble(commit: str, work: Path, base_keys: Path) -> tuple[dict[str, dict[str, str]], list[str]]:
    """``commit``'s files by configuration and kind, and its own connector keys.

    Assembles for the keys in ``base_keys`` (the commit's own when there is no such
    file), in a worktree under ``work`` that is removed again.
    """
    tree, out = work / "tree", work / "out"
    out.mkdir(parents=True)
    git = ["git", "-C", str(REPO)]
    try:
        subprocess.run([*git, "worktree", "add", "--quiet", "--detach", str(tree), commit], check=True)
        engine = tree / "plugin" / "engine"
        child = [sys.executable, "-c", ASSEMBLE, str(engine), str(out), str(base_keys), *KINDS]
        subprocess.run(child, cwd=engine, check=True)
        return json.loads((out / "assembled.json").read_text()), json.loads((out / "keys.json").read_text())
    finally:
        subprocess.run([*git, "worktree", "remove", "--force", str(tree)], capture_output=True)


def first_difference(base: str, head: str) -> str:
    """Where two different texts first differ."""
    lines = zip_longest(base.splitlines(keepends=True), head.splitlines(keepends=True))
    number, old, new = next((n, old, new) for n, (old, new) in enumerate(lines, start=1) if old != new)
    shown = ["<end of file>" if line is None else repr(line) for line in (old, new)]
    return f"line {number}\n  base: {shown[0]}\n  head: {shown[1]}"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: compare-assembled-brain.py <base ref> <head ref>", file=sys.stderr)
        return 2
    try:
        base_commit, head_commit = (commit_of(ref) for ref in argv)
        with tempfile.TemporaryDirectory(prefix="compare-brain-") as tmp:
            keys = Path(tmp) / "base" / "out" / "keys.json"
            base, base_keys = assemble(base_commit, Path(tmp) / "base", keys)
            head, head_keys = assemble(head_commit, Path(tmp) / "head", keys)
    except CannotAssemble as error:
        print(f"could not assemble: {error}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as error:
        print(f"could not assemble: {Path(error.cmd[0]).name} exited {error.returncode}", file=sys.stderr)
        return 2
    print(f"base {base_commit}\nhead {head_commit}")
    print(
        f"{len(base)} configurations: every connector on, the same with the wrap to Slack only, none, "
        f"and each of {len(base_keys)} alone"
    )
    print("not compared: custom-connector sections, an owner's phases.local/")
    if added := sorted(set(head_keys) - set(base_keys)):
        print(f"connector keys only the head has, not compared alone: {', '.join(added)}")
    status = 0
    for kind in KINDS:
        differing = [label for label in base if base[label][kind] != head[label][kind]]
        if not differing:
            print(f"{kind}.md: same")
            continue
        status = 1
        first = differing[0]
        print(f"{kind}.md: differs with: {'; '.join(differing)}")
        print(f"  first difference, with {first}, at {first_difference(base[first][kind], head[first][kind])}")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
