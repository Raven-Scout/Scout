"""A stand-in vault shaped like a mature install's git history, for the changes-map perf tests (#938).

Each day has the scheduled runs' commits (briefing, two consolidations, research and a nightly dreaming run that
edits the brain files), one interactive commit by the owner (every third one adds an inline comment) and, now and
then, a driver script, a wishlist item marked done, a knowledge-base rename, a ``scout-config.yaml`` change and a
rollback of the night before. The run-commit ledger names the dreaming commits, as the broker would, and holds a few
git windows from runs before the broker. ``changes.jsonl`` is what the scanner writes for that history.

History is written with ``git fast-import``, so a year of it takes seconds. All names and text are stand-ins."""

from __future__ import annotations

import json
import random
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from scout.changes.models import Signal
from scout.changes.store import append_signal, owner_dir, vault_key

GIT_ENV_KEYS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")
SECTIONS = (
    "Briefing format",
    "Privacy",
    "Knowledge base upkeep",
    "Engine changes",
    "Action items",
    "Step 1d — Autonomy",
    "Research sources",
    "Step 1e — Testing self-changes",
    "Wrap",
    "Guardrails",
    "Connectors",
    "Commits that change Scout itself",
)
TERM_WORDS = ("approval", "the sandbox", "a rollback", "privacy", "consent", "governance")


def _brain(name: str, lines_per_section: int, rnd: random.Random) -> list[str]:
    out = [f"# {name}", ""]
    for s, title in enumerate(SECTIONS):
        out += [f"## {title}", ""]
        for i in range(lines_per_section):
            out.append(f"- Rule {s}.{i}: keep the {rnd.choice(('briefing', 'notes', 'queue', 'wrap'))} tidy.")
        out.append("")
    return out


def _git(vault: Path, *args: str, stdin: bytes | None = None) -> str:
    proc = subprocess.run(["git", "-C", str(vault), *args], input=stdin, capture_output=True, check=True, env=_env())
    return proc.stdout.decode()


def _env() -> dict[str, str]:
    import os

    env = {k: v for k, v in os.environ.items() if k not in GIT_ENV_KEYS}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return env


@dataclass
class _Commit:
    ts: datetime
    message: str
    changes: dict[str, str | None]  # path -> new text, or None to delete
    mark: int = 0


class _Writer:
    """Streams commits into ``git fast-import``; a batch ends where a later commit needs an earlier one's sha."""

    def __init__(self, vault: Path) -> None:
        self.vault = vault
        self.pending: list[_Commit] = []
        self.next_mark = 1
        self.shas: dict[int, str] = {}
        self.started = False

    def add(self, commit: _Commit) -> int:
        commit.mark = self.next_mark
        self.next_mark += 1
        self.pending.append(commit)
        return commit.mark

    def flush(self) -> None:
        if not self.pending:
            return
        chunks: list[bytes] = []
        for i, c in enumerate(self.pending):
            stamp = f"{int(c.ts.timestamp())} +0000"
            msg = c.message.encode()
            chunks.append(f"commit refs/heads/main\nmark :{c.mark}\n".encode())
            chunks.append(
                f"author Alex <alex@example.com> {stamp}\ncommitter Alex <alex@example.com> {stamp}\n".encode()
            )
            chunks.append(f"data {len(msg)}\n".encode() + msg + b"\n")
            if i == 0 and self.started:
                chunks.append(b"from refs/heads/main^0\n")
            for path, text in sorted(c.changes.items()):
                if text is None:
                    chunks.append(f"D {path}\n".encode())
                else:
                    data = text.encode()
                    chunks.append(f"M 100644 inline {path}\ndata {len(data)}\n".encode() + data + b"\n")
            chunks.append(b"\n")
        marks = self.vault / ".git" / "perf-marks"
        _git(self.vault, "fast-import", "--quiet", f"--export-marks={marks}", stdin=b"".join(chunks))
        for line in marks.read_text().splitlines():
            mark, sha = line.split()
            self.shas[int(mark[1:])] = sha
        marks.unlink()
        self.pending.clear()
        self.started = True


