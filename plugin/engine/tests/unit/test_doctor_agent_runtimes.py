"""The doctor's runner-binary and auth checks loop over the agent runtimes the schedule uses (spec 2026-11-13 §8.9).

Task 1.8. Claude Code's findings are worded exactly as before the loop; a runtime another slot names gets its own.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from scout import claude_auth
from scout.scripts import bootstrap_doctor as doc
from tests._agent_runtimes import DummyRuntime, registered

SLOT = """\
  {key}:
    type: dreaming
    runner: run-dreaming.sh
    fires_at_local: "02:00"
    weekdays: [Mon, Tue, Wed, Thu, Fri]
    missed_window_hours: 4
    on_miss: fire
    cooldown_minutes: 60
{extra}"""

# Pinned word for word: the loop must not reword Claude Code's findings.
CLAUDE_BIN_ERROR = (
    "run-scout.sh: CLAUDE_BIN=/nonexistent/claude is not an executable claude CLI — every scheduled run will "
    "fail. Fix: in scout-config.yaml set connectors.inputs.claude_bin to the output of `command -v claude` "
    '(or to "" to auto-detect), then run /scout-update.'
)
CLAUDE_LOGIN_NOTE = (
    "Scheduled runs use your interactive Claude login, which expires. For unattended runs: scoutctl auth setup-token"
)


@pytest.fixture(autouse=True)
def _quiet_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """The checks that read this machine's jobs, shim and sandbox say nothing; the auth store is the file one."""
    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")
    for name in ("_check_scheduled_jobs", "_check_scheduler_bin_path", "_check_engine_pointer", "_check_run_sandbox"):
        monkeypatch.setattr(doc, name, lambda **_k: ([], []))
    monkeypatch.setattr(doc, "_check_scoutctl_shim", lambda **_k: ([], []))


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    v = tmp_path / "Scout"
    (v / ".scout-state").mkdir(parents=True)
    (v / ".scout-logs").mkdir()
    (v / "run-scout.sh").write_text(
        '#!/bin/bash\nCLAUDE_BIN="/nonexistent/claude"\nexport SCOUT_MODE="$1"\nexport SCOUT_READER=autonomous\n',
        encoding="utf-8",
    )
    return v


def _schedule(vault: Path, *slots: tuple[str, str | None]) -> None:
    body = "".join(
        SLOT.format(key=key, extra=f"    agent_runtime: {runtime}\n" if runtime else "") for key, runtime in slots
    )
    (vault / ".scout-state" / "schedule.yaml").write_text("schema_version: 1\nslots:\n" + body, encoding="utf-8")


def _doctor(vault: Path, home: Path) -> doc.DoctorReport:
    return doc.run_doctor(vault=vault, check_jobs=True, home=home)


def _runtime_findings(findings: list[str], tmp_path: Path) -> list[str]:
    """The findings that name a runtime (the test's own temp path, which names the test, left out)."""
    return [f for f in findings if any(w in f.replace(str(tmp_path), "").lower() for w in ("claude", "dummy"))]


@pytest.mark.parametrize("schedule", ["shipped", "vault"])
def test_claude_doctor_messages_unchanged(vault: Path, tmp_path: Path, schedule: str) -> None:
    """With every slot on Claude Code, its binary and auth findings are today's, word for word, and nothing else."""
    if schedule == "vault":
        _schedule(vault, ("night", None), ("late", "claude-code"))
    report = _doctor(vault, tmp_path / "home")
    assert _runtime_findings(report.errors, tmp_path) == [CLAUDE_BIN_ERROR]
    assert _runtime_findings(report.notes, tmp_path) == [CLAUDE_LOGIN_NOTE]
    assert _runtime_findings(report.warnings, tmp_path) == []


def test_doctor_checks_each_scheduled_runtime(vault: Path, tmp_path: Path) -> None:
    """A slot on another runtime gets that runtime's binary check, and Claude Code's slots keep theirs."""
    with registered(DummyRuntime("dummy", binary=None)):
        _schedule(vault, ("night", None), ("other", "dummy"))
        report = _doctor(vault, tmp_path / "home")
    assert CLAUDE_BIN_ERROR in report.errors
    assert CLAUDE_LOGIN_NOTE in report.notes
    dummy = [e for e in report.errors if "Dummy CLI" in e]
    assert len(dummy) == 1
    assert "(dummy)" in dummy[0] and "'other'" in dummy[0]
    assert "scoutctl agent-runtime check --slot other" in dummy[0]


