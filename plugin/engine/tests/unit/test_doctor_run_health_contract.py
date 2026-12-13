"""The doctor's ``run_health`` JSON is a contract with the macOS app.

``tests/fixtures/contract/doctor-run-health.json`` is the canonical copy; the app keeps a byte copy at
``apps/macos/ScoutTests/Fixtures/doctor-run-health.json`` (``contract.yml`` compares them). Set
``SCOUT_REGEN_CONTRACT=1`` to rewrite the canonical file from the deterministic vault below.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from scout import doctor_triage, health, update_outcomes
from scout.sandbox import engine_push
from scout.scripts import bootstrap_doctor
from scout.scripts.bootstrap_auto import doctor_dict

NOW = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "doctor-run-health.json"
SCHEDULE = """\
schema_version: 1
slots:
  morning-briefing:
    type: briefing
    runner: run-scout.sh
    fires_at_local: "08:00"
    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]
    missed_window_hours: 4
    on_miss: fire
    cooldown_minutes: 0
  weekly-research:
    type: research
    runner: run-research.sh
    fires_at_local: "14:00"
    weekdays: [Wed]
    missed_window_hours: 4
    on_miss: skip
    cooldown_minutes: 0
  dreaming-evening:
    type: dreaming
    runner: run-dreaming.sh
    fires_at_local: "18:30"
    weekdays: [Mon, Tue, Wed, Thu, Fri, Sat, Sun]
    missed_window_hours: 4
    on_miss: skip
    cooldown_minutes: 0
