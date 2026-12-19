"""``scoutctl kb`` through the run broker against the real kernel (macOS; spec 2026-12-17 §5.4, §7).

The run brokers' scratch world (:mod:`tests.integration.test_run_brokers_kernel`), plus a rule this test adds to
the tightened profile: no read of the vault's git folder, or of a note's content, each made before the rule applies.
In-session, git and ``cat`` can then read nothing there, while ``kb delta``, ``kb git``, ``kb read``, ``kb search``,
``kb edit`` and ``kb check-outbound`` keep answering through the broker, which runs outside the sandbox.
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


def _deny_note_reads(w: World) -> None:
    kb = w.vault / "knowledge-base"
    assert kb.is_dir()
    w.profile += f"\n(deny file-read-data (subpath {json.dumps(str(kb))}))\n"


def _add_notes(w: World) -> None:
    (w.vault / "scout-config.yaml").write_text("instance_name: Scout\n")  # kb edit writes only in a Scout vault
    people = w.vault / "knowledge-base" / "people"
    people.mkdir(parents=True)
    (people / "sam.md").write_text("---\ntitle: Sam\ntype: person\n---\n\n# Sam\n\nWorks on the KERNEL-PROBE launch.\n")
    (people / "kit.md").write_text(
        "---\ntitle: Kit\ntype: person\nvisibility: private\n---\n\n# Kit\n\nPRIVATE-PROBE detail.\n"
    )
    w.git("add", "-A")
    w.git("commit", "-qm", "notes", "--no-verify")


def test_kb_reads_edits_and_checks_work_through_the_broker_when_the_run_cant_read_notes(world: World) -> None:
    _add_notes(world)
    _deny_note_reads(world)
    script = """
set -uo pipefail
if cat knowledge-base/people/sam.md >/dev/null 2>&1; then echo "cat read a note"; exit 1; fi
scripts/scoutctl kb read knowledge-base/people/sam.md | grep -q KERNEL-PROBE || exit 10
scripts/scoutctl kb read knowledge-base/people/kit.md 2>&1 | grep -q '\\[private\\]' || exit 11
scripts/scoutctl kb search KERNEL-PROBE | grep -q 'knowledge-base/people/sam.md' || exit 12
scripts/scoutctl kb files --glob 'knowledge-base/**' | grep -q 'people/kit.md' || exit 13
scripts/scoutctl kb edit knowledge-base/people/sam.md --ops - <<'OPS' || exit 14
[{"op": "replace", "old": "KERNEL-PROBE launch", "new": "KERNEL-PROBE launch, now shipped"}]
OPS
mkdir -p .scout-cache && printf 'Weekly update: all good.\n' > .scout-cache/outbound-draft.md
scripts/scoutctl kb check-outbound .scout-cache/outbound-draft.md --surface slack || exit 15
scripts/scoutctl kb check-outbound .scout-cache/no-such-draft.md --surface slack 2>/dev/null; test $? -eq 2 || exit 16
echo ok
"""
    res = world.sh(script)
    assert res.returncode == 0 and res.stdout.strip().endswith("ok"), (res.returncode, res.stdout, res.stderr)
    assert "now shipped" in (world.vault / "knowledge-base" / "people" / "sam.md").read_text()
    rows = [json.loads(line) for line in (world.vault / ".scout-logs" / "kb-reads.jsonl").read_text().splitlines()]
    reads = [r for r in rows if r.get("command") == "read"]
    assert reads and all(r.get("run") for r in reads)  # each broker call is logged with the run it was for


def test_the_broker_refuses_a_call_naming_another_vault(world: World) -> None:
    res = world.sh("scripts/scoutctl kb git head --repo /")
    assert res.returncode != 0 and "--repo is refused" in res.stderr