def test_a_runtime_no_slot_uses_is_not_checked(vault: Path, tmp_path: Path) -> None:
    """Registered isn't enough: only the runtimes the schedule uses are checked."""
    with registered(DummyRuntime("dummy", binary=None)):
        _schedule(vault, ("night", None))
        report = _doctor(vault, tmp_path / "home")
    assert not [f for f in report.errors + report.warnings + report.notes if "Dummy CLI" in f]


def test_a_schedule_without_claude_skips_claudes_checks(vault: Path, tmp_path: Path) -> None:
    binary = tmp_path / "dummy-cli"
    with registered(DummyRuntime("dummy", binary=binary)):
        _schedule(vault, ("other", "dummy"))
        report = _doctor(vault, tmp_path / "home")
    assert CLAUDE_BIN_ERROR not in report.errors
    assert CLAUDE_LOGIN_NOTE not in report.notes
    assert "Dummy CLI signs in by login (dummy)" in report.notes


def test_the_config_default_runtime_counts(vault: Path, tmp_path: Path) -> None:
    """A slot without agent_runtime: runs on agent_runtimes.default."""
    (vault / "scout-config.yaml").write_text("agent_runtimes:\n  default: dummy\n", encoding="utf-8")
    with registered(DummyRuntime("dummy", binary=None)):
        _schedule(vault, ("night", None))
        report = _doctor(vault, tmp_path / "home")
    assert CLAUDE_BIN_ERROR not in report.errors
    assert [e for e in report.errors if "Dummy CLI" in e]


def test_an_unknown_scheduled_runtime_is_a_warning(vault: Path, tmp_path: Path) -> None:
    """An unknown runtime parses as YAML, but the run refuses it: a warning. Claude Code is still checked."""
    _schedule(vault, ("other", "nonesuch"))
    report = _doctor(vault, tmp_path / "home")
    assert CLAUDE_BIN_ERROR in report.errors
    [warning] = [w for w in report.warnings if "can't resolve their agent runtime" in w]
    assert "'nonesuch'" in warning and "checked Claude Code only" in warning
    assert not any("checked Claude Code only" in n for n in report.notes)