"""


REVIEWED = "runner backup present: run-scout.sh.bak.1 (hand-edit detected on prior update)"


def _ts(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _build_vault(root: Path) -> Path:
    v = root / "Scout"
    for rel in (
        "scripts/heartbeat.sh",
        "knowledge-base/ontology/parser.py",
        "action-items/render.py",
        "hooks/kb-pre-filter.sh",
    ):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n", encoding="utf-8")
    state, logs = v / ".scout-state", v / ".scout-logs"
    (state / "last-assembled").mkdir(parents=True)
    # One plugin-owned file the vault edited, which upgrades keep: its note offers review_drift.
    rendered = state / "last-rendered" / "scripts" / "heartbeat.sh"
    rendered.parent.mkdir(parents=True)
    rendered.write_text("plugin\n", encoding="utf-8")
    logs.mkdir()
    for name in ("SKILL", "DREAMING", "RESEARCH", "RESPOND"):
        (state / "last-assembled" / f"{name}.md").write_text("x\n", encoding="utf-8")
        (v / f"{name}.md").write_text("x\n", encoding="utf-8")
    (state / "schedule.yaml").write_text(SCHEDULE, encoding="utf-8")
    old = (NOW - timedelta(days=60)).timestamp()
    os.utime(state / "schedule.yaml", (old, old))
    (v / "scout-config.yaml").write_text(
        "plugin:\n  version_at_last_setup: 0.16.0\n  version_at_last_update: 0.16.0\n", encoding="utf-8"
    )
    # Install warnings: a runner backup left by an older engine (the owner reviewed it, R13), two vault
    # scripts that read the knowledge base around `scoutctl kb` but send nothing (ONE grouped low-risk
    # warning, #505), and one that posts what it reads (its own high-risk warning).
    (v / "run-scout.sh.bak.1").write_text("x\n", encoding="utf-8")
    for name in ("link-check.py", "tag-audit.py"):
        (v / "scripts" / name).write_text("open('knowledge-base/index.md').read()\n", encoding="utf-8")
    # One send the privacy check held back this week: a run-protection warning the owner can't review (R13).
    (logs / "kb-reads.jsonl").write_text(
        json.dumps({"blocked": True, "paths_denied": 0, "ts": _ts(NOW - timedelta(days=1))}, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    (v / "scripts" / "weekly-digest.py").write_text(
        "import requests\nrequests.post(URL, data=open('knowledge-base/index.md').read())\n", encoding="utf-8"
    )
    # morning-briefing last ran 54 h ago (a yellow slot.stale): its last two runs failed on an expired
    # login. Its last fire is that last run's session end, 2 s before the ledger row's finished_at
    # (§13.1). weekly-research fired on its own Wednesday slot and left no outcome (slot.fired_silent).
    starts = (NOW - timedelta(hours=100), NOW - timedelta(hours=78), NOW - timedelta(hours=54))
    # dreaming-evening is set to Skip and last ran five days ago, before the oldest briefing row (a yellow
    # slot.stale): the Mac was asleep at its time since. The tick dropped last night's run (a slot.skipped event,
    # reason mac-asleep), so the stale finding and the slot.asleep_skipped note both carry cause "asleep_skip",
    # which clients word by.
    dream = datetime(2026, 10, 6, 18, 30, tzinfo=UTC)
    fires = {
        "morning-briefing": _ts(starts[-1] + timedelta(seconds=60 - 2)),
        "weekly-research": _ts(datetime(2026, 10, 7, 14, 0, tzinfo=UTC)),
        "dreaming-evening": _ts(dream + timedelta(seconds=60 - 2)),
    }
    (state / "last-fire.json").write_text(json.dumps({"schema_version": 1, "last_fire": fires}), encoding="utf-8")
    rows = []
    for started, klass in zip(starts, ("ok", "oauth_expired", "oauth_expired"), strict=True):
        s = int(started.timestamp())
        rows.append(
            {
                "slot": "morning-briefing",
                "mode": "scout",
                "started_at": s,
                "finished_at": s + 60,
                "duration_s": 60,
                "exit_code": 0 if klass == "ok" else 1,
                "failure_class": klass,
                "log": None,
            }
        )
    rows.insert(
        0,
        {
            "slot": "dreaming-evening",
            "mode": "dreaming",
            "started_at": int(dream.timestamp()),
            "finished_at": int(dream.timestamp()) + 60,
            "duration_s": 60,
            "exit_code": 0,
            "failure_class": "ok",
            "log": None,
        },
    )
    # The newest failure's log survives, so its finding quotes the CLI's own error and links the log (#445).
    rows[-1]["log"] = "scout-2026-10-09_06-00.log"
    (logs / rows[-1]["log"]).write_text(
        "=== Authentication failure (HTTP 401/403) ===\nOAuth token has expired\n", encoding="utf-8"
    )
    (logs / "run-outcomes.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    tick = {
        "id": "x",
        "ts": _ts(NOW - timedelta(minutes=5)),
        "kind": "schedule.tick.completed",
        "source": "t",
        "payload": {},
    }
    day = (NOW - timedelta(minutes=5)).date().isoformat()
    (logs / f"schedule-events-{day}.jsonl").write_text(json.dumps(tick) + "\n", encoding="utf-8")
    dropped_at = datetime(2026, 10, 10, 20, 0, tzinfo=UTC)
    asleep = {
        "id": "y",
        "ts": _ts(dropped_at),
        "kind": "slot.skipped",
        "source": "cli:schedule_tick",
        "payload": {
            "slot_key": "dreaming-evening",
            "reason": "mac-asleep",
            "slot_type": "dreaming",
            "target_local": "2026-10-10T18:30:00+00:00",
            "asleep_since_utc": "2026-10-10T17:00:00Z",
            "asleep_until_utc": "2026-10-10T20:00:00Z",
        },
    }
    (logs / f"schedule-events-{dropped_at.date().isoformat()}.jsonl").write_text(
        json.dumps(asleep) + "\n", encoding="utf-8"
    )
    # A headless engine's last self-update (#360): gives the app its "Updates" row (update.last).
    update_outcomes.append(
        v,
        update_outcomes.UpdateOutcome(
            at=NOW - timedelta(hours=6),
            from_version="0.16.0",
            target="0.17.0",
            managed_by="install.sh",
            result="applied",
            step="verify",
            doctor="green",
            log="self-update-2026-10-11.log",
            release_published_at=NOW - timedelta(days=2),
        ),
    )
    return v


def _refused_push(home: Path) -> None:
    """One engine push the names check refused yesterday: run health shows it in the guarded group."""
    folder = engine_push.push_dir({"HOME": str(home)})
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": "refused",
        "check": "names",
        "branch": "scout/fix-typo",
        "commits": 1,
        "files": 1,
        "bytes": 120,
        "added_lines": 2,
        # The broker's own folder name, random per run; the slot is the schedule health counts repeats by.
        "run": "scout-broker.Q7fK2a",
        "slot": "dreaming-evening",
    }
    row = {"ts": _ts(NOW - timedelta(days=1)), "payload": payload}
    (folder / engine_push.EVENTS_NAME).write_text(json.dumps(row, sort_keys=True) + "\n", encoding="utf-8")
    # One branch a run staged and the owner hasn't reviewed: its card offers review_engine_branch.
    review = folder / engine_push.REVIEW_DIR
    review.mkdir()
    record = {
        "name": "fix-typo",
        "branch": "scout/fix-typo",
        "at": _ts(NOW - timedelta(hours=20)),
        "run": "scout-broker.Q7fK2a",
        "status": "pending",
        "commits": 1,
        "diffstat": {"files": 1, "insertions": 2, "deletions": 0},
    }
    (review / "fix-typo.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _render(tmp_path: Path, monkeypatch) -> str:
    monkeypatch.setattr(health, "vault_birth", lambda _v: NOW - timedelta(days=60))
    monkeypatch.setattr(health, "tick_job_installed", lambda home=None: True)
    monkeypatch.setattr(health, "recent_commits", lambda *a, **k: [])
    v = _build_vault(tmp_path)
    home = tmp_path / "home"
    _refused_push(home)
    (backup,) = doctor_triage.apply(v, [REVIEWED], {}, home=home).entries
    doctor_triage.set_review(v, backup.id, backup.fingerprint, home=home, now=NOW - timedelta(days=1))
    report = bootstrap_doctor.run_doctor(vault=v, check_jobs=False, home=home, now=NOW)
    text = json.dumps(doctor_dict(report), indent=2, sort_keys=True) + "\n"
    return text.replace(str(v), "/Users/alex/Scout").replace(str(tmp_path), "/Users/alex")


def test_doctor_run_health_matches_the_shared_fixture(tmp_path, monkeypatch):
    text = _render(tmp_path, monkeypatch)
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, (
        "regenerate with SCOUT_REGEN_CONTRACT=1, then cp it to apps/macos/ScoutTests/Fixtures/doctor-run-health.json"
    )


def test_the_fixture_exercises_the_contract_shape(tmp_path, monkeypatch):
    d = json.loads(_render(tmp_path, monkeypatch))
    assert d["severity"] == "yellow" and len(d["warnings"]) == 3 and d["errors"] == []
    # The two KB-reading scripts that send nothing are one warning, and its group lists both (#505).
    (group,) = d["warning_groups"]
    assert group["kind"] == "privacy.script-raw-kb-read.internal" and group["count"] == 2
    assert group["items"] == ["scripts/link-check.py", "scripts/tag-audit.py"]
    assert group["summary"] in d["warnings"]
    # Every warning, highest risk first; the reviewed backup is listed but not in "warnings" (R13).
    triage = d["warning_triage"]
    assert [e["risk"] for e in triage] == ["high", "high", "medium", "low"]
    # The privacy audit's blocked-send count is about run protection: never reviewable.
    assert triage[0]["kind"] == "protection" and triage[0]["reviewable"] is False
    assert triage[0]["id"].startswith("protection.") and triage[0]["summary"].startswith("privacy: 1 blocked")
    assert triage[1]["id"] == "privacy.script-raw-kb-read:scripts/weekly-digest.py"
    assert triage[1]["summary"] in d["warnings"] and triage[1]["reviewed_at"] is None and triage[1]["reviewable"]
    assert triage[2]["summary"] == REVIEWED and triage[2]["reviewed_at"] == "2026-10-10T12:00:00Z"
    assert REVIEWED not in d["warnings"]
    assert triage[3]["kind"] == group["kind"] and triage[3]["id"] == group["kind"]
    assert all(sorted(e) == sorted(TRIAGE_KEYS) for e in triage)
    rh = d["run_health"]
    assert rh["severity"] == "red"
    ids = {f["id"]: f["severity"] for f in rh["findings"]}
    assert ids["auth.expired"] == "red"
    assert any(i.startswith("slot.stale:") and s == "yellow" for i, s in ids.items())
    assert ids["update.last"] == "note"
    auth = next(f for f in rh["findings"] if f["id"] == "auth.expired")
    assert auth["detail"] == "OAuth token has expired"
    assert auth["log"] == "/Users/alex/Scout/.scout-logs/scout-2026-10-09_06-00.log"
    assert all({"detail", "log", "until", "cause"} <= set(f) for f in rh["findings"])
    assert sorted(rh["slots"][0]) == ["key", "last_fire", "last_outcome", "type"]
    outcomes = [s["last_outcome"] for s in rh["slots"]]
    assert len(outcomes) == 3 and sum(o is None for o in outcomes) == 1
    # A Skip schedule the Mac slept through: both findings about it carry the cause clients word by.
    by_id = {f["id"]: f for f in rh["findings"]}
    assert by_id["slot.stale:dreaming-evening"]["cause"] == "asleep_skip"
    assert by_id["slot.asleep_skipped:dreaming-evening"]["severity"] == "note"
    assert by_id["slot.asleep_skipped:dreaming-evening"]["cause"] == "asleep_skip"
    assert by_id["engine.push_refused"]["cause"] == "vault_words"  # the names check refused it
    causes = {i: f["cause"] for i, f in by_id.items() if not i.endswith(":dreaming-evening")}
    assert all(c is None for i, c in causes.items() if i != "engine.push_refused")
    # Every finding says which check it comes from, its group and what the app may offer (redesign step 1).
    assert all({"check", "group", "action"} <= set(f) for f in rh["findings"])
    assert by_id["auth.expired"]["group"] == "broken" and by_id["auth.expired"]["check"] == "auth.expired"
    assert by_id["engine.push_refused"]["group"] == "guarded" and by_id["engine.push_refused"]["severity"] == "note"
    assert by_id["slot.stale:dreaming-evening"]["check"] == "slot.stale"
    review = by_id["engine.review_pending"]
    assert review["action"] == {"kind": "review_engine_branch", "target": "fix-typo"}
    # The doctor's lines as items: one per warning (reviewed included) and note, each with check and group.
    items = d["items"]
    assert [i["id"] for i in items if i["source"] == "warning"] == [e["id"] for e in triage]
    assert {i["check"] for i in items if i["source"] == "warning"} >= {"privacy.blocked", "install.runner_backup"}
    assert all(sorted(i) == sorted(ITEM_KEYS) for i in items)
    (edits,) = [i for i in items if i["check"] == "install.vault_edits"]
    assert edits["action"]["kind"] == "review_drift" and edits["group"] == "fyi"
    assert "pytest" not in json.dumps(d)


ITEM_KEYS = ("id", "check", "group", "severity", "action", "text", "items", "source", "review", "covered_by")
TRIAGE_KEYS = ("id", "kind", "risk", "reason", "summary", "items", "fingerprint", "reviewed_at", "reviewable")


def test_the_fixture_models_a_state_the_engine_can_reach(tmp_path, monkeypatch):
    """Clients learn from this fixture, so it must be coherent: last-fire.json holds the newer of the
    dispatch and the session end (§13.1), so a slot's last_fire is never older than its last outcome's
    finished_at (less the few seconds between session end and the ledger write), and a slot fires
    only on its own weekdays."""
    rh = json.loads(_render(tmp_path, monkeypatch))["run_health"]
    weekdays = {key: slot["weekdays"] for key, slot in yaml.safe_load(SCHEDULE)["slots"].items()}

    def parse(ts: str) -> datetime:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))

    for slot in rh["slots"]:
        fire = parse(slot["last_fire"])
        assert fire.strftime("%a") in weekdays[slot["key"]], slot
        if slot["last_outcome"] is not None:
            assert fire >= parse(slot["last_outcome"]["finished_at"]) - timedelta(seconds=5), slot
    auth = next(f for f in rh["findings"] if f["id"] == "auth.expired")
    assert "2 failed runs" in auth["summary"]
    assert any(f["id"] == "slot.fired_silent:weekly-research" for f in rh["findings"])
