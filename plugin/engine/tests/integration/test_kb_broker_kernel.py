"""``scoutctl kb`` through the run broker against the real kernel (macOS; spec 2026-12-17 §5.4, §7).

The run brokers' scratch world (:mod:`tests.integration.test_run_brokers_kernel`), plus a rule this test adds to
the tightened profile: no read of the vault's git folder, made before the rule applies. In-session, git can then
read nothing, while ``kb delta`` and ``kb git`` keep answering through the broker, which runs outside the sandbox.
Nothing here touches the real HOME, a live vault or launchd.
"""

# ruff: noqa: F811 - the fixtures imported below are named by the tests that take them

from __future__ import annotations

import json

import pytest

from scout.sandbox import profile as sbx
from tests.integration.test_run_brokers_kernel import World, broker_dir, world  # noqa: F401 - the fixtures

pytestmark = pytest.mark.skipif(not sbx.available(), reason="macOS sandbox-exec only")


def _deny_git_folder(w: World) -> None:
    gitdir = w.vault / ".git"
    assert gitdir.is_dir()  # the denied folder exists, as a real vault's does
    w.profile += f"\n(deny file-read* (subpath {json.dumps(str(gitdir))}))\n"


def test_kb_git_and_delta_work_through_the_broker_when_the_run_cant_read_git(world: World) -> None:
    _deny_git_folder(world)
    script = """
set -uo pipefail
if git status --porcelain >/dev/null 2>&1; then echo "git read the repository"; exit 1; fi
if git show HEAD:notes/seed.md >/dev/null 2>&1; then echo "git read a blob"; exit 1; fi
echo changed > notes/seed.md
echo new > notes/new.md
scripts/scoutctl kb git head || exit 10
scripts/scoutctl kb git status -u notes/ || exit 11
scripts/scoutctl kb git diff notes/seed.md | grep -q '^+changed$' || exit 12
scripts/scoutctl kb git show notes/seed.md > notes/seed.md.restore && mv notes/seed.md.restore notes/seed.md || exit 13
test "$(cat notes/seed.md)" = seed || exit 14
echo kept > notes/seed.md
# a show that fails (no such file at HEAD) leaves the file as it was: only the .restore copy is written
scripts/scoutctl kb git show notes/gone.md > notes/seed.md.restore 2>/dev/null && mv notes/seed.md.restore notes/seed.md
test "$(cat notes/seed.md)" = kept || exit 16
rm -f notes/seed.md.restore
scripts/scoutctl kb delta --since 1w --json > .scout-cache-delta.json || exit 15
echo ok
"""
    res = world.sh(script)
    assert res.returncode == 0 and res.stdout.strip().endswith("ok"), (res.returncode, res.stdout, res.stderr)
    head = world.git("rev-parse", "HEAD").strip()
    lines = res.stdout.splitlines()
    assert lines[0] == f"{head} main"
    assert "?? notes/new.md" in lines and " M notes/seed.md" in lines
    delta = json.loads((world.vault / ".scout-cache-delta.json").read_text())
    assert [c["sha"] for c in delta] == [head]


def test_the_broker_refuses_a_call_naming_another_vault(world: World) -> None:
    res = world.sh("scripts/scoutctl kb git head --repo /")
    assert res.returncode != 0 and "--repo is refused" in res.stderr
