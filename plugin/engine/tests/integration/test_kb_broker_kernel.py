"""``scoutctl kb`` through the run broker against the real kernel (macOS; spec 2026-12-17 §5.4, §7).

The run brokers' scratch world (:mod:`tests.integration.test_run_brokers_kernel`), plus a rule this test adds to
the tightened profile: no read of the vault's git folder, or of a note's content, each made before the rule applies.
In-session, git and ``cat`` can then read nothing there, while ``kb delta``, ``kb git``, ``kb read``, ``kb search``,
``kb edit`` and ``kb check-outbound`` keep answering through the broker. The broker runs each kb call under the run's
own tightened profile (``kb.sb``, without the rules added here), so a call reads nothing else the run couldn't.
Nothing here touches the real HOME, a live vault or launchd.
"""

# ruff: noqa: F811 - the fixtures imported below are named by the tests that take them

from __future__ import annotations

import json
import sys

import pytest

from scout.sandbox import profile as sbx
from tests.integration.test_run_brokers_kernel import World, broker_dir, world  # noqa: F401 - the fixtures

pytestmark = pytest.mark.skipif(not sbx.available(), reason="macOS sandbox-exec only")


def _deny_git_folder(w: World) -> None:
    gitdir = w.vault / ".git"
    assert gitdir.is_dir()  # the denied folder exists, as a real vault's does
    w.profile += f"\n(deny file-read* (subpath {json.dumps(str(gitdir))}))\n"


def _patient_hooks(w: World) -> None:
    """Hooks that wait a minute for the broker, not 5 s, and a gate that lets them. The broker starts a Python for each
    question, and a loaded macOS CI runner took longer than 5 s over one, so the hook called the note private, as it
    should. The wait changes no answer the broker gives; tests/unit/test_kb_checks_broker.py tests the limit itself."""
    code = (
        "from scout.cli import main; from scout.hooks import kb_read_gate; from scout.kb import hook_labels; "
        "assert hook_labels.TIMEOUT_S < kb_read_gate.WATCHDOG_S; "
        "hook_labels.TIMEOUT_S, kb_read_gate.WATCHDOG_S = 60.0, 90; main()"
    )
    w.scoutctl.write_text(f'#!/bin/sh\nexec "{sys.executable}" -P -c \'{code}\' "$@"\n')


def test_kb_git_and_delta_work_through_the_broker_when_the_run_cant_read_git(world: World) -> None:
    (world.vault / "scout-config.yaml").write_text("user: {}\n")  # a scheduled kb call needs its vault's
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


def test_the_kbs_own_checks_work_through_the_broker_when_the_run_cant_read_notes_or_git(world: World) -> None:
    _add_notes(world)
    cache = world.vault / ".scout-cache"
    cache.mkdir(exist_ok=True)
    row = {"path": "knowledge-base/people/sam.md", "changed": "2026-12-19", "visibility": "normal"}
    context = {"generated_at": "2026-12-20T09:00:00", "fact_check_targets": [row]}
    (cache / "session-context.json").write_text(json.dumps(context))
    _deny_note_reads(world)
    _deny_git_folder(world)
    script = f"""
set -uo pipefail
if git show HEAD:knowledge-base/people/sam.md >/dev/null 2>&1; then echo "git read a note"; exit 1; fi
scripts/scoutctl kb lint --report | grep -q 'over budget' || exit 10
scripts/scoutctl kb lint --lossless-rev HEAD --lossless-path knowledge-base/people/sam.md || exit 11
scripts/scoutctl kb lint --staged || exit 12
scripts/scoutctl kb check-fact-check --date 2026-12-20 --data-dir '{world.vault}' | grep -q 'people/sam.md'
test "${{PIPESTATUS[0]}}" -eq 1 || exit 13
echo ok
"""
    res = world.sh(script)
    assert res.returncode == 0 and res.stdout.strip().endswith("ok"), (res.returncode, res.stdout, res.stderr)