def build(root: Path, *, days: int, now: datetime, seed: int = 938) -> tuple[Path, Path]:
    """``(vault, home)`` under ``root``: ``days`` days of history ending at ``now``. ``home`` is the account home the
    owner store (and the run-commit ledger) live under; point ``scout.kb.hook_paths.account_home`` at it."""
    rnd = random.Random(seed)
    vault, home = root / "Scout", root / "home"
    vault.mkdir(parents=True)
    home.mkdir(parents=True)
    _git(vault, "init", "-q", "-b", "main")
    tree: dict[str, str] = {}
    skill = _brain("Scout", 120, rnd)
    dreaming = _brain("Dreaming", 40, rnd)
    config = {"autonomy": "suggest", "notify": "slack", "budget": 20, "timezone": "UTC"}
    writer = _Writer(vault)

    def yaml_of(cfg: dict) -> str:
        return "".join(f"{k}: {v}\n" for k, v in cfg.items())

    def commit(ts: datetime, message: str, changes: dict[str, str | None]) -> int:
        for path, text in changes.items():
            if text is None:
                tree.pop(path, None)
            else:
                tree[path] = text
        return writer.add(_Commit(ts, message, dict(changes)))

    start = now - timedelta(days=days)
    commit(
        start - timedelta(hours=1),
        "init vault",
        {
            "SKILL.md": "\n".join(skill) + "\n",
            "DREAMING.md": "\n".join(dreaming) + "\n",
            "scout-config.yaml": yaml_of(config),
            "action-items.md": "# Action items\n",
            "docs/wishlist/.keep": "",
        },
    )
    notes = [f"knowledge-base/projects/p{i}.md" for i in range(40)]
    for n in notes:
        tree[n] = f"# {Path(n).stem}\n\nA stand-in project note.\n"
    commit(start - timedelta(minutes=30), "add notes", {n: tree[n] for n in notes})
    ledger_rows: list[dict] = []
    key = vault_key(vault)
    for d in range(days):
        day = start + timedelta(days=d)
        stamp = day.date().isoformat()
        # Nightly dreaming: edit the brain, sometimes a governance section or term.
        before = list(skill)
        for _ in range(rnd.randint(2, 6)):
            i = rnd.randrange(2, len(skill))
            if skill[i].startswith("- "):
                word = rnd.choice(TERM_WORDS) if rnd.random() < 0.25 else "the queue"
                skill[i] = f"- Rule {d}.{i}: mind {word} (night {d})."
        if rnd.random() < 0.3:
            skill.insert(rnd.randrange(3, len(skill)), f"- New rule from night {d}.")
        changes: dict[str, str | None] = {"SKILL.md": "\n".join(skill) + "\n"}
        if d % 4 == 0:
            j = rnd.randrange(2, len(dreaming))
            dreaming[j] = f"- Dream rule {d}: consolidate the week."
            changes["DREAMING.md"] = "\n".join(dreaming) + "\n"
        if d % 9 == 0:
            changes[f"scripts/check-{d % 5}.py"] = f"print('check {d}')\n"
        if d % 30 == 15:
            config["notify"] = rnd.choice(("slack", "telegram", "both"))
            changes["scout-config.yaml"] = yaml_of(config)
        why = f"\n\nScout-Change-Why: pattern-{d % 40}\n" if d % 2 else "\n"
        mark = commit(day + timedelta(hours=2), f"dreaming [{stamp}]: tune the brain{why}", changes)
        ledger_rows.append({"mark": mark, "mode": "dreaming", "ts": day + timedelta(hours=2, minutes=5)})
        brain_mark = mark
        # Morning briefing, two consolidations and research: notes and action items.
        for hour, lane in ((6, "briefing"), (10, "consolidation"), (14, "consolidation"), (18, "research")):
            touched = rnd.sample(notes, 3)
            ch = {n: tree[n] + f"- {lane} {stamp}: an update.\n" for n in touched}
            ch["action-items.md"] = tree["action-items.md"] + f"- [{lane}] item {stamp}\n"
            if lane == "research" and d % 3 == 0:
                new = f"knowledge-base/topics/t{d}.md"
                ch[new] = f"# Topic {d}\n\nFound on day {d}.\n"
            commit(day + timedelta(hours=hour), f"{lane} [{stamp}]: {lane} run", ch)
        # The owner, by hand: every third day an inline comment.
        n = rnd.choice(notes)
        extra = f"//==<< Alex: check this on day {d}\n" if d % 3 == 0 else f"An owner edit on day {d}.\n"
        commit(day + timedelta(hours=20), f"notes: day {d}", {n: tree[n] + extra})
        if d % 20 == 10:
            slug = f"w{d}"
            path = f"docs/wishlist/{slug}.md"
            commit(
                day + timedelta(hours=3),
                f"work [{stamp}]: wishlist — {slug}",
                {path: f"---\ntitle: Item {d}\nstatus: open\npriority: low\n---\n"},
            )
            commit(
                day + timedelta(hours=4),
                f"work [{stamp}]: wishlist — {slug} done",
                {path: f"---\ntitle: Item {d}\nstatus: done\npriority: low\n---\n"},
            )
        if d % 30 == 20:
            old = f"knowledge-base/topics/t{d - d % 3}.md"
            if old in tree:
                text = tree[old]
                commit(
                    day + timedelta(hours=5),
                    f"consolidation [{stamp}]: move a topic",
                    {old: None, f"knowledge-base/archive/t{d}.md": text},
                )
        if d % 45 == 44:
            # Undo tonight's brain edit: put SKILL.md back as it was before it, with a revert trailer.
            writer.flush()
            sha = writer.shas[brain_mark]
            skill = before
            commit(
                day + timedelta(hours=21),
                f"dreaming [{stamp}]: roll back the night's edit\n\nScout-Change-Reverts: chg-{sha[:12]}\n",
                {"SKILL.md": "\n".join(skill) + "\n"},
            )
    writer.flush()
    _git(vault, "reset", "-q", "--hard", "main")
    # The run-commit ledger: the broker named every dreaming commit; a few early runs left git windows.
    store = owner_dir({})
    rows = []
    for r in ledger_rows:
        rows.append(
            {
                "schema": 1,
                "sha": writer.shas[r["mark"]],
                "mode": r["mode"],
                "by": "run",
                "vault_key": key,
                "why": "no-broker",
                "ts": r["ts"].isoformat(),
            }
        )
    shas = _git(vault, "rev-list", "--reverse", "main").split()
    for w in range(min(12, days // 10)):
        tip, known = shas[60 + 40 * w], shas[50 + 40 * w]
        rows.append(
            {
                "schema": 1,
                "window": {"tips": [tip], "known": [known]},
                "mode": "consolidation",
                "vault_key": key,
                "ts": (start + timedelta(days=w)).isoformat(),
            }
        )
    store.mkdir(parents=True, exist_ok=True)
    (store / "run-commits.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    # Engagement: sessions that used Scout most days, and the owner's app edits.
    for d in range(days):
        ts = start + timedelta(days=d, hours=11)
        append_signal(Signal(ts=ts, kind="session-reliance", surface="kb", session=f"{d:016x}"), vault=vault, env={})
        if d % 5 == 0:
            append_signal(Signal(ts=ts, kind="app-edit", surface="app"), vault=vault, env={})
    # What the scanner wrote for that history.
    from scout.changes.scan import scan

    scan(vault, since=None)
    (vault / "governance-pending").mkdir()
    (vault / "governance-pending" / "loosen-the-wrap.md").write_text(
        "---\nsummary: Let the wrap skip quiet days\nwhy: pattern-3\ntargets:\n  - wrap\n---\n\n"
        "```diff\n--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1 @@\n-# Scout\n+# Scout (quiet)\n```\n",
        encoding="utf-8",
    )
    return vault, home


__all__ = ["build"]