def test_a_schedule_lookup_that_crashes_is_a_note(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Anything but a ConfigError is the doctor's own trouble: a note, and Claude Code is still checked."""
    from scout.agent_runtimes import resolve

    def boom(_vault: Path | None = None) -> dict[str, str | None]:
        raise RuntimeError("boom")

    monkeypatch.setattr(resolve, "slot_runtimes", boom)
    report = _doctor(vault, tmp_path / "home")
    assert CLAUDE_BIN_ERROR in report.errors
    assert any("boom" in n and "checked Claude Code only" in n for n in report.notes)
    assert not any("can't resolve their agent runtime" in w for w in report.warnings)


@pytest.fixture
def dummy() -> Iterator[DummyRuntime]:
    with registered(DummyRuntime("dummy")) as adapter:
        yield adapter


def test_runtime_bin_found_is_clean(dummy: DummyRuntime, tmp_path: Path) -> None:
    dummy.binary = tmp_path / "dummy-cli"
    assert doc._check_runtime_bin(runtime="dummy", slots=["other"]) == ([], [])


def test_runtime_bin_without_a_version_warns(dummy: DummyRuntime, tmp_path: Path) -> None:
    dummy.binary = tmp_path / "dummy-cli"
    dummy._version = None
    errors, warnings = doc._check_runtime_bin(runtime="dummy", slots=["a", "b"])
    assert errors == []
    assert len(warnings) == 1 and "can't read its version" in warnings[0] and "'a', 'b'" in warnings[0]


def test_runtime_bin_older_than_the_adapters_floor_warns(
    dummy: DummyRuntime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dummy.binary = tmp_path / "dummy-cli"
    dummy._version = "1.2.3"
    monkeypatch.setattr(dummy, "min_version", (1, 2, 4), raising=False)
    errors, warnings = doc._check_runtime_bin(runtime="dummy", slots=["a"])
    assert errors == []
    assert len(warnings) == 1 and "Update it to 1.2.4 or later" in warnings[0] and "'a'" in warnings[0]


def test_runtime_bin_lookup_that_crashes_is_a_warning(dummy: DummyRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_hint: Path | None) -> Path | None:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(dummy, "locate", boom)
    errors, warnings = doc._check_runtime_bin(runtime="dummy", slots=["other"])
    assert errors == [] and "kaboom" in warnings[0]


@pytest.mark.parametrize(
    ("signed_in", "kind", "text"),
    [
        (False, "warning", "Dummy CLI isn't signed in for scheduled runs (login: gone)"),
        (None, "note", "Dummy CLI signs in by login (gone); only a run can tell whether that still works"),
        (True, "note", "Dummy CLI signs in by login (gone)"),
    ],
)
def test_runtime_auth(
    dummy: DummyRuntime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signed_in: bool | None, kind: str, text: str
) -> None:
    from scout.agent_runtimes.base import RuntimeAuth

    dummy.binary = tmp_path / "dummy-cli"
    monkeypatch.setattr(dummy, "auth_status", lambda _b: RuntimeAuth(signed_in=signed_in, mode="login", detail="gone"))
    warnings, notes = doc._check_runtime_auth(runtime="dummy", slots=["other"])
    found = warnings if kind == "warning" else notes
    assert len(found) == 1 and found[0].startswith(text)
    assert (notes if kind == "warning" else warnings) == []


def test_a_run_home_runtime_isnt_told_to_sign_in_its_own_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """agy runs in a HOME of its own (findings §7.4.5): signing in to the owner's agy doesn't reach a run."""
    from scout.agent_runtimes.antigravity import Antigravity

    agy = tmp_path / "bin" / "agy"
    agy.parent.mkdir()
    agy.write_text("#!/bin/sh\nexit 0\n")
    agy.chmod(0o755)
    monkeypatch.setattr(Antigravity, "locate", lambda self, _hint: agy)
    warnings, notes = doc._check_runtime_auth(runtime="antigravity", slots=["research"])
    assert notes == [] and len(warnings) == 1
    assert "a HOME of its own" in warnings[0] and "doesn't reach it" in warnings[0]
    assert warnings[0].endswith("Fix: scoutctl agent-runtime signin antigravity")
    assert "Sign in to" not in warnings[0]


def test_a_signed_in_run_home_runtime_states_the_residual_risk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Plan 2C.5: the owner accepted that each agy run carries the sign-in agy itself reads; the doctor says so."""
    from scout.agent_runtimes import auth_cache
    from scout.agent_runtimes.antigravity import Antigravity
    from scout.agent_runtimes.base import RuntimeAuth

    agy = tmp_path / "bin" / "agy"
    agy.parent.mkdir()
    agy.write_text("#!/bin/sh\nexit 0\n")
    agy.chmod(0o755)
    monkeypatch.setattr(Antigravity, "locate", lambda self, _hint: agy)
    auth = RuntimeAuth(signed_in=True, mode="per-run home", detail="signed in (per-run home)")
    monkeypatch.setattr(auth_cache, "status", lambda *a, **k: auth)
    warnings, notes = doc._check_runtime_auth(runtime="antigravity", slots=["research"])
    assert warnings == [] and len(notes) == 2
    assert notes[0] == "Antigravity CLI signs in by per-run home (signed in (per-run home))"
    assert "own copy of your Antigravity CLI sign-in" in notes[1] and "the risk you accepted" in notes[1]
    assert "builds the file's name from pieces" in notes[1]  # the limit of the hook layer's block, named (2C.5)
    # Plain language, and no claim that the file can't be reached (#911 review, S2).
    assert "can still get at its own copy" in notes[1]
    assert not any(word in notes[1] for word in ("HOME", "gate", "sandbox", "any path", "by any"))


def test_runtime_auth_without_a_binary_says_nothing(dummy: DummyRuntime) -> None:
    """The binary check already reported a missing CLI."""
    assert doc._check_runtime_auth(runtime="dummy", slots=["other"]) == ([], [])


def test_a_crashing_runtime_auth_check_does_not_break_the_doctor(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**_k: object) -> tuple[list[str], list[str]]:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(doc, "_check_runtime_auth", boom)
    with registered(DummyRuntime("dummy", binary=tmp_path / "dummy-cli")):
        _schedule(vault, ("other", "dummy"))
        report = _doctor(vault, tmp_path / "home")
    assert any("could not check how scheduled runs sign in to dummy: kaboom" in n for n in report.notes)


def test_an_empty_schedule_checks_the_default_runtime(vault: Path, tmp_path: Path) -> None:
    (vault / ".scout-state" / "schedule.yaml").write_text("schema_version: 1\nslots: {}\n", encoding="utf-8")
    (vault / "scout-config.yaml").write_text("agent_runtimes:\n  default: dummy\n", encoding="utf-8")
    with registered(DummyRuntime("dummy", binary=None)):
        report = _doctor(vault, tmp_path / "home")
    dummy = [e for e in report.errors if "Dummy CLI" in e]
    assert len(dummy) == 1 and "slots (none)" in dummy[0] and "`scoutctl agent-runtime show`" in dummy[0]


def test_the_doctor_reports_agys_run_template(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plan 2C.4: a template that isn't as `install` writes it refuses every run on it, so the doctor says so."""
    from scout.agent_runtimes import install, run_home
    from scout.kb import hook_paths

    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    [w] = doc._check_runtime_install(runtime="antigravity", slots=["research"])
    assert w.startswith("Antigravity CLI's run template isn't as Scout writes it (there is no template at ")
    assert w.endswith("slot 'research' on it are refused. Fix: scoutctl agent-runtime install antigravity")
    template = run_home.make_template("antigravity")
    for rel in install.FIRST_START_FILES["antigravity"]:
        (template / rel).parent.mkdir(parents=True, exist_ok=True)
        (template / rel).write_text("{}\n")
    install.install("antigravity", binary=None)
    assert doc._check_runtime_install(runtime="antigravity", slots=["research"]) == []
    assert doc._check_runtime_install(runtime="claude-code", slots=["research"]) == []


def test_a_crashing_template_check_does_not_break_the_doctor(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**_k: object) -> list[str]:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(doc, "_check_runtime_install", boom)
    with registered(DummyRuntime("dummy", binary=tmp_path / "dummy-cli")):
        _schedule(vault, ("other", "dummy"))
        report = _doctor(vault, tmp_path / "home")
    assert any("could not check dummy's run template: kaboom" in n for n in report.notes)


def test_inside_a_run_a_run_home_runtimes_template_isnt_checked(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run can't read any run template (#889 review, B1), so a doctor inside one says so and checks the rest."""

    def unreadable(**_k: object) -> list[str]:
        raise AssertionError("a run's doctor read a run template")

    assert all(doc._uses_run_home(r) for r in ("codex", "gemini", "antigravity"))
    assert not doc._uses_run_home("claude-code")
    monkeypatch.setenv("SCOUT_SANDBOX_STATUS", "enforced")
    monkeypatch.setattr(doc, "_uses_run_home", lambda runtime: runtime == "dummy")
    monkeypatch.setattr(doc, "_check_runtime_install", unreadable)
    monkeypatch.setattr(doc, "_check_runtime_auth", unreadable)
    monkeypatch.setattr(doc, "_check_runtime_modes", lambda **_k: ["dummy has no kinds of run"])
    with registered(DummyRuntime("dummy", binary=tmp_path / "dummy-cli")):
        _schedule(vault, ("other", "dummy"))
        report = _doctor(vault, tmp_path / "home")
    assert "dummy's run template isn't checked inside a run, which can't read it" in report.notes
    assert any("dummy has no kinds of run" in w for w in report.warnings)

    def boom(**_k: object) -> list[str]:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(doc, "_check_runtime_modes", boom)
    with registered(DummyRuntime("dummy", binary=tmp_path / "dummy-cli")):
        report = _doctor(vault, tmp_path / "home")
    assert any("could not check which kinds of run dummy has: kaboom" in n for n in report.notes)


def test_a_connector_slot_on_another_runtime_is_a_warning(vault: Path, tmp_path: Path) -> None:
    """Plan 2C: a briefing slot on a runtime that isn't Anthropic's is refused at every run, so the doctor says why."""
    briefing = SLOT.replace("type: dreaming", "type: briefing").replace("run-dreaming.sh", "run-scout.sh")
    research = SLOT.replace("type: dreaming", "type: research").replace("run-dreaming.sh", "run-research.sh")
    on_dummy = "    agent_runtime: dummy\n"
    body = briefing.format(key="morning", extra=on_dummy) + research.format(key="night", extra=on_dummy)
    (vault / ".scout-state" / "schedule.yaml").write_text("schema_version: 1\nslots:\n" + body, encoding="utf-8")
    with registered(DummyRuntime("dummy", binary=tmp_path / "dummy-cli")):
        report = _doctor(vault, tmp_path / "home")
    [w] = [w for w in report.warnings if "claude.ai connectors" in w]
    assert w.startswith("Dummy CLI can't run slot 'morning': briefing runs read your claude.ai connectors")
    assert w.endswith("Set the slot's agent_runtime to claude-code; until then its runs are skipped.")
    assert "'night'" not in w


def test_claude_code_slots_have_no_connector_warning() -> None:
    assert doc._check_runtime_modes(vault=Path("/nonexistent"), runtime="claude-code", slots=["morning"]) == []


def test_a_crashing_connector_check_does_not_break_the_doctor(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**_k: object) -> list[str]:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(doc, "_check_runtime_modes", boom)
    with registered(DummyRuntime("dummy", binary=tmp_path / "dummy-cli")):
        _schedule(vault, ("other", "dummy"))
        report = _doctor(vault, tmp_path / "home")
    assert any("could not check which kinds of run dummy has: kaboom" in n for n in report.notes)