def test_the_hooks_get_a_notes_label_from_the_broker_when_the_run_cant_read_notes(world: World) -> None:
    """Claude's own Read is judged and labelled by hooks, which the sandbox refuses the note."""
    _add_notes(world)
    agents = world.vault / "knowledge-base" / "from-agents" / "agnes"
    agents.mkdir(parents=True)
    for name, accepted in (("new", "null"), ("old", "2026-12-12T09:00:00+00:00")):
        (agents / f"{name}.md").write_text(f"---\ntitle: {name}\naccepted_at: {accepted}\n---\n\nAGENT-PROBE\n")
    _deny_note_reads(world)
    _patient_hooks(world)
    world.env.update(SCOUT_READER="autonomous")

    def hook(name: str, event: str, rel: str) -> str:
        payload = {
            "hook_event_name": event, "tool_name": "Read", "cwd": str(world.vault),
            "tool_input": {"file_path": str(world.vault / rel)},
        }  # fmt: skip
        res = world.sh(f"scripts/scoutctl hook {name} <<'EOF'\n{json.dumps(payload)}\nEOF")
        assert res.returncode == 0, (res.stdout, res.stderr)
        return res.stdout

    label = {n: hook("kb-read-label", "PostToolUse", f"knowledge-base/people/{n}.md") for n in ("sam", "kit")}
    assert "sam.md is normal" in label["sam"] and "kit.md is [private] (frontmatter)" in label["kit"], label
    gate = {n: hook("kb-read-gate", "PreToolUse", f"knowledge-base/from-agents/agnes/{n}.md") for n in ("new", "old")}
    assert "accepts it" in gate["new"] and "deny" in gate["new"], gate
    assert "deny" not in gate["old"], gate
    assert "deny" not in hook("kb-read-gate", "PreToolUse", "knowledge-base/people/sam.md")
    res = world.sh("/bin/ls knowledge-base/from-agents/agnes")
    assert res.returncode != 0 and "Operation not permitted" in res.stderr


def test_the_broker_refuses_a_call_naming_another_vault(world: World) -> None:
    res = world.sh("scripts/scoutctl kb git head --repo /")
    assert res.returncode != 0 and "--repo is refused" in res.stderr


def test_the_brokers_profile_is_the_runs_own_text(world: World) -> None:
    """The run gets kb.sb's text, plus only the note-read rules added after it (none in this world yet)."""
    from scout.sandbox import broker

    assert (world.broker_dir / broker.KB_PROFILE).read_text() == world.profile
    assert (world.broker_dir / broker.KB_PROFILE).stat().st_mode & 0o777 == 0o600


def test_a_note_linked_to_a_file_the_run_cant_read_reads_as_denied_through_the_broker(world: World) -> None:
    _add_notes(world)
    agents = world.vault / ".scout-inbox" / "agents" / "d1"
    agents.mkdir(parents=True)
    (agents / "x.md").write_text("---\ntitle: X\n---\n\nAGENT-SECRET text\n")
    people = world.vault / "knowledge-base" / "people"
    (people / "alias.md").symlink_to("../../.scout-inbox/agents/d1/x.md")
    (people / "key.md").symlink_to(world.secrets / "linear-api-key")
    _deny_note_reads(world)
    res = world.sh(
        'scripts/scoutctl kb read knowledge-base/people/alias.md; echo "exit=$?"; '
        'scripts/scoutctl kb read knowledge-base/people/key.md; echo "exit=$?"'
    )
    out = res.stdout + res.stderr
    assert "AGENT-SECRET" not in out and "k\n" not in res.stdout, out
    assert res.stdout.count("exit=0") == 0, out
    # The broker's own process was refused by the kernel, not only by the read's labels: under the run's profile.
    assert "Operation not permitted" in out, out


def test_the_run_cannot_hard_link_a_file_it_cannot_read(world: World) -> None:
    """A hard link in the vault to a secret would read as a note's path; the kernel must refuse to make one."""
    res = world.sh(f'ln "{world.secrets / "linear-api-key"}" notes/k.md')
    assert res.returncode != 0, res.stderr
    assert not (world.vault / "notes" / "k.md").exists()
