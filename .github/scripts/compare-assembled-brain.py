#!/usr/bin/env python3
"""Show that two refs assemble the same laptop instructions. Standard library only.

  compare-assembled-brain.py <base ref> <head ref>

Checks each ref out into a temporary worktree and assembles SKILL, DREAMING and
RESEARCH there, with that ref's own code and the configuration of its
test_brain_size_budget.py, and with SCOUTCTL_BIN and CLAUDE_BIN fixed. Prints
"same" or the first differing line for each file. Exits 0 when all are the same,
1 on any difference, 2 when a ref can't be assembled.

Run it with the engine's interpreter (plugin/engine/.venv/bin/python): the one
it is started with does the assembling.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from itertools import zip_longest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
KINDS = ("SKILL", "DREAMING", "RESEARCH")

ASSEMBLE = """
import sys
from pathlib import Path

engine, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
sys.path.insert(0, str(engine))

from scout.scripts import bootstrap
from tests.unit import test_brain_size_budget as budget

if not Path(bootstrap.__file__).resolve().is_relative_to(engine):
    sys.exit(f"assembling with {bootstrap.__file__}, not the engine in {engine}")

template_vars = bootstrap._template_vars
bootstrap._template_vars = lambda cfg: {**template_vars(cfg), "SCOUTCTL_BIN": "/scoutctl", "CLAUDE_BIN": "/claude"}
for kind in sys.argv[3:]:
    (out / f"{kind}.md").write_bytes(bootstrap._assemble(budget._config(), kind, custom={}).encode("utf-8"))
"""


def assemble(ref: str, work: Path) -> dict[str, bytes]:
    """The assembled files of ``ref``, built in a worktree under ``work`` that is removed again."""
    tree, out = work / "tree", work / "out"
    out.mkdir(parents=True)
    git = ["git", "-C", str(REPO)]
    try:
        subprocess.run([*git, "worktree", "add", "--quiet", "--detach", str(tree), ref], check=True)
        engine = tree / "plugin" / "engine"
        subprocess.run([sys.executable, "-c", ASSEMBLE, str(engine), str(out), *KINDS], cwd=engine, check=True)
        return {kind: (out / f"{kind}.md").read_bytes() for kind in KINDS}
    finally:
        subprocess.run([*git, "worktree", "remove", "--force", str(tree)], capture_output=True)


def first_difference(base: bytes, head: bytes) -> str | None:
    lines = zip_longest(base.splitlines(keepends=True), head.splitlines(keepends=True))
    for number, (old, new) in enumerate(lines, start=1):
        if old != new:
            shown = ["<end of file>" if line is None else repr(line.decode("utf-8")) for line in (old, new)]
            return f"differs at line {number}\n  base: {shown[0]}\n  head: {shown[1]}"
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: compare-assembled-brain.py <base ref> <head ref>", file=sys.stderr)
        return 2
    try:
        with tempfile.TemporaryDirectory(prefix="compare-brain-") as tmp:
            base, head = (assemble(ref, Path(tmp) / side) for ref, side in zip(argv, ("base", "head")))
    except subprocess.CalledProcessError as error:
        print(f"could not assemble: {Path(error.cmd[0]).name} exited {error.returncode}", file=sys.stderr)
        return 2
    status = 0
    for kind in KINDS:
        difference = first_difference(base[kind], head[kind])
        status = 1 if difference else status
        print(f"{kind}.md: {difference or 'same'}")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
